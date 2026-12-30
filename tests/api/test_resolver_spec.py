"""Resolver specs validate independently and open every source together."""

import json
from pathlib import Path
from unittest.mock import patch

import pytest
from pydantic import ValidationError

from resolvekit import Resolver, ResolverSpec, SentinelBlocklist
from resolvekit._core.explain import MemoryTraceSink
from resolvekit._core.model import ReasonCode
from resolvekit._core.store.sqlite import SQLiteTuning
from resolvekit._core.util.normalization import TextNormalizer
from resolvekit.capabilities import ExactMatching
from resolvekit.specs import Datapacks, Modules, RecordSource


class _CustomBlocklist(SentinelBlocklist):
    """A policy that JSON cannot describe."""


def test_json_round_trip_preserves_order_and_values() -> None:
    sources = [
        RecordSource("rows", name="title"),
        Datapacks([Path("./base pack"), "overlay"]),
        Modules("geo.countries"),
        Modules(),
    ]
    spec = ResolverSpec(sources=sources, cache_size=0, warm=False)
    sources.reverse()

    kinds = [source.type for source in spec.sources]
    assert kinds == ["records", "datapacks", "modules", "modules"]
    assert ResolverSpec.model_validate_json(spec.model_dump_json()) == spec
    assert ResolverSpec.model_validate(spec.model_dump(mode="json")) == spec
    assert spec.model_dump(mode="json")["sources"][1:] == [
        {"type": "datapacks", "paths": ["base pack", "overlay"]},
        {"type": "modules", "ids": ["geo.countries"]},
        {"type": "modules", "ids": None},
    ]
    assert ResolverSpec.model_json_schema()["additionalProperties"] is False
    with pytest.raises(ValidationError, match="frozen"):
        spec.warm = True


@pytest.mark.parametrize(
    ("config", "error"),
    [
        ({}, "sources"),
        ({"sources": []}, "sources"),
        ({"sources": [{"ids": ["geo.countries"]}]}, "type"),
        ({"sources": [{"type": "lite"}]}, "type"),
        ({"sources": [{"type": "modules", "ids": []}]}, "ids"),
        ({"sources": [{"type": "modules", "ids": {"geo.countries"}}]}, "ids"),
        ({"sources": [{"type": "modules", "paths": ["pack"]}]}, "paths"),
        ({"sources": [{"type": "datapacks"}]}, "paths"),
        ({"sources": [{"type": "datapacks", "paths": [""]}]}, "datapack path"),
        ({"sources": [{"type": "records", "name": "title"}]}, "input"),
        ({"source": "auto"}, r"Modules\("),
        ({"module_ids": ["geo.countries"]}, r"Modules\("),
        ({"datapack_paths": ["pack"]}, r"Datapacks\("),
        ({"records": {"input": "rows", "name": "title"}}, r"RecordSource\("),
        ({"sources": [{"type": "modules"}], "domains": ["geo"]}, "in sources"),
        ({"sources": [{"type": "modules"}], "routing_mode": "auto"}, "domain="),
        ({"sources": [{"type": "modules"}], "on_missing": "auto"}, r"Resolver\.to\("),
        ({"sources": [{"type": "modules"}], "default_to": None}, r"Resolver\.to\("),
        (
            {"sources": [{"type": "modules"}], "default_timeout": float("inf")},
            "default_timeout",
        ),
        ({"sources": [{"type": "modules"}], "default_timeout": 0}, "default_timeout"),
        ({"sources": [{"type": "modules"}], "confidence_threshold": 0.8}, "min_tier="),
        ({"sources": [{"type": "modules"}], "confidence_threshold": None}, "min_tier="),
        *(
            (
                {"sources": [{"type": "modules"}], "version": version},
                "unsupported .* version",
            )
            for version in (0, 2, True, 1.0, "1", None)
        ),
        ({"sources": [{"type": "modules"}], "max_query_length": 0}, "max_query_length"),
        ({"sources": [{"type": "modules"}], "cache_size": True}, "cache_size"),
        ({"sources": [{"type": "modules"}], "warm": "false"}, "warm"),
        ({"sources": [{"type": "modules"}], "trace": 1}, "trace"),
        (
            {"sources": [{"type": "modules"}], "sentinel_blocklist": "canada"},
            "sentinel_blocklist",
        ),
        (
            {"sources": [{"type": "modules"}], "sentinel_blocklist": [1]},
            "sentinel_blocklist",
        ),
        (
            {
                "sources": [{"type": "modules"}],
                "sentinel_blocklist": _CustomBlocklist(),
            },
            "sentinel_blocklist",
        ),
        (
            {"sources": [{"type": "modules"}], "normalizer": "my_module:normalizer"},
            "normalizer",
        ),
    ],
)
def test_invalid_specs_fail_before_opening(
    config: dict[str, object], error: str
) -> None:
    with (
        patch.object(Resolver, "from_datapacks") as open_packs,
        pytest.raises(ValidationError, match=error),
    ):
        Resolver.from_spec(config)

    open_packs.assert_not_called()


def test_data_dependent_validation_waits_for_resolver(geo_test_datapack: Path) -> None:
    with patch.object(
        Path, "exists", side_effect=AssertionError("looked at the filesystem")
    ):
        spec = ResolverSpec.model_validate(
            {
                "sources": [
                    {"type": "datapacks", "paths": [geo_test_datapack / "missing"]}
                ],
                "warm": False,
            }
        )
        assert ResolverSpec.model_validate_json(spec.model_dump_json()) == spec

    with pytest.raises(FileNotFoundError):
        Resolver.from_spec(spec)


def test_unvalidated_model_copy_is_rechecked() -> None:
    spec = ResolverSpec(sources=[Modules()]).model_copy(update={"cache_size": -1})
    with (
        patch.object(Resolver, "from_datapacks") as open_packs,
        pytest.raises(ValidationError, match="cache_size"),
    ):
        Resolver.from_spec(spec)
    open_packs.assert_not_called()


def test_opens_datapack_with_runtime_dependencies(
    geo_test_datapack: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class LocalResolver(Resolver):
        pass

    monkeypatch.chdir(geo_test_datapack.parent)
    spec = ResolverSpec.model_validate(
        {
            "sources": [Datapacks([geo_test_datapack.name])],
            "cache_size": 0,
            "max_query_length": 80,
            "default_timeout": 10,
            "capabilities": [ExactMatching()],
            "trace": True,
            "warm": False,
        }
    )
    sink = MemoryTraceSink()
    normalizer = TextNormalizer()
    tuning = SQLiteTuning(pool_size=1)
    blocklist = SentinelBlocklist(extra={"canada"})
    with LocalResolver.from_spec(
        spec,
        trace=sink,
        normalizer=normalizer,
        sqlite_tuning=tuning,
        sentinel_blocklist=blocklist,
    ) as resolver:
        assert isinstance(resolver, LocalResolver)
        assert resolver.resolve_id("United States", domain="geo") == "country/USA"
        assert sink.get_events()
        assert resolver.info.cache is None
        assert resolver.info.max_query_length == 80
        assert resolver._normalizer is normalizer
        assert resolver._open_options().sqlite_tuning is tuning
        assert resolver._sentinel_blocklist is blocklist
        assert resolver._default_timeout == 10
        assert resolver.capabilities == (ExactMatching(),)
        assert resolver._open_options().warm is False
    assert resolver.info.closed

    with Resolver.from_spec(spec, trace=False, sentinel_blocklist=None) as resolver:
        assert resolver._open_options().trace is False
        assert resolver._sentinel_blocklist is None


def test_round_trip_reopens_base_and_overlay(geo_test_datapack: Path) -> None:
    spec = ResolverSpec(sources=[Datapacks((geo_test_datapack,))], warm=False)
    with (
        Resolver.from_spec(spec) as base,
        base.augment(
            [{"iso3": "GBR", "alias": "Fixture Britain"}],
            link_on=["iso3"],
            add_aliases=["alias"],
            cache=False,
        ) as augmented,
    ):
        overlay_path = augmented._loaded_overlays[0].load_path
        composed_spec = ResolverSpec(
            sources=[Datapacks((geo_test_datapack, overlay_path))],
            warm=False,
        )
        with Resolver.from_spec(
            ResolverSpec.model_validate_json(composed_spec.model_dump_json())
        ) as reopened:
            assert reopened.resolve_id("Fixture Britain") == "country/GBR"


@pytest.mark.parametrize("options", [{}, {"exclude_none": True}])
@pytest.mark.parametrize(
    ("fields", "blocked"),
    [
        ({}, {"unknown"}),
        ({"sentinel_blocklist": None}, set()),
        (
            {"sentinel_blocklist": SentinelBlocklist(extra={"Canada"})},
            {"unknown", "Canada"},
        ),
        ({"sentinel_blocklist": SentinelBlocklist(replace={"Canada"})}, {"Canada"}),
    ],
)
def test_a_saved_recipe_keeps_its_blocklist(
    geo_test_datapack: Path,
    fields: dict[str, SentinelBlocklist | None],
    blocked: set[str],
    options: dict[str, bool],
) -> None:
    spec = ResolverSpec(sources=[Datapacks([geo_test_datapack])], warm=False, **fields)
    text = spec.model_dump_json(**options)
    # An unset field is left out of the JSON.
    assert ("sentinel_blocklist" in json.loads(text)) == bool(fields)
    restored = ResolverSpec.model_validate_json(text)
    assert restored == spec
    validator = pytest.importorskip("jsonschema").Draft202012Validator
    assert validator(ResolverSpec.model_json_schema()).is_valid(json.loads(text))

    def blocked_by(resolver: Resolver) -> set[str]:
        names = ["unknown", "Canada", "United States"]
        return {
            name
            for name in names
            if ReasonCode.SENTINEL_BLOCKED in resolver.resolve(name).reasons
        }

    with Resolver.from_spec(restored) as resolver:
        assert blocked_by(resolver) == blocked
    with Resolver.from_spec(
        restored, sentinel_blocklist=SentinelBlocklist()
    ) as resolver:
        assert blocked_by(resolver) == {"unknown"}
