"""``ParseResult``, the return type of ``parse()`` and ``parse_bulk()``.

It follows the interface of ``BulkResult``. The caller sorts ``entities`` by
``(row_idx, start)`` before building it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, NamedTuple, overload

from resolvekit._core.model._repr import escape, next_container_id, scoped_table
from resolvekit._core.model.bulk_result import ResolutionSummary
from resolvekit._core.model.result import ReasonCode, ResolutionResult, ResolutionStatus

if TYPE_CHECKING:
    import pandas as pd


class DroppedSpan(NamedTuple):
    """A detected span that was not emitted as an entity.

    Attributes:
        surface: The matched substring of the raw input.
        start: Start offset into the raw input string.
        end: End offset (exclusive) into the raw input string.
        pack_id: Pack that detected the span.
        reason: Gate name, ``"lookup_failed"`` when a timeout or store error
            ended the lookup or came before it, ``"capability_failed"`` when a
            capability failed, or ``"capability_rejected"`` when one said that the text
            names no entity. Gates are ``"short_input"``, ``"sentinel"``,
            ``"word_boundary"``, ``"below_threshold"``, ``"deny_list"``,
            ``"code_case_mismatch"``, ``"continent_excluded"`` and
            ``"spelling_unconfirmed"``. The last one is a correction that does not
            lead to the entity it was found for.
    """

    surface: str
    start: int
    end: int
    pack_id: str
    reason: str


@dataclass(slots=True, frozen=True)
class ParsedEntity:
    """One detected, linked (or NIL) mention with raw-input offsets.

    Attributes:
        surface: The matched substring of the RAW input (``raw[start:end]``).
        start: Start offset into the raw input string.
        end: End offset (exclusive) into the raw input string.
        entity_id: Linked entity id, or None for NIL spans.
        entity_type: Entity type of the link (e.g. ``"geo.country"``), or None.
        pack_id: Pack that produced the link (e.g. ``"geo"``), or None.
        status: RESOLVED / AMBIGUOUS / NO_MATCH (NIL).
        score: The score of an emitted entity; near-miss float
            for NIL spans; None only for a NIL span the engine scored nothing for.
        resolution: Full ResolutionResult (candidates, provenance, ``.explain()``).
        row_idx: Row index for ``parse_bulk`` rows; None for single-text ``parse()``.
        output: Per-entity ``to=`` pivot value; None when no pivot is requested or
            for NIL spans. Populated by the output-pivot step; default None keeps
            the engine (which has no pivot knowledge) able to construct entities.
        is_spelling_correction: True when ``surface`` is a name typed without its
            accents, or a misspelt name found by ``correct_spelling=True``. False
            when ``surface`` is a stored name or code.
    """

    surface: str
    start: int
    end: int
    entity_id: str | None
    entity_type: str | None
    pack_id: str | None
    status: ResolutionStatus
    score: float | None
    resolution: ResolutionResult
    row_idx: int | None = None
    output: str | None = None
    is_spelling_correction: bool = False

    if not TYPE_CHECKING:

        def __getattr__(self, name: str) -> object:
            if name == "confidence":
                raise AttributeError("confidence is now score")
            return object.__getattribute__(self, name)


@dataclass(slots=True, frozen=True)
class ParseResult:
    """Linked mentions from ``parse()`` or ``parse_bulk()``, and the dropped spans.

    Attributes:
        entities: Linked (and, when ``include_nil=True``, NIL) mentions in
            input order.
        dropped_spans: Detected spans that a gate rejected or whose lookup
            failed, for debugging. NIL mentions are in ``entities`` instead.
        timed_out: Whether ``timeout=`` cut the parse short.
    """

    entities: list[ParsedEntity]
    dropped_spans: list[DroppedSpan]
    _pack_failures: tuple[tuple[str, tuple[ReasonCode, ...]], ...] = field(
        default=(), repr=False, compare=False
    )

    @property
    def timed_out(self) -> bool:
        """Whether a time budget cut the parse short.

        Mentions may then be missing. After ``parse_bulk()``, later rows may be
        missing too, and a skipped row looks the same as one without mentions.
        """
        return any(ReasonCode.TIMEOUT in reasons for _, reasons in self._pack_failures)

    def summary(self) -> ResolutionSummary:
        """Return per-status counts for the detected mentions.

        Returns:
            :class:`~resolvekit.types.ResolutionSummary` with
            ``total``, ``resolved``, ``ambiguous``, ``no_match``, ``error`` and
            ``corrected`` counts.  ``error`` is typically 0 for parse results.
            ``blank`` and ``ignored`` are always 0, because a mention has text.
        """
        resolved = ambiguous = no_match = error = corrected = 0
        for e in self.entities:
            match e.status:
                case ResolutionStatus.RESOLVED:
                    resolved += 1
                    corrected += e.is_spelling_correction
                case ResolutionStatus.AMBIGUOUS:
                    ambiguous += 1
                case ResolutionStatus.NO_MATCH:
                    no_match += 1
                case ResolutionStatus.ERROR:
                    error += 1
        return ResolutionSummary(
            total=len(self.entities),
            resolved=resolved,
            ambiguous=ambiguous,
            no_match=no_match,
            error=error,
            corrected=corrected,
        )

    def to_dataframe(self) -> pd.DataFrame:
        """Return entities as a pandas DataFrame (one row per entity).

        Column order: ``[row_idx,] surface, entity_id, entity_type, pack_id,
        status, score, start, end, to, is_spelling_correction``.

        The ``row_idx`` column is included only when an entity has one, as after
        ``parse_bulk()``. The ``to`` column holds :attr:`ParsedEntity.output`.

        Returns:
            ``pandas.DataFrame`` with entities in the order they were stored.

        Raises:
            ImportError: If pandas is not installed.
        """
        try:
            import pandas as pd
        except ImportError as exc:
            raise ImportError(
                "to_dataframe() requires pandas. "
                "Install with: pip install 'resolvekit[pandas]'"
            ) from exc

        include_row_idx = any(e.row_idx is not None for e in self.entities)

        columns = ["row_idx"] if include_row_idx else []
        columns += [
            "surface",
            "entity_id",
            "entity_type",
            "pack_id",
            "status",
            "score",
            "start",
            "end",
            "to",
            "is_spelling_correction",
        ]

        records = []
        for e in self.entities:
            row: dict = {}
            if include_row_idx:
                row["row_idx"] = e.row_idx
            row["surface"] = e.surface
            row["entity_id"] = e.entity_id
            row["entity_type"] = e.entity_type
            row["pack_id"] = e.pack_id
            row["status"] = e.status.value
            row["score"] = e.score
            row["start"] = e.start
            row["end"] = e.end
            row["to"] = e.output
            row["is_spelling_correction"] = e.is_spelling_correction
            records.append(row)

        if not records:
            return pd.DataFrame(columns=columns)

        return pd.DataFrame(records)

    def __iter__(self):  # type: ignore[return]
        return iter(self.entities)

    def __len__(self) -> int:
        return len(self.entities)

    @overload
    def __getitem__(self, key: int) -> ParsedEntity: ...
    @overload
    def __getitem__(self, key: slice) -> list[ParsedEntity]: ...
    def __getitem__(self, key: int | slice) -> ParsedEntity | list[ParsedEntity]:
        return self.entities[key]

    def __repr__(self) -> str:
        s = self.summary()
        timed_out = ", timed_out=True" if self.timed_out else ""
        return (
            f"ParseResult(entities={s.total}, resolved={s.resolved}, "
            f"no_match={s.no_match}, dropped={len(self.dropped_spans)}{timed_out})"
        )

    def _repr_html_(self) -> str:
        """Jupyter HTML: a summary line and a span table, styled for this cell."""
        container_id = next_container_id("rk-parse")
        scope = f"#{container_id} >"

        s = self.summary()

        summary_html = (
            f"<p><b>ParseResult</b> — "
            f"total: {s.total} | "
            f"resolved: {s.resolved} | "
            f"no_match: {s.no_match} | "
            f"ambiguous: {s.ambiguous} | "
            f"dropped: {len(self.dropped_spans)}"
            f"{' | timed out' if self.timed_out else ''}"
            f"</p>"
        )

        display_entities = self.entities[:10]
        row_htmls: list[str] = []
        for e in display_entities:
            surf = escape(e.surface)
            eid = escape(e.entity_id or "")
            etype = escape(e.entity_type or "")
            score = f"{e.score:.2f}" if e.score is not None else ""
            pack = escape(e.pack_id or "")
            sv = e.status.value
            span = f"{e.start}:{e.end}"
            row_htmls.append(
                f"<tr>"
                f"<td>{surf}</td>"
                f"<td>{span}</td>"
                f"<td class='rk-s-{sv}'>{sv}</td>"
                f"<td>{eid}</td>"
                f"<td>{etype}</td>"
                f"<td>{score}</td>"
                f"<td>{pack}</td>"
                f"</tr>"
            )
        if len(self.entities) > 10:
            row_htmls.append(
                f"<tr><td colspan='7'>… {len(self.entities) - 10} more rows</td></tr>"
            )

        rows_html = (
            "<thead><tr>"
            "<th>surface</th><th>span</th><th>status</th>"
            "<th>entity_id</th><th>entity_type</th><th>score</th><th>pack_id</th>"
            f"</tr></thead><tbody>{''.join(row_htmls)}</tbody>"
        )

        extra_style = (
            f"  {scope} table.rk-parse th {{\n"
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
            prefix="rk-parse",
            rows_html=rows_html,
            css_class="rk-parse",
            extra_style=extra_style,
            _container_id=container_id,
        )

        hint_html = ""
        gated = [d for d in self.dropped_spans if d.reason != "lookup_failed"]
        if gated:
            n = len(gated)
            if any(d.reason == "below_threshold" for d in gated):
                hint_msg = (
                    f"{n} span(s) were dropped by precision gates. "
                    f"Pass <code>include_nil=True</code> to surface NIL entities in results."
                )
            else:
                hint_msg = (
                    f"{n} span(s) rejected by precision gates "
                    f"(sentinel / short-input) — not recoverable with include_nil=True."
                )
            hint_html = (
                f"<div style='margin-top:8px;padding:6px 10px;"
                f"background:#fffbeb;border-left:3px solid #f59e0b;font-size:0.9em;'>"
                f"<b>Tip:</b> {hint_msg}"
                f"</div>"
            )

        return f"{summary_html}\n{table_block}\n{hint_html}"
