"""Resolver specs validate independently and open through the existing loaders."""

import inspect
import json
from pathlib import Path
from types import MappingProxyType
from unittest.mock import patch

import pytest
from pydantic import ValidationError

from resolvekit import Resolver, ResolverSpec, SentinelBlocklist, UnknownOutputError
from resolvekit.capabilities import ConfidenceThreshold, DefaultMatching
from resolvekit.core.engine import RoutingMode
from resolvekit.core.explain import MemoryTraceSink
from resolvekit.core.model import ReasonCode
from resolvekit.core.store.sqlite import SQLiteTuning
from resolvekit.core.util.normalization import TextNormalizer


class _CustomBlocklist(SentinelBlocklist):
    """A policy that JSON cannot describe."""


def test_json_round_trip_preserves_order_and_values() -> None:
    output = ["iso3", "name:en"]
    source = {
        "source": "datapacks",
        "datapack_paths": [Path("./base pack"), "overlay"],
        "domains": ["geo", "org"],
        "routing_mode": "explicit",
        "default_to": output,
        "on_missing": "null",
        "cache_size": 0,
        "warm": False,
    }
    spec = ResolverSpec.model_validate(source)
    output.reverse()

    assert spec.routing_mode is RoutingMode.EXPLICIT
    assert spec.default_to == ("iso3", "name:en")
    assert spec.datapack_paths == (Path("base pack"), Path("overlay"))
    assert ResolverSpec.model_validate_json(spec.model_dump_json()) == spec
    assert ResolverSpec.model_validate(spec.model_dump(mode="json")) == spec
    assert spec.model_dump(mode="json")["datapack_paths"] == [
        "base pack",
        "overlay",
    ]
    assert ResolverSpec.model_json_schema()["additionalProperties"] is False
    with pytest.raises(ValidationError, match="frozen"):
        spec.warm = True


@pytest.mark.parametrize(
    ("config", "error"),
    [
        ({}, "source"),
        ({"source": "records"}, "source"),
        ({"source": "modules"}, "module_ids"),
        ({"source": "datapacks"}, "datapack_paths"),
        ({"source": "modules", "module_ids": []}, "module_ids"),
        ({"source": "modules", "module_ids": {"geo.countries"}}, "module_ids"),
        ({"source": "lite", "domains": ["geo"]}, "domains"),
        ({"source": "datapacks", "datapack_paths": [""]}, "datapack path"),
        ({"source": "auto", "datapack_paths": ["pack"]}, "datapack_paths"),
        ({"source": "auto", "module_ids": ["geo.countries"]}, "module_ids"),
        ({"source": "auto", "routing_mode": "invalid"}, "routing_mode"),
        ({"source": "auto", "on_missing": "invalid"}, "on_missing"),
        ({"source": "auto", "default_to": [" "]}, "default_to"),
        ({"source": "auto", "default_to": "name:english_too_long"}, "default_to"),
        ({"source": "auto", "default_timeout": float("inf")}, "default_timeout"),
        ({"source": "auto", "default_timeout": 0}, "default_timeout"),
        ({"source": "auto", "confidence_threshold": 0.8}, "ConfidenceThreshold"),
        ({"source": "auto", "confidence_threshold": None}, "ConfidenceThreshold"),
        *(
            ({"source": "auto", "version": version}, "unsupported .* version")
            for version in (0, 2, True, 1.0, "1", None)
        ),
        ({"source": "auto", "max_query_length": 0}, "max_query_length"),
        ({"source": "auto", "cache_size": True}, "cache_size"),
        ({"source": "auto", "warm": "false"}, "warm"),
        ({"source": "auto", "trace": 1}, "trace"),
        ({"source": "auto", "sentinel_blocklist": "canada"}, "sentinel_blocklist"),
        ({"source": "auto", "sentinel_blocklist": [1]}, "sentinel_blocklist"),
        (
            {"source": "auto", "sentinel_blocklist": _CustomBlocklist()},
            "sentinel_blocklist",
        ),
        ({"source": "auto", "normalizer": "my_module:normalizer"}, "normalizer"),
    ],
)
def test_invalid_specs_fail_before_opening(
    config: dict[str, object], error: str
) -> None:
    with (
        patch.object(Resolver, "auto") as auto,
        patch.object(Resolver, "lite") as lite,
        patch.object(Resolver, "from_modules") as modules,
        patch.object(Resolver, "from_datapacks") as datapacks,
        pytest.raises(ValidationError, match=error),
    ):
        Resolver.from_spec(config)

    for constructor in (auto, lite, modules, datapacks):
        constructor.assert_not_called()


def test_data_dependent_validation_waits_for_resolver(geo_test_datapack: Path) -> None:
    with patch.object(
        Path, "exists", side_effect=AssertionError("looked at the filesystem")
    ):
        spec = ResolverSpec.model_validate(
            {
                "source": "datapacks",
                "datapack_paths": [geo_test_datapack],
                "default_to": "unregistered_custom_code",
                "warm": False,
            }
        )
        assert ResolverSpec.model_validate_json(spec.model_dump_json()) == spec

    with pytest.raises(UnknownOutputError, match="unregistered_custom_code"):
        Resolver.from_spec(spec)


def test_unvalidated_model_copy_is_rechecked() -> None:
    spec = ResolverSpec(source="auto").model_copy(update={"cache_size": -1})
    with (
        patch.object(Resolver, "auto") as auto,
        pytest.raises(ValidationError, match="cache_size"),
    ):
        Resolver.from_spec(spec)
    auto.assert_not_called()


@pytest.mark.parametrize(
    ("config", "constructor", "selection"),
    [
        ({"source": "auto", "domains": ["geo"]}, "auto", {"domains": ["geo"]}),
        ({"source": "lite"}, "lite", {"module_ids": None}),
        (
            {"source": "lite", "module_ids": ["geo.countries"]},
            "lite",
            {"module_ids": ["geo.countries"]},
        ),
        (
            {"source": "modules", "module_ids": ["geo.countries"]},
            "from_modules",
            {"module_ids": ["geo.countries"], "domains": None},
        ),
        (
            {"source": "datapacks", "datapack_paths": ["pack"], "domains": ["geo"]},
            "from_datapacks",
            {"datapack_paths": [Path("pack")], "domains": ["geo"]},
        ),
    ],
)
def test_dispatch_reuses_subclass_constructors_and_defaults(
    config: dict[str, object], constructor: str, selection: dict[str, object]
) -> None:
    class LocalResolver(Resolver):
        pass

    original = getattr(Resolver, constructor)
    expected = {
        name: param.default
        for name, param in inspect.signature(original).parameters.items()
        if param.default is not inspect.Parameter.empty
    }
    # from_spec passes capabilities only when the spec sets them and omits
    # confidence_threshold, so a subclass override's own defaults apply.
    expected.pop("capabilities")
    expected.pop("confidence_threshold")
    expected.update(selection)
    with patch.object(LocalResolver, constructor) as open_resolver:
        assert (
            LocalResolver.from_spec(MappingProxyType(config))
            is open_resolver.return_value
        )
    open_resolver.assert_called_once_with(**expected)


def test_opens_datapack_with_runtime_dependencies(
    geo_test_datapack: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class LocalResolver(Resolver):
        pass

    monkeypatch.chdir(geo_test_datapack.parent)
    spec = ResolverSpec.model_validate(
        {
            "source": "datapacks",
            "datapack_paths": [geo_test_datapack.name],
            "routing_mode": "explicit",
            "default_to": ["iso3", "name"],
            "cache_size": 0,
            "max_query_length": 80,
            "default_timeout": 10,
            "capabilities": [DefaultMatching(), ConfidenceThreshold(0.6)],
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
        assert resolver.resolve("United States", domain="geo") == "USA"
        assert sink.get_events()
        assert resolver.info.cache is None
        assert resolver.info.max_query_length == 80
        assert resolver._normalizer is normalizer
        assert resolver._open_options().sqlite_tuning is tuning
        assert resolver._sentinel_blocklist is blocklist
        assert resolver._default_timeout == 10
        assert resolver.profile.for_domain("geo").confidence_threshold == 0.6
        assert resolver._open_options().warm is False
    assert resolver.info.closed

    with Resolver.from_spec(spec, trace=False, sentinel_blocklist=None) as resolver:
        assert resolver._open_options().trace is False
        assert resolver._sentinel_blocklist is None


def test_round_trip_reopens_base_and_overlay(geo_test_datapack: Path) -> None:
    spec = ResolverSpec(
        source="datapacks", datapack_paths=(geo_test_datapack,), warm=False
    )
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
            source="datapacks",
            datapack_paths=(geo_test_datapack, overlay_path),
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
    spec = ResolverSpec(datapack_paths=[geo_test_datapack], warm=False, **fields)
    text = spec.model_dump_json(**options)
    # Recipes from before the field existed also omit it.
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
            if ReasonCode.SENTINEL_BLOCKED
            in resolver.resolve(name, as_result=True).reasons
        }

    with Resolver.from_spec(restored) as resolver:
        assert blocked_by(resolver) == blocked
    with Resolver.from_spec(
        restored, sentinel_blocklist=SentinelBlocklist()
    ) as resolver:
        assert blocked_by(resolver) == {"unknown"}
