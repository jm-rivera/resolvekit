"""BulkResult: what ``bulk()`` returns without ``to=``."""

from __future__ import annotations

import weakref
from collections import Counter, defaultdict
from collections.abc import Hashable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, NamedTuple, overload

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
    CandidateSummary,
    MatchTier,
    ReasonCode,
    ResolutionResult,
    ResolutionStatus,
)
from resolvekit._core.model.review_cells import (
    CANDIDATE_COLUMN,
    DATE,
    is_question_column,
    question_cells,
    read_cells,
    standard_columns,
)
from resolvekit._core.model.row_outcome import is_corrected, matched_tier, was_asked
from resolvekit._core.util.decision_csv import (
    CsvTable,
    read_csv_table,
    write_csv_table,
)

if TYPE_CHECKING:
    import pandas as pd
    import polars as pl

    from resolvekit._core.explain.scorecard import Scorecard, Verbosity
    from resolvekit._core.model.entity import EntityRecord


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
}


def _read_review(path: Path) -> CsvTable:
    """Return the review file at *path*, or an empty table if there is none."""
    if not path.exists() or path.stat().st_size == 0:
        return CsvTable([], [], ",")
    return read_csv_table(
        path,
        kind="review",
        required=("value", "chosen"),
        spell=standard_columns,
    )


def _key(row: Mapping[str, str]) -> Hashable:
    """Return what makes the question of a row distinct, as ``Corrections`` reads it.

    Raises:
        ValueError: If a cell of the context cannot be read.
    """
    cells = {
        name: cell.strip()
        for name, cell in row.items()
        if is_question_column(name) and cell.strip()
    }
    return row["value"], frozenset(read_cells(cells).items())


def _with_filled_rows(earlier: CsvTable, new: CsvTable) -> CsvTable:
    """Put the rows that a person filled in before the new ones."""
    asked = [name for name in earlier.columns if is_question_column(name)]
    asked = sorted({*asked, *filter(is_question_column, new.columns)})
    written = [name for name in new.columns if name not in ("value", *asked)]
    added = [
        name
        for name in earlier.columns
        if name not in ("value", *asked, *written)
        and not CANDIDATE_COLUMN.fullmatch(name)
    ]
    fresh = {_key(row): row for row in new.rows}
    kept: list[dict[str, str]] = []
    done = set()
    for row in earlier.rows:
        filled = {
            name: row[name]
            for name in ("chosen", "note", *added)
            if row.get(name, "").strip()
        }
        if filled:
            done.add(key := _key(row))
            found = {
                name: cell
                for name, cell in fresh.get(key, {}).items()
                if name in written
            }
            kept.append({**row, **found, **filled})
    columns = ["value", *asked, *written, *added]
    return CsvTable(
        columns,
        [{name: row.get(name, "") for name in columns} for row in kept]
        + [row for key, row in fresh.items() if key not in done],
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
class BulkResult:
    """The result of every row of a ``bulk()`` call.

    Attributes:
        values: The result of each row in the shape of the input (``pd.Series``,
            ``pl.Series``, ``np.ndarray``, ``list``, ``tuple`` or ``dict``). It is
            ``None`` for a row without a match, and the input of a row that
            ``on_error="keep"`` kept.
        source: The ``ResolutionResult`` of each row, whatever its status.
        kind: Which native shape is in ``values``.
    """

    values: Any
    source: Sequence[ResolutionResult]
    kind: Literal["pandas", "polars", "numpy", "list", "tuple", "dict"]
    # The resolver that made the result.
    _resolver: weakref.ref[Any] | None = field(default=None, repr=False, compare=False)

    def __getstate__(self) -> list[Any]:
        """Leave out the weak reference, which cannot be pickled."""
        return [self.values, self.source, self.kind, None]

    def __copy__(self) -> BulkResult:
        return replace(self)

    def to(
        self,
        target: str | list[str] | type[EntityRecord],
        *,
        on_no_value: Literal["warn", "null", "raise"] = "warn",
        fill_value: str | None = None,
    ) -> Any:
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
        if isinstance(self.values, list):
            return self.values
        if isinstance(self.values, tuple):
            return list(self.values)
        if isinstance(self.values, dict):
            return list(self.values.values())
        return list(self.values)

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
            return self.values  # type: ignore[return-value]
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
            return self.values  # type: ignore[return-value]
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
        if self.kind == "pandas":
            kind, values = self.kind, self.values.iloc[failed]
        elif self.kind == "polars":
            kind, values = self.kind, self.values.gather(failed)
        else:
            every = self.to_list()
            values = [every[i] for i in failed]
        return BulkResult(
            values=values,
            source=[self.source[i] for i in failed],
            kind=kind,
            _resolver=self._resolver,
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

    def unnest(self) -> Any:
        """Flatten ``self.source`` into columns.

        The columns are ``status``, ``entity_id``, ``score``, ``pack_id``,
        ``query_text``, ``match_tier`` and ``is_spelling_correction``. The last two
        are ``None`` and ``False`` for a row that was not resolved.

        Returns:
            ``pd.DataFrame`` with the index of ``values`` when
            ``kind == "pandas"``; ``pl.DataFrame`` when ``kind == "polars"``; otherwise a list of dicts (one per row).
        """
        cells = {
            key: {
                "status": r.status.value,
                "entity_id": r.entity_id,
                "score": r.score,
                "pack_id": r.pack_id,
                "query_text": r.query_text,
                "match_tier": matched_tier(r),
                "is_spelling_correction": is_corrected(r),
            }
            for key, r in self._distinct().items()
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
            frame = pd.DataFrame(
                records, index=self.values.index, columns=list(_UNNESTED)
            )
            # An empty column of objects would not work as a filter.
            return frame.astype({"is_spelling_correction": bool})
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

    def _questions(self) -> Iterator[tuple[_Question, ResolutionResult]]:
        """Return each row that has an answer, with what it asked.

        A date is part of the question only if another date gave another answer. The
        blocklist uses only the text.
        """
        outcomes: defaultdict[_Question, set[Hashable]] = defaultdict(set)
        asked = []
        for row in self.source:
            text = row.query_text
            if not (text and text.strip()) or row.status is ResolutionStatus.ERROR:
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
            yield (undated if len(outcomes[undated]) == 1 else dated), row

    def to_review(
        self,
        path: str | Path,
        *,
        top_n: int = 3,
        min_tier: MinTier | None = "exact",
    ) -> None:
        """Write the values that need a decision to a CSV for a person to fill in.

        Each distinct text gets one row when it is ambiguous, has no match, or was
        resolved by a match weaker than *min_tier*. With a context, each distinct
        text and context gets one. Rows with an error, without text, or answered by
        :class:`~resolvekit.capabilities.Corrections` are left out.

        The person writes an entity ID in ``chosen``, or ``IGNORE`` for a text that
        names no entity. ``Corrections.from_csv()`` reads the file.

        If *path* is a review file already, rows with a choice, a note or text in a
        column that a person added stay. When one of them still needs a decision,
        only its status and candidates are updated. Rows that nobody filled in are
        replaced. The file has the header even when no value needs a decision.

        The columns are:

        - ``value``: the text.
        - ``context.country``, ``context.as_of`` and so on, and ``from_system``: what
          the call gave beside the text. Only those in use are there. A date is left
          out if it made no difference.
        - ``status`` and ``match_tier``: the result. ``match_tier`` is empty if there
          is no match.
        - ``match_reason``: ``capability_rejected`` with the reasons, if a capability
          rejected the text, or ``filtered_by_constraint``, if the filters of the call
          left no match.
        - ``cand_1_id``, ``cand_1_name``, ``cand_1_score`` and so on: the candidates.
          For a resolved row the first is the current match, so copy ``cand_1_id``
          to ``chosen`` to accept it.
        - ``chosen`` and ``note``: empty, for the person.

        Args:
            path: Review file to create or update, as UTF-8 with a byte order mark.
            top_n: Number of candidates to write.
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

        rows: dict[_Question, dict[str, str]] = {}
        for question, result in self._questions():
            if question in rows or result._is_overruled or _is_certain(result, weakest):
                continue
            tier = winning_match(result).match_tier if result.is_resolved else None
            text, cells = question
            row = {
                "value": text,
                **dict(cells),
                "status": result.status.value,
                "match_tier": tier.value if tier is not None else "",
                "match_reason": _review_reason(result),
            }
            for k, candidate in enumerate(_review_candidates(result)[:top_n], start=1):
                score = candidate.score
                row[f"cand_{k}_id"] = candidate.entity_id
                row[f"cand_{k}_name"] = candidate.canonical_name or ""
                row[f"cand_{k}_score"] = f"{score:.4f}" if score is not None else ""
            rows[question] = row

        columns = ["value", *sorted({name for _, cells in rows for name, _ in cells})]
        columns += ["status", "match_tier", "match_reason"]
        for k in range(1, top_n + 1):
            columns += [f"cand_{k}_id", f"cand_{k}_name", f"cand_{k}_score"]
        columns += ["chosen", "note"]
        table = CsvTable(columns, list(rows.values()), ",")
        write_csv_table(path, _with_filled_rows(earlier, table))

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
    """Say what excluded a match, or return an empty string."""
    if ReasonCode.FILTERED_BY_CONSTRAINT in result.reasons:
        return ReasonCode.FILTERED_BY_CONSTRAINT.value
    if ReasonCode.CAPABILITY_REJECTED not in result.reasons:
        return ""
    answers = result._capability_answers
    reasons = answers.rejection_reasons if answers is not None else ()
    return ": ".join(
        part
        for part in (ReasonCode.CAPABILITY_REJECTED.value, "; ".join(reasons))
        if part
    )
