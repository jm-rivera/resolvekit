"""Static assertions exercised by the project's ty check."""

from pathlib import Path
from typing import assert_type

from resolvekit import Resolver, ResolverSpec
from resolvekit.core.engine import RoutingMode


def check_resolver_spec(path: Path, payload: str) -> None:
    spec = ResolverSpec(
        source="datapacks",
        datapack_paths=(path,),
        routing_mode=RoutingMode.EXPLICIT,
        default_to=("iso3", "name"),
    )
    assert_type(spec.datapack_paths, tuple[Path, ...] | None)
    assert_type(ResolverSpec.model_validate_json(payload), ResolverSpec)
    assert_type(Resolver.from_spec(spec), Resolver)
    assert_type(Resolver.from_spec({"source": "auto"}), Resolver)
