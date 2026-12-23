from typing import TYPE_CHECKING

from resolvekit._lazy import lazy_exports

if TYPE_CHECKING:
    from resolvekit.core.parse.result import DroppedSpan as DroppedSpan
    from resolvekit.core.parse.result import ParsedEntity as ParsedEntity
    from resolvekit.core.parse.result import ParseResult as ParseResult
else:
    __getattr__, __dir__ = lazy_exports(
        __name__,
        {
            "resolvekit.core.parse.result": [
                "DroppedSpan",
                "ParsedEntity",
                "ParseResult",
            ],
        },
        submodules=["result"],
    )

__all__ = ["DroppedSpan", "ParseResult", "ParsedEntity"]
