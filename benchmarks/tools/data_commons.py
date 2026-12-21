"""Google Data Commons /resolve adapter - online, cached.

Checks the pinned public snapshot and then the graph-specific local cache
before requesting uncached names from the graph. The public instance
uses DATACOMMONS_API_KEY when supplied.

The official ``datacommons-client`` library calls ``requests.post``
without a timeout, which occasionally hangs for 150+ seconds per call
against the live instance. We install a socket-level default
timeout in ``warmup()`` so those hangs surface as errors instead of
stalling the benchmark. Individual calls are still ~500ms when the
endpoint is warm.

Supports: entity_type={"country", "admin1", "admin2", "city"},
language={"en"}.
"""

from __future__ import annotations

import contextlib
import gzip
import hashlib
import json
import os
import socket
from functools import cache
from pathlib import Path
from typing import Any, ClassVar

from benchmarks.core.kernel import Query, Response
from benchmarks.core.toolspec import ToolSpec
from benchmarks.tools._util import _pkg_version
from benchmarks.tools.jsoncache import JsonCache

_DEFAULT_CACHE = Path("benchmarks/cache/data_commons")
_DC_INSTANCE = "datacommons.org"
_DEFAULT_TIMEOUT_S = 10.0
_SNAPSHOT = Path(__file__).resolve().parents[1] / "data" / "data_commons.json.gz"


@cache
def _snapshot() -> dict[str, list[str]]:
    with gzip.open(_SNAPSHOT, "rt", encoding="utf-8") as f:
        data = json.load(f)
    if data["instance"] != _DC_INSTANCE:
        raise ValueError("Data Commons cache belongs to another instance")
    return data["candidates"]


class DataCommonsAdapter:
    spec: ClassVar[ToolSpec] = ToolSpec(
        name="data_commons_resolve",
        distribution="datacommons-client",
        offline=False,
        entity_types=frozenset({"country", "admin1", "admin2", "city"}),
    )

    def __init__(
        self,
        *,
        cache_dir: Path | None = None,
        refresh: bool = False,
        dc_instance: str = _DC_INSTANCE,
        timeout: float = _DEFAULT_TIMEOUT_S,
    ) -> None:
        self._dc_instance = dc_instance.strip().strip("/") or _DC_INSTANCE
        root = Path(cache_dir) if cache_dir is not None else _DEFAULT_CACHE
        graph = hashlib.sha256(self._dc_instance.encode()).hexdigest()[:16]
        self._cache = JsonCache(root / graph)
        # The public resolver sends just the text. Custom graphs, caller-owned
        # caches and live refreshes must never use the public snapshot.
        self._use_snapshot = (
            cache_dir is None and self._dc_instance == _DC_INSTANCE and not refresh
        )
        self._refresh = refresh
        self._timeout = timeout
        self._client: Any = None
        try:
            from datacommons_client import DataCommonsClient
        except ImportError as exc:
            raise ImportError(
                "datacommons-client is required for DataCommonsAdapter. "
                "Install with: uv add datacommons-client"
            ) from exc
        self._client_class: Any = DataCommonsClient

    def warmup(self) -> None:
        self._cache.cache_dir.mkdir(parents=True, exist_ok=True)
        # Upstream client's requests.post has no timeout and occasionally
        # hangs indefinitely; cap at the socket layer so it surfaces as an
        # error instead of wedging the benchmark.
        socket.setdefaulttimeout(self._timeout)
        if self._client is None:
            kwargs = {"dc_instance": self._dc_instance}
            if self._dc_instance == _DC_INSTANCE:
                key = (
                    os.getenv("DATACOMMONS_API_KEY")
                    or os.getenv("DATA_COMMONS_API_KEY")
                    or os.getenv("DATA_COMMONS")
                )
                if key:
                    kwargs["api_key"] = key
            self._client = self._client_class(**kwargs)

    def fetch_names(self, names: list[str]) -> dict[str, Any]:
        """Request a public or custom graph without reading cached results."""
        assert self._client is not None, "call warmup() first"
        response = self._client.resolve.fetch_dcids_by_name(names=names)
        return response.to_dict()

    def resolve(self, query: Query) -> Response:
        text = query.text.strip()
        if not text:
            return Response(status="no_match")
        if self._use_snapshot:
            ids = _snapshot().get(text)
            if ids is not None:
                return _answer(ids)
        payload: dict[str, Any] | None = None
        if not self._refresh:
            payload = self._cache.read(text, query.language)
        if payload is None:
            try:
                payload = self.fetch_names([text])
            except Exception as exc:
                return Response(status="error", error=repr(exc))
            with contextlib.suppress(OSError):
                self._cache.write(text, query.language, payload)
        entities = payload.get("entities") or []
        candidates: list[str] = []
        for entity in entities:
            for cand in entity.get("candidates") or []:
                dcid = cand.get("dcid")
                if dcid:
                    candidates.append(str(dcid))
        return _answer(candidates)

    def version(self) -> str | None:
        return _pkg_version(self.spec.distribution)


def _answer(candidates: list[str]) -> Response:
    if not candidates:
        return Response(status="no_match")
    if len(candidates) == 1:
        return Response(
            status="match",
            match_ids=(candidates[0],),
        )
    return Response(
        status="ambiguous",
        match_ids=tuple(candidates),
    )
