"""Verification of files selected by the pack loader."""

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path

from resolvekit._core.datapack import ArtifactFile, LoadedDataPack


@dataclass(frozen=True)
class ArtifactUse:
    """One argument to the domain pack factory, in argument order."""

    pack: LoadedDataPack
    role: str
    parameter: str

    @property
    def file(self) -> ArtifactFile:
        return self.pack.verified_artifact(self.role)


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
