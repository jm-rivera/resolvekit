"""Domain normalization and context coercion for public query entry points.

Accepts ``dict | ResolutionContext | None`` at every public surface and
normalizes to a validated ``ResolutionContext | None``.  Country *names* are
resolved to codes via the caller's resolver, so that ``ResolutionContext`` itself
holds only codes: ISO alpha-2 where the country has one.
"""

from __future__ import annotations

import sys
import time
from datetime import date, datetime
from numbers import Real
from typing import TYPE_CHECKING, Any

from resolvekit.core.linking.exact_code import check_deadline
from resolvekit.core.linking.retired import retired_records
from resolvekit.core.model.query import ResolutionContext
from resolvekit.core.model.result import ReasonCode, ResolutionStatus
from resolvekit.core.util.lookup_input import coerce_lookup_input

if TYPE_CHECKING:
    from resolvekit.core.api.resolver import Resolver
    from resolvekit.core.model import EntityRecord

# The set of valid dict keys, derived from ResolutionContext field names so it
# stays in sync if the model ever gains or loses a field.
_VALID_CONTEXT_KEYS: frozenset[str] = frozenset(ResolutionContext.model_fields)

# Sorted list kept for deterministic error messages.
_VALID_CONTEXT_KEYS_SORTED: list[str] = sorted(_VALID_CONTEXT_KEYS)

# A 2- or 3-letter uppercase alphabetic string is treated as an ISO code and
# passed directly through the ResolutionContext validator without name lookup.
_ISO_CODE_LENGTHS = frozenset({2, 3})
_YEAR_DIGITS = 4
# How many of each NumPy unit fit in a day. A finer unit always does.
_UNITS_IN_A_DAY = {"Y": 0, "M": 0, "W": 0, "D": 1, "h": 24, "m": 1440, "s": 86_400}


def coerce_as_of(value: date | str | None) -> date | None:
    """Coerce an ``as_of`` argument to ``datetime.date``.

    Mirrors ``ResolutionContext(as_of=...)``: ISO date strings
    (``"2020-01-01"``), ``datetime`` and ``numpy.datetime64`` are coerced, ``date``
    passes through, and anything else raises a clear ``ValueError`` / ``TypeError``
    at the call boundary rather than crashing deep in the store layer. A year, a
    month or a week raises ``ValueError``, because the caller has to choose the day.
    """
    if isinstance(value, datetime):
        if value != value:  # noqa: PLR0124 - pandas.NaT is a datetime
            raise ValueError(f"as_of={value!r} is not a date")
        return value.date()
    if value is None or isinstance(value, date):
        return value
    if isinstance(value, (str, Real)) and not isinstance(value, bool):
        text = coerce_lookup_input(value) or ""
        if len(text) == _YEAR_DIGITS and text.isdecimal():
            raise ValueError(
                f"as_of={value!r} is a year, and members change during a year. "
                f'Choose a day: as_of="{text}-12-31" is the end of {text}. The '
                "World Bank's table of income groups by data year gives for "
                f'{text} the groups in force on as_of="{int(text) + 1}-07-01".'
            )
    if isinstance(value, str):
        try:
            return date.fromisoformat(value)
        except ValueError as e:
            raise ValueError(
                f"as_of={value!r} is not a valid ISO date; "
                "expected a datetime.date or an ISO-8601 string like '2020-01-01'"
            ) from e
    numpy = sys.modules.get("numpy")
    if numpy is not None and isinstance(value, numpy.datetime64):
        check_day_unit(value)
        day = value.astype("datetime64[D]").tolist()
        if not isinstance(day, date):  # NaT, or a year that Python has no date for.
            raise ValueError(f"as_of={value!r} is not a date")
        return day
    raise TypeError(
        f"as_of must be a datetime.date or ISO-8601 string, got {type(value).__name__}"
    )


def check_day_unit(values: Any) -> None:
    """Refuse a NumPy ``datetime64`` scalar or array whose unit is longer than a day.

    NumPy would turn a year into 1 January. NaT stands for no date in any unit.

    Raises:
        ValueError: If a value is not NaT and its unit is longer than a day.
    """
    import numpy as np

    unit, count = np.datetime_data(values.dtype)
    if count <= _UNITS_IN_A_DAY.get(unit, count):
        return
    values = np.atleast_1d(values)
    held = values[~np.isnat(values)]
    if not held.size:
        return
    if unit == "Y":
        coerce_as_of(str(held[0]))  # Raises the error of a year in text.
    raise ValueError(
        f"as_of={held[0]!r} is longer than a day, and members change during it. "
        "Choose a day, such as '2020-01-31'"
    )


def _validate_context_keys(value: dict[str, Any]) -> None:
    from resolvekit.core.errors import UnknownContextKeyError

    unknown = sorted(set(value) - _VALID_CONTEXT_KEYS)
    if unknown:
        raise UnknownContextKeyError(unknown, _VALID_CONTEXT_KEYS_SORTED)


def _looks_like_iso_code(value: str) -> bool:
    return (
        isinstance(value, str) and len(value) in _ISO_CODE_LENGTHS and value.isalpha()
    )


def _country_code(entity: EntityRecord | None, entity_id: str) -> str | None:
    """Return the code that names the country in a ``ResolutionContext``.

    This is the ISO alpha-2 code, else the ISO alpha-3 code, else the code in the
    entity ID, such as ``"ATB"`` for ``"country/ATB"``. Returns ``None`` when the
    country has none of them.
    """
    if entity is not None and (code := entity.iso2 or entity.iso3):
        return code
    code = entity_id.split("/", 1)[-1]
    return code if _looks_like_iso_code(code) else None


def _resolve_country_name(
    name: str, resolver: Resolver, deadline: float | None = None
) -> str:
    """Resolve a country name to its context code via *resolver*'s country tier.

    Uses ``entity_types={'geo.country'}`` to restrict lookup to the country
    tier, so "Georgia" resolves to the country GEO, not the US state.

    Raises:
        ValueError: When the name is unresolvable or ambiguous.
        ResolutionError: When the lookup fails.
    """
    from resolvekit.core.errors import _resolution_error

    timeout = deadline - time.monotonic() if deadline is not None else None
    check_deadline(deadline)
    result = resolver._resolve_label(
        name,
        context=ResolutionContext(entity_types=frozenset({"geo.country"})),
        timeout=timeout,
    )
    check_deadline(deadline)
    if ReasonCode.TIMEOUT in result.reasons:
        raise TimeoutError("country name lookup timed out")
    if result.status is ResolutionStatus.ERROR:
        raise _resolution_error(name, result)

    unresolvable = ValueError(
        f"cannot resolve country name {name!r} to an ISO code; "
        "pass an ISO alpha-2/alpha-3 code"
    )

    if result.is_resolved:
        if result.entity_id is not None:
            # Prefer the already-hydrated entity to skip a store read.
            entity = result.entity or resolver._runner.get_entity(result.entity_id)
            code = _country_code(entity, result.entity_id)
            check_deadline(deadline)
            if code:
                # The country is loaded, even if no lookup of the code finds it.
                resolver._found_countries.add(code.upper())
                return code
        raise unresolvable

    if result.is_ambiguous and result.candidates:
        codes = [
            _country_code(resolver._runner.get_entity(c.entity_id), c.entity_id)
            or c.entity_id.split("/", 1)[-1]
            for c in result.candidates[:2]
        ]
        check_deadline(deadline)
        if len(codes) >= 2:
            raise ValueError(
                f"cannot resolve country name {name!r} — ambiguous "
                f"(did you mean {codes[0]!r} or {codes[1]!r}?); pass an ISO code"
            )

    raise unresolvable


def coerce_context(
    value: ResolutionContext | dict[str, Any] | None,
    *,
    resolver: Resolver,
    deadline: float | None = None,
) -> ResolutionContext | None:
    """Coerce a dict | ResolutionContext into a validated ResolutionContext.

    Empty dict ≡ None. Unknown keys raise UnknownContextKeyError listing
    valid keys. A dict-form ``country`` name (e.g. "France") is resolved to
    its code via *resolver*'s country tier; an unresolvable or
    ambiguous name raises ValueError naming the input.

    Args:
        value: The context to coerce.  Accepts a ``ResolutionContext``, a
            plain ``dict``, or ``None``.

            Dict shorthand keys: ``country`` (ISO alpha-2/alpha-3 or a country
            name like ``"France"``), ``entity_types``, ``parent_ids``,
            ``languages``, ``attributes`` (pack-specific values), and
            ``as_of``. An empty dict is treated as no context. Unknown keys raise
            ``UnknownContextKeyError`` listing the valid keys.
        resolver: A live :class:`Resolver` instance used to resolve country
            names to ISO codes. Key validation does not use it.

    Returns:
        A validated :class:`ResolutionContext`, or ``None`` when *value* is
        ``None`` or an empty ``dict``.

    Raises:
        UnknownContextKeyError: When *value* contains keys not in
            ``ResolutionContext.model_fields``.
        ValueError: When a dict-form ``country`` value cannot be resolved to
            an ISO code (unresolvable or ambiguous name).
    """
    context, country_name = _prepare_context(value)
    if context is not None and context.parent_ids:
        context = _with_retired_parents(context, resolver)
    if country_name is None:
        return context
    assert context is not None
    return _with_resolved_country(context, country_name, resolver, deadline)


def _prepare_context(
    value: ResolutionContext | dict[str, Any] | None,
) -> tuple[ResolutionContext | None, str | None]:
    """Validate context shape and defer a country-name lookup to its caller."""
    if value is None or isinstance(value, ResolutionContext):
        return value, None

    if not isinstance(value, dict):
        raise TypeError(
            f"context must be a ResolutionContext, dict, or None; "
            f"got {type(value).__name__!r}"
        )

    if not value:
        return None, None

    _validate_context_keys(value)

    # A country that does not look like an ISO code is a name to look up.
    coerced = dict(value)
    raw_country = coerced.get("country")
    if isinstance(raw_country, str) and not _looks_like_iso_code(raw_country):
        coerced["country"] = None
        return ResolutionContext.model_validate(coerced), raw_country

    return ResolutionContext.model_validate(coerced), None


def _with_retired_parents(
    context: ResolutionContext, resolver: Resolver
) -> ResolutionContext:
    """Return the context with the current ID of each parent and its retired ones.

    The user's own data can link to a parent by an ID that is now retired.
    """
    retired = retired_records(resolver._runner)
    parents: dict[str, None] = {}
    for parent in context.parent_ids or ():
        current = retired.replacement_of(parent) or parent
        parents.update(dict.fromkeys((current, *retired.former_ids(current))))
    if parents.keys() == set(context.parent_ids or ()):
        return context
    return context.replace(parent_ids=[*parents])


def _with_resolved_country(
    context: ResolutionContext,
    country_name: str,
    resolver: Resolver,
    deadline: float | None = None,
) -> ResolutionContext:
    return context.replace(
        country=_resolve_country_name(country_name, resolver, deadline)
    )


def _normalize_domain(domain: str | list[str] | None) -> frozenset[str] | None:
    """Convert the public ``domain`` parameter to an internal ``frozenset[str] | None``.

    Returns a frozenset (immutable + hashable) so callers can use it as a
    pack_filter without defensive copying.
    """
    if domain is None:
        return None
    domains = {domain} if isinstance(domain, str) else set(domain)
    dotted = sorted(d for d in domains if "." in d)
    if dotted:
        raise ValueError(
            f"Domain names must be simple strings (e.g., 'geo'), not dotted. "
            f"Got: {dotted}. Did you mean entity_types={set(dotted)!r} "
            f"in ResolutionContext?"
        )
    return frozenset(domains)
