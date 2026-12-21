"""ID projections share decisions and avoid materializing rich cache hits."""

from unittest.mock import patch

from resolvekit import ResolutionContext, Resolver
from resolvekit.core.api import cache


def test_id_is_projected_before_materializing_public_candidates():
    context = ResolutionContext(languages=["en"])
    with Resolver.from_modules(module_ids=["geo.countries"], warm=False) as resolver:
        with patch.object(
            cache, "_detach_mutables", wraps=cache._detach_mutables
        ) as detach:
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
