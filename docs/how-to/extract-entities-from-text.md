# How to extract entities from free text

`parse()` and `parse_bulk()` scan free text and link every mention of a pack-known entity to a canonical ID, with character offsets and a score — offline, no model download required.

## Output format

Given the text `"The summit in Nairobi gathered leaders from Kenya, Uganda and the United States."`, `parse()` returns one `ParsedEntity` per linked span. Linked spans have `entity_id` set; ambiguous ones have `entity_id=None` and `score=None`:

```
'Kenya' [44:49] -> country/KEN (geo.country) 0.94
'Uganda' [51:57] -> country/UGA (geo.country) 0.94
'the United States' [62:79] -> country/USA (geo.country) 0.96
```

!!! note
    The default resolver does not detect Nairobi. Detection is dictionary-first over the **loaded packs**. The bundled wheel includes countries, regions, continents, and continental unions — but not cities. To detect city spans like Nairobi, download the `geo.cities` pack and call `parse()` on `Resolver.from_modules(module_ids=["geo.countries", "geo.cities"])`. With more packs loaded, additional spans may appear as ambiguous (with `entity_id=None`), because packs add new candidate matches.

## Basic usage

```python
import resolvekit as rk

result = rk.parse("The summit in Nairobi gathered leaders from Kenya, Uganda and the United States.")
for e in result:
    if e.entity_id:
        print(f"{e.surface!r} [{e.start}:{e.end}] -> {e.entity_id} ({e.entity_type}) {e.score:.2f}")
# 'Kenya' [44:49] -> country/KEN (geo.country) 0.94
# 'Uganda' [51:57] -> country/UGA (geo.country) 0.94
# 'the United States' [62:79] -> country/USA (geo.country) 0.96
```

`ParseResult` is iterable, has `len()`, and exposes `.to_dataframe()`.

## ParsedEntity fields

Each item yielded from a `ParseResult` is a `ParsedEntity`:

| Field | Description |
|---|---|
| `surface` | The matched substring as it appears in the input. |
| `start`, `end` | Character offsets into the original string (half-open: `text[start:end] == surface`). |
| `entity_id` | Canonical entity ID, e.g. `"country/KEN"`. |
| `entity_type` | Pack type, e.g. `"geo.country"`. |
| `pack_id` | The data pack that matched this span. |
| `status` | Resolution status (same enum as `resolve()`). |
| `score` | From 0 to 1. |
| `resolution` | Full `ResolutionResult`; call `.resolution.explain()` to inspect scoring. |
| `output` | The `to=` pivot value — `None` unless you passed `to=`. |
| `is_spelling_correction` | `True` for a name typed [without its accents](#names-typed-without-accents), or a misspelt name found with [`correct_spelling=True`](#find-misspelt-country-names). |

`row_idx` is also present when the entity comes from `parse_bulk()`, tagging which input row it belongs to.

## Pivot to a code with `to=`

Pass `to=` to get a scalar code per entity alongside the entity record:

```python
import resolvekit as rk

[(e.surface, e.output) for e in rk.parse("Travel from France to Brazil", to="iso3")]
# [('France', 'FRA'), ('Brazil', 'BRA')]
```

The pivot fills `e.output`; all other fields are still available.

## How a detected span resolves

A span the detector finds lands in one of four states. Knowing which is which saves a confused debugging session:

| State | `status` | In the entity list? | Meaning |
|---|---|---|---|
| Linked | `resolved` | yes — `entity_id` set | matched a pack entity confidently |
| Ambiguous | `ambiguous` | yes — `entity_id=None` | competing candidates, none confident |
| NIL | `no_match` | only with `include_nil=True` | matched a candidate but scored below the abstain floor |
| Dropped | — | no | rejected by a filter, or its lookup failed (see `dropped_spans` reasons below) |

On clean country and organization text most spans are `resolved`. The ones you can't link usually come back `ambiguous`, not `no_match` — a detected mention with no confident winner:

```python
import resolvekit as rk

result = rk.parse("The Gates Foundation partnered with Gavi in Congo.")
for e in result:
    print(f"{e.surface!r:20} {e.status} {e.entity_id}")
# 'Gates Foundation'   resolved org/oecd:provider:1601
# 'Gavi'               resolved org/oecd:provider:1311
# 'Congo'              ambiguous None
```

## Inspect what was dropped

`ParseResult.dropped_spans` is a debug channel: a list of `DroppedSpan` named tuples — each with `surface`, `start`, `end`, `pack_id`, and `reason` — for spans the detector considered but did not emit as entities.

```python
import resolvekit as rk

result = rk.parse("The summit in Nairobi gathered leaders from Kenya, Uganda and the United States.")
result.dropped_spans
# [DroppedSpan(surface='and', start=58, end=61, pack_id='geo', reason='code_case_mismatch'),
#  DroppedSpan(surface='in', start=11, end=13, pack_id='org', reason='deny_list')]

[(d.surface, d.reason) for d in result.dropped_spans]   # the fields you usually want
# [('and', 'code_case_mismatch'), ('in', 'deny_list')]
```

The `reason` is one of `short_input`, `sentinel`, `word_boundary`, `below_threshold` (matched, but its score is under the abstain floor), `deny_list` (a common word, a [word in a text in capitals](#text-in-capitals), or an [organization name typed as the ordinary word](#organization-names-that-are-ordinary-words)), `code_case_mismatch` (code-channel candidate rejected for wrong case), `continent_excluded` (a continent or a union such as the European Union), `lookup_failed` (a timeout or store error ended the lookup, or came before it), `capability_failed` (your own capability failed), `capability_rejected` (your own capability rejected the text), or `spelling_unconfirmed` (a correction did not lead to the entity it was found for).

## Organization names that are ordinary words

Some organizations have a stored name that is also an English word. "Found" is the OECD's short name for a group of German foundations. `parse()` and `parse_bulk()` link such a name only when the text has the same capitals as one of its stored spellings:

```python
import resolvekit as rk

result = rk.parse("The committee found that grants from Found rose.")
[(e.surface, e.entity_id) for e in result]
# [('Found', 'org/oecd:agency:DEU:17')]
```

The first "found" goes to `dropped_spans` with the reason `deny_list`. A sentence that starts with "Found" still links, because those are the stored capitals.

The rule covers one-word names in the bundled organization data. Any capitals still link for other organization names ("usaid"), for places ("germany", "global") and for entities from your own data. An alias that you add to a bundled organization with such a name links only in the capitals you gave. `resolve()` and `bulk()` ignore capitals.

## Text in capitals

Some English words are also codes in capitals: "AND" is Andorra, "IT" is Italy and "PM" is Saint Pierre and Miquelon. `parse()` reads such a word as an ordinary word when only spaces or quotation marks separate it from another word in capitals:

```python
import resolvekit as rk

[e.surface for e in rk.parse("TURKEY AND GREECE RESUME TALKS AS NATO WATCHES")]
# ['TURKEY', 'GREECE', 'NATO']
[e.surface for e in rk.parse("sent to IT and FR")]
# ['IT']
```

The word goes to `dropped_spans` with the reason `deny_list`. Contractions such as "IT'S" and "CAN'T" count as ordinary words too, and so does "PM" beside a number, as in "3 PM". The rule covers a list of about 35 words, for records of your own as well. "US", "WHO" and "CAR" are not on it, so they always link, and neither are words of other languages, such as the French "LES" (Lesotho).

Separate codes with commas, slashes, tabs or line breaks. In "USA IT", `parse()` does not link "IT". A year or another number beside a code changes nothing: "CAN 2020" gives Canada.

## Phrases that hold a country's name

"New Jersey" does not count as Jersey, nor "Guinea pig" as Guinea. resolvekit ships a list of such phrases: states and provinces whose English name holds the name of another country, a few regions and animals, the East African Development Bank, which is not the African Development Bank, and Chinese and Japanese words such as "马里兰" (Maryland), which begins with the name of Mali. Hyphens count as spaces, as in "Port-of-Spain". If a loaded record has the phrase as its name, the phrase links to that record. "a new Mexico policy", with a small "n", still gives Mexico.

Other uses of a name still link: "Mexico City", "Gulf of Mexico" and "墨西哥湾" give Mexico, and "turkey" and "china" in lower case give the countries.

## Text without spaces

Chinese, Japanese and Thai have no spaces between words. `parse()` finds a name of two or more characters inside such text:

```python
import resolvekit as rk

[(e.surface, e.entity_id) for e in rk.parse("中国和俄罗斯领导人在北京会晤。")]
# [('中国', 'country/CHN'), ('俄罗斯', 'country/RUS')]
[(e.surface, e.entity_id) for e in rk.parse("قطر وإيران")]
# [('قطر', 'country/QAT'), ('إيران', 'country/IRN')]
```

- A name in Katakana does not match inside a longer Katakana word, so "タイ" (Thailand) is not found in "タイトル" (title).
- A code of up to three Latin letters still needs a space or punctuation around it, because "IT" in "IT企業" is the ordinary abbreviation.
- A name matches wherever its characters stand together, also when they belong to two words or to a longer word. "今日本を読んだ" (I read a book today) gives Japan. The [list of phrases](#phrases-that-hold-a-countrys-name) covers more than 300 such words, among them "沿海地区" (coastal area), which holds the name of Haiti. The list is incomplete: rare words, names of people and some place names still give a wrong link.
- The bundled data has no names in Thai script. Names in Thai match if your own records have them.

In Arabic, a name is also found after an attached "و" ("and"). Other attached words, such as "ب" ("in"), still hide the name.

## NIL spans with `include_nil`

By default, spans detected but below the score threshold go to `dropped_spans`, not to the entity list. Set `include_nil=True` to receive them as entities instead. NIL entities have `status == ResolutionStatus.NO_MATCH`, `entity_id` of `None`, and a near-miss `score` float. A misspelt name below the threshold always goes to `dropped_spans`.

To see what a NIL entity looks like, raise `min_score` above any span's calibrated score:

```python
import resolvekit as rk

result = rk.parse("Travel from France to Brazil", include_nil=True, min_score=0.999)
for e in result:
    print(e.surface, e.status, e.entity_id)
# France no_match None
# Brazil no_match None
```

In production, `include_nil=True` surfaces spans that matched a known entity but fell below the default abstain floor — useful for auditing low-score detections that would otherwise be silently routed to `dropped_spans` with `reason="below_threshold"`.

## Bulk over a column with `parse_bulk()`

`parse_bulk()` accepts a list (or pandas/polars Series with `[pandas]`/`[polars]` installed) and returns a single `ParseResult` with a `row_idx` column tagging each span's source row.

```python
import resolvekit as rk

df = rk.parse_bulk(["Visited Kenya and Peru", "Meeting in Japan"]).to_dataframe()
list(df.columns)
# ['row_idx', 'surface', 'entity_id', 'entity_type', 'pack_id', 'status', 'score', 'start', 'end', 'to', 'is_spelling_correction']
```

`row_idx` is the zero-based index into `values`, so you can join the entity DataFrame back onto the original table.

## Names typed without accents

`parse()` also finds a name whose accents are missing from the text, and marks it with `is_spelling_correction`:

```python
import resolvekit as rk

for e in rk.parse("trade between Türkiye and Turkiye"):
    print(e.surface, e.entity_id, e.is_spelling_correction)
# Türkiye country/TUR False
# Turkiye country/TUR True
```

This covers names of four or more letters in every loaded pack, including letters such as "ø", "ł" and "đ". Umlauts lose their dots, so "Zurich" is found and "Zuerich" is not. When the text also equals a stored name, that name wins. A stored name that overlaps the unaccented one wins too, unless the stored name is only a part of it.

An unaccented name links to the entities that carry the accented one, within your `context`. When several do, the mention is ambiguous. With `entity_types`, an unaccented name of another type hides nothing: if "Viêt Table" is a province, "Viet Table" still gives a country called "Table". Without `FuzzyMatching()`, an unaccented name is found only through full-text search.

Ordinary words that equal an unaccented name are left alone, such as "suede" (Suède, French for Sweden) and, with city packs loaded, "place" (Placé) and "very" (Véry). resolvekit ships a list of these, built from the same sources as the one for [misspelt country names](#find-misspelt-country-names). The list also holds a few spellings of real names: "franca" and "servia" are ordinary words in other languages, so França and Sérvia need their accents. The list covers single words that Tatoeba's sentences use, so a rare word, a surname or two words side by side can still link, above all with city packs loaded. Filter on `is_spelling_correction` to leave these matches out.

## Names that several domains share

When several domains hold the name found in the text, they decide it together, as `resolve()` does: the better match wins, and equal ones give an ambiguous mention. `parse()` still leaves out some codes that `resolve()` accepts, because short capitals in a text are often something else. "AU" is the African Union in a text, and Australia for `resolve()`.

A name that contains another one wins. "U.S. Department of Agriculture (USDA)" is one mention, and "U.S." inside it is not reported. To find the places inside the names of organizations, pass `domain="geo"`.

The name of a former country that lists two others gives way to them. "Serbia and Montenegro" is Serbia, and Montenegro. For older text, pass the date, and it is the state of that name:

```python
rk.parse("Trade with Serbia and Montenegro", context={"as_of": "2004-06-30"}).entities[0].entity_id
# 'country/SCG'
```

## Find misspelt country names

`parse()` skips other misspellings, such as "bangladseh". Pass `correct_spelling=True` to `parse()` or `parse_bulk()` to find misspelt country names too:

```python
import resolvekit as rk

result = rk.parse("gross income in bangladseh and Kenya 2020", correct_spelling=True)
for e in result:
    print(e.surface, e.entity_id, e.is_spelling_correction)
# bangladseh country/BGD True
# Kenya country/KEN False
```

`surface`, `start` and `end` describe the text as written. The `is_spelling_correction` column of `to_dataframe()` lets you review corrections apart from exact matches.

A word or phrase is corrected under these rules:

- It has at least six letters and is one edit from a country name. With nine letters or more, two edits are allowed. An edit adds, drops or replaces a letter, or swaps two neighbours.
- It has as many words as the name, and each changed word keeps its first letter.
- It is written in Latin, Greek or Cyrillic letters.
- The closest names all belong to one country. "austrlia" is one edit from both Australia and Austria, so it is left out.
- It is one phrase. A comma, semicolon, slash, blank line or full stop between two words ends the search, except a full stop after a short word such as "St.".
- It is not part of a misspelt region name. "Northern Irelnd" is left alone because "Northern Ireland" is a region, provided the regions are loaded.
- It does not overlap an exact match. In "Republc of Kenya" only "Kenya" is linked, as an exact match.
- It is not an ordinary word that happens to be close to a name, such as "malaria", "Nigerian" or "Columbia". resolvekit ships a list of these, built from Wikidata's dictionary entries and Tatoeba's sentences.

!!! warning "Expect some wrong links"
    The list cannot hold every word in every language. A rare surname, place or foreign word one letter from a country name can still link. Names of a country in another language or grammatical case, such as Russian "Австрии", also link and are marked as corrections. Review the corrected rows when a wrong country would matter.

Cities, admin areas and organizations are never corrected, because most words are close to one of their names. The first call with the option builds a small index of country names, and each call takes longer than a plain `parse()`.

## Use your own function

A capability of your own can link abbreviations that `parse()` finds but cannot place, and can settle a name that several entities share. It can also reject a mention. It cannot add mentions. See [Write your own capability](write-your-own-capability.md#use-it-in-parse).

## Limit the entity types

Pass `context={"entity_types": [...]}` to keep only mentions of those types. A match inside a longer name of another type is left out, so "Ireland" in "Northern Ireland" does not count as the country. A longer name that lists several matches keeps them:

```python
import resolvekit as rk

text = "Northern Ireland hosted Australia and New Zealand"
result = rk.parse(text, context={"entity_types": ["geo.country"]})
[e.surface for e in result.entities]
# ['Australia', 'New Zealand']
```

The longer name must be one that parsing searches for. A search limited to countries skips cities and smaller places, so "Mexico City" still gives Mexico.

## Limit the time spent

`timeout=` sets a budget in seconds for one `parse()` call, or for the whole column in `parse_bulk()`. Mentions linked before the deadline are kept. Mentions that were found but not linked in time are in `dropped_spans` with the reason `lookup_failed`. Check `timed_out` before treating a missing mention as absent:

```python
import resolvekit as rk

result = rk.parse_bulk(["Visited Kenya and Peru", "Meeting in Japan"], timeout=30)
if result.timed_out:
    print("Incomplete: later rows may be missing")
```

Without `timeout=` there is no limit. The resolver's `default_timeout` does not apply to parsing.

## Next

- [**`parse()` / `parse_bulk()` reference**](../reference/api.md) — full parameter list for `parse`, `parse_bulk`, `ParseResult`, and `ParsedEntity`.
- [**Extract entities with your own NER front-end**](extract-entities-with-your-own-ner.md) — when a trained NER model (spaCy, GLiNER) handles detection and resolvekit handles linking.
