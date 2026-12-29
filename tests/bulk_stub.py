"""One row-level backend for tests of bulk presentation and review."""

from functools import partial
from unittest.mock import MagicMock

from resolvekit import Resolver
from resolvekit.core.model.result import ReasonCode, ResolutionResult, ResolutionStatus


def mock_resolver(
    results_by_text: dict[str, ResolutionResult],
    entities_by_id: dict[str, object] | None = None,
) -> MagicMock:
    def decide(text: str, **_options: object) -> ResolutionResult:
        if text in results_by_text:
            return results_by_text[text]
        return ResolutionResult(
            status=ResolutionStatus.NO_MATCH,
            reasons=(ReasonCode.NO_CANDIDATES,),
            query_text=text,
        )

    resolver = MagicMock()
    resolver._lookup_timeout.return_value = None
    resolver._validate_lookup_options.return_value = None
    resolver._declared_names = frozenset({"iso3"})
    resolver._output_target = partial(Resolver._output_target, resolver)
    resolver._runner.available_packs = frozenset({"geo"})
    resolver._runner.get_entity.side_effect = (entities_by_id or {}).get
    resolver._resolve_inner.side_effect = decide
    resolver._hydrate = partial(Resolver._hydrate, resolver)
    return resolver
