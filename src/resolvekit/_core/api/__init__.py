"""Public API for entity resolution."""

from typing import TYPE_CHECKING

from resolvekit._lazy import lazy_exports

if TYPE_CHECKING:
    from resolvekit._core.api.info import ResolverInfo
    from resolvekit._core.api.resolver import Resolver
    from resolvekit._core.api.resolver_spec import ResolverSpec
else:
    __getattr__, __dir__ = lazy_exports(
        __name__,
        {
            "resolvekit._core.api.info": ["ResolverInfo"],
            "resolvekit._core.api.resolver": ["Resolver"],
            "resolvekit._core.api.resolver_spec": ["ResolverSpec"],
        },
        submodules=[
            "_pivot",
            "_spec_fields",
            "cache",
            "entities",
            "info",
            "loading",
            "output_spec",
            "query",
            "resolver",
            "resolver_spec",
            "search",
        ],
    )

__all__ = ["Resolver", "ResolverInfo", "ResolverSpec"]
