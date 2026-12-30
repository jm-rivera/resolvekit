"""Entity lookup dispatch and exact reference resolution.

Supports three lookup modes (in precedence order):

1. Code lookup, as in :meth:`Resolver.resolve` (when the call names a code system
   with ``from_system=``)
2. Entity-ID direct lookup (when *text_or_id* contains a ``/``,
   e.g. ``"country/USA"``). If there is no such ID, only the exact name or code
   of an entity counts.
3. Free-text resolution (full pipeline) with entity fetch. If the text is
   ambiguous and is the ID of one candidate, that candidate is the answer.

Both the code-lookup path and the free-text path raise
:class:`AmbiguousResolutionError` on multiple matches — keeping the policy
identical across all three lookup modes.

The public surface lives at :func:`resolvekit.entity` (convenience layer)
and :meth:`Resolver.entity`; both delegate here.
"""

from __future__ import annotations

from contextlib import suppress
from typing import TYPE_CHECKING

from resolvekit._core.api.entities.ownership import (
    OwnedEntity,
    ambiguous_owners_error,
    entity_owners,
)
from resolvekit._core.api.query.codes import select_ambiguous_candidate
from resolvekit._core.engine.tier_utils import LITERAL_TIERS
from resolvekit._core.errors import (
    EntityNotFoundError,
    _resolution_error,
)
from resolvekit._core.model import EntityRecord, ResolutionStatus
from resolvekit._core.util.lookup_input import (
    coerce_lookup_input,
    without_lone_surrogates,
)
from resolvekit._core.util.normalization import NormalizationError, TextNormalizer

if TYPE_CHECKING:
    from collections.abc import Callable

    from resolvekit._core.api.resolver import Resolver
    from resolvekit._core.engine.interfaces import ResolverBackend
    from resolvekit._core.util.lookup_input import _LookupText


def _entity_dispatch(
    *,
    resolver: Resolver,
    text_or_id: _LookupText | None,
    domain: str | list[str] | None,
    from_system: str | None,
) -> EntityRecord | None:
    """Core implementation shared with ``Resolver.entity()``."""
    pack_filter = resolver._resolve_flow.check_options(domain, from_system)
    value = coerce_lookup_input(text_or_id)
    if value is None:
        return None

    looks_like_id = from_system is None and "/" in value
    if looks_like_id:
        owners, failure = entity_owners(
            value, runner=resolver._runner, domains=pack_filter
        )
        if not owners and failure is not None:
            raise failure
        if len(owners) > 1:
            raise ambiguous_owners_error(owners)
        if owners:
            return owners[0].record

    # Ambiguity raises for a code as for free text. None would hide it.
    result = resolver._resolve_flow.resolve_row(
        value,
        normalized_domain=pack_filter,
        from_system=from_system,
        include_entity=True,
    )
    if (
        looks_like_id
        and result.status is not ResolutionStatus.ERROR
        and (result.match_tier not in LITERAL_TIERS or result.is_spelling_correction)
    ):
        # An unknown ID must not give the entity of a similar one.
        return None
    if result.is_ambiguous:
        if from_system is None:
            # The retired ID "OSCE" is also the name of an agency in Peru.
            candidates = {candidate.entity_id for candidate in result.candidates}
            owners, _ = entity_owners(
                value, runner=resolver._runner, domains=pack_filter
            )
            if len(owners) == 1 and owners[0].record.entity_id in candidates:
                return owners[0].record
        select_ambiguous_candidate(result, "raise")
    if result.status is ResolutionStatus.ERROR:
        raise _resolution_error(value, result)
    return result.entity


def resolve_exact_reference(
    reference: str | EntityRecord,
    *,
    runner: ResolverBackend,
    normalize: Callable[[str, str], str],
    select_owner: Callable[[list[OwnedEntity]], OwnedEntity | None] | None = None,
) -> EntityRecord:
    """Resolve an exact ID, canonical name or alias.

    An entity ID wins over a name with the same text. *normalize* returns the
    key a pack stores for a name. *select_owner* may choose among several exact
    owners. Without a choice they are ambiguous.
    """
    if isinstance(reference, EntityRecord):
        return reference

    reference = without_lone_surrogates(reference)
    owners, failure = entity_owners(reference, runner=runner)
    if not owners:
        if failure is not None:
            raise failure
        owners = name_owners(reference, runner=runner, normalize=normalize)
    if not owners:
        if "/" in reference:
            raise EntityNotFoundError(
                f"no entity found for id {reference!r}",
                hint="check that the entity ID is correct and the pack is loaded",
            )
        raise EntityNotFoundError(
            f"no entity found for name {reference!r}",
            hint="use resolver.entity() for fuzzy / code-based lookup",
        )
    if len(owners) == 1:
        return owners[0].record
    selected = select_owner(owners) if select_owner is not None else None
    if selected is None:
        raise ambiguous_owners_error(owners)
    return selected.record


def name_owners(
    name: str,
    *,
    runner: ResolverBackend,
    normalize: Callable[[str, str], str],
) -> list[OwnedEntity]:
    """Return every entity that stores *name*.

    A pack may store the casefolded name with its punctuation, the pack's own
    key, or both, so each pack is asked for both.
    """
    try:
        folded = TextNormalizer().normalize(name)
    except NormalizationError:
        return []
    owners: list[OwnedEntity] = []
    for pack_id in sorted(runner.available_packs):
        keys = [folded]
        with suppress(NormalizationError):
            keys.append(normalize(name, pack_id))
        entity_ids = dict.fromkeys(
            entity_id
            for key in dict.fromkeys(keys)
            for _, entity_id in runner.lookup_name_exact(
                value=key, pack_filter=frozenset({pack_id})
            )
        )
        store = runner.store_for_domain(pack_id)
        owners += [
            OwnedEntity(pack_id, record)
            for entity_id in entity_ids
            if (record := store.get_entity(entity_id)) is not None
        ]
    return owners
