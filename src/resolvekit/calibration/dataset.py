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
    from resolvekit.core.engine.interfaces import ResolverBackend
    from resolvekit.core.model import Query, ResolutionContext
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


def _domain_backend(
    resolver: Resolver, domain: str
) -> tuple[ResolverBackend, EntityStore]:
    """Return the runner and the store that hold *domain*."""
    from resolvekit.core.engine.multi_runner import MultiPackRunner

    store = resolver.store_for_domain(domain)
    runner = resolver._runner
    if isinstance(runner, MultiPackRunner):
        return runner._runners[domain], store
    return runner, store


def _describe_failure(
    runner: ResolverBackend, query: Query, context: ResolutionContext
) -> str:
    """Repeat a failed resolution with a trace and return the errors it caught."""
    from resolvekit.core.explain import EventType, MemoryTraceSink

    trace = MemoryTraceSink()
    runner.resolve_detailed(query, context, trace_sink=trace)
    return "; ".join(
        f"{event.data['error_type']}: {event.data['error']}"
        for event in trace.get_events()
        if event.event_type is EventType.ERROR and "error" in event.data
    )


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

    An example whose resolution fails stops the run, because its label would be
    unknown.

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

    Raises:
        ValueError: If the resolver has no data for the domain of an example.
        RuntimeError: If the resolver reports an error for an example.
    """
    logger = logging.getLogger(__name__)
    labeled: list[LabeledExample] = []
    n_labeled = 0
    n_no_candidates = 0
    n_enriched = 0

    # ``as_of`` makes temporal constraints run. The other context fields are caller
    # hints, which training does not have.
    from resolvekit.core.model import ResolutionContext, ResolutionStatus

    default_context = ResolutionContext(as_of=date.today())

    backends = {
        domain: _domain_backend(resolver, domain)
        for domain in {ex.domain for ex in examples}
    }

    enrichment_rng = random.Random(42)
    should_enrich: list[bool] = []
    if context_enrichment_rate > 0.0:
        should_enrich = [
            enrichment_rng.random() < context_enrichment_rate for _ in examples
        ]

    for idx, ex in enumerate(examples):
        runner, store = backends[ex.domain]

        # A country hint runs the containment constraint, so that the model learns
        # from containment_pass.
        context = default_context
        if should_enrich and should_enrich[idx]:
            iso2 = _get_iso2_for_entity(ex.expected_entity_id, store)
            if iso2:
                context = ResolutionContext(as_of=date.today(), country=iso2)
                n_enriched += 1

        query, context = resolver._prepare_query(ex.query_text, context, None)
        pipeline_result = runner.resolve_detailed(query, context)
        result = pipeline_result.result
        candidates = pipeline_result.candidates

        # The pipeline reports a fault as an ERROR status, or as a pack failure when
        # another source still answered.
        if result.status is ResolutionStatus.ERROR or result._pack_failures:
            reasons = [reason for _, codes in result._pack_failures for reason in codes]
            detail = _describe_failure(runner, query, context) or ", ".join(
                reasons or result.reasons
            )
            raise RuntimeError(
                f"Could not label {ex.query_text!r} from adapter "
                f"{ex.source_adapter!r} in domain {ex.domain!r}: "
                f"{detail}"
            )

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
        if include_features and candidates and candidates[0].features is not None:
            features_dict = candidates[0].features.to_dict()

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

    logger.info(
        "Label stats: %d labeled, %d no-candidates, "
        "%d enriched-with-country (of %d total)",
        n_labeled,
        n_no_candidates,
        n_enriched,
        len(examples),
    )
    return labeled
