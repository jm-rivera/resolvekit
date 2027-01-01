"""What the engine reads from one pack: its filters, codes and suggestions."""

from __future__ import annotations

import time
from collections.abc import Hashable
from datetime import date
from functools import cached_property, lru_cache
from typing import TYPE_CHECKING, Final, Literal

if TYPE_CHECKING:
    from resolvekit._core.engine.suggest_rank import NameRow, SuggestCandidate

from resolvekit._core._retrieval_health import record_retrieval_failure
from resolvekit._core.engine.interfaces import (
    CodeOwner,
    CodeQuery,
    Constraint,
    GroupConstraint,
)
from resolvekit._core.engine.loaded_groups import LoadedGroups
from resolvekit._core.engine.settle import Owner
from resolvekit._core.entity_types import has_type
from resolvekit._core.explain import NullTraceSink, TraceSink, emit_constraint_applied
from resolvekit._core.explain.helpers import emit_note, trace_enabled
from resolvekit._core.linking import BaseNormalizer, Normalizer
from resolvekit._core.linking.exact_code import check_deadline, lookup_exact_code
from resolvekit._core.linking.record_links import follow_successors
from resolvekit._core.linking.retired import RetiredRecords
from resolvekit._core.model import (
    CandidateSummary,
    MatchClass,
    MatchTier,
    Query,
    ReasonCode,
    ResolutionContext,
)
from resolvekit._core.model.query import _SpanContext
from resolvekit._core.registry import DomainPack, SuggestRules
from resolvekit._core.store import EntityStore
from resolvekit._core.store.interface import SuggestEntity
from resolvekit._core.store.store_view import StoreView
from resolvekit._core.util.normalization import fold_for_match, match_text

# Each entry can hold every ID of the pack.
_ADMITTED_CACHE_MAX: Final = 8

# Bound the number of per-runner fuzzy pools retained across filters and modes.
_SUGGEST_NAMES_CACHE_MAX: Final = 8

# Fuzzy suggestions that score every name before one of them builds an index.
# The index takes about as long to build as these scans.
_SUGGEST_SCANS_MAX: Final = 8


class PackRunner:
    """The filters, codes and suggestions of one pack.

    ``MultiPackRunner`` holds one for each pack and is the backend of a resolver.
    """

    def __init__(
        self,
        pack: DomainPack,
        store: EntityStore,
        *,
        groups: LoadedGroups,
        retired: RetiredRecords | None = None,
        code_normalizer: Normalizer | None = None,
    ) -> None:
        self.pack = pack
        self._pack_id = pack.pack_id
        self._store = store
        self.constraints = [
            constraint.with_groups(groups)
            if isinstance(constraint, GroupConstraint)
            else constraint
            for constraint in pack.constraints
            if constraint.applies_to(store)
        ]
        # The IDs that the filters of a context accept.
        self._admitted_ids: dict[Hashable, frozenset[str]] = {}
        # No check at registration requires a pack to have this attribute.
        self._suggest_rules = getattr(pack, "suggest_rules", None) or SuggestRules()
        self._code_normalizer = code_normalizer or BaseNormalizer()
        self._view = StoreView([(self._pack_id, store)], retired=retired)

    # Codes and filters

    def codes(
        self, query: Query, context: ResolutionContext, *, trace: TraceSink
    ) -> list[CodeOwner]:
        """Return the records that have the text as a code, if codes are matched."""
        if not self.pack.methods.codes:
            return []
        found = self._find_codes(query, context, trace)
        text = query.raw_text.strip()
        if not found and trace_enabled(trace) and not text.isupper():
            loud = query.model_copy(update={"raw_text": text.upper()})
            if self._find_codes(loud, context, trace):
                emit_note(
                    trace,
                    self._pack_id,
                    f"{text!r} is read as a code or short name only in capitals, as "
                    f"{text.upper()!r}. A code also matches with from_system=.",
                )
        return found

    def _find_codes(
        self, query: Query, context: ResolutionContext, trace: TraceSink
    ) -> list[CodeOwner]:
        def replacements(system: str, code: str) -> list[str]:
            return [eid for _, eid in self._view.owners_after_retirement(system, code)]

        owners = self.pack.find_codes(
            CodeQuery(
                query,
                context,
                self._store,
                replacements,
                say=lambda rule: emit_note(trace, self._pack_id, rule),
            )
        )
        if not owners or not isinstance(context, _SpanContext):
            return owners
        # parse() leaves out codes such as "AU" for Australia. A code counts in a
        # mention only if its owner has the type of a record that parse() found.
        types = self._store.entity_types_by_id({owner.entity_id for owner in owners})
        return [
            owner
            for owner in owners
            if types.get(owner.entity_id) in context.detected_types
        ]

    def exact_code_matches(
        self,
        system: str,
        value: str,
        context: ResolutionContext,
        *,
        shown: frozenset[str] | None = None,
        deadline: float | None,
        pad: bool,
        trace: TraceSink,
    ) -> tuple[list[tuple[str | None, str]], bool]:
        """Return the owners of a code, and whether the filters left none of them."""
        _, ids = lookup_exact_code(
            system,
            value,
            normalize=self._code_normalizer.normalize_code,
            lookup=self._view.lookup_code,
            deadline=deadline,
            pad=pad,
        )
        if shown is not None:
            ids = [entity_id for entity_id in ids if entity_id in shown]
        if ids:
            ids = follow_successors(ids, store=self._store, as_of=context.as_of)
        kept = self.retain(context, ids, deadline=deadline, trace=trace)
        return [(self._pack_id, eid) for eid in kept], bool(ids) and not kept

    def _active(self, context: ResolutionContext) -> list[Constraint]:
        return [one for one in self.constraints if one.is_active(context)]

    def retain(
        self,
        context: ResolutionContext,
        entity_ids: list[str],
        *,
        deadline: float | None = None,
        trace: TraceSink | None = None,
    ) -> list[str]:
        """Keep the IDs that every filter of *context* accepts, in their order.

        *trace* receives what each filter removed.

        Raises:
            TimeoutError: If *deadline* passes before every filter has run.
        """
        trace = trace or NullTraceSink()
        kept = set(entity_ids)
        for constraint in self._active(context):
            if not kept:
                break
            check_deadline(deadline)
            before, kept = kept, constraint.keep(context, kept, self._store)
            if trace_enabled(trace):
                emit_constraint_applied(
                    trace,
                    constraint.name,
                    filtered=len(before) - len(kept),
                    remaining=len(kept),
                    detail=constraint.why_excluded(context, before - kept, self._store),
                )
        return [entity_id for entity_id in entity_ids if entity_id in kept]

    def admits_all(self, context: ResolutionContext) -> bool:
        """Whether no filter can exclude an entity in *context*."""
        return not self._active(context)

    def admitted(self, context: ResolutionContext) -> frozenset[str]:
        """Return every stored ID that ``retain`` keeps."""
        # Without a date, the members of a group are those of today.
        key = (
            context.model_copy(update={"hints": {}})._cache_key(),
            date.today() if context.parent_ids else None,
        )
        found = self._admitted_ids.get(key)
        if found is None:
            entity_ids = self._store.all_entity_ids()
            for constraint in self._active(context):
                entity_ids = constraint.keep(context, entity_ids, self._store)
            found = self._admitted_ids[key] = frozenset(entity_ids)
            # Another thread may drop the same entries.
            for oldest in list(self._admitted_ids)[:-_ADMITTED_CACHE_MAX]:
                self._admitted_ids.pop(oldest, None)
        return found

    # What the pack holds and applies

    @cached_property
    def available_code_systems(self) -> frozenset[str]:
        """Return all code systems available in this pack's store."""
        return self._view.available_code_systems()

    def context_keys(self) -> frozenset[str]:
        """Return the fields of a context that this pack applies."""
        return frozenset().union(
            *(constraint.context_keys for constraint in self.constraints)
        )

    @cached_property
    def available_attributes(self) -> frozenset[str]:
        """Return the names of all entity attributes in this pack's store."""
        return self._view.available_attributes()

    @cached_property
    def name_languages(self) -> frozenset[str] | None:
        """Return the languages of the names in this pack, or None if unknown."""
        return self._view.name_languages()

    # Suggestions, which bypass the resolution pipeline

    @cached_property
    def _whole_names(self) -> dict[str, list[NameRow]]:
        """The names that match only as a whole, by their folded text."""
        names: dict[str, list[NameRow]] = {}
        for row in self._store._iter_whole_names():
            names.setdefault(match_text(row[0]), []).append(row)
        return names

    @cached_property
    def _suggest_names_cache(self):
        """Keep capped automatic pools separate from explicitly unbounded ones."""
        from resolvekit._core.engine.suggest_rank import (
            FUZZY_AUTO_MAX_NAMES,
            FuzzyNameIndex,
            collect_fuzzy_names,
        )

        store = self._store
        skipped = self._suggest_rules.skip_fuzzy_types

        def load(prefixes: frozenset[str] | None, auto: bool) -> list[NameRow] | None:
            if auto and prefixes is not None:
                # Without a type to look for, the store would read every name.
                prefixes = frozenset(p for p in prefixes if not has_type(p, skipped))
                if not prefixes:
                    return []
            try:
                return collect_fuzzy_names(
                    store.iter_suggest_names(
                        entity_type_prefixes=prefixes,
                        entity_type_exclude_prefixes=skipped if auto else None,
                    ),
                    FUZZY_AUTO_MAX_NAMES if auto else None,
                )
            except NotImplementedError:
                return []

        @lru_cache(maxsize=_SUGGEST_NAMES_CACHE_MAX)
        def pool(prefixes: frozenset[str] | None, auto: bool):
            # An empty list means no retrieval is possible (empty or over cap).
            # None means we haven't checked, so skipping the work is a timeout.
            names: list[NameRow] | None = None
            choices: list[str] = []
            index: FuzzyNameIndex | None = None
            reads = 0

            def get(
                deadline: float | None,
            ) -> tuple[list[NameRow], list[str], FuzzyNameIndex | None]:
                nonlocal names, choices, index, reads
                if deadline is not None and time.monotonic() >= deadline:
                    if names is None or names:
                        record_retrieval_failure(ReasonCode.TIMEOUT)
                    return [], [], None
                if names is None:
                    loaded = load(prefixes, auto) or []
                    choices = [row[0] for row in loaded]
                    names = loaded
                reads += 1
                # The index is still partly built while queries use it, and a scan is
                # the safer way to meet a deadline.
                if deadline is not None:
                    return names, choices, None
                # A larger pool takes seconds to index, which one query would wait for.
                if (
                    index is None
                    and reads > _SUGGEST_SCANS_MAX
                    and 0 < len(names) <= FUZZY_AUTO_MAX_NAMES
                ):
                    index = FuzzyNameIndex(choices)
                return names, choices, index

            return get

        return pool

    def _suggest_literals(
        self,
        *,
        query_norm: str,
        top_k: int,
        entity_type_prefixes: frozenset[str] | None,
        deadline: float | None,
    ) -> dict[str, SuggestCandidate]:
        """Return this pack's literal candidates by entity ID, unsorted.

        ``top_k`` sizes the retrieval pool. The result can hold more entries.
        """
        from resolvekit._core.engine import suggest_rank

        store = self._store
        if not fold_for_match(query_norm) or entity_type_prefixes == frozenset():
            return {}

        try:
            entities = self._read_literals(
                store,
                query_norm,
                entity_type_prefixes,
                pool=min(max(top_k * 5, 50), 500),
                deadline=deadline,
            )
        except TimeoutError:
            record_retrieval_failure(ReasonCode.TIMEOUT)
            return {}

        # The search does not find a name that matches only as a whole.
        query_text = match_text(query_norm)
        for entity_id in {row[1] for row in self._whole_names.get(query_text, ())}:
            if (record := store.get_entity(entity_id)) is not None:
                entities[entity_id] = SuggestEntity.from_record(record, with_names=True)

        typed = suggest_rank.typed_text(query_norm)
        candidates: dict[str, SuggestCandidate] = {}
        for entity_id, entity in entities.items():
            if not has_type(entity.entity_type, entity_type_prefixes):
                continue
            item = suggest_rank.lexical_candidate(
                entity_id,
                entity,
                query_text,
                typed=typed,
                ranked=has_type(entity.entity_type, self._suggest_rules.ranked_types),
                pack_id=self._pack_id,
                store=store,
            )
            if item is not None:
                candidates[entity_id] = item
        return candidates

    def _suggested_code(self, owner: Owner, code: str) -> SuggestCandidate | None:
        """Return the owner of *code* as a suggestion that the whole text matches."""
        from resolvekit._core.engine import suggest_rank

        store = self._store
        record = store.get_entity(owner.entity_id)
        if record is None:
            return None
        entity = SuggestEntity.from_record(record, with_names=False)
        return suggest_rank.SuggestCandidate(
            entity_id=owner.entity_id,
            match_class=MatchClass.EXACT_PREFIX,
            exact_match=True,
            typo_count=0,
            prominence=entity.prominence,
            name_kind_rank=suggest_rank.name_kind_rank("abbr"),
            matched_value_norm=code.casefold(),
            match_score=None,
            pack_id=self._pack_id,
            entity_type=entity.entity_type,
            canonical_name=entity.canonical_name,
            matched_value=code,
            ranked=has_type(entity.entity_type, self._suggest_rules.ranked_types),
            ended=suggest_rank.has_ended(entity),
            is_code=True,
            _store=store,
        )

    def _suggested_name(
        self,
        named: CandidateSummary,
        text: str,
        fuzzy: Literal["auto", "always", "never"],
    ) -> SuggestCandidate | None:
        """Return an answer of ``resolve()`` to *text* as a suggestion.

        Returns None for a misspelt name that *fuzzy* leaves out.
        """
        from resolvekit._core.engine import suggest_rank

        store = self._store
        record = store.get_entity(named.entity_id)
        if record is None:
            return None
        entity = SuggestEntity.from_record(record, with_names=False)
        name = named.top_evidence[0].matched_value if named.top_evidence else None
        name = name or entity.canonical_name or named.entity_id
        corrected = named.match_tier is MatchTier.FUZZY
        score = None
        if corrected:
            skipped = self._suggest_rules.skip_fuzzy_types
            if fuzzy == "never" or (
                fuzzy == "auto" and has_type(entity.entity_type, skipped)
            ):
                return None
            from rapidfuzz import fuzz

            score = fuzz.partial_ratio(match_text(text), match_text(name))
        return suggest_rank.SuggestCandidate(
            entity_id=named.entity_id,
            match_class=MatchClass.FUZZY if corrected else MatchClass.EXACT_PREFIX,
            exact_match=named.match_tier
            in (MatchTier.EXACT_CODE, MatchTier.EXACT_NAME),
            typo_count=int(corrected),
            prominence=entity.prominence,
            name_kind_rank=suggest_rank.name_kind_rank("alias"),
            matched_value_norm=name.casefold(),
            match_score=score,
            pack_id=self._pack_id,
            entity_type=entity.entity_type,
            canonical_name=entity.canonical_name,
            matched_value=name,
            ranked=has_type(entity.entity_type, self._suggest_rules.ranked_types),
            ended=suggest_rank.has_ended(entity),
            _store=store,
        )

    @staticmethod
    def _read_literals(
        store: EntityStore,
        query_norm: str,
        entity_type_prefixes: frozenset[str] | None,
        *,
        pool: int,
        deadline: float | None,
    ) -> dict[str, SuggestEntity]:
        """Return the entities with a name that may hold the query, and those names.

        Raises:
            TimeoutError: If *deadline* passes before the names are read.
        """
        covers_infix = store._suggest_prefix_covers_infix
        if covers_infix:
            entities = store._suggest_matches(
                query_norm, entity_type_prefixes, pool, deadline=deadline
            )
            if entities is not None:
                return entities
        check_deadline(deadline)
        hits = store._search_suggest_prefix(
            query_norm, entity_type_prefixes, pool, deadline=deadline
        )
        if not covers_infix:
            if deadline is not None and time.monotonic() >= deadline:
                record_retrieval_failure(ReasonCode.TIMEOUT)
            else:
                hits = [
                    *hits,
                    *store.search_token_infix(
                        query_norm,
                        entity_type_prefixes=entity_type_prefixes,
                        limit=pool,
                    ),
                ]
        return store._suggest_entities(
            list(dict.fromkeys(hit[0] for hit in hits)), query_norm, deadline=deadline
        )

    def _suggest_fuzzy(
        self,
        literals: dict[str, SuggestCandidate],
        *,
        query_norm: str,
        top_k: int,
        entity_type_prefixes: frozenset[str] | None,
        fuzzy: Literal["auto", "always", "never"],
        deadline: float | None,
    ) -> list[SuggestCandidate]:
        """Add fuzzy candidates to *literals* when they can reach the top ``top_k``.

        Every literal match ranks ahead of every fuzzy one, so ``top_k`` literal
        entities leave nothing for fuzzy matching to add, even for ``"always"``.

        Returns:
            Every candidate, sorted.
        """
        from resolvekit._core.engine import suggest_rank

        candidates = dict(literals)
        store = self._store
        if (
            store is not None
            and fold_for_match(query_norm)
            and entity_type_prefixes != frozenset()
            and len(literals) < top_k
            and fuzzy != "never"
        ):
            names, choices, index = self._suggest_names_cache(
                entity_type_prefixes, fuzzy == "auto"
            )(deadline)
            if names and deadline is not None and time.monotonic() >= deadline:
                record_retrieval_failure(ReasonCode.TIMEOUT)
                names = []
            query_text = match_text(query_norm)
            best: dict[str, suggest_rank.FuzzyMatch] = {}
            matches = suggest_rank.fuzzy_matches(
                query_norm,
                names,
                limit=suggest_rank.SUGGEST_FUZZY_POOL_SIZE,
                choices=choices,
                index=index,
            )
            close = [
                match
                for match in matches
                if suggest_rank.is_misspelt_name(query_text, match.row[0])
            ]
            if names:
                close += suggest_rank.misspelt_whole_names(
                    query_text, self._whole_names
                )
            for match in close:
                entity_id = match.row[1]
                # A literal match always outranks a fuzzy one for the same entity.
                if entity_id in literals:
                    continue
                current = best.get(entity_id)
                if current is None or match.rank() < current.rank():
                    best[entity_id] = match
            # Typos rank ahead of prominence, so read entities in typo order and
            # stop once the ones read fill the free places.
            ranked = sorted(best.values(), key=lambda match: match.typo_count)
            start = 0
            while start < len(ranked) and len(candidates) < top_k:
                end = min(start + top_k - len(candidates), len(ranked))
                last_typo_count = ranked[end - 1].typo_count
                while end < len(ranked) and ranked[end].typo_count == last_typo_count:
                    end += 1
                batch = sorted(match.row[1] for match in ranked[start:end])
                for entity_id, entity in store._suggest_entities(batch).items():
                    if has_type(entity.entity_type, entity_type_prefixes):
                        candidates[entity_id] = best[entity_id].candidate(
                            prominence=entity.prominence,
                            pack_id=self._pack_id,
                            entity_type=entity.entity_type,
                            canonical_name=entity.canonical_name,
                            ranked=has_type(
                                entity.entity_type, self._suggest_rules.ranked_types
                            ),
                            ended=suggest_rank.has_ended(entity),
                            store=store,
                        )
                start = end

        return sorted(candidates.values(), key=suggest_rank.sort_key)
