"""BulkResult: what ``bulk()`` returns without ``to=``."""

from __future__ import annotations

import re
import warnings
import weakref
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, NamedTuple, overload

from resolvekit.core.errors_base import ResolvekitWarning, ResolverClosedError
from resolvekit.core.model._repr import escape, next_container_id, scoped_table
from resolvekit.core.model.crosswalk import IGNORE as _IGNORE_SENTINEL
from resolvekit.core.model.crosswalk import Crosswalk
from resolvekit.core.model.min_tier import (
    MinTier,
    reaches_tier,
    weakest_accepted,
    winning_candidate,
    winning_match,
)
from resolvekit.core.model.result import (
    CandidateSummary,
    MatchTier,
    ReasonCode,
    ResolutionResult,
    ResolutionStatus,
)
from resolvekit.core.util.decision_csv import (
    CsvTable,
    read_csv_table,
    write_csv_table,
)
from resolvekit.core.util.row_notes import counted, listed

if TYPE_CHECKING:
    import pandas as pd
    import polars as pl

    from resolvekit.core.explain.scorecard import Scorecard, Verbosity
    from resolvekit.core.model.entity import EntityRecord


class _TextOutcome(NamedTuple):
    status: ResolutionStatus
    entity_id: str | None
    ignored: bool
    pack_id: str | None
    candidates: tuple[tuple[str | None, str], ...]


_CANDIDATE_COLUMN = re.compile(r"cand_\d+_(id|name|score)")


def _read_review(path: Path) -> CsvTable:
    """Return the review file at *path*, or an empty table if there is none."""
    if not path.exists() or path.stat().st_size == 0:
        return CsvTable([], [], ",")
    return read_csv_table(path, kind="review", required=("value", "chosen"))


def _with_filled_rows(earlier: CsvTable, new: CsvTable) -> CsvTable:
    """Put the rows that a person filled in before the new ones."""
    added = [
        name
        for name in earlier.columns
        if name not in new.columns and not _CANDIDATE_COLUMN.fullmatch(name)
    ]
    fresh = {row["value"]: row for row in new.rows}
    kept: list[dict[str, str]] = []
    for row in earlier.rows:
        filled = {
            name: row[name]
            for name in ("chosen", "note", *added)
            if row.get(name, "").strip()
        }
        # to_review() writes these notes itself.
        written = (
            ReasonCode.CAPABILITY_REJECTED.value,
            fresh.get(row["value"], {}).get("note"),
        )
        if "note" in filled and filled["note"] in written:
            del filled["note"]
        if filled:
            kept.append({**fresh.get(row["value"], row), **filled})
    columns = [*new.columns, *added]
    done = {row["value"] for row in kept}
    return CsvTable(
        columns,
        [{name: row.get(name, "") for name in columns} for row in kept]
        + [row for row in new.rows if row["value"] not in done],
        earlier.delimiter,
    )


def _is_certain(row: ResolutionResult, weakest: MatchTier | None) -> bool:
    """Whether a row needs no review: it was already decided or reaches the tier."""
    if not row.is_resolved or row.entity_id is None:
        return False
    if row._explanation_source == "crosswalk":
        return True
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

    Attributes:
        total: Total number of rows.
        resolved: Rows with status RESOLVED.
        ambiguous: Rows with status AMBIGUOUS.
        no_match: Rows with status NO_MATCH.
        error: Rows with status ERROR.
    """

    total: int
    resolved: int
    ambiguous: int
    no_match: int
    error: int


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

    # ------------------------------------------------------------------
    # Conversion helpers
    # ------------------------------------------------------------------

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
                inputs and ``rk.IGNORE`` rows stay ``None``.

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

    # ------------------------------------------------------------------
    # Diagnostics
    # ------------------------------------------------------------------

    def summary(self) -> ResolutionSummary:
        """Return per-status counts for this batch.

        Returns:
            :class:`ResolutionSummary` with ``total``, ``resolved``,
            ``ambiguous``, ``no_match``, and ``error`` counts.
        """
        resolved = ambiguous = no_match = error = 0
        for r in self.source:
            match r.status:
                case ResolutionStatus.RESOLVED:
                    resolved += 1
                case ResolutionStatus.AMBIGUOUS:
                    ambiguous += 1
                case ResolutionStatus.NO_MATCH:
                    no_match += 1
                case ResolutionStatus.ERROR:
                    error += 1
        return ResolutionSummary(
            total=len(self.source),
            resolved=resolved,
            ambiguous=ambiguous,
            no_match=no_match,
            error=error,
        )

    @property
    def failures(self) -> BulkResult:
        """Sub-result containing only non-RESOLVED rows.

        Returns a new ``BulkResult`` filtered to rows where status is not
        ``RESOLVED``.  ``values`` is a plain ``list`` in the returned instance.
        """
        values = self.to_list()
        failed = [
            i
            for i, r in enumerate(self.source)
            if r.status != ResolutionStatus.RESOLVED
        ]
        return BulkResult(
            values=[values[i] for i in failed],
            source=[self.source[i] for i in failed],
            kind="list",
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
        resolver — common in deserialized results) yield ``None`` in the
        returned list.

        Args:
            verbosity: Scorecard detail level forwarded to each
                ``result.explain(verbosity=...)`` call.

        Returns:
            A list of :class:`Scorecard` (one per ``self.source`` row, in
            order), with ``None`` for any detached row.

        Note:
            Re-runs the pipeline for every row — cost scales with batch size.
            Prefer ``result.explain()`` on individual rows when you only need
            a few diagnostics.
        """
        from resolvekit.core.errors_base import ExplainNotAvailableError

        scorecards: list[Scorecard | None] = []
        for r in self.source:
            try:
                scorecards.append(r.explain(verbosity=verbosity))
            except ExplainNotAvailableError:
                scorecards.append(None)
        return scorecards

    def unnest(self) -> Any:
        """Flatten ``self.source`` into columns: status, entity_id, score, pack_id, query_text.

        Returns:
            ``pd.DataFrame`` with the index of ``values`` when
            ``kind == "pandas"``; ``pl.DataFrame`` when ``kind == "polars"``; otherwise a list of dicts (one per row).
        """
        records = [
            {
                "status": r.status.value,
                "entity_id": r.entity_id,
                "score": r.score,
                "pack_id": r.pack_id,
                "query_text": r.query_text,
            }
            for r in self.source
        ]
        if self.kind == "pandas":
            try:
                import pandas as pd
            except ImportError as exc:
                raise ImportError(
                    "unnest() with kind='pandas' requires pandas. "
                    "Install with: pip install 'resolvekit[pandas]'"
                ) from exc
            return pd.DataFrame(records, index=self.values.index)
        if self.kind == "polars":
            try:
                import polars as pl
            except ImportError as exc:
                raise ImportError(
                    "unnest() with kind='polars' requires polars. "
                    "Install with: pip install 'resolvekit[polars]'"
                ) from exc
            return pl.DataFrame(records)
        return records

    # ------------------------------------------------------------------
    # Review round-trip
    # ------------------------------------------------------------------

    def _text_outcomes(
        self, *, values: set[str] | None = None
    ) -> tuple[dict[str, _TextOutcome], set[str]]:
        """Find values whose rows gave answers that one choice per text cannot hold.

        An ERROR row gives no answer, so it is left out.
        """
        outcomes: dict[str, _TextOutcome] = {}
        conflicts: set[str] = set()
        for row in self.source:
            value = row.query_text
            if (
                value is None
                or (values is not None and value not in values)
                or row.status is ResolutionStatus.ERROR
            ):
                continue
            outcome = _TextOutcome(
                row.status,
                row.entity_id,
                row._explanation_source == "crosswalk_ignore",
                row.pack_id,
                tuple((c.pack_id, c.entity_id) for c in row.candidates)
                if row.candidates and not row.is_resolved
                else (),
            )
            if outcomes.setdefault(value, outcome) != outcome:
                conflicts.add(value)
        return outcomes, conflicts

    def _rows_to_review(self, weakest: MatchTier | None) -> dict[str, ResolutionResult]:
        """Return the first row of each value that needs a person's decision."""
        rows: dict[str, ResolutionResult] = {}
        for row in self.source:
            if (
                row.query_text is None
                or row.status is ResolutionStatus.ERROR
                or row._explanation_source == "crosswalk_ignore"
                or _is_certain(row, weakest)
            ):
                continue
            rows.setdefault(row.query_text, row)
        return rows

    def to_review(
        self,
        path: str | Path,
        *,
        top_n: int = 3,
        min_tier: MinTier | None = "exact",
    ) -> None:
        """Write the values that need a decision to a CSV for human review.

        Each unique ``query_text`` gets one row when it is AMBIGUOUS, NO_MATCH,
        or resolved by a match weaker than *min_tier*. These are the values that
        ``to_crosswalk`` leaves out for the same *min_tier*. ERROR rows, rows
        decided by a crosswalk and rows with ``query_text=None`` are omitted.

        If *path* is a review file already, rows with a choice, a note or text in a
        column that a person added stay. When one of these values still needs a
        decision, only its status and candidates are updated. Rows that nobody
        filled in are replaced.

        The file always includes the header, even when no value needs a decision.

        Columns: ``value``, ``status``, ``match_tier``, then for k in 1..top_n:
        ``cand_k_id``, ``cand_k_name``, ``cand_k_score``, then
        ``chosen`` (empty), ``note`` (empty, or ``capability_rejected`` for a value that
        a capability rejected, with its reasons). For a resolved row the first
        candidate is the current match and ``match_tier`` is its tier. Copy
        ``cand_1_id`` to ``chosen`` to accept it. ``match_tier`` is empty for
        other rows.

        Parameters
        ----------
        path:
            Review file to create or update, as UTF-8 with a byte order mark.
        top_n:
            Number of candidate columns to include.  Defaults to 3.
        min_tier:
            Weakest kind of match that needs no review, as in ``resolve``.
            ``"exact"`` (default) accepts codes and names. ``"acronym"`` adds
            acronym matches and ``"fts"`` adds full-text matches. Spelling
            corrections always need review. ``None`` accepts every resolved row
            except a capability's suggestion, which always needs review.

        Warns
        -----
        ResolvekitWarning
            When rows with the same value have different outcomes. The file has one
            decision for each value, so it leaves these values out. Review their
            rows separately.

        Raises
        ------
        ValueError
            When *min_tier* is not a known tier, or *path* holds a file without
            the columns ``value`` and ``chosen``, or that cannot be read. The file
            is then left as it is.
        """
        path = Path(path)
        earlier = _read_review(path)

        fieldnames = ["value", "status", "match_tier"]
        for k in range(1, top_n + 1):
            fieldnames += [f"cand_{k}_id", f"cand_{k}_name", f"cand_{k}_score"]
        fieldnames += ["chosen", "note"]

        pending = self._rows_to_review(weakest_accepted(min_tier))
        _, conflicts = self._text_outcomes(values=set(pending))
        rows: list[dict[str, str]] = []
        for value, r in pending.items():
            if value in conflicts:
                continue
            tier = winning_match(r).match_tier if r.is_resolved else None
            row = {
                "value": value,
                "status": r.status.value,
                "match_tier": tier.value if tier is not None else "",
            }
            candidates = _review_candidates(r)
            for k in range(1, top_n + 1):
                idx = k - 1
                if idx < len(candidates):
                    cand = candidates[idx]
                    row[f"cand_{k}_id"] = cand.entity_id
                    row[f"cand_{k}_name"] = cand.canonical_name or ""
                    score = cand.score
                    row[f"cand_{k}_score"] = f"{score:.4f}" if score is not None else ""
                else:
                    row[f"cand_{k}_id"] = ""
                    row[f"cand_{k}_name"] = ""
                    row[f"cand_{k}_score"] = ""
            row["chosen"] = ""
            row["note"] = _rejection_note(r)
            rows.append(row)

        write_csv_table(
            path, _with_filled_rows(earlier, CsvTable(fieldnames, rows, ","))
        )
        if left_out := [value for value in pending if value in conflicts]:
            warnings.warn(
                f"to_review() left out {counted(len(left_out), 'value')} whose rows "
                f"have different outcomes: {listed(left_out, repr)}. Review these "
                "rows separately.",
                ResolvekitWarning,
                stacklevel=2,
            )

    def to_crosswalk(
        self,
        review: str | Path | None = None,
        *,
        strict: bool = True,
        min_tier: MinTier | None = "exact",
    ) -> Crosswalk:
        """Merge certain matches with a filled review file into a Crosswalk.

        A resolved row is certain when its match reaches *min_tier* or when a
        crosswalk decided it. Certain rows are stored when every row of the
        value gave the same outcome, whatever its domain or context. ERROR rows
        do not count. Values that a crosswalk ignored stay ignored.

        If *review* is given, each row with a non-empty ``chosen`` column
        overrides (or adds to) these entries: ``chosen == "IGNORE"`` maps the
        value to the IGNORE sentinel; any other non-empty value is treated as an
        entity-id.  The review file's ``value`` and ``chosen`` columns are the
        only ones read.

        Parameters
        ----------
        review:
            Optional path to a CSV produced by ``to_review`` and filled in
            by a human.  Missing ``value`` or ``chosen`` columns raise
            ``ValueError``.
        strict:
            Forwarded to :meth:`Crosswalk.from_dict`.  When ``True`` (default),
            ``bulk(crosswalk=...)`` raises ``CrosswalkError`` for unknown ids at
            apply time.
        min_tier:
            Weakest kind of match to store without review, as in ``resolve``.
            ``"exact"`` (default) accepts codes and names. ``"acronym"`` adds
            acronym matches and ``"fts"`` adds full-text matches. Spelling
            corrections are never stored without review. ``None`` stores every
            resolved row except a capability's suggestion. Pass the same
            value to ``to_review``.

        Returns
        -------
        Crosswalk
            Ready for use as ``crosswalk=`` in the next ``bulk()`` call.

        Warns
        -----
        ResolvekitWarning
            When some values have no entry, with the number of distinct values.

        Raises
        ------
        ValueError
            When *min_tier* is not a known tier, or *review* lacks required
            columns (``value``, ``chosen``), contains conflicting choices for one
            value, or supplies a decision for a value with conflicting outcomes,
            targets, or candidate IDs. Also when a choice is ``IGNORE`` and a
            candidate of that value has this ID.
        """
        pending = self._rows_to_review(weakest_accepted(min_tier))
        outcomes, conflicts = self._text_outcomes()
        # Values: str (entity-id) or _Ignore sentinel; typed as Any to keep
        # Crosswalk.from_dict happy (it accepts str | _Ignore | None).
        auto: dict[str, Any] = {
            value: _IGNORE_SENTINEL if outcome.ignored else outcome.entity_id
            for value, outcome in outcomes.items()
            if (outcome.ignored or outcome.entity_id is not None)
            and value not in conflicts
            and value not in pending
        }

        # Overlay manual decisions from the review file.
        manual: dict[str, Any] = {}
        if review is not None:
            table = read_csv_table(
                Path(review), kind="review", required=("value", "chosen")
            )
            for row in table.rows:
                chosen = row["chosen"]
                if not chosen.strip():
                    continue  # still pending
                value = row["value"]
                listed = (
                    {c.entity_id for c in _review_candidates(pending[value])}
                    if value in pending
                    else set()
                )
                if chosen not in listed:
                    chosen = chosen.strip()
                if value in conflicts:
                    raise ValueError(
                        f"Cannot apply review decision for {value!r}: rows with "
                        "this value have conflicting resolution outcomes. "
                        "Review the rows separately."
                    )
                if chosen == "IGNORE" and chosen in listed:
                    raise ValueError(
                        f"The choice 'IGNORE' for {value!r} is unclear, because a "
                        "candidate has that ID. Remove it from the file and add "
                        "the decision with Crosswalk.from_dict()."
                    )
                decision = _IGNORE_SENTINEL if chosen == "IGNORE" else chosen
                if manual.setdefault(value, decision) != decision:
                    raise ValueError(f"Conflicting review decisions for {value!r}")

        # Manual overrides auto on key collision (human decided).
        merged: dict[str, Any] = {**auto, **manual}
        undecided = {
            row.query_text for row in self.source if row.query_text is not None
        } - merged.keys()
        if undecided:
            message = (
                f"to_crosswalk() left out {len(undecided)} distinct value(s) with "
                "no certain match and no review decision."
            )
            writable = len(undecided & (pending.keys() - conflicts))
            if writable:
                message += (
                    f" Write {writable} to a file with to_review(), fill in "
                    "'chosen' and pass the file as review=."
                )
            if blocked := len(undecided) - writable:
                message += (
                    f" to_review() cannot write {blocked}, because the rows failed "
                    "or have conflicting outcomes."
                )
            warnings.warn(message, ResolvekitWarning, stacklevel=2)
        return Crosswalk.from_dict(merged, strict=strict)

    # ------------------------------------------------------------------
    # Collection protocol
    # ------------------------------------------------------------------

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

    # ------------------------------------------------------------------
    # Representations
    # ------------------------------------------------------------------

    def __repr__(self) -> str:
        s = self.summary()
        return (
            f"<BulkResult total={s.total} resolved={s.resolved} "
            f"no_match={s.no_match} ambiguous={s.ambiguous} "
            f"error={s.error} kind={self.kind!r}>"
        )

    def _repr_html_(self) -> str:
        """Sklearn-scoped HTML with a cross-verb snap hint when NO_MATCH rows exist.

        Each call gets a unique container ID (``rk-bulk-N``) so styles from
        one cell never bleed into another.  All user-supplied strings are
        HTML-escaped before interpolation.  When any source row has
        ``status == NO_MATCH``, appends a suggestion box pointing users to
        ``rk.snap()``.
        """
        container_id = next_container_id("rk-bulk")
        scope = f"#{container_id} >"

        s = self.summary()
        has_no_match = s.no_match > 0

        summary_html = (
            f"<p><b>BulkResult</b> — "
            f"total: {s.total} | "
            f"resolved: {s.resolved} | "
            f"no_match: {s.no_match} | "
            f"ambiguous: {s.ambiguous} | "
            f"error: {s.error}"
            f"</p>"
        )

        display_rows = list(self.source[:10])
        row_htmls: list[str] = []
        for r in display_rows:
            eid = escape(r.entity_id or "")
            score = f"{r.score:.2f}" if r.score is not None else ""
            name = escape((r.entity.canonical_name if r.entity else "") or "")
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
                if r.status == ResolutionStatus.NO_MATCH and r.query_text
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
        # scoped_table returns <div id><style>…</style><table>…</table></div>;
        # summary_html and hint_html live outside the <table> but inside the
        # same container div, so we build the container manually and delegate
        # the table+style block to scoped_table then embed it.
        table_block = scoped_table(
            prefix="rk-bulk",
            rows_html=rows_html,
            css_class="rk-bulk",
            extra_style=extra_style,
            _container_id=container_id,
        )
        return f"{summary_html}\n{table_block}\n{hint_html}"


def _rejection_note(result: ResolutionResult) -> str:
    """Return the review note of a rejected value, or an empty string."""
    if ReasonCode.CAPABILITY_REJECTED not in result.reasons:
        return ""
    answers = result._capability_answers
    reasons = answers.rejection_reasons if answers is not None else ()
    return ": ".join(
        part
        for part in (ReasonCode.CAPABILITY_REJECTED.value, "; ".join(reasons))
        if part
    )
