"""Command line entry points for the Python evaluation contract."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from pydantic import ValidationError

from resolvekit import Resolver, ResolverSpec
from resolvekit._core.api._spec_inputs import validate_input_bindings
from resolvekit._core.errors_base import CapabilityBindingError
from resolvekit._core.util.saved_format import UNSUPPORTED_VERSION
from resolvekit.evals._dataset import Dataset
from resolvekit.evals._results.comparison import Comparison
from resolvekit.evals._results.report import (
    IncompleteEvidenceError,
    QualityError,
    Report,
)


def _report(path: Path) -> Report:
    return Report.model_validate_json(path.read_bytes())


def _named_path(value: str) -> tuple[str, Path]:
    name, separator, path = value.partition("=")
    if not (name.strip() and separator and path):
        raise argparse.ArgumentTypeError(f"expected name=path, got {value!r}")
    if not Path(path).is_file():
        raise argparse.ArgumentTypeError(f"{path!r} is not a file")
    return name, Path(path)


class _InputError(ValueError):
    """The command line does not supply what the recipe or bundle needs."""


def _resolver(args: argparse.Namespace) -> Resolver:
    try:
        return _open(args)
    except CapabilityBindingError as exc:
        raise _InputError(
            f"{exc}. The command line cannot supply the class of a capability. Open "
            "the resolver in Python with capability_types=[...] and call "
            "Dataset.evaluate()."
        ) from exc


def _version_error(exc: Exception) -> str | None:
    """Return the message about an unsupported file version, which quotes no input."""
    if not isinstance(exc, ValidationError):
        return None
    return next(
        (e["msg"] for e in exc.errors() if e["type"] == UNSUPPORTED_VERSION), None
    )


def _open(args: argparse.Namespace) -> Resolver:
    if args.spec is not None:
        spec = ResolverSpec.model_validate_json(args.spec.read_bytes())
        inputs = dict(args.input)
        try:
            validate_input_bindings(spec, inputs)
        except ValueError as exc:
            raise _InputError(str(exc)) from exc
        return Resolver.from_spec(spec, inputs=inputs)
    return Resolver.from_bundle(args.bundle)


def _require_evidence(report: Report) -> None:
    if blockers := report._blockers():
        raise IncompleteEvidenceError("\n".join(blockers))


def _run(args: argparse.Namespace) -> None:
    dataset = Dataset.from_json(args.dataset.read_bytes())
    with _resolver(args) as resolver:
        report = dataset.evaluate(resolver)
    print(report.to_json())
    if args.output is not None:
        # Keep existing evidence files intact, including a shipped baseline.
        with args.output.open("x", encoding="utf-8") as stream:
            stream.write(report.to_json(full=True))
            stream.write("\n")
    _require_evidence(report)


def _compare(args: argparse.Namespace) -> None:
    comparison = Comparison.from_reports(
        baseline=_report(args.baseline), candidate=_report(args.candidate)
    )
    print(comparison.to_json())
    comparison.assert_no_regressions()


def _check(args: argparse.Namespace) -> None:
    report = _report(args.report)
    report.assert_passed()
    print(report.to_json())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m resolvekit.evals")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="evaluate an opened resolver")
    run.add_argument("dataset", type=Path)
    selector = run.add_mutually_exclusive_group(required=True)
    selector.add_argument(
        "--bundle", type=Path, help="directory containing a resolver bundle"
    )
    selector.add_argument(
        "--spec", type=Path, help="JSON file describing a ResolverSpec"
    )
    run.add_argument(
        "--input",
        type=_named_path,
        action="append",
        default=[],
        metavar="NAME=PATH",
        help="CSV, JSON or JSONL table for a named input of --spec; repeatable",
    )
    run.add_argument("--output", type=Path, help="new file for full local row evidence")
    run.set_defaults(execute=_run)

    compare = commands.add_parser(
        "compare", help="require that no case got worse than in a baseline"
    )
    compare.add_argument("baseline", type=Path)
    compare.add_argument("candidate", type=Path)
    compare.set_defaults(execute=_compare)

    check = commands.add_parser(
        "check", help="require that every case of a report passes"
    )
    check.add_argument("report", type=Path)
    check.add_argument("--baseline", help=argparse.SUPPRESS)
    check.set_defaults(execute=_check)

    args = parser.parse_args(argv)
    if args.command == "check" and args.baseline is not None:
        check.error(
            "--baseline was removed. Use 'compare BASELINE CANDIDATE', which fails if "
            "a case got worse and allows those that failed before"
        )
    if args.command == "run" and args.input:
        if args.spec is None:
            run.error("--input requires --spec")
        names = [name for name, _ in args.input]
        if len(set(names)) != len(names):
            run.error("--input names must be distinct")
    try:
        args.execute(args)
    except QualityError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except Exception as exc:
        check_errors = args.command in {"check", "compare"}
        # Details of valid-but-insufficient evidence identify the blocking rows.
        # Avoid echoing raw JSON validation inputs or arbitrary exception payloads.
        detail = (
            str(exc)
            if isinstance(exc, IncompleteEvidenceError | _InputError)
            else _version_error(exc)
            or (
                "full report evidence could not be loaded"
                if check_errors
                else "dataset or resolver could not be loaded"
            )
        )
        print(f"{type(exc).__name__}: {detail}", file=sys.stderr)
        return 2
    return 0
