"""Static assertions exercised by the project's ty check."""

from pathlib import Path
from typing import assert_type

from resolvekit import Resolver, ResolverSpec
from resolvekit.specs import Column, Datapacks, Modules, Overlay, RecordSource


def check_resolver_spec(path: Path, payload: str) -> None:
    spec = ResolverSpec(
        sources=[Datapacks((path,))],
    )
    assert_type(spec.sources, tuple[Modules | Datapacks | RecordSource, ...])
    assert_type(ResolverSpec.model_validate_json(payload), ResolverSpec)
    assert_type(Resolver.from_spec(spec), Resolver)
    assert_type(Resolver.from_spec({"sources": [{"type": "modules"}]}), Resolver)


def check_inferred_spec(paths: list[Path], modules: list[str]) -> None:
    from resolvekit.capabilities import ExactMatching

    matching = [ExactMatching()]
    module_spec = ResolverSpec(
        sources=[Modules(modules)], capabilities=matching, warm=False
    )
    path_spec = ResolverSpec(sources=[Datapacks(paths)], cache_size=0)
    assert_type(module_spec.cache_size, int)
    assert_type(Modules(modules).ids, tuple[str, ...] | None)
    assert_type(Datapacks(paths).paths, tuple[Path, ...])
    assert_type(path_spec.cache_size, int)


def check_named_recipe() -> None:
    companies = RecordSource("companies", name=["name"], entity_type=Column("type"))
    spec = ResolverSpec(
        sources=[Modules("geo.countries"), companies],
        overlays=[Overlay("updates", link_on=["name"], add_aliases=["alias"])],
    )
    assert_type(spec.overlays, tuple[Overlay, ...])
