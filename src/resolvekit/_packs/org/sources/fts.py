"""Full-text search source for org entities."""

from typing import override

from resolvekit._core.engine.name_lookup import name_keys
from resolvekit._core.model import GenerationContext
from resolvekit._core.util.name_words import identifies_owner, without_legal_form
from resolvekit._packs.org._company import COMPANY_TYPES, names_for
from resolvekit._packs.org._donor import agency_donor, context_names_donor
from resolvekit._shared import BM25ScoreTiers, FTSSource
from resolvekit._shared.sources.fts_base import retrieve_first

# Org-specific score tiers (slightly lower than geo due to more ambiguous names)
_ORG_SCORE_TIERS = BM25ScoreTiers(
    rank_1=0.80,
    rank_2_3=0.70,
    rank_4_10=0.60,
    rank_11_20=0.50,
    default=0.50,
)

_LONGEST_ABBREVIATION = 3

# Fewer words are never enough to be a recognized part of a longer name.
_PART_OF_NAME_WORDS = 3


class OrgFTSSource(FTSSource):
    """Full-text search for org entities."""

    def __init__(self) -> None:
        super().__init__(
            name="org_fts",
            min_query_length=3,  # Org names tend to be longer
            score_tiers=_ORG_SCORE_TIERS,
        )

    @override
    def _retrieve(
        self, ctx: GenerationContext, text_norm: str
    ) -> list[tuple[str, float, int]]:
        """Return the hits that the text can identify.

        "CDC" is one word of the British agency name "CDC Group". Three letters
        inside a longer name identify a national agency only within its donor, as
        a stored abbreviation does. Without the donor, no other name that merely
        contains the letters is a safe answer either. What stays are the owners
        of the complete name, as for "FMO", the agencies of the donor the caller
        named, and names the caller added.
        """
        hits = super()._retrieve(ctx, text_norm)
        if not hits:
            hits = _with_another_legal_form(ctx)
        if not hits:
            return hits
        if len(text_norm) > _LONGEST_ABBREVIATION:
            return hits + _agencies_with_words_apart(ctx, hits)
        named = set(ctx.store.lookup_name_exact(text_norm))
        if all(
            entity_id in named or _in_scope(entity_id, ctx) for entity_id, _, _ in hits
        ):
            return hits
        kept = [
            (eid, score)
            for eid, score, _ in hits
            if eid in named
            or _of_named_donor(eid, ctx)
            or _named_by_user(eid, text_norm, ctx)
        ]
        if any(_of_named_donor(eid, ctx) for eid, _ in kept):
            # Another donor's agency cannot win over the donor the caller named.
            kept = [(eid, score) for eid, score in kept if _in_scope(eid, ctx)]
        return [(eid, score, rank) for rank, (eid, score) in enumerate(kept, 1)]


def _agencies_with_words_apart(
    ctx: GenerationContext, hits: list[tuple[str, float, int]]
) -> list[tuple[str, float, int]]:
    """Return the other national agencies that hold the words, but not side by side.

    The search stops at names that hold the text as one phrase. "United States
    International Development" is a phrase of the name of the finance corporation,
    and the name of USAID has "Agency for" between its words. Words in another order
    are no phrase, so the search looks for each of them. Only agencies are rivals
    this way, and none when the text holds a whole name of an entity that was found.
    """
    words = ctx.text_norm.split()
    found = {entity_id for entity_id, _, _ in hits}
    if (
        len(words) < _PART_OF_NAME_WORDS
        or not all(map(_is_national_agency, found))
        or any(
            identifies_owner(ctx.text_norm, name.value_norm, in_full=True)
            for entity in ctx.store.bulk_get_entities(list(found)).values()
            for name in entity.names
        )
    ):
        return []
    turned = [" ".join(reversed(key.split())) for key in name_keys(ctx.query)]
    apart = [
        (entity_id, score)
        for entity_id, score, _ in retrieve_first(ctx, turned)
        if entity_id not in found and _is_national_agency(entity_id)
    ]
    return [
        (entity_id, score, rank)
        for rank, (entity_id, score) in enumerate(apart, len(hits) + 1)
    ]


def _is_national_agency(entity_id: str) -> bool:
    donor = agency_donor(entity_id)
    return donor is not None and donor.isalpha()


def _with_another_legal_form(
    ctx: GenerationContext,
) -> list[tuple[str, float, int]]:
    """Search without the legal form, since "Danone Ltd" may be stored as "Danone SAS".

    "BP Ltd" is BP P.L.C., so the banks and agencies called "BP" are left out. When
    nothing is left, all the hits stay, to be listed as candidates.
    """
    keys = name_keys(ctx.query)
    names = [name for key in keys if (name := without_legal_form(key)) != key]
    hits = retrieve_first(ctx, names)
    entities = ctx.store.bulk_get_entities([eid for eid, _, _ in hits])
    if not any(entity.entity_type in COMPANY_TYPES for entity in entities.values()):
        return hits
    kept = [
        (eid, score)
        for eid, score, _ in hits
        if (entity := entities.get(eid)) is not None
        and names_for(
            ctx.text_norm,
            [name.value_norm for name in entity.names],
            entity.entity_type,
        )
    ]
    return [(eid, score, rank) for rank, (eid, score) in enumerate(kept, 1)] or hits


def _in_scope(entity_id: str, ctx: GenerationContext) -> bool:
    """Whether part of a name may match the record: any but another donor's agency."""
    return not _is_national_agency(entity_id) or _of_named_donor(entity_id, ctx)


def _of_named_donor(entity_id: str, ctx: GenerationContext) -> bool:
    donor = agency_donor(entity_id)
    return donor is not None and context_names_donor(donor, ctx.context)


def _named_by_user(entity_id: str, word: str, ctx: GenerationContext) -> bool:
    """Whether the caller's own data gave the record a name with *word* in it."""
    entity = ctx.store.get_entity(entity_id)
    return entity is not None and any(
        entity_id in ctx.store.lookup_user_name_exact(name.value_norm)
        for name in entity.names
        if word in name.value_norm.split()
    )
