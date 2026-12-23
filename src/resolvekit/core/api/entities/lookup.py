"""Entity lookup dispatch and exact reference resolution.

Supports three lookup modes (in precedence order):

1. Code-system kwarg dispatch (``iso2=``, ``alpha_2=``, ``dcid=``, etc.)
2. Entity-ID direct lookup (when *text_or_id* contains a ``/``,
   e.g. ``"country/USA"``)
3. Free-text resolution (full pipeline) with entity fetch

Both the code-lookup path and the free-text path raise
:class:`AmbiguousResolutionError` on multiple matches — keeping the policy
identical across all three lookup modes.

The public surface lives at :func:`resolvekit.entity` (convenience layer)
and :meth:`Resolver.entity`; both delegate here.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from resolvekit.core.api.query.codes import code_collision_error
from resolvekit.core.errors import (
    AmbiguousResolutionError,
    EntityNotFoundError,
    _resolution_error,
)
from resolvekit.core.model import (
    CandidateSummary,
    EntityRecord,
    ResolutionContext,
    ResolutionStatus,
)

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

    pack_filter = _normalize_domain(domain)

    if named_codes:
        system, value = next(iter(named_codes.items()))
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
        return resolver._runner.get_entity(text_or_id)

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
        raise AmbiguousResolutionError(candidates=list(result.candidates))
    if result.status is ResolutionStatus.ERROR:
        raise _resolution_error(text_or_id, result)
    return result.entity


def resolve_exact_reference(
    reference: str | EntityRecord,
    *,
    runner: ResolverBackend,
    select_ambiguous_id: Callable[[list[str]], str | None] | None = None,
) -> EntityRecord:
    """Resolve an exact ID, canonical name or alias, preserving match order."""
    if isinstance(reference, EntityRecord):
        return reference

    if "/" in reference:
        entity = runner.get_entity(reference)
        if entity is None:
            raise EntityNotFoundError(
                f"no entity found for id {reference!r}",
                hint="check that the entity ID is correct and the pack is loaded",
            )
        return entity

    matches = runner.lookup_name_exact(value=reference.lower())
    distinct_ids = list(dict.fromkeys(entity_id for _, entity_id in matches))
    if not distinct_ids:
        raise EntityNotFoundError(
            f"no entity found for name {reference!r}",
            hint="use resolver.entity() for fuzzy / code-based lookup",
        )

    if len(distinct_ids) == 1:
        selected_id = distinct_ids[0]
    else:
        selected_id = (
            select_ambiguous_id(distinct_ids)
            if select_ambiguous_id is not None
            else None
        )
        if selected_id is None:
            raise AmbiguousResolutionError(
                candidates=[
                    CandidateSummary(entity_id=entity_id, confidence=None)
                    for entity_id in distinct_ids
                ],
                hint=f"matched entities: {distinct_ids}",
            )

    entity = runner.get_entity(selected_id)
    if entity is None:
        raise EntityNotFoundError(f"no entity found for name {reference!r}")
    return entity
