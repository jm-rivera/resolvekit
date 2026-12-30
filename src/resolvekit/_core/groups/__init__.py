"""Country groups as their publishers define them.

The groups ship in ``_data/groups/groups.json``, compiled from
``builder/data/groups/``. The file is read once per process, on first use.
"""

from resolvekit._core.groups.catalogue import (
    GroupDefinition,
    Member,
    PublishedList,
    Publisher,
    Reuse,
    catalogue_identity,
    load_catalogue,
)
from resolvekit._core.groups.lookup import (
    GroupIndex,
    is_published_group,
    members_on,
    publisher_codes,
    publisher_labels,
    read_label,
    shipped_groups,
)
from resolvekit._core.groups.user_links import index_with_user_links

__all__ = [
    "GroupDefinition",
    "GroupIndex",
    "Member",
    "PublishedList",
    "Publisher",
    "Reuse",
    "catalogue_identity",
    "index_with_user_links",
    "is_published_group",
    "load_catalogue",
    "members_on",
    "publisher_codes",
    "publisher_labels",
    "read_label",
    "shipped_groups",
]
