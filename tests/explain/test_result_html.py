"""Verify result HTML rendering and delegators for RESOLVED/AMBIGUOUS/NO_MATCH
status, including HTML escaping.
"""

from __future__ import annotations

from resolvekit.core.explain import result_html as rh
from resolvekit.core.model.result import (
    CandidateSummary,
    ReasonCode,
    ResolutionResult,
    ResolutionResultList,
    ResolutionStatus,
)


def _resolved(
    entity_id: str = "country/US",
    score: float = 0.95,
    pack_id: str = "geo",
) -> ResolutionResult:
    return ResolutionResult(
        status=ResolutionStatus.RESOLVED,
        entity_id=entity_id,
        score=score,
        pack_id=pack_id,
        reasons=[ReasonCode.FTS_MATCH],
        query_text="US",
    )


def _ambiguous(candidates: list[CandidateSummary] | None = None) -> ResolutionResult:
    if candidates is None:
        candidates = [
            CandidateSummary(
                entity_id="country/US",
                score=0.85,
                canonical_name="United States",
                entity_type="geo.country",
                pack_id="geo",
            ),
            CandidateSummary(
                entity_id="country/UM",
                score=0.80,
                canonical_name="U.S. Minor Outlying Islands",
                entity_type="geo.country",
                pack_id="geo",
            ),
        ]
    return ResolutionResult(
        status=ResolutionStatus.AMBIGUOUS,
        reasons=[ReasonCode.AMBIGUOUS_LOW_GAP],
        candidates=candidates,
        query_text="US",
    )


def _no_match() -> ResolutionResult:
    return ResolutionResult(
        status=ResolutionStatus.NO_MATCH,
        reasons=[ReasonCode.NO_CANDIDATES],
        query_text="xyzzy",
    )


class TestStatusBadgeHtml:
    def test_resolved_color(self) -> None:
        badge = rh.status_badge_html(ResolutionStatus.RESOLVED)
        assert "#22c55e" in badge
        assert "resolved" in badge

    def test_ambiguous_color(self) -> None:
        badge = rh.status_badge_html(ResolutionStatus.AMBIGUOUS)
        assert "#f59e0b" in badge
        assert "ambiguous" in badge

    def test_no_match_color(self) -> None:
        badge = rh.status_badge_html(ResolutionStatus.NO_MATCH)
        assert "#ef4444" in badge
        assert "no_match" in badge

    def test_error_color(self) -> None:
        badge = rh.status_badge_html(ResolutionStatus.ERROR)
        assert "#ef4444" in badge


class TestResultReprHtmlResolved:
    def test_contains_status_badge(self) -> None:
        html = rh.result_repr_html(_resolved())
        assert "resolved" in html
        assert "#22c55e" in html

    def test_contains_entity_id(self) -> None:
        html = rh.result_repr_html(_resolved(entity_id="country/US"))
        assert "country/US" in html

    def test_contains_score(self) -> None:
        html = rh.result_repr_html(_resolved(score=0.95))
        assert "0.950" in html

    def test_contains_pack_id(self) -> None:
        html = rh.result_repr_html(_resolved(pack_id="geo"))
        assert "geo" in html

    def test_scoped_container_id(self) -> None:
        html = rh.result_repr_html(_resolved())
        assert 'id="rk-result-' in html
        assert "table.rk-result" in html

    def test_html_escaping_in_entity_id(self) -> None:
        result = ResolutionResult(
            status=ResolutionStatus.RESOLVED,
            entity_id="bad<script>id",
            score=0.9,
            reasons=[ReasonCode.FTS_MATCH],
        )
        html = rh.result_repr_html(result)
        assert "<script>" not in html
        assert "&lt;script&gt;" in html


class TestResultReprHtmlAmbiguous:
    def test_names_each_candidate_and_its_id(self) -> None:
        html = rh.result_repr_html(_ambiguous())
        assert "United States" in html
        assert "country/UM" in html

    def test_names_are_escaped(self) -> None:
        cand = CandidateSummary(
            entity_id="country/US",
            score=0.85,
            canonical_name='<script>alert("xss")</script>',
            entity_type="geo.country",
        )
        result = ResolutionResult(
            status=ResolutionStatus.AMBIGUOUS,
            reasons=[ReasonCode.AMBIGUOUS_LOW_GAP],
            candidates=[cand],
            query_text="US",
        )
        html = rh.result_repr_html(result)
        assert "<script>" not in html


class TestResultReprHtmlNoMatch:
    def test_contains_status_badge(self) -> None:
        html = rh.result_repr_html(_no_match())
        assert "no_match" in html
        assert "#ef4444" in html


class TestResultListReprHtml:
    def test_contains_header_row(self) -> None:
        result_list = ResolutionResultList([_resolved(), _no_match()])
        html = rh.result_list_repr_html(result_list)
        assert "<th>status</th>" in html
        assert "<th>entity_id</th>" in html
        assert "<th>score</th>" in html

    def test_contains_resolved_row(self) -> None:
        result_list = ResolutionResultList([_resolved(entity_id="country/US")])
        html = rh.result_list_repr_html(result_list)
        assert "country/US" in html
        assert "resolved" in html

    def test_scoped_container_id(self) -> None:
        result_list = ResolutionResultList([_resolved()])
        html = rh.result_list_repr_html(result_list)
        assert 'id="rk-resultlist-' in html
        assert "table.rk-results" in html

    def test_empty_list(self) -> None:
        result_list = ResolutionResultList([])
        html = rh.result_list_repr_html(result_list)
        assert "<tbody></tbody>" in html or "<tbody>\n</tbody>" in html


class TestDelegation:
    """Verify ResolutionResult delegators call through to result_html functions.

    Container IDs are unique per call, so HTML is compared with the IDs stripped.
    """

    def _strip_ids(self, html: str) -> str:
        import re

        return re.sub(r'(id="|#)(rk-[a-z]+-)\d+', r"\1\2N", html)

    def test_repr_html_delegates(self) -> None:
        result = _resolved()
        # Two calls produce different IDs but identical structure.
        html_method = result._repr_html_()
        html_fn = rh.result_repr_html(result)
        assert self._strip_ids(html_method) == self._strip_ids(html_fn)

    def test_result_list_repr_html_delegates(self) -> None:
        result_list = ResolutionResultList([_resolved()])
        html_method = result_list._repr_html_()
        html_fn = rh.result_list_repr_html(result_list)
        assert self._strip_ids(html_method) == self._strip_ids(html_fn)
