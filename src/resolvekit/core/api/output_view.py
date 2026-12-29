"""OutputView — a resolver bound to a fixed OutputSpec.

Forwarding dataclass: every call delegates to the underlying resolver's
private spec-aware helpers.  ``resolve_id`` always returns ``entity_id``
and is deliberately immune to the bound spec.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal, cast

from resolvekit.core.api.output_spec import UNSET, OutputSpec
from resolvekit.core.api.policies import (
    OnAmbiguous,
    OnError,
    OnNoMatch,
    OnNoValue,
)
from resolvekit.core.api.query.match_policy import MinTier, TypePreference
from resolvekit.core.api.query.operation import Operation
from resolvekit.core.api.resolver import Resolver
from resolvekit.core.arguments import REMOVED_BULK_ARGUMENTS, refuse_arguments
from resolvekit.core.model import ResolutionContext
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

    @refuse_arguments(as_result="call resolve() on the resolver for the result")
    def resolve(
        self,
        text: object,
        *,
        domain: str | list[str] | None = None,
        context: ResolutionContext | dict[str, Any] | None = None,
        from_system: str | None = None,
        timeout: float | None = None,
        min_tier: MinTier | None = None,
        prefer_types: TypePreference = UNSET,
    ) -> str | None:
        """Resolve *text* applying the bound output spec.

        Args:
            text: Text to resolve.
            domain: Optional domain(s) to route to.
            context: Optional resolution context.
            from_system: Force-disambiguate input as a code system.
            timeout: Maximum seconds to wait.
            min_tier: Weakest kind of match to accept. See :meth:`Resolver.resolve`.
            prefer_types: Entity types that break a tie. See
                :meth:`Resolver.resolve`.

        Returns:
            The value of the bound output, or ``None`` when nothing matched.

        Raises:
            ResolutionError: When the lookup failed. Running out of time raises
                ``ResolutionTimeoutError``.
        """
        return self._resolver._resolve_with_spec(
            text,
            spec=self._spec,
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

        ``resolve_id`` always returns the ``entity_id``. Use ``resolve()`` for
        the bound output.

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

    @refuse_arguments(**REMOVED_BULK_ARGUMENTS)
    def bulk(
        self,
        *,
        values: Any,
        domain: str | list[str] | None = None,
        context: ResolutionContext | dict[str, Any] | None = None,
        from_system: str | None = None,
        on_no_match: OnNoMatch = "warn",
        on_ambiguous: OnAmbiguous = "warn",
        on_no_value: OnNoValue | None = None,
        on_error: OnError = "raise",
        fill_value: str | None = None,
        crosswalk: Crosswalk | None = None,
        min_tier: MinTier | None = None,
        prefer_types: TypePreference = UNSET,
        timeout: float | None = None,
    ) -> Any:
        """Resolve *values* in bulk and return the bound output of each row.

        The arguments are those of :meth:`Resolver.bulk`, without ``to``.

        Args:
            values: The values to resolve.
            domain: Optional domain(s) to route to.
            context: Optional resolution context.
            from_system: Force-disambiguate inputs as a code system.
            on_no_match: Policy for a row without a match.
            on_ambiguous: Policy for a row that could mean several entities.
            on_no_value: Policy for a match without the output. ``None`` (default)
                uses the policy of the view, whose ``"auto"`` is ``"warn"`` here.
            on_error: Policy for a row whose lookup failed.
            fill_value: Text for the rows without a value.
            crosswalk: Reviewed mappings that bypass resolution.
            min_tier: Weakest kind of match to accept.
            prefer_types: Entity types that break a tie.
            timeout: Time budget in seconds shared by all rows.

        Returns:
            A column of values in the shape of the input.
        """
        if on_no_value is None:
            bound = self._spec.on_no_value
            on_no_value = "warn" if bound == "auto" else bound
        return self._resolver.bulk(
            values=values,
            to=self._spec,
            domain=domain,
            context=context,
            from_system=from_system,
            on_no_match=on_no_match,
            on_ambiguous=on_ambiguous,
            on_no_value=on_no_value,
            on_error=on_error,
            fill_value=fill_value,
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
        """Snap *query* to the closest candidate and return the bound output.

        Args:
            query: Fuzzy query string.
            candidates: List of candidate strings to snap against.
            max_distance: Confidence floor (0-1). See :meth:`Resolver.snap`.
            domain: Optional domain(s) to route to.
            context: Optional resolution context.
            timeout: Time budget in seconds for the whole call. See
                :meth:`Resolver.snap`.

        Returns:
            The value of the bound output for the best-matching candidate, or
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
