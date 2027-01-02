"""ID projections share decisions and avoid materializing rich cache hits."""

from unittest.mock import patch

from resolvekit import Resolver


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
        italy = other.resolve("Italy")
        with patch.object(other, "_resolve_input", return_value=italy):
            resolver.resolve = other.resolve
            assert resolver.resolve_id("France") == "country/ITA"


def test_id_preserves_class_level_scalar_wrapper():
    with Resolver.from_modules(module_ids=["geo.countries"], warm=False) as resolver:
        italy = resolver.resolve("Italy")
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
