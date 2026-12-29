"""Find entities whose names mean the same as a text."""

from __future__ import annotations

import hashlib
import os
import tempfile
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol, override

from resolvekit.capabilities._declarations import (
    Capability,
    Entries,
    Match,
    _unit_interval,
)
from resolvekit.core.config import get_cache_dir

if TYPE_CHECKING:
    import numpy as np

# Bump when the layout of the saved index changes.
_INDEX_VERSION = 1
# Names embedded in one call to the model.
_BUILD_BATCH = 4096
# Names that the 1-bit scan passes on to the exact comparison.
_RESCORED = 1000


class EmbeddingModel(Protocol):
    """Turns texts into vectors.

    Attributes:
        name: Identifies the model and its version. An index that was saved with
            another name is not used.
    """

    @property
    def name(self) -> str: ...

    def embed(
        self, texts: list[str], *, kind: Literal["query", "document"]
    ) -> Sequence[Sequence[float]] | np.ndarray:
        """Return one vector for each text, in order."""
        ...


@dataclass(frozen=True, slots=True)
class _Index:
    """The vectors of the distinct names, and the entities that have each name.

    Attributes:
        bits: The sign of each component, packed into 64-bit words.
        parts: Each vector as 8-bit integers.
        scales: What turns the parts of each vector back into a unit vector.
        owners: The entity IDs of each name.
    """

    bits: np.ndarray
    parts: np.ndarray
    scales: np.ndarray
    owners: list[tuple[str, ...]]


@dataclass(frozen=True, slots=True)
class SemanticSearch(Capability):
    """Suggest the entities whose names are closest in meaning to a text.

    The names are embedded when a resolver first opens with the data and the model,
    and the index is saved in the cache directory. It needs NumPy.

    Attributes:
        model: Embeds the names and the texts.
        accept_from: The lowest cosine similarity at which a suggestion can become
            the result. It depends on the model, so it has no default.
        limit: The most entities to suggest for a text.
    """

    model: EmbeddingModel
    accept_from: float
    limit: int = 10

    def __post_init__(self) -> None:
        accept_from = _unit_interval(self.accept_from, "accept_from")
        object.__setattr__(self, "accept_from", accept_from)
        if type(self.limit) is not int or self.limit < 1:
            raise ValueError(f"limit must be a positive integer, got {self.limit!r}")

    @override
    def build(self, entries: Entries) -> _Index:
        owners: defaultdict[str, dict[str, None]] = defaultdict(dict)
        for name, entity_id in entries.names():
            owners[name][entity_id] = None
        # Sorted, so that equal data has one key whatever order it is stored in.
        names = sorted(owners)
        vectors = _load_or_embed(self.model, names)
        return _Index(*vectors, [tuple(owners[name]) for name in names])

    @override
    def find(self, texts: list[str], index: _Index) -> list[list[Match]]:
        if not index.owners:
            return [[] for _ in texts]
        queries = _unit_vectors(self.model.embed(texts, kind="query"))
        return [self._nearest(query, index) for query in queries]

    def _nearest(self, query: np.ndarray, index: _Index) -> list[Match]:
        import numpy as np

        rows = np.arange(len(index.owners))
        if len(rows) > _RESCORED:
            differing = np.bitwise_count(index.bits ^ _packed(query[None])).sum(
                axis=1, dtype=np.uint16
            )
            rows = np.argpartition(differing, _RESCORED)[:_RESCORED]
        scores = (index.parts[rows].astype(np.float32) @ query) * index.scales[rows]
        best: dict[str, float] = {}
        # Ties follow the order of the names, so that the answer does not vary.
        for position in np.lexsort((rows, -scores)):
            for entity_id in index.owners[rows[position]]:
                best.setdefault(entity_id, float(scores[position]))
            if len(best) >= self.limit:
                break
        return [
            Match(id=entity_id, score=min(max(score, 0.0), 1.0))
            for entity_id, score in list(best.items())[: self.limit]
        ]


def _load_or_embed(
    model: EmbeddingModel, names: list[str]
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    import numpy as np

    digest = hashlib.sha256(f"{_INDEX_VERSION}\0{model.name}\0".encode())
    for name in names:
        digest.update(f"{len(name)}:{name}".encode())
    path = Path(get_cache_dir()) / "semantic" / f"{digest.hexdigest()}.npz"
    if path.is_file():
        with np.load(path, allow_pickle=False) as saved:
            return saved["bits"], saved["parts"], saved["scales"]
    if not names:
        empty = np.zeros((0, 0))
        return empty, empty, empty
    blocks = [
        _quantized(
            _unit_vectors(
                model.embed(names[start : start + _BUILD_BATCH], kind="document")
            )
        )
        for start in range(0, len(names), _BUILD_BATCH)
    ]
    bits, parts, scales = (
        np.concatenate(column) for column in zip(*blocks, strict=True)
    )
    if len(parts) != len(names):
        raise ValueError(
            f"Model {model.name!r} returned {len(parts)} vectors for {len(names)} texts"
        )
    _save(path, bits=bits, parts=parts, scales=scales)
    return bits, parts, scales


def _save(path: Path, **arrays: Any) -> None:
    """Write the index so that no reader sees a part of it."""
    import numpy as np

    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(handle, "wb") as file:
            np.savez(file, **arrays)
        Path(temporary).replace(path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def _unit_vectors(vectors: Any) -> np.ndarray:
    import numpy as np

    array = np.asarray(vectors, dtype=np.float32)
    lengths = np.linalg.norm(array, axis=1, keepdims=True)
    # A text without a known word has a zero vector, which is close to nothing.
    return array / np.where(lengths > 0, lengths, 1)


def _packed(vectors: np.ndarray) -> np.ndarray:
    import numpy as np

    bits = np.packbits(vectors > 0, axis=1)
    padding = -bits.shape[1] % 8
    return np.pad(bits, ((0, 0), (0, padding))).view(np.uint64)


def _quantized(vectors: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    import numpy as np

    largest = np.abs(vectors).max(axis=1)
    scales = np.where(largest > 0, largest, 1) / 127
    parts = np.round(vectors / scales[:, None]).astype(np.int8)
    return _packed(vectors), parts, scales.astype(np.float32)
