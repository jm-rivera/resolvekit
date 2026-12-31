"""Exact code source for geo entities."""

import re
from collections.abc import Callable, Mapping, Sequence
from typing import override

from pydantic import BaseModel, ConfigDict

from resolvekit._core.engine import CandidateSource
from resolvekit._core.explain.helpers import emit_candidate_evidence, trace_enabled
from resolvekit._core.model import (
    CandidateEvidence,
    GenerationContext,
    MatchTier,
)
from resolvekit._core.store import EntityStore
from resolvekit._packs.geo.sources._short_input import (
    OLYMPIC_SYSTEM,
    is_code_of_another_place,
    names_owner_by_olympic_code,
    short_input_blocked,
    stops_exact_source,
)
from resolvekit._packs.geo.sources.query_shapes import wikidata_lookup_values
from resolvekit._shared.sources import (
    evidence_from_code_hits,
    identifier_hits,
    retired_identifier_hits,
)


class CodeSystemSpec(BaseModel):
    """Specification for a code system lookup."""

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    name: str  # e.g., "iso2", "dcid"
    matches: Callable[[str, str], bool]  # (raw_text, normalized) -> bool
    lookup_values: Callable[
        [str, str], Sequence[str]
    ]  # (raw_text, normalized) -> store lookup values to try
    display_value: Callable[[str, str], str]  # (raw_text, normalized) -> matched_value


# Code system specifications (order matters - first match wins)
CODE_SYSTEMS: list[CodeSystemSpec] = [
    CodeSystemSpec(
        name="dcid",
        matches=lambda raw, norm: "/" in raw,
        lookup_values=lambda raw, norm: (raw, norm) if raw != norm else (raw,),
        display_value=lambda raw, norm: raw,  # display preserves user's input
    ),
    CodeSystemSpec(
        name="wikidata",
        matches=lambda raw, norm: bool(wikidata_lookup_values(raw, norm)),
        lookup_values=wikidata_lookup_values,
        display_value=lambda raw, norm: (
            values[0].upper() if (values := wikidata_lookup_values(raw, norm)) else raw
        ),
    ),
    CodeSystemSpec(
        name="iso2",
        matches=lambda raw, norm: bool(re.match(r"^[a-z]{2}$", norm)),
        lookup_values=lambda raw, norm: (norm,),  # lowercase for store
        display_value=lambda raw, norm: norm.upper(),
    ),
    CodeSystemSpec(
        name="iso3",
        matches=lambda raw, norm: bool(re.match(r"^[a-z]{3}$", norm)),
        lookup_values=lambda raw, norm: (norm,),
        display_value=lambda raw, norm: norm.upper(),
    ),
    CodeSystemSpec(
        name="iso_numeric",
        matches=lambda raw, norm: bool(re.match(r"^\d{3}$", norm)),
        # Stored values are unpadded ('4'), so zero-padded canonical input
        # ('004') must also try the stripped form.
        lookup_values=lambda raw, norm: (norm, norm.lstrip("0") or "0"),
        display_value=lambda raw, norm: norm,
    ),
    CodeSystemSpec(
        name="iso3166_2",
        matches=lambda raw, norm: bool(re.match(r"^[a-z]{2}-[a-z0-9]{1,3}$", norm)),
        lookup_values=lambda raw, norm: (norm, norm.upper()),
        display_value=lambda raw, norm: norm.upper(),
    ),
]


# Code systems the catch-all lookup is allowed to match. These hold structured
# identifiers (ISO / IOC / ITU / UN M49 / GS1 / UIC / WIPO / dcid / wikidata)
# whose values never collide with ordinary name queries.
#
# FIPS 10-4 is left out, because its two letters are read as an ISO code or an
# abbreviation: "SW" would be Sweden and "WA" Namibia. Its codes match with
# from_system="fips104". An Olympic code that others use for another place needs
# from_system= too: see is_code_of_another_place().
#
# The geo store also carries catalogue cross-reference IDs (viafId, gndId,
# whosOnFirstId, quoraTopicId, swedishNationalEncyclopediaId) with word-like
# values. swedishNationalEncyclopediaId "georgia" is on the US state geoId/13, and
# matching it would stop the pipeline before exact-name finds country/GEO.
# Apart from FIPS, keep this set in sync with the resolution-worthy systems in
# builder/sources/datacommons/geo/mappings.py.
_MATCHABLE_CATCHALL_SYSTEMS: frozenset[str] = frozenset(
    {
        "dcid",
        "wikidata",
        "iso2",
        "iso3",
        "iso_numeric",
        "iso3166_2",
        "geonames",
        "undata",
        "undata:coo",
        "undata:counterpart",
        OLYMPIC_SYSTEM,
        "itulettercode",
        "gs1countrycode",
        "uicnumericalcountrycode",
        "uicalphabeticalcountrycode",
        "wipost3id",
    }
)


def find_code_owners(
    raw: str, norm: str, store: EntityStore
) -> tuple[CodeSystemSpec | None, list[tuple[str, str]]]:
    """Return the entities that have the text as a code, with the code system.

    The first prioritized system that owns the code decides, and is returned too.
    A scope that rejects its owners must not let another system reassign the code.
    When no such system owns it, the other structured code systems are searched.
    Catalogue identifiers are left out, because their word-like values can shadow
    a real name match. So is a bundled Olympic code that others use for another place.
    """
    for spec in CODE_SYSTEMS:
        if not spec.matches(raw, norm):
            continue
        for value in spec.lookup_values(raw, norm):
            if owners := store.lookup_code(spec.name, value):
                return spec, [(entity_id, spec.name) for entity_id in owners]
    owners = [
        (entity_id, system)
        for entity_id, system in store.lookup_code_any(norm)
        if system in _MATCHABLE_CATCHALL_SYSTEMS
    ]
    if is_code_of_another_place(norm, store):
        added = store.lookup_user_code(OLYMPIC_SYSTEM, norm)
        owners = [
            (entity_id, system)
            for entity_id, system in owners
            if system != OLYMPIC_SYSTEM or entity_id in added
        ]
    return None, owners or identifier_hits(raw, store)


def _note_on_capitals(ctx: GenerationContext) -> str | None:
    """Say that a stored code or short name is only read in capitals, if that is so."""
    text = ctx.query.raw_text.strip()
    if text.isupper() or short_input_blocked(text.upper(), ctx.text_norm, ctx.context):
        return None
    _, owners = find_code_owners(text, ctx.text_norm, ctx.store)
    if not owners and all(
        names_owner_by_olympic_code(entity_id, ctx.text_norm, ctx.store)
        for entity_id in ctx.store.lookup_name_exact(ctx.text_norm)
    ):
        return None
    return (
        f"{text!r} is read as a code or short name only in capitals, as "
        f"{text.upper()!r}. A code also matches with from_system=."
    )


class GeoExactCodeSource(CandidateSource):
    """Exact code lookup for geo entities."""

    tier = MatchTier.EXACT_CODE

    @property
    def name(self) -> str:
        return "geo_exact_code"

    @override
    def should_stop(self, found: Mapping[str, Sequence[CandidateEvidence]]) -> bool:
        """Stop on any hit, because fuzzy search cannot settle a shared code."""
        return True

    def generate(self, ctx: GenerationContext) -> list[CandidateEvidence]:
        """Generate evidence from code lookup."""
        raw_text = ctx.query.raw_text
        norm_text = ctx.text_norm
        evidence: list[CandidateEvidence] = []

        if stops_exact_source(ctx, self.name):
            if trace_enabled(ctx.trace) and (note := _note_on_capitals(ctx)):
                emit_candidate_evidence(
                    ctx.trace,
                    self.name,
                    (),
                    query=norm_text,
                    reason="short_input",
                    note=note,
                )
            return evidence

        spec, hits = find_code_owners(raw_text, norm_text, ctx.store)
        if spec is not None:
            evidence = [
                CandidateEvidence(
                    entity_id=eid,
                    source_name=self.name,
                    raw_score=1.0,
                    rank=i + 1,
                    matched_field=f"code.{spec.name}",
                    matched_value=spec.display_value(raw_text, norm_text),
                    match_tier=self.tier,
                )
                for i, eid in enumerate(
                    ctx.limit_exact(ctx.retain_code_owners([eid for eid, _ in hits]))
                )
            ]
            if not evidence:
                ctx._mark_code_out_of_scope()
        else:
            evidence = evidence_from_code_hits(
                hits or retired_identifier_hits(ctx),
                source_name=self.name,
                matched_value=raw_text,
                ctx=ctx,
            )

        emit_candidate_evidence(
            ctx.trace,
            self.name,
            evidence,
            query=norm_text,
        )
        return evidence
