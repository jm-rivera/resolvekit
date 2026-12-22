"""Build the words that parse(correct_spelling=True) must leave alone.

Runs the country spelling index over two multilingual sources and collects the
ordinary words and phrases it would have corrected to a country name:

- Wikidata lexemes, CC0 1.0, https://www.wikidata.org/wiki/Wikidata:Lexicographical_data
- Tatoeba sentences, CC BY 2.0 FR, https://tatoeba.org/en/downloads

Every form of a lexeme that is not a proper noun goes in. Proper nouns and texts
found only in Tatoeba can also be misspelt, inflected or foreign names of the
country, which are corrected rightly. They go in when a reviewer lists them in
``snapshots/spelling_exclusions_review.json``.

To refresh, download ``LEXEMES_URL`` and ``TATOEBA_URL``, set their paths and
``retrieved`` in ``__main__``, and run
``uv run python -m scripts.data_maintenance.build_spelling_exclusions``. It takes
about half an hour. The candidates file lists every text with its counts and the
decision taken. Read the ``undecided`` ones, add those that mean something else to
the review file and run again.
"""

from __future__ import annotations

import bz2
import hashlib
import io
import json
import multiprocessing
import sys
import tarfile
import threading
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from itertools import batched
from pathlib import Path

from resolvekit.core.parse.spelling import SpellingIndex
from resolvekit.packs.geo.pack import GEO_NORMALIZATION_PROFILE, GeoPack

_REPO_ROOT = Path(__file__).parents[2]
_BATCH = 20_000
_PROPER_NOUN = "Q147276"

TATOEBA_URL = "https://downloads.tatoeba.org/exports/sentences.tar.bz2"
LEXEMES_URL = (
    "https://dumps.wikimedia.org/wikidatawiki/entities/latest-lexemes.json.bz2"
)

_index: SpellingIndex | None = None


@dataclass(frozen=True, kw_only=True)
class BuildConfig:
    """Inputs and outputs of one build.

    Args:
        tatoeba: The file at ``TATOEBA_URL``.
        lexemes: The file at ``LEXEMES_URL``.
        retrieved: Date the two files were downloaded.
        min_sentences: Tatoeba sentences needed before a text is worth a review.
        processes: Worker processes.
        candidates: Where to write the counts behind each decision.
    """

    tatoeba: Path
    lexemes: Path
    retrieved: str
    candidates: Path
    min_sentences: int = 2
    processes: int = 2
    review: Path = (
        Path(__file__).parent / "snapshots" / "spelling_exclusions_review.json"
    )
    output: Path = _REPO_ROOT / "src/resolvekit/_data/parse/spelling_exclusions.json"


def country_index() -> SpellingIndex:
    """Build the index parse() uses, with nothing excluded."""
    from resolvekit import Resolver

    policy = GeoPack.parse_policy
    with Resolver.from_modules(module_ids=["geo.countries"]) as resolver:
        return SpellingIndex(
            store=resolver.store_for("geo"),
            profile=GEO_NORMALIZATION_PROFILE,
            entity_types=policy.spelling_types,
            exclusions=(),
        )


def tatoeba_sentences(path: Path) -> Iterator[str]:
    """Yield the text of every sentence in the export."""
    with tarfile.open(path, "r:bz2") as archive:
        for member in archive:
            stream = archive.extractfile(member)
            if stream is None or not member.name.endswith("sentences.csv"):
                continue
            for line in io.TextIOWrapper(stream, encoding="utf-8", newline="\n"):
                yield line.rstrip("\n").split("\t", 2)[2]


def lexeme_forms(path: Path) -> Iterator[tuple[str, bool]]:
    """Yield every form of every lexeme and whether it is a proper noun."""
    with bz2.open(path, "rt", encoding="utf-8") as lines:
        for line in lines:
            record = line.strip().rstrip(",")
            if len(record) < 3:  # the brackets around the JSON array
                continue
            lexeme = json.loads(record)
            texts = {lemma["value"] for lemma in (lexeme["lemmas"] or {}).values()}
            for form in lexeme["forms"] or ():
                texts.update(r["value"] for r in form["representations"].values())
            for text in texts:
                yield text, lexeme["lexicalCategory"] == _PROPER_NOUN


def _start_worker() -> None:
    global _index
    _index = country_index()


def _count_batch(batch: tuple[tuple[str, str], ...]) -> Counter[tuple[str, str]]:
    assert _index is not None
    return Counter(
        (source, found)
        for source, text in batch
        for found in {c.text_norm for c in _index.candidates(text)}
    )


def count_candidates(
    sourced_texts: Iterable[tuple[str, str]], *, processes: int
) -> Counter[tuple[str, str]]:
    """Count, per source, the texts in which each correctable text occurs."""
    total: Counter[tuple[str, str]] = Counter()
    # The pool reads its input eagerly; hold it to a few batches at a time.
    waiting = threading.Semaphore(processes * 4)

    def paced() -> Iterator[tuple[tuple[str, str], ...]]:
        for batch in batched(sourced_texts, _BATCH):
            waiting.acquire()
            yield batch

    with multiprocessing.Pool(processes, initializer=_start_worker) as pool:
        for found in pool.imap_unordered(_count_batch, paced()):
            waiting.release()
            total += found
    return total


def _sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def reachable(texts: Iterable[str]) -> list[str]:
    """Drop texts holding an exact name, where no correction is attempted."""
    from resolvekit import Resolver

    with Resolver.from_modules(module_ids=["geo.countries"]) as resolver:
        return [text for text in texts if not resolver.parse(text).entities]


def _sourced_texts(config: BuildConfig) -> Iterator[tuple[str, str]]:
    for text, proper in lexeme_forms(config.lexemes):
        yield ("name" if proper else "word"), text
    for text in tatoeba_sentences(config.tatoeba):
        yield "sentence", text


def main(*, config: BuildConfig) -> int:
    """Write the exclusion file and the candidates behind it.

    Returns:
        0 on success, 1 when a reviewed text is no longer a candidate.
    """
    counts = count_candidates(_sourced_texts(config), processes=config.processes)
    reviewed = set(json.loads(config.review.read_text("utf-8"))["other_meanings"])

    excluded = []
    rows = ["text\twords\tnames\tsentences\tdecision\n"]
    for text in sorted({text for _, text in counts}):
        words, names, sentences = (
            counts[source, text] for source in ("word", "name", "sentence")
        )
        if words or text in reviewed:
            decision = "excluded"
            excluded.append(text)
        elif names or sentences >= config.min_sentences:
            decision = "undecided"
        else:
            decision = "rare"
        rows.append(f"{text}\t{words}\t{names}\t{sentences}\t{decision}\n")
    config.candidates.write_text("".join(rows), encoding="utf-8")
    terms = reachable(excluded)
    payload = {
        "version": "1.0",
        "note": (
            "Ordinary words and phrases that parse(correct_spelling=True) must not "
            "correct to a country name. Generated by "
            "scripts/data_maintenance/build_spelling_exclusions.py; do not edit by "
            "hand. Texts are stored as normalized by the geo pack, so every casing "
            "matches."
        ),
        "sources": [
            {
                "name": "Tatoeba sentences",
                "url": TATOEBA_URL,
                "license": "CC BY 2.0 FR",
                "license_url": "https://creativecommons.org/licenses/by/2.0/fr/",
                "retrieved": config.retrieved,
                "sha256": _sha256(config.tatoeba),
            },
            {
                "name": "Wikidata lexemes",
                "url": LEXEMES_URL,
                "license": "CC0 1.0",
                "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
                "retrieved": config.retrieved,
                "sha256": _sha256(config.lexemes),
            },
        ],
        "terms": terms,
    }
    config.output.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(f"{len(terms)} terms written to {config.output}")
    if stale := sorted(reviewed - set(terms)):
        print(f"reviewed but no longer a candidate, remove: {stale}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    if len(sys.argv) > 1:
        raise SystemExit(
            "build_spelling_exclusions.py takes no CLI arguments. Configure it by "
            "editing BuildConfig(...) in this block."
        )
    downloads = Path("downloads")
    sys.exit(
        main(
            config=BuildConfig(
                tatoeba=downloads / "sentences.tar.bz2",
                lexemes=downloads / "latest-lexemes.json.bz2",
                retrieved="2026-12-22",
                candidates=downloads / "spelling_candidates.tsv",
            )
        )
    )
