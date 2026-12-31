"""Compare the answers of two versions of ResolveKit on labelled texts.

``uv run python -m scripts.benchmark.compare_matching`` answers the texts in
``fixtures/matching/`` with the working tree and with the commit where the branch left
``origin/main``, or another one given with ``--base``. It prints how many answers of
each set are right, wrong, ambiguous or missing in both versions, and examples of each
kind of change. ``--changes FILE`` writes every changed answer to a CSV file.

The labels follow from how each text was made, as ``fixtures/matching/README.md``
describes. The counts compare versions. They do not measure how often a mistake occurs
in real files.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import subprocess
import sys
import tempfile
import warnings
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator
from pathlib import Path

import numpy as np

from resolvekit import Resolver

_ROOT = Path(__file__).resolve().parents[2]
_FIXTURES = Path(__file__).parent / "fixtures" / "matching"
_CALLS = ("resolve", "snap", "parse")
_SENTENCE = "Officials said that {} was mentioned in the report."
_OUTCOMES = ("right", "part", "ambiguous", "missing", "wrong")
# "part" is the right entity for only some words of the name in a parse() text.
_HEADINGS = ("right", "part", "ambig.", "none", "wrong")
# A resolver is opened for each part, so more parts than this save no time.
_PARTS = 2
_AMBIGUOUS = "ambiguous"
# What parse() may leave out of a mention.
_AROUND_NAME = re.compile(r"^the\s+|['\u2019]s$", re.IGNORECASE)

type Row = dict[str, str]
# The IDs in the answer, and whether they cover the whole text.
type Answer = tuple[list[str], bool]


def load(call: str) -> list[Row]:
    """Read the labelled texts for one call."""
    with (_FIXTURES / f"{call}.csv").open(encoding="utf-8", newline="") as file:
        return list(csv.DictReader(file))


def outcome(expected: str, found: Iterable[str], *, whole: bool = True) -> str:
    """Judge the IDs *found* against a label.

    A label is IDs with ``|`` between them. An ID that ends in ``*`` stands for every ID
    that begins so, and then one match is enough. An empty label means that no entity is
    right.
    """
    ids = set(found)
    if ids == {_AMBIGUOUS}:
        return "ambiguous" if expected else "right"
    ids.discard(_AMBIGUOUS)
    labels = expected.split("|") if expected else []
    if any(not _is_expected(entity_id, labels) for entity_id in ids):
        return "wrong"
    has_choice = any(label.endswith("*") for label in labels)
    if len(ids) < (1 if has_choice else len(labels)):
        return "missing"
    return "right" if whole or not labels else "part"


def _is_expected(entity_id: str, labels: Iterable[str]) -> bool:
    return any(
        entity_id.startswith(label[:-1]) if label.endswith("*") else entity_id == label
        for label in labels
    )


def _resolved(resolver: Resolver, rows: list[Row]) -> Iterator[Answer]:
    countries = np.array([row["country"] or None for row in rows], dtype=object)
    context = {"country": countries}
    for result in resolver.bulk([row["text"] for row in rows], context=context).source:
        found = result.entity_id or (_AMBIGUOUS if result.is_ambiguous else None)
        yield [found] if found else [], True


def _snapped(resolver: Resolver, rows: list[Row]) -> Iterator[Answer]:
    names = (_FIXTURES / "clinics.txt").read_text(encoding="utf-8").splitlines()
    own = Resolver.from_records([{"name": n} for n in names], name="name", cache=False)
    with own:
        listed = set(names)
        for row in rows:
            candidates = row["candidates"].split("|")
            chosen = own if listed.issuperset(candidates) else resolver
            found = chosen.snap(query=row["text"], candidates=candidates)
            yield [found] if found else [], True


def _parsed(resolver: Resolver, rows: list[Row]) -> Iterator[Answer]:
    start = _SENTENCE.index("{}")
    for row in rows:
        name = row["text"]
        entities = [
            entity
            for entity in resolver.parse(_SENTENCE.format(name)).entities
            if start < entity.end and entity.start < start + len(name)
        ]
        inside = {
            at - start for e in entities if e.entity_id for at in range(e.start, e.end)
        }
        for found in _AROUND_NAME.finditer(name):
            inside.update(range(*found.span()))
        is_whole = "|" in row["expected"] or not any(
            char.isalnum() for at, char in enumerate(name) if at not in inside
        )
        yield sorted({e.entity_id or _AMBIGUOUS for e in entities}), is_whole


_ANSWER = {"resolve": _resolved, "snap": _snapped, "parse": _parsed}


def _part(call: str, part: int) -> list[Row]:
    return load(call)[part::_PARTS]


def _write_answers(part: int, output: Path) -> None:
    """Answer one part of every file with the installed version."""
    warnings.simplefilter("ignore")
    with Resolver.auto() as resolver:
        answers = {
            call: list(_ANSWER[call](resolver, _part(call, part))) for call in _CALLS
        }
    output.write_text(json.dumps(answers), encoding="utf-8")


def _start(source: Path, part: int, output: Path) -> subprocess.Popen[bytes]:
    """Start answering one part with the package in *source*."""
    command = [sys.executable, "-m", "scripts.benchmark.compare_matching"]
    return subprocess.Popen(
        [*command, "--answer", str(part), str(output)],
        cwd=_ROOT,
        env={**os.environ, "PYTHONPATH": str(source / "src")},
    )


def _git(*arguments: str) -> str:
    done = subprocess.run(
        ["git", *arguments], cwd=_ROOT, check=True, stdout=subprocess.PIPE, text=True
    )
    return done.stdout.strip()


def _judge(folder: Path, version: str) -> dict[tuple[str, int], tuple[str, str]]:
    """Return the outcome and the IDs of each answer, by call and place in its file."""
    judged = {}
    for part in range(_PARTS):
        answers = json.loads((folder / f"{version}-{part}.json").read_text("utf-8"))
        for call in _CALLS:
            rows = _part(call, part)
            for at, (row, (ids, whole)) in enumerate(
                zip(rows, answers[call], strict=True)
            ):
                verdict = outcome(row["expected"], ids, whole=whole)
                judged[call, part + at * _PARTS] = verdict, "|".join(ids)
    return judged


def _compare(base: str) -> list[Row]:
    """Answer all texts with both versions, and return them with their outcomes."""
    with tempfile.TemporaryDirectory() as temporary:
        folder = Path(temporary)
        tree = folder / "base"
        _git("worktree", "add", "--detach", str(tree), base)
        try:
            running = [
                _start(source, part, folder / f"{version}-{part}.json")
                for version, source in (("before", tree), ("after", _ROOT))
                for part in range(_PARTS)
            ]
            exit_codes = [process.wait() for process in running]
            if any(exit_codes):
                raise SystemExit("One of the versions could not answer the texts.")
        finally:
            _git("worktree", "remove", "--force", str(tree))
        before, after = _judge(folder, "before"), _judge(folder, "after")
    compared = []
    for call in _CALLS:
        for at, row in enumerate(load(call)):
            old, new = before[call, at], after[call, at]
            compared.append(
                {
                    "call": call,
                    "set": row["set"],
                    "text": row["text"],
                    "country": row.get("country", ""),
                    "expected": row["expected"],
                    "before": old[0],
                    "after": new[0],
                    "ids_before": old[1],
                    "ids_after": new[1],
                }
            )
    return compared


def _table(rows: list[Row]) -> str:
    """Return the counts by set. A changed count shows both versions."""
    counts: dict[tuple[str, str], Counter[tuple[str, str]]] = defaultdict(Counter)
    for row in rows:
        for version in ("before", "after"):
            counts[row["call"], row["set"]][version, row[version]] += 1
    lines = [f"{'':8} {'':42} {'texts':>6} " + " ".join(f"{h:>12}" for h in _HEADINGS)]
    for (call, name), count in counts.items():
        cells = [
            str(new) if old == new else f"{old} > {new}"
            for old, new in (
                (count["before", kind], count["after", kind]) for kind in _OUTCOMES
            )
        ]
        size = count.total() // 2
        lines.append(
            f"{call:8} {name:42} {size:6} " + " ".join(f"{cell:>12}" for cell in cells)
        )
    return "\n".join(lines)


def _examples(changed: list[Row], show: int) -> str:
    """Return the number of changes of each kind, with the first few of each set."""
    kinds: dict[tuple[str, str], list[Row]] = defaultdict(list)
    for row in changed:
        kinds[row["before"], row["after"]].append(row)
    lines = []
    for (before, after), rows in sorted(kinds.items()):
        lines.append(f"\n{before} > {after}: {len(rows)}")
        shown: Counter[tuple[str, str]] = Counter()
        for row in rows:
            shown[row["call"], row["set"]] += 1
            if shown[row["call"], row["set"]] <= show:
                where = f" ({row['country']})" if row["country"] else ""
                lines.append(
                    f"  {row['call']}, {row['set']}: {row['text']!r}{where}: "
                    f"{row['ids_before'] or None} > {row['ids_after'] or None}"
                )
    return "\n".join(lines)


def main() -> int:
    """Compare the working tree with an earlier version, and print the differences."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", help="the commit, branch or tag to compare with")
    parser.add_argument("--changes", type=Path, help="write changed answers to a CSV")
    parser.add_argument("--show", type=int, default=3, help="examples for each set")
    parser.add_argument("--answer", nargs=2, help=argparse.SUPPRESS)
    options = parser.parse_args()
    if options.answer:
        _write_answers(int(options.answer[0]), Path(options.answer[1]))
        return 0
    base = options.base or _git("merge-base", "HEAD", "origin/main")
    rows = _compare(base)
    changed = [
        row
        for row in rows
        if (row["before"], row["ids_before"]) != (row["after"], row["ids_after"])
    ]
    print(_table(rows))
    print(f"\n{len(changed)} of {len(rows)} answers changed.")
    if changed:
        print(_examples(changed, options.show))
    if options.changes:
        with options.changes.open("w", encoding="utf-8", newline="") as file:
            writer = csv.DictWriter(file, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(changed)
    return 0


if __name__ == "__main__":
    sys.exit(main())
