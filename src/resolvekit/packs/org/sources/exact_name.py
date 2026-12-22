"""Exact name source for org entities."""

from resolvekit.core.engine import CandidateSource
from resolvekit.core.engine.name_lookup import legacy_name_key
from resolvekit.core.engine.tier_utils import REASON_TO_MATCH_TIER
from resolvekit.core.explain.helpers import emit_candidate_evidence
from resolvekit.core.linking.record_links import follow_successors
from resolvekit.core.model import (
    CandidateEvidence,
    GenerationContext,
    ReasonCode,
    ResolutionContext,
)
from resolvekit.packs.org._donor import agency_donor, context_names_donor


def _agency_alias_in_scope(
    entity_id: str, alias: str, context: ResolutionContext
) -> bool:
    """Return whether a shipped alias may match *entity_id* in this context.

    OECD agency IDs carry the donor code (``org/oecd:agency:NOR:7``). A national
    agency's short abbreviation, three characters or fewer, and any all-digit
    alias name the agency only within its donor. A bare "IN" or "DC" cannot
    identify Innovation Norway or Dubai Cares. These match only when the
    caller's country or parent context is the donor. Multilateral agencies
    have numeric donor codes, so their short acronyms stay global. "CAF"
    matches ``org/oecd:agency:1015:1``, the Development Bank of Latin America.
    Every other alias is in scope.
    """
    donor = agency_donor(entity_id)
    if donor is None:
        return True
    if not (alias.isdecimal() or (donor.isalpha() and len(alias) <= 3)):
        return True
    return context_names_donor(donor, context)


class OrgExactNameSource(CandidateSource):
    """Exact name lookup for org entities.

    Searches aliases alongside the highest-priority matching name kind. With
    ``as_of``, the name of a closed organization finds its successor.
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
        key = text_norm
        matches, aliases = self._owners(ctx, key)
        # Some packs keep punctuation in the stored key ("walmart inc.").
        # Only fall back on a miss so current matches retain precedence.
        if not aliases and not matches:
            legacy = legacy_name_key(ctx.query)
            if legacy is not None:
                key = legacy
                matches, aliases = self._owners(ctx, key)
        user_aliases: set[str] | None = None
        for eid in aliases:
            if not _agency_alias_in_scope(eid, key, ctx.context):
                # The caller's own data may still use the short form.
                if user_aliases is None:
                    user_aliases = set(ctx.store.lookup_user_name_exact(key, {"alias"}))
                if eid not in user_aliases:
                    continue
            matches.setdefault(eid, ("alias", 0.95))

        evidence = [
            CandidateEvidence(
                entity_id=eid,
                source_name=self.name,
                raw_score=matches[eid][1],
                rank=rank,
                matched_field=f"name.{matches[eid][0]}",
                matched_value=key,
                match_tier=_tier,
            )
            for rank, eid in enumerate(ctx.limit_exact(list(matches)), start=1)
        ]

        emit_candidate_evidence(
            ctx.trace,
            self.name,
            evidence,
            query=text_norm,
        )

        return evidence

    @staticmethod
    def _owners(
        ctx: GenerationContext, key: str
    ) -> tuple[dict[str, tuple[str, float]], list[str]]:
        """Return the owners of *key* by its best name kind, and its alias owners."""
        matches: dict[str, tuple[str, float]] = {}
        for name_kind, score in [
            ("canonical", 1.0),
            ("legal", 0.98),
            ("short", 0.95),
        ]:
            for eid in OrgExactNameSource._named(ctx, key, name_kind):
                matches[eid] = (name_kind, score)
            if matches:
                break
        return matches, OrgExactNameSource._named(ctx, key, "alias")

    @staticmethod
    def _named(ctx: GenerationContext, key: str, name_kind: str) -> list[str]:
        """Return the eligible records with this name, on the caller's date."""
        entity_ids = ctx.store.lookup_name_exact(key, name_kinds={name_kind})
        return ctx.retain_eligible(
            follow_successors(entity_ids, store=ctx.store, as_of=ctx.context.as_of)
        )
