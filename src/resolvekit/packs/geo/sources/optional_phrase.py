"""Country lookup for names given with a phrase that the catalogue does not store."""

import hashlib
import json
from collections.abc import Iterable
from functools import cache
from importlib.resources import files
from typing import NamedTuple, override

from rapidfuzz.distance import OSA

from resolvekit.core.engine import CandidateSource
from resolvekit.core.explain.helpers import emit_candidate_evidence
from resolvekit.core.model import (
    CandidateEvidence,
    GenerationContext,
    MatchTier,
    ReasonCode,
)
from resolvekit.core.util.normalization import (
    fold_for_match,
    straighten_punctuation,
)
from resolvekit.packs.geo.sources._short_input import (
    _SHORT_ALPHA_MAX_LEN,
    has_geo_code_context,
    short_input_blocked,
)
from resolvekit.packs.geo.sources.folded_name import GeoFoldedNameSource

OPTIONAL_PHRASE_SOURCE = "geo_optional_phrase"
_COUNTRY = "geo.country"

# Below the 0.95 of an exact alias. The scorer uses its own constant.
OPTIONAL_PHRASE_RAW_SCORE = 0.9


class _OptionalPhrases(NamedTuple):
    """The shipped list, with each phrase ending where the name begins.

    The phrases have straight apostrophes. ``exceptions`` holds country names as
    ``_fold()`` gives them.
    """

    phrases: tuple[str, ...]
    exceptions: frozenset[str]
    digest: str


def _fold(text: str) -> str:
    """Return *text* without its accents and with plain apostrophes and dashes."""
    return straighten_punctuation(fold_for_match(text))


def _read_phrases() -> bytes:
    return (
        files("resolvekit.packs.geo")
        .joinpath("data/optional_phrases.json")
        .read_bytes()
    )


@cache
def _load_phrases() -> _OptionalPhrases:
    payload = _read_phrases()
    data = json.loads(payload)
    return _OptionalPhrases(
        phrases=tuple(
            # French elides "de" before a vowel: "république d'autriche".
            phrase if phrase.endswith("'") else f"{phrase} "
            for phrase in dict.fromkeys(map(straighten_punctuation, data["phrases"]))
        ),
        exceptions=frozenset(
            _fold(name) for entry in data["exceptions"] for name in entry["names"]
        ),
        digest=hashlib.sha256(payload).hexdigest(),
    )


def optional_phrases_identity() -> str:
    """Verify the shipped phrases against the bytes in use."""
    digest = _load_phrases().digest
    if hashlib.sha256(_read_phrases()).hexdigest() != digest:
        raise ValueError("Optional geo phrases changed since loading")
    return digest


class GeoOptionalPhraseSource(CandidateSource):
    """Find the country in "Republic of Slovakia" when only "Slovakia" is stored.

    It answers only when the whole query is not a stored name, with or without
    its accents. What follows the phrase must be a complete name of exactly one
    country, and the caller's scope must admit that country. The phrase says that
    the text names a state, so a city or district of the same name does not
    compete. Spelling is not corrected, except for missing accents, which mark
    the match as a correction. The form of an apostrophe or dash does not matter.

    Text of up to three letters counts only where a query of that text would, as
    "USA" does, and only as typed. In a text that is all capitals it counts only when
    the caller asks for countries or regions, because it may be a cut-off name.

    A text that names a country in this way is not misspelt: "Republic of Iran"
    is not "Republic of Iraq". So no approximate source runs after a match, or
    after finding that the country is out of scope.
    """

    def __init__(self, folded_names: GeoFoldedNameSource) -> None:
        self._folded_names = folded_names

    @property
    @override
    def name(self) -> str:
        return OPTIONAL_PHRASE_SOURCE

    @property
    @override
    def reason_code(self) -> ReasonCode:
        return ReasonCode.FTS_MATCH

    @override
    def supports(self, domain_pack_id: str) -> bool:
        return domain_pack_id == "geo"

    @override
    def generate(self, ctx: GenerationContext) -> list[CandidateEvidence]:
        evidence = self._country_evidence(ctx)
        emit_candidate_evidence(ctx.trace, self.name, evidence, query=ctx.text_norm)
        return evidence

    def _country_evidence(self, ctx: GenerationContext) -> list[CandidateEvidence]:
        text = ctx.text_norm
        # Country -> its stored name and the query with that name's own spelling.
        countries: dict[str, tuple[str, str]] = {}
        for phrase, remainder in _split_phrases(text):
            if _fold(remainder) in _load_phrases().exceptions:
                return []
            for entity_id, name in self._named_countries(ctx, remainder).items():
                countries[entity_id] = (name, phrase + name)
        if len(countries) != 1:
            return []
        [(entity_id, (name, spelling))] = countries.items()
        if self._is_stored(ctx, text, country=entity_id):
            return []
        if not ctx.retain_eligible([entity_id]):
            ctx._mark_name_out_of_scope()
            return []
        distance = OSA.distance(text, spelling, processor=straighten_punctuation)
        return [
            CandidateEvidence(
                entity_id=entity_id,
                source_name=self.name,
                raw_score=OPTIONAL_PHRASE_RAW_SCORE,
                rank=1,
                matched_field="name",
                matched_value=spelling if distance else name,
                signals={"symspell_edit_distance": float(distance)} if distance else {},
                match_tier=MatchTier.FTS,
            )
        ]

    def _named_countries(self, ctx: GenerationContext, name: str) -> dict[str, str]:
        """Return the countries called *name*, each with its stored spelling."""
        if len(name) <= _SHORT_ALPHA_MAX_LEN:
            raw = ctx.query.raw_text.strip()
            typed = raw[-len(name) :]
            if typed.casefold() != name or short_input_blocked(
                typed, name, ctx.context
            ):
                return {}
            if raw.isupper() and not has_geo_code_context(ctx.context):
                return {}  # Capitals do not mark a code when all the text has them.
            return _country_owners(ctx, (name,))
        return _country_owners(ctx, (name,)) or _country_owners(
            ctx, self._folded_names.accented_names(ctx, name)
        )

    def _is_stored(self, ctx: GenerationContext, text: str, *, country: str) -> bool:
        """Whether *text* is a stored name, with or without its accents.

        A name stored without the accents that *text* has counts only when an
        entity other than *country* holds it. The phrase match is then the more
        literal of the two: "Republic of Sénégal" is not a misspelling.
        """
        if ctx.store.lookup_name_exact(text) or self._folded_names.accented_names(
            ctx, text, all_types=True
        ):
            return True
        return any(
            owner != country
            for name in self._folded_names.names_alike(ctx, text, all_types=True)
            for owner in ctx.store.lookup_name_exact(name)
        )


def _country_owners(ctx: GenerationContext, names: Iterable[str]) -> dict[str, str]:
    """Return the countries that hold one of the stored *names*, in any scope."""
    owners = {
        entity_id: name
        for name in names
        for entity_id in ctx.store.lookup_name_exact(name)
    }
    types = ctx.store.entity_types_by_id(set(owners))
    return {
        entity_id: name
        for entity_id, name in owners.items()
        if types.get(entity_id) == _COUNTRY
    }


def _split_phrases(text_norm: str) -> list[tuple[str, str]]:
    """Return each listed phrase that opens *text_norm*, with the text after it.

    A phrase typed without its accents is returned with them.
    """
    splits = []
    for phrase in _load_phrases().phrases:
        head, remainder = text_norm[: len(phrase)], text_norm[len(phrase) :]
        if remainder and _fold(head) == _fold(phrase):
            splits.append((phrase, remainder))
    return splits
