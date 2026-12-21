"""Exact name source for org entities."""

from resolvekit.core.engine import CandidateSource
from resolvekit.core.engine.tier_utils import REASON_TO_MATCH_TIER
from resolvekit.core.explain import emit_candidates_generated
from resolvekit.core.model import (
    CandidateEvidence,
    GenerationContext,
    ReasonCode,
    ResolutionContext,
)
from resolvekit.core.util.iso_codes import iso3_to_iso2
from resolvekit.core.util.normalization import TextNormalizer

_LEGACY_NORMALIZER = TextNormalizer()
_AGENCY_PREFIX = "org/oecd:agency:"


def _agency_alias_in_scope(
    entity_id: str, alias: str, context: ResolutionContext
) -> bool:
    """Return whether a shipped alias may match *entity_id* in this context.

    OECD agency IDs carry the donor code (``org/oecd:agency:NOR:7``). A national
    agency's short abbreviation, three characters or fewer, and any all-digit
    alias name the agency only within its donor: a bare "IN" or "DC" cannot
    identify Innovation Norway or Dubai Cares. These match only when the
    caller's country or parent context is the donor. Multilateral agencies
    have numeric donor codes, so their short acronyms stay global: "CAF"
    matches ``org/oecd:agency:1015:1``, the Development Bank of Latin America.
    Every other alias is in scope.
    """
    if not entity_id.startswith(_AGENCY_PREFIX):
        return True
    donor = entity_id.removeprefix(_AGENCY_PREFIX).split(":", 1)[0]
    if not (alias.isdecimal() or (donor.isalpha() and len(alias) <= 3)):
        return True
    country = (context.country or "").upper()
    return (
        country == donor
        or country == iso3_to_iso2(donor)
        or f"country/{donor}" in (context.parent_ids or ())
    )


class OrgExactNameSource(CandidateSource):
    """Exact name lookup for org entities.

    Searches aliases alongside the highest-priority matching name kind.
    """

    @property
    def name(self) -> str:
        return "org_exact_name"

    @property
    def reason_code(self) -> ReasonCode:
        return ReasonCode.EXACT_NAME_MATCH

    def supports(self, domain_pack_id: str) -> bool:
        return domain_pack_id == "org"

    def generate(self, ctx: GenerationContext) -> list[CandidateEvidence]:
        text_norm = ctx.text_norm
        _tier = REASON_TO_MATCH_TIER.get(self.reason_code)
        matches: dict[str, tuple[str, float]] = {}
        for name_kind, score in [
            ("canonical", 1.0),
            ("legal", 0.98),
            ("short", 0.95),
        ]:
            for eid in ctx.store.lookup_name_exact(text_norm, name_kinds={name_kind}):
                matches[eid] = (name_kind, score)
            if matches:
                break

        alias_key = text_norm
        aliases = ctx.store.lookup_name_exact(alias_key, name_kinds={"alias"})
        # Older agency packs stored punctuation in the casefolded key.
        # Only fall back on a miss so current matches retain precedence.
        if not aliases and not matches and len(text_norm) > 3:
            legacy = _LEGACY_NORMALIZER.normalize(ctx.query.raw_text)
            if legacy != text_norm:
                alias_key = legacy
                aliases = ctx.store.lookup_name_exact(alias_key, name_kinds={"alias"})
        user_aliases: set[str] | None = None
        for eid in aliases:
            if not _agency_alias_in_scope(eid, alias_key, ctx.context):
                # The caller's own data may still use the short form.
                if user_aliases is None:
                    user_aliases = set(
                        ctx.store.lookup_user_name_exact(alias_key, {"alias"})
                    )
                if eid not in user_aliases:
                    continue
            matches.setdefault(eid, ("alias", 0.95))

        evidence = [
            CandidateEvidence(
                entity_id=eid,
                source_name=self.name,
                raw_score=score,
                rank=rank,
                matched_field=f"name.{kind}",
                matched_value=alias_key if kind == "alias" else text_norm,
                match_tier=_tier,
            )
            for rank, (eid, (kind, score)) in enumerate(
                list(matches.items())[: ctx.budget], start=1
            )
        ]

        emit_candidates_generated(
            ctx.trace,
            self.name,
            len(evidence),
            entity_ids=[e.entity_id for e in evidence],
            query=text_norm,
        )

        return evidence
