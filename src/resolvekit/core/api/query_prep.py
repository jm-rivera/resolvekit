"""QueryPreparer — query normalization and validation collaborator.

Owns normalize, prepare-query, and invalid-query-result logic.
Depends on injected primitives at construction, not on the concrete Resolver
facade.
"""

from __future__ import annotations

import math
from numbers import Integral, Real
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


def _numeric_to_str(value: int | float) -> str:
    if isinstance(value, float) and math.isfinite(value) and value == int(value):
        return str(int(value))
    return str(value)


def coerce_lookup_input(value: object) -> str | None:
    if value is None or isinstance(value, str):
        return value
    if not isinstance(value, bool):
        if isinstance(value, Integral):
            return _numeric_to_str(int(value))
        if isinstance(value, Real):
            number = float(value)
            if math.isnan(number):
                return None
            return _numeric_to_str(number) if number.is_integer() else str(value)
    if isinstance(value, (list, tuple)) and value:
        err = TypeError(
            "resolve() takes a single string; for bulk lookup use rk.bulk(values=[...])"
        )
        setattr(err, "hint", "rk.bulk(values=[...])")  # noqa: B010
        raise err
    raise TypeError(
        f"resolve() text must be a str, int, or float; got {type(value).__name__!r}"
    )


def _auto_routing_domain_error() -> str:
    """Actionable message for ``domain=`` under the default AUTO routing mode.

    The module-level ``resolvekit.resolve()`` / ``resolvekit.snap()`` singleton
    runs in AUTO mode and exposes no way to switch routing, so the remedy is to
    build a resolver with explicit routing. The message names the public string
    spelling (``routing_mode="explicit"``) rather than the internal
    ``RoutingMode`` enum, which is not importable from the public namespace.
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
    """Owns normalization and query-preparation logic; no Resolver dependency.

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
        and a matching normalizer exists; falls back to the default profile.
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
    ) -> tuple[Query, ResolutionContext]:
        """Validate and prepare query for resolution.

        Performs routing validation, query-length truncation, and normalization.

        Raises:
            ValueError: When domains are specified with AUTO routing mode.
            UnknownDomainError: When a domain name is not registered.
        """
        self.validate_domains(domains)
        effective_context = self.effective_context(context)
        text = text[: self._max_query_length]
        normalized = self.normalize(text)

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
