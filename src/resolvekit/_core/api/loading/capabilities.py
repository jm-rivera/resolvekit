"""Open the custom capabilities of a resolver, and close them with it."""

from __future__ import annotations

import ctypes
import hashlib
import json
import sys
import threading
from collections.abc import Iterable, Iterator
from contextlib import ExitStack
from dataclasses import dataclass
from functools import partial
from inspect import isasyncgenfunction, iscoroutinefunction
from itertools import batched
from pathlib import Path
from typing import TYPE_CHECKING, cast

from resolvekit._core.api.query.capabilities import BoundMethod, read_replies
from resolvekit._core.config import get_cache_dir
from resolvekit._core.errors import CorrectionsError
from resolvekit._core.model import ResolutionContext
from resolvekit.capabilities import Capability

if TYPE_CHECKING:
    from resolvekit._core.api.query.capabilities import MethodName
    from resolvekit._core.api.resolver import Resolver
    from resolvekit._core.engine import MultiPackRunner
    from resolvekit._core.model import EntityRecord
    from resolvekit.capabilities import Question
    from resolvekit.capabilities._compiler import BoundCapability

_READ_AT_ONCE = 500
_METHODS: tuple[MethodName, ...] = ("match", "search", "rerank")


def data_identity(resolver: Resolver, domains: frozenset[str]) -> list[object]:
    """Identify the loaded data of *domains*, as JSON values."""
    return [
        pack.content.model_dump(mode="json")
        for pack in resolver._selection.packs
        if pack.pack_id in domains
    ]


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
            "data": data_identity(self._resolver, self.domains),
        }
        digest = hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()
        # A name can hold characters that a path cannot.
        name = hashlib.sha256(capability.name.encode()).hexdigest()[:12]
        path = get_cache_dir() / "capabilities" / name / digest
        path.mkdir(parents=True, exist_ok=True)
        return path

    def names(self) -> Iterator[tuple[str, str]]:
        return self._resolver._names_in(self.domains, ResolutionContext())

    def entities(self) -> Iterator[EntityRecord]:
        for domain in sorted(self.domains):
            store = self._resolver._runner.store_for_domain(domain)
            for ids in batched(sorted(store.all_entity_ids()), _READ_AT_ONCE):
                yield from store.bulk_get_entities(list(ids)).values()

    def get(self, entity_ids: Iterable[str], /) -> dict[str, EntityRecord]:
        ids = list(entity_ids)
        found: dict[str, EntityRecord] = {}
        for domain in sorted(self.domains):
            found |= self._resolver._runner.store_for_domain(domain).bulk_get_entities(
                ids
            )
        return found

    def allowed(self, question: Question, /) -> frozenset[str] | None:
        resolver = self._resolver
        # A question of your own may leave the domains out.
        domains = self.domains & (question.domains or self.domains)
        query, context = resolver._query_preparer.prepare_query(
            question.text, question.context._with_scopes(question._scopes), domains
        )
        runner = cast("MultiPackRunner", resolver._runner)
        if domains == self.domains and runner.admits_all(context, domains):
            return None
        return runner.admitted(query, context, domains)


class OpenCapabilities:
    """The custom capabilities of one resolver, from its opening to its closing.

    A forked child does not use what its parent opened. It opens the capabilities
    again when it first needs them, and never closes those of the parent.
    """

    def __init__(
        self, resolver: Resolver, declared: tuple[BoundCapability, ...]
    ) -> None:
        self._resolver = resolver
        self._declared = declared
        self._lock = threading.Lock()
        self._entered = ExitStack()
        self._methods: tuple[BoundMethod, ...] | None = None

    def methods(self) -> tuple[BoundMethod, ...]:
        """Return what the resolver asks, in the order of the selection.

        The first call in a process enters each ``open()``.
        """
        if (found := self._methods) is not None:
            return found
        with self._lock:
            if self._methods is None:
                entered = ExitStack()
                try:
                    self._methods = tuple(
                        method
                        for bound in self._declared
                        for method in self._enter(bound, entered)
                    )
                except BaseException:
                    # Raised even if an open() that is left here suppresses it.
                    entered.__exit__(*sys.exc_info())
                    raise
                self._entered = entered
            return self._methods

    def _enter(self, bound: BoundCapability, cleanup: ExitStack) -> list[BoundMethod]:
        catalogue = ResolverCatalogue(self._resolver, bound)
        try:
            opened = cleanup.enter_context(bound.capability.open(catalogue))
        except Exception as error:
            if isinstance(error, CorrectionsError):
                error._name_holders(self._held_elsewhere(error.offenders, bound))
            error.add_note(f"Raised by open() of {bound.path}")
            raise
        if not isinstance(opened, Capability):
            raise TypeError(
                f"open() of {bound.path} must yield a Capability, "
                f"got {type(opened).__name__}"
            )
        kinds = _written(type(opened), bound.path)
        resolver = self._resolver

        def is_closed() -> bool:
            return resolver._closed

        if bound.capability.overrides_stored and "match" not in kinds:
            raise TypeError(f"{bound.path} sets overrides_stored without a match()")
        logged: set[type[Exception]] = set()
        return [
            BoundMethod(
                bound,
                kind,
                partial(
                    read_replies,
                    bound.label,
                    kind,
                    getattr(opened, f"{kind}_bulk"),
                    is_closed,
                    logged,
                ),
                is_closed,
                logged,
            )
            for kind in kinds
        ]

    def _held_elsewhere(
        self, entity_ids: Iterable[str], bound: BoundCapability
    ) -> dict[str, str]:
        """Return the domain of each ID that only another domain than those has."""
        ids = set(entity_ids)
        runner = self._resolver._runner
        return {
            entity_id: domain
            for domain in sorted(runner.available_packs - bound.domains)
            for entity_id in runner.store_for_domain(domain).entity_types_by_id(ids)
        }

    def close(self) -> None:
        """Leave each ``open()``, the last one first."""
        with self._lock:
            entered, self._entered = self._entered, ExitStack()
        entered.close()

    def reset_after_fork(self) -> None:
        """Forget what the parent opened, without closing it."""
        self._lock = threading.Lock()
        # Python runs the rest of a suspended open() when it frees the generator. One
        # more reference, which nothing gives back, keeps the parent's exit code
        # from running here, also when the child ends.
        inherited = (self._entered, self._methods)
        ctypes.pythonapi.Py_IncRef(ctypes.py_object(inherited))
        self._entered = ExitStack()
        self._methods = None


def _written(kind: type[Capability], path: str) -> list[MethodName]:
    """Return the methods that the author wrote, in the single or the bulk form.

    Raises:
        TypeError: If a method is async, a class body has both forms of a
            method, or there is no method.
    """
    found: list[MethodName] = []
    for name in _METHODS:
        bulk = f"{name}_bulk"
        for base in kind.__mro__:
            # A class can take the default of Capability back.
            if all(
                vars(base).get(form) not in (None, getattr(Capability, form))
                for form in (name, bulk)
            ):
                raise TypeError(
                    f"{path}: the class {base.__name__} defines both {name}() and "
                    f"{bulk}(), and the resolver asks only {bulk}(). Keep {bulk}() if "
                    f"one call can answer many questions, and {name}() otherwise"
                )
        for form in (name, bulk):
            method = getattr(kind, form)
            if method is getattr(Capability, form):
                continue
            if iscoroutinefunction(method) or isasyncgenfunction(method):
                raise TypeError(f"{form}() of {path} is async, which is not supported")
            if name not in found:
                found.append(name)
    if not found:
        raise TypeError(
            f"{path} has none of match(), search(), rerank() and their _bulk forms"
        )
    return found
