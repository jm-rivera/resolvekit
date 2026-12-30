"""Labelled pairs for calibration: running the data adapters and splitting the result."""

from __future__ import annotations

import logging
import random
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from resolvekit.calibration.adapters.cldr import cldr_generate_geo_pairs
from resolvekit.calibration.adapters.geonames import geonames_generate_geo_pairs
from resolvekit.calibration.adapters.multilingual_names import (
    multilingual_generate_geo_pairs,
)
from resolvekit.calibration.adapters.synthetic import (
    synthetic_generate_geo_pairs,
    synthetic_generate_org_pairs,
)
from resolvekit.calibration.adapters.wikidata import (
    wikidata_generate_geo_pairs,
    wikidata_generate_org_pairs,
)
from resolvekit.calibration.dataset import LabeledExample

if TYPE_CHECKING:
    from resolvekit._core.store import EntityStore

logger = logging.getLogger(__name__)

# Maps adapter names to callables per domain.
# Every value is a kwargs-only free function returning list[LabeledExample].
ADAPTER_REGISTRY: dict[str, dict[str, Callable[..., list[LabeledExample]]]] = {
    "geo": {
        "cldr": cldr_generate_geo_pairs,
        "geonames": geonames_generate_geo_pairs,
        "multilingual_names": multilingual_generate_geo_pairs,
        "wikidata": wikidata_generate_geo_pairs,
        "synthetic": synthetic_generate_geo_pairs,
    },
    "org": {
        "wikidata": wikidata_generate_org_pairs,
        "synthetic": synthetic_generate_org_pairs,
    },
}


def _deduplicate_examples(
    examples: list[LabeledExample],
) -> list[LabeledExample]:
    """Deduplicate by (query_text, expected_entity_id), keeping first occurrence."""
    seen: set[tuple[str, str]] = set()
    result: list[LabeledExample] = []
    for e in examples:
        key = (e.query_text.lower(), e.expected_entity_id)
        if key not in seen:
            seen.add(key)
            result.append(e)
    return result


def run_adapters(
    domain: str,
    adapter_names: list[str],
    store: EntityStore,
    *,
    limit_per_adapter: int | None = None,
    cache_dir: str | Path | None = None,
) -> list[LabeledExample]:
    """Run calibration adapters and return deduplicated pairs.

    An error in an adapter stops the run.

    Raises:
        ValueError: If the domain or an adapter name is unknown, or if no adapter
            generates a pair.
    """
    if domain not in ADAPTER_REGISTRY:
        raise ValueError(
            f"No adapters for domain {domain!r}. "
            f"Known domains: {sorted(ADAPTER_REGISTRY)}"
        )
    domain_registry = ADAPTER_REGISTRY[domain]
    unknown = [name for name in adapter_names if name not in domain_registry]
    if unknown:
        raise ValueError(
            f"Unknown adapters for domain {domain!r}: {unknown}. "
            f"Known adapters: {sorted(domain_registry)}"
        )

    all_pairs: list[LabeledExample] = []
    resolved_cache_dir = Path(cache_dir) if cache_dir is not None else None

    for name in adapter_names:
        logger.info("Running adapter '%s'...", name)
        pairs = domain_registry[name](
            store=store, cache_dir=resolved_cache_dir, limit=limit_per_adapter
        )
        logger.info("  generated %d pairs", len(pairs))
        all_pairs.extend(pairs)

    if not all_pairs:
        raise ValueError(f"Adapters {adapter_names} generated no pairs from the store.")

    n_before = len(all_pairs)
    all_pairs = _deduplicate_examples(all_pairs)
    logger.info("Cross-adapter dedup: %d → %d pairs", n_before, len(all_pairs))

    return all_pairs


def query_stratified_split(
    *,
    examples: list[LabeledExample],
    eval_split: float,
    rng: random.Random,
) -> tuple[list[LabeledExample], list[LabeledExample]]:
    """Split by query text so all examples for a query go to same split.

    Falls back to class-stratified split if the query split produces
    a split with only one class.
    """
    if eval_split <= 0.0:
        result = list(examples)
        rng.shuffle(result)
        return result, []

    query_groups: dict[str, list[LabeledExample]] = defaultdict(list)
    for e in examples:
        query_groups[e.query_text.lower()].append(e)

    query_keys = sorted(query_groups.keys())
    rng.shuffle(query_keys)

    n_eval_queries = max(1, int(len(query_keys) * eval_split))
    eval_query_keys = set(query_keys[:n_eval_queries])

    train_examples = []
    eval_examples = []
    for key in query_keys:
        if key in eval_query_keys:
            eval_examples.extend(query_groups[key])
        else:
            train_examples.extend(query_groups[key])

    rng.shuffle(train_examples)

    if len({e.label for e in train_examples}) < 2 or (
        eval_examples and len({e.label for e in eval_examples}) < 2
    ):
        positives = [e for e in examples if e.label == 1]
        negatives = [e for e in examples if e.label == 0]
        rng.shuffle(positives)
        rng.shuffle(negatives)
        pos_split = max(1, int(len(positives) * (1.0 - eval_split)))
        neg_split = max(1, int(len(negatives) * (1.0 - eval_split)))
        # Ensure eval also gets at least one of each class; if impossible,
        # drop eval entirely so we don't produce misleading metrics.
        if pos_split >= len(positives) or neg_split >= len(negatives):
            logger.warning(
                "Not enough examples for a two-class eval split "
                "(positives=%d, negatives=%d). Training on all data with no eval.",
                len(positives),
                len(negatives),
            )
            train_examples = positives + negatives
            eval_examples = []
        else:
            train_examples = positives[:pos_split] + negatives[:neg_split]
            eval_examples = positives[pos_split:] + negatives[neg_split:]
        rng.shuffle(train_examples)

    return train_examples, eval_examples
