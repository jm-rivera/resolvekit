"""Tests for the built-in ``custom`` factory registration in core.registry."""

from dataclasses import replace

import pytest

from resolvekit import Resolver
from resolvekit._core.registry import register_pack_factory
from resolvekit._packs.custom import GenericPack
from resolvekit._packs.org import OrgNormalizer, OrgPack


@pytest.fixture(autouse=True)
def _clean_registry():
    """Reset the factory registry and default registry before each test.

    Clears _pack_factories directly so the test exercises the built-in
    registration path, not any factory registered by another module's autouse
    fixture (e.g. test_generic_pack.py's ``register_pack_factory`` call).
    """
    from resolvekit._core import registry as reg

    saved = dict(reg._pack_factories)
    reg._pack_factories.clear()
    reg.reset_default_registry()
    yield
    reg._pack_factories.clear()
    reg._pack_factories.update(saved)
    reg.reset_default_registry()


class TestCustomFactoryRegistration:
    """_ensure_builtin_factories registers ``custom`` as GenericPack."""

    def test_get_pack_factory_returns_generic_pack_after_ensure(self):
        from resolvekit._core.registry import (
            _ensure_builtin_factories,
            get_pack_factory,
        )
        from resolvekit._packs.custom import GenericPack

        _ensure_builtin_factories()

        assert get_pack_factory("custom") is GenericPack

    def test_pre_registered_custom_factory_not_overwritten(self):
        from resolvekit._core.registry import (
            _ensure_builtin_factories,
            get_pack_factory,
            register_pack_factory,
        )

        class MyCustomPack:
            pass

        register_pack_factory("custom", MyCustomPack)
        _ensure_builtin_factories()

        assert get_pack_factory("custom") is MyCustomPack

    def test_geo_and_org_also_registered(self):
        from resolvekit._core.registry import (
            _ensure_builtin_factories,
            get_pack_factory,
        )
        from resolvekit._packs.custom import GenericPack

        _ensure_builtin_factories()

        assert get_pack_factory("geo") is not None
        assert get_pack_factory("org") is not None
        assert get_pack_factory("custom") is GenericPack

    def test_default_registry_includes_custom_pack(self):
        from resolvekit._core.registry import default_registry

        registry = default_registry()

        assert "custom" in registry.available_packs
        pack = registry.get("custom")
        assert pack is not None
        assert pack.pack_id == "custom"


class TestRecordRulesOfARegisteredPack:
    """A pack registered by the user declares how its records are stored."""

    class CurrencyPack(GenericPack):
        # OrgNormalizer removes the dashes of a "duns" code.
        record_rules = replace(
            GenericPack.record_rules,
            normalizer=OrgNormalizer(),
            code_columns=frozenset({"duns"}),
        )

        def __init__(self) -> None:
            super().__init__(domain="currency")

    @pytest.mark.parametrize("codes", [None, ["duns"]])
    def test_a_cached_build_is_not_used_for_other_rules(
        self, codes, tmp_path, monkeypatch
    ):
        monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(tmp_path))

        def resolve_code():
            with Resolver.from_records(
                [{"name": "Krone", "duns": "15-048"}],
                name="name",
                codes=codes,
                domain="currency",
                warm=False,
            ) as resolver:
                return resolver.resolve_id("15048")

        assert resolve_code() is None
        register_pack_factory("currency", self.CurrencyPack)
        assert resolve_code() == "currency/0"

        # The same class with other rules, as after an edit.
        edited = replace(
            self.CurrencyPack.record_rules,
            normalizer=GenericPack.record_rules.normalizer,
        )
        monkeypatch.setattr(self.CurrencyPack, "record_rules", edited)
        assert resolve_code() is None

    def test_undeclared_rules_are_those_of_the_domain(self):
        class UndeclaredPack(OrgPack):
            record_rules = None

        register_pack_factory("org", UndeclaredPack)
        with Resolver.from_records(
            [{"name": "Canon", "lei": "X1", "iso3": "ABC"}],
            name="name",
            domain="org",
            cache=False,
            warm=False,
        ) as resolver:
            assert resolver.code_systems() == {"lei"}
