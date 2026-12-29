"""Fetch Wikidata English alt-labels for country entities via VALUES queries.

Queries the QIDs in the chunk's ``wikidataId`` codes in batches, filters the
alt-labels for English precision and returns alias rows keyed by entity id with
``source='wikidata'``.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
import urllib.error
from pathlib import Path
from typing import Any

from resolvekit.calibration.adapters._wikidata_client import sparql_request

logger = logging.getLogger(__name__)

USER_AGENT = "ResolveKit/1.0 (alias-enrich; https://github.com/jm-rivera/resolvekit)"

_QID_URI_PREFIX = "http://www.wikidata.org/entity/"
_QID_RE = re.compile(r"^Q[1-9][0-9]*$")

_ALIASES_TEMPLATE = """\
SELECT ?item ?altLabel WHERE {{
  VALUES ?item {{ {values} }}
  ?item skos:altLabel ?altLabel . FILTER(LANG(?altLabel) = "en")
}}
"""


def fetch_wikidata_en_aliases(
    *,
    codes_by_entity: dict[str, list[dict[str, Any]]],
    foreign_names_by_entity: dict[str, set[str]] | None = None,
    cache_dir: Path | None = None,
    user_agent: str = USER_AGENT,
    batch_size: int = 1000,
    request_delay: float = 0.5,
) -> dict[str, list[dict[str, Any]]]:
    """Fetch English Wikidata alt-labels for the countries in this chunk.

    Returns alias rows keyed by entity id, with ``source='wikidata'``, after the
    English-precision filter. Returns ``{}`` when the chunk has no ``wikidataId``
    codes. An empty WDQS result is cached as "no aliases".

    With ``cache_dir``, results are cached per chunk and per batch, so a failed
    batch does not discard the others.

    Raises:
        RuntimeError: If a batch fails in transport after retries, so that the
            chunk is retried.
    """
    qid_to_dcid = _qid_to_dcid(codes_by_entity)
    if not qid_to_dcid:
        return {}

    foreign_names = foreign_names_by_entity or {}
    valid_qids = sorted(qid_to_dcid)

    bindings = _fetch_or_load(
        qids=valid_qids,
        cache_dir=cache_dir,
        user_agent=user_agent,
        batch_size=batch_size,
        request_delay=request_delay,
    )

    out: dict[str, list[dict[str, Any]]] = {}
    for binding in bindings:
        item_uri = binding.get("item", {}).get("value", "")
        alt_label = binding.get("altLabel", {}).get("value", "")

        if not item_uri or not alt_label:
            continue

        qid = _parse_qid(item_uri)
        if qid is None:
            continue

        dcid = qid_to_dcid.get(qid.lower())
        if dcid is None or not dcid.startswith("country/"):
            continue

        if not _is_precise_en_alias(alt_label, endonyms=foreign_names.get(dcid, set())):
            continue

        out.setdefault(dcid, []).append(_alias_entry(alt_label))

    return out


def _fetch_or_load(
    *,
    qids: list[str],
    cache_dir: Path | None,
    user_agent: str,
    batch_size: int,
    request_delay: float,
) -> list[dict[str, Any]]:
    """Return bindings from cache if available, else fetch and optionally cache.

    A chunk-level file keyed on the full QID set sits above per-batch files, so a
    re-run fetches only the failed batches.
    """
    if cache_dir is not None:
        cache_file = _cache_path(cache_dir, qids)
        if cache_file.exists():
            logger.info("Wikidata alias fetch: reading cache from %s", cache_file)
            return json.loads(cache_file.read_text(encoding="utf-8"))

    bindings, all_ok = _fetch_batched(
        qids=qids,
        cache_dir=cache_dir,
        user_agent=user_agent,
        batch_size=batch_size,
        request_delay=request_delay,
    )

    # A chunk file for a partial result would stop the failed batches being retried.
    if cache_dir is not None and all_ok:
        cache_dir.mkdir(parents=True, exist_ok=True)
        cache_file = _cache_path(cache_dir, qids)
        cache_file.write_text(
            json.dumps(bindings, ensure_ascii=True),
            encoding="utf-8",
        )
        logger.info(
            "Wikidata alias fetch: cached %d bindings to %s",
            len(bindings),
            cache_file,
        )

    if not all_ok:
        raise RuntimeError(
            "Wikidata alias fetch: one or more batches failed transport after "
            "retries — successful batches are cached; re-run to resume the rest."
        )

    logger.info(
        "Wikidata alias fetch: %d bindings for %d QIDs", len(bindings), len(qids)
    )
    return bindings


def _fetch_batched(
    *,
    qids: list[str],
    cache_dir: Path | None,
    user_agent: str,
    batch_size: int,
    request_delay: float,
) -> tuple[list[dict[str, Any]], bool]:
    """Fetch alt-label bindings batch by batch.

    Returns ``(bindings, all_ok)``. ``all_ok`` is False when any batch failed in
    transport. An empty result is not a failure.
    """
    # QIDs are stored lower-case. SPARQL VALUES needs upper-case.
    canonical = [q.upper() for q in qids]

    out: list[dict[str, Any]] = []
    n_batches = 0
    n_failed = 0
    for i in range(0, len(canonical), batch_size):
        batch = canonical[i : i + batch_size]
        n_batches += 1

        bindings, ok = _load_or_fetch_batch(
            batch=batch, cache_dir=cache_dir, user_agent=user_agent
        )
        if not ok:
            # Fetch the remaining batches anyway.
            logger.warning(
                "Wikidata alias fetch: batch %d (%d QIDs) failed transport — "
                "will retry on re-run",
                i // batch_size + 1,
                len(batch),
            )
            n_failed += 1
            continue
        out.extend(bindings)

        if request_delay > 0 and i + batch_size < len(canonical):
            time.sleep(request_delay)

    return out, n_failed == 0


def _load_or_fetch_batch(
    *,
    batch: list[str],
    cache_dir: Path | None,
    user_agent: str,
) -> tuple[list[dict[str, Any]], bool]:
    """Load one batch from its per-batch cache, else fetch and cache it.

    Returns ``(bindings, ok)``. An empty result is cached as ``[]``. A transport
    failure returns ``ok=False`` and is not cached.
    """
    if cache_dir is not None:
        batch_file = _batch_cache_path(cache_dir, batch)
        if batch_file.exists():
            return json.loads(batch_file.read_text(encoding="utf-8")), True

    values = " ".join(f"wd:{q}" for q in batch)
    query = _ALIASES_TEMPLATE.format(values=values)
    try:
        bindings = sparql_request(
            query=query, user_agent=user_agent, timeout=60, raise_on_failure=True
        )
    except urllib.error.HTTPError as exc:
        if 400 <= exc.code < 500 and exc.code != 429:
            # Retrying cannot fix a client error, so warn and skip the batch. It is
            # not cached, so a later fix tries it again.
            logger.warning(
                "Wikidata alias fetch: skipping batch on permanent HTTP %d "
                "(%d QIDs) — %s",
                exc.code,
                len(batch),
                exc,
            )
            return [], True
        logger.warning("Wikidata alias fetch: batch transport failure: %s", exc)
        return [], False
    except Exception as exc:
        logger.warning("Wikidata alias fetch: batch transport failure: %s", exc)
        return [], False

    if cache_dir is not None:
        cache_dir.mkdir(parents=True, exist_ok=True)
        batch_file = _batch_cache_path(cache_dir, batch)
        batch_file.write_text(json.dumps(bindings, ensure_ascii=True), encoding="utf-8")

    return bindings, True


def _cache_path(cache_dir: Path, qids: list[str]) -> Path:
    """Return the chunk-level cache file path keyed on the sorted QID set."""
    digest = hashlib.sha256("|".join(sorted(qids)).encode()).hexdigest()[:16]
    return cache_dir / f"wikidata_en_altlabels_{digest}.json"


def _batch_cache_path(cache_dir: Path, batch: list[str]) -> Path:
    """Return the per-batch cache file path keyed on the sorted batch QID subset."""
    digest = hashlib.sha256("|".join(sorted(batch)).encode()).hexdigest()[:16]
    return cache_dir / f"wikidata_en_altlabels_batch_{digest}.json"


def _qid_to_dcid(
    codes_by_entity: dict[str, list[dict[str, Any]]],
) -> dict[str, str]:
    """Build a lower-cased QID to dcid map from the chunk's code rows.

    Drops values that are not ``Q``-form QIDs. One such value in the VALUES clause
    makes WDQS reject the whole batch with HTTP 400.
    """
    out: dict[str, str] = {}
    skipped = 0
    for dcid, code_rows in codes_by_entity.items():
        for row in code_rows:
            if row.get("code_system") == "wikidataId":
                qid_value = str(row.get("code_value", "")).lower()
                if not qid_value:
                    continue
                if not _QID_RE.match(qid_value.upper()):
                    skipped += 1
                    continue
                out[qid_value] = dcid
    if skipped:
        logger.warning(
            "Wikidata alias fetch: skipped %d malformed wikidataId value(s) "
            "(not Q-form) before query construction",
            skipped,
        )
    return out


def _is_precise_en_alias(text: str, *, endonyms: set[str]) -> bool:
    """Return False for forms likely to be noisy or non-English.

    Drops:
    (a) ≤3-char pure-alpha strings (ISO-2 codes, IOC codes: ``UK``, ``US``);
    (b) dotted or abbreviated forms, with any ``.`` (``S. Korea``, ``St.``);
    (c) text whose casefolded form equals an endonym in ``endonyms``
        (catches native-language names: ``Suomi`` for Finland, ``Misr``
        for Egypt).
    """
    if len(text) <= 3 and text.isalpha():
        return False
    if "." in text:
        return False
    return text.casefold() not in {e.casefold() for e in endonyms}


def _alias_entry(alt_label: str) -> dict[str, Any]:
    return {
        "alias_text": alt_label,
        "language": "en",
        "alias_type": "alias",
        "source": "wikidata",
    }


def _parse_qid(uri: str) -> str | None:
    if not uri.startswith(_QID_URI_PREFIX):
        return None
    qid = uri[len(_QID_URI_PREFIX) :]
    return qid if _QID_RE.match(qid) else None
