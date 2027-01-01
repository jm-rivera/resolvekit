# How resolution works

Every call to `rk.resolve()` runs the same pipeline: normalize the input, generate candidates from the data, score them, and decide. Understanding each stage lets you reason about why a result came back as it did — and what to adjust when it doesn't.

## The pipeline at a glance

```
input string
    → sentinel check      (junk short-circuit)
    → normalization       (Unicode NFC + casefold + whitespace)
    → candidate generation (exact code, exact name, FTS, fuzzy, typo correction)
    → as_of filter        (hard point-in-time constraint — drops out-of-window candidates)
    → scoring             (feature extraction + calibration)
    → decision            (threshold + gap check → resolved / ambiguous / no_match)
    → optional pivot      (to="iso3", to="flag", …)
```

No network calls happen at resolution time. The pipeline runs entirely against bundled SQLite data.

If you add a [capability of your own](../how-to/write-your-own-capability.md), ResolveKit combines its answers with the decision of this pipeline. The built-in methods are part of the pipeline and do not use that interface. Your code may use the network, and results then also depend on what it returns.

## Sentinel check

Before the pipeline runs, the input is tested against a blocklist of known placeholder strings: `"unknown"`, `"n/a"`, `"null"`, `"tbd"`, `"999"`, and similar. These return `no_match` immediately, unless a capability of your own that sets `overrides_stored` answers for them.

```python
import resolvekit as rk

rk.resolve("n/a").status    # no_match
rk.resolve("unknown").status  # no_match
```

The blocklist tests the whole text, with any capitals, without quotation marks around it or punctuation at the end. Entries that you add also cover a text with "the", a footnote mark at the end, or brackets and dashes around it: with `"Chad"` on the list, `"(Chad)"`, `"Chad*"` and `"The Chad"` are blocked too. A longer text that contains a blocked form still reaches the pipeline. `"<NA>"`, which pandas writes for a missing value, is on the list. `"NA"` is not, because it is also the ISO code of Namibia. The geography data reads it as a missing value, so `rk.resolve("NA")` gives no match. For Namibia, pass `from_system="iso2"`. In the candidates of `snap()`, `"NA"` is Namibia.

A record of your own with such a name is found by it. If your list of answers has a record "Other" or "None", `resolve()` and `bulk()` give that record for this text, with any capitals. Only your own records count then: the agencies of the bundled data that are called "Other" are left out. An alias such as "n/a" stays blocked, because a column of aliases can hold it for a missing value. `None` and NaN are missing values in any case, and a text that you add to the blocklist stays blocked, unless it is one of the default texts, such as "Other", which your record always answers.

You can extend or replace the blocklist:

```python
from resolvekit import Resolver, SentinelBlocklist

r = Resolver.auto(sentinel_blocklist=SentinelBlocklist(extra={"lorem"}))
```

Or disable it entirely with `sentinel_blocklist=None`.

## Normalization

Inputs that survive the sentinel check are normalized before any lookup:

1. Unicode NFC composition (so `é` and `e + combining acute` match the same entry)
2. Unicode casefolding (more thorough than `.lower()` — handles ß → ss and similar)
3. Whitespace collapse (runs of whitespace become a single space, leading/trailing stripped)

`resolve()`, `bulk()` and `snap()` also leave out what a file or keyboard put around the text: quotation marks around the whole, and characters that are not seen, such as a byte order mark. They read full-width letters and digits as ordinary ones, so `"ＫＥＮ"` is `"KEN"`. A name that is stored in that form is found as it is. `suggest()` does the same when the text as typed gives no literal match. `parse()` does not do this.

The normalized form is what gets compared against the data. The original text is preserved in `result.query_text`; the normalized form appears in `result.explain().normalized_text`.

## Candidate generation

The pipeline runs several sources in order and merges the results before scoring. Sources are ordered by cost and specificity: cheap exact lookups run first; fuzzy and typo-correction sources run after.

**exact_code** — looks up the input against every registered code system (ISO 3166 alpha-2, alpha-3, DCID, Wikidata ID, and many others). A match here is near-certain. `"DEU"`, `"DE"`, and `"country/DEU"` all hit this path for Germany. The codes that need `from_system=` are listed under [Forcing the input system](../how-to/convert-between-code-systems.md#forcing-the-input-system).

**exact_name** — checks the normalized input against canonical names and all registered aliases. `"United States"`, `"Estados Unidos"`, and `"Vereinigte Staaten"` all resolve via this path.

Some country names match only as a whole: formal names in other languages than English, the names of UN regions in these languages, former names such as `"British Guiana"`, and labels of statistical tables. Part of such a name finds nothing, and one wrong letter is accepted only in a name of several words. Accents and hyphens may be left out, as in `"Haute Volta"`. `"Birma"` is Myanmar, and `"Firma"` gives no match.

**Names in capitals** — text of 4 to 10 characters in capitals may be an acronym, so a place that only resembles it is refused: `"DENVR"` does not match Denver. When the text is the name of a loaded city, admin1 or admin2, it matches as in title case, and `"NEW YORK"` and `"DENVER"` resolve. There are four exceptions:

- A country, region, group, loaded organization or custom entity with the same name wins, also in `snap()`. `"MENA"` is the region. An organization or custom entity with the text as a code wins too: if `"DENVER"` is the code of a warehouse in your data, it is the warehouse. The same applies to `"Denver"`, because a code comes before a name.
- Names found only at admin3 to admin5 are refused, because many acronyms are also the name of a village. Places as well known as a city of a million people are not refused, so `"KARACHI"` and `"MADRID"` match.
- Names typed without their accents are refused: `"NASA"` does not match Naşa, and `"MEDELLIN"` does not match Medellín. `"ALMERIA"` gives no match, although Algeria is one typing error away.
- `parse()` reads such text as an acronym.

Only names that your context allows count, and in `snap()` only those of the candidates. `"GEORGIA"` with `country="US"` is the state, because the country is out of scope. A place keeps its name against an organization or custom entity in two cases: you gave the place that name as an alias, or `min_tier` or `prefer_types` does not accept the other match. `prefer_types="geo.city"` reads `"IRENA"` as the town.

An acronym that is missing from the loaded data can therefore match a town: with city data, `"SWIFT"` resolves to the town of Swift. When a column holds one kind of name, say so. Pass `entity_types` with organization types, or `domain="org"`, which includes the UN, the EU and similar bodies, to leave places out. Pass `entity_types` with place types to accept a name at every level you list, including admin3 to admin5, and names typed without their accents.

**Other forms of a name** — when the input matches no name, code or acronym, looks it up again as the same name is written elsewhere. This drops a "the" at the start or end, drops a French or Spanish article in small letters there, as in `"la France"` and `"Kenya (le)"`, drops "(country)" at the end and then looks for countries only, reads `"Korea (Republic of)"` and `"Korea, Republic of"` as `"Republic of Korea"`, swaps "&" and "and", drops punctuation at the end, reads a Roman numeral up to 39 for a number after a word and the other way round in names with one or two numbers, takes the full stops out of initials such as `"P.D.R."`, writes out up to three abbreviations with a full stop, such as "Rep.", "Dem.", "Is." and "S.", reads "Is" at the end of a name as "Is.", as in `"Cook Is"`, reads a single "N", "S", "E" or "W" before a name as a point of the compass, as in `"N Korea"`, reads a first "S" also as "Saint", as in `"S. Lucia"`, writes a word for its short form and the other way round, with or without a full stop, and drops footnote marks in brackets at the end, as in `"Kenya (1)"` and `"Kenya [a]"`. A footnote mark is one or two digits or one small letter, or several of these. The name of a record of your own keeps it, because `"Kitale Clinic (2)"` can be another place than Kitale Clinic. The short forms are "St" for "Saint", "Mt" for "Mount", "Dr" for "Doctor", "Dept" for "Department", "Natl" for "National", "Govt" for "Government", "Intl" for "International", "Pry" for "Primary" and "Ft" for "Fort". A form counts only if it is a stored name.

A name can also stand beside its short form, as in `"World Bank Group (WBG)"` and `"AfDB - African Development Bank"`. The longer part must be a stored name, or another form of one. The shorter part must be a name or code of the same entity, or the initials of the longer part, in which function words may count or not: "BAD" fits "Banque africaine de développement". `"World Bank (Kenya)"` is no such form. A former name and the one of today are read in the same way after "now", "today", "formerly", "previously" or "ex-", as in `"Ceylon (now Sri Lanka)"` and `"Burma, now Myanmar"`. When several entities have the longer part as a name and one of them has the shorter part, that one is meant, so `"Congo (COD)"` is the Democratic Republic of the Congo.

Punctuation at the end is a full stop, comma, colon, semicolon, exclamation mark or question mark. Such a text can also be a code: `"USA!"` is the United States, and `"NO!"` is Norway, as `"NO"` is. The result is then the one that the stored name gives, and `explain()` shows the form as `normalized_text`. A first "S" can also be "St" or "São". When "S." can be read as South and as Saint and both are stored, the result is ambiguous. "Southern" counts only when the reading "South" is no name, so `"S. Africa"` is South Africa, and the same goes for the other points of the compass. After "the", a text of up to three letters counts only in capitals: `"the WHO"` matches and `"the who"` does not. Only the input is rewritten, so `"Harbour Trust"` does not match a stored `"The Harbour Trust"` exactly. This applies to every domain, and is part of `ExactMatching()`.

**A place and its area** — when several places or none have the whole text as a name, `resolve()` and `bulk()` read `"Munich, Bavaria"` and `"Munich, Bavaria, Germany"` as a place and the areas that contain it. They look for the first part among the places inside the areas behind the commas. A stored name inside them wins, and otherwise the first part may have a typing error, as in `"Cambrige, Ontario"`. A text that has the words of a stored name in another order, such as `"Arabia, Saudi"`, is that name, and a record of your own needs no link to the area. Otherwise, if an area is known and holds no such place, the result is no match, so `"Houston, Ontario"` is not corrected to another name. Areas are countries, regions and administrative areas of the loaded modules. The area itself counts if it also has the name and no place inside it does, as for `"Berlin, Berlin"`. A list of areas that do not contain each other, such as `"Kenya, Uganda"`, is not read this way, and neither is a text with more than six parts. The codes of states and provinces below name no area, because `"CA"` is California and Canada. Other codes do, as in `"Lyon, FR"`.

A code of a state or province of the United States, Canada or Australia after a name is read as if a comma stood before it, and a US postal code behind it is left out. So `"HOUSTON TX"` and `"Houston TX 77002"` are read as `"Houston, TX"`, which is a stored name.

**Marks at the end** — when `resolve()`, `bulk()` or `snap()` finds no exact match for the text as typed, looks the text up again without the marks at its end. A mark is punctuation, an asterisk, a dagger, a raised digit, or a footnote mark in brackets. The result counts only if the rest of the text is a stored name, another form of one, a country's name after a phrase such as "Republic of", or enough of a longer name, as in `"Cummins (1)"` for Cummins Inc. "The" is not left out before a part of a name, so `"The Target"` gives no match. So `"Egypt*"` is Egypt and `"Republic of Slovakia (a)"` is Slovakia. A code or a spelling correction does not count: `"CO²"` is not Colombia. An acronym counts if it is stored as a name, as in `"EU*"`. A name that several records share is as ambiguous with the mark as without it, as in `"Congo (the) *"`. `Corrections` for the text as typed come first, and then those for the text without the marks. A capability of your own with `overrides_stored` is asked in the same order, about one text without marks at a time. The step is left out when a record of your own is among the candidates, and when a custom capability answered for the text as typed.

**Unaccented names** — when no stored name equals the input, compares it with the accented names after removing accents from both. `"Bresil"` finds `"Brésil"` and `"Lodz"` finds `"Łódź"`. The match tier is `fuzzy`, and the result has `is_spelling_correction=True`, as for a corrected typo. A missing accent does not count as a wrong letter, so names of any length above three letters are accepted. Arabic without the hamza of an alef, with ه for ة, with ي for ى or ئ, or with و for ؤ is read in the same way: `"ايران"` finds `"إيران"`. All forms of an apostrophe count as the same character, and so do all forms of a dash. A name that differs from the input only in these is not marked as a correction. Inputs of three letters or fewer are left out, because they read as codes. A name that only national agencies have, such as `"ministere du travail"`, is found this way when the context names the country of one. `warm()` reads the accented names from the data. Otherwise the first query that is not an exact match does, which takes a few seconds with every admin and city pack loaded and can overrun `timeout=`. This source is part of `FuzzyMatching()`.

The unaccented name of a small place can be one typing error away from a country. `"Cermany"` is Čermany without its accent and Germany with one wrong letter. With city data loaded, the result is ambiguous and lists both. Without it, the result is Germany. Pass `country` or `entity_types` as context to choose.

**Optional phrases** — for countries, looks up the rest of the input after a phrase that says only that the country is a republic, such as "republic of", "república de", "république du", "republik", "республика" or "جمهورية". `"Republic of Slovakia"` finds `"Slovakia"`, although the data does not store the longer form. The source answers only under these conditions:

- The whole input is not a stored name, with or without its accents and with any form of apostrophe or dash. An input that has accents where the stored name has none is refused only when another entity holds that name. `"Republic of China"` is a name of Taiwan and stays so. Checking this reads the accented names of every type, even when `context` asks for countries.
- The rest of the input is a complete stored name. It may lack its accents, which marks the match as a spelling correction. Other misspellings are not corrected.
- A rest of up to three letters counts only as typed, and only in capitals or with a country or region type in `entity_types`, as it would alone. When the whole input is in capitals, it needs one of those types too, because it may be a cut-off name. `"Republic of USA"` finds the United States, and `"Republic of usa"` and `"REPUBLIC OF USA"` are left to the sources below.
- Exactly one country has that name, and the caller's `context` admits it. A city or district of the same name does not compete, because the phrase says that the input names a state. `"Republik Georgia"` finds the country when `geo.admin1` is loaded, and gives no match with `entity_types={"geo.admin1"}`.

When the rest names one country, none of the sources below runs, so a similar or longer name does not compete. `"Republic of Iran"` is Iran and not a misspelt "Republic of Iraq", even when the candidates given to `snap()` hold only Iraq. `"República de Guinea"` is Guinea, although Equatorial Guinea has the name "República de Guinea Ecuatorial".

The match tier is `fts`, or `fuzzy` when the rest lacks its accents, the score is below that of an exact name, and `explain()` lists the source as `geo_optional_phrase`. Phrases that also name other things, such as "state of" and "kingdom of", are left out. The source never leads to China or Vietnam, because the Republic of China is Taiwan and the Republic of Vietnam was South Vietnam. That rule goes by name, so it also covers your own list of countries. Full-text search can still find Vietnam for `"Republic of Vietnam"`. This source is part of `FuzzyMatching()`.

**FTS (full-text search)** — runs a SQLite FTS5 query over the name index. Handles partial matches and alternate word orders. It looks for the words as typed, so a match found here is not a spelling correction, even when a stored name is only a letter or two away. `"Mali Republic"` and `"Guinea Bissau"` (stored with a hyphen) resolve here.

**Fuzzy (rapidfuzz)** — computes edit-distance similarity between the query and candidate names. Catches close variants.

**SymSpell typo correction** — generates spelling corrections for the input before re-running exact and name lookups. `"Germny"` → corrected to `"germany"` → matches the name of `country/DEU`. The result and the candidate report the tier `fuzzy` and set `is_spelling_correction=True`, because the text as typed is not a name of the entity. When several packs answer the same query, a corrected match ranks level with a full-text match in every pack, and below a code, name or acronym match. Two level matches are compared by score, on a scale common to the packs. The higher one comes first, and the result is `ambiguous` when the two are close.

The result and the candidate set `is_spelling_correction=True` when the strongest evidence comes only from a correction. This applies at every tier: `"Untied Kingdm"` is two edits from "united kingdom", and its tier is `fuzzy`. `min_tier` refuses all of these matches.

A misspelt name is as ambiguous as the correct one. When a correction gives a stored name, that name is resolved too, and if it does not give the same entity, the result is `ambiguous`. `"Ministry of Labour and Social Affairs"` is ambiguous between a Czech ministry and the German Federal Ministry of Labour and Social Affairs, and so is `"Ministry of Labuor and Social Affairs"`. All candidates are marked as corrections.

A correction does not replace the name of another entity. `"Republic of Slovakia"` is two edits from "republic of slovenia", but Slovakia is itself a country name, so Slovenia is neither returned nor listed as a candidate. The optional phrases above give Slovakia. Punctuation does not hide the name, so `"Republic of Niue."` is not corrected to Niger, and a name can have several words, as in `"Republic of North Sudan"`. Two kinds of name are still corrected: one that differs by a single edit, so `"Central Africa Republic"` gives the Central African Republic, and one of up to three letters, which may be cut off.

An acronym of up to five characters is not the target of a correction when it stands for an organization, a region or a group of countries, because most acronyms of this length are one letter from another body. `"CEFTA"`, the Central European Free Trade Agreement, does not match EFTA, and `"NATOO"` does not match NATO. Spaces do not count, so `"UN DPO"` does not match the UN DCO. A longer acronym of one word is not the target of a misspelt text with an accent, so `"Servië"`, Serbia in Dutch, does not match SERVIR. `"CÉDEAO"` still matches CEDEAO. The entity is usually still listed as a candidate.

The bundled data does not know every other name, so resolvekit also has a list of about 1,200 texts that are close to a stored name and mean something else. `resolve()`, `bulk()` and `snap()` do not correct these texts to another entity, and do not match them as part of the name of a country or region. `"Luanda"` is one letter from Ruanda, `"index"` from India, and `"Grækenland"`, the Danish name of Greece, two from Greenland. `"Trevor"` is close to the short name of a French agency. All four give `no_match`. The list has:

- capitals and cities of at least 100,000 people, with the names of capitals in all languages and those of cities above 1 million people in other scripts
- the larger first-level areas
- names of countries in the languages for which CLDR has moderate or modern coverage
- English words that occur in at least two sentences of Tatoeba, and French, Spanish, German, Portuguese, and Italian words that occur in at least ten
- first names and the 10,000 most common surnames of the 1990 US Census

Case, accents, and punctuation make no difference. The entity that the text resembles can still be in `candidates`. An exact name or code always matches, and so does a name that only lacks its accents, such as `"Suede"` for Suède. A nationality, a language, or a common misspelling that gave its own country still does, such as `"Francés"` and `"Columbia"`. A name or word that the list lacks can still be corrected.

Corrections to names in your own data stay as they are. A resolver for a domain of your own does not use the list. `parse(correct_spelling=True)` does not link a listed text by a correction either, and also has a list of its own. `suggest()` does not use the list, because a person picks from what it offers.

The SymSpell index is built lazily: it is constructed the first time a query reaches the fuzzy tier, not during `Resolver` construction. On installs with the remote data tiers (admin2–admin5, cities), the 706k-term dictionary takes about a second to build the first time and ~0.1 seconds to load after that. By default, `Resolver` construction starts a background thread that pre-builds the index so this cost does not land on a query. For the bundled data, that thread pauses between small steps to let queries run, until a query needs the index. Call [`rk.warm()`](../reference/api.md#warm) or [`Resolver.warm()`](../reference/resolver.md#resolverwarm) to build all indexes synchronously before processing begins. Pass `warm=False` to any constructor to keep the original fully-lazy behavior.

When an exact code, an exact name or a country behind an optional phrase is found, the pipeline stops generating candidates — there's no point running fuzzy after a certain match.

## Point-in-time filter (as_of)

When `context=ResolutionContext(as_of=<date>)` is passed, candidates outside their `[valid_from, valid_until)` existence window are dropped before scoring. This is a hard filter, not a score penalty — a dropped candidate never influences the result.

When the text is the name or code of dropped records only, the result is `no_match` with the reason `filtered_by_constraint`. No inexact match can be the answer then, because the text names one of the dropped records. They come first in `result.candidates`, and `explain()`, the warning of `bulk(to=)` and the review file give their dates. A valid record with the same name still matches, and `snap()` returns `None` in place of a similar candidate.

```python
from datetime import date
from resolvekit import Resolver, ResolutionContext

r = Resolver.auto()

r.resolve("South Sudan", context=ResolutionContext(as_of=date(2000, 1, 1))).status
# ResolutionStatus.NO_MATCH   (South Sudan did not exist until 2011)

r.resolve("South Sudan", context=ResolutionContext(as_of=date(2020, 1, 1))).entity_id
# 'country/SSD'
```

With no `as_of` the filter is a no-op — all candidates pass regardless of their existence window. Coverage is curated for known-clear cases: new states (South Sudan, Montenegro, Timor-Leste) and dissolved ones (Czechoslovakia, Yugoslavia, Netherlands Antilles).

!!! note
    `within()`, `related()`, `group()`, `groups()` and `group_of()` also take `as_of`, which selects the relationships and members valid on that date.

## Scoring

Each candidate gets a feature vector, then a score in `[0, 1]`.

Features include: whether there was an exact code or name hit, edit-distance similarity, query length, candidate prominence (a pre-computed relevance weight in the data), retrieval rank, and others. The scorer combines these into a raw score and then applies calibration to produce the final score.

Calibration puts different kinds of match on one scale. For geographic data it is fitted on labelled examples. The result has [not been validated as a probability](scores.md). For country names you'll see approximately:

| Match tier | Typical score |
|---|---|
| `exact_code` | ~0.96 |
| `exact_name` | ~0.94 |
| `fts` (partial or reordered) | varies; often 0.76–0.93 |
| `fuzzy` (one wrong letter) | varies; often 0.87–0.95 |

The scorer weights several features, so these values are not guaranteed. For one entity, a code usually scores above the correct name, and the correct name above a misspelling. A misspelling of one name can score above another name typed correctly.

!!! info "Why"
    We calibrate scores rather than leaving them as raw similarity so that scores for different query types can be compared. A raw rapidfuzz score of `0.90` for a three-character query is much weaker evidence than `0.90` for a fifteen-character query; calibration accounts for this.

## Decision

After scoring, a match must pass five checks:

1. **Threshold** — the top candidate's score must be at or above the per-pack threshold (~0.70 for bundled packs). Below this, the result is `no_match`, with the near-miss score attached so you can distinguish a genuine miss from a bad input.

2. **Gap** — when two or more candidates score above the threshold, they must be separated by a minimum score gap for the top one to be declared the winner. If the gap is too small, the result is `ambiguous`. The gap does not count for a record of your own, or an organization, that is the only one with the text as its full name or code when the others were only found by search: `"Kitale Dispensary"` finds that record although Kitale Dispensary II scores almost as high. Two records with the same name stay ambiguous.

3. **Typed length** — a match that rests on a spelling correction needs enough typed text. One wrong letter needs at least five letters, and two need at least nine. A missing letter is a wrong one, so `"Swed"` and `"Male"` match no country. Swapping two neighbouring letters counts as one. A missing or extra accent, space or punctuation mark counts as none. The length is the number of letters in the normalized text, including combining marks such as Hindi vowel signs, without spaces, digits or punctuation. Each word has a limit too: one wrong letter in a word of three or four letters, and two in a longer one. `"KBC Development Bank"` is therefore not read as KfW Development Bank. In a word of two letters, one may be missing, or both swapped. A function word of two or more letters may have one wrong letter. A single letter counts as misspelt only for a function word, as in "Bank o Kenya": `"Vitamin A"` does not match a record called Vitamin C. At the end of the text, the first three or more letters of a word count as the word. Two words written as one count as both.

4. **Whole name** — a full-text match needs enough of one stored name, for places, groups and organizations. For a corrected match, the corrected text needs it. The text passes when the words it leaves out identify nothing: function words, legal forms at the end such as "Inc" and "SAS", "group", "holding" and "countries". It also passes with at least three identifying words of the name and at least half of them, if the words it leaves out stand at the start or end of the name and are not a direction such as "South" or one of "except", "excluding" and "non", which limit the name. So `"Asian Development Fund"` does not find the South Asian Development Fund. The name of an international body, with a word such as "institute", can also stand behind that of its owner and a dash. The name of the owner alone does not match it: `"European Molecular Biology Laboratory"` does not find European Molecular Biology Laboratory - European Bioinformatics Institute. A word may not occur more often than in the name, so `"Sudan, South Sudan"` finds neither country, unless the text consists of names of one entity, as in `"Germany, Federal Republic of Germany"`. A name that several countries have, as in `"Congo, DR Congo"`, is none of them. `"Canon"` finds Canon Inc., and `"Croatian Civil Aviation"` finds the Croatian Civil Aviation Agency. `"Aviation"` and `"Civil aviation"` do not, and `"Santa"` does not find Vatican City, whose Spanish name is Santa Sede. A bracket at the end of an organization's name can be left out, so `"Resources for the Future"` finds Resources for the Future (RFF). Initials can be typed with spaces, as in `"U S Census Bureau"`. A company, or a record of your own with the default type `org`, is also found by the first words of its name: `"Samsung"` finds Samsung Electronics, `"Toyota"` is ambiguous between several companies, and `"Manufacturing"` does not find Taiwan Semiconductor Manufacturing. Some ordinary words and first names are not enough: `"first"` does not find First Abu Dhabi Bank. `"Apple"` finds Apple Inc., because it leaves out only the legal form. The words are in the list of texts with another meaning, which does not apply to names in your own records. The first words must hold more than a kind of organization, so `"The Bank"` does not find The Bank of New York Mellon. A company whose name is typed in full is found with another legal form of the same language: `"Canon Ltd"` finds Canon Inc., and `"Siemens Ltd"` does not find Siemens AG, because it can be another company. The Finnish "Oyj" goes with the English forms, and "SE" goes with the forms of every language of the EU but English. A name stored without a legal form is found with any. A legal form in full counts as its abbreviation, so `"Siemens Aktiengesellschaft"` finds Siemens AG. `"Bosch"` does not find the Bosch Stiftung, because it is the name of a company that the data does not have. Its first words with a legal form are not enough, so `"Samsung Ltd"` is no match. Any other organization, group or region is found by text that ends in a legal form only when one of its names ends in the same form, or when the text gives in full a name that ends in another one. `"GIZ GmbH"` finds GIZ, and `"World Bank, Inc."` is no match. Short forms of a country that people use alone are stored as names, such as `"Czech"`, `"Burkina"`, `"Trinidad"` and `"St Kitts"`. For a region, district or town, words such as "Oblast", "Province", "County" and "Township" can be left out, so `"Chernihiv"` finds Chernihiv Oblast. "City" cannot, so `"Kansas"` does not find Kansas City. The last word can be cut short when others stand before it, as in `"New Zeal"`. A national agency also needs a word that no agency of another donor country has in its names, or its whole name: `"National Development Bank"` does not find the Czech National Development Bank. When `country` in the context is another country than that of the agency, it needs both. When it is the agency's own country, words may also be missing inside the name. A misspelt whole name counts, so `"Japan International Cooperation Agncy"` is found with `country="SN"`.

   Each word of the text must stand for a word of the name of its own, by the limits of the third check. This holds for spelling corrections in every domain, and in custom data for every inexact match. `"Kibera Girls School"` and `"Kibera School, Nairobi"` do not match a record called Kibera School. In Chinese characters, a point of the compass at the start counts as a word, so `"北塞浦路斯"`, Northern Cyprus, is not corrected to Cyprus. A single letter always counts, also a function word such as "a" or "à", so `"Centre Santé à Kibera"` does not match Centre Santé Kibera. "Y", "e", "i" and the short word for "and" in other languages, such as "dan" and "og", can stand for an "and" in the name. A single capital letter other than "Y" cannot, so "Vitamin D Mineral Fund" is not Vitamin and Mineral Fund. In a text that is all in capitals, only "A", "D" and "U" cannot. In a text that is all in lower case the letters cannot be told apart, so "vitamin d mineral fund" can match that name. A first "S" can stand for a first "Saint", "St" or "São". An abbreviation from the list of other forms above counts as its word, such as "St" and "Isl.", and so does the beginning of a word with a full stop, such as "Gen." for "General", but not for organizations, where full stops are removed first. The letters that these forms leave out still count in the third check, so `"St Kitts y Nevis"` matches and `"Nyeri Gen. Hospital"` is no match for Nyeri General Hospital. Longer function words, legal forms, "group", "holding" and "countries" do not count, and the fifth check covers numbers.

5. **Numbers and directions** — an inexact match is refused when the name has numbers and the text holds one that is not among them. `"Ward 4 Clinic"` does not match a record called Ward 3 Clinic, and `"Amoxicillin 250mg"` does not match Amoxicillin 500mg. A decimal is one number, with a point or a comma, so `"Heparin 5ml"` does not match Heparin 0.5ml. Roman numerals up to 39 count as numbers, so `"Phase III"` does not match Phase II, and `"Phase 2"` can. Text that leaves a number out can still match, and so can a number that the name does not replace with another, such as the footnote in `"Switzerland 1"`. A point of the compass works the same way when the text and the name each have one that the other lacks, so `"North Yemen"` does not match a record called South Yemen. "Southwest" is south and west. The words count in English, French, Spanish, Portuguese, Italian and German. For a record with several names, the one closest to the text counts.

A partial name that fails the fourth check is never the answer. If the text has a word more than the name, or the context names another country than that of the agency, it does not compete either. It is then listed behind the others or, if it would have won, first. If it would have won, another candidate that passes every check is the answer. A spelling correction is not, unless the partial name rests on one too: `"Republic of Cabo"` is part of the name of Cabo Verde, and is not read as a misspelt "Republic of Cuba". If there is none, the result is `no_match` with the reason `partial_name`, and lists the names that contain the text. If it ties with an acceptable candidate, the result is `ambiguous` and lists the acceptable candidate first.

A correction that fails the third check is never the answer, but it still competes. If it would have won, the result is `no_match` with the reason `weak_spelling_correction`, and it stays first in `result.candidates`. If it ties with an acceptable candidate, the result is `ambiguous` and lists the acceptable candidate first. This holds within a pack and across packs. An exact match in another pack still wins.

A candidate that fails the fifth check does not compete. The others are judged without it, so `"Ward 3 Clnic"` finds Ward 3 Clinic although Ward 11 Clinic is as close. If none of them is the answer and the best candidate failed this check, the result is `no_match` with the reason `other_number` or `other_direction`, and the record stays first in `result.candidates`.

The checks apply to every pack, and the fourth has a rule of its own for custom data. `snap()` applies them all, because it returns the candidate that `resolve()` finds. It accepts two more texts. One is a part of a name that fails the fourth check, if a search finds it in no other loaded name. The other is a name of your own record with words cut short after three or more letters, also without a full stop: `"Univ of Nairobi"` is University of Nairobi. With a `max_distance` above 0.5 it applies none of the checks. `suggest()` applies none of the three, and `parse(correct_spelling=True)` has stricter limits of its own.

When no pack finds a match, the result comes from the pack with the highest-scoring candidate, with that pack's reason. If no candidate has a score, a specific reason such as `filtered_by_constraint` comes before `no_candidates`. When the only candidates are names that the text misspells too much, such as Dubai for `"Mumbai"`, the reason is `weak_spelling_correction`. When they only share words with the text, as the United Nations for `"United Nations Volunteers"`, it is `partial_name`.

If one of the searches fails, for example on a damaged data file, and nothing matched, the status is `error` instead of `no_match`. The reasons say what failed, such as `store_error`, and `result.candidates` keeps the near misses. A match found by the other searches stands.

The three outcomes of a complete search map directly to `result.status`:

- `resolved` — one clear winner above threshold with sufficient gap
- `ambiguous` — multiple candidates above threshold, gap too small, or a name that bodies in many countries have, such as "Ministry of Commerce", without the country of the candidate in the context
- `no_match` — no candidate above threshold, a correction of text that is too short, only part of a name, another word, number or direction than the name has, or sentinel blocked

```python
import resolvekit as rk

# Resolved: single clear winner
rk.resolve("Germany").status       # resolved
rk.resolve("Germany").match_tier   # exact_name  ("Germany" is a name, not a code)
rk.resolve("Germany").score   # ≈ 0.95

# Ambiguous: two Congos, similar score
rk.resolve("Congo").status         # ambiguous
rk.resolve("Congo").is_ambiguous   # True

# No match: unknown input
rk.resolve("zzznotacountry").status  # no_match

# No match: two wrong letters in eight
result = rk.resolve("Belatrsu")
result.reasons                     # (ReasonCode.WEAK_SPELLING_CORRECTION,)
result.candidates[0].entity_id     # country/BLR

# No match: one word of an agency's name
result = rk.resolve("Aviation")
result.reasons                     # (ReasonCode.PARTIAL_NAME,)
result.candidates[0].entity_id     # org/oecd:agency:HRV:29
```

## Prominence-based tiebreaking

*Added in v0.1.3.*

When two candidates have similar feature scores, a prominence difference in the data can tip the decision toward resolved. "Paris" without context would otherwise tie or produce ambiguity between Paris, France and Paris, Texas; with the remote geo data loaded (admin1 through cities), the city-level prominence score — the number of Wikipedia and other Wikimedia pages about the city, or an estimate from its population — gives Paris, France a gap wide enough to resolve cleanly.

This only affects cases where one candidate is substantially more prominent than the rest. Names whose candidates still score close together — "Congo" (two countries, at 0.941 and 0.934), "Springfield" (many US cities with no dominant one) — stay `AMBIGUOUS` regardless. The behavior is:

- **Dominant entity beats obscure peers** — bare "Paris" resolves to Paris, France with remote geo data; bare "Sudan" resolves to the country, not Sudan, Texas (even with bundled data).
- **Genuinely ambiguous names stay `AMBIGUOUS`** — prominence doesn't force a wrong answer; it only resolves when the gap is real.

!!! note
    Prominence-based resolution of city names requires the remote geo data packs. Download each pack once, for example with `rk.download("geo.cities")`, or all of them with `rk.download_all()`. `geo.cities` is enough for cities. Those that are also administrative areas, such as Paris and Munich, are in it too. Country-level prominence is part of the bundled data.

## The explain() scorecard

`result.explain(verbosity="full")` returns a `Scorecard` you can render as text. It shows the normalized query, the match tier, score, reason codes, and which sources contributed:

```python
import resolvekit as rk

result = rk.resolve("United States")
scorecard = result.explain(verbosity="full")
print(scorecard.as_text())
```

```
Resolution Scorecard
============================================================
Query: "United States"
Normalized: "united states"
Status: RESOLVED
Entity: country/USA
Score: 95.5%
Reasons: exact_name_match
Primary Source: geo_exact_name
Pack: geo
Match Tier: exact_name

Match Details:
----------------------------------------
  Sources:
    - geo_exact_name on name.canonical (score: 1.000)
      matched "united states"
    - geo_fuzzy on fuzzy (score: 1.000)
      matched "united states"
  Key Features:
    query_len: 13
    exact_name_hit: Yes
    fuzzy_edit_sim: 1.000
    ...
  Why this match:
    - matched name "united states" exactly
    - very close edit-distance match
```

`"United States"` resolves at 95.5% via `exact_name` rather than 97.4% via `exact_code` because the input matched a name, not a code. The score is high but not as high as submitting `"USA"` directly.

If `min_tier` or a type preference changed the outcome, a "Rule Applied" line names the rule, the entities it refused or chose, and the result. The rest of the scorecard describes the decision before the rule. For a text without a match that is a stored code or short name, such as `"BiH"` or `"usa"`, the line says that it is read as one only in capitals.

Verbosity levels are `"minimal"` (the decision: status, entity ID, score, and the other lines above "Match Details"), `"standard"` (adds sources, constraints, features, evidence, and alternatives), and `"full"` (adds trace events and timing).

## Why results are deterministic

Resolution produces the same output for the same input, every time, without a network call. The pipeline is:

- **Fixed data** — resolution runs against bundled SQLite files that don't change unless you explicitly download an update.
- **No LLM** — there's no language model in the pipeline. Candidate generation is exact lookup + edit-distance arithmetic; scoring is a calibrated linear model over a fixed feature set.
- **No stochastic components** — rapidfuzz and SymSpell are deterministic; SQLite FTS5 returns results in a stable order.

This makes resolvekit suitable for reproducible pipelines: the same CSV processed today and next month produces identical entity IDs as long as the data version doesn't change. The data version is available at `rk.default().info.data_version`.

??? abstract "Under the hood"
    For each domain pack, a `PipelineRunner` runs candidate generation, constraint application, feature extraction, scoring, and the decision. `ThresholdDecisionPolicy` implements the threshold + gap decision. The scorer gives each pack's candidates a score. For geographic data, coefficients fitted on labelled resolution outcomes put it on its final scale.

    `MultiPackRunner` holds the pipelines of a resolver, also when it has one pack. It runs each one independently and merges their results. For a query like `"Germany"`, the geo pack resolves it and the org pack finds no match; the geo result wins. If the pipeline of any pack that ran fails, the merged result has the status `error` and the reasons of the failed pack, because that pack could have held a better match.

## parse() and the same pipeline

`rk.parse()` is a separate entry point that runs this same linking pipeline once per entity span detected in free text, returning a score and character offsets for each match. See [Extract entities from text](../how-to/extract-entities-from-text.md) for usage.

## Next

[Scores](scores.md) — how to interpret the score and handle the `ambiguous` case in pipelines that need a single answer.

[Entities and modules](entities-and-modules.md) — what an `EntityRecord` contains and how bundled versus remote modules differ.
