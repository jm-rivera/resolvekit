"""Exact name source for org entities."""

from collections.abc import Iterable, Sequence

from rapidfuzz.distance import OSA

from resolvekit._core.engine import CandidateSource
from resolvekit._core.engine.name_lookup import legacy_name_key
from resolvekit._core.engine.tier_utils import SPELLING_EDITS_SIGNAL
from resolvekit._core.explain.helpers import emit_candidate_evidence
from resolvekit._core.linking.record_links import follow_successors
from resolvekit._core.model import (
    CandidateEvidence,
    GenerationContext,
    MatchTier,
    ResolutionContext,
)
from resolvekit._core.util.normalization import straighten_punctuation
from resolvekit._packs.org._donor import agency_donor, context_names_donor, is_country


def _agency_alias_in_scope(
    entity_id: str, alias: str, context: ResolutionContext
) -> bool:
    """Return whether a shipped alias may match *entity_id* in this context.

    OECD agency IDs carry the donor code (``org/oecd:agency:NOR:7``). A national
    agency's short abbreviation, three characters or fewer, and any all-digit
    alias name the agency only within its donor. A bare "IN" or "DC" cannot
    identify Innovation Norway or Dubai Cares. These match only when the
    caller's country or parent context is the donor. Multilateral agencies
    have numeric donor codes, so their short acronyms stay global. "CTF"
    matches ``org/oecd:agency:1011:10``, the Clean Technology Fund.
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

    tier = MatchTier.EXACT_NAME

    @property
    def name(self) -> str:
        return "org_exact_name"

    def generate(self, ctx: GenerationContext) -> list[CandidateEvidence]:
        key = ctx.text_norm
        owners = _owners(ctx, key)
        # Some packs keep punctuation in the stored key ("walmart inc.").
        # Only fall back on a miss so current matches retain precedence.
        if owners is None:
            legacy = legacy_name_key(ctx.query)
            if legacy is not None:
                key = legacy
                owners = _owners(ctx, key)
        return _evidence(
            ctx,
            {eid: (*match, key) for eid, match in (owners or {}).items()},
            source_name=self.name,
        )


def evidence_for_unaccented(
    ctx: GenerationContext,
    names: Sequence[str],
    *,
    source_name: str,
    typed: str | None = None,
) -> list[CandidateEvidence]:
    """Return evidence for the owners of stored *names* typed without accents.

    The edit distance on each record marks the match as a spelling correction. It
    is measured from *typed*, which is the normalized query by default. A name that
    differs only in the form of an apostrophe or dash is not marked.
    """
    owners: dict[str, tuple[str, float, str]] = {}
    for name in names:
        for eid, (kind, score) in (_owners(ctx, name) or {}).items():
            if eid not in owners or score > owners[eid][1]:
                owners[eid] = (kind, score, name)
    # Stable, so the best kind of name comes before the source's budget.
    ranked = sorted(owners.items(), key=lambda item: -item[1][1])
    return _evidence(
        ctx,
        dict(ranked),
        source_name=source_name,
        corrected_from=ctx.text_norm if typed is None else typed,
    )


def _evidence(
    ctx: GenerationContext,
    owners: dict[str, tuple[str, float, str]],
    *,
    source_name: str,
    corrected_from: str | None = None,
) -> list[CandidateEvidence]:
    evidence: list[CandidateEvidence] = []
    for rank, eid in enumerate(_within_budget(ctx, owners), start=1):
        kind, score, name = owners[eid]
        signals: dict[str, float] = {}
        if corrected_from is not None:
            distance = OSA.distance(
                straighten_punctuation(corrected_from), straighten_punctuation(name)
            )
            if distance:
                signals[SPELLING_EDITS_SIGNAL] = float(distance)
        evidence.append(
            CandidateEvidence(
                entity_id=eid,
                source_name=source_name,
                raw_score=score,
                rank=rank,
                matched_field=f"name.{kind}",
                matched_value=name,
                signals=signals,
                match_tier=MatchTier.EXACT_NAME,
            )
        )
    emit_candidate_evidence(ctx.trace, source_name, evidence, query=ctx.text_norm)
    return evidence


def _within_budget(ctx: GenerationContext, owners: Iterable[str]) -> list[str]:
    """Return as many owners as the budget allows, best kind of name first.

    "Ministry of Foreign Affairs" has more owners than the budget. When the caller's
    country has an agency of the name, those of other donors are left out, because
    the country decides between them.
    """
    ids = list(owners)
    if len(ids) > ctx.budget:
        donors = {eid: agency_donor(eid) for eid in ids}
        country = ctx.context.country or ""
        named = {d for d in donors.values() if d and is_country(d, country)}
        if named:
            ids = [
                eid
                for eid, donor in donors.items()
                if donor is None or not donor.isalpha() or donor in named
            ]
    return ctx.limit_exact(ids)


def _owners(ctx: GenerationContext, key: str) -> dict[str, tuple[str, float]] | None:
    """Return the name kind and score of each owner of *key*, best kind first.

    None when no eligible record has the name. The result is empty when the only
    owners are agencies whose short alias is out of scope.
    """
    matches: dict[str, tuple[str, float]] = {}
    for name_kind, score in [
        ("canonical", 1.0),
        ("legal", 0.98),
        ("short", 0.95),
    ]:
        for eid in _named(ctx, key, name_kind):
            matches[eid] = (name_kind, score)
        if matches:
            break
    aliases = _named(ctx, key, "alias")
    if not matches and not aliases:
        return None
    # The decision trusts a national agency's alias that is also its acronym.
    acronyms = set(_named(ctx, key, "acronym")) if aliases else set()
    user_aliases: set[str] | None = None
    for eid in aliases:
        if not _agency_alias_in_scope(eid, key, ctx.context):
            # The caller's own data may still use the short form.
            if user_aliases is None:
                user_aliases = set(ctx.store.lookup_user_name_exact(key, {"alias"}))
            if eid not in user_aliases:
                continue
        matches.setdefault(eid, ("acronym" if eid in acronyms else "alias", 0.95))
    return matches


def _named(ctx: GenerationContext, key: str, name_kind: str) -> list[str]:
    """Return the eligible records with this name, on the caller's date."""
    entity_ids = ctx.store.lookup_name_exact(key, name_kinds={name_kind})
    return ctx.retain_eligible(
        follow_successors(entity_ids, store=ctx.store, as_of=ctx.context.as_of)
    )
