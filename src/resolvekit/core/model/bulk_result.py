"""BulkResult — return type for bulk() when output is rich (not scalar to=).

Returned by ``bulk()`` ONLY when:
- ``to=None`` (Series of ResolutionResult)
- ``output="record"`` (Series-of-struct)
- ``output="frame"`` (flattened DataFrame)

For scalar ``to=`` (e.g. ``to="iso3"``), ``bulk()`` returns the native shape
directly (``pd.Series``, ``pl.Series``, ``np.ndarray``, or ``list``).

Note: ``source`` is a ``Sequence[ResolutionResult]`` (typically a ``list``),
so ``BulkResult`` instances are not hashable — don't use as dict keys or set members.
"""

from __future__ import annotations

import csv
import warnings
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, NamedTuple, overload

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

if TYPE_CHECKING:
    import pandas as pd
    import polars as pl

    from resolvekit.core.explain.scorecard import Scorecard, Verbosity


# Explanation sources of rows that end before the resolver uses domain or context.
_PRE_LOOKUP_SOURCES = frozenset({"invalid_input", "sentinel_blocklist"})


class _TextOutcome(NamedTuple):
    status: ResolutionStatus
    entity_id: str | None
    domain: tuple[str, ...] | None
    context_key: tuple[Any, ...] | None
    ignored: bool
    pack_id: str | None
    candidates: tuple[tuple[str | None, str], ...]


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
        match = CandidateSummary(entity_id=row.entity_id, confidence=row.confidence)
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
    """Bulk resolution outcome with diagnostics and native-shape values.

    Attributes:
        values: The native output shape (``pd.Series``, ``pl.Series``,
            ``np.ndarray``, ``list``, or ``tuple``).
        source: Per-row ``ResolutionResult`` instances.
        kind: Which native shape is in ``values``.
    """

    values: Any
    source: Sequence[ResolutionResult]
    kind: Literal["pandas", "polars", "numpy", "list", "tuple", "dict"]

    # ------------------------------------------------------------------
    # Conversion helpers
    # ------------------------------------------------------------------

    def _is_frame_values(self) -> bool:
        """Return True when ``values`` is a DataFrame (``output='frame'`` path)."""
        try:
            import pandas as pd

            if isinstance(self.values, pd.DataFrame):
                return True
        except ImportError:
            pass
        try:
            import polars as pl

            if isinstance(self.values, pl.DataFrame):
                return True
        except ImportError:
            pass
        return False

    def to_list(self) -> list[Any]:
        """Return results as a plain Python list.

        Raises:
            TypeError: If this ``BulkResult`` came from ``output='frame'`` —
                ``values`` is a DataFrame; access it directly or call
                ``unnest()``.
        """
        if self._is_frame_values():
            raise TypeError(
                "to_list() is not supported on output='frame' BulkResult; "
                "access .values directly (it's a DataFrame) or call .unnest()"
            )
        if isinstance(self.values, list):
            return self.values
        if isinstance(self.values, tuple):
            return list(self.values)
        if isinstance(self.values, dict):
            return list(self.values.values())
        try:
            return list(self.values)
        except TypeError:
            return list(self.source)

    def to_pandas(self) -> pd.Series:
        """Return results as a ``pandas.Series``.

        Raises:
            ImportError: If pandas is not installed.
            TypeError: If this ``BulkResult`` came from ``output='frame'`` —
                ``values`` is already a DataFrame; access it directly.
        """
        try:
            import pandas as pd
        except ImportError as exc:
            raise ImportError(
                "to_pandas() requires pandas. "
                "Install with: pip install 'resolvekit[pandas]'"
            ) from exc
        if self._is_frame_values():
            raise TypeError(
                "to_pandas() returns a Series; this BulkResult came from "
                "output='frame' (values is a DataFrame). Access .values directly."
            )
        if self.kind == "pandas":
            return self.values  # type: ignore[return-value]
        return pd.Series(self.to_list())

    def to_polars(self) -> pl.Series:
        """Return results as a ``polars.Series``.

        Raises:
            ImportError: If polars is not installed.
            TypeError: If this ``BulkResult`` came from ``output='frame'`` —
                ``values`` is already a DataFrame; access it directly.
        """
        try:
            import polars as pl
        except ImportError as exc:
            raise ImportError(
                "to_polars() requires polars. "
                "Install with: pip install 'resolvekit[polars]'"
            ) from exc
        if self._is_frame_values():
            raise TypeError(
                "to_polars() returns a Series; this BulkResult came from "
                "output='frame' (values is a DataFrame). Access .values directly."
            )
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

        For ``output='frame'`` results, ``values`` is sliced as a DataFrame
        (preserving columns and index) and ``kind`` is preserved so downstream code
        keeps working with the same shape.
        """
        fail_indices = [
            i
            for i, r in enumerate(self.source)
            if r.status != ResolutionStatus.RESOLVED
        ]
        fail_source = [self.source[i] for i in fail_indices]
        if self._is_frame_values():
            # Preserve the frame shape and original kind for downstream code.
            try:
                import pandas as pd

                if isinstance(self.values, pd.DataFrame):
                    return BulkResult(
                        values=self.values.iloc[fail_indices],
                        source=fail_source,
                        kind=self.kind,
                    )
            except ImportError:
                pass
            try:
                import polars as pl

                if isinstance(self.values, pl.DataFrame):
                    return BulkResult(
                        values=self.values[fail_indices],
                        source=fail_source,
                        kind=self.kind,
                    )
            except ImportError:
                pass
        fail_values: list[Any]
        try:
            # For dict kind, iterate values (not keys) so index-slicing works correctly.
            all_values = self.to_list() if self.kind == "dict" else list(self.values)
            fail_values = [all_values[i] for i in fail_indices]
        except (TypeError, IndexError):
            fail_values = list(fail_source)
        return BulkResult(
            values=fail_values,
            source=fail_source,
            kind="list",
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
        """Flatten ``self.source`` into columns: status, entity_id, confidence, pack_id, query_text.

        Returns:
            ``pd.DataFrame`` with the index of ``values`` when
            ``kind == "pandas"``; ``pl.DataFrame`` when ``kind == "polars"``; otherwise a list of dicts (one per row).
        """
        records = [
            {
                "status": r.status.value,
                "entity_id": r.entity_id,
                "confidence": r.confidence,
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
        """Find values whose recorded outcomes cannot share one text-keyed choice.

        An ERROR row supplies no outcome. It conflicts only when it failed under
        a different domain or context; one whose context could not be built is
        left out. Blank and blocklisted inputs end before lookup, so their domain
        and context do not count towards a conflict.
        """
        outcomes: dict[str, _TextOutcome] = {}
        conflicts: set[str] = set()
        failed_scopes: dict[str, set[tuple[Any, Any]]] = {}
        pre_lookup: set[str] = set()
        for row in self.source:
            value = row.query_text
            if value is None or (values is not None and value not in values):
                continue
            if row.status is ResolutionStatus.ERROR:
                if row._failed_in_scope:
                    failed_scopes.setdefault(value, set()).add(
                        (row._resolve_domain, row._recorded_context_key)
                    )
                continue
            before_lookup = row._explanation_source in _PRE_LOOKUP_SOURCES
            if before_lookup:
                pre_lookup.add(value)
            outcome = _TextOutcome(
                row.status,
                row.entity_id,
                None if before_lookup else row._resolve_domain,
                None
                if before_lookup
                else row._resolve_context._cache_key()
                if row._resolve_context is not None
                else row._recorded_context_key,
                row._explanation_source == "crosswalk_ignore",
                row.pack_id,
                tuple((c.pack_id, c.entity_id) for c in row.candidates)
                if row.candidates and not row.is_resolved
                else (),
            )
            if outcomes.setdefault(value, outcome) != outcome:
                conflicts.add(value)
        for value, scopes in failed_scopes.items():
            outcome = outcomes.get(value)
            if outcome is None or value in pre_lookup:
                continue
            if scopes != {(outcome.domain, outcome.context_key)}:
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

        The file always includes the header, even when no value needs a decision.

        Columns: ``value``, ``status``, ``match_tier``, then for k in 1..top_n:
        ``cand_k_id``, ``cand_k_name``, ``cand_k_conf``, then
        ``chosen`` (empty), ``note`` (empty, or ``matcher_rejected`` for a value that
        a custom matcher rejected). For a resolved row the first
        candidate is the current match and ``match_tier`` is its tier. Copy
        ``cand_1_id`` to ``chosen`` to accept it. ``match_tier`` is empty for
        other rows.

        Parameters
        ----------
        path:
            Destination file path; created / overwritten as UTF-8 text.
        top_n:
            Number of candidate columns to include.  Defaults to 3.
        min_tier:
            Weakest kind of match that needs no review, as in ``resolve``.
            ``"exact"`` (default) accepts codes and names. ``"acronym"`` adds
            acronym matches and ``"fts"`` adds full-text matches. Spelling
            corrections always need review. ``None`` accepts every resolved row
            except a custom matcher's suggestion, which always needs review.

        Raises
        ------
        ValueError
            When *min_tier* is not a known tier, or when a value to review also
            occurs with a different recorded context or resolution outcome in
            this result. The CSV represents one decision per value. Review the
            conflicting rows separately.
        """
        path = Path(path)

        fieldnames = ["value", "status", "match_tier"]
        for k in range(1, top_n + 1):
            fieldnames += [f"cand_{k}_id", f"cand_{k}_name", f"cand_{k}_conf"]
        fieldnames += ["chosen", "note"]

        pending = self._rows_to_review(weakest_accepted(min_tier))
        rows: list[dict[str, Any]] = []
        for value, r in pending.items():
            tier = winning_match(r).match_tier if r.is_resolved else None
            row: dict[str, Any] = {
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
                    conf = cand.confidence
                    row[f"cand_{k}_conf"] = f"{conf:.4f}" if conf is not None else ""
                else:
                    row[f"cand_{k}_id"] = ""
                    row[f"cand_{k}_name"] = ""
                    row[f"cand_{k}_conf"] = ""
            row["chosen"] = ""
            rejected = ReasonCode.MATCHER_REJECTED
            row["note"] = rejected.value if rejected in r.reasons else ""
            rows.append(row)

        if pending:
            _, conflicts = self._text_outcomes(values=set(pending))
            if conflicts:
                raise ValueError(
                    f"Cannot export review for {min(conflicts)!r}: rows with this "
                    "value have conflicting recorded contexts or resolution outcomes. "
                    "Review the rows separately."
                )

        with path.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(rows)

    def to_crosswalk(
        self,
        review: str | Path | None = None,
        *,
        strict: bool = True,
        min_tier: MinTier | None = "exact",
    ) -> Crosswalk:
        """Merge certain matches with a filled review file into a Crosswalk.

        A resolved row is certain when its match reaches *min_tier* or when a
        crosswalk decided it. Certain rows are stored when the value has one
        outcome and one context. Values that a crosswalk ignored stay ignored.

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
            resolved row except a custom matcher's suggestion. Pass the same
            value to ``to_review``.

        Returns
        -------
        Crosswalk
            Ready for use as ``crosswalk=`` in the next ``bulk()`` call.

        Warns
        -----
        UserWarning
            When some values have no entry, with the number of distinct values.

        Raises
        ------
        ValueError
            When *min_tier* is not a known tier, or *review* lacks required
            columns (``value``, ``chosen``), contains conflicting choices for one
            value, or supplies a decision for a value with conflicting contexts,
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
            review_path = Path(review)
            with review_path.open(newline="", encoding="utf-8") as fh:
                reader = csv.DictReader(fh)
                # Validate required columns are present before iterating.
                if reader.fieldnames is None or not {
                    "value",
                    "chosen",
                }.issubset(set(reader.fieldnames)):
                    got = list(reader.fieldnames) if reader.fieldnames else []
                    raise ValueError(
                        f"review CSV must have columns 'value','chosen'; got {got}"
                    )
                for row in reader:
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
                            "this value have conflicting recorded contexts or "
                            "resolution outcomes. Review the rows separately."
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
                    "or have conflicting contexts or outcomes."
                )
            warnings.warn(message, UserWarning, stacklevel=2)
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
            conf = f"{r.confidence:.2f}" if r.confidence is not None else ""
            name = escape((r.entity.canonical_name if r.entity else "") or "")
            pack = escape(r.pack_id or "")
            sv = r.status.value
            row_htmls.append(
                f"<tr>"
                f"<td class='rk-s-{sv}'>{sv}</td>"
                f"<td>{eid}</td>"
                f"<td>{conf}</td>"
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
            "<th>status</th><th>entity_id</th><th>confidence</th>"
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
