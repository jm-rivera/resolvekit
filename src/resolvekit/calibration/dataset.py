"""Calibration dataset models and labelling."""

from __future__ import annotations

import logging
import random
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict

if TYPE_CHECKING:
    from resolvekit.core.api.resolver import Resolver
    from resolvekit.core.engine.runner import PipelineRunner
    from resolvekit.core.store.interface import EntityStore


class LabeledExample(BaseModel):
    """One labelled example for calibration training."""

    model_config = ConfigDict(frozen=True)

    query_text: str
    expected_entity_id: str  # ground-truth DCID
    source_adapter: str  # which adapter produced this
    domain: str  # "geo" or "org"
    mutation_type: str | None = None  # perturbation type (synthetic adapter only)
    top_entity_id: str | None = None  # what resolver returned
    raw_score: float | None = (
        None  # heuristic score (= confidence when calibrate is identity)
    )
    label: int | None = None  # 1 if correct, 0 if wrong
    features_dict: dict[str, float] | None = None  # vectorized features for ML training


class CalibrationDataset(BaseModel):
    """Collection of labelled examples."""

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    domain: str
    examples: list[LabeledExample]

    @property
    def labeled_examples(self) -> list[LabeledExample]:
        """Only examples with scores and labels populated."""
        return [
            e for e in self.examples if e.raw_score is not None and e.label is not None
        ]

    @property
    def scores(self) -> list[float]:
        return [e.raw_score for e in self.labeled_examples]  # type: ignore[misc]

    @property
    def labels(self) -> list[int]:
        return [e.label for e in self.labeled_examples]  # type: ignore[misc]


def save_examples_jsonl(examples: list[LabeledExample], path: str | Path) -> None:
    """Save examples as JSONL."""
    with Path(path).open("w", encoding="utf-8") as f:
        for ex in examples:
            f.write(ex.model_dump_json() + "\n")


def load_examples_jsonl(path: str | Path) -> list[LabeledExample]:
    """Load examples from JSONL."""
    examples = []
    with Path(path).open(encoding="utf-8") as f:
        for line in f:
            if line.strip():
                examples.append(LabeledExample.model_validate_json(line))
    return examples


def _get_pack_runner(resolver: Resolver, domain: str) -> PipelineRunner | None:
    """Return the runner for *domain*, or None for a single-pack resolver."""
    from resolvekit.core.engine.multi_runner import MultiPackRunner

    runner = resolver._runner
    if isinstance(runner, MultiPackRunner) and domain in runner._runners:
        return runner._runners[domain]
    return None


def _get_iso2_for_entity(entity_id: str, store: EntityStore) -> str | None:
    """Return the alpha-2 code of the country that contains *entity_id*, in lowercase.

    Only ``contained_in`` relations are followed. ISO 3166-2 prefixes are not used,
    because many stores hold such a code without the relation, and the containment
    constraint would then filter the entity out.

    Returns None for a country (which is not contained in itself), for an entity
    with no path to a country, and for an unknown id.
    """
    entity = store.get_entity(entity_id)
    if entity is None:
        return None

    # If the entity itself has an exactly-2-char iso2 code it IS a country.
    for code in entity.codes:
        if code.system == "iso2" and len(code.value.strip()) == 2:
            return None

    visited: set[str] = {entity_id}
    queue: list[str] = [entity_id]
    depth = 0
    max_depth = 5

    while queue and depth < max_depth:
        next_queue: list[str] = []
        for current in queue:
            parents = store.get_relations(current, "contained_in")
            for parent_id in parents:
                if parent_id in visited:
                    continue
                visited.add(parent_id)
                parent = store.get_entity(parent_id)
                if parent is None:
                    continue
                for code in parent.codes:
                    if code.system == "iso2" and len(code.value.strip()) == 2:
                        return code.value.strip().lower()
                next_queue.append(parent_id)
        queue = next_queue
        depth += 1

    return None


def label_examples(
    examples: list[LabeledExample],
    resolver: Resolver,
    *,
    include_features: bool = False,
    context_enrichment_rate: float = 0.0,
) -> list[LabeledExample]:
    """Resolve unlabelled examples and label each by whether the top candidate is right.

    The raw score is taken from the runner, before calibration, so that a loaded
    calibrator does not train on its own output. Each example runs on the pack of
    its declared domain, bypassing the router, so that AUTO routing cannot mix
    domains.

    Args:
        examples: Unlabelled examples.
        resolver: Loaded Resolver instance.
        include_features: Whether to record the top candidate's raw features.
        context_enrichment_rate: Fraction of examples (0.0 to 1.0) resolved with
            the expected entity's country as a hint. A seeded RNG (seed=42)
            picks them. An example with no known country gets no hint.
    """
    logger = logging.getLogger(__name__)
    labeled: list[LabeledExample] = []
    n_labeled = 0
    n_no_candidates = 0
    n_exceptions = 0
    n_enriched = 0

    pack_runners: dict[str, PipelineRunner | None] = {}

    # ``as_of`` makes temporal constraints run. The other context fields are caller
    # hints, which training does not have.
    from resolvekit.core.model import ResolutionContext

    default_context = ResolutionContext(as_of=date.today())

    enrichment_rng = random.Random(42)
    should_enrich: list[bool] = []
    if context_enrichment_rate > 0.0:
        should_enrich = [
            enrichment_rng.random() < context_enrichment_rate for _ in examples
        ]

    for idx, ex in enumerate(examples):
        try:
            # A country hint runs the containment constraint, so that the model learns
            # from containment_pass.
            context = default_context
            if should_enrich and should_enrich[idx]:
                if ex.domain not in pack_runners:
                    pack_runners[ex.domain] = _get_pack_runner(resolver, ex.domain)
                target_runner_for_store = pack_runners[ex.domain]
                store = (
                    getattr(target_runner_for_store, "_store", None)
                    if target_runner_for_store is not None
                    else None
                )
                if store is not None:
                    iso2 = _get_iso2_for_entity(ex.expected_entity_id, store)
                    if iso2:
                        context = ResolutionContext(as_of=date.today(), country=iso2)
                        n_enriched += 1

            query, context = resolver._prepare_query(
                ex.query_text,
                context,
                None,
            )

            if ex.domain not in pack_runners:
                pack_runners[ex.domain] = _get_pack_runner(resolver, ex.domain)

            target_runner = pack_runners[ex.domain]
            if target_runner is not None:
                pipeline_result = target_runner.resolve_detailed(
                    query,
                    context,
                )
            else:
                pipeline_result = resolver._runner.resolve_detailed(
                    query,
                    context,
                )

            result = pipeline_result.result
            candidates = pipeline_result.candidates

            # ``result.entity_id`` is set only when RESOLVED. Using it would label a
            # correct top candidate 0 on AMBIGUOUS or NO_MATCH and bias the calibrator
            # low near the threshold.
            top_id: str | None = None
            if candidates:
                top_id = candidates[0].entity_id
            elif result.entity_id:
                top_id = result.entity_id

            raw_score: float | None = None
            if candidates:
                raw_score = candidates[0].scores.raw_score
            elif result.confidence is not None:
                raw_score = result.confidence

            if raw_score is None:
                n_no_candidates += 1
            else:
                n_labeled += 1

            label = 1 if top_id == ex.expected_entity_id else 0

            features_dict = None
            if include_features and candidates:
                feat = getattr(candidates[0], "features", None)
                if feat is not None and hasattr(feat, "to_dict"):
                    features_dict = feat.to_dict()

            labeled.append(
                ex.model_copy(
                    update={
                        "top_entity_id": top_id,
                        "raw_score": raw_score,
                        "label": label,
                        "features_dict": features_dict,
                    }
                )
            )
        except Exception:
            n_exceptions += 1
            logger.debug(
                "Resolution failed for %r",
                ex.query_text,
                exc_info=True,
            )
            labeled.append(ex)  # keep unlabelled

    logger.info(
        "Label stats: %d labeled, %d no-candidates, %d exceptions, "
        "%d enriched-with-country (of %d total)",
        n_labeled,
        n_no_candidates,
        n_exceptions,
        n_enriched,
        len(examples),
    )
    return labeled
