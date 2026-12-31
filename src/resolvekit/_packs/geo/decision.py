"""Geo decision policy."""

from typing import override

from resolvekit._core.engine.decision import ThresholdDecisionPolicy
from resolvekit._core.engine.name_lookup import corrects_chinese, names_with_parts
from resolvekit._core.engine.tier_utils import is_literal_exact, spelling_correction
from resolvekit._core.explain import TraceSink
from resolvekit._core.explain.helpers import emit_constraint_applied, emit_decision
from resolvekit._core.model import (
    Candidate,
    EntityRecord,
    MatchTier,
    Query,
    ReasonCode,
    ResolutionContext,
    ResolutionResult,
    ResolutionStatus,
)
from resolvekit._core.store import EntityStore
from resolvekit._core.util.name_words import (
    adds_legal_form,
    ends_in_name,
    identifies_each_time,
    identifies_owner,
)
from resolvekit._core.util.normalization import without_accents
from resolvekit._packs._places import GROUP_TYPES
from resolvekit._packs.geo.extractor import GEO_HIERARCHY_RANK
from resolvekit._packs.geo.scoring import is_acronym_shaped
from resolvekit._packs.geo.sources.folded_name import FOLDED_NAME_SOURCE


def _canonical_hit(c: Candidate) -> bool:
    return any(
        e.matched_field == "name.canonical" and e.match_tier == MatchTier.EXACT_NAME
        for e in c.sources
    )


def _unaccented_hit(c: Candidate) -> bool:
    return any(e.source_name == FOLDED_NAME_SOURCE for e in c.sources)


def _without_similar_leaders(
    candidates: list[Candidate], trace: TraceSink
) -> list[Candidate]:
    """Drop those that outrank every owner of the text without being one.

    A similar place that ranks below an owner stays, because it can show that the
    text is ambiguous: "Middle East" is a region and part of the name of a group. So
    does one with the text as its name but for accents.
    """
    best = max(
        (c.scores.calibrated_score for c in candidates if is_literal_exact(c)),
        default=None,
    )
    if best is None:
        return candidates
    kept = [
        c
        for c in candidates
        if c.scores.calibrated_score < best or is_literal_exact(c) or _unaccented_hit(c)
    ]
    if len(kept) < len(candidates):
        emit_constraint_applied(
            trace,
            "geo_similar_place",
            filtered=len(candidates) - len(kept),
            remaining=len(kept),
        )
    return kept


def _hierarchy_rank(candidate: Candidate) -> float | None:
    """Geo hierarchy rank of a candidate, or None when unavailable."""
    features = candidate.features
    return getattr(features, "hierarchy_rank", None) if features is not None else None


# Decision policy defaults
DEFAULT_SCORE_THRESHOLD = 0.7
# The gap is between calibrated scores. It was set from a Platt calibration fit on
# the full geo tier mix.
DEFAULT_MIN_GAP = 0.07
DEFAULT_MAX_CANDIDATES = 5

# Strong early accept threshold for exact code matches
EXACT_CODE_MIN_SCORE = 0.9

_CITY_RANK = GEO_HIERARCHY_RANK["geo.city"]

# Lower min_gap for city/admin2 ties. A dominant city (prominence 1.0) has a
# calibrated gap of about 0.034 over an obscure namesake (prominence 0.0), so it
# resolves at 0.03. Pairs of equal prominence (gap about 0) and near-equal cities
# (gap about 0.004) stay AMBIGUOUS.
CITY_ADMIN_MIN_GAP = 0.03

# Prominence of a well-known place. About 700 cities and 700 provinces have it.
_WELL_KNOWN = 0.2


# Kinds of administrative area, without accents. People leave them out, as in
# "Chernihiv" for Chernihiv Oblast. "City" and "island" are not here, because "Kansas"
# is not Kansas City. Chosen from the first and last words of the names in geo.admin1
# and geo.cities.
_AREA_KINDS_BY_LANGUAGE = {
    "en": "autonomous canton county department district division governorate "
    "municipality parish prefecture province region state statistical territory "
    "township voivodeship",
    "es, pt": "autonoma autonomo comunidad condado departamento distrito estado "
    "gobernacion municipalidad municipio parroquia prefectura provincia",
    "fr": "comte departement gouvernorat municipalite",
    "de": "bezirk gemeinde gespanschaft gouvernement kanton komitat kreis landkreis "
    "munizip prafektur provinz woiwodschaft",
    "sv, da": "distrikt lan",
    "Slavic languages": "kraj krai oblast obcina okrug opstina raion rajon rayon",
    "lv": "novads",
}
_AREA_KINDS = frozenset(" ".join(_AREA_KINDS_BY_LANGUAGE.values()).split())
_WHOLE_NAME_TYPES = GROUP_TYPES | {"geo.country"}


def _first_letter(text: str) -> str:
    """Return the first letter or digit, in small letters and without its accent."""
    plain = without_accents(text).casefold()
    return next((char for char in plain if char.isalnum()), "")


def _exact_code_hit(candidate: Candidate) -> bool:
    return any(e.match_tier == MatchTier.EXACT_CODE for e in candidate.sources)


# Places whose governments give aid, so that data lists an agency under their name.
# A town that shares an agency's acronym, such as Seco, is a coincidence.
_GOVERNED_RANKS = frozenset(
    GEO_HIERARCHY_RANK[kind] for kind in ("geo.country", "geo.admin1")
)


class GeoDecisionPolicy(ThresholdDecisionPolicy):
    """Decision policy for geographic entity resolution.

    Early accept rules (candidates pre-filtered for hard constraint violations):
    - Exact code match with score >= 0.9
    - Fuzzy match with score >= threshold and clear winner gap

    Standard resolution:
    - Accept if score >= threshold and gap to runner-up >= min_gap
    - AMBIGUOUS if gap to runner-up < min_gap (e.g., "Springfield")
    - NO_MATCH if score < threshold

    City/admin2 ties use ``city_admin_min_gap`` (lower than ``min_gap``) so that
    a genuinely dominant city (high prominence) can resolve over an obscure
    same-named peer while equal-prominence pairs still stay AMBIGUOUS.
    """

    def __init__(
        self,
        score_threshold: float = DEFAULT_SCORE_THRESHOLD,
        min_gap: float = DEFAULT_MIN_GAP,
        max_candidates: int = DEFAULT_MAX_CANDIDATES,
        exact_code_min_score: float = EXACT_CODE_MIN_SCORE,
        city_admin_min_gap: float = CITY_ADMIN_MIN_GAP,
    ) -> None:
        super().__init__(
            score_threshold=score_threshold,
            min_gap=min_gap,
            gap_inclusive=True,
            max_candidates=max_candidates,
        )
        self._exact_code_min_score = exact_code_min_score
        self._city_admin_min_gap = city_admin_min_gap

    @property
    @override
    def early_accept_description(self) -> str:
        return (
            f"An eligible exact code can resolve first at a score of "
            f"{self._exact_code_min_score:g} or higher"
        )

    @override
    def decide(
        self,
        query: Query,
        context: ResolutionContext,
        candidates: list[Candidate],
        trace: TraceSink,
    ) -> ResolutionResult:
        """Return AMBIGUOUS for a name collision, else decide as usual.

        A place whose name equals the query without its accents collides with a
        country whose name is one typing error away. Either may be meant. In
        capitals the place may be refused, and then the country is no answer.

        A local collision is a shared exact admin5 name, a scoped canonical name
        shared by an equal-rank rival, or an unrated alias that would displace
        a canonical name (see ``_local_name_collision``). The candidates are
        listed with canonical-name hits first.

        A code collides when it belongs to several entities, such as "76", which
        is Brazil in ISO 3166 and Norway in the railway codes. The source reads
        ISO codes in their standard form first, so "076" is Brazil. An owner that
        ranks above the others in the hierarchy wins, so "ALA" is the country and
        not the Finnish region with the same code.

        A place that is only close to the text gives way to those that have it as a
        name or code, so "Merlin" is not Berlin where several places are Merlin.
        """
        candidates = _without_similar_leaders(candidates, trace)
        refused = self._refused_place(query, candidates)
        if refused is not None:
            emit_decision(trace, refused.status)
            return refused
        if len(candidates) > 1 and self._accent_or_typo(candidates):
            return self._ambiguous(candidates, trace)
        if len(candidates) > 1 and self._local_name_collision(candidates, context):
            ranked = sorted(
                candidates,
                key=lambda c: (_canonical_hit(c), c.scores.calibrated_score),
                reverse=True,
            )
            return self._ambiguous(ranked, trace)
        if self._shared_code(candidates, context):
            ranked = sorted(
                candidates, key=lambda c: c.scores.calibrated_score, reverse=True
            )
            return self._ambiguous(ranked, trace)
        result = super().decide(query, context, candidates, trace)
        result._is_governed = any(
            candidate.entity_id == result.entity_id
            and _hierarchy_rank(candidate) in _GOVERNED_RANKS
            for candidate in candidates
        )
        return result

    @override
    def _effective_gap(self, query: Query, candidates: list[Candidate]) -> float:
        """Use a lower gap when all candidates are city or admin2 entities."""
        if self._all_city_admin(candidates):
            return self._city_admin_min_gap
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
        """Refuse part of a name, such as the "Santa" of "Santa Sede".

        A bracket is part of the name, because the group "Middle East (DAC)" has
        other members than the region "Middle East". A legal form does not belong to
        the name of a group. The kind of a smaller area may be left out, so
        "Chernihiv" is Chernihiv Oblast.
        """
        entity_type = entity.entity_type
        is_group = entity_type in GROUP_TYPES
        if is_group and corrects_chinese(typed, text):
            return False
        own = {name.lang for name in entity.names if name.lang}
        stored = names_with_parts(entity, {"en"} if is_group else own)
        names = list(stored)
        if is_group:
            # The "Asa" of "Southern Asa" is corrected to a word of the name, "Asia".
            names = [
                name
                for name in names
                if not adds_legal_form(typed, name) or ends_in_name(text, name)
            ]
        kinds = () if entity_type in _WHOLE_NAME_TYPES else _AREA_KINDS

        def is_shared(name: str) -> bool:
            owners = store.entity_types_by_id(set(store.lookup_name_exact(name)))
            return any(
                owner != entity.entity_id and owner_type == entity_type
                for owner, owner_type in owners.items()
            )

        return identifies_each_time(
            text,
            lambda part: any(
                identifies_owner(part, name, kinds=kinds, in_full=not stored[name])
                for name in names
            ),
            is_shared=is_shared,
        )

    @override
    def _doubts_correction(self, typed: str, candidate: Candidate) -> bool:
        """Doubt a small place with two wrong letters, one of them the first.

        No list has every town, and few people mistype the first letter. So
        "Karlsfeld", which the data lack, is not corrected to Alsfeld. A well-known
        place is more likely to be meant: "Kapetown" is Cape Town.
        """
        rank = _hierarchy_rank(candidate)
        correction = spelling_correction(candidate)
        if correction is None or rank is None or rank > _CITY_RANK:
            return False
        prominence = getattr(candidate.features, "candidate_prominence", None) or 0.0
        if prominence >= _WELL_KNOWN:
            return False
        first = _first_letter(typed)
        return correction.edits > 1 and all(
            _first_letter(text) != first for text in correction.texts
        )

    def _ambiguous(self, ranked: list[Candidate], trace: TraceSink) -> ResolutionResult:
        result = ResolutionResult(
            status=ResolutionStatus.AMBIGUOUS,
            candidates=self._make_summaries(ranked),
            reasons=(ReasonCode.AMBIGUOUS_LOW_GAP,),
        )
        emit_decision(trace, result.status)
        return result

    def _accent_or_typo(self, candidates: list[Candidate]) -> bool:
        likely = [
            c for c in candidates if c.scores.calibrated_score >= self._score_threshold
        ]
        unaccented = [_unaccented_hit(c) for c in likely]
        return any(unaccented) and not all(unaccented)

    def _refused_place(
        self, query: Query, candidates: list[Candidate]
    ) -> ResolutionResult | None:
        """Return NO_MATCH when capitals rule out every place with the name.

        "ALMERIA" is refused as Almería, since it may be an acronym. That does
        not make it a mistyped Algeria, so the places are listed first. The same
        holds for names that need no accents: "AMMAN" is no mistyped Ajman.
        """
        if not is_acronym_shaped(query.normalized.original):
            return None
        places = [c for c in candidates if _unaccented_hit(c) or is_literal_exact(c)]
        if not places or any(
            c.scores.calibrated_score >= self._score_threshold for c in places
        ):
            return None
        refused = {c.entity_id for c in places}
        others = [c for c in candidates if c.entity_id not in refused]
        return ResolutionResult(
            status=ResolutionStatus.NO_MATCH,
            score=places[0].scores.calibrated_score,
            candidates=self._make_summaries([*places, *others]),
            reasons=(ReasonCode.BELOW_THRESHOLD,),
        )

    def _local_name_collision(
        self, candidates: list[Candidate], context: ResolutionContext
    ) -> bool:
        top = max(candidates, key=lambda c: c.scores.calibrated_score)
        rank = _hierarchy_rank(top)
        if (
            top.scores.calibrated_score < self._score_threshold
            or rank is None
            or rank > _CITY_RANK
            or self._early_accept(top, candidates) is not None
        ):
            return False

        # Multiple exact village names cannot be disambiguated by a
        # better-scoring fuzzy match or an arbitrary prominence gap.
        if (
            rank == GEO_HIERARCHY_RANK["geo.admin5"]
            and len(
                {
                    c.entity_id
                    for c in candidates
                    if _hierarchy_rank(c) == rank and _canonical_hit(c)
                }
            )
            > 1
        ):
            return True

        unrated = (
            any(
                e.matched_field == "name.alias" and e.match_tier == MatchTier.EXACT_NAME
                for e in top.sources
            )
            and getattr(top.features, "candidate_prominence", None) is None
        )
        scoped = bool(context.parent_ids and context.entity_types) and _canonical_hit(
            top
        )
        if not (unrated or scoped):
            return False
        return any(
            c.entity_id != top.entity_id
            and c.scores.calibrated_score >= self._score_threshold
            and (other_rank := _hierarchy_rank(c)) is not None
            and other_rank <= _CITY_RANK
            and (unrated or other_rank == rank)
            and _canonical_hit(c)
            for c in candidates
        )

    def _all_city_admin(self, candidates: list[Candidate]) -> bool:
        """Return True when every candidate is a city or admin2-and-below entity."""
        for c in candidates:
            rank = _hierarchy_rank(c)
            if rank is None or rank > _CITY_RANK:
                return False
        return True

    def _shared_code(
        self, candidates: list[Candidate], context: ResolutionContext
    ) -> bool:
        """Return True when several entities own the code and none outranks the rest."""
        owners = sorted(
            (c for c in candidates if _exact_code_hit(c)),
            key=lambda c: c.scores.calibrated_score,
            reverse=True,
        )
        return len(owners) > 1 and self._tiebreak(owners, context, 1.0) is None

    @override
    def _early_accept(
        self, top: Candidate, all_candidates: list[Candidate]
    ) -> ReasonCode | None:
        """Early accept for exact-code matches with a high score."""
        top_score = top.scores.calibrated_score
        if _exact_code_hit(top) and top_score >= self._exact_code_min_score:
            return ReasonCode.EXACT_CODE_MATCH
        return None

    @override
    def _tiebreak(
        self,
        candidates: list[Candidate],
        context: ResolutionContext,
        gap: float,
    ) -> tuple[Candidate, ReasonCode] | None:
        """Break a near-tie when the top candidate strictly outranks its rivals.

        When the top candidate sits within ``gap`` of one or more runners-up but
        outranks every one of them in the geo hierarchy (continent > country >
        region > admin…), it is the unambiguous answer. For example,
        the continent "Antarctica" (rank 1.0) beats the same-named UN region
        (rank 0.75). A tie between equal-rank entities (two cities named
        "Springfield") is left AMBIGUOUS.
        """
        top = candidates[0]
        top_rank = _hierarchy_rank(top)
        if top_rank is None:
            return None

        top_score = top.scores.calibrated_score
        close = [
            c for c in candidates[1:] if top_score - c.scores.calibrated_score < gap
        ]
        if not close:
            return None
        for rival in close:
            rival_rank = _hierarchy_rank(rival)
            if rival_rank is None or rival_rank >= top_rank:
                return None

        return top, ReasonCode.HIERARCHY_PREFERENCE_TIEBREAK
