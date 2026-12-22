"""ID projections share decisions and avoid materializing rich cache hits."""

from unittest.mock import patch

from resolvekit import ResolutionContext, Resolver
from resolvekit.core.api import cache


def test_id_is_projected_before_materializing_public_candidates():
    context = ResolutionContext(languages=["en"])
    with (
        Resolver.from_modules(module_ids=["geo.countries"], warm=False) as resolver,
        patch.object(cache, "_detach_mutables", wraps=cache._detach_mutables) as detach,
    ):
        for _ in range(2):
            assert resolver.resolve_id("France", context=context) == "country/FRA"
        assert detach.call_count == 0
        rich = resolver.resolve("France", context=context, as_result=True)
        assert rich.candidates[0].entity_id == "country/FRA"
        rich.candidates[0].key_features["user"] = True
        assert resolver.resolve_id("France", context=context) == "country/FRA"
        other = resolver.resolve("France", context=context, as_result=True)
        assert "user" not in other.candidates[0].key_features
        assert other.explain().normalized_text == "france"
        assert detach.call_count == 2


def test_id_projection_preserves_public_dispatch():
    class Redirect(Resolver):
        def resolve(self, text, **kwargs):
            return super().resolve("Italy", **kwargs)

    with Redirect.from_modules(module_ids=["geo.countries"], warm=False) as resolver:
        assert resolver.resolve_id("France") == "country/ITA"


def test_id_honours_scalar_method_bound_to_another_resolver():
    with (
        Resolver.from_modules(module_ids=["geo.countries"], warm=False) as resolver,
        Resolver.from_modules(module_ids=["geo.countries"], warm=False) as other,
    ):
        italy = other.resolve("Italy", as_result=True)
        with patch.object(other, "_resolve_input", return_value=italy):
            resolver.resolve = other.resolve
            assert resolver.resolve_id("France") == "country/ITA"


def test_id_preserves_class_level_scalar_wrapper():
    with Resolver.from_modules(module_ids=["geo.countries"], warm=False) as resolver:
        italy = resolver.resolve("Italy", as_result=True)
        with patch.object(Resolver, "resolve", return_value=italy) as wrapped:
            assert resolver.resolve_id("France") == "country/ITA"
            wrapped.assert_called_once()


def test_explicit_id_preserves_subclass_input_signature():
    class Redirect(Resolver):
        def _resolve_input(
            self, text, *, domain, context, from_system, include_entity, timeout
        ):
            return super()._resolve_input(
                "IT",
                domain=domain,
                context=context,
                from_system=from_system,
                include_entity=include_entity,
                timeout=timeout,
            )

    with Redirect.from_modules(module_ids=["geo.countries"], warm=False) as resolver:
        assert resolver.resolve_id("FR", from_system="iso2") == "country/ITA"
