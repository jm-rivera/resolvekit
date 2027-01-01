"""Private, relocatable copies of effective catalogue inputs."""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from typing import TYPE_CHECKING

from resolvekit._core.datapack import (
    DataPackLoader,
    LoadedDataPack,
    retained_inputs_only,
)

if TYPE_CHECKING:
    from pathlib import Path

    from resolvekit._core.catalogue.inputs import ArtifactUse
    from resolvekit._core.catalogue.selection import CatalogueSelection

# Built-in data formats, with locators fixed independently of original metadata.
# Only bundles of earlier versions have the last two, which nothing reads.
ARTIFACT_FILES = {
    "calibrator": "calibrator.json",
    "names": "entities.names",
    "model": "model.json",
    "symspell": "symspell.txt",
}
SQLITE_FILE = "entities.sqlite"
METADATA_FILE = "metadata.json"


@dataclass(frozen=True)
class RetainedCatalogue:
    selection: CatalogueSelection
    size_bytes: int

    @property
    def paths(self) -> list[Path]:
        return [pack.load_path for pack in self.selection.packs]


def retain_catalogue(
    selection: CatalogueSelection, uses: tuple[ArtifactUse, ...], directory: Path
) -> RetainedCatalogue:
    """Copy only the observed generation, then validate the independent copy."""
    from resolvekit._core.catalogue.selection import CatalogueSelection

    loaded: list[LoadedDataPack] = []
    size_bytes = 0
    for number, pack in enumerate(selection.packs):
        pack.assert_unchanged()
        pack_dir = directory / str(number)
        pack_dir.mkdir()
        database = pack.sqlite_snapshot
        shutil.copyfile(database.path, pack_dir / SQLITE_FILE)
        checksums = {"sqlite": database.digest}
        artifacts = {}
        used = [use.role for use in uses if use.pack is pack]
        # Roles the current plan leaves unused still matter: a variant opened
        # from the snapshot may select them.
        declared = [
            role for role in pack.metadata.artifacts or {} if role in ARTIFACT_FILES
        ]
        for role in dict.fromkeys([*used, *declared]):
            if role not in ARTIFACT_FILES:
                raise ValueError(f"Unknown retained artifact role {role!r}")
            file = pack.verified_artifact(role)
            file.assert_unchanged()
            digest = file.digest
            filename = ARTIFACT_FILES[role]
            shutil.copyfile(file.path, pack_dir / filename)
            file.assert_unchanged()
            checksums[role] = digest
            artifacts[role] = filename
        pack.assert_unchanged()

        metadata = pack.metadata.model_copy(
            update={
                "distribution": "bundled",
                "remote_artifacts": None,
                "checksums": checksums,
                "artifacts": artifacts or None,
                "store_file": SQLITE_FILE,
                "shipped": pack.is_shipped,
            }
        )
        metadata.to_file(pack_dir / METADATA_FILE)
        with retained_inputs_only():
            copied = DataPackLoader().load(pack_dir)
        if pack.content != copied.content:
            raise ValueError(
                f"Retaining {pack.module_id!r} changed its catalogue identity"
            )
        loaded.append(copied)
        size_bytes += sum(file.stat().st_size for file in pack_dir.iterdir())
    split = len(selection.bases)
    return RetainedCatalogue(
        CatalogueSelection(tuple(loaded[:split]), tuple(loaded[split:])), size_bytes
    )
