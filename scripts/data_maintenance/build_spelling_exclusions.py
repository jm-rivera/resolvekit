"""Build the lists of ordinary words that parse() checks names against.

The file it writes holds three lists. ``terms`` are the ordinary words and phrases
that ``parse(correct_spelling=True)`` would correct to a country name.
``unaccented`` are the ordinary words that equal a stored name without its
accents, such as "suede" (Suède) and "very" (Véry). Both come from two
multilingual sources:

- Wikidata lexemes, CC0 1.0, https://www.wikidata.org/wiki/Wikidata:Lexicographical_data
- Tatoeba sentences, CC BY 2.0 FR, https://tatoeba.org/en/downloads

Every form of a lexeme that is not a proper noun goes into ``terms``. Proper nouns
and texts found only in Tatoeba can also be misspelt, inflected or foreign names of
the country, which are corrected rightly. They go in when a reviewer lists them in
``snapshots/spelling_exclusions_review.json``.

``name_words`` holds the stored one-word names of bundled organizations that are
also ordinary words, such as "ECHO". parse() links them only in their stored
capitals. A word counts when Wikidata has it in lower case as a form of an English
lexeme that is not a proper noun, or when the review file lists it. A name that only
bodies or groups of countries in the geo packs hold, such as "NAFTA", counts when the
review file lists it. Each word lists the entities that hold the name, so a name from
other data is not affected.

The bundled packs have few names that lose their accents, most of them country
names, so ``unaccented`` takes only the reviewed ones. The optional packs have tens
of thousands. For them a word also goes in when it is a form of a lexeme that is
not a proper noun and Tatoeba has it in lower case, which leaves out words that
people meet mostly as a place, such as "Cordoba".

To refresh, download ``LEXEMES_URL`` and ``TATOEBA_URL`` and
every optional module, set the paths and ``retrieved`` in ``__main__``, and run
``uv run python -m scripts.data_maintenance.build_spelling_exclusions``. It takes
about half an hour. The candidates file lists every text with its counts and the
decision taken. Read the ``undecided`` ones, add those that mean something else to
the review file and run again.

When only organization names have changed, set ``country_terms=False``. That needs
``LEXEMES_URL`` alone, takes a few minutes and leaves ``terms`` as it is. After a change
to ``name_words`` in the review file alone, also set ``lexemes=None``. That needs no
download, and keeps the words that the lexemes gave before.
"""

from __future__ import annotations

import bz2
import hashlib
import io
import json
import multiprocessing
import re
import sys
import tarfile
import threading
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from itertools import batched
from pathlib import Path
from typing import Any, Literal

from resolvekit import Resolver
from resolvekit._core.parse.automaton import unaccented_spelling
from resolvekit._core.parse.spelling import SpellingIndex
from resolvekit._packs._places import GROUP_TYPES
from resolvekit._packs.geo.pack import GEO_NORMALIZATION_PROFILE, GeoPack

_REPO_ROOT = Path(__file__).parents[2]
_MANIFEST = _REPO_ROOT / "src/resolvekit/_data/manifest.json"
_BATCH = 20_000
_PROPER_NOUN = "Q147276"
_ENGLISH = "Q1860"

TATOEBA_URL = "https://downloads.tatoeba.org/exports/sentences.tar.bz2"
LEXEMES_URL = (
    "https://dumps.wikimedia.org/wikidatawiki/entities/latest-lexemes.json.bz2"
)

_LICENSES = {
    "Tatoeba sentences": {
        "url": TATOEBA_URL,
        "license": "CC BY 2.0 FR",
        "license_url": "https://creativecommons.org/licenses/by/2.0/fr/",
    },
    "Wikidata lexemes": {
        "url": LEXEMES_URL,
        "license": "CC0 1.0",
        "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
    },
}
_NOTE = (
    "Ordinary words that parse() must not take for a name. 'terms' are words and "
    "phrases that correct_spelling=True must not correct to a country name. "
    "'unaccented' are words that equal a stored name without its accents. "
    "'name_words' are organization names that are also ordinary words, with the "
    "entities that hold them, which link only in their stored capitals. Generated "
    "by scripts/data_maintenance/build_spelling_exclusions.py; do not edit by hand. "
    "Texts are stored as normalized by the pack that owns the name."
)

_WORD = re.compile(r"[^\W\d_]+")

# A text found by the spelling index, or a word equal to an unaccented name.
type _Kind = Literal["typo", "unaccented"]
type _Counts = Counter[tuple[_Kind, str, str]]

_index: SpellingIndex | None = None
_unaccented: frozenset[str] = frozenset()


@dataclass(frozen=True, kw_only=True)
class BuildConfig:
    """Inputs and outputs of one build.

    Args:
        tatoeba: The file at ``TATOEBA_URL``.
        lexemes: The file at ``LEXEMES_URL``. None keeps the name words already in
            ``output`` and adds the reviewed ones. It needs ``country_terms=False``.
        retrieved: Date the two files were downloaded.
        min_sentences: Tatoeba sentences needed before a text is worth a review,
            and before a lexeme that equals an unaccented name is excluded.
        processes: Worker processes.
        country_terms: Rebuild ``terms`` and ``unaccented``. False keeps those
            already in ``output`` and does not read ``tatoeba``.
        candidates: Where to write the counts behind each decision.
    """

    tatoeba: Path
    lexemes: Path | None
    retrieved: str
    candidates: Path
    min_sentences: int = 2
    processes: int = 2
    country_terms: bool = True
    review: Path = (
        Path(__file__).parent / "snapshots" / "spelling_exclusions_review.json"
    )
    output: Path = _REPO_ROOT / "src/resolvekit/_data/parse/spelling_exclusions.json"


def country_index() -> SpellingIndex:
    """Build the index parse() uses, with nothing excluded."""
    policy = GeoPack.parse_policy
    with Resolver.from_modules(module_ids=["geo.countries"]) as resolver:
        return SpellingIndex(
            store=resolver._runner.store_for_domain("geo"),
            profile=GEO_NORMALIZATION_PROFILE,
            entity_types=policy.spelling_types,
            exclusions=(),
        )


def unaccented_words(*, distribution: Literal["bundled", "remote"]) -> frozenset[str]:
    """Return the single words that equal an accented name of these modules."""
    modules = json.loads(_MANIFEST.read_text("utf-8"))["modules"]
    chosen = [m["module_id"] for m in modules if m["distribution"] == distribution]
    with Resolver.from_modules(module_ids=chosen, warm=False) as resolver:
        return frozenset(
            spelling
            for pack_id in resolver.domains
            for name, *_ in resolver._runner.store_for_domain(pack_id).iter_names()
            if (spelling := unaccented_spelling(name)) and spelling.isalpha()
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


def lexeme_forms(
    path: Path, *, language: str | None = None
) -> Iterator[tuple[str, bool]]:
    """Yield every form of every lexeme and whether it is a proper noun.

    ``language`` is the Wikidata item of the one language to read.
    """
    with bz2.open(path, "rt", encoding="utf-8") as lines:
        for line in lines:
            record = line.strip().rstrip(",")
            if len(record) < 3:  # the brackets around the JSON array
                continue
            lexeme = json.loads(record)
            if language is not None and lexeme["language"] != language:
                continue
            texts = {lemma["value"] for lemma in (lexeme["lemmas"] or {}).values()}
            for form in lexeme["forms"] or ():
                texts.update(r["value"] for r in form["representations"].values())
            for text in texts:
                yield text, lexeme["lexicalCategory"] == _PROPER_NOUN


def _start_worker(unaccented: frozenset[str]) -> None:
    global _index, _unaccented
    _index = country_index()
    _unaccented = unaccented


def _count_batch(batch: tuple[tuple[str, str], ...]) -> _Counts:
    assert _index is not None
    counts: _Counts = Counter()
    for source, text in batch:
        counts.update(
            ("typo", source, found)
            for found in {c.text_norm for c in _index.candidates(text)}
        )
        if source == "sentence":
            words = {
                (source if word.islower() else "capitalized", word.casefold())
                for word in _WORD.findall(text)
            }
        else:
            words = {(source, text.casefold())}
        counts.update(
            ("unaccented", seen, word) for seen, word in words if word in _unaccented
        )
    return counts


def count_candidates(
    sourced_texts: Iterable[tuple[str, str]],
    *,
    unaccented: frozenset[str],
    processes: int,
) -> _Counts:
    """Count, per source, the texts in which each candidate occurs."""
    total: _Counts = Counter()
    # The pool reads its input eagerly; hold it to a few batches at a time.
    waiting = threading.Semaphore(processes * 4)

    def paced() -> Iterator[tuple[tuple[str, str], ...]]:
        for batch in batched(sourced_texts, _BATCH):
            waiting.acquire()
            yield batch

    with multiprocessing.Pool(processes, _start_worker, (unaccented,)) as pool:
        for found in pool.imap_unordered(_count_batch, paced()):
            waiting.release()
            total.update(found)
    return total


def _sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def reachable(texts: Iterable[str]) -> list[str]:
    """Drop texts holding an exact name, where no correction is attempted."""
    with Resolver.from_modules(module_ids=["geo.countries"]) as resolver:
        return [text for text in texts if not resolver.parse(text).entities]


def _sourced_texts(*, lexemes: Path, tatoeba: Path) -> Iterator[tuple[str, str]]:
    for text, proper in lexeme_forms(lexemes):
        yield ("name" if proper else "word"), text
    for text in tatoeba_sentences(tatoeba):
        yield "sentence", text


def organization_names(domain: Literal["geo", "org"]) -> dict[str, list[str]]:
    """Map each one-word name of a bundled organization to the entities holding it.

    In the domain ``geo``, these are the bodies and groups of countries.
    """
    manifest = json.loads(_MANIFEST.read_text("utf-8"))
    modules = [
        module["module_id"]
        for module in manifest["modules"]
        if module["domain"] == domain and module["distribution"] == "bundled"
    ]
    owners: defaultdict[str, set[str]] = defaultdict(set)
    with Resolver.from_modules(module_ids=modules) as resolver:
        for name, entity_id, *_ in resolver._runner.store_for_domain(domain).iter_names(
            entity_type_prefixes=GROUP_TYPES if domain == "geo" else None
        ):
            if name.isalpha():
                owners[name].add(entity_id)
    return {name: sorted(ids) for name, ids in sorted(owners.items())}


def name_words(
    config: BuildConfig, *, current: dict[str, Any]
) -> tuple[dict[str, object], list[str]]:
    """Pick the organization names that are ordinary words, and the stale reviews.

    ``current`` is the list that ``output`` holds.
    """
    names, bodies = organization_names("org"), organization_names("geo")
    reviewed = set(json.loads(config.review.read_text("utf-8"))["name_words"])
    if config.lexemes is None:
        source, words = current["source"], names.keys() & current["words"].keys()
    else:
        source = _source("Wikidata lexemes", config.lexemes, config)
        words = {
            form
            for form, proper in lexeme_forms(config.lexemes, language=_ENGLISH)
            if not proper and form in names
        }
    owners = {
        word: {*names.get(word, ()), *bodies.get(word, ())}
        for word in sorted(words | reviewed)
    }
    payload = {
        "source": source,
        "words": {word: sorted(ids) for word, ids in owners.items() if ids},
    }
    return payload, sorted(word for word in reviewed if not owners[word])


def _decide(
    counts: _Counts,
    kind: _Kind,
    *,
    automatic: Callable[[str], bool],
    reviewed: Iterable[str],
    min_sentences: int,
) -> tuple[list[str], list[str]]:
    """Return the excluded texts of one kind and a table row for each candidate."""
    reviewed = set(reviewed)
    excluded, rows = [], []
    seen = {text for found, _, text in counts if found == kind}
    for text in sorted(seen | reviewed):
        words, names, sentences, capitalized = (
            counts[kind, source, text]
            for source in ("word", "name", "sentence", "capitalized")
        )
        if text in reviewed or automatic(text):
            decision = "excluded"
            excluded.append(text)
        elif names or sentences + capitalized >= min_sentences:
            decision = "undecided"
        else:
            decision = "rare"
        rows.append(
            f"{kind}\t{text}\t{words}\t{names}\t{sentences}\t{capitalized}\t{decision}\n"
        )
    return excluded, rows


def main(*, config: BuildConfig) -> int:
    """Write the word lists, and the candidates behind the country terms.

    Returns:
        0 on success, 1 when a reviewed text is no longer a candidate.
    """
    shipped = json.loads(config.output.read_text("utf-8"))
    current = shipped["name_words"]
    payload, stale = _payload(config) if config.country_terms else (shipped, [])
    payload["note"] = _NOTE
    payload["name_words"], stale_names = name_words(config, current=current)
    stale += stale_names
    config.output.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(
        f"{len(payload['terms'])} terms, {len(payload['unaccented'])} unaccented words "
        f"and {len(payload['name_words']['words'])} name words written to {config.output}"
    )
    if stale:
        print(f"reviewed but no longer a candidate, remove: {stale}", file=sys.stderr)
        return 1
    return 0


def _source(name: str, path: Path, config: BuildConfig) -> dict[str, str]:
    return {
        "name": name,
        **_LICENSES[name],
        "retrieved": config.retrieved,
        "sha256": _sha256(path),
    }


def _payload(config: BuildConfig) -> tuple[dict[str, Any], list[str]]:
    """Return ``terms`` and ``unaccented`` with their sources, and stale reviews."""
    if config.lexemes is None:
        raise ValueError("country_terms needs the lexemes")
    bundled = unaccented_words(distribution="bundled")
    optional = unaccented_words(distribution="remote") - bundled
    counts = count_candidates(
        _sourced_texts(lexemes=config.lexemes, tatoeba=config.tatoeba),
        unaccented=bundled | optional,
        processes=config.processes,
    )
    review = json.loads(config.review.read_text("utf-8"))
    excluded, rows = _decide(
        counts,
        "typo",
        automatic=lambda text: counts["typo", "word", text] > 0,
        # A text that left the reach of every name is reported below.
        reviewed=set(review["other_meanings"])
        & {text for kind, _, text in counts if kind == "typo"},
        min_sentences=config.min_sentences,
    )
    unaccented, more_rows = _decide(
        counts,
        "unaccented",
        automatic=lambda text: (
            text in optional
            and counts["unaccented", "word", text] > 0
            and counts["unaccented", "sentence", text] >= config.min_sentences
        ),
        reviewed=(bundled | optional).intersection(review["unaccented"]),
        min_sentences=config.min_sentences,
    )
    header = "kind\ttext\twords\tnames\tsentences\tcapitalized\tdecision\n"
    config.candidates.write_text("".join([header, *rows, *more_rows]), "utf-8")
    terms = reachable(excluded)
    payload = {
        "version": "1.2",
        "note": _NOTE,
        "sources": [
            _source("Tatoeba sentences", config.tatoeba, config),
            _source("Wikidata lexemes", config.lexemes, config),
        ],
        "terms": terms,
        "unaccented": unaccented,
    }
    stale = sorted(
        set(review["other_meanings"]).difference(terms)
        | set(review["unaccented"]).difference(unaccented)
    )
    return payload, stale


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
                retrieved="2026-12-23",
                candidates=downloads / "spelling_candidates.tsv",
            )
        )
    )
