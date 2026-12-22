"""Full-text search source for org entities."""

from typing import override

from resolvekit.core.model import GenerationContext
from resolvekit.packs.org._donor import agency_donor, context_names_donor
from resolvekit.shared import BM25ScoreTiers, FTSSource

# Org-specific score tiers (slightly lower than geo due to more ambiguous names)
_ORG_SCORE_TIERS = BM25ScoreTiers(
    rank_1=0.80,
    rank_2_3=0.70,
    rank_4_10=0.60,
    rank_11_20=0.50,
    default=0.50,
)

_LONGEST_ABBREVIATION = 3


class OrgFTSSource(FTSSource):
    """Full-text search for org entities."""

    def __init__(self) -> None:
        super().__init__(
            name="org_fts",
            domain="org",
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
        contains the letters is a safe answer either, so only the owners of the
        complete name stay, as for "FMO".
        """
        hits = super()._retrieve(ctx, text_norm)
        if not hits or len(text_norm) > _LONGEST_ABBREVIATION:
            return hits
        named = set(ctx.store.lookup_name_exact(text_norm))
        if all(
            entity_id in named or _in_scope(entity_id, ctx) for entity_id, _, _ in hits
        ):
            return hits
        kept = [(eid, score) for eid, score, _ in hits if eid in named]
        return [(eid, score, rank) for rank, (eid, score) in enumerate(kept, 1)]


def _in_scope(entity_id: str, ctx: GenerationContext) -> bool:
    """Whether part of a name may match the record: any but another donor's agency."""
    donor = agency_donor(entity_id)
    return (
        donor is None or not donor.isalpha() or context_names_donor(donor, ctx.context)
    )
