"""Query normalization and validation (``QueryPreparer``)."""

from __future__ import annotations

from contextlib import suppress
from typing import TYPE_CHECKING

from resolvekit._core.engine.multi_runner import MultiPackRunner
from resolvekit._core.errors import UnknownDomainError
from resolvekit._core.model import (
    NormalizedText,
    Query,
    ReasonCode,
    ResolutionContext,
    ResolutionResult,
    ResolutionStatus,
)
from resolvekit._core.util.lookup_input import without_lone_surrogates
from resolvekit._core.util.name_forms import (
    plain_text,
    unwrapped,
    without_end_stop,
)
from resolvekit._core.util.normalization import TextNormalizer

if TYPE_CHECKING:
    from resolvekit._core.engine.interfaces import ResolverBackend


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
        default_context: ResolutionContext,
    ) -> None:
        self._runner = runner
        self._normalizer = normalizer
        self._pack_normalizers = pack_normalizers
        self._max_query_length = max_query_length
        self._default_context = default_context

    def normalize(self, text: str, pack_id: str | None = None) -> NormalizedText:
        """Normalize text using the configured normalizer.

        Uses a pack-specific normalization profile when ``pack_id`` is given
        and a matching normalizer exists. Otherwise uses the default profile.
        """
        text = without_lone_surrogates(text)
        if pack_id and pack_id in self._pack_normalizers:
            return self._pack_normalizers[pack_id].normalize_with_original(text)
        return self._normalizer.normalize_with_original(text)

    def validate_domains(self, domains: frozenset[str] | None) -> None:
        """Raise UnknownDomainError if one of *domains* is not loaded."""
        available = self._runner.available_packs
        if domains and (unknown := sorted(domains - available)):
            raise UnknownDomainError(unknown, sorted(available))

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

        Performs domain validation, query-length truncation, and normalization.
        Quotation marks around the text, unseen characters and full-width letters are
        left out, unless the text is stored with them. All of this applies to what a
        user typed. Without *cut*, the text is used as it is, as a stored name must be.

        Raises:
            UnknownDomainError: When a domain name is not registered.
        """
        self.validate_domains(domains)
        effective_context = self.effective_context(context)
        text = without_lone_surrogates(text)
        if cut:
            text = text[: self._max_query_length]
        query = self._query(text, domains)
        if cut and plain_text(text) not in {"", " ".join(text.split())}:
            query = self._without_wrapping(query, effective_context)
        return query, effective_context

    def _query(self, text: str, domains: frozenset[str] | None) -> Query:
        normalized = self.normalize(text)
        if normalized.original != text:
            normalized = normalized.model_copy(update={"original": text})
        return Query(raw_text=text, normalized=normalized, domains=domains)

    def _without_wrapping(self, query: Query, context: ResolutionContext) -> Query:
        """Return *query* with its plain text, or as much of it as is stored."""
        typed = query.raw_text
        within = unwrapped(typed)
        for text in dict.fromkeys((typed, within, without_end_stop(within))):
            # The search reads the same data next, and reports a failure.
            with suppress(Exception):
                form = self._query(text, query.domains)
                if (
                    isinstance(self._runner, MultiPackRunner)
                    and self._runner.stored_text(form, context).owners
                ):
                    return form
        return self._query(plain_text(typed), query.domains)

    @staticmethod
    def invalid_query_result(
        reason: ReasonCode = ReasonCode.INVALID_QUERY,
    ) -> ResolutionResult:
        """Return a stable result for empty / whitespace-only / non-string queries."""
        return ResolutionResult(
            status=ResolutionStatus.NO_MATCH,
            reasons=(reason,),
        )
