"""List the surnames and companies that resolve() must not take for a misspelling.

``_core/matching/data/known_names.bin`` has the keys of words that name a person or a
company, as sorted 32-bit numbers: the surnames that at least ``MIN_PEOPLE`` people had
in the US census of 2010, and the first word of the companies in Wikidata that at least
``MIN_ARTICLES`` Wikipedias have an article on. "Nestlé" is then no slip for "Neste".
Only words that are two slips or fewer from a word of the bundled names are kept, and no
form of the name of a country, such as "Serbian".

``uv run python -m scripts.data_maintenance.build_known_names`` reads the census file
and ``snapshots/wikidata_companies.txt.gz``. ``--refresh`` reads Wikidata again first.
Then run ``scripts.benchmark.compare_matching``.
"""

from __future__ import annotations

import argparse
import csv
import gzip
import io
import sys
import urllib.parse
import urllib.request
from array import array
from collections.abc import Iterable, Iterator
from pathlib import Path

import pooch
from rapidfuzz.distance import OSA

from resolvekit import default
from resolvekit._core.engine.name_index import segments_of
from resolvekit._core.matching.catalogue import Catalogue
from resolvekit._core.matching.words import key_of, split_words

_REPO_ROOT = Path(__file__).parents[2]
OUTPUT = _REPO_ROOT / "src/resolvekit/_core/matching/data/known_names.bin"
COMPANIES = Path(__file__).parent / "snapshots" / "wikidata_companies.txt.gz"
# A copy of the census file, whose own host is not reachable from every machine.
SURNAMES_URL = (
    "https://raw.githubusercontent.com/fivethirtyeight/data/"
    "4c1ff5e3aef1816ae04af63218015066e186c147/most-common-name/surnames.csv"
)
_SURNAMES_SHA256 = "1498e6a40db61e5edcbd93d9dded9e5249e1a2e9db7571ecc8468c6d6e6acdf7"

# "Demark" is the surname of 538 people, and sooner Denmark.
MIN_PEOPLE = 1000
MIN_ARTICLES = 5
MIN_LETTERS = 4
# Kinds of company in Wikidata: business, company, public company, enterprise, brand,
# retail chain, car maker and software company.
_KINDS = "Q4830453 Q783794 Q891723 Q6881511 Q431289 Q507619 Q786820 Q167270".split()  # noqa: SIM905 - easier to read


def surnames() -> Iterator[str]:
    path = pooch.retrieve(SURNAMES_URL, known_hash=_SURNAMES_SHA256)
    with open(path, encoding="utf-8", newline="") as file:
        for row in csv.DictReader(file):
            if row["name"] != "ALL OTHER NAMES" and int(row["count"]) >= MIN_PEOPLE:
                yield row["name"]


def fetch_companies() -> list[str]:
    found: set[str] = set()
    for kind in _KINDS:
        query = (
            f"SELECT ?l WHERE {{ ?c wdt:P31 wd:{kind}; wikibase:sitelinks ?n; "
            f"rdfs:label ?l. FILTER(?n >= {MIN_ARTICLES}) FILTER(lang(?l) = 'en') }}"
        )
        request = urllib.request.Request(
            f"https://query.wikidata.org/sparql?{urllib.parse.urlencode({'query': query})}",
            headers={"Accept": "text/csv", "User-Agent": "resolvekit-build/1.0"},
        )
        with urllib.request.urlopen(request, timeout=90) as response:
            rows = csv.DictReader(io.StringIO(response.read().decode()))
            found |= {row["l"] for row in rows}
    return sorted(found)


def words_of(people: Iterable[str], companies: Iterable[str]) -> set[str]:
    """Return the words that name somebody, or a company."""
    words = {word for name in people for word in split_words(name)}
    for name in companies:
        words.update([w for w in split_words(name) if len(w) >= MIN_LETTERS][:1])
    return {word for word in words if len(word) >= MIN_LETTERS and word.isalpha()}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--refresh", action="store_true")
    if parser.parse_args().refresh:
        lines = "\n".join(fetch_companies()).encode()
        COMPANIES.write_bytes(gzip.compress(lines, mtime=0))
    companies = gzip.decompress(COMPANIES.read_bytes()).decode().split("\n")
    runner = default()._runner
    catalogue = Catalogue(
        [
            (pack, segment)
            for pack in runner.available_packs
            for segment in segments_of(runner.store_for_domain(pack))
        ]
    )
    countries = {
        words[0]
        for name, entity_id, *_ in runner.store_for_domain("geo").iter_names()
        if entity_id.startswith("country/") and len(words := split_words(name)) == 1
    }
    kept = {
        word
        for word in words_of(surnames(), companies)
        # "Serbian" is a form of "Serbia".
        if not (word.endswith("n") and word[:-1] in countries)
        and any(
            0 < OSA.distance(word, near) <= 2 for near in catalogue.near_words(word)
        )
    }
    keys = array("I", sorted({key_of("word", word) >> 32 for word in kept}))
    if sys.byteorder != "little":
        keys.byteswap()
    OUTPUT.write_bytes(keys.tobytes())
    print(f"{len(kept)} words, {OUTPUT.stat().st_size} bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
