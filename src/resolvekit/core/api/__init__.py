"""Public API for entity resolution."""

from typing import TYPE_CHECKING

from resolvekit._lazy import lazy_exports

if TYPE_CHECKING:
    from resolvekit.core.api.info import ResolverInfo
    from resolvekit.core.api.resolver import Resolver
    from resolvekit.core.api.resolver_spec import ResolverSpec
    from resolvekit.core.engine import RoutingMode
else:
    __getattr__, __dir__ = lazy_exports(
        __name__,
        {
            "resolvekit.core.api.info": ["ResolverInfo"],
            "resolvekit.core.api.resolver": ["Resolver"],
            "resolvekit.core.api.resolver_spec": ["ResolverSpec"],
            "resolvekit.core.engine": ["RoutingMode"],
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

__all__ = ["Resolver", "ResolverInfo", "ResolverSpec", "RoutingMode"]
