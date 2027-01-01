"""Org decision policy - ambiguity-aware."""

from collections.abc import Sequence
from typing import override
from weakref import WeakKeyDictionary

from resolvekit._core.engine.decision import ThresholdDecisionPolicy
from resolvekit._core.engine.name_lookup import corrects_chinese, names_with_parts
from resolvekit._core.engine.tier_utils import (
    SEARCH_TIERS,
    derive_candidate_match_tier,
    is_spelling_correction,
    sole_exact_match,
)
from resolvekit._core.explain import TraceSink
from resolvekit._core.model import (
    Candidate,
    ConstraintRole,
    EntityRecord,
    Query,
    ReasonCode,
    ResolutionContext,
    ResolutionResult,
    ResolutionStatus,
)
from resolvekit._core.store import EntityStore
from resolvekit._core.util.name_forms import name_and_short_name
from resolvekit._core.util.name_words import (
    identifies_each_time,
    identifies_owner,
    identifying_words,
    is_whole_name,
    names_only_the_owner,
    starts_name,
    without_end_bracket,
)
from resolvekit._packs.org._acronym import is_acronym_like
from resolvekit._packs.org._company import is_known_by_first_words, names_for
from resolvekit._packs.org._donor import (
    agency_donor,
    context_names_donor,
    donors_by_word,
    home_country,
    is_country,
)
from resolvekit._packs.org._national_names import needs_country
from resolvekit._shared.sources.other_meanings import has_other_meaning

_NATIONAL_TYPES = frozenset({"org.government_organization", "org.political_party"})
DEFAULT_SCORE_THRESHOLD = 0.7
# Those of the OECD's lists, in which most of the words of a name may identify it.
_LANGUAGES = frozenset({"en", "fr"})
DEFAULT_MIN_GAP = 0.1
ACRONYM_MIN_GAP = 0.15  # Stricter gap for acronym queries
DEFAULT_MAX_CANDIDATES = 5


class OrgDecisionPolicy(ThresholdDecisionPolicy):
    """Decision policy for org resolution.

    Key differences from geo:
    - Acronym queries require higher gap to resolve
    - Parent org context can break ties
    - A sole exact match beats rivals found only by text search
    - More conservative on ambiguous results
    """

    def __init__(
        self,
        score_threshold: float = DEFAULT_SCORE_THRESHOLD,
        min_gap: float = DEFAULT_MIN_GAP,
        acronym_min_gap: float = ACRONYM_MIN_GAP,
        max_candidates: int = DEFAULT_MAX_CANDIDATES,
    ):
        super().__init__(
            score_threshold=score_threshold,
            min_gap=min_gap,
            gap_inclusive=True,
            max_candidates=max_candidates,
        )
        self._acronym_gap = acronym_min_gap
        self._donors: WeakKeyDictionary[EntityStore, dict[str, set[str]]] = (
            WeakKeyDictionary()
        )

    @override
    def _effective_gap(self, query: Query, candidates: list[Candidate]) -> float:
        """Use stricter gap for acronym-like queries."""
        if is_acronym_like(query.normalized.original):
            return self._acronym_gap
        return super()._effective_gap(query, candidates)

    @override
    def _text_identifies(
        self,
        text: str,
        entity: EntityRecord,
        *,
        typed: str,
        context: ResolutionContext,
        store: EntityStore,
    ) -> bool:
        """Refuse "Aviation" for an aviation agency, and accept "Samsung".

        A listed ordinary word or first name has to be the whole name, except in the
        caller's own data: "first" is not First Abu Dhabi Bank, and "Apple" is Apple Inc.

        A company is known by the first words of its name. "Canon Ltd" may be Canon,
        but "World Bank Ltd" is not the World Bank. A bracket at the end of a name
        holds an acronym or a remark, and may be left out. The name of a body that
        follows its owner's may not, except in the caller's own data. The names of
        national agencies have a description there: "Caixa Geral de Depósitos -
        Portuguese Public Bank".

        A national agency needs a word that no agency of another donor country has, as
        in "Croatian Civil Aviation", or its whole name. "National Development Bank"
        could be the bank of any country. When the context has another country, it needs
        both. When it has the agency's own country, a word may also be missing inside the
        name: "Ministry for Development Cooperation" is the Federal Ministry for Economic
        Cooperation and Development.
        """
        if corrects_chinese(typed, text):
            return False
        stored = names_with_parts(entity, _LANGUAGES)
        names = names_for(typed, list(stored), entity.entity_type)
        if has_other_meaning(text) and not any(
            is_whole_name(text, without_end_bracket(name))
            or entity.entity_id in store.lookup_user_name_exact(name)
            for name in names
        ):
            return False
        donor = agency_donor(entity.entity_id)
        is_national = donor is not None and donor.isalpha()
        forms = [
            (form, stored[name])
            for name in names
            if is_national
            or not names_only_the_owner(text, name)
            or entity.entity_id in store.lookup_user_name_exact(name)
            for form in (name, without_end_bracket(name))
        ]
        in_own_country = is_national and context_names_donor(donor, context)
        if is_national and not in_own_country:
            words = identifying_words(text)
            # "KfW Bankengruppe (KfW banking group)" has a whole name in the bracket too.
            forms += [
                (part, True)
                for name in names
                for part in name_and_short_name(name) or ()
            ]
            donors = self._donors_by_word(store)
            is_named = any(donors.get(word) == {donor} for word in words)
            if context.country and not is_named:
                return False
            if context.country or not is_named:
                forms = [(form, False) for form, _ in forms]
        by_first_words = is_known_by_first_words(entity)

        def identifies(part: str) -> bool:
            return (
                by_first_words and any(starts_name(part, name) for name in names)
            ) or any(
                identifies_owner(
                    part, form, in_full=not may_be_part, with_gaps=in_own_country
                )
                for form, may_be_part in forms
            )

        return identifies_each_time(text, identifies)

    @override
    def _is_elsewhere(self, entity_id: str, context: ResolutionContext) -> bool:
        """Whether an entity is a national agency of another country."""
        donor = agency_donor(entity_id)
        return (
            bool(context.country)
            and donor is not None
            and donor.isalpha()
            and not context_names_donor(donor, context)
        )

    @override
    def _is_foreign(self, entity: EntityRecord, context: ResolutionContext) -> bool:
        """Whether an agency or party belongs to another country.

        A company can be active in many countries.
        """
        country = home_country(entity)
        return (
            entity.entity_type in _NATIONAL_TYPES
            and country is not None
            and not context_names_donor(country, context)
        )

    @override
    def _lacks_country(
        self,
        texts: Sequence[str],
        entity: EntityRecord,
        *,
        context: ResolutionContext,
        store: EntityStore,
    ) -> bool:
        """Whether an agency or party matches only by a name that needs its country.

        "Ministry of Commerce" and "Green Party" are such names, in full or in part. A
        name in the caller's own data is not.
        """
        country = home_country(entity)
        if country is None or context_names_donor(country, context):
            return False
        if any(
            entity.entity_id in store.lookup_user_name_exact(text) for text in texts
        ):
            return False
        if any(needs_country(country, text) for text in texts):
            return True
        names = {entity.canonical_name, *(name.value for name in entity.names)}
        needing = {name for name in names if needs_country(country, name)}
        return any(
            identifies_owner(text, name) for text in texts for name in needing
        ) and not any(
            identifies_owner(text, name, in_full=True)
            for text in texts
            for name in names - needing
        )

    def _donors_by_word(self, store: EntityStore) -> dict[str, set[str]]:
        donors = self._donors.get(store)
        if donors is None:
            donors = self._donors[store] = donors_by_word(store)
        return donors

    @override
    def _tiebreak(
        self,
        candidates: list[Candidate],
        context: ResolutionContext,
        gap: float,
    ) -> tuple[Candidate, ReasonCode] | None:
        """Break a tie by parent org context, then by country, then by match tier.

        Parent context: the only close candidate with a passing PARENT_SCOPE
        constraint wins with PARENT_CONTEXT_TIEBREAK.

        Country: when every close candidate with the name is an OECD agency, the
        only one of the caller's country wins with its own match reason.

        Match tier: when exactly one close candidate matched a code or name
        exactly and every other close candidate came only from full-text or
        fuzzy search, the exact match wins with its own match reason. Fuzzy
        scoring rates a name that contains the query as a near-perfect match,
        so "IsDB" scores 0.85 against "IsDB Group Science Technology and
        Innovation" and would otherwise tie the bank whose alias is "IsDB". A
        national OECD agency wins this way only when the context names its
        donor or the text is stored as its acronym ("Sida"): its other names
        ("Government", "Ministry of Foreign Affairs") identify it only within
        that country.
        """
        top_score = candidates[0].scores.calibrated_score
        close_candidates = [
            c for c in candidates if top_score - c.scores.calibrated_score < gap
        ]

        if context.parent_ids:
            with_parent = [
                c for c in close_candidates if self._has_parent_match(c, context)
            ]
            if len(with_parent) == 1:
                return with_parent[0], ReasonCode.PARENT_CONTEXT_TIEBREAK

        agency = _agency_of_country(close_candidates, context)
        if agency is not None:
            return agency, self._resolved_reason(agency)

        winner = _sole_exact_match(close_candidates, context)
        if winner is None:
            return None
        return winner, self._resolved_reason(winner)

    def decide(
        self,
        query: Query,
        context: ResolutionContext,
        candidates: list[Candidate],
        trace: TraceSink,
    ) -> ResolutionResult:
        """Delegate to base, then add the reason and donor other packs rely on.

        An ambiguous acronym query gets its own reason. A match on national
        agencies of one donor records that country, because "Russia" names the
        country before the agency reported under its name.
        """
        result = super().decide(query, context, candidates, trace)

        if (
            result.status == ResolutionStatus.AMBIGUOUS
            and is_acronym_like(query.normalized.original)
            and result.reasons == (ReasonCode.AMBIGUOUS_LOW_GAP,)
        ):
            result = ResolutionResult(
                status=result.status,
                entity_id=result.entity_id,
                score=result.score,
                candidates=result.candidates,
                reasons=(ReasonCode.ACRONYM_MATCH_AMBIGUOUS,),
            )

        donor = _sole_donor(candidates)
        if donor is not None:
            result._named_after = f"country/{donor}"
        return result

    def _has_parent_match(
        self, candidate: Candidate, context: ResolutionContext
    ) -> bool:
        """Check if candidate has a PARENT_SCOPE constraint that passed."""
        if not context.parent_ids:
            return False
        return any(
            co.role == ConstraintRole.PARENT_SCOPE and co.passed is True
            for co in candidate.constraint_outcomes
        )


def _carries_name(candidate: Candidate) -> bool:
    """Whether a name or code matched, as typed or with its spelling corrected.

    Text-search hits do not, since they do not carry the queried name.
    """
    return derive_candidate_match_tier(
        candidate
    ) not in SEARCH_TIERS or is_spelling_correction(candidate)


def _agency_of_country(
    candidates: list[Candidate], context: ResolutionContext
) -> Candidate | None:
    """The one agency of the caller's country, when only agencies have the name."""
    if not context.country:
        return None
    named = [(c, agency_donor(c.entity_id)) for c in candidates if _carries_name(c)]
    if any(donor is None for _, donor in named):
        return None
    own = [c for c, donor in named if donor and is_country(donor, context.country)]
    return own[0] if len(own) == 1 else None


def _sole_donor(candidates: list[Candidate]) -> str | None:
    """The country code of the one donor behind every name match, if any."""
    donors = {
        agency_donor(candidate.entity_id)
        for candidate in candidates
        if _carries_name(candidate)
    }
    if len(donors) != 1:
        return None
    donor = donors.pop()
    return donor if donor is not None and donor.isalpha() else None


def _sole_exact_match(
    candidates: list[Candidate], context: ResolutionContext
) -> Candidate | None:
    """The one exact match among *candidates* when all others are search hits.

    A national OECD agency qualifies only when *context* names its donor, or when the
    text is stored as its acronym.
    """
    exact = sole_exact_match(candidates)
    if exact is None:
        return None
    donor = agency_donor(exact.entity_id)
    if (
        donor is not None
        and donor.isalpha()
        and not context_names_donor(donor, context)
        and not any(ev.matched_field == "name.acronym" for ev in exact.sources)
    ):
        return None
    return exact
