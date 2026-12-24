"""GroupAPI — group/membership surface collaborator.

Owns ``members_of``, ``is_member``, ``known_groups``, and the private helpers
that back them.  Depends on the ``ResolverBackend`` protocol (calls
``get_reverse_relations``, ``get_relations_as_of``, ``get_pack_group_types``,
``available_group_types``, ``is_snapshot_entity``), not the concrete Resolver.

The facade's public ``members_of``/``is_member``/``known_groups`` methods
delegate here with a bound ``resolve_fn`` injected at call time so GroupAPI
stays circular-import-free.
"""

from __future__ import annotations

import warnings
from collections.abc import Callable
from datetime import date
from typing import TYPE_CHECKING

from resolvekit.core.api.entities.ownership import (
    ambiguous_owners_error,
    entity_owners,
    incoming_relations,
    linking_packs,
)
from resolvekit.core.engine.tier_utils import reported_tier
from resolvekit.core.errors import (
    AmbiguousResolutionError,
    GroupNotFoundError,
    UnknownCodeSystemError,
)
from resolvekit.core.model import (
    CandidateSummary,
    ReasonCode,
    ResolutionResult,
    ResolutionStatus,
)

if TYPE_CHECKING:
    from resolvekit.core.engine.interfaces import ResolverBackend


class GroupAPI:
    """Group/membership surface.  Constructed once in ``Resolver.__init__``.

    Args:
        runner: ``ResolverBackend`` for relation and entity queries.
    """

    def __init__(self, *, runner: ResolverBackend) -> None:
        self._runner = runner

    # ------------------------------------------------------------------
    # Public surface — called by Resolver.members_of / is_member / known_groups
    # ------------------------------------------------------------------

    def members_of(
        self,
        group: str,
        *,
        as_of: date | None = None,
        as_codes: str | None = None,
        resolve_fn: Callable[[str], ResolutionResult],
    ) -> list[str]:
        """Return entity IDs (or codes) of all members of the given group.

        Args:
            group: Group name, abbreviation, or entity ID.
            as_of: Reference date for membership lookup. Defaults to today.
            as_codes: When None, returns sorted entity_ids.  Pass a code system
                name (e.g. ``"iso3"``) to return code values instead.
            resolve_fn: Raw label lookup borrowed from the current operation.

        Raises:
            UnknownCodeSystemError: If as_codes is not a recognized code system.
            GroupNotFoundError: If group does not resolve to any entity.
            AmbiguousResolutionError: If group resolves ambiguously.
        """
        if as_codes is not None:
            known = self._runner.available_code_systems
            if as_codes not in known:
                raise UnknownCodeSystemError(system=as_codes, available=sorted(known))

        effective_as_of = as_of if as_of is not None else date.today()
        group_pack, group_id = self._resolve_reference(group, resolve_fn=resolve_fn)

        if as_of is not None and self._is_snapshot(group_pack, group_id):
            warnings.warn(
                f"as_of is ignored for snapshot entity {group_id!r}; "
                "the snapshot is frozen by construction.",
                UserWarning,
                stacklevel=3,
            )

        member_ids = sorted(
            set(
                incoming_relations(
                    group_id,
                    pack_id=group_pack,
                    relation_type="member_of",
                    as_of=effective_as_of,
                    runner=self._runner,
                )
            )
        )

        if as_codes is None:
            return member_ids

        codes_set: set[str] = set()
        for eid in member_ids:
            entity = self._runner.get_entity(eid)
            if entity is None:
                continue
            for code in entity.codes:
                if code.system == as_codes:
                    codes_set.add(code.value)
        return sorted(codes_set)

    def is_member(
        self,
        country: str,
        group: str,
        *,
        as_of: date | None = None,
        resolve_fn: Callable[[str], ResolutionResult],
    ) -> bool:
        """Check whether a country is a member of a group on the given date.

        Args:
            country: Country name, code, or entity ID.
            group: Group name, abbreviation, or entity ID.
            as_of: Reference date. Defaults to today.
            resolve_fn: Raw label lookup borrowed from the current operation.

        Returns:
            True if the country is a member of the group on the reference date.
        """
        effective_as_of = as_of if as_of is not None else date.today()
        group_pack, group_id = self._resolve_reference(group, resolve_fn=resolve_fn)
        country_pack, country_id = self._resolve_reference(
            country, resolve_fn=resolve_fn
        )

        if as_of is not None and self._is_snapshot(group_pack, group_id):
            warnings.warn(
                f"as_of is ignored for snapshot entity {group_id!r}; "
                "the snapshot is frozen by construction.",
                UserWarning,
                stacklevel=3,
            )

        if country_pack is None:
            return group_id in self._runner.get_relations_as_of(
                entity_id=country_id,
                relation_type="member_of",
                as_of=effective_as_of,
            )
        packs = linking_packs(group_id, pack_id=group_pack, runner=self._runner)
        if packs is not None and country_pack not in packs:
            return False
        store = self._runner.store_for_domain(country_pack)
        return group_id in store.get_relations_as_of(
            country_id, "member_of", effective_as_of
        )

    def known_groups(self) -> list[str]:
        """Return canonical names of all queryable group entities, sorted.

        Returns:
            Sorted list of canonical names (e.g. ["African Union", "ASEAN", ...]).
        """
        names: set[str] = set()
        for entity_type in self._runner.available_group_types:
            for entity in self._runner.list_entities_by_type(entity_type=entity_type):
                if entity.canonical_name:
                    names.add(entity.canonical_name)
        return sorted(names)

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _resolve_reference(
        self, text: str, *, resolve_fn: Callable[[str], ResolutionResult]
    ) -> tuple[str | None, str]:
        """Resolve a group or country to its ``(pack_id, entity_id)``.

        An entity ID wins over a name with the same text. When a store fails, a
        match from another pack still counts, as in ``resolve()``. Without a
        match the error is raised, because the failing store may hold the entity.
        """
        from resolvekit.core.errors import _resolution_error

        failure: Exception | None = None
        if isinstance(text, str):
            owners, failure = entity_owners(text, runner=self._runner)
            if len(owners) > 1:
                raise ambiguous_owners_error(owners)
            if owners:
                return owners[0].pack_id, owners[0].record.entity_id
        result = resolve_fn(text)
        if result.is_resolved and result.entity_id is not None:
            return result.pack_id, result.entity_id
        if result.is_ambiguous:
            raise AmbiguousResolutionError(candidates=list(result.candidates))
        if result.status == ResolutionStatus.ERROR:
            raise _resolution_error(text, result)
        if failure is not None:
            unread = ResolutionResult(
                status=ResolutionStatus.ERROR, reasons=(ReasonCode.STORE_ERROR,)
            )
            raise _resolution_error(text, unread) from failure
        raise GroupNotFoundError(f"No entity found for {text!r}")

    def apply_group_preference_tiebreak(
        self, result: ResolutionResult
    ) -> ResolutionResult:
        """Promote a unique top-2 group candidate from AMBIGUOUS to RESOLVED.

        Fires only when result.is_ambiguous, the top 2 candidates contain
        exactly one entity whose type is in its pack's group_entity_types,
        and that group candidate is at rank 1 or 2. A spelling correction that was
        rejected because the text is too short cannot be promoted.
        """
        if (
            not result.is_ambiguous
            or ReasonCode.AMBIGUOUS_INCOMPLETE_EVIDENCE in result.reasons
        ):
            return result
        if len(result.candidates) < 2:
            return result
        top_two = result.candidates[:2]
        group_typed: list[CandidateSummary] = []
        for cand in top_two:
            if cand.pack_id is None or cand.entity_type is None:
                continue
            if cand.entity_id in result._rejected_ids:
                continue
            pack_types = self._runner.get_pack_group_types(pack_id=cand.pack_id)
            if cand.entity_type in pack_types:
                group_typed.append(cand)
        if len(group_typed) != 1:
            return result
        winner = group_typed[0]
        return result.model_copy(
            update={
                "status": ResolutionStatus.RESOLVED,
                "entity_id": winner.entity_id,
                "confidence": winner.confidence,
                "pack_id": winner.pack_id,
                # The preference decided this result, so no match tier explains
                # it, but a correction is always reported as fuzzy.
                "match_tier": reported_tier(
                    None, corrected=winner.is_spelling_correction
                ),
                "is_spelling_correction": winner.is_spelling_correction,
                "reasons": (ReasonCode.GROUP_PREFERENCE_TIEBREAK,),
            }
        )

    def _is_snapshot(self, pack_id: str | None, entity_id: str) -> bool:
        """Return True when the entity has ``attributes['snapshot'] = True``."""
        if pack_id is None:
            return self._runner.is_snapshot_entity(entity_id=entity_id)
        record = self._runner.store_for_domain(pack_id).get_entity(entity_id)
        return record is not None and bool(record.attributes.get("snapshot", False))
