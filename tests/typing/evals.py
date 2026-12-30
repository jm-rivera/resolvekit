"""Static assertions exercised by the project's ty check."""

from resolvekit.evals import Dataset
from resolvekit.evals._inputs.resolution import _CaseInput


def check_cases(inferred: list[_CaseInput]) -> None:
    # mypy infers this type for a variable that holds a list of several kinds.
    Dataset(cases=inferred)
