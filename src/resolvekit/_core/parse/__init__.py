from typing import TYPE_CHECKING

from resolvekit._lazy import lazy_exports

if TYPE_CHECKING:
    from resolvekit._core.parse.result import DroppedSpan as DroppedSpan
    from resolvekit._core.parse.result import ParsedEntity as ParsedEntity
    from resolvekit._core.parse.result import ParseResult as ParseResult
else:
    __getattr__, __dir__ = lazy_exports(
        __name__,
        {
            "resolvekit._core.parse.result": [
                "DroppedSpan",
                "ParsedEntity",
                "ParseResult",
            ],
        },
        submodules=["result"],
    )

__all__ = ["DroppedSpan", "ParseResult", "ParsedEntity"]
