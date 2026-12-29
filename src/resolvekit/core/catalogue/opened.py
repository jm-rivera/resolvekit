"""What the loader opened, as the resolver receives it."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from resolvekit.core.catalogue.inputs import ArtifactUse

if TYPE_CHECKING:
    from resolvekit.capabilities._compiler import CompiledCapabilities
    from resolvekit.core.registry import DomainPack
    from resolvekit.core.store.sqlite import SQLiteEntityStore


@dataclass(frozen=True)
class OpenedCatalogue:
    """What the loader opened for a resolver. Empty for an injected runner."""

    compiled: "CompiledCapabilities | None" = None
    packs: "Mapping[str, DomainPack]" = field(default_factory=dict)
    readers: "tuple[SQLiteEntityStore, ...]" = ()
    artifact_uses: tuple[ArtifactUse, ...] = ()

    @property
    def pack_types(self) -> dict[str, type]:
        return {pack_id: type(pack) for pack_id, pack in self.packs.items()}
