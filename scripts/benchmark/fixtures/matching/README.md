# Texts for comparing two versions

`python -m scripts.benchmark.compare_matching` reads these files. The labels follow from how each text was made. They were not read from an answer of ResolveKit, except where the table says so.

| File | Columns |
| --- | --- |
| `resolve.csv` | `set`, `text`, `country` (the context, or empty), `expected` |
| `snap.csv` | `set`, `text`, `candidates` with `\|` between them, `expected` |
| `parse.csv` | `set`, `text`, `expected`. The text stands in a sentence. |
| `clinics.txt` | the invented records behind the sets of `snap.csv` whose candidates are names |

`expected` holds entity IDs with `|` between them. `org/oecd:agency:KEN:*` accepts each agency of Kenya. It is empty if no entity is right.

## Where the texts come from

| Set | Texts | Label |
| --- | --- | --- |
| country official styles | names of countries as publishers write them, written by hand | the country |
| country: one typo, two typos | the short names of countries, changed at random | the country |
| country and its code | the names of ISO 3166 countries with their two-letter, three-letter and Olympic code, in brackets and behind a comma. Codes that two countries have are left out. | the country |
| organization, region: as stored | the canonical names of the bundled organizations and regions. Records can share a name, so some labels cannot be reached. | the record |
| organization, region: one typo, two typos, last word cut, word missing | the names above, changed at random | the same record |
| word replaced, word added | the names above, with a word of another name | nothing |
| companies | short names of listed companies, and names with a legal form that is not stored | the company, from ResolveKit and checked by hand. Nothing for the legal form of another company |
| nothing: words | words of Tatoeba sentences in six languages | nothing |
| nothing: cities | places from GeoNames | nothing |
| nothing: names of people | first names and surnames of the US Census of 1990 | nothing |
| the other sets of nothing | written by hand, and combined at random for the invented organizations | nothing |
| two countries in one text | pairs of countries that share a word | nothing |
| ministries | ministries in Wikidata, by the country they belong to | that country or one of its agencies |
| `snap.csv` | bundled names and invented clinics, changed at random, with similar and random candidates | the candidate that the text was made from, if it is listed |
| `parse.csv`: two countries | the short names of two countries, chosen at random | both countries |
| `parse.csv`: part of an institution | names of institutions from [ROR](https://ror.org) that hold the name or code of another country, or of an agency | nothing |
| `parse.csv`: the other sets | stored names in other written forms | the owner of the name, for forms that `resolve()` reads |

Words, places and people that also name a record of the catalogue, such as "Trinidad", were taken out by hand. The words, places and people come from the sources behind `other_meanings.json`, so ResolveKit does better on them than on new texts.

## Licences

GeoNames is under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/), Tatoeba under [CC BY 2.0 FR](https://creativecommons.org/licenses/by/2.0/fr/), and Wikidata and ROR under [CC0 1.0](https://creativecommons.org/publicdomain/zero/1.0/). The census lists are in the public domain. The texts were sampled, and some were changed as the table says.
