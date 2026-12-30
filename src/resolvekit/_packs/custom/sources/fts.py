"""Full-text search source for custom entities."""

from resolvekit._shared.sources import FTSSource


class CustomFTSSource(FTSSource):
    """Full-text search for custom entities."""

    def __init__(self) -> None:
        super().__init__(name="custom_fts", min_query_length=2)
