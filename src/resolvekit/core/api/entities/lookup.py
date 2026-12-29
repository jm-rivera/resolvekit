"""Entity lookup dispatch and exact reference resolution.

Supports three lookup modes (in precedence order):

1. Code-system kwarg dispatch (``iso2=``, ``alpha_2=``, ``dcid=``, etc.)
2. Entity-ID direct lookup (when *text_or_id* contains a ``/``,
   e.g. ``"country/USA"``)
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

from resolvekit.core.api.entities.ownership import (
    OwnedEntity,
    ambiguous_owners_error,
    entity_owners,
)
from resolvekit.core.api.query.codes import code_collision_error
from resolvekit.core.errors import (
    EntityNotFoundError,
    _ambiguous_error,
    _resolution_error,
)
from resolvekit.core.model import (
    CandidateSummary,
    EntityRecord,
    ResolutionContext,
    ResolutionStatus,
)
from resolvekit.core.util.normalization import NormalizationError, TextNormalizer

if TYPE_CHECKING:
    from collections.abc import Callable

    from resolvekit.core.api.resolver import Resolver
    from resolvekit.core.engine.interfaces import ResolverBackend


def _entity_dispatch(
    *,
    resolver: Resolver,
    text_or_id: str | None,
    alpha_2: str | None,
    alpha_3: str | None,
    numeric: str | None,
    iso2: str | None,
    iso3: str | None,
    dcid: str | None,
    domain: str | list[str] | None,
    code_kwargs: dict[str, str],
) -> EntityRecord | None:
    """Core implementation shared with ``Resolver.entity()``."""
    from resolvekit.core.api.query.context import _normalize_domain

    # Reject conflicting alias values for the same canonical system before
    # collapsing the kwargs into a single code-system map (otherwise the second
    # write would silently win and a typo'd `entity(alpha_2="US", iso2="GB")`
    # would resolve to "GB" with no warning).
    if alpha_2 is not None and iso2 is not None and alpha_2 != iso2:
        raise ValueError(
            f"entity() received conflicting iso2 aliases: "
            f"alpha_2={alpha_2!r} vs iso2={iso2!r}"
        )
    if alpha_3 is not None and iso3 is not None and alpha_3 != iso3:
        raise ValueError(
            f"entity() received conflicting iso3 aliases: "
            f"alpha_3={alpha_3!r} vs iso3={iso3!r}"
        )

    # Build a flat mapping of (canonical_system, value) from all kwarg paths.
    named_codes: dict[str, str] = {}
    if alpha_2 is not None:
        named_codes["iso2"] = alpha_2
    if alpha_3 is not None:
        named_codes["iso3"] = alpha_3
    if numeric is not None:
        named_codes["iso_numeric"] = numeric
    if iso2 is not None:
        named_codes["iso2"] = iso2
    if iso3 is not None:
        named_codes["iso3"] = iso3
    if dcid is not None:
        named_codes["dcid"] = dcid
    named_codes.update(code_kwargs)

    if len(named_codes) > 1:
        raise ValueError(
            f"entity() accepts one code-system kwarg at a time; "
            f"got {sorted(named_codes)}"
        )
    if named_codes and text_or_id is not None:
        raise ValueError(
            f"entity() takes text_or_id or a code-system kwarg, not both; "
            f"got text_or_id={text_or_id!r} and {next(iter(named_codes))}"
        )

    pack_filter = _normalize_domain(domain)
    resolver._query_preparer.validate_domains(pack_filter)

    if named_codes:
        system, value = next(iter(named_codes.items()))
        resolver._code_lookup.validate_system(system)
        matches, _ = resolver._code_lookup._matches(
            system, value, ResolutionContext(), domains=pack_filter, deadline=None
        )
        if not matches:
            return None
        if len(matches) > 1:
            raise code_collision_error(
                [
                    CandidateSummary(entity_id=eid, pack_id=pack_id)
                    for pack_id, eid in matches
                ]
            )
        pack_id, entity_id = matches[0]
        return resolver._code_lookup.get_entity(pack_id, entity_id)

    if text_or_id is None:
        return None

    # Entity-ID direct lookup: contains "/" like "country/USA"
    if "/" in text_or_id:
        owners, failure = entity_owners(
            text_or_id, runner=resolver._runner, domains=pack_filter
        )
        if not owners and failure is not None:
            raise failure
        if len(owners) > 1:
            raise ambiguous_owners_error(owners)
        return owners[0].record if owners else None

    # Full free-text resolution.  Raise on AMBIGUOUS for parity with the
    # code-system path — both should signal "we cannot return one entity"
    # rather than swallow the ambiguity into a silent None.
    result = resolver._resolve_inner(
        text_or_id,
        normalized_domain=pack_filter,
        context=None,
        include_entity=True,
        timeout=None,
    )
    if result.is_ambiguous:
        # The retired ID "OSCE" is also the name of an agency in Peru.
        candidates = {candidate.entity_id for candidate in result.candidates}
        owners, _ = entity_owners(
            text_or_id, runner=resolver._runner, domains=pack_filter
        )
        if len(owners) == 1 and owners[0].record.entity_id in candidates:
            return owners[0].record
        raise _ambiguous_error(result)
    if result.status is ResolutionStatus.ERROR:
        raise _resolution_error(text_or_id, result)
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
