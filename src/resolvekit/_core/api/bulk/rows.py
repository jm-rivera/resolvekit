"""Batch resolution: one decision for each distinct row, and the column it gives.

``_bulk_dispatch`` serves :meth:`Resolver.bulk`. ``_output_of`` serves
:meth:`~resolvekit.BulkResult.to`.
"""

from __future__ import annotations

import math
import sqlite3
import time
import weakref
from collections.abc import Callable, Hashable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from resolvekit._core.api.bulk.native import (
    _build_native,
    _build_output,
    _build_typed,
    _BulkInput,
    _capture_input,
    _is_per_row_value,
    _to_plain_list,
    check_same_index,
)
from resolvekit._core.api.bulk.warning import _Rows, _warn_rows
from resolvekit._core.api.output_spec import (
    OutputSpec,
    missing_output,
    read_chain,
    read_target,
)
from resolvekit._core.api.policies import (
    OnNoValue,
    check_policy,
    check_row_policies,
)
from resolvekit._core.api.query.codes import select_ambiguous_candidate
from resolvekit._core.api.query.context import (
    _prepare_context,
    _with_resolved_country,
    check_context_keys,
    coerce_context,
)
from resolvekit._core.api.query.match_policy import MatchPolicy, warn_caller
from resolvekit._core.errors import (
    GroupCoverageError,
    ResolutionError,
    ResolverError,
    UnknownOutputError,
    _capability_hint,
    _resolution_error,
)
from resolvekit._core.errors_base import ResolverClosedError
from resolvekit._core.linking.exact_code import check_deadline
from resolvekit._core.model import (
    ResolutionResult,
    ResolutionStatus,
)
from resolvekit._core.model.bulk_result import BulkResult
from resolvekit._core.model.min_tier import winning_match
from resolvekit._core.model.name_grammar import OutputTarget
from resolvekit._core.model.result import Cause, MatchTier, ReasonCode
from resolvekit._core.model.row_outcome import (
    MATCH_OUTPUTS,
    MatchOutput,
    is_corrected,
    matched_score,
    matched_tier,
    was_asked,
)
from resolvekit._core.util.dates import coerce_as_of
from resolvekit._core.util.lookup_input import coerce_lookup_input, is_blank
from resolvekit._core.util.row_notes import counted

if TYPE_CHECKING:
    from resolvekit._core.model import EntityRecord
    from resolvekit._core.model.capability_answers import RowAnswers

# The context of a row, its cache key, and the error of a parent group whose list
# starts after the date of the row.
type _RowContext = tuple[Any, Any, GroupCoverageError | None]
# CapabilityStep.ask_ahead, passed only when the resolver has custom capabilities.
type _AskCapabilities = Callable[..., list[RowAnswers | None]]

# The context keys that hold several values.
_LISTED_KEYS = frozenset({"entity_types", "parent_ids"})
# The context keys that hold a dict, in which each value can be a column.
NAMED_VALUES = frozenset({"attributes", "hints"})


def check_bulk_context(
    context: Any,
    *,
    resolver: Any,
    domains: frozenset[str] | None,
) -> bool:
    """Check the context of a column before its first row.

    Returns:
        Whether a key has one value for each row.

    Raises:
        UnknownContextKeyError: For a key that does not exist or has no effect.
        ValueError: For a list that looks like one value for each row.
    """
    items = context.items() if isinstance(context, dict) else ()
    columns = [key for key, value in items if _varies(key, value)]
    check_context_keys(context, resolver=resolver, domains=domains, columns=columns)
    hints = dict(items).get("hints")
    hints = hints.items() if isinstance(hints, dict) else ()
    named = [(repr(key), key in _LISTED_KEYS, value) for key, value in items]
    named += [(f"'hints'][{key!r}", False, value) for key, value in hints]
    for name, listed, value in named:
        if _is_per_row_value(value) or not isinstance(value, (list, tuple)):
            continue
        nested = any(isinstance(v, (list, tuple, set, frozenset)) for v in value)
        if not listed or nested:
            raise ValueError(
                f"context[{name}] is a {type(value).__name__}, which is one value "
                "for every row. To give one value for each row, pass a pandas or "
                f"Polars Series, or a NumPy array: context[{name}] = pd.Series([...])"
            )
    return bool(columns)


def _varies(key: str, value: Any) -> bool:
    """Return whether a key of the context, or a value in it, has a value per row."""
    if key in NAMED_VALUES and isinstance(value, dict):
        return any(map(_is_per_row_value, value.values()))
    return _is_per_row_value(value)


def _rows_of_values(
    key: str, named: dict[str, Any], n: int, index: Any
) -> list[dict[str, Any]]:
    """Return the attributes or hints of each row, without those that it leaves empty."""
    fixed, columns = _context_columns(named, n, index, inside=key)
    return [
        fixed
        | {
            key: value
            for key, value in zip(columns, values, strict=True)
            if value is not None
        }
        for values in zip(*columns.values(), strict=True)
    ]


def _extract_scalar_list(v: Any, n: int, index: Any, key: str) -> list[Any]:
    """Extract a Python list of length *n* from a per-row context value *v*.

    A blank text becomes None, as a missing value does.

    Raises ``ValueError`` when the length differs from *n*, or the pandas index
    differs from *index*.
    """
    values = _to_plain_list(v)
    if len(values) != n:
        raise ValueError(f"context[{key!r}] length {len(values)} != {n}")
    check_same_index(v, index, f"context[{key!r}]")
    return [None if is_blank(value) else value for value in values]


def _context_columns(
    context: dict[str, Any], n: int, index: Any, *, inside: str | None = None
) -> tuple[dict[str, Any], dict[str, list[Any]]]:
    """Split a context, or the values *inside* one of its keys, by ``_varies``."""
    fixed = {}
    columns = {}
    for key, value in context.items():
        if (
            inside is None
            and key in NAMED_VALUES
            and isinstance(value, dict)
            and _varies(key, value)
        ):
            columns[key] = _rows_of_values(key, value, n, index)
        elif _is_per_row_value(value):
            cells = _extract_scalar_list(value, n, index, key)
            if inside is None and key in _LISTED_KEYS:
                # A cell can be one type or parent.
                cells = [[cell] if isinstance(cell, str) else cell for cell in cells]
            columns[key] = cells
        else:
            # Row memoization assumes one stable set of fixed hints per call.
            fixed[key] = value.copy() if isinstance(value, (dict, set, list)) else value
    return fixed, columns


def _read_dates(columns: dict[str, list[Any]], items: list[Any], on_error: str) -> None:
    """Check the dates of the rows that have a text, before the first of them.

    A blank date becomes None, as does the date of a row without a text, and one warning
    counts the texts without a date. With another *on_error*, a date that cannot be read
    is the error of its row.

    Raises:
        ValueError: If a date cannot be read and *on_error* is ``"raise"``.
    """
    if (days := columns.get("as_of")) is None:
        return
    days = columns["as_of"] = [
        None if is_blank(day) or is_blank(item) else day
        for day, item in zip(days, items, strict=True)
    ]
    asked = [position for position, item in enumerate(items) if not is_blank(item)]
    if undated := sum(days[position] is None for position in asked):
        warn_caller(
            f"context['as_of'] has no date in {counted(undated)}, and no date filter "
            "applies to them. Leave these rows out, or give them a date"
        )
    if on_error != "raise":
        return
    faults: dict[Any, Exception | None] = {}
    bad: list[tuple[int, Exception]] = []
    for position in asked:
        day = days[position]
        key = _typed_key(day)
        if key not in faults:
            try:
                coerce_as_of(day)
            except (TypeError, ValueError) as error:
                faults[key] = error
            else:
                faults[key] = None
        if (fault := faults[key]) is not None:
            bad.append((position, fault))
    if bad:
        [(first, fault), *_] = bad
        raise ValueError(
            f"context['as_of'] cannot be read in {counted(len(bad))}, the first at "
            f"position {first}: {fault}"
        ) from None


def _typed_key(value: Any) -> Any:
    """Fingerprint typed context input without conflating null and strings."""
    value_type = type(value)
    if value_type in (str, int, float, bool, type(None)):
        return value_type, value
    if isinstance(value, dict):
        data = frozenset((key, _typed_key(item)) for key, item in value.items())
    elif isinstance(value, (set, frozenset)):
        data = frozenset(_typed_key(item) for item in value)
    elif isinstance(value, (list, tuple)):
        data = tuple(_typed_key(item) for item in value)
    elif callable(getattr(value, "tolist", None)):
        # numpy arrays and scalars: key as the plain list they convert to.
        data = _typed_key(value.tolist())
    else:
        try:
            hash(value)
        except TypeError:
            # The value lives for the whole call, so its id cannot be reused
            # by another cell.
            data = ("unhashable", id(value))
        else:
            data = value
    return value_type, data


def _settle(
    decision: ResolutionResult,
    original: Any,
    *,
    on_no_match: str,
    on_ambiguous: str,
    on_error: str,
) -> Any:
    """Return what the policies make of a decision. See ``_Rows.answers``."""
    if not was_asked(decision):
        return None
    if decision.status is ResolutionStatus.RESOLVED:
        return decision
    if decision.status is ResolutionStatus.ERROR:
        return original if on_error == "keep" else None
    if decision.status is ResolutionStatus.AMBIGUOUS:
        policy = "null" if on_ambiguous == "warn" else on_ambiguous
        candidate = select_ambiguous_candidate(decision, policy)
        if candidate is None:
            return None
        chosen = decision.model_copy(
            update={
                "status": ResolutionStatus.RESOLVED,
                "entity_id": candidate.entity_id,
                "pack_id": candidate.pack_id or decision.pack_id,
                "match_tier": candidate.match_tier,
                "is_spelling_correction": candidate.is_spelling_correction,
                "candidates_complete": True,
            }
        )
        chosen._raw_decision = decision
        return chosen
    if on_no_match == "raise":
        message = f"no match for {decision.query_text or str(original)!r}"
        hint = _capability_hint(decision)
        cause = decision._cause.error if decision._cause is not None else None
        if isinstance(cause, GroupCoverageError):
            message = f"{message}: {cause}"
            hint = cause.hint
        raise ResolutionError(
            status=decision.status, candidates=(), message=message, hint=hint
        ) from cause
    return None


def _ask_ahead(
    ask: _AskCapabilities,
    items: list[Any],
    *,
    domains: frozenset[str] | None,
    row_context: Callable[[int], _RowContext] | None,
    fixed_context: Any,
    deadline: float | None,
) -> dict[Hashable, RowAnswers | None]:
    """Ask the custom capabilities about every distinct row, keyed as in the row loop.

    A row that cannot be prepared is left out. The row loop reports its error.
    When *deadline* passes there are no answers, and the row loop reports the
    timeout.
    """
    rows: dict[Hashable, tuple[str, Any, Any]] = {}
    for index, item in enumerate(items):
        try:
            text = coerce_lookup_input(item)
            if text is None:
                continue
            if not text.strip():
                continue
            if row_context is None:
                rows.setdefault(text, (text, fixed_context, domains))
            else:
                context, context_key, uncovered = row_context(index)
                if uncovered is not None:
                    continue
                rows.setdefault((text, context_key), (text, context, domains))
        except ResolverClosedError:
            raise
        except Exception:
            continue
    try:
        answers = ask(list(rows.values()), deadline=deadline)
    except TimeoutError:
        if deadline is None:
            raise
        return {}
    return dict(zip(rows, answers, strict=True))


def _coverage_error(context: Any, resolver: Any) -> GroupCoverageError | None:
    """Return the error of a parent group whose list starts after ``as_of``."""
    if (
        context is None
        or not context.parent_ids
        or context.as_of is None
        or not resolver._loaded_modules
    ):
        return None
    try:
        resolver._group_finder.check_parents(context.parent_ids, context.as_of)
    except GroupCoverageError as error:
        return error
    except ResolverClosedError:
        raise
    except (sqlite3.Error, ResolverError, ValueError):
        return None  # The lookup of the row reports it.
    return None


def _resolve_rows(
    *,
    resolver: Any,
    items: list[Any],
    domains: frozenset[str] | None,
    from_system: str | None,
    context: Any,
    columns: dict[str, list[Any]] | None,
    include_entity: bool,
    on_error: str,
    ask_capabilities: _AskCapabilities | None = None,
    policy: MatchPolicy | None = None,
    timeout: float | None = None,
    call_deadline: float | None = None,
    column: object = None,
) -> tuple[list[ResolutionResult], list[Any], list[int]]:
    """Return the distinct decisions, their inputs, and the position of each row's.

    *column* is the name of the column, for the message of an error.

    The first decision stands for the empty cells, and exists in every call.
    """
    flow = resolver._resolve_flow
    ref = weakref.ref(resolver)
    missing = ResolutionResult(
        status=ResolutionStatus.NO_MATCH, reasons=(ReasonCode.INVALID_QUERY,)
    )._bind_explanation(ref, source="missing_input")
    row_budget = flow.budget(None) if call_deadline is None else None
    if row_budget is not None:
        timeout = row_budget
    # The capabilities need the context before any row has a time budget.
    shared_deadline = call_deadline if row_budget is None else math.inf
    fixed_context, country_name = (
        _prepare_context(context, resolver=resolver, domains=domains)
        if columns is None
        else (None, None)
    )
    if country_name is not None and (
        row_budget is None or ask_capabilities is not None
    ):
        assert fixed_context is not None
        try:
            fixed_context = _with_resolved_country(
                fixed_context, country_name, resolver, shared_deadline
            )
            country_name = None
        except TimeoutError:
            if call_deadline is None:
                raise
            ask_capabilities = None  # Every row that needs a lookup times out.
    if error := _coverage_error(fixed_context, resolver):
        raise error
    typed_contexts: dict[Any, _RowContext] = {}
    checked_contexts: set[Any] = set()
    checked_names: set[tuple[str, str]] = set()
    used_parents: dict[str, None] = {}  # In the order of the rows.

    def typed_context(row_index: int, deadline: float | None) -> _RowContext:
        assert columns is not None
        # The fixed hints and column order apply to all rows in the batch.
        signature = tuple(_typed_key(values[row_index]) for values in columns.values())
        if signature not in typed_contexts:
            raw_context = context | {
                field: values[row_index] for field, values in columns.items()
            }
            try:
                validated = coerce_context(
                    raw_context, resolver=resolver, domains=domains, deadline=deadline
                )
            except ResolverError:
                raise  # The message names what is wrong.
            except ValueError as error:
                said = (
                    "; ".join(
                        dict.fromkeys(
                            f"{'.'.join(map(str, one['loc'][:1]))}: "
                            f"{one['msg'].removeprefix('Value error, ')}"
                            for one in error.errors()
                        )
                    )
                    if isinstance(error, ValidationError)
                    else str(error)
                )
                raise ValueError(
                    f"The context of the row at position {row_index} cannot be used: "
                    f"{said}"
                ) from error
            check_deadline(deadline)
            validated_key = validated._cache_key() if validated is not None else ()
            uncovered = _coverage_error(validated, resolver)
            if uncovered is not None and "as_of" not in columns:
                raise uncovered
            typed_contexts[signature] = (validated, validated_key, uncovered)
        return typed_contexts[signature]

    # Capabilities run before the first row, so their time is not charged to any row.
    asked = (
        _ask_ahead(
            ask_capabilities,
            items,
            domains=domains,
            row_context=None
            if columns is None
            else lambda index: typed_context(index, shared_deadline),
            fixed_context=fixed_context,
            deadline=call_deadline,
        )
        if ask_capabilities is not None
        else {}
    )
    seen: dict[str | tuple[str, Any], int] = {}
    results: list[ResolutionResult] = [missing]
    originals: list[Any] = [None]
    indexer: list[int] = []

    records: dict[tuple[str | None, str], Any] | None = (
        {} if include_entity and row_budget is None else None
    )
    fixed = columns is None and row_budget is None
    for row_index, original in enumerate(items):
        if fixed and type(original) is str:
            prior = seen.get(original)
            if prior is not None:
                indexer.append(prior)
                continue
        deadline = (
            call_deadline if row_budget is None else time.monotonic() + row_budget
        )
        text = None
        key = None
        resolving_fixed_country = False
        checking_context = False
        reading_context = False
        uncovered = None
        try:
            text = coerce_lookup_input(original)
            if text is None:
                indexer.append(0)
                continue
            blank = not text.strip()  # Such a row has no use for its context.
            row_context = fixed_context
            context_key = None
            key = text
            if columns is not None and not blank:
                reading_context = True
                row_context, context_key, uncovered = typed_context(row_index, deadline)
                reading_context = False
                key = (text, context_key)
            prior = seen.get(key) if not fixed or type(original) is not str else None
            if prior is not None:
                indexer.append(prior)
                continue
            if deadline is not None:
                check_deadline(deadline)
            if uncovered is not None:
                result = ResolutionResult(
                    status=ResolutionStatus.NO_MATCH,
                    query_text=text,
                    reasons=(ReasonCode.FILTERED_BY_CONSTRAINT,),
                )._bind_explanation(
                    ref,
                    domain=domains,
                    context=row_context,
                    # Resolving the row again would raise the coverage error.
                    source="group_coverage",
                )
                result._cause = Cause(uncovered)
                result._applied_rules = (f"{uncovered}.",)
            else:
                if country_name is not None and not blank:
                    assert fixed_context is not None
                    resolving_fixed_country = True
                    fixed_context = _with_resolved_country(
                        fixed_context, country_name, resolver, deadline
                    )
                    resolving_fixed_country = False
                    country_name = None
                    row_context = fixed_context
                if (
                    not blank
                    and context_key not in checked_contexts
                    and flow.uses_context(text, from_system)
                ):
                    checking_context = True
                    checked = resolver._context_checks.warn_unmatchable(
                        row_context, text, deadline=deadline, checked=checked_names
                    )
                    checking_context = False
                    if checked:
                        checked_contexts.add(context_key)
                        if row_context is not None and row_context.parent_ids:
                            used_parents.update(dict.fromkeys(row_context.parent_ids))
                result = flow.resolve_row(
                    text,
                    normalized_domain=domains,
                    context=row_context,
                    include_entity=include_entity,
                    timeout=timeout,
                    from_system=from_system,
                    deadline=deadline,
                    records=records,
                    policy=policy,
                    capability_answers=asked.get(key),
                    closing_marks=True,
                )
        except (GroupCoverageError, ResolverClosedError):
            raise  # No row is at fault.
        except Exception as exc:
            if (
                resolving_fixed_country
                # A parent that cannot be read is an error of the call.
                or (checking_context and isinstance(exc, ValueError))
                or on_error == "raise"
                or isinstance(exc, Warning)  # The caller turned warnings into errors.
            ) and not isinstance(exc, TimeoutError):
                if text is None and isinstance(exc, TypeError):
                    of_column = "" if column in (None, "") else f" of column {column!r}"
                    fault = TypeError(
                        f"The value at position {row_index}{of_column} cannot be "
                        f"looked up: {exc}"
                    )
                    raise fault from None
                raise
            if isinstance(exc, TimeoutError):
                reason = ReasonCode.TIMEOUT
            elif text is None:
                reason = ReasonCode.INVALID_INPUT_TYPE
            elif (
                reading_context
                and isinstance(exc, ValueError)
                and not isinstance(exc, ResolverError)
            ):
                reason = ReasonCode.INVALID_CONTEXT
            else:
                reason = ReasonCode.INTERNAL_ERROR
            result = ResolutionResult(
                status=ResolutionStatus.ERROR, query_text=text, reasons=(reason,)
            )._bind_explanation(
                ref, source="timeout" if reason == ReasonCode.TIMEOUT else "row_error"
            )
            if reason == ReasonCode.INVALID_CONTEXT:
                result._applied_rules = (f"{exc}.",)
        if result.status is ResolutionStatus.ERROR and on_error == "raise":
            raise _resolution_error(text or "", result)
        if result.status is not ResolutionStatus.ERROR and key is not None:
            seen[key] = len(results)
        indexer.append(len(results))
        results.append(result)
        originals.append(original)

    if used_parents:
        resolver._context_checks.warn_parent_terms(used_parents)
    return results, originals, indexer


@dataclass(frozen=True, slots=True)
class SeveralOutputs:
    """Outputs to read from one resolution of a column.

    ``to=`` of :meth:`Resolver.bulk` takes it from the dataframe accessor, and gives
    a list with a column for each output. An output can also be one of
    ``MATCH_OUTPUTS``.
    """

    outputs: tuple[str | list[str] | type[EntityRecord], ...]


def _compile_target(to: Any, resolver: Any) -> Any:
    """Check an output, and compile a chain. A view passes a compiled chain."""
    return to if isinstance(to, OutputSpec) else resolver._output_target(to)


def _compile_column(to: Any, resolver: Any) -> Any:
    """Check an output of ``SeveralOutputs``. Loaded data comes before the match."""
    try:
        return _compile_target(to, resolver)
    except UnknownOutputError:
        if isinstance(to, str) and to in MATCH_OUTPUTS:
            return MatchOutput(to)
        raise


def _match_column(rows: _Rows, batch: _BulkInput, name: str) -> Any:
    """Return a column of ``MATCH_OUTPUTS``.

    The status is that of the decision. The others describe the entity that the row
    gives, and are missing in a row without one.
    """

    def read(decision: ResolutionResult, answer: Any) -> object:
        if name == "status":
            return decision.status.value
        if answer is None or decision.status is ResolutionStatus.ERROR:
            return None
        if name == "entity_id":
            return answer.entity_id
        if name == "score":
            return matched_score(answer)
        if name == "match_tier":
            return matched_tier(answer)
        return is_corrected(answer)

    table = list(map(read, rows.decisions, rows.answers))
    return _build_typed([table[i] for i in rows.indexer], batch, MATCH_OUTPUTS[name])


def _is_text(target: Any, resolver: Any) -> bool:
    """Whether an output is text for every entity. An attribute can be anything."""
    if isinstance(target, OutputSpec):
        return True  # A chain gives every value as text.
    if not isinstance(target, OutputTarget):
        return False
    if target.kind == "code":
        return target.raw in resolver.code_systems()
    return target.raw != "aliases"


def _output_column(
    rows: _Rows,
    batch: _BulkInput,
    target: Any,
    *,
    resolver: Any,
    on_no_value: str,
    fill_value: str | None,
) -> tuple[Any, list[int]]:
    """Read an output for each distinct row, and assemble the column.

    Args:
        rows: The distinct rows.
        batch: The input, for its shape.
        target: What ``_compile_target`` returned.
        resolver: Holds the entities.
        on_no_value: Policy for a match without a value.
        fill_value: Text for the rows without a value, unless nobody asked for one.

    Returns:
        The column, and the positions of the matches without a value.
    """
    if isinstance(target, MatchOutput):
        return _match_column(rows, batch, target.raw), []

    def read(entity: EntityRecord) -> object:
        if isinstance(target, OutputSpec):
            return read_chain(entity, target)
        return read_target(entity, target)

    records: dict[tuple[str | None, str], EntityRecord | None] = {}
    table: list[Any] = []
    lacking: list[int] = []
    kept = False
    pairs = zip(rows.decisions, rows.answers, strict=True)
    for position, (decision, answer) in enumerate(pairs):
        value = answer
        if answer is None:
            pass
        elif decision.status is ResolutionStatus.ERROR:
            kept = True
        else:
            entity = (
                answer.entity or resolver._resolve_flow.hydrate(answer, records).entity
            )
            value = None if entity is None else read(entity)
            if value is None:
                if on_no_value == "raise" and entity is not None:
                    raise missing_output(entity, target)
                lacking.append(position)
        if value is None and fill_value is not None and was_asked(decision):
            value = fill_value
        table.append(value)
    column = _build_output(
        [table[i] for i in rows.indexer],
        batch,
        text=_is_text(target, resolver),
        kept=kept,
    )
    return column, lacking


def _output_of(
    resolver: Any,
    result: BulkResult,
    to: Any,
    *,
    on_no_value: str,
    fill_value: str | None,
) -> Any:
    """Return the column of an output for a finished result. See ``BulkResult.to``."""
    check_policy("on_no_value", on_no_value, OnNoValue)
    target = _compile_target(to, resolver)
    batch = _capture_input(result.values)
    # The rows of one decision share the object.
    distinct: dict[int, int] = {}
    indexer = [distinct.setdefault(id(row), len(distinct)) for row in result.source]
    decisions: list[Any] = [None] * len(distinct)
    answers: list[Any] = [None] * len(distinct)
    for position, row, answer in zip(indexer, result.source, batch.items, strict=True):
        decisions[position] = row
        answers[position] = answer
    rows = _Rows(decisions, answers, indexer)
    column, lacking = _output_column(
        rows,
        batch,
        target,
        resolver=resolver,
        on_no_value=on_no_value,
        fill_value=fill_value,
    )
    if on_no_value == "warn":
        _warn_rows(
            rows,
            target,
            resolver=resolver,
            column=batch.name,
            causes={"on_no_value": lacking},
        )
    return column


# The policy that a decision without a value follows.
_POLICY_OF = {
    ResolutionStatus.NO_MATCH: "on_no_match",
    ResolutionStatus.AMBIGUOUS: "on_ambiguous",
    ResolutionStatus.ERROR: "on_error",
}


def _read_as_codes(rows: _Rows, resolver: Any) -> list[int]:
    """Return the distinct rows that were read as a code and may hold something else.

    A text that is the ID or the name of its entity is left out, as is the answer of a
    capability. In a column that holds only codes, just the numbers are returned,
    because ages and counts look like numeric codes.
    """
    asked = [
        position
        for position, decision in enumerate(rows.decisions)
        if was_asked(decision)
    ]
    found = [
        position
        for position in asked
        if rows.answers[position] is not None
        and rows.decisions[position].status is not ResolutionStatus.ERROR
        and winning_match(rows.answers[position]).match_tier is MatchTier.EXACT_CODE
    ]
    if not found:
        return []
    names = resolver._runner.canonical_names_by_id(
        {rows.answers[position].entity_id for position in found}
    )

    def is_code(position: int) -> bool:
        answer = rows.answers[position]
        text = (rows.decisions[position].query_text or "").strip().casefold()
        own = (answer.entity_id, names.get(answer.entity_id, ""))
        return ReasonCode.CAPABILITY_MATCH not in answer.reasons and text not in map(
            str.casefold, own
        )

    codes = [position for position in found if is_code(position)]
    if len(codes) < len(asked):
        return codes
    return [
        position
        for position in codes
        if (rows.decisions[position].query_text or "").strip().isdecimal()
    ]


def _names_the_match(target: Any) -> int:
    """Order outputs: those of the entity, those of the match, and the status."""
    if not isinstance(target, MatchOutput):
        return 0
    return 2 if target.raw == "status" else 1


def _bulk_dispatch(
    *,
    resolver: Any,
    values: Any,
    to: Any = None,
    domain: str | list[str] | None = None,
    context: Any = None,
    from_system: str | None = None,
    on_no_match: str = "warn",
    on_ambiguous: str = "warn",
    on_no_value: str = "warn",
    on_error: str = "raise",
    fill_value: str | None = None,
    ask_capabilities: _AskCapabilities | None = None,
    policy: MatchPolicy | None = None,
    timeout: float | None = None,
) -> Any:
    """Resolve a column. See :meth:`Resolver.bulk` for the other arguments.

    Args:
        resolver: The resolver instance (duck-typed).
        to: Output of each row, the compiled output of a view, or
            :class:`SeveralOutputs`. ``None`` gives a :class:`BulkResult`.
        ask_capabilities: Asks the resolver's custom capabilities about many rows. ``None``
            when no capability can answer for them.
        policy: The call's ``min_tier`` and type preference.  Applied to every
            row the resolver decides, before the ``on_ambiguous`` policy.
    """
    call_deadline = (
        resolver._resolve_flow.deadline(timeout) if timeout is not None else None
    )
    check_row_policies(
        on_no_match=on_no_match,
        on_ambiguous=on_ambiguous,
        on_no_value=on_no_value,
        on_error=on_error,
    )
    if to is None:
        for option, given in (
            ("fill_value", fill_value is not None),
            ("on_no_value", on_no_value != "warn"),
        ):
            if given:
                raise ValueError(
                    f"{option}= needs to=. Pass to=, or use "
                    f"bulk(...).to(..., {option}=)"
                )

    batch = _capture_input(values)
    domains = resolver._resolve_flow.check_options(domain, from_system)
    targets = None
    if isinstance(to, SeveralOutputs):
        targets = [_compile_column(one, resolver) for one in to.outputs]
    elif to is not None:
        targets = [_compile_target(to, resolver)]
    columns = None
    # Before any row, so that on_error cannot hide a key that has no effect.
    if check_bulk_context(context, resolver=resolver, domains=domains):
        context, columns = _context_columns(context, len(batch.items), batch.index)
        _read_dates(columns, batch.items, on_error)

    decisions, originals, indexer = _resolve_rows(
        resolver=resolver,
        items=batch.items,
        domains=domains,
        from_system=from_system,
        context=context,
        columns=columns,
        include_entity=targets is not None,
        on_error=on_error,
        ask_capabilities=ask_capabilities,
        policy=policy,
        timeout=timeout,
        call_deadline=call_deadline,
        column=batch.name,
    )
    answers = [
        _settle(
            decision,
            original,
            on_no_match=on_no_match,
            on_ambiguous=on_ambiguous,
            on_error=on_error,
        )
        for decision, original in zip(decisions, originals, strict=True)
    ]
    if targets is None:
        return BulkResult(
            values=_build_native([answers[i] for i in indexer], batch),
            source=[decisions[i] for i in indexer],
            kind=batch.kind,
            _ids_follow_rows=resolver._ids_follow_rows,
            _resolver=decisions[0]._explainer,
        )

    rows = _Rows(decisions, answers, indexer)
    read = [
        _output_column(
            rows,
            batch,
            target,
            resolver=resolver,
            on_no_value=on_no_value,
            fill_value=fill_value,
        )
        for target in targets
    ]
    policies = {
        "on_no_match": on_no_match,
        "on_ambiguous": on_ambiguous,
        "on_no_value": on_no_value,
        "on_error": on_error,
    }
    causes: dict[str, list[int]] = {
        # "best" gives no value to a row without a candidate that it may choose.
        name: []
        for name, choice in policies.items()
        if choice in ("warn", "best")
    }
    corrected = []
    for position, (decision, answer) in enumerate(zip(decisions, answers, strict=True)):
        if answer is None:
            name = _POLICY_OF[decision.status]
            if name in causes and was_asked(decision):
                causes[name].append(position)
        elif decision.status is not ResolutionStatus.ERROR and is_corrected(answer):
            corrected.append(position)
    codes = [] if from_system is not None else _read_as_codes(rows, resolver)
    advice = (
        'The outputs "status" and "match_tier" describe each row.'
        if isinstance(to, SeveralOutputs)
        else "bulk() without to= gives the result of each row."
    )
    # Rows that were read as a code bring the advice to name the system anyway.
    if (
        from_system is None
        and not codes
        and (systems := resolver.code_systems())
        and any(
            (decisions[position].query_text or "").strip().isdecimal()
            for position in causes.get("on_no_match", ())
        )
    ):
        advice += (
            " If the numbers without a match are codes, pass the name of their system "
            "as from_system="
        )
        advice += ', such as "iso_numeric".' if "iso_numeric" in systems else "."
    told = list(zip(targets, (lacking for _, lacking in read), strict=True))
    # The first warning names an output that such rows lack, if there is one.
    told.sort(key=lambda one: _names_the_match(one[0]))
    if told[0][0] == MatchOutput("status"):
        causes = {}  # Every row has a status.
    for target, lacking in told:
        if on_no_value == "warn":
            causes["on_no_value"] = lacking
        _warn_rows(
            rows,
            target,
            resolver=resolver,
            column=batch.name,
            causes=causes,
            corrected=corrected,
            codes=codes,
            advice=advice,
        )
        # The other causes are the same for every output, so they are told once.
        causes, corrected, codes = {}, [], []
    result = [column for column, _ in read]
    return result if isinstance(to, SeveralOutputs) else result[0]
