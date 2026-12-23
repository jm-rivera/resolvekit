"""Unmatched queries share one internal result, which must never reach a caller."""

from resolvekit import Resolver
from resolvekit.core.engine import runner
from resolvekit.core.model import ReasonCode, ResolutionResult, ResolutionStatus

_SHARED = (runner._NO_CANDIDATES_RESULT, runner._FILTERED_RESULT)


def test_no_match_results_are_independent() -> None:
    before = [(r.model_dump(), dict(r.__pydantic_private__ or {})) for r in _SHARED]
    with Resolver.from_records(
        [{"key": "A17", "name": "Aster Marine"}],
        id="key",
        name="name",
        namespace="company",
        warm=False,
    ) as resolver:
        first = resolver.resolve("qqzzxxvv", as_result=True)
        assert first.status is ResolutionStatus.NO_MATCH
        assert first.reasons == (ReasonCode.NO_CANDIDATES,)
        first._pack_failures = (("custom", (ReasonCode.STORE_ERROR,)),)
        first.__dict__["reasons"] = ()

        for query in ("qqzzxxvv", "xxvvqqzz"):
            later = resolver.resolve(query, as_result=True)
            assert isinstance(later, ResolutionResult)
            assert later.reasons == (ReasonCode.NO_CANDIDATES,)
            assert later._pack_failures == ()
            assert later.query_text == query
    after = [(r.model_dump(), dict(r.__pydantic_private__ or {})) for r in _SHARED]
    assert after == before
