"""Diagnostics namespace classes for ``Resolver.diagnostics``."""

from __future__ import annotations

from typing import TYPE_CHECKING

from resolvekit._core.api.entities.relations import unresolved_relations
from resolvekit._core.api.query.operation import Operation
from resolvekit._core.model import ResolutionContext

if TYPE_CHECKING:
    from resolvekit._core.api.cache import CacheInfo
    from resolvekit._core.api.resolver import Resolver
    from resolvekit._core.model import CandidateSummary, EntityRecord
    from resolvekit._core.model.inspection import InspectionReport


class _CacheNamespace:
    """Cache sub-namespace accessible as ``resolver.diagnostics.cache``."""

    __slots__ = ("_resolver",)

    def __init__(self, resolver: Resolver) -> None:
        self._resolver = resolver

    def info(self) -> CacheInfo | None:
        """Return cache statistics, or None when the cache is off.

        Returns:
            A :class:`~resolvekit.types.CacheInfo` named-tuple
            with fields ``(hits, misses, maxsize, currsize)``, or ``None``
            when no cache was configured (``cache_size=0``).
        """
        if self._resolver._query_cache is None:
            return None
        return self._resolver._query_cache.info()

    def clear(self) -> None:
        """Evict all query-cache entries and reset hit/miss counters.

        No-op when the cache is off (``cache_size=0``).
        """
        if self._resolver._query_cache is not None:
            self._resolver._query_cache.clear()


class _DiagnosticsNamespace:
    """Diagnostics namespace accessible as ``resolver.diagnostics``.

    Provides ``inspect``, ``search``, and the ``cache`` sub-namespace.
    """

    __slots__ = ("_cache_ns", "_resolver")

    def __init__(self, resolver: Resolver) -> None:
        self._resolver = resolver
        self._cache_ns = _CacheNamespace(resolver)

    @property
    def cache(self) -> _CacheNamespace:
        """Cache sub-namespace with ``info()`` and ``clear()``."""
        return self._cache_ns

    def inspect(
        self,
        text: str,
        *,
        domain: str | list[str] | None = None,
    ) -> InspectionReport:
        """Diagnostic helper: report how *text* matches across known data.

        Returns an :class:`~resolvekit.InspectionReport` showing exact code
        matches, exact name matches, and the top-5 fuzzy candidates
        (unfiltered by the decision-policy score threshold).

        Code matches are ordered by the name of the code system. An entity that
        several systems match is listed once, under the first of them.

        This is a debugging tool. Use ``resolver.resolve()`` for production
        resolution.

        Args:
            text: Query text to inspect.
            domain: Optional domain filter (same semantics as
                ``resolver.resolve()``).

        Returns:
            InspectionReport with match details.  An invalid or empty *text*
            gives a report without matches.

        Raises:
            UnknownDomainError: If *domain* names a domain that is not loaded.
            ValueError: If *domain* is an empty list or has a dotted name.
            ResolverClosedError: If the resolver has been closed.
        """
        with Operation(self._resolver):
            from resolvekit._core.api.search.inspect import _run_inspection

            self._resolver._resolve_flow.check_options(domain, None)
            return _run_inspection(resolver=self._resolver, text=text, domain=domain)

    def search(
        self,
        text: str,
        *,
        top_k: int = 10,
        domain: str | list[str] | None = None,
        context: ResolutionContext | None = None,
    ) -> list[CandidateSummary]:
        """Return top-K candidates regardless of score threshold.

        Search runs the full pipeline (no decision step) plus per-candidate
        enrichment lookups.  The query cache does NOT apply — every call
        re-runs retrieval and scoring.

        Args:
            text: Text to search for candidates.
            top_k: Maximum number of candidates to return (default 10).
            domain: Optional domain(s) to route to.
            context: Optional resolution context.

        Returns:
            List of enriched :class:`~resolvekit.types.CandidateSummary`
            objects.  With one pack, they are ordered by score
            descending.  Across packs, they are ordered by match tier, then
            score.  May be shorter than ``top_k``.  Returns ``[]`` for
            empty or non-string input.

        Raises:
            UnknownDomainError: If *domain* names a domain that is not loaded.
            ValueError: If *domain* is an empty list or has a dotted name.
            ResolverClosedError: If the resolver has been closed.
        """
        with Operation(self._resolver):
            self._resolver._resolve_flow.check_options(domain, None)
            # A dict is outside this signature and is not checked.
            if (
                isinstance(context, ResolutionContext)
                and isinstance(text, str)
                and self._resolver._context_checks.warn_unmatchable(context, text)
                and context.parent_ids
            ):
                self._resolver._context_checks.warn_parent_terms(context.parent_ids)
            return self._resolver._search_internal(
                text, top_k=top_k, domain=domain, context=context
            )

    def unresolved_relations(
        self,
        entity_or_id: str | EntityRecord,
        *,
        relation: str | None = None,
    ) -> list[dict[str, object]]:
        """Return relation edges whose target_id does not resolve in loaded packs.

        Each dict has keys: ``"relation_type"``, ``"target_id"``,
        ``"valid_from"``, ``"valid_until"``.

        Diagnostics-only: there is no ``as_of`` filter — all edges (including
        temporally expired ones) are reported so nothing is hidden during
        debugging.  Filter ``"valid_until"`` yourself if needed.

        Args:
            entity_or_id: An EntityRecord, entity ID string, or exact
                canonical name/alias string.  Resolved deterministically via
                the same no-fuzzy path as ``Resolver.related()``.
            relation: When given, only inspect edges of this type.  ``None``
                inspects all edge types.  A type that no loaded module has
                gives a ``ResolvekitWarning``.

        Returns:
            List of dicts for edges whose ``target_id`` is absent from the
            loaded packs, in the original edge order.

        Raises:
            EntityNotFoundError: String *entity_or_id* matches no entity.
            AmbiguousResolutionError: String *entity_or_id* matches >1 entity.
            ResolverClosedError: If the resolver has been closed.
        """

        with Operation(self._resolver):
            entity = self._resolver._resolve_entity_arg(entity_or_id)
            edges = unresolved_relations(
                entity, runner=self._resolver._runner, relation=relation
            )
            if relation is not None and not edges:
                self._resolver._context_checks.warn_unknown_relation(relation)
            return edges
