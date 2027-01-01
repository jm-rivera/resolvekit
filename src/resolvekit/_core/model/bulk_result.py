"""BulkResult: what ``bulk()`` returns without ``to=``."""

from __future__ import annotations

import re
import weakref
from collections import Counter, defaultdict
from collections.abc import Hashable, Iterable, Iterator, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field, replace
from itertools import chain
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Any,
    Generic,
    Literal,
    NamedTuple,
    Never,
    TypeVar,
    overload,
)

from resolvekit._core.errors_base import ResolverClosedError
from resolvekit._core.model._repr import escape, next_container_id, scoped_table
from resolvekit._core.model.min_tier import (
    MinTier,
    reaches_tier,
    weakest_accepted,
    winning_candidate,
    winning_match,
)
from resolvekit._core.model.result import (
    REFUSALS,
    CandidateSummary,
    MatchTier,
    ReasonCode,
    ResolutionResult,
    ResolutionStatus,
)
from resolvekit._core.model.review_cells import (
    CANDIDATE_COLUMN,
    DATE,
    IGNORE,
    as_text_cells,
    chosen_name,
    folded,
    has_own_text,
    is_question_column,
    plain_cells,
    question_cells,
    read_cells,
    standard_columns,
)
from resolvekit._core.model.row_outcome import (
    is_corrected,
    matched_score,
    matched_tier,
    was_asked,
)
from resolvekit._core.util.decision_csv import (
    CsvTable,
    read_csv_table,
    write_csv_table,
)
from resolvekit._core.util.pandas_text import text_dtype
from resolvekit._core.util.row_notes import UNSTABLE_IDS
from resolvekit._core.util.user_warnings import warn_user

if TYPE_CHECKING:
    import numpy as np
    import pandas as pd
    import polars as pl

    # From this package for the default, which typing has from Python 3.13 on.
    from typing_extensions import TypeVar as TypeVarWithDefault

    from resolvekit._core.explain.scorecard import Scorecard, Verbosity
    from resolvekit._core.model.entity import EntityRecord

    # A column that bulk() takes and gives back in the same shape.
    BulkColumn = TypeVar(
        "BulkColumn",
        list[Any],
        tuple[Any, ...],
        dict[Any, Any],
        np.ndarray[Any, Any],
        pd.Series[Any],
        pl.Series,
    )
    # The shape of ``values``. Plain ``BulkResult`` means any.
    _Shape = TypeVarWithDefault("_Shape", default=Any)
else:
    _Shape = TypeVar("_Shape")


# A text, and the cells that say what the call gave beside it.
type _Question = tuple[str, frozenset[tuple[str, str]]]

# The columns of unnest(), with the type of their values.
_UNNESTED = {
    "status": str,
    "entity_id": str,
    "score": float,
    "pack_id": str,
    "query_text": str,
    "match_tier": str,
    "is_spelling_correction": bool,
    "match_reason": str,
}


def _read_review(path: Path) -> CsvTable:
    """Return the review file at *path*, or an empty table if there is none."""
    if not path.exists() or path.stat().st_size == 0:
        return CsvTable([], [], ",")
    return plain_cells(
        read_csv_table(
            path,
            kind="review",
            required=("value", "chosen"),
            spell=standard_columns,
        )
    )


@dataclass(frozen=True)
class _Asked:
    """A row of the bulk result as the review file sees it."""

    question: _Question
    context: Mapping[str, object]
    result: ResolutionResult
    # What the file says of it, or None if it needs no decision.
    cells: dict[str, str] | None
    # The entities whose name or code is the text, although an answer ignores it.
    ignored: frozenset[str]


def _context(row: Mapping[str, str]) -> Mapping[str, object]:
    """Return the context of a file row, as ``Corrections`` reads it.

    Raises:
        ValueError: If a cell of the context cannot be read.
    """
    return read_cells(
        {
            name: cell.strip()
            for name, cell in row.items()
            if is_question_column(name) and cell.strip()
        }
    )


def _by_file_row(
    rows: Sequence[Mapping[str, str]], asked: Iterable[_Asked]
) -> tuple[list[list[_Asked]], list[dict[str, str]]]:
    """Give each file row the questions it settles, and return the rows to add.

    A row with an answer settles the questions that have its text and at least its
    context, unless another such row has more of it. A row without an answer settles
    the same question, if no other row does.
    """
    contexts = [_context(row) for row in rows]
    answered: defaultdict[str, list[int]] = defaultdict(list)
    noted: defaultdict[Hashable, list[int]] = defaultdict(list)
    for index, row in enumerate(rows):
        text = row["value"].strip()
        if _choice(row):
            answered[text].append(index)
        else:
            noted[text, frozenset(contexts[index].items())].append(index)
    settled: list[list[_Asked]] = [[] for _ in rows]
    new: dict[Hashable, dict[str, str]] = {}
    for one in asked:
        text, cells = one.question
        key = text, frozenset(read_cells(dict(cells)).items())
        found = [
            index
            for index in answered.get(text, ())
            if contexts[index].items() <= one.context.items()
        ]
        most = max((len(contexts[index]) for index in found), default=0)
        found = [index for index in found if len(contexts[index]) == most]
        for index in found or noted.get(key, ()):
            settled[index].append(one)
        if not found and key not in noted and one.cells and not one.ignored:
            new.setdefault(key, one.cells)
    return settled, list(new.values())


def _choice(row: Mapping[str, str]) -> str:
    return row.get("chosen", "").strip()


def _news(
    row: Mapping[str, str], settled: Sequence[_Asked], top_n: int, resolver: Any
) -> dict[str, str]:
    """Return the cells to update in a file row that a person filled in.

    An ``IGNORE`` is pointed out once for each entity: the file lists it from then on.
    """
    if not settled:
        return {}
    listed = {
        cell
        for name, cell in row.items()
        if (column := CANDIDATE_COLUMN.fullmatch(name)) and column[1] == "id"
    }
    updates = (one.cells for one in settled if one.cells and not one.ignored)
    if _choice(row).upper() == IGNORE:
        unlisted = (
            one.cells for one in settled if one.cells and not one.ignored <= listed
        )
        if update := next(unlisted, None):
            return update
        # A resolver without the answers, or a context that leaves the owner of the
        # text out, says nothing about an IGNORE that was looked at before.
        return {} if row.get("status") else next(updates, {})
    if update := next(updates, None):
        return update
    if not _choice(row):
        return {}
    # The ID in the row is loaded and applies.
    renamed = (_renamed(row, one, top_n, resolver) for one in settled)
    return next(filter(None, renamed), {"match_reason": ""})


def _renamed(
    row: Mapping[str, str], one: _Asked, top_n: int, resolver: Any
) -> dict[str, str]:
    """Return the cells of a row whose ID has another name than when it was chosen.

    The candidates are what matching finds now without the answer. The cells are empty
    if the entity still has the name.
    """
    from resolvekit._core.errors import ResolutionError

    chosen, name, result = _choice(row), chosen_name(row), one.result
    if not name or result.entity_id != chosen:
        return {}
    renamed = f"{ReasonCode.CAPABILITY_UNKNOWN_ENTITY.value}: {chosen} was {name!r} and"
    reason = row.get("match_reason", "")
    # Without an open resolver, nothing shows that what the file says is settled.
    unchecked = {"match_reason": reason} if reason.startswith(renamed) else {}
    if resolver is None:
        return unchecked
    try:
        entity = result._shortcut_entity()
        if entity is None or not (
            now := resolver._new_name(result.pack_id, entity, name)
        ):
            return {}
        found = resolver._without_capabilities(result)
    except (ResolutionError, ResolverClosedError):
        return unchecked
    return {
        **_review_cells(one.question, found, top_n, resolver),
        "match_reason": f"{renamed} is {now!r}",
    }


def _keeping_the_choice(
    row: Mapping[str, str], updated: dict[str, str], written: Sequence[str]
) -> dict[str, str]:
    """Return the updated row with the chosen entity as it was when it was chosen.

    Its old name shows later that the ID went to another entity. If it is no longer
    among the candidates, it takes an empty place or the last one.
    """
    if not (name := chosen_name(row)):
        return updated
    chosen = _choice(row)
    places = [column for column in written if re.fullmatch(r"cand_\d+_id", column)]
    place = next(
        (
            column
            for held in (chosen, "")
            for column in places
            if updated.get(column, "").strip() == held
        ),
        places[-1] if places else None,
    )
    if place is None:
        return updated
    prefix = place.removesuffix("id")
    kept = {place: chosen, f"{prefix}name": name}
    if updated.get(place, "").strip() != chosen:
        kept[f"{prefix}score"] = ""
    return {**updated, **kept}


def _with_filled_rows(
    earlier: CsvTable,
    written: Sequence[str],
    asked: Iterable[_Asked],
    *,
    top_n: int,
    resolver: Any,
) -> CsvTable:
    """Put the rows that a person filled in before the ones that need a decision.

    *written* are the columns that ``to_review()`` writes for each question.
    """
    added = [
        name
        for name in earlier.columns
        if name not in ("value", *written)
        and not is_question_column(name)
        and not CANDIDATE_COLUMN.fullmatch(name)
    ]
    filled = [row for row in earlier.rows if _choice(row) or has_own_text(row)]
    settled, new = _by_file_row(filled, asked)
    kept = []
    for row, about in zip(filled, settled, strict=True):
        update = _news(row, about, top_n, resolver)
        if "status" in update:
            update = {
                **dict.fromkeys(filter(CANDIDATE_COLUMN.fullmatch, row), ""),
                **update,
            }
        found = {name: cell for name, cell in update.items() if name in written}
        kept.append(_keeping_the_choice(row, {**row, **found}, written))
    questions = sorted(
        filter(is_question_column, {*earlier.columns, *chain.from_iterable(new)})
    )
    columns = ["value", *questions, *written, *added]
    return CsvTable(
        columns,
        [{name: row.get(name, "") for name in columns} for row in (*kept, *new)],
        earlier.delimiter,
    )


def _is_certain(row: ResolutionResult, weakest: MatchTier | None) -> bool:
    """Whether the match of a row reaches the tier that needs no review."""
    if not row.is_resolved or row.entity_id is None:
        return False
    match = winning_match(row)
    if match.match_tier is MatchTier.SUGGESTED:
        return False
    return weakest is None or reaches_tier(match, weakest)


def _ignored_owners(row: ResolutionResult, top_n: int) -> frozenset[str]:
    """Return the entities with the text as a name or code, if an answer ignores it."""
    if not row._is_overruled:
        return frozenset()
    exact = weakest_accepted("exact")
    # The file remembers the entities by listing them, so others do not count.
    first = row.candidates[:top_n]
    return frozenset(c.entity_id for c in first if reaches_tier(c, exact))


def _review_cells(
    question: _Question, result: ResolutionResult, top_n: int, resolver: Any
) -> dict[str, str]:
    """Return what the review file says of a result."""
    tier = winning_match(result).match_tier if result.is_resolved else None
    text, cells = question
    row = {
        "value": text,
        **dict(cells),
        "status": result.status.value,
        "match_tier": tier.value if tier is not None else "",
        "match_reason": _review_reason(result),
    }
    candidates = _review_candidates(result)[:top_n]
    names = _names_apart(candidates, resolver)
    for k, (candidate, name) in enumerate(zip(candidates, names, strict=True), start=1):
        score = candidate.score
        row[f"cand_{k}_id"] = candidate.entity_id
        row[f"cand_{k}_name"] = name
        row[f"cand_{k}_score"] = f"{score:.4f}" if score is not None else ""
    return row


def _names_apart(candidates: Sequence[CandidateSummary], resolver: Any) -> list[str]:
    """Return the names, with a label after those that several candidates have.

    The label is the first of country, parent and type that differs between them.
    """
    names = [candidate.canonical_name or "" for candidate in candidates]
    alike: defaultdict[str, list[int]] = defaultdict(list)
    for place, name in enumerate(names):
        if name:
            alike[folded(name)].append(place)
    for places in alike.values():
        if len(places) == 1:
            continue
        labels = [_labels(candidates[place], resolver) for place in places]
        differing = (kind for kind in zip(*labels, strict=True) if len({*kind}) > 1)
        for place, label in zip(places, next(differing, ()), strict=False):
            if label:
                names[place] += f" ({label})"
    return names


def _labels(candidate: CandidateSummary, resolver: Any) -> tuple[str, str, str]:
    """Return the country, the parent and the type of a candidate."""
    if resolver is not None:
        with suppress(ResolverClosedError):
            if found := resolver._namesake_labels(
                candidate.pack_id, candidate.entity_id
            ):
                return found
    place = candidate.parent_name or candidate.parent_country or ""
    return place, "", candidate.entity_type or ""


def _review_candidates(row: ResolutionResult) -> tuple[CandidateSummary, ...]:
    """Return the candidates of a row, with the current match first."""
    if row.entity_id is None:
        return row.candidates
    match = winning_candidate(row)
    others = tuple(c for c in row.candidates if c is not match)
    if match is None:
        match = CandidateSummary(entity_id=row.entity_id, score=row.score)
    if match.canonical_name is None and row.entity is not None:
        match = match.model_copy(update={"canonical_name": row.entity.canonical_name})
    return (match, *others)


class ResolutionSummary(NamedTuple):
    """Counts from a bulk resolution batch.

    ``total`` is the sum of the others, without ``corrected``.

    Attributes:
        total: Total number of rows.
        resolved: Rows with status RESOLVED.
        ambiguous: Rows with status AMBIGUOUS.
        no_match: Rows with status NO_MATCH, without those in ``blank`` and
            ``ignored``.
        error: Rows with status ERROR.
        blank: Rows without text.
        ignored: Rows whose text ``Corrections``, or a capability of your own with
            ``overrides_stored``, settled as naming no entity.
        corrected: Resolved rows whose spelling was corrected. They are part of
            ``resolved``.
    """

    total: int
    resolved: int
    ambiguous: int
    no_match: int
    error: int
    blank: int = 0
    ignored: int = 0
    corrected: int = 0


def _other_counts(summary: ResolutionSummary) -> list[tuple[str, int]]:
    """Return the counts that a printed result shows only when they are not zero."""
    names = ("blank", "ignored", "corrected")
    return [(name, count) for name in names if (count := getattr(summary, name))]


def _shown_name(result: ResolutionResult) -> str:
    """Return the name of the match, or no text when it can no longer be read."""
    from resolvekit._core.errors import ResolutionError

    winner = winning_candidate(result)
    if winner is not None and winner.canonical_name:
        return winner.canonical_name
    # A match by a code of one system has no candidates.
    try:
        return result.name or ""
    except ResolutionError:
        return ""


@dataclass(slots=True, frozen=True)
class BulkResult(Generic[_Shape]):  # noqa: UP046 - the default needs Python 3.13
    """The result of every row of a ``bulk()`` call.

    Attributes:
        values: The result of each row in the shape of the input (``pd.Series``,
            ``pl.Series``, ``np.ndarray``, ``list``, ``tuple`` or ``dict``). It is
            ``None`` for a row without a match, and the input of a row that
            ``on_error="keep"`` kept.
        source: The ``ResolutionResult`` of each row, whatever its status.
        kind: Which native shape is in ``values``.
    """

    values: _Shape
    source: Sequence[ResolutionResult]
    kind: Literal["pandas", "polars", "numpy", "list", "tuple", "dict"]
    # The resolver that made the result.
    _resolver: weakref.ref[Any] | None = field(default=None, repr=False, compare=False)
    # Whether the records had no IDs of their own.
    _ids_follow_rows: bool = field(default=False, repr=False, compare=False)

    def __getstate__(self) -> list[Any]:
        """Leave out the weak reference, which cannot be pickled."""
        return [self.values, self.source, self.kind, None, self._ids_follow_rows]

    def __copy__(self) -> BulkResult[_Shape]:
        return replace(self)

    def to(
        self,
        target: str | list[str] | type[EntityRecord],
        *,
        on_no_value: Literal["warn", "null", "raise"] = "warn",
        fill_value: str | None = None,
    ) -> _Shape:
        """Return an output of every row, as ``bulk(to=target)`` does.

        The policies given to ``bulk()`` hold: a row that ``on_ambiguous="best"``
        settled gives the value of its first candidate. The warning counts only the
        matches without a value.

        Args:
            target: A code system, an attribute, or a fallback list of names, as in
                ``bulk()``.
            on_no_value: Policy for a match without the output: ``"warn"`` (default)
                gives ``None`` and counts the row in a warning, ``"null"`` gives
                ``None``, and ``"raise"`` raises ``OutputMissingError``.
            fill_value: Text for every row whose value would be ``None``. Empty
                inputs and texts that ``Corrections`` ignores stay ``None``.

        Returns:
            A column of values in the shape of the input.

        Raises:
            ResolverClosedError: If the resolver is closed or no longer exists, as
                for a result that was pickled.
        """
        resolver = self._resolver() if self._resolver is not None else None
        if resolver is None:
            raise ResolverClosedError(
                "to() reads the values from the resolver, and it no longer exists",
                hint="keep the resolver in a variable while you use the result, or "
                "pass to= to bulk()",
            )
        return resolver._output_of(
            self, target, on_no_value=on_no_value, fill_value=fill_value
        )

    def to_list(self) -> list[Any]:
        """Return ``values`` as a plain Python list."""
        values: Any = self.values
        if isinstance(values, list):
            return values
        if isinstance(values, dict):
            return list(values.values())
        return list(values)

    def to_pandas(self) -> pd.Series:
        """Return results as a ``pandas.Series``.

        Raises:
            ImportError: If pandas is not installed.
        """
        try:
            import pandas as pd
        except ImportError as exc:
            raise ImportError(
                "to_pandas() requires pandas. "
                "Install with: pip install 'resolvekit[pandas]'"
            ) from exc
        if self.kind == "pandas":
            values: Any = self.values
            return values
        return pd.Series(self.to_list())

    def to_polars(self) -> pl.Series:
        """Return results as a ``polars.Series``.

        Raises:
            ImportError: If polars is not installed.
        """
        try:
            import polars as pl
        except ImportError as exc:
            raise ImportError(
                "to_polars() requires polars. "
                "Install with: pip install 'resolvekit[polars]'"
            ) from exc
        if self.kind == "polars":
            values: Any = self.values
            return values
        return pl.Series(self.to_list(), dtype=pl.Object)

    def _distinct(self) -> dict[int, ResolutionResult]:
        """Return the results by ``id()``. Rows with one question share a result."""
        return {id(row): row for row in self.source}

    def summary(self) -> ResolutionSummary:
        """Count the rows of this batch by outcome.

        Rows without text, and texts that ``Corrections`` ignores, are counted apart
        from the rows without a match.
        """
        counts: Counter[str] = Counter()
        rows_of = Counter(map(id, self.source))
        for key, row in self._distinct().items():
            rows = rows_of[key]
            if was_asked(row):
                counts[row.status.value] += rows
                counts["corrected"] += rows * is_corrected(row)
            else:
                counts["ignored" if row._is_overruled else "blank"] += rows
        others = ResolutionSummary._fields[1:]
        return ResolutionSummary(len(self.source), *(counts[name] for name in others))

    @property
    def failures(self) -> BulkResult:
        """Sub-result with the rows that were not resolved.

        Rows that ``summary()`` counts as ``blank`` or ``ignored`` are left out.
        ``values`` keeps the rows of a pandas or Polars series, with
        their index, and is a list for other input.
        """
        failures = {
            key
            for key, row in self._distinct().items()
            if not row.is_resolved and was_asked(row)
        }
        failed = [i for i, row in enumerate(self.source) if id(row) in failures]
        kind: Literal["pandas", "polars", "list"] = "list"
        values: Any = self.values
        if self.kind == "pandas":
            kind, values = self.kind, values.iloc[failed]
        elif self.kind == "polars":
            kind, values = self.kind, values.gather(failed)
        else:
            every = self.to_list()
            values = [every[i] for i in failed]
        return BulkResult(
            values=values,
            source=[self.source[i] for i in failed],
            kind=kind,
            _resolver=self._resolver,
            _ids_follow_rows=self._ids_follow_rows,
        )

    def explain(
        self,
        *,
        verbosity: Literal["minimal", "standard", "full"] | Verbosity = "standard",
    ) -> list[Scorecard | None]:
        """Re-run resolution with tracing for each row and return scorecards.

        Iterates ``self.source`` and calls :meth:`ResolutionResult.explain` on
        each row that has a live resolver back-ref.  Detached rows (no live
        resolver, as in deserialized results) yield ``None`` in the
        returned list.

        Args:
            verbosity: Scorecard detail level forwarded to each
                ``result.explain(verbosity=...)`` call.

        Returns:
            A list of :class:`Scorecard` (one per ``self.source`` row, in
            order), with ``None`` for any detached row.

        Note:
            Rows of ordinary queries re-run the pipeline, so cost grows with
            batch size. Code lookups made with ``from_system`` do not.
            Prefer ``result.explain()`` on individual rows when you only need
            a few diagnostics.
        """
        from resolvekit._core.errors_base import ExplainNotAvailableError

        scorecards: list[Scorecard | None] = []
        for r in self.source:
            try:
                scorecards.append(r.explain(verbosity=verbosity))
            except ExplainNotAvailableError:
                scorecards.append(None)
        return scorecards

    # Only a result of an unknown shape fits this one.
    @overload
    def unnest(self: BulkResult[Never]) -> Any: ...
    @overload
    def unnest(
        self: BulkResult[list[Any]]
        | BulkResult[tuple[Any, ...]]
        | BulkResult[dict[Any, Any]]
        | BulkResult[np.ndarray[Any, Any]],
    ) -> list[dict[str, Any]]: ...
    @overload
    def unnest(self: BulkResult[pd.Series[Any]]) -> pd.DataFrame: ...
    @overload
    def unnest(self: BulkResult[pl.Series]) -> pl.DataFrame: ...
    def unnest(self) -> Any:
        """Flatten ``self.source`` into columns.

        The columns are ``status``, ``entity_id``, ``score``, ``pack_id``,
        ``query_text``, ``match_tier``, ``is_spelling_correction`` and
        ``match_reason``. The tier is ``None`` for a row without an entity. A row that
        ``on_ambiguous="best"`` settled has its entity, and the status ``ambiguous``.
        ``match_reason`` is the reason code of every row, such as
        ``capability_match`` for an answer from ``Corrections``. A row can have
        several, separated by ``"; "``. A row that
        :meth:`summary` counts as ``blank`` has the status ``no_match`` and no
        ``query_text``.

        Returns:
            ``pd.DataFrame`` with the index of ``values`` when
            ``kind == "pandas"``; ``pl.DataFrame`` when ``kind == "polars"``; otherwise a list of dicts (one per row).
        """
        # A row that on_ambiguous="best" settled has its entity in the answer only.
        answers = {
            id(row): answer
            for row, answer in zip(self.source, self.to_list(), strict=True)
            if isinstance(answer, ResolutionResult)
        }
        cells = {}
        for key, r in self._distinct().items():
            answer = answers.get(key, r)
            cells[key] = {
                "status": r.status.value,
                "entity_id": answer.entity_id,
                "score": matched_score(answer) if answer.is_resolved else None,
                "pack_id": answer.pack_id,
                "query_text": text if (text := r.query_text) and text.strip() else None,
                "match_tier": matched_tier(answer),
                "is_spelling_correction": is_corrected(answer),
                "match_reason": "; ".join(r.reasons) or None,
            }
        records = [cells[id(row)] for row in self.source]
        if self.kind == "pandas":
            try:
                import pandas as pd
            except ImportError as exc:
                raise ImportError(
                    "unnest() with kind='pandas' requires pandas. "
                    "Install with: pip install 'resolvekit[pandas]'"
                ) from exc
            values: Any = self.values
            frame = pd.DataFrame(records, index=values.index, columns=list(_UNNESTED))
            # Without this, the dtype of a column would depend on its values.
            text = text_dtype()
            return frame.astype(
                {
                    name: text if kind is str else kind
                    for name, kind in _UNNESTED.items()
                }
            )
        if self.kind == "polars":
            try:
                import polars as pl
            except ImportError as exc:
                raise ImportError(
                    "unnest() with kind='polars' requires polars. "
                    "Install with: pip install 'resolvekit[polars]'"
                ) from exc
            dtypes = {str: pl.String, float: pl.Float64, bool: pl.Boolean}
            schema = {name: dtypes[kind] for name, kind in _UNNESTED.items()}
            return pl.DataFrame(records, schema=schema)
        return [dict(record) for record in records]

    def _questions(
        self,
    ) -> Iterator[tuple[_Question, frozenset[tuple[str, str]], ResolutionResult]]:
        """Return each row that has an answer, with what it asked and its cells.

        Spaces around a text do not count.

        A date is part of the question only if another date gave another answer. The
        blocklist uses only the text.
        """
        outcomes: defaultdict[_Question, set[Hashable]] = defaultdict(set)
        asked = []
        for row in self.source:
            text = (row.query_text or "").strip()
            if not text or row.status is ResolutionStatus.ERROR:
                continue
            cells = (
                {}
                if ReasonCode.SENTINEL_BLOCKED in row.reasons
                else question_cells(row._resolve_context, row._resolve_from_system)
            )
            dated = text, frozenset(cells.items())
            cells.pop(DATE, None)
            undated = text, frozenset(cells.items())
            outcomes[undated].add(
                (row.status, *(c.entity_id for c in _review_candidates(row)))
            )
            asked.append((row, dated, undated))
        for row, dated, undated in asked:
            question = undated if len(outcomes[undated]) == 1 else dated
            yield question, dated[1], row

    def to_review(
        self,
        path: str | Path,
        *,
        top_n: int = 3,
        min_tier: MinTier | None = "exact",
    ) -> None:
        """Write the values that need a decision to a CSV for a person to fill in.

        Each distinct text, without the spaces around it, gets one row when it is
        ambiguous, has no match, or was resolved by a match weaker than *min_tier*.
        With a context, each distinct text and context gets one. Rows with an error,
        without text, or answered by :class:`~resolvekit.capabilities.Corrections` are
        left out.

        The person writes an entity ID in ``chosen``, or ``IGNORE`` for a text that
        names no entity. ``Corrections.from_csv()`` reads the file.

        If *path* is a review file already, rows with a choice, a note or text in a
        column that a person added stay. When one of them still needs a decision,
        only its status, reason and candidates are updated. So are those of an
        ``IGNORE`` whose text has become a stored name or code. Rows that nobody filled
        in are replaced. The file has the header even when no value needs a decision.
        The chosen entity stays among the candidates with the name that it had.

        The columns are:

        - ``value``: the text.
        - ``context.country``, ``context.as_of`` and so on, and ``from_system``: what
          the call gave beside the text. Only those in use are there. A date is left
          out if it made no difference.
        - ``status`` and ``match_tier``: the result. ``match_tier`` is empty if there
          is no match.
        - ``match_reason``: ``capability_rejected`` with the reasons, if a capability
          rejected the text, ``filtered_by_constraint``, if the filters of the call
          left no match, with the dates of a record that ``as_of`` ruled out,
          ``capability_unknown_entity``, if the loaded data does not have the entity of
          an answer, ``capability_conflict``, if an answer disagrees with a stored name
          or code, or the reason that refused the first candidate, such as
          ``partial_name``. ``capability_unknown_entity`` with two names marks an answer
          whose ID now has another name than in the file.
        - ``cand_1_id``, ``cand_1_name``, ``cand_1_score`` and so on: the candidates.
          For a resolved row the first is the current match, so copy ``cand_1_id``
          to ``chosen`` to accept it. Candidates with the same name have their
          country, parent or type in brackets after it.
        - ``chosen`` and ``note``: empty, for the person.

        A cell that starts with ``=``, ``+``, ``-`` or ``@`` gets an apostrophe before
        it, because a spreadsheet would run it as a formula. ``to_review()`` and
        ``Corrections.from_csv()`` remove it. Columns that a person added are left as
        they are.

        Records from ``from_records()`` without ``id=`` give a warning, because their IDs
        follow the row order.

        Args:
            path: Review file to create or update, as UTF-8 with a byte order mark.
            top_n: Number of candidates to write. With 0, a stored name that the file
                ignores is not pointed out, nor is an ID that went to another entity.
            min_tier: Weakest kind of match that needs no review, as in ``resolve``.
                ``"exact"`` (default) accepts codes, names and the answers that a
                capability gave with ``match()``. ``"acronym"`` adds acronym matches
                and ``"fts"`` adds full-text matches. Spelling corrections always
                need review. ``None`` accepts every resolved row except a
                capability's suggestion, which always needs review.

        Raises:
            ValueError: If *min_tier* is not a known tier, or *path* holds a file
                without the columns ``value`` and ``chosen``, or that cannot be read.
                The file is then left as it is.
        """
        path = Path(path)
        earlier = _read_review(path)
        weakest = weakest_accepted(min_tier)
        resolver = self._resolver() if self._resolver is not None else None

        asked: dict[Hashable, _Asked] = {}
        for question, given, result in self._questions():
            if (question, given) in asked:
                continue
            ignored = _ignored_owners(result, top_n)
            settled = result._is_overruled and not ignored
            cells = None
            if not settled and not _is_certain(result, weakest):
                cells = _review_cells(question, result, top_n, resolver)
            context = read_cells(dict(given))
            asked[question, given] = _Asked(question, context, result, cells, ignored)

        columns = ["status", "match_tier", "match_reason"]
        for k in range(1, top_n + 1):
            columns += [f"cand_{k}_id", f"cand_{k}_name", f"cand_{k}_score"]
        columns += ["chosen", "note"]
        table = _with_filled_rows(
            earlier, columns, asked.values(), top_n=top_n, resolver=resolver
        )
        write_csv_table(path, as_text_cells(table))
        if self._ids_follow_rows and table.rows:
            warn_user(f"The records have no id= column, so {UNSTABLE_IDS}")

    if not TYPE_CHECKING:
        # Hidden from type checkers, which would accept every name because of it.
        def __getattr__(self, name: str) -> object:
            if name == "to_crosswalk":
                raise AttributeError(
                    "BulkResult.to_crosswalk() is removed; use to_review(), and "
                    "Corrections.from_csv() on the file that it wrote"
                )
            # Raises the usual error, or the one that a property raised.
            return object.__getattribute__(self, name)

    def __iter__(self):  # type: ignore[return]
        return iter(self.source)

    def __len__(self) -> int:
        return len(self.source)

    @overload
    def __getitem__(self, key: int) -> ResolutionResult: ...
    @overload
    def __getitem__(self, key: slice) -> Sequence[ResolutionResult]: ...
    def __getitem__(
        self, key: int | slice
    ) -> ResolutionResult | Sequence[ResolutionResult]:
        return self.source[key]

    def __repr__(self) -> str:
        s = self.summary()
        others = "".join(f"{name}={count} " for name, count in _other_counts(s))
        return (
            f"<BulkResult total={s.total} resolved={s.resolved} "
            f"no_match={s.no_match} ambiguous={s.ambiguous} "
            f"error={s.error} {others}kind={self.kind!r}>"
        )

    def _repr_html_(self) -> str:
        """Render scoped HTML, with a hint to use ``rk.snap()`` for rows without a match.

        Each call gets a unique container ID (``rk-bulk-N``) so styles from
        one cell never bleed into another.  All user-supplied strings are
        HTML-escaped before interpolation.
        """
        container_id = next_container_id("rk-bulk")
        scope = f"#{container_id} >"

        s = self.summary()
        has_no_match = s.no_match > 0
        others = "".join(f" | {name}: {count}" for name, count in _other_counts(s))

        summary_html = (
            f"<p><b>BulkResult</b> — "
            f"total: {s.total} | "
            f"resolved: {s.resolved} | "
            f"no_match: {s.no_match} | "
            f"ambiguous: {s.ambiguous} | "
            f"error: {s.error}"
            f"{others}"
            f"</p>"
        )

        display_rows = list(self.source[:10])
        row_htmls: list[str] = []
        for r in display_rows:
            eid = escape(r.entity_id or "")
            score = f"{r.score:.2f}" if r.score is not None else ""
            name = escape(_shown_name(r))
            pack = escape(r.pack_id or "")
            sv = r.status.value
            row_htmls.append(
                f"<tr>"
                f"<td class='rk-s-{sv}'>{sv}</td>"
                f"<td>{eid}</td>"
                f"<td>{score}</td>"
                f"<td>{name}</td>"
                f"<td>{pack}</td>"
                f"</tr>"
            )
        if len(self.source) > 10:
            row_htmls.append(
                f"<tr><td colspan='5'>… {len(self.source) - 10} more rows</td></tr>"
            )
        rows_html = (
            "<thead><tr>"
            "<th>status</th><th>entity_id</th><th>score</th>"
            "<th>name</th><th>pack_id</th>"
            f"</tr></thead><tbody>{''.join(row_htmls)}</tbody>"
        )

        hint_html = ""
        if has_no_match:
            no_match_texts = [
                r.query_text
                for r in self.source
                if r.status == ResolutionStatus.NO_MATCH
                and r.query_text
                and was_asked(r)
            ][:3]
            examples = (
                ", ".join(escape(repr(t)) for t in no_match_texts)
                if no_match_texts
                else "..."
            )
            hint_html = (
                f"<div style='margin-top:8px;padding:6px 10px;"
                f"background:#fffbeb;border-left:3px solid #f59e0b;font-size:0.9em;'>"
                f"<b>Tip:</b> {s.no_match} row(s) had no match. "
                f"Try: <code>rk.snap(query=..., candidates=[...])</code> "
                f"for closest-match lookup on unresolved values "
                f"(e.g. {examples})."
                f"</div>"
            )

        extra_style = (
            f"  {scope} table.rk-bulk th {{\n"
            f"    border-bottom: 1px solid #ddd;\n"
            f"  }}\n"
            f"  {scope} .rk-s-resolved {{\n"
            f"    color: #22c55e;\n"
            f"  }}\n"
            f"  {scope} .rk-s-ambiguous {{\n"
            f"    color: #f59e0b;\n"
            f"  }}\n"
            f"  {scope} .rk-s-no_match {{\n"
            f"    color: #ef4444;\n"
            f"  }}\n"
            f"  {scope} .rk-s-error {{\n"
            f"    color: #ef4444;\n"
            f"  }}"
        )
        table_block = scoped_table(
            prefix="rk-bulk",
            rows_html=rows_html,
            css_class="rk-bulk",
            extra_style=extra_style,
            _container_id=container_id,
        )
        return f"{summary_html}\n{table_block}\n{hint_html}"


def _review_reason(result: ResolutionResult) -> str:
    """Say what kept a match out or in doubt, or return an empty string."""
    for reason in (
        ReasonCode.FILTERED_BY_CONSTRAINT,
        ReasonCode.CAPABILITY_UNKNOWN_ENTITY,
        ReasonCode.CAPABILITY_CONFLICT,
    ):
        if reason in result.reasons:
            dates = " ".join(result._out_of_date)
            return f"{reason.value}: {dates}" if dates else reason.value
    if ReasonCode.CAPABILITY_REJECTED not in result.reasons:
        return next((r.value for r in REFUSALS if r in result.reasons), "")
    answers = result._capability_answers
    reasons = answers.rejection_reasons if answers is not None else ()
    return ": ".join(
        part
        for part in (ReasonCode.CAPABILITY_REJECTED.value, "; ".join(reasons))
        if part
    )
