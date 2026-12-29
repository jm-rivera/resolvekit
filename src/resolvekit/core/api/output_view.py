"""OutputView — a resolver bound to a fixed OutputSpec.

Forwarding dataclass: every call delegates to the underlying resolver's
private spec-aware helpers.  ``resolve_id`` always returns ``entity_id``
and is deliberately immune to the bound spec.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal, cast, overload

from resolvekit.core.api.output_spec import UNSET, OutputSpec
from resolvekit.core.api.query.match_policy import MinTier, TypePreference
from resolvekit.core.api.query.operation import Operation
from resolvekit.core.api.resolver import Resolver
from resolvekit.core.model import ResolutionContext, ResolutionResult
from resolvekit.core.model.crosswalk import Crosswalk


@dataclass(frozen=True, slots=True)
class OutputView:
    """A resolver bound to a fixed :class:`~resolvekit.core.api.output_spec.OutputSpec`.

    Forwards ``resolve`` / ``bulk`` / ``snap`` applying the compiled spec;
    ``resolve_id`` always returns the ``entity_id`` regardless of the bound
    output — it never pivots.

    Create via :meth:`~resolvekit.core.api.resolver.Resolver.to`::

        view = resolver.to("iso3")
        view.resolve("France")   # → "FRA"
        view.resolve_id("France")  # → "country/FRA"  (entity_id, not pivoted)
    """

    _resolver: Resolver
    _spec: OutputSpec

    @overload
    def resolve(
        self,
        text: object,
        *,
        as_result: Literal[True],
        domain: str | list[str] | None = None,
        context: ResolutionContext | dict[str, Any] | None = None,
        from_system: str | None = None,
        timeout: float | None = None,
        min_tier: MinTier | None = None,
        prefer_types: TypePreference = UNSET,
    ) -> ResolutionResult: ...
    @overload
    def resolve(
        self,
        text: object,
        *,
        as_result: Literal[False] = False,
        domain: str | list[str] | None = None,
        context: ResolutionContext | dict[str, Any] | None = None,
        from_system: str | None = None,
        timeout: float | None = None,
        min_tier: MinTier | None = None,
        prefer_types: TypePreference = UNSET,
    ) -> str | None: ...
    @overload
    def resolve(
        self,
        text: object,
        *,
        as_result: bool,
        domain: str | list[str] | None = None,
        context: ResolutionContext | dict[str, Any] | None = None,
        from_system: str | None = None,
        timeout: float | None = None,
        min_tier: MinTier | None = None,
        prefer_types: TypePreference = UNSET,
    ) -> ResolutionResult | str | None: ...
    def resolve(
        self,
        text: object,
        *,
        as_result: bool = False,
        domain: str | list[str] | None = None,
        context: ResolutionContext | dict[str, Any] | None = None,
        from_system: str | None = None,
        timeout: float | None = None,
        min_tier: MinTier | None = None,
        prefer_types: TypePreference = UNSET,
    ) -> ResolutionResult | str | None:
        """Resolve *text* applying the bound output spec.

        Args:
            text: Text to resolve.
            as_result: Return the full :class:`ResolutionResult` instead of the
                configured output — the readable equivalent of ``to=None``.
            domain: Optional domain(s) to route to.
            context: Optional resolution context.
            from_system: Force-disambiguate input as a code system.
            timeout: Maximum seconds to wait.
            min_tier: Weakest kind of match to accept. See :meth:`Resolver.resolve`.
            prefer_types: Entity types that break a tie. See
                :meth:`Resolver.resolve`.

        Returns:
            The configured output value (``str | None``), or a
            :class:`ResolutionResult` when ``as_result=True``.

        Raises:
            ResolutionError: When the lookup failed and ``as_result`` is false.
                Running out of time raises ``ResolutionTimeoutError``.
        """
        return self._resolver._resolve_with_spec(
            text,
            spec=self._spec,
            as_result=as_result,
            domain=domain,
            context=context,
            from_system=from_system,
            timeout=timeout,
            min_tier=min_tier,
            prefer_types=prefer_types,
        )

    def resolve_id(
        self,
        text: str,
        *,
        on_ambiguous: str = "raise",
        from_system: str | None = None,
        domain: str | list[str] | None = None,
        context: Any = None,
        timeout: float | None = None,
        min_tier: MinTier | None = None,
        prefer_types: TypePreference = UNSET,
    ) -> str | None:
        """Resolve *text* and return the entity ID.

        ``resolve_id`` always returns the ``entity_id``, even on a view bound
        to a default output — use ``resolve()`` for the configured output.

        Args:
            text: Text to resolve.
            on_ambiguous: Behaviour on ambiguous matches: ``"raise"`` (default),
                ``"null"``, or ``"best"``.
            from_system: Force-disambiguate input as a code system.
            domain: Optional domain(s) to route to.
            context: Optional resolution context.
            timeout: Maximum seconds to wait.
            min_tier: Weakest kind of match to accept. See :meth:`Resolver.resolve`.
            prefer_types: Entity types that break a tie. See
                :meth:`Resolver.resolve`.

        Returns:
            Entity ID string, or ``None`` if no match.
        """
        # The resolver validates the policy and reports invalid values.
        return self._resolver.resolve_id(
            text,
            on_ambiguous=cast("Literal['raise', 'null', 'best']", on_ambiguous),
            from_system=from_system,
            domain=domain,
            context=context,
            timeout=timeout,
            min_tier=min_tier,
            prefer_types=prefer_types,
        )

    def bulk(
        self,
        *,
        values: Any,
        on_missing: Any = UNSET,
        output: str = "series",
        domain: str | list[str] | None = None,
        context: Any = None,
        from_system: str | None = None,
        not_found: Literal["null", "raise"] = "null",
        fill_value: str | None = None,
        on_error: str = "raise",
        on_ambiguous: str = "null",
        crosswalk: Crosswalk | None = None,
        min_tier: MinTier | None = None,
        prefer_types: TypePreference = UNSET,
        timeout: float | None = None,
    ) -> Any:
        """Resolve *values* in bulk applying the bound output spec.

        Args:
            values: Iterable of text values to resolve.
            on_missing: Miss policy override — ``"auto"`` (default), ``"raise"``,
                or ``"null"``.  ``UNSET`` inherits the spec's configured policy.
            output: Output format — ``"series"`` (default), ``"record"``, or
                ``"frame"``.
            domain: Optional domain(s) to route to.
            context: Optional resolution context.
            from_system: Force-disambiguate inputs as a code system.
            not_found: ``"null"`` (default) or ``"raise"``.
            fill_value: String to write in rows without a match. See
                :meth:`Resolver.bulk`.
            on_error: How to handle pipeline errors.
            on_ambiguous: How to handle ambiguous inputs.
            crosswalk: Reviewed mappings that bypass resolution. See
                :meth:`Resolver.bulk`.
            min_tier: Weakest kind of match to accept. See :meth:`Resolver.bulk`.
            prefer_types: Entity types that break a tie. See :meth:`Resolver.bulk`.
            timeout: Time budget in seconds shared by all rows. See
                :meth:`Resolver.bulk`.

        Returns:
            A native series when ``output="series"`` and spec is active;
            otherwise a :class:`BulkResult`.
        """
        return self._resolver._bulk_with_spec(
            values=values,
            spec=self._spec,
            on_missing=on_missing,
            output=output,
            domain=domain,
            context=context,
            from_system=from_system,
            not_found=not_found,
            fill_value=fill_value,
            on_error=on_error,
            on_ambiguous=on_ambiguous,
            crosswalk=crosswalk,
            min_tier=min_tier,
            prefer_types=prefer_types,
            timeout=timeout,
        )

    def snap(
        self,
        *,
        query: str,
        candidates: list[str],
        max_distance: float = 0.5,
        domain: str | list[str] | None = None,
        context: Any = None,
        timeout: float | None = None,
    ) -> str | None:
        """Snap *query* to the closest candidate and return the configured output.

        Args:
            query: Fuzzy query string.
            candidates: List of candidate strings to snap against.
            max_distance: Confidence floor (0-1). See :meth:`Resolver.snap`.
            domain: Optional domain(s) to route to.
            context: Optional resolution context.
            timeout: Time budget in seconds for the whole call. See
                :meth:`Resolver.snap`.

        Returns:
            The configured output value for the best-matching candidate, or
            ``None`` if no candidate is accepted.
        """
        if not candidates:
            return None
        with Operation(self._resolver):
            return self._resolver._snap_with_spec(
                query=query,
                candidates=candidates,
                spec=self._spec,
                max_distance=max_distance,
                domain=domain,
                context=context,
                timeout=timeout,
            )
