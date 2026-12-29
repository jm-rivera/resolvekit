"""Builder for geo DataPacks."""

from resolvekit.shared.build import BaseDataPackBuilder


class GeoDataPackBuilder(BaseDataPackBuilder):
    """Builds geo DataPack artifacts."""

    DOMAIN_PACK_ID = "geo"
    FEATURE_SCHEMA_VERSION = "geo.features.v1"
