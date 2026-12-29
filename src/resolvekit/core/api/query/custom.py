"""Open custom capabilities, and adapt their answers to the matcher step."""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import ExitStack
from dataclasses import dataclass, replace
from functools import partial
from inspect import isasyncgenfunction, iscoroutinefunction
from itertools import batched
from pathlib import Path
from typing import TYPE_CHECKING, Literal, cast

from resolvekit.capabilities import (
    Candidate,
    Capability,
    Fail,
    Match,
    Question,
    Reject,
)
from resolvekit.capabilities._compiler import BoundCapability, BoundMatcher
from resolvekit.capabilities._declarations import Ask
from resolvekit.core.config import get_cache_dir

if TYPE_CHECKING:
    from resolvekit.core.api.resolver import Resolver
    from resolvekit.core.engine import MultiPackRunner
    from resolvekit.core.model import EntityRecord

logger = logging.getLogger(__name__)

_READ_AT_ONCE = 500

type _Method = Callable[[Sequence[Question]], object]
type _Evidence = Literal["exact", "inexact", "rerank"]


@dataclass(frozen=True, slots=True)
class ResolverCatalogue:
    """The records of a live resolver, in the domains of one capability."""

    _resolver: Resolver
    _bound: BoundCapability

    @property
    def domains(self) -> frozenset[str]:
        return self._bound.domains

    def cache_dir(self, *depends_on: str) -> Path:
        capability = self._bound.capability
        key = {
            "version": capability.version,
            "depends_on": depends_on,
            "domains": sorted(self.domains),
            "data": [
                pack.content.model_dump(mode="json")
                for pack in self._resolver._selection.packs
                if pack.pack_id in self.domains
            ],
        }
        digest = hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()
        name = hashlib.sha256(capability.name.encode()).hexdigest()[:12]
        path = get_cache_dir() / "capabilities" / name / digest
        path.mkdir(parents=True, exist_ok=True)
        return path

    def names(self) -> Iterator[tuple[str, str]]:
        return self._resolver.names(domain=sorted(self.domains))

    def entities(self) -> Iterator[EntityRecord]:
        for domain in sorted(self.domains):
            store = self._resolver.store_for(domain)
            for ids in batched(sorted(store.all_entity_ids()), _READ_AT_ONCE):
                yield from store.bulk_get_entities(list(ids)).values()

    def get(self, entity_ids: Iterable[str], /) -> dict[str, EntityRecord]:
        ids = list(entity_ids)
        found: dict[str, EntityRecord] = {}
        for domain in sorted(self.domains):
            found |= self._resolver.store_for(domain).bulk_get_entities(ids)
        return found

    def allowed(
        self, question: Question, entity_ids: Iterable[str], /
    ) -> frozenset[str]:
        resolver = self._resolver
        query, context = resolver._query_preparer.prepare_query(
            question.text, question.context, question.domains or None
        )
        domains = sorted(question.domains or self.domains)
        runner = cast("MultiPackRunner", resolver._runner)  # The loader builds it.
        kept = runner.retain_in_scope(
            query, context, [(d, e) for e in entity_ids for d in domains]
        )
        return frozenset(entity_id for _, entity_id in kept)


def open_capabilities(
    resolver: Resolver, capabilities: Sequence[BoundCapability], cleanup: ExitStack
) -> tuple[BoundMatcher, ...]:
    """Enter each capability in order, and return what the resolver asks of it."""
    asked = []
    for bound in capabilities:
        declared = bound.capability
        try:
            opened = cleanup.enter_context(
                declared.open(ResolverCatalogue(resolver, bound))
            )
        except Exception as error:
            error.add_note(f"Raised by open() of {bound.path}")
            raise
        if not isinstance(opened, Capability):
            raise TypeError(
                f"open() of {bound.path} must yield a Capability, "
                f"got {type(opened).__name__}"
            )
        fields = getattr(type(declared), "__dataclass_fields__", {})
        settings = {n: getattr(declared, n) for n in fields}
        for evidence, method in _methods(opened, bound.path):
            ask = Ask(
                name=bound.label,
                function=partial(_answers, evidence, method, declared.overrides_stored),
                evidence=evidence,
                batch_size=declared.batch_size,
                version=declared.version,
            )
            asked.append(
                BoundMatcher(ask, bound.domains, capability=declared, settings=settings)
            )
    return tuple(asked)


def _methods(opened: Capability, path: str) -> list[tuple[_Evidence, _Method]]:
    """Return the ``_bulk`` form of each kind of method that the author wrote."""
    kind, base = type(opened), Capability
    written = [
        method
        for method, default in (
            (kind.match, base.match),
            (kind.match_bulk, base.match_bulk),
            (kind.search, base.search),
            (kind.search_bulk, base.search_bulk),
            (kind.rerank, base.rerank),
            (kind.rerank_bulk, base.rerank_bulk),
        )
        if method is not default
    ]
    if not written:
        raise TypeError(f"{path} overrides none of match(), search() and rerank()")
    if any(iscoroutinefunction(m) or isasyncgenfunction(m) for m in written):
        raise TypeError(f"{path} has an async method, which is not supported")
    found: list[tuple[_Evidence, _Method]] = []
    if kind.match in written or kind.match_bulk in written:
        found.append(("exact", opened.match_bulk))
    if kind.search in written or kind.search_bulk in written:
        found.append(("inexact", opened.search_bulk))
    if kind.rerank in written or kind.rerank_bulk in written:
        found.append(("rerank", opened.rerank_bulk))
    return found


def _answers(
    evidence: _Evidence, method: _Method, overrides: bool, questions: list[Question]
) -> list[tuple[Match, ...] | Reject | Fail]:
    """Put the answers in the order of the questions, for the matcher step."""
    reply = method(questions)
    if not isinstance(reply, Mapping):
        raise TypeError(
            f"return a dictionary from questions to answers, got {type(reply).__name__}"
        )
    if strangers := reply.keys() - set(questions):
        raise ValueError(f"{len(strangers)} keys of the reply are not questions")
    answers = [_checked(evidence, q, reply.get(q)) for q in questions]
    answers = [
        tuple(replace(m, overrides=overrides) for m in a) if isinstance(a, tuple) else a
        for a in answers
    ]
    faults = {a.reason for a in answers if isinstance(a, _Invalid)}
    for fault in sorted(faults):
        logger.warning("Invalid answer: %s", fault)
    return answers


class _Invalid(Fail):
    """An answer that the author did not mean as a failure."""


def _checked(  # noqa: PLR0911 Each fault has its own message.
    evidence: _Evidence, question: Question, answer: object
) -> tuple[Match, ...] | Reject | Fail:
    """Return the engine's form of one answer. An invalid one fails its question."""
    if answer is None:
        return ()
    if isinstance(answer, Fail) or (
        isinstance(answer, Reject) and evidence != "inexact"
    ):
        return answer
    if evidence == "exact":
        if isinstance(answer, Match):
            return (answer,)
        return _Invalid(
            f"match() returned {type(answer).__name__}; "
            "return a Match, Reject(), Fail() or None"
        )
    name = "search" if evidence == "inexact" else "rerank"
    if not isinstance(answer, (list, tuple)):
        return _Invalid(
            f"{name}() returned {type(answer).__name__}; "
            "return a list of Candidate objects or None"
        )
    found = []
    listed = {c.entity_id for c in question.candidates}
    for item in answer:
        if not isinstance(item, Candidate):
            return _Invalid(f"{name}() returned a list with {type(item).__name__}")
        if evidence == "rerank" and item.id not in listed:
            return _Invalid("rerank() named an entity that is not a candidate")
        found.append(
            Match(
                id=item.id,
                code=item.code,
                name=item.name,
                score=item.score,
                _accept=item.accept,
            )
        )
    return tuple(found)
