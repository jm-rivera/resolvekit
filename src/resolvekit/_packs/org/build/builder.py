"""Builder for org DataPacks."""

from resolvekit._shared.build import BaseDataPackBuilder


class OrgDataPackBuilder(BaseDataPackBuilder):
    """Builds org DataPack artifacts."""

    DOMAIN_PACK_ID = "org"
    FEATURE_SCHEMA_VERSION = "org.features.v1"
