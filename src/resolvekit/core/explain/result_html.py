"""HTML and repr rendering for ResolutionResult and ResolutionResultList.

``model/result.py`` imports this module inside functions, because ``explain``
imports ``model``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from resolvekit.core.model._repr import escape, next_container_id, scoped_table

if TYPE_CHECKING:
    from resolvekit.core.model.result import (
        ResolutionResult,
        ResolutionResultList,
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


def code_system_choices(result: ResolutionResult) -> list[str]:
    """Return the ``from_system=`` that selects each candidate that owns the text."""
    from resolvekit.core.errors import separating_code_systems

    # There is one system for each candidate, or none at all.
    return [
        f"from_system={system!r} selects {candidate.entity_id}"
        for candidate, system in zip(
            result.candidates, separating_code_systems(result.candidates), strict=False
        )
    ]


def result_repr_html(result: ResolutionResult) -> str:
    """Rich HTML rendering for Jupyter notebooks with sklearn-scoped CSS.

    Each call gets a unique container ID (``rk-result-N``) so styles
    from one cell never bleed into another.  All user-supplied strings
    are HTML-escaped before interpolation.
    """
    from resolvekit.core.model.result import ResolutionStatus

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
        names = ", ".join(
            escape(
                f"{c.canonical_name} ({c.entity_id})"
                if c.canonical_name
                else c.entity_id
            )
            for c in result.candidates[:5]
        )
        table_rows.append(
            f"<tr><th>candidates ({len(result.candidates)})</th><td>{names}</td></tr>"
        )
    if result.reasons:
        reasons = ", ".join(r.value for r in result.reasons)
        table_rows.append(f"<tr><th>reasons</th><td>{reasons}</td></tr>")
    if result.status == ResolutionStatus.AMBIGUOUS:
        table_rows.extend(
            f"<tr><th>choice</th><td><code>{escape(choice)}</code></td></tr>"
            for choice in code_system_choices(result)
        )
    rows_html = "\n".join(table_rows)
    return scoped_table(prefix="rk-result", rows_html=rows_html, css_class="rk-result")


def result_list_repr_html(result_list: ResolutionResultList) -> str:
    """Sklearn-scoped HTML rendering for Jupyter notebooks.

    Each call gets a unique container ID (``rk-resultlist-N``) so the
    ``rk-results`` table styles never leak across cells; user-supplied
    strings are HTML-escaped.
    """
    container_id = next_container_id("rk-resultlist")
    scope = f"#{container_id} >"

    rows = []
    for r in result_list:
        entity_id = escape(r.entity_id or "")
        score = f"{r.score:.2f}" if r.score is not None else ""
        canonical = escape((r.entity.canonical_name if r.entity else None) or "")
        pack_id = escape(r.pack_id or "")
        sv = r.status.value
        rows.append(
            f"<tr>"
            f'<td class="rk-status rk-{sv}">{sv}</td>'
            f"<td>{entity_id}</td>"
            f"<td>{score}</td>"
            f"<td>{canonical}</td>"
            f"<td>{pack_id}</td>"
            f"</tr>"
        )
    body = "\n".join(rows)
    rows_html = (
        "<thead><tr><th>status</th><th>entity_id</th><th>score</th>\n"
        f"<th>canonical_name</th><th>pack_id</th></tr></thead>\n"
        f"<tbody>{body}</tbody>"
    )
    extra_style = (
        f"  {scope} table.rk-results th {{\n    border-bottom: 1px solid #ddd;\n  }}"
    )
    return scoped_table(
        prefix="rk-resultlist",
        rows_html=rows_html,
        css_class="rk-results",
        extra_style=extra_style,
        _container_id=container_id,
    )
