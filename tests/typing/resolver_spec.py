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


def check_inferred_spec(paths: list[Path], modules: list[str]) -> None:
    from resolvekit.capabilities import ExactMatching

    matching = [ExactMatching()]
    module_spec = ResolverSpec(module_ids=modules, capabilities=matching, warm=False)
    path_spec = ResolverSpec(datapack_paths=paths, cache_size=0, default_to=["iso3"])
    assert_type(module_spec.module_ids, tuple[str, ...] | None)
    assert_type(path_spec.default_to, str | tuple[str, ...] | None)


def check_named_recipe() -> None:
    from resolvekit.specs import Column, Overlay, RecordSource

    spec = ResolverSpec(
        records=RecordSource("companies", name=["name"], entity_type=Column("type")),
        overlays=[Overlay("updates", link_on=["name"], add_aliases=["alias"])],
    )
    assert_type(spec.records, RecordSource | None)
    assert_type(spec.overlays, tuple[Overlay, ...])
