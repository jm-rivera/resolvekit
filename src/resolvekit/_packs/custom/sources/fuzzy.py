"""Fuzzy matching source for custom entities."""

from resolvekit._shared.sources import FuzzySource


class CustomFuzzySource(FuzzySource):
    """Fuzzy matching for custom entities.

    Reranks candidates already collected by FTS/exact sources.
    Weighs character and word-level similarity equally (0.5, 0.5).
    """

    def __init__(self) -> None:
        super().__init__(
            name="custom_fuzzy",
            edit_weight=0.5,
            token_weight=0.5,
        )
