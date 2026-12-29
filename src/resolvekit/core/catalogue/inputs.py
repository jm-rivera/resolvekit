"""Verification of files selected by the pack loader."""

from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from resolvekit.core.datapack import ArtifactFile, LoadedDataPack

if TYPE_CHECKING:
    from resolvekit.capabilities._compiler import CompiledCapabilities
    from resolvekit.core.registry import DomainPack
    from resolvekit.core.store.sqlite import SQLiteEntityStore


@dataclass(frozen=True)
class ArtifactUse:
    """One argument to the domain pack factory, in argument order."""

    pack: LoadedDataPack
    role: str
    parameter: str

    @property
    def file(self) -> ArtifactFile:
        return self.pack.verified_artifact(self.role)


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


_artifacts: ContextVar[dict[Path, ArtifactFile] | None] = ContextVar(
    "resolvekit_pack_artifacts", default=None
)


@contextmanager
def observe_artifacts(uses: Sequence[ArtifactUse]) -> Iterator[None]:
    """Attest eager reads and bind lazy consumers to their observed inputs."""
    files = {use.file.path: use.file for use in uses}
    for file in files.values():
        file.assert_unchanged()
    token = _artifacts.set(files)
    try:
        yield
    finally:
        _artifacts.reset(token)
    for file in files.values():
        file.assert_unchanged()


def observed_artifact(path: str) -> ArtifactFile | None:
    """Return the observation made by the loader that supplied this path."""
    files = _artifacts.get()
    return files.get(Path(path).absolute()) if files else None
