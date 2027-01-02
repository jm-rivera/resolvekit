# How to extract entities from free text

`parse()` and `parse_bulk()` scan free text and link every mention of a pack-known entity to a canonical ID, with character offsets and a score — offline, no model download required.

The bundled data has names in Arabic, Chinese (simplified and traditional), English, French, German, Italian, Japanese, Portuguese, Russian, Spanish and Swahili. It has none in Korean or Thai, so `parse()` finds nothing in such a text unless your own records have the names. Only the stored form of a name is found. The inflected forms in Russian "в Германии" or German "in den Vereinigten Staaten" are not. `correct_spelling=True` finds some of them, such as "Австрии" (Austria), and not others, such as "Германии".

A name links whatever it means in the sentence. "Michael Jordan" gives Jordan, "the governor of Georgia" the country, and "Lebanon, New Hampshire" and "Cuba Road" give Lebanon and Cuba. The score does not show this. If your text has many names of people, streets or towns, find the places with a model for named entities and link those, as in [Extract entities with your own NER front-end](extract-entities-with-your-own-ner.md).

## Output format

Given the text `"The summit in Nairobi gathered leaders from Kenya, Uganda and the United States."`, `parse()` returns one `ParsedEntity` per linked span. Linked spans have `entity_id` set; ambiguous ones have `entity_id=None` and `score=None`:

```
'Kenya' [44:49] -> country/KEN (geo.country) 0.95
'Uganda' [51:57] -> country/UGA (geo.country) 0.95
'the United States' [62:79] -> country/USA (geo.country) 0.95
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
# 'Kenya' [44:49] -> country/KEN (geo.country) 0.95
# 'Uganda' [51:57] -> country/UGA (geo.country) 0.95
# 'the United States' [62:79] -> country/USA (geo.country) 0.95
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

The `reason` is one of `short_input`, `sentinel`, `word_boundary`, `below_threshold` (it did not match, or its score is under `min_score`), `deny_list` (a common word, a [word in a text in capitals](#text-in-capitals), a [code of two letters](#codes) in a sentence, a [name typed as the ordinary word](#names-that-are-ordinary-words), or a [name that agencies of several countries share](#names-that-national-agencies-share)), `code_case_mismatch` (code-channel candidate rejected for wrong case), `continent_excluded` (a [continent](#continents)), `lookup_failed` (a timeout or store error ended the lookup, or came before it), `capability_failed` (your own capability failed), `capability_rejected` (your own capability rejected the text), or `spelling_unconfirmed` (a correction did not lead to the entity it was found for).

## Continents

`parse()` leaves out Africa, Asia, Europe and the other continents, and `dropped_spans` lists them with the reason `continent_excluded`. Name their type to link them:

```python
import resolvekit as rk

text = "Aid to Africa and Kenya."
[e.surface for e in rk.parse(text)]
# ['Kenya']

types = ["geo.continent", "geo.country"]
[e.surface for e in rk.parse(text, context={"entity_types": types})]
# ['Africa', 'Kenya']
```

Regions such as Latin America and unions such as the European Union link without it.

## Names that are ordinary words

Some organizations have a stored name that is also an ordinary word. "ECHO" is the short name of the European Commission's humanitarian aid office. `parse()` and `parse_bulk()` link such a name only when the text has the same capitals as one of its stored spellings:

```python
import resolvekit as rk

result = rk.parse("The echo of the crisis reached ECHO.")
[(e.surface, e.entity_id) for e in result]
# [('ECHO', 'org/oecd:agency:918:4')]
```

Names of countries that are ordinary words in another language need a capital: Russian "того" (that) gives nothing and "Того" gives Togo. The same goes for Spanish "gana" (wins) and Ghana, French "grenade" and Grenada, and Portuguese "irão" (will go) and Iran. The list is built from Tatoeba's sentences. German "Mann" and "Gib" give nothing with a capital either, and Arabic "مالي" is Mali only behind a word such as "في" (in) or "سفير" (ambassador), at the start of a sentence, or near the name of a neighbour or a town of Mali. Records from `from_records()` with one of these names link in small letters too.

The first "echo" goes to `dropped_spans` with the reason `deny_list`. "Sida", the Swedish aid agency, links only as "Sida", because "sida" and "SIDA" are AIDS in French and Spanish.

The rule covers one-word names in the bundled organization data. Any capitals still link for other organization names ("usaid"), for places ("germany", "western africa"), and for entities from your own data. An alias that you add to a bundled organization with such a name links only in the capitals you gave. `resolve()` and `bulk()` ignore capitals.

Two places have the rule too, with any capital at the start of the word. "Réunion", "la Réunion" and "RÉUNION" are the island, and "La réunion", "reunión" and "reunion" are a meeting. "Global" is the region of that name in OECD data, and "global" is a word.

With the modules of cities and administrative areas, about 6,500 words of six languages are also places, such as House, Street, Tower and Boulevard. `parse()` links such a place in two cases:

- The text gives the area behind it, and no number or word with a capital stands before it, other than one such as "In" or "From": "born in House, New Mexico".
- The place ranks high enough in the data, and the text has a capital: "Nice", "Split" and "Goma". For a very common word, such as "tanta", it must be as well known as Nice. Some cities of several hundred thousand people rank lower, such as Tanta in Egypt and Mutare in Zimbabwe, and link only with their country: "Mutare, Zimbabwe". Common words such as "nice" do not link in small letters.

A number that is the name of an area, such as a district called "1", does not link either. Records that you add always link, also if they have such a name. A row that only adds a code to a place of the data does not change this.

`parse()` reads a place and a code of two or three letters behind it together. In "Montréal, QC", the code is not Quezon City, which has the name "QC" too.

## Names that national agencies share

The organization data lists agencies of donor countries under names such as "Police", "Central Bank" and "Ministry of Health". `parse()` drops such a name when it leads to no single agency, and also when only one agency in the data has it but other countries have such a body, as with "Ministry of Commerce". It links that name where the text gives the country directly before or after it, as in "the Ministry of Commerce of Thailand". If the text goes on with "of" and another name, as in "Washington State Department of Commerce", it does not link "State Department". Pass a `context=` that leads to one of them to link it:

```python
import resolvekit as rk

text = "The ministry of health bought vaccines."
rk.parse(text).entities
# []
rk.parse(text, context={"country": "BR"}).entities[0].entity_id
# 'org/oecd:agency:BRA:13'
```

Some agencies are listed under the name of their country, such as "Russia". `parse()` gives the country, and nothing with `domain="org"`.

## Codes

In a sentence, two letters in capitals are often something else: "Chicago, IL" is not in Israel, and "our IT team" is not in Italy. `parse()` links "US" and "UK", which people write for the countries, and abbreviations of organizations such as "EU" and "UN". It links other codes of two letters only where the text shows a code:

```python
import resolvekit as rk

for text in (
    "Our IT team in Chicago, IL",
    "Senegal (SN) and Peru [PER]",
    "Members: FR, DE, IT",
    "| KE | 5 |",
):
    print([(e.surface, e.output) for e in rk.parse(text, to="iso3")])
# []
# [('Senegal', 'SEN'), ('SN', 'SEN'), ('Peru', 'PER'), ('PER', 'PER')]
# [('FR', 'FRA'), ('DE', 'DEU'), ('IT', 'ITA')]
# [('KE', 'KEN')]
```

These places show a code:

- Beside a name of the same country, with a mark between them, such as a bracket, comma, quotation mark or HTML tag: "Senegal (SN)", "COL,Colombia" and "KE,KEN,Kenya".
- In a list of at least three codes, with nothing else but numbers. The list has to fill a line or a bracket, or follow a colon. "5 KG, 3 LB, 2 MG" is no list of codes, because a number stands before a unit. Numbers can come first where each code has its own line or table cell. "GBR, FRA and DEU", with three letters each, counts anywhere.
- In a row of at least three different codes with only spaces between them, in the same places: "Members: KE TZ UG", and "KEN TZA UGA" anywhere. In any other place, a row is read like the rest of the sentence: "offices in KE TZ UGA today" gives Uganda, and "talks between US UK EU leaders" gives all three. English words that are also codes, such as "AND", "CAN", "IT", "NOR" and "ARE", do not count in a row and do not link in it. The same goes for words such as "DE", so "FR DE IT ES" gives nothing.

There `parse()` finds all ISO 3166-1 codes of two and three letters. Elsewhere it finds only the codes that the data stores as a name too. Those of three letters, such as "MEX", also link in a sentence. Those of two letters, such as "KE", also link in a text without other words and alone in a cell of a table with tabs or bars. "DE", "NO" and "ID" are not stored as names, so they do not link there. "NA" mostly stands for a missing value, so it is Namibia only beside the name, as in "Namibia (NA)", and not in a list. In a list or row of countries, "AU" is Australia, and in "AU, EU, UN" the African Union.

A code of two letters that the text does not show as one goes to `dropped_spans` with the reason `deny_list` if the data stores it as a name. So does every code that does not link in a row of at least three different codes. Other codes are not listed there. Short names in your own records always link.

`parse()` still links departments in a list of their own: "Teams: HR, IT, PR" gives Croatia, Italy and Puerto Rico. A single code after a colon, as in "Country code: DE", is not found.

## Text in capitals

Some English words are also codes in capitals: "AND" is Andorra, "IT" is Italy and "PM" is Saint Pierre and Miquelon. `parse()` reads such a word as an ordinary word when only spaces or quotation marks separate it from another word in capitals:

```python
import resolvekit as rk

[e.surface for e in rk.parse("TURKEY AND GREECE RESUME TALKS AS NATO WATCHES")]
# ['TURKEY', 'GREECE', 'NATO']
[e.surface for e in rk.parse("OECD: IT, SO, AND")]
# ['OECD', 'IT', 'SO', 'AND']
```

The word goes to `dropped_spans` with the reason `deny_list`. Contractions such as "IT'S" and "CAN'T" count as ordinary words too, and so does "PM" beside a number, as in "3 PM". The rule covers a list of about 35 words, for records of your own as well. "US", "WHO" and "CAR" are not on it, so they always link, and neither are words of other languages, such as the French "LES" (Lesotho).

"CAN" is also a football cup in French and Spanish texts. Near a common word of these languages, such as "la" or "del", it gives Canada only in brackets, as in "Andreescu (CAN)". "(CAF)" near a word of football is the African confederation and gives nothing. Elsewhere "CAF" gives the Development Bank of Latin America. In a list of at least three codes of countries with commas between them, such as "USA, CAN, MEX" and "CMR, CAF, COG", both are countries.

Some acronyms of bundled agencies and funds mostly mean another body, such as "EDF" (the electricity company) and "RCN" (Radio Cadena Nacional). `parse()` does not link them. The full names link, and `resolve()` reads the acronyms.

Separate codes with commas, slashes, tabs or line breaks. In "USA IT" and "USA CAN MEX", `parse()` does not link "IT" and "CAN". A year or another number beside a code changes nothing: "CAN 2020" gives Canada.

## Words that are a name in another language

"Island" is Iceland in German, Danish, Norwegian and Swedish. `parse()` links it where the words around it are of these languages:

```python
import resolvekit as rk

[e.surface for e in rk.parse("Die Regierung von Island stimmte zu.")]
# ['Island']
[e.surface for e in rk.parse("The Island is big.")]
# []
```

It needs a capital and, on the same line within 80 characters, a common word of these languages. A common English word such as "the" or "with" within 80 characters, or "an" before it, makes it the ordinary word. The word before or after it cannot be another word with a capital, as in "Prince Edward Island" and "die Insel Island". So "Island" alone in a cell gives nothing, but `resolve("Island")` gives Iceland.

## Other forms of a name

`parse()` finds a name in these forms too, and `surface` has the text as written:

- Common abbreviations: "N. Korea", "N Korea", "Eq. Guinea", "Am. Samoa", "Czech Rep." and "EE.UU.".
- Without its hyphens, or with hyphens for its spaces: "Guinea Bissau" and "South-Sudan".
- In another order, with brackets or a final "of": "Korea (North)" and "Congo, Democratic Republic of". Without them the form has to fill a line or a cell between tabs, semicolons or quotation marks. So "Sudan, South" on a line of its own is South Sudan, and "In America, Latin music" gives the United States.
- With the short forms that [`resolve()` reads](../explanation/how-resolution-works.md#candidate-generation), such as "Intl Monetary Fund" and "St Lucia", and without "the" or an apostrophe. "Peoples' Republic" and "People Republic" count as "People's Republic".
- With characters that are not seen, such as a soft hyphen, or in full-width letters: "Ｊａｐａｎ".
- With joined letters, as in text from a PDF, such as "ﬁ" in "ﬁnland" and "ﻻ" in Arabic, and with accents stored as characters of their own.
- Broken by a hyphen at the end of a line, as in text from a PDF, with at least two letters on each side. "Niger-" before a line with "ia" is Nigeria, and "Guinea-" before "Bissau" is Guinea-Bissau.
- Without the acronym that the stored name has in brackets: "League of Arab States" for "League of Arab States (LAS)". The bracket has to hold the initials of the name, or another name of the same entity.

`resolve()` decides whether such a form is the name. The words of four letters or more need their capitals, so "intl monetary fund" gives nothing.

The letters "N", "S", "E" and "W", and "Eq.", belong to the name after them. "N. Nigeria" and "N Nigeria" give nothing, because the data has no such place. This also hides the country in "Model S Norway" and "Brown W. China's rise", and it makes "Group E Germany" East Germany. The letter of a numbered entry, as in "E. Egypt" after "D. Peru", does not count. After other abbreviations the name still links, as in "Rep. Moldova", but "Korea, Dem. Rep." does not give South Korea.

An abbreviation with several meanings gives an ambiguous mention. A country goes before a region, so "S. Africa" is South Africa and not Southern Africa.

## Web addresses, file names and currency signs

`parse()` finds nothing in a web address, an e-mail address, a domain name or a file path, such as "en.wikipedia.org/wiki/Chad", "press@japan.example.org" and "iran-report.pdf". The part after the host can be in any script, but Chinese, Japanese and Thai letters end the address. An organization whose whole name is a domain name still links. Hashtags and handles link when the whole word is a name, as in "#Nepal". A word that follows a full stop without a space, as in "Kenya.it was", looks like a domain name when it is in small letters.

The letters of a currency sign are no name either: "US$3 billion" and "$US 3 billion" do not give the United States. With a space before the sign, as in "US $3 billion", the country links.

## Phrases that hold a country's name

"New Jersey" does not count as Jersey, nor "Guinea pig" as Guinea. resolvekit ships a list of such phrases: states and provinces whose English name holds the name of another country, some of them in Spanish, French, Portuguese, Italian and German too, such as "Nuevo México", a few regions and animals, "St Vincent's Hospital" and the like, "Beth Israel", "ETH Zurich", "Swedish Institute of", "Northern Cyprus", the East African Development Bank, which is not the African Development Bank, and Chinese and Japanese words such as "马里兰" (Maryland), which begins with the name of Mali. The name of a country directly before 语 or 語 is a language, as in "日本語" (Japanese) and "英国英语" (British English). In "中国语言" (the languages of China), "中国语境" (a Chinese context) and "中国语气" (the tone of China), 语 begins another word, so the text gives China. Hyphens count as spaces, as in "Port-of-Spain". If a loaded record has the phrase as its name, the phrase links to that record. "a new Mexico policy", with a small "n", still gives Mexico.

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
- A name matches wherever its characters stand together, also when they belong to two words or to a longer word. "今日本を読んだ" (I read a book today) gives Japan. The [list of phrases](#phrases-that-hold-a-countrys-name) covers more than 400 such words, among them "沿海地区" (coastal area), which holds the name of Haiti. The list is incomplete: rare words, names of people and some place names still give a wrong link.
- Names in Thai match if your own records have them.

In Arabic, a name is also found after an attached "و" ("and"). Other attached words, such as "ب" ("in"), still hide the name.

## NIL spans with `include_nil`

By default, spans that were detected and not linked go to `dropped_spans`, not to the entity list. Set `include_nil=True` to receive them as entities instead. NIL entities have `status == ResolutionStatus.NO_MATCH` and `entity_id` of `None`. A misspelt name that was not linked always goes to `dropped_spans`.

To see what a NIL entity looks like, raise `min_score` above the score of any span:

```python
import resolvekit as rk

result = rk.parse("Travel from France to Brazil", include_nil=True, min_score=0.999)
for e in result:
    print(e.surface, e.status, e.entity_id)
# France no_match None
# Brazil no_match None
```

Use `include_nil=True` to see the names that your context or `min_score` left out.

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

for e in rk.parse("trade between Perú and Bresil"):
    print(e.surface, e.entity_id, e.is_spelling_correction)
# Perú country/PER False
# Bresil country/BRA True
```

This covers names of four or more letters in every loaded pack, including letters such as "ø", "ł" and "đ". Umlauts lose their dots, so "Zurich" is found and "Zuerich" is not. In Arabic, the name of a country, or a name of several words, is found without the hamza of its alefs, with "ه" for "ة" and "ي" for "ى", and with or without vowel marks. The ending "ً" and a final "ّ" stay, because they tell other words from a name: "كوبًا" (a cup) is not Cuba. When the text also equals a stored name, that name wins. A stored name that overlaps the unaccented one wins too, unless the stored name is only a part of it.

An unaccented name links to the entities that carry the accented one, within your `context`. When several do, the mention is ambiguous. With `entity_types`, an unaccented name of another type hides nothing: if "Viêt Table" is a province, "Viet Table" still gives a country called "Table". Without `FuzzyMatching()`, an unaccented name is not linked.

Ordinary words that equal an unaccented name are left alone, such as "suede" (Suède, French for Sweden) and, with city packs loaded, "place" (Placé) and "very" (Véry). resolvekit ships a list of these, built from the same sources as the one for [misspelt country names](#find-misspelt-country-names). The list also holds a few spellings of real names: "franca" and "servia" are ordinary words in other languages, so França and Sérvia need their accents. "اروبا" is mostly Europe, so Aruba needs its hamza. The list covers single words that Tatoeba's sentences use, so a rare word, a surname or two words side by side can still link, above all with city packs loaded. Filter on `is_spelling_correction` to leave these matches out.

## Names that several domains share

When several domains hold the name found in the text, they decide it together, as `resolve()` does: the better match wins, and equal ones give an ambiguous mention. `parse()` still leaves out some codes that `resolve()` accepts, because short capitals in a text are often something else. "AU" is the African Union in a sentence, and Australia for `resolve()` and in a [list of codes](#codes).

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
