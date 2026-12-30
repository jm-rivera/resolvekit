"""Query normalization and validation (``QueryPreparer``)."""

from __future__ import annotations

from contextlib import suppress
from typing import TYPE_CHECKING

from resolvekit._core.engine.multi_runner import MultiPackRunner, scoped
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

        Performs domain validation, query-length truncation, and normalization. The
        query has the packs to search for *domains*, and the context what to search in
        them.
        Quotation marks around the text, unseen characters and full-width letters are
        left out, unless the text is stored with them. All of this applies to what a
        user typed. Without *cut*, the text is used as it is, as a stored name must be.

        Raises:
            UnknownDomainError: When a domain name is not registered.
        """
        self.validate_domains(domains)
        domains, effective_context = scoped(
            self._runner, domains, self.effective_context(context)
        )
        text = without_lone_surrogates(text)
        if cut:
            text = text[: self._max_query_length]
        plain = self._without_wrapping(text, domains) if cut else text
        normalized = self.normalize(plain)
        if normalized.original != plain:
            normalized = normalized.model_copy(update={"original": plain})
        query = Query(raw_text=plain, normalized=normalized, domains=domains)
        query._typed = text
        return query, effective_context

    def _without_wrapping(self, text: str, domains: frozenset[str] | None) -> str:
        """Return the plain text, or as much of it as a name or code is stored with."""
        plain = plain_text(text)
        if plain in {"", " ".join(text.split())}:
            return text
        within = unwrapped(text)
        if isinstance(self._runner, MultiPackRunner):
            forms = {text: plain, within: plain}
            forms[without_end_stop(within)] = without_end_stop(plain)
            for form, plain_form in forms.items():
                # The search reads the same data next, and reports a failure.
                with suppress(Exception):
                    if form != plain_form and self._runner.stores_apart(
                        form, plain_form, domains
                    ):
                        return form
        return plain

    @staticmethod
    def invalid_query_result(
        reason: ReasonCode = ReasonCode.INVALID_QUERY,
    ) -> ResolutionResult:
        """Return a stable result for empty / whitespace-only / non-string queries."""
        return ResolutionResult(
            status=ResolutionStatus.NO_MATCH,
            reasons=(reason,),
        )
