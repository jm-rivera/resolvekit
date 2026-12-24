"""Country groups as their publishers define them.

The groups ship in ``_data/groups/groups.json``, compiled from
``builder/data/groups/``. The file is read once per process, on first use.
"""

from resolvekit.core.groups.catalogue import (
    GroupDefinition,
    Member,
    PublishedList,
    Publisher,
    catalogue_identity,
    load_catalogue,
)
from resolvekit.core.groups.lookup import (
    GroupIndex,
    members_on,
    publisher_codes,
    publisher_labels,
    read_label,
    same_region,
    shipped_groups,
)
from resolvekit.core.groups.user_links import index_with_user_links

__all__ = [
    "GroupDefinition",
    "GroupIndex",
    "Member",
    "PublishedList",
    "Publisher",
    "catalogue_identity",
    "index_with_user_links",
    "load_catalogue",
    "members_on",
    "publisher_codes",
    "publisher_labels",
    "read_label",
    "same_region",
    "shipped_groups",
]
