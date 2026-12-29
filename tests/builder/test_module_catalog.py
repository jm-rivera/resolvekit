from resolvekit.builder.module_catalog import (
    REMOTE_MODULE_IDS,
    DistributionStrategy,
    module_entry,
)


def test_geo_cities_is_remote() -> None:
    assert module_entry("geo.cities").distribution is DistributionStrategy.REMOTE


def test_geo_countries_is_bundled() -> None:
    assert module_entry("geo.countries").distribution is DistributionStrategy.BUNDLED


def test_remote_module_ids_is_public_frozenset() -> None:
    assert isinstance(REMOTE_MODULE_IDS, frozenset)
    assert "geo.cities" in REMOTE_MODULE_IDS


def test_old_constants_absent() -> None:
    import resolvekit.builder.module_catalog as m

    assert not hasattr(m, "REMOTE_SIZE_CUTOFF_BYTES")
    assert not hasattr(m, "_REMOTE_MODULE_IDS")
