"""HTML and repr rendering for ResolutionResult.

``model/result.py`` imports this module inside functions, because ``explain``
imports ``model``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from resolvekit._core.model._repr import escape, scoped_table

if TYPE_CHECKING:
    from resolvekit._core.model.result import (
        ResolutionResult,
        ResolutionStatus,
    )

_STATUS_COLORS: dict[str, str] = {
    "resolved": "#22c55e",
    "ambiguous": "#f59e0b",
    "no_match": "#ef4444",
    "error": "#ef4444",
}


def status_badge_html(status: ResolutionStatus) -> str:
    """Render a coloured status badge as an HTML span."""
    color = _STATUS_COLORS.get(status.value, "#6b7280")
    return (
        f'<span style="background:{color};color:white;padding:2px 8px;'
        f'border-radius:4px;font-size:0.85em">{status.value}</span>'
    )


def result_repr_html(result: ResolutionResult) -> str:
    """Rich HTML rendering for Jupyter notebooks with sklearn-scoped CSS.

    Each call gets a unique container ID (``rk-result-N``) so styles
    from one cell never bleed into another.  All user-supplied strings
    are HTML-escaped before interpolation.
    """
    from resolvekit._core.model.result import NEXT_STEP, ResolutionStatus

    badge = status_badge_html(result.status)
    table_rows: list[str] = [f"<tr><th>status</th><td>{badge}</td></tr>"]
    if result.entity_id:
        table_rows.append(
            f"<tr><th>entity</th><td><code>{escape(result.entity_id)}</code></td></tr>"
        )
    if result.score is not None:
        table_rows.append(f"<tr><th>score</th><td>{result.score:.3f}</td></tr>")
    if result.pack_id:
        table_rows.append(f"<tr><th>pack</th><td>{escape(result.pack_id)}</td></tr>")
    if result.candidates:
        names = "<br>".join(escape(line) for line in result._candidate_lines())
        table_rows.append(
            f"<tr><th>candidates ({len(result.candidates)})</th><td>{names}</td></tr>"
        )
    if result.reasons:
        reasons = ", ".join(r.value for r in result.reasons)
        table_rows.append(f"<tr><th>reasons</th><td>{reasons}</td></tr>")
    if result.status == ResolutionStatus.AMBIGUOUS and result.candidates:
        table_rows.append(f"<tr><th>next</th><td>{escape(NEXT_STEP)}</td></tr>")
    rows_html = "\n".join(table_rows)
    return scoped_table(prefix="rk-result", rows_html=rows_html, css_class="rk-result")
