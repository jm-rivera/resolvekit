"""Query normalization and validation (``QueryPreparer``).

Owns normalize, prepare-query, and invalid-query-result logic.
It depends only on the values passed to its constructor.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from resolvekit.core.engine import RoutingMode
from resolvekit.core.errors import UnknownDomainError
from resolvekit.core.model import (
    NormalizedText,
    Query,
    ReasonCode,
    ResolutionContext,
    ResolutionResult,
    ResolutionStatus,
)
from resolvekit.core.util.normalization import TextNormalizer

if TYPE_CHECKING:
    from resolvekit.core.engine.interfaces import ResolverBackend


def _auto_routing_domain_error() -> str:
    """Actionable message for ``domain=`` under the default AUTO routing mode.

    The module-level ``resolvekit.resolve()`` / ``resolvekit.snap()`` singleton
    runs in AUTO mode and exposes no way to switch routing, so the remedy is to
    build a resolver with explicit routing. The message uses the string form
    (``routing_mode="explicit"``) because the ``RoutingMode`` enum is not
    importable from the public namespace.
    """
    return (
        "domain= is not supported under the default AUTO routing mode "
        "(AUTO selects packs from the query itself). To filter by domain, "
        "build a resolver with explicit routing, e.g. "
        'resolvekit.Resolver.auto(routing_mode="explicit") or '
        'resolvekit.Resolver.from_modules(module_ids=[...], routing_mode="explicit"), '
        "then call .resolve(text, domain=...). Otherwise drop domain= and let "
        "AUTO decide."
    )


class QueryPreparer:
    """Normalize and prepare queries without depending on ``Resolver``.

    Constructed once in ``Resolver.__init__`` and reused across all calls.
    """

    def __init__(
        self,
        *,
        runner: ResolverBackend,
        normalizer: TextNormalizer,
        pack_normalizers: dict[str, TextNormalizer],
        max_query_length: int,
        routing_mode: RoutingMode | None,
        default_context: ResolutionContext,
    ) -> None:
        self._runner = runner
        self._normalizer = normalizer
        self._pack_normalizers = pack_normalizers
        self._max_query_length = max_query_length
        self._routing_mode = routing_mode
        self._default_context = default_context

    def normalize(self, text: str, pack_id: str | None = None) -> NormalizedText:
        """Normalize text using the configured normalizer.

        Uses a pack-specific normalization profile when ``pack_id`` is given
        and a matching normalizer exists. Otherwise uses the default profile.
        """
        if pack_id and pack_id in self._pack_normalizers:
            return self._pack_normalizers[pack_id].normalize_with_original(text)
        return self._normalizer.normalize_with_original(text)

    def validate_domains(
        self, domains: frozenset[str] | None, *, explicit_system: bool = False
    ) -> None:
        if domains:
            available_packs = self._runner.available_packs
            if available_packs:
                unknown = sorted(domains - available_packs)
                if unknown:
                    raise UnknownDomainError(unknown, sorted(available_packs))
            if self._routing_mode == RoutingMode.AUTO and not explicit_system:
                raise ValueError(_auto_routing_domain_error())

    def effective_context(self, context: ResolutionContext | None) -> ResolutionContext:
        return context if context is not None else self._default_context

    def prepare_query(
        self,
        text: str,
        context: ResolutionContext | None,
        domains: frozenset[str] | None,
        *,
        cut: bool = True,
    ) -> tuple[Query, ResolutionContext]:
        """Validate and prepare query for resolution.

        Performs routing validation, query-length truncation, and normalization.
        The length limit applies to what a user typed. Without *cut*, the text is
        used in full, as a stored name must be.

        Raises:
            ValueError: When domains are specified with AUTO routing mode.
            UnknownDomainError: When a domain name is not registered.
        """
        self.validate_domains(domains)
        effective_context = self.effective_context(context)
        if cut:
            text = text[: self._max_query_length]
        normalized = self.normalize(text)
        if normalized.original != text:
            normalized = normalized.model_copy(update={"original": text})

        query = Query(
            raw_text=text,
            normalized=normalized,
            domains=domains,
        )
        return query, effective_context

    @staticmethod
    def invalid_query_result(
        reason: ReasonCode = ReasonCode.INVALID_QUERY,
    ) -> ResolutionResult:
        """Return a stable result for empty / whitespace-only / non-string queries."""
        return ResolutionResult(
            status=ResolutionStatus.NO_MATCH,
            reasons=(reason,),
        )
