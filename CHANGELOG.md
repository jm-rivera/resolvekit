# Changelog

## 1.0.1 (2027-01-02)

**Added.** `entities()`, and `Resolver.entities()`, list every entity of a type, such as `rk.entities("org.institution", to="name")`.

**Added.** `ResolutionResult.candidates_complete` is `False` when a result is ambiguous and `candidates`, which has at most ten, leaves out an entity that the text can mean.

**Added.** An open list of the small island developing States, that of the UN-OHRLLS: `group("SIDS", source="UN-OHRLLS")`. It has 57 countries and territories and gives no `GroupTermsWarning`. `group("SIDS")` still returns the 53 of the UN Statistics Division, whose terms do not allow redistribution.

**Fixed.** A record of your own with the name of a published group, such as "European Commission" or "NATO", is ambiguous with the group, as with any bundled record of another type. The group won, and `PreferTypes` could not change that. `parse()` no longer links such a name without the preference either. [Prefer your own records](docs/how-to/rebuild-a-resolver.md#prefer-your-own-records) shows how to take yours.

**Fixed.** Abbreviations such as "eu", "drc" and "fao" match in any case if the call has `entity_types`. Only codes such as "usa" did, and not with `entity_types=["geo"]`. With the types "geo" and "org" together, "slb" gives the Solomon Islands, as "SLB" does. It gave the company SLB. The docs said that `domain="org"` has this effect, and it does not.

**Fixed.** The repr of an ambiguous result says how many entities with exactly this name `candidates` leaves out.

**Fixed.** A name matches as exact with other spaces, accents, dashes and apostrophes than the stored one. Two spaces, tabs, a no-break space, accents as characters of their own (Unicode NFD, as in file names on macOS), and long dashes or a minus sign for a hyphen gave another score, and sometimes another record: "Small  Island Developing States" with two spaces gave a region of the UN data, and not the country group. "Japan Bank for International Co–operation" with a long dash gave no match. Places whose names differ only in the kind of apostrophe or dash now share the name, so "Sant’Antonino" is ambiguous with the large geographic packs, as "Sant'Antonino" was.

**Fixed.** A general word no longer stands for a longer name of your own records. "foreign companies" gave a record "Foreign, Commonwealth & Development Office", and "foundations" a record "Foundation for Innovative New Diagnostics". The plural "companies" was left out like the legal form "Company", and still is if the rest is a whole name, as in "Microsoft companies". One word that only says what kind of body it is, such as "foundation", now gives no match, with the name in `candidates`. The start of a name, such as "Nairobi" for "Nairobi County Hospital", still matches.

**Fixed.** "US of A", a stored name, matches the United States. It gave no match.

**Fixed.** "EC." with a full stop lists the European Union beside Ecuador, as "EC" does.

**Fixed.** Initials in brackets are read as an acronym only if they stand for enough words of the name. A letter for "and" or "of" counts only if at most one other word has no letter. "DAC" was an acronym of "more advanced developing countries and territories, unallocated by country (DAC)" in the catalogue `development_finance`.

**Fixed.** A result without a match has the tier `exact_name` only if the whole text is a name. "UN agencies in Kenya" had it for "UN agencies", and the candidate had the score 0.95, which is now 0.92.

**Data.** The UN Secretariat has its French name with the accent, "Secrétariat des Nations Unies".

**Data.** `Group.history()` gives the day of joining of more members. In OPEC, 12 of the 16 periods had no `valid_from`, and 4 have none now. In the Commonwealth, 31 of 60 had none, and 1 has none now. Every member of the African Union, the Alliance of Sahel States, the Andean Community, the Arab Maghreb Union, the CPLP, the GCC, the OECS, RCEP and the SCO has one. `members()`, `contains()` and `as_of=` answer as before.

## 1.0.0 (2027-01-02)

[How to upgrade to 1.0](docs/how-to/upgrade-to-1.0.md) lists what to change in code and files written for 0.1.

**New matching.** One matcher reads the names of every loaded domain and makes one decision. It reads a text as a name and the places around it, puts a price on each difference, and answers only if one name remains. It replaces the pipeline of retrieval, scoring and thresholds that each domain had. [How resolution works](docs/explanation/how-resolution-works.md) describes it. Calls, arguments and results keep their form.

- On the 49,456 labelled texts of `compare_matching`, 33,994 get the right answer, where 32,043 did. 613 get a wrong one, where 553 did. The labels count a second record of the same body as wrong.
- A place can have its country, state or region beside it, as in "Tokyo, Japan" with the module of cities. If the name and the area disagree, there is no match.
- Names with a missing, added or reordered word match more often, as in "Ministry of Affairs Foreign, Denmark".
- A misspelt name matches if it leaves one likely name. One wrong letter is allowed in words of up to four letters, and two in longer ones. Some short misspellings that matched give no match, such as "Swed" and "Nigera", and list the likely names.
- A text that is part of a name, such as "Samsung" or "Goldman", gives no match and lists the names.
- Nationalities, such as "Brazilian", no longer match a country, unless the country has the word as a name.
- A company or surname that the data lacks is no misspelling of a stored name. "Nestlé" gave Neste, and "Pearse" gave Iran.
- A name of general words is not that of another country than the one in the context: "National Science Foundation" with Sri Lanka gives no US agency.
- Every `no_match` lists the closest names in `candidates`, with the reason that each was refused.

**Changed behaviour.** `score` has another scale. A code has 0.97, an exact name 0.95, and an inexact match 0.75 to 0.92. The score of a `no_match` is `None`. A limit that you set for `result.score` or `min_score=` needs another value.

**Changed behaviour.** The matching methods in `resolvekit.capabilities` describe names and no longer steps. `ExactMatching()` accepts codes, and names with the words of the text. `FullTextSearch()` adds names with more or fewer words, and `FuzzyMatching()` names that are misspelt or lack their accents.

**Removed.** What only the old matching used:

- The classes and fields that described its steps: `RetrievalSummary`, `FeatureVector`, `FeaturesV1`, `ConstraintOutcome`, `ConstraintSummary`, `Severity`, `GenerationContext`, `retrieval`, `features` and `constraint_outcomes` of `Candidate`, `key_features` of `CandidateSummary`, `constraints` and `key_features` of `CandidateScorecard`, and `generation_ms` of `PipelineTiming`. The reasons of each candidate are in `result.explain()`.
- The reason codes `ACRONYM_MATCH`, `ACRONYM_MATCH_AMBIGUOUS`, `PARENT_CONTEXT_TIEBREAK`, `HIERARCHY_PREFERENCE_TIEBREAK`, `CONTEXT_PARENT_CONFLICT`, `CONTEXT_COUNTRY_CONFLICT` and `AMBIGUOUS_INCOMPLETE_EVIDENCE`, and `MatchTier.ACRONYM` and `MatchTier.FALLBACK`. An acronym is an exact name, and `min_tier="acronym"` raises `ValueError`.
- The trace events `QUERY_NORMALIZED`, `CANDIDATES_GENERATED`, `CANDIDATES_MERGED`, `FEATURES_EXTRACTED` and `SCORED` of `EventType`, and `threshold`, `threshold_scope`, `early_accept` and `fuzzy_reranking` of `DomainProfile`.
- The scoring model in `resolvekit.calibration`, with `label_examples(include_features=...)`. Curves that turn scores into probabilities stay.
- `build_symspell_dictionary()` and `include_symspell` in `resolvekit.builder`, the spelling dictionaries in the packs, and the dependency `symspellpy`.

**Changed behaviour.** `suggest()` offers fewer wrong names:

- Well-known places come first among many names with the same start. With the cities loaded, "Lon" left out London.
- A name with its code, as in "Germany (DEU)" and "KEN - Kenya", is read as `resolve()` reads it. "Germany (DEU)" gave only the German Democratic Republic.
- The name of a town that the data does not have is no longer read as the misspelt start of another name, or as a name with two typos. "London" gave the world, and "Paris" Pakistan. Some misspelt starts of names that are also towns, such as "Brai" for Brazil, give nothing until the next letter.
- The acronym of a body of one country comes before places whose name starts with the same letters only if `resolve()` reads it as that body, as it does "CIDA". "Fin" left out Finland and listed ministries of finance.

**Changed behaviour.** Fewer texts are read as a code when `from_system=` is not given:

- A number matches no country. `resolve("840")` gave the United States, and now needs `from_system="iso_numeric"`. A number does not say which list it is from: 112 is Belarus in ISO 3166 and the United Kingdom for the IMF, and 74 of the OECD's 179 recipient codes gave another country. The warning of `bulk()` and `result.explain()` say that a number needs its system. `suggest()`, `snap()` and `groups(member=...)` have no `from_system=`, so give them a name or an ID. The codes of your own records still match. Those that you add to countries and other places match as `iso_numeric` or in a system that is read without `from_system=`, as before.
- The codes of radio (ITU), railways (UIC) and barcodes (GS1) match only with their system. "ARS" gave Saudi Arabia and "RC" China. "NIG" is Niger and "NGR" Nigeria, as in the Olympic codes. They were ambiguous.
- The acronym of a national agency needs the country if the full name does. "MAG" gave the Ministry of Agriculture of Ecuador, and is now ambiguous until `context=` has the country. So are 67 others, such as "MOPC" and "DOE". "USDA", "GIZ" and "HMRC" match as before, and so do six that only one agency has, such as "HHS".
- "ROC" gives no match, with Taiwan as the candidate. It was also the code of the Russian team at two Olympic Games. "Taiwan (ROC)" and "R.O.C." match.
- "TAF" and "Art" no longer match the Technical Assistance Facility and Artigiancassa.

**Fixed.** A country name with its code beside it is read as that country: "Sudan (SUD)" gave South Sudan, whose French name begins with "Sud". A code without brackets counts too, as in "Thailand, TH". With a code that does not belong to the country, such as "Sudan (SU)", there is no match.

**Fixed.** The acronym in brackets behind the name of a ministry or agency no longer overrides the country in the context. "Ministry of Economy and Finance (MEF)" with Cambodia gave the ministry of Italy, and is now ambiguous. "EPA" and "Census Bureau" with the country Ghana no longer give the agencies of the United States.

**Fixed.** A town called after its state, with "City", is no longer read as the state when the data has the town: "Iowa City, Iowa" gave Iowa. A county or district beside its own short name, such as "Victoria County, Victoria", is the county and not the town.

**Fixed.** The ISO 3166-2 codes of the provinces of Iran are the current ones. ISO has given most of the old codes to other provinces: "IR-07" was Tehran and is Fars. Lankaran District has `AZ-LAN` and the city of Lankaran `AZ-LA`. A district of Argentina has its name, Veinticinco de Mayo, in place of a vandalized one.

**Fixed.** `to="iso2"` gives only codes of countries. It gave "GB-LND" for London. The ISO 3166-2 codes of cities and provinces are in the system `iso3166_2`, so `to="iso3166_2"` and `from_system="iso3166_2"` read them.

**Faster start.** The package has an index of the names in its default data, and each of the six large geographic packs comes with one. From the import to the first answer takes 0.5 seconds on a new machine and 0.3 seconds later. Other data, such as your own records, are indexed when first used, and the index is kept in the cache directory. The downloads of the large packs are 325 MB in all.

**Data snapshot 2026.12** covers 263 country, territory and historical records. All 249 current ISO 3166-1 entries have alpha-2, alpha-3 and numeric codes. Twelve territories moved from `geo.admin1` to `geo.countries`. We replaced 64,865 geographic ID placeholders with language-tagged names across admin1–5 and cities. We added 5,158 administrative records, restored 83 Greek and three Yemeni parent links and supplied 4,825 city Wikidata codes and 4,431 missing coordinate pairs. We also linked 2,190 previously unanchored admin1–4 records to verified ancestors and removed four self-links. The snapshot also restores seven search keys and recomputes country and regional prominence. See the [reconciliation inventory](scripts/data_maintenance/snapshots/README.md) for sources and qualifications. Country names now include Swahili and use CLDR 49 and updated GeoNames and Wikidata aliases.

**Towns.** `geo.cities` has 74,102 more towns with 1,000 people or more, from [GeoNames](https://www.geonames.org/) (CC BY 4.0), so that it has 192,423 places. Each is linked to its district, province or country. 49,229 have a Wikidata ID, and the others one such as `geonames/1791079`. The module takes 320 MB on disk with its index of names, instead of 203 MB.

**Geography and groups** now include 86 World Bank high-income economies and 43 least developed countries after Lao PDR's graduation. Czechoslovakia, East Germany and Yugoslavia have dated regional and UN memberships. M49 searches ignore political links between countries to avoid counting overseas territories in two regions. The OECD DAC source lists, government names, geographic regions and data sources have been refreshed.

**Changed behaviour.** `augment()` no longer drops or replaces values of your rows without telling you:

- With `link_on=["code", "name"]`, a row with a code that no entity has linked by name to an entity with another code, and replaced its values. It now counts as unmatched, so `on_miss` applies. That includes a row with the right name and an outdated code that the data does not know, such as "ROM" for Romania. `link_on=["name"]` still links it.
- Rows that link to one loaded entity and differ in a code or an attribute raise `RecordsError` with the code `conflicting_values`. The last code and the first attribute were kept. A table with one row for each country and year loaded before and now raises, so keep one year or give each year a column.
- It warns when it leaves out a row that `on_miss` does not ask to leave out, such as a row whose name two entities have.
- A code that an earlier `augment()` replaced no longer links a row by itself. A new record with a code that once belonged to another entity was merged into that entity, and is now a new entity with `on_miss="mint"`, with a warning. To link late rows with the old code, add a second key, as in `link_on=["code", "name"]`. The old code finds the last entity that had it until another one gets it.
- With an ID column, it warns when a code links a row to an entity with another ID and another name, and `errors` in the report names the row. A new record with a reused or mistyped code replaced the values of the old one without a message. The row still links, because a record can change its name and keep its code.
- It warns when a row gives its entity a code that another entity has, and `errors` in the report has a message for each such code. A look-up of the code then raised `AmbiguousResolutionError`, and nothing had said why.

**Changed behaviour.** `on_ambiguous="best"` gives no value where nothing speaks for a candidate, and `bulk(to=...)` counts such rows in its warning:

- With a country in the context, it no longer gives the agency or party of another country. "Ministry of Health" with Kenya gave Azerbaijan's.
- It no longer gives an entity that one of your capabilities rejected, or one of two that they disagree about. The order of the capabilities decided.

**Changed behaviour.** An entry that you add to the blocklist also covers a text with a footnote mark, "the" or brackets and dashes around it. With "Chad" blocked, "(Chad)" and "The Chad" gave Chad. "<NA>", which pandas writes for a missing value, is blocked by default. It gave Namibia.

**Changed behaviour.** `parse()` no longer links words that are also the name of a small place, such as "House", "Street" and "english" with the module of cities, and "global" with the default data. It links such a place where the text gives its area, as in "House, New Mexico". Numbers such as "1", the name of a district, and "State Department" in "Washington State Department of Commerce" do not link either, and "QC" in "Montréal, QC" is not Quezon City.

**Changed behaviour.** `parse()` no longer links words of other languages that are also the name of a country. Russian "того" gave Togo, German "Mann" the Isle of Man, Spanish "gana" Ghana, Italian "nato" NATO, and Arabic "مالي" Mali in "قضية فساد مالي". Most of the names link with their capital, as in "Того". "CAN" in a French or Spanish sentence gives Canada only in brackets, and "(CAF)" near a word of football gives nothing. In a list of codes, such as "USA, CAN, MEX", both are countries. `from_records()` names such as "Mann" still link. Acronyms of agencies and funds that mostly mean another body, such as "EDF" and "RCN", do not link, and their full names do.

**Fixed.** `snap()` and `suggest()` read a name before a footnote mark, as `resolve()` does. `snap()` gave None for "Republic of Slovakia (a)", and `suggest("France (1)")` gave only a fund of the Inter-American Development Bank.

**Fixed.** `unnest()` has the entity, score and tier of a row that `on_ambiguous="best"` settled. They were missing, while `to()` and `add_columns()` had the value. The status is still `ambiguous`.

**Fixed.** `Candidate(accept=...)` raises `ValueError` for anything but `True` or `False`, also for 1 and 0. The text "false" counted as true.

**Added.** If the time runs out while a method of a capability is running, `result.explain()`, the hint of `ResolutionTimeoutError` and the log name the method and how long it took.

**Fixed.** An empty country or attribute in the context means the same for `resolve()` as for `bulk()`: no filter. `{"country": ""}` and NaN raised `ValueError`, and `{"attributes": {"district": ""}}` matched nothing.

**Changed.** In `bulk()`, a column of `entity_types` or `parent_ids` can have one text in a cell, such as "geo.city". Each cell had to be a list.

**Changed.** The reason of a row whose context cannot be read, such as the country "N/A", is `invalid_context`. It was `internal_error`. `result.explain()` says what is wrong with it.

**Changed.** `bulk()` names the position and the column of a value that is neither text nor a number, and says how to convert a PyArrow array, a pandas `Index` and a pandas array. If an attribute filter leaves out a record, `result.explain()` says which value the record has.

**Changed.** The error for the context key `languages` says to leave it out, and the one for `confidence_threshold` says to compare `result.score`. The [upgrade guide](docs/how-to/upgrade-to-1.0.md) covers loops over `known_groups()`, the renamed `confidence` column, and organizations in a resolver with only the `geo` domain.

**Changed behaviour.** `parse()` links fewer parts of longer names:

- "ETH Zurich" gave Ethiopia.
- "St Vincent's Hospital" gave Saint Vincent, "Beth Israel Deaconess Medical Center" Israel, and "Swedish Institute of Space Physics" the Swedish Institute.
- "Northern Cyprus" gave Cyprus, which `resolve()` does not.
- "Nueva Jersey" gave Jersey and "Nuevo México" Mexico. The Spanish, French, Portuguese, Italian and German names of some other areas are left out too, such as "Colombie-Britannique".

**Fixed.** "Peoples' Republic of China" and "People Republic of China" give China. `parse()` gave Taiwan for both, and `resolve()` was ambiguous for the second. `parse()` also gave South Korea for "Democratic Peoples' Republic of Korea", which is North Korea.

**Fixed.** The short name of a company is found before a footnote mark in brackets, as in "Cummins (1)". So is a former name beside the one of today, as in "Ceylon (now Sri Lanka)" and "Burma, now Myanmar".

**Fixed.** Countries have about 1,200 more names: those in traditional Chinese, such as "美國", formal names in German, Italian, Japanese and Portuguese, more names in Swahili, "عمان" for Oman, and former names such as "Tanganyika" and "Perse". `to="name:zh:Hant"` gives the traditional name of a country. `to="name:zh"` still gives the simplified one.

**Fixed.** Continents and the sub-regions of UN M.49 have names in the eleven languages of the country names (Antarctica, which is also a country record, in eight), such as "Afrique occidentale" for Western Africa. "南アメリカ" (South America) gave South Africa, and "Ostafrika" gave Costa Rica.

**Fixed.** "Papal State" is no longer a name of Vatican City, so "Papal States" gives no match.

**Changed behaviour.** England, Scotland, Wales, Northern Ireland and some other parts of one country, such as the Azores and Okinawa, are linked to it. `country="GB"` in the context keeps England, which it left out, `country_code` of the record is `"GB"`, and `within("United Kingdom")` lists it. So `within("EU")` without an `entity_type` lists parts of its members too, such as the Azores. Pass `entity_type="geo.country"` for the countries alone.

**Fixed.** Ministries and offices of donor countries have 340 more names in Spanish and French, such as "Ministerio de Hacienda" for Spain and "Ministère de l'Europe et des Affaires étrangères" for France. A name that several countries use needs the country in the context, as "Ministry of Finance" does.

**Fixed.** 73 data sources that belong to a government, such as "UK Office for National Statistics", have the `country_code` of their country.

**Changed.** The name of Saint Martin is "Saint Martin (French part)", and its names in French, German, Italian, Spanish and Swahili say so too. The shorter name also means Sint Maarten, and was ambiguous when read again.

**Fixed.** Names with a French or Spanish article, such as "la France", "les États-Unis" and "Kenya (le)", with "(country)" behind them, as in "Micronesia (country)", and with an exclamation or question mark, such as "Kenya!", are found. "NO!" is Norway, as "NO" is. `suggest()` finds a name of two or three words in another order, such as "States United".

**Fixed.** A result with the reason `no_candidates` has no candidates. The reason is `weak_spelling_correction` when the text has too many wrong letters for the names listed, as in "Mumbai" with Dubai, and `partial_name` when the names listed only share words with it, as in "United Nations Volunteers" with the United Nations.

**Fixed.** `snap()` reads "3.0" as "3", which is how pandas writes a column of whole numbers with a gap as text. It gave None.

**Fixed.** `assert_no_regressions()` fails when a case that had no answer gets a wrong one, and `regressions` counts it.

**Fixed.** If `rerank()` takes out a candidate with `None`, the candidates after its `candidate_limit` are left out too. `suggest()` showed them. Set a high `candidate_limit` on a class that filters.

**Fixed.** `resolve()` and `bulk()` find a stored name behind an asterisk, a dagger or a raised digit at its end when the text as typed has no exact match. With organizations loaded, "Egypt*", "Peru*", "Mexico*", "South Korea*" and "Indonesia*" were ambiguous between the country and an agency. A code does not count, so "KEN¹" and "CO²" still give no match. `Corrections` for the text as typed come first, and then those for the text without the marks. "Congo (the) *" gave DR Congo and is now ambiguous, as "Congo (the)" is.

**Fixed.** `resolve()` no longer takes part of a longer name for the name of another record. "Middle East, North Africa, Afghanistan & Pakistan" gave the World Bank's group without high-income countries, and "East Asia and Pacific" gave the like.

**Fixed.** Fewer corrections give another record. "北塞浦路斯" and "北キプロス" (Northern Cyprus) gave Cyprus, and "UN DPO" the UN Development Coordination Office. They give no match. "Servië" gave a Peruvian agency and gives Serbia.

**Fixed.** The World Bank's "Latin America & Caribbean" is a name of the UN region Latin America and the Caribbean. It gave the OECD's code for regional aid when only places were loaded. "Western Europe" is no longer a name of Northern, Southern and Western Europe, so `parse()` for regions does not link it there. The Japanese names of Åland and North Macedonia and the short Arabic name of Czechia are added. The Japanese one of Åland gave Poland.

**Fixed.** `group()`, `groups()` and `within()` ignore "the", words for members and a space in an abbreviation. "the EU", "ASEAN members", "members of ASEAN", "OECD countries" and "G 7" gave an error, while "NATO members" worked. The names that `GroupNotFoundError` suggests are now found with and without these words.

**Fixed.** `suggest()` puts the country whose ISO code is typed in capitals first. "CHE" offered Czechia, "GB" Guernsey and "ZAF" nothing. Other codes count where `resolve()` reads them.

**Fixed.** `suggest()` warns when it runs out of time. It gave a short or empty list without a sign. It uses the scores of a reranker that answers late, because it has waited for them. It dropped them.

**Fixed.** `rk.reset()` lets the module-level calls that other threads have in progress finish, and the last one closes the resolver. Some of them raised `ResolverClosedError`.

**Changed.** The log has the traceback of a failed capability once for each class of error, and one line for each later failure.

**Changed behaviour.** A company with a legal form of another language is no match, and the stored company is a candidate. "Merck KGaA" gave Merck & Co., Inc., which is another company, and "Siemens Ltd" gave Siemens AG. Forms of one language still stand for each other, so "Canon Ltd" gives Canon Inc., and so does any form for a name stored without one, as in "Danone Ltd". This applies to your own organizations too: a record "Danone SAS" no longer matches "Danone Ltd" or "Danone NV".

**Fixed.** The letters of a legal form no longer allow more typing mistakes in the name before it. "AIC Inc" gave AGC Inc.

**Fixed.** `country_code` was `None` for companies and national agencies. It has the country that a company is registered in, or the donor country of an agency. `country` in the context still does not leave out companies.

**Fixed.** "3M", "AT&T", "BP", "HP", "Amazon", "PepsiCo", "Parker Hannifin" and other short names of companies are found. So are legal forms in full, such as "Siemens Aktiengesellschaft" and "SAP Societas Europaea", and a class of shares, as in "Alphabet Inc. (Class A)". `parse()` does not link "3M", "BP", "HP" and "Amazon", which mostly mean something else in a sentence. It links "3M Company", "BP P.L.C." and names in your own data.

**Fixed.** The codes of US parties in the data of the Federal Election Commission are no names. "TEA" gave the Tea Party, and "ACE" and "NON" gave parties too. They still match with `from_system="fec:party"`.

**Fixed.** Countries have 215 more names. They are names that the UN, Unicode CLDR, the World Bank and other publishers use, such as "Lao" and "Pitcairn Group of Islands", and names in Russian, Portuguese and Arabic. "Turkiye" is one of them, so it is no longer marked as a spelling correction. A name of up to three letters matches with a capital, as in "Lao", and not in small letters. `resolve()`, `bulk()` and `snap()` read "Is" at the end of a name as "Is.", as in "Cook Is" and "Marshall Is".

**Fixed.** `suggest()` no longer offers Türkiye for "ES" or Bermuda for "at". The stored names "estroict de Sibyle", "Atlantic/Bermuda", "ISO 3166-1:AN" and 12 more labels, old spellings and names of other things are gone.

**Changed.** The two records of the G7 are one, `groups/G7`. The ID `GroupOf7` gives it. `suggest("g7")` showed both.

**Fixed.** The context keys `country` and `parent_ids` both apply when a call has both. With `country="KE"` and the parent Western Europe, "France" matched, because one of the two was enough.

**Fixed.** A `country` code that no loaded country has, such as "ZZ", matches no place. It switched the filter off, so "France" matched. The warning stays. "UK", "EL" and "UAE" now stand for the United Kingdom, Greece and the United Arab Emirates, and withdrawn codes such as "YU" for the country that had them.

**Fixed.** `resolve()` and `bulk()` find a country's name after a phrase such as "Republic of" when a full stop, comma or footnote mark follows. "Republic of Slovakia." and "Republic of Slovakia (a)" gave no match, and "Republic of Iran." was ambiguous.

**Changed behaviour.** Part of a name matches only if the missing words stand at the start or end of the name, and none of them is a direction. "Asian Development Fund" gave the South Asian Development Fund, and is now no match. Words may still be missing inside the name of a national agency when the context has its country. A text in which a word occurs more often than in the name is no match either, so "Sudan, South Sudan" no longer gives South Sudan. Two names of one entity, as in "Germany, Federal Republic of Germany", still match, unless another country has one of them, as in "Congo, DR Congo". "Corea", the Spanish and Italian word for Korea, no longer gives South Korea. This applies to `resolve()`, `bulk()` and `parse()` with the domains `geo` and `org`. Records with the domain `custom` have rules of their own.

**Changed behaviour.** A name that bodies in many countries have, such as "Ministry of Commerce", matches a national agency only when the context has its country. The bundled data has such a ministry for Thailand alone, so the name gave the Thai one for every country. It is now ambiguous, with the reason `ambiguous_without_country`, and `parse()` links it only beside its country, as in "the Ministry of Commerce of Thailand". Otherwise pass `context={"country": "TH"}`. Names of one agency only, such as "Department for International Development", still match, and so do names that you add with `augment()`.

**Changed behaviour.** `parse()` finds the forms of a name that `resolve()` reads. It missed many, and linked a shorter name in them: "Korea (Democratic People's Republic of)" and "Korea (North)" gave South Korea, and "Peoples Republic of China" gave Taiwan. They now give the country meant. So do "Congo, Democratic Republic of", and "Sudan, South" on a line or in a cell of its own. Names with "Intl", "Natl" and "Dept" are found too, and names without their "the", apostrophe or comma, such as "Tesla Inc.". This applies to your own records as well. `surface` has the whole form as written.

**Changed behaviour.** Cities and administrative areas are ranked on one scale, by the number of Wikipedia and other Wikimedia pages about them. The ranks since 0.1.3 put small places above large ones, so "Gainesville" gave the one in Virginia, and "Nanjing" gave a small place. Now "Cairo", "Lima", "Melbourne", "Manila" and "San Antonio" give the large city, where they were ambiguous. "Gainesville" and other names without one well-known place are ambiguous. `result.candidates` lists them. A country now wins over smaller places in more languages, so "Santa Elena" gives Saint Helena and "Granada" gives Grenada.

**Changed behaviour.** `within()` and `context` with `country` or `parent_ids` find the places of a country or province when the administrative areas in between are not loaded. "London" with `{"country": "GB"}` gave no match with only `geo.countries` and `geo.cities` loaded, and "Cambridge" inside Ontario gave none with `geo.admin1` and `geo.cities`. The downloaded packs hold the links of the areas that are in other packs. The direct children of a country are as before.

**Added.** Cities and administrative areas have 8,675 English names that they lacked, such as "Lombardy", "Tuscany" and "Andalusia", and 4,908 names in an official language of their country that belonged only to another place. "القاهرة" gives Cairo. Another 948 names add "City" to the name of a place, such as "Kisumu City".

**Added.** `geo.cities` has 12,812 cities that were only in the administrative modules, such as Paris, Munich and Berlin. They are found with only `geo.countries` and `geo.cities` loaded. IDs are the same in both modules. With both loaded, such a place has one record, with the type of the administrative area as before, and `within()` lists it for that type and for `geo.city`.

**Added.** Cities and administrative areas have 72,947 English names with a comma, such as "Cambridge, Ontario", "Abbeville, AL" and "Berlin, Germany". They match only as a whole. `parse()` links such a name once, to the place, where it linked "Berlin" and "Germany".

**Changed behaviour.** `resolve()` and `bulk()` read a place and its area, as in "Munich, Bavaria" and "Lyon, France". They look for the place inside the area, and correct its spelling only there. Most such texts gave no match, or a similar name elsewhere: "Boston, Massachusetts" gave Bolton. A known area that holds no such place gives no match.

**Fixed.** "HOUSTON TX", "Houston TX 77002" and "Ft. Worth, TX" are found. The code of a state or province of the United States, Canada or Australia after a name counts as in "Houston, TX", with or without a US postal code.

**Added.** Cities and administrative areas have 3,585 more names. Former names such as "Saigon", "Leningrad" and "Madras" are found, and so are provinces by their short names, such as "Kogi" for Kogi State. A city that has such a name and is nearly as well known comes first, as for "Lviv" and "Toyama". Pass `entity_types` to get the province. 36,513 places without coordinates have them now, such as Delhi, Moscow and Jakarta.

**Changed.** Brittany and 92 other first-level areas had two records, and have one. The old IDs, such as `nuts/FRH`, give the record that stays. "Bungoma" and "Nandi" gave an empty record of these Kenyan counties, and "Kongo Central" was ambiguous.

**Added.** `geo.admin1` has 74 more first-level areas, from Wikidata. Among them are the Kenyan counties of Nyeri, Murang'a and Kirinyaga, the counties that Norway restored in 2024, and the new provinces and regions of Algeria, Angola and Mali. With only `geo.admin1` loaded, "Nyeri" and "Murang'a" gave nothing. With the cities too, they still give the town, and `entity_types=["geo.admin1"]` gives the county.

**Fixed.** About 250 districts had no province, or a former one, and have a link to the present one. Among them are those of Western North and Oti in Ghana and of South Ethiopia. The former provinces of Vietnam are inside the ones that they joined in 2025, so their districts are found there too. In the new regions of Algeria, Angola, Mali and the Palestinian Territories, some districts and most towns still have only the former region or the country.

**Fixed.** Places in the modules of cities and administrative areas have the `country_code` of their country, without the modules in between. It was `None`, and a result showed no country if the area above the place was not loaded. About 120 have none, most of them former areas. A place in a territory with its own code, such as Puerto Rico, has that code, and `context={"country": "PR"}` finds it. With `"US"`, a place of a state with the same name comes first, so "San Juan" is ambiguous. `parent_ids` with a country also finds the places whose district is not loaded.

**Added.** 64 first-level areas that had no ISO 3166-2 code have it, such as the provinces of Nepal and the regions that Ghana created in 2019.

**Fixed.** Wrong names of areas: Saladin in Iraq was shown as "Diyala Governorate", Kayes in Mali as "Nioros Region", and two regions of Australia as "Australian Capital Territory" and "South Australia". Places in Puerto Rico and New Mexico with an accent had broken letters, as in "CataÃ±o".

**Fixed.** "Île-de-France" no longer gives Mauritius, whose name was Isle de France until 1810. More short forms match: "Solomon Isds" and the other names with "Isds" in UN Comtrade, "Micronesia (Fed. States of)", "IR Iran", "N. Ireland", "N. Mariana" and "Papua N. Guinea".

**Documented.** [Coverage of towns](docs/explanation/entities-and-modules.md#coverage-of-towns) says how many towns of each size `resolve()` finds.

**Changed behaviour.** A spelling correction does not change an abbreviation of up to three letters after a comma in the name of a place. "Cambridge, MD" does not find "Cambridge, MA". This applies to your own places as well.

**Fixed.** The name in capitals of a well-known place that is stored as an admin3 to admin5 matches, as in "KARACHI" and "MADRID". It gave no match, as for the name of a village that may be an acronym.

**Changed behaviour.** `suggest()` finds a name by the other forms that `resolve()` reads. "N Korea" suggested only South Korea, and "The Belize" nothing.

**Changed behaviour.** `snap()` gives the candidate that `resolve()` finds. It had rules of its own, and gave a candidate for words such as "united", "city" and "Bangkok". The list still decides between entities that `resolve()` cannot tell apart: "Virgin Islands" with one of the two in the list is that one, and "Embu" is the only record of yours in the list that has the word. A part of a name matches if a search finds it in no other loaded name, such as "Papua". A misspelling that `resolve()` does not correct, such as "Gbon" or "USSA", now gives `None`. Pass a `max_distance` above 0.5 for the closest candidate.

**Fixed.** `parse()` finds an Arabic name written without its hamza, as `resolve()` does. "اسبانيا" and "المانيا" gave nothing. It also finds names in the joined letters of text from a PDF. The parts of a name with decomposed accents are no longer read as a name of their own: "Secrétariat des Nations Unies" gave the UN, and gives its secretariat.

**Fixed.** `parse()` links Africa, Asia, Europe and the other continents when `entity_types` in the context names `geo.continent`. It never did. Without that it still leaves them out, and the guide now says so.

**Added.** `BulkResult.unnest()` has the column `match_reason`, with the reason code of each row. An answer from `Corrections` reads `capability_match`, or `capability_rejected` for a text marked `IGNORE`. Its `match_tier` is `exact_code`, as for a code in the text.

**Fixed.** `Corrections.to_csv()` keeps every column of the file that `from_csv()` read, such as the name of the reviewer. It wrote only the columns that `from_csv()` reads, so writing over the review file lost the others. A file of `Crosswalk.to_csv()` keeps its added columns too, with `chosen` in place of `entity_id`, and a note or context column added to it now counts.

**Changed behaviour.** The text of `UnknownCodeSystemError` and `UnknownOutputError` names what was probably meant, so that a log line shows it: "ISO3" and "alpha3" suggest `iso3`, and "country_code" suggests `iso3` and `iso2`. The names were only in `.hint`, or missing.

**Changed behaviour.** The errors of `augment()` give the values that were looked up beside the position of its row, as in `record 1 (name='Siemens Ltd'): No match for any link key`.

**Fixed.** A result with the status `error` prints its reason, such as `timeout`, and `Resolver.profile` can be pickled. The warning of `bulk(to=, on_error="warn")` counts the rows that ran out of time apart from other errors. The guide to cleaning a column recommends that setting for `timeout=`. It recommended `"null"`, which gives no warning.

**Removed.** `python -m resolvekit.evals check` has no `--baseline`. It required that every case passes, as `check` does without it, so it failed a report against itself. `compare baseline.json candidate.json` allows cases that failed before.

**Fixed.** Threads that share a resolver slow `suggest()` down much less. For a mix of texts on the bundled data, it stays at about 300 calls a second on 1, 4 and 16 threads. It fell from 275 to 81 and 47. The guide to deploying a resolver says which texts still lose speed, and when to use worker processes.

**Changed.** `resolve()` and `bulk()` take 10 to 20% less time for new texts, with the same answers.

**Fixed.** `print()` of an evaluation report or comparison lists the expected IDs that the data lacks, for which `assert_passed()` and `assert_no_regressions()` refuse it. The error for reports with different contracts names the arguments and a case, such as `min_tier`, in place of "options".

**Fixed.** `parse()` links "Island" as Iceland where common words around it are German, Danish, Norwegian or Swedish. It never did, unless the word was in capitals. Beside common English words it is still the ordinary word.

**Changed behaviour.** `parse()` links "réunion", "reunión", "reunião" and "riunione" only when they have a capital. In small letters they are the words for a meeting, and gave Réunion. "Niger Delta" no longer gives Niger.

**Changed behaviour.** A party name that many countries have, such as "Green Party", "Conservative Party" or "Democratic Party", matches only when the context has the party's country. All the parties in the data are of the United States or Puerto Rico, so these names gave the American party for every country. They are now ambiguous, with the reason `ambiguous_without_country`, and `parse()` links them only beside their country, as in "the U.S. Green Party". Otherwise pass `context={"country": "US"}`. The parties now have a `country_code`. Labels such as "Independent" and "Nonpartisan" follow the same rule.

**Changed behaviour.** "the States" and "States" no longer give the United States, which `parse()` linked in "the States agreed". "MetLife" is no longer a name of the MetLife Foundation. `resolve("MetLife")` gives the company Metlife, Inc., and `parse()` links nothing.

**Fixed.** The Federal Republic of Yugoslavia is found by its name in Arabic, Chinese, French, Italian, Portuguese, Russian and Spanish, and the UN refugee agency as "Alto Comisionado de las Naciones Unidas para los Refugiados". `parse()` linked "Yugoslavia", the older state, and "Naciones Unidas" in them.

**Changed behaviour.** "Garden City" no longer gives Singapore, and "Silla" no longer gives South Korea. "French Sudan" gives Mali. `parse()` read Sudan in it. "GRN" gives Grenada, and no longer the Green Climate Fund. "SEDATU" gives the Mexican ministry of urban development, and no longer the ministry of agriculture too.

**Fixed.** In your own records with the generic rules, a name with one wrong letter finds its record when others have similar names. "Hope Communiy Initiative" was ambiguous beside "Hope Women Initiative".

**Fixed.** A text with no match lists more of the names that it is close to. The candidates for "Netherland" and "Australi" left out the Netherlands and Australia. A text that begins with a name of several words lists the owner of that name, so "Kibera School, Nairobi" lists "Kibera School" with `domain="org"` too. A `rerank()` receives these candidates, and can choose one with a `Match`.

**Fixed.** A name with another letter after a number is another name. "Unit 6B" and "Phase 1b" were corrected to "Unit 6A" and "Phase 1a". "Nº" and "Mª" in your own records are also found as "No" and "Ma".

**Fixed.** With `FullTextSearch()` as the only capability, "Congo" is ambiguous, as it is with all of them. It gave DR Congo.

**Fixed.** `parse()` finds a name that a hyphen breaks at the end of a line, as in text from a PDF. "Niger-" before a line with "ia" gave Niger, and gives Nigeria. "Guinea-" before "Bissau" gave Guinea, and gives Guinea-Bissau. The hyphen can be part of the name or added by the layout, and the longer stored name wins. `surface`, `start` and `end` describe the text as written. At least two letters have to stand on each side of the hyphen.

**Fixed.** `parse()` finds a name whose stored form ends in an acronym in brackets when the text leaves the bracket out. "League of Arab States" and "Cooperation Council for the Arab States of the Gulf" gave the region Arab States, and "Arab Maghreb Union" gave nothing. The answer is the one that `resolve()` gives. The bracket has to hold the initials of the name or another name of the same entity.

**Changed behaviour.** `parse()` links all codes in a row of at least three different codes with only spaces between them. "KEN TZA UGA RWA BDI" gave Uganda alone. A row that holds a code of two letters has to fill a line or a bracket, or follow a colon. In any other place its codes link as they did before. As in a list with commas, a code in a row of countries is read as a country: "CAF" in "UGA CAF RWA" gave the Development Bank of Latin America, and gives the Central African Republic. Words such as "CAN", "IT", "DE" and "NOR" do not count in a row and do not link in it, so "FR DE IT ES" gives nothing. Every code that does not link in a row of at least three different codes is in `dropped_spans`.

**Fixed.** `parse()` no longer reads the letters of a currency sign as a name. "US$3 billion" and "$US 3 billion" gave the United States, though "A$" and "C$" gave nothing. "US $3 billion", with a space before the sign, still gives the country.

**Added.** More names of countries as published tables write them: "Afghanistan, I.R. of", "Iran, I.R. of", "St. Vincent & Grens.", "Venezuela, Rep. Bolivariana de", "Occupied Palestinian Territories", "Territoires palestiniens occupés", "Territoire palestinien occupé", "Sahrawi Arab Democratic Republic", "Kosovo (UNSCR 1244)", "Kosovo (under UNSC res. 1244)" and "Kosovo (in accordance with UN Security Council resolution 1244 (1999))".

**Added.** Kosovo has the ISO2 code `XK`, which ISO leaves to users. `to="iso2"` and `to="flag"` used to give no value for it. Puerto Rico has its FIPS 10-4 code `RQ`, with `from_system="fips104"`.

**Added.** The euro area of 19 and of 20 countries, as `group("EA19")` and `group("EA20")`. `group()` also finds "OECD members", and the regions of the WHO by names such as "WHO African Region" and "AFRO".

**Changed behaviour.** The IHME GBD regions include "South Asia" and "North Africa and Middle East", which are regions and super-regions. `group_of()` gave no region for 26 countries, such as India and Egypt. Two lists of the IHME now have these names, so some calls that gave the super-region raise `AmbiguousGroupError`: `group("North Africa and Middle East")`, with and without `source="IHME"`, `group("South Asia", source="IHME")`, `within("North Africa and Middle East")`, and "North Africa and Middle East" in `parent_ids` of `context=`. In `group()`, pass `source="IHME GBD regions"` or `source="IHME GBD super-regions"`, which have the same members. In `within()` and `parent_ids`, pass the ID `groups/IHME.SuperRegion.NAFME`.

**Changed behaviour.** `from_records()` raises `ValueError` when the records lack the column that `id=` or `aliases=` names, as it does for the other columns. It used to warn and leave the column out. A row with a blank ID still gives a warning.

**Fixed.** The documentation of `snap()` said that `max_distance` is the lowest score to accept. A match needs a score of at least `1 - max_distance`.

**Documentation.** The `Resolver` reference has `from_records()`, `augment()`, `parse()` and `parse_bulk()`. The guide to cleaning a column shows how to read cells such as "DRC (Goma)", and what "Micronesia" gives in a table of regions. The guide to codes lists codes of the UN, Eurostat and humanitarian data that match no country.

**Changed behaviour.** The Olympic codes "BUR" and "CHI" need `from_system="ioccountrycode"`. "BUR" was the ISO code of Burma and gave Burkina Faso, and "CHI" is the World Bank's code for the Channel Islands and gave Chile. `resolve()`, `bulk()`, `entity()` and `snap()` give no match, `parse()` no longer links "CHI", and `explain()` names the code system to pass. The rule is that an Olympic code does not match by itself if ISO 3166-3 or the publisher of a bundled list uses it for another place. Other Olympic codes, such as "GER" and "SUI", still match. `groups(member="CHI")` gives the groups of the Channel Islands. It raised `AmbiguousResolutionError`. `groups(member="BUR")` raises `EntityNotFoundError`. `group_of()` and `contains()` read "CHI" as the Channel Islands in the lists of the World Bank, without a warning about Chile. In other lists, "CHI" and "BUR" are not recognized, and the warning names the code system to pass. A name or code in your own data still counts.

**Fixed.** A pandas or Polars Series or a NumPy array inside `context={"attributes": {...}}` gives `bulk()` one value for each row, as it does for the other keys of the context. Every row accepted any value of the column, so a row could get the record of another country. An empty cell gives its row no filter on the attribute. A Polars expression can name a column there too. `resolve()` raises `ValueError` for a Series or an array. To accept any of several values, pass a list.

**Fixed.** `resolve()` and `bulk()` find your own records named "None", "Other", "Unknown" or "Not applicable". The blocklist refused these texts without a word about the record. Capitals and outer spaces do not count. Bundled agencies called "Other" are still left out, an alias such as "n/a" stays blocked, and so does a text that you add to the blocklist yourself, unless it is one of the default texts. `parse()` and `snap()` still give no record for these words.

**Fixed.** With `domain="org"`, `resolve()` and `bulk()` match the codes of your own records that hold punctuation, such as "KE/NGO/10007" and "SP.POP.TOTL". They gave no match without `from_system`.

**Fixed.** The error for a context key that your own records cannot use, such as `country`, names `attributes`, which filters them by a column of `attrs=`.

**Fixed.** `explain()` says why "BiH" and "usa" give no match: a code or short name is read as one only in capitals. The line is in `Scorecard.applied_rules`.

**Changed behaviour.** Outer spaces do not make another question in a review file or in `Corrections`. `to_review()` wrote one row for "NWDA" and one for "NWDA ". A file that gives the two different answers raises `ValueError`.

**Fixed.** `UnknownOutputError` lists the outputs in its message when none has a similar name, as for `to="region"`. The message named only the unknown output.

**Fixed.** The warning of `add_columns()` names the outputs "status" and "match_tier", which describe each row. It gave advice about `bulk()`.

**Fixed.** `Corrections.from_csv()` and `to_review()` raise `ValueError` for a file with a quotation mark that is never closed or is out of place, and name the line. The rest of the file was read as one cell, so the answers after it were lost.

**Changed behaviour.** `from_records()` and `augment()` raise `ValueError` for a JSON or JSONL file in which an object has a key twice, and name the key. They kept the last record or field and dropped the others. Recipes already refused such a file.

**Fixed.** The bundled data opens without a writable directory, as in a read-only container. If the cache directory cannot hold the database that combines the modules, the database is built in memory. It used to need the temporary directory, and `resolve()` raised `FileNotFoundError` without one. Modules larger than 64 MB together still need the cache or the temporary directory, as does every combination of modules with SQLite before 3.36.

**Changed behaviour.** `Resolver.from_bundle()` reads a bundle of up to 64 MB where it is and writes nothing. It used to copy the bundle to the temporary directory, and a worker that was terminated left the copy there, about 14 MB each. The checks are the same, and a file that changes while the bundle opens raises `BundleError`. The databases are read into memory, so a later change to the bundle, or its removal, does not reach the answers. `fingerprint()`, `snapshot()`, `augment()` and `variant()` read its files again and raise an error if they changed. A larger bundle is copied as before.

**Fixed.** `Resolver.from_bundle()` raises `BundleError` when the temporary directory is missing or full, and the message says how much space the bundle needs. It could raise `sqlite3.OperationalError`.

**Changed behaviour.** In pandas, a column of text has the same dtype whatever its values: `str` from pandas 3, and `string` before. This holds for names, codes and fallback lists in `bulk(to=)`, `BulkResult.to()`, `add_columns()` and `Resolver.to()`, for `unnest()` and for `group_of()`. The dtype was `object`, so a chunk without a resolved row had no type, and writing the chunks to one Parquet file failed. A missing value is now NaN or `pandas.NA`, where it was `None`: use `isna()`. The `score` column of `unnest()` is always `float64`. Columns of attributes keep the dtype `object`, as does a column in which `on_error="keep"` kept an input that is not text. Lists, tuples, dicts, NumPy arrays and Polars columns have not changed.

**Fixed.** `bulk()` does not read the context of a row whose text is blank, as for `None`. A blank text in a context column gives its row no value for that key. An empty cell in a column of countries used to stop the call, or, with `on_error="null"`, to remove the answer of its row.

**Changed.** The error for a context that cannot be used in one row, such as a text that names no country, gives the position of the row. The other rows are resolved if `on_error` is not `"raise"`, as before.

**Changed.** `BulkResult.unnest()` gives no `query_text` for a blank row, so the rows that `summary()` counts as `blank` are those with the status `no_match` and no `query_text`. An empty text or spaces used to stay there.

**Added.** Type checkers know the shape that `bulk(to=)`, `BulkResult.to()`, `BulkResult.unnest()` and `Resolver.to(...).bulk()` return: a pandas Series for a pandas Series, a list for a list, and so on. They were typed as `Any`. `BulkResult` takes the shape as an optional type parameter.

**Changed behaviour.** `resolve(to=)`, `resolve_id()`, `require_id()`, `snap()` and the same calls of `Resolver.to()` issue a `ResolvekitWarning` when the text was read by correcting its spelling: "'Germny' was read as Germany by correcting the spelling." Their output did not show it. `resolve()` without `to=` still says so in `is_spelling_correction`, without a warning, and `bulk(to=)` already warned once for all rows.

**Changed behaviour.** `suggest()` no longer fills the list with names that do not resemble the text. "sao t" gave Angola, Samoa and the United States after São Tomé and Príncipe, and "germny" gave Greece and Guernsey. A fuzzy match is now a misspelt name, or the misspelt start of a name or of a word in it. One typo needs at least four letters or digits, two need eight, or six in a whole name, and three need sixteen. If no such name is found, the list is empty. Misspelt formal and former names that match only as a whole, such as "Trasnjordan" for Jordan, are found too.

**Added.** Each `suggest()` result has `matched_name`, the stored name that the text matched. "holl" gives the Netherlands with `matched_name="Holland"`, so a search box can show why an entity is in the list.

**Fixed.** A resolver no longer reports "SQLite artifact changed since verification" when another environment installs resolvekit. uv links the files of a wheel into each environment, which changes the time that the system keeps for the file and not its content. Opening a resolver or taking a snapshot at such a moment used to raise `ValueError` or `FingerprintError`.

**Changed behaviour.** `snap()` returns the candidate that the query equals, without a look-up. `snap(query="Congo", candidates=["Congo", "DR Congo"])` gave "DR Congo", and `snap(query="Other", candidates=["Germany", "Other"])` gave `None`. Letter case, spaces, full-width letters, quotation marks around the text and the form of an apostrophe or dash do not count. Of several equal candidates, an identical one is returned, or else the first. A candidate that is the ID, a code or a name only of entities outside `domain` or `context` still gives `None`. With `to=`, the answer is `None` when the candidate names no entity or several.

**Fixed.** `snap()` no longer gives another candidate for a text that an ambiguous candidate can mean. The entities of an ambiguous label were left out of the decision. "The Congo" with `["Congo", "DR Congo"]` gives `None`, as does "Congo-Brazzaville".

**Fixed.** `"NA"` in the candidates of `snap()` is the ISO code of Namibia. It was left out as a missing value. `None` and NaN are still left out, and `"NA"` as a query is still a missing value unless a candidate equals it.

**Fixed.** `suggest()` finds Arabic names typed without the hamza of an alef, with ه for ة, with ي for ى or ئ, or with و for ؤ. "افغ" gave nothing, and gives Afghanistan. `resolve()`, `bulk()` and `snap()` treat these letters as they treat a missing accent. "المملكه العربيه السعوديه" gave no match, and gives Saudi Arabia with `is_spelling_correction=True`.

**Fixed.** `suggest()` reads full-width letters as ordinary ones when the text as typed gives no literal match. "ＵＳＡ" gave nothing, and gives the United States.

**Changed behaviour.** `suggest()` puts entities that no longer exist after the others with the same `match_class`. "ge" gave the German Democratic Republic third. They still come first when their whole name is typed, and before names with more wrong letters. This holds for your own records with a `valid_until` in the past too.

**Changed behaviour.** `to="name:ko"`, a language that no loaded name has, raises `UnknownOutputError` with the languages of the loaded names, in every call that takes `to=`. `suggest()` and `bulk()` gave `None` for each row, and `resolve()` raised `OutputMissingError`. In a list with another output, such as `["name:ko", "name"]`, such a language counts as no value. `EntityRecord.to()` still gives `None`. For a locale such as `"name:fr-FR"` or `"name:zh-Hans"`, the hint of the error gives the token to use.

**Changed.** Pickling or copying a `Resolver` raises a `TypeError` that says what to do: open the resolver in each worker, or pass the path of a bundle. The error used to name a lock, and `copy.copy()` gave a second object with the same connections.

**Fixed.** An answer in a review file no longer changes its meaning without a word when its ID goes to another entity. `Corrections` keeps the name that the chosen entity had, from the `cand_` columns of the file. If the entity with that ID does not have the name, a warning names the row when the resolver opens, and `to_review()` flags the row with `capability_unknown_entity` and both names. The answer still applies until a person changes it. Capitals, accents and punctuation in a name do not count, and a label such as "(Kenya)" must still fit the entity. `to_review()` lists the candidates that matching finds in the new data, and keeps the chosen entity among them.

**Changed.** `to_review()` warns for records from `from_records()` without `id=`, because their IDs follow the row order. A bundle keeps this fact, in a new optional field of its manifest.

**Fixed.** `CorrectionsError` suggests an ID only for a text that is the code or the exact name of one entity. "CG" was read as the Democratic Republic of the Congo, "KR" as Kiribati and "DO" as Dominica, and they now give `country/COG`, `country/KOR` and `country/DOM`. An ID that is only spelt like another one gets no suggestion, and neither does a text that could mean two entities, such as "AU" for Australia and the African Union. The message names the file and `strict=False`.

**Fixed.** `to_review()` and `Corrections.to_csv()` write an apostrophe before a cell that starts with `=`, `+`, `-` or `@`, which a spreadsheet would run as a formula. `to_review()` and `Corrections.from_csv()` remove it. Columns that a person added are left as they are.

**Changed.** Candidates with the same name have their country, parent or type in brackets after it in a review file, such as "Ministry of Health (Azerbaijan)".

**Changed.** `Corrections.from_csv()` warns with the number of rows that have a note or text in an added column but nothing in `chosen`. It used to skip them without a word.

**Fixed.** `explain()` names the answers for "Congo" and "congo" when they disagree and "CONGO" therefore gets neither.

**Changed.** `bulk()` and the dataframe accessors warn with the number of rows that have no date in a column given as `as_of`. No date filter applies to these rows, as before. The date of a row without a text is not read. Blank text in such a column is no date. It used to raise an error.

**Changed.** The error for a date that cannot be read in a column given as `as_of` counts the rows and gives the position of the first. The remark about the World Bank's data years is left out unless a group is asked for.

**Changed behaviour.** `augment()` links a row by its name only to an entity whose dates overlap with those of the row. A clinic that opened on the day on which another one of its name closed was dropped, and is now a new entity with `on_miss="mint"`. With `on_miss="skip"` or `"error"`, the message names the entity whose dates do not overlap. A code links whatever the dates are.

**Fixed.** `from_records()` and `augment()` accept spaces around a date. The error for a year, or for a date with the year last, says how to write it.

**Changed.** The error of `RecordSource` for `entity_type="kind"` asks for `Column("kind")` or `EntityType("kind")`. `UnknownCodeSystemError` names the bundled module that has the code system, such as `org.channels` for `oecd:channel`. `UnknownOutputError` for `to="entity_id"` says where to read the ID.

**Changed behaviour.** `parse()` links the longer form of a name. "N. Korea" and "N Korea" give North Korea, "Guinea Bissau" gives Guinea-Bissau, and "Eq. Guinea", "Papua N. Guinea", "S. Sudan", "N. Ireland", "Czech Rep.", "Dominican Rep.", "S. Africa" and "EE.UU." give the place that they stand for. "N. Korea" used to give South Korea, "Guinea Bissau" and "Eq. Guinea" gave Guinea, and "S. Sudan" gave Sudan. An abbreviation that stands for several names gives an ambiguous mention. After "N", "S", "E" or "W", with or without a full stop, and after "Eq.", a name that is not stored in full gives nothing, as in "N. Nigeria". "Korea, Dem. Rep." no longer gives South Korea.

**Changed behaviour.** `parse()` links a code of two letters only where the text shows a code: beside a name of the same country, as in "Senegal (SN)", or in a list of at least three codes, as in "Members: FR, DE, IT". There it now finds every ISO 3166-1 code of two and three letters, so "France (FRA)" gives two links and "GBR, FRA and DEU" three. The exception is "NA", which gives Namibia only beside its name, because it mostly stands for a missing value. Codes that the data also stores as names, such as "KE", still link in a text without other words and alone in a table cell. "Chicago, IL" used to give Israel, and "our IT team" Italy. These two are now in `dropped_spans`, with the reason `deny_list`. "US", "UK", "EU" and "UN" link in a sentence as before, and so do short names in your own records. In a list of countries, "AU" is Australia and no longer the African Union.

**Changed behaviour.** `parse()` no longer reports names that agencies of several countries share, such as "police", "central bank" and "Ministry of Health", unless `context=` leads to one of them. Most of them used to give ambiguous mentions. They are in `dropped_spans`, with the reason `deny_list`. It also no longer links an agency that is listed under the name of its country.

**Fixed.** `parse()` finds nothing in web addresses, e-mail addresses, domain names and file paths, also in Cyrillic and Arabic script. "https://en.wikipedia.org/wiki/Chad" used to give Chad. An organization whose whole name is a domain name still links. Hashtags and handles work as before.

**Fixed.** `parse()` finds names that hold a soft hyphen, a zero-width space or another character that is not seen, and names in full-width letters. `start`, `end` and `surface` refer to the text as you passed it.

**Fixed.** `parse()` no longer finds a country in the Chinese and Japanese names of languages, such as "日本語" and "韩国语", or in "大日本". The same holds for "America Latina", "المغرب العربي" (the Maghreb) and "イギリス連邦" (the Commonwealth), which gave the United States, Morocco and the United Kingdom.

**Fixed.** `timeout=` in `parse()` also stops the search for names in a long text. A text of 4 million characters with a timeout of 0.2 seconds took about 26 seconds and now takes about one.

**Fixed.** `dropped_spans` no longer lists a text that another domain linked, unless the lookup failed.

**Fixed.** "Sida" and "SIDA" give the Swedish aid agency, which is now shown as "Swedish International Development Cooperation Agency". They used to be ambiguous between it, its predecessor and the Global Fund, whose French and Spanish names hold the word for AIDS. The agency has its start date, 1 July 1995. The Swedish International Development Authority ended on that day, and its full name gives Sida for a later `as_of`. `parse()` links only "Sida", because "sida" and "SIDA" are AIDS in French and Spanish.

**Changed behaviour.** `to="name:en"` and the other languages give the full name of an organization, and no longer an acronym or a former name. The WHO gives "World Health Organisation", and the donor 959 "United Nations Development Programme". The English name of about 570 organizations and groups changes, most of them agencies in the OECD's lists. Names of countries stay the same.

**Changed behaviour.** The International Organization for Migration (IOM) and the UN Office for Project Services (UNOPS) have the type `org.institution` and are no longer parts of the UN inter-agency pooled funds. A filter on `org.government_organization` does not find them. Their IDs stay the same. Their full names match, those of IOM in English, French and Spanish. A misspelt "UNOPS" no longer matches, because the name is an acronym of a longer one.

**Added.** Names of country groups: "EU-27", "EU-28" and the like, "Commonwealth of Independent States", "Gulf Cooperation Council", "Organisation of Islamic Cooperation", "Organisation of Eastern Caribbean States" and "Economic and Monetary Community of Central Africa". `resolve()` gave no match or an ambiguous result for them. `parse()` read "EU-27" as the European Union, and gives the group of 27 members.

**Added.** Names of donors and agencies, such as "Gavi, the Vaccine Alliance", "African Development Bank Group", "UN Refugee Agency", "OFID", "KfW Development Bank", "Saudi Fund for Development", and "GTZ". "KfW Development Bank" used to give the New Development Bank. "BAD" and "PMA" are left out, because they have other meanings.

**Changed behaviour.** The names of German states and some ordinary words no longer give an agency. "Berlin", "Hamburg" and "Sarre" were short names of the state governments, "found" of a group of German foundations, "local", "LOC", "Reg" and "MIN" of groups of authorities, and "mess", "mare" and "invent" of a Greek, a Portuguese and a British body. They do not match with the country in the context either. "1" is no longer a name of 25 Brazilian ministries. "Land Berlin", "Free and Hanseatic City of Hamburg" and "Land de Sarre" match.

**Changed behaviour.** `parse()` links 29 more names of agencies that are ordinary words, such as "SECO", "ECONOMIA" and "UNIDO", only in their stored capitals.

**Fixed.** An ordinary word is no longer corrected to an acronym in mixed case. "cards" gave CarDB, the Caribbean Development Bank.

**Changed behaviour.** "STATE", which the OECD's list has for the US Department of State, is no longer a name of it. "US State Department" and "U.S. Department of State" match.

**Fixed.** A part of a name that also holds the words of another agency's name, in any position, gives no match and lists both. "United States International Development" could be USAID or the US International Development Finance Corporation, and used to give USAID.

**Fixed.** 14 organizations are shown with a name that is spelt and written out correctly, such as "Development Bank of the Central African States" for "Dev Bank_of the Central African States", and "State Office for Nuclear Safety" for "State Office for Nuclear Saftey".

**Fixed.** "CIRAD" gives the French institute of that name. The OECD list also has this acronym for another one, IRD. `to="name:fr"` gives "Agence des États-Unis pour le développement international" for USAID.

**Changed behaviour.** A record of your own needs every word of the text in its name. "Kenyatta National Hospital, Nairobi" used to match a record called Kenyatta National Hospital, and "Kibera Girls School" one called Kibera School. A text that adds a town, country, branch or status is now no match, with the reason `partial_name` and the record as first candidate. Numbers, legal forms, and words such as "the" and "group" do not count. `snap()` returns `None` for such a text, unless `max_distance` is above 0.5. In `snap()`, the first three or more letters of a word are enough, as in "Univ of Nairobi". "St" and "Rd" can stand for "Street" and "Road". Put the town in a column of its own, list the longer form as an alias, or confirm the candidate in a review file.

**Changed behaviour.** A spelling correction has a limit for each word: no wrong letter in a word of one letter, one in a word of three or four, and two in a longer one. "Vitamin A" used to give a record called Vitamin C, also in `snap()`.

**Changed behaviour.** `match_reason` in a review file gives the reason for a refused first candidate: `partial_name`, `weak_spelling_correction`, `other_number` or `other_direction`. It used to be empty.

**Fixed.** A name or code of a record that is not valid on `as_of` no longer gives a similar record. This includes a name with its short form, such as "Elgon East Council (EEC)". The result is no match with the reason `filtered_by_constraint`, and `candidates` lists the record first. `explain()`, the warning of `bulk(to=)` and `match_reason` in a review file give its dates. `snap()` returns `None`.

**Changed behaviour.** Part of a national agency's name matches only if it has a word that no agency of another donor country has. "National Development Bank" used to give the Czech National Development Bank. With `country` in the context, part of a name no longer gives an agency of another country, and such an agency no longer ties with one of your own. "Ministry of Development Cooperation" with the Netherlands is not the ministry of the United Arab Emirates.

**Added.** A name with its short form is an exact match, as in "World Bank Group (WBG)", "Banque africaine de développement (BAD)" and "AfDB - African Development Bank". The short part must be a name or code of the same entity, or the initials of the name. "World Bank (Kenya)" is no match. `snap()` reads these forms too, and all others that `resolve()` knows, such as "Korea (Republic of)".

**Fixed.** A single "N", "S", "E" or "W" before a name is a point of the compass. "N Korea" gives North Korea, and `snap()` no longer gives South Korea for it.

**Changed behaviour.** A first "S" or "S." is also read as Saint or São when that gives a stored name, so "S. Kitts & Nevis", "S Lucia" and "S Tome and Principe" are exact matches. They used to be spelling corrections. "S. Sudan" stays South Sudan. If both readings are names, the result is ambiguous. "Southern" now counts only when the reading "South" is no name, so "S. Africa" gives South Africa. It used to be ambiguous with Southern Africa. The same applies to north, east and west. `snap(query="S. Africa", candidates=["South Africa", "Southern Africa"])` gives South Africa.

**Added.** A usual short form and its word stand for each other, with or without a full stop: "St" for "Saint", "Mt" for "Mount", "Dr" for "Doctor", "Dept" for "Department", "Natl" for "National", "Govt" for "Government", "Intl" for "International" and "Pry" for "Primary". "Saint Mary's Hospital" is an exact match for a record called St Mary's Hospital, and "Intl Monetary Fund" gives the International Monetary Fund. "Dept of Energy" is ambiguous, as "Department of Energy" is.

**Fixed.** Text with the Turkish letters "ı" and "İ" where an abbreviation or a Roman numeral can stand, such as "Cook İs. Land", no longer gives an internal error in `resolve()` or an exception in `bulk()`.

**Fixed.** The Soviet Union has the seat in the United Nations until 24 December 1991 and Russia from then on, and Serbia and Montenegro has it from 1 November 2000 until 3 June 2006 and Serbia from then on. `group("UN", as_of="1975-12-31")` used to list Russia. Egypt and Syria count as one member from 21 February 1958 to 13 October 1961, when they were the United Arab Republic. The Council of Europe lists Serbia and Montenegro until 3 June 2006, and the least developed countries include South Yemen from 1975 until 1990.

**Fixed.** `from_system="m49"` and `to="m49"` work for the 249 countries, for 10 former entries of ISO 3166-1, for the World and for the continents. `"004"` and `"4"` are Afghanistan, `"001"` is the World, and `"002"` is Africa. The continent Antarctica has no M49 number, and `"010"` is the country. Only the subregions had their numbers.

**Added.** Labels of the Penn World Table, the Maddison Project, the Correlates of War project, UN Comtrade and the World Bank for countries and former countries, such as "D.R. of the Congo", "U.R. of Tanzania: Mainland", "Democratic Republic Congo", "Democratic Republic of Korea", "Korea, Dem. Rep.", "Former USSR", "Fmr Yugoslavia" and "German Federal Republic". Former names of today's countries, such as "Nyasaland", "British Guiana", "New Hebrides" and "Бирма". "North Yemen" and "Yemen Arab Republic" are Yemen, whose ISO code they kept.

**Added.** Everyday names of countries in the bundled languages, such as "Großbritannien", "Grande-Bretagne", "Gran Bretaña", "Молдавия", "马其顿", "São Marinho" and 14 other names used in Portugal, such as "Turquemenistão" and "Ilhas Caimão", and names of Yugoslavia, Czechoslovakia and East Germany, such as "Jugoslawien".

**Fixed.** `parse()` reads "Korea, Democratic Republic of the Congo" as two countries of a list. A stored name with a comma, such as "Korea, Democratic Republic", gives way when a longer name starts after its comma.

**Fixed.** `parse()` finds the name in the line after "Congo, Dem. Rep." or "Korea, Dem. People's Rep.". In a list with one World Bank name per line, "Congo, Rep." and "Korea, Rep." were left out.

**Changed behaviour.** "CE" no longer matches Sri Lanka. It is the country's FIPS 10-4 code, which matches with `from_system="fips104"`. "971" no longer matches Guadeloupe.

**Changed behaviour.** `within("World")` includes every place that `within()` finds in a continent. With `entity_type="geo.country"` it gives 251 countries, where it gave 248. The other three are Kosovo, Taiwan and the British Antarctic Territory. It also accepts a past `as_of`, where it raised `GroupCoverageError`.

**Fixed.** The regions of the Maddison Project have Sudan in Sub-Saharan Africa. The database calls it "Sudan (Former)".

**Added.** The formal names of 168 countries in Arabic, Spanish, French, Russian, and Chinese, such as "المملكة المغربية", "Royaume des Pays-Bas" and "中华人民共和国", short forms of them such as "VR China", "RP Chine", "BR Deutschland", "DR Kongo" and "RD do Congo", and the UN's short Arabic names where they differ, such as "تايلند". "Royaume des Pays-Bas" used to give Sint Maarten. Formal names, their short forms, former names and labels of tables match only as a whole. Their words do not match alone, `suggest()` lists such a name once it is typed in full, and only a name of several words may have one wrong letter. Accents, apostrophes and hyphens may be left out or typed differently, as in "Haute Volta". In `EntityRecord.names` they have the kind "whole".

**Changed behaviour.** "республика", "جمهورية" and "république de l'" may stand before a country's name that is not stored with them, as "Republic of" may.

**Fixed.** With `as_of` between 27 April 1992 and 2 June 2006, "Yugoslavia", its translations and the ISO code "YUG" in `resolve_id(from_system="iso3")` give `country/SCG`, the Federal Republic of Yugoslavia. They gave nothing. "Former Yugoslavia" and "SFR Yugoslavia" give no match on those days.

**Changed behaviour.** `resolve()`, `bulk()` and `snap()` no longer correct about 1,200 texts to another entity that they only resemble. "Luanda" used to give Rwanda, "Lagos" Laos, "index" India, "woman" Oman, "médico" Mexico and "Trevor" a French agency. "Grækenland", the Danish name of Greece, gave Greenland. They now give no match, and `candidates` can still list the entity. The list has capitals, cities of at least 100,000 people, larger first-level areas, names of countries in other languages, words in English, French, Spanish, German, Portuguese and Italian, and names of people. A misspelling that is also such a word or name, such as "Fiance" for France, is no longer corrected. The misspelling "Columbia" still gives Colombia. Corrections to your own records stay. `parse(correct_spelling=True)` does not link these texts by a correction either. `suggest()` does not change. [How resolution works](docs/explanation/how-resolution-works.md) has the limits of the list.

**The domain `org` finds the UN, the EU and similar bodies.** `domain="org"` and the entity type `"org"` now also find bodies with member countries, such as the UN, the EU, NATO, the OECD and ECOWAS, in `resolve()`, `bulk()`, `entity()`, `snap()`, `parse()`, `suggest()` and `names()`. Their IDs have not changed, `domain="geo"` still finds them, and `domain="org"` finds no country, region or continent. The World Bank income groups, the DAC regions and groups such as "Least developed countries" are not bodies, and `domain="org"` does not find them. A result without a match lists the closest organizations first, then these bodies. The name of a place gives no body of the `geo` modules that has it as part of its name: "Eastern and Southern Africa" is a region, and does not give COMESA. On the bundled data, calls without `domain` give the same answers as before, except for the acronyms below. If your own data has a `geo.organization` with the name of an organization in the domain `org`, the name is now ambiguous, where the `geo.organization` won before. The other record can be in `org.institutions`, such as "World Bank", or in your own data. Pass `domain="geo"` for the `geo.organization`, or `prefer_types` with either type. A resolver opened with `domains=["org"]` does not load these bodies. To have them, open `Resolver.from_modules()` with the `org` modules, `geo.continental_unions` and `geo.regions`. If you load your own organizations with `domain="org"` beside the bundled `geo` data, "NATO" with that domain now gives `groups/NATO`.

**Capabilities for `geo` answer about these bodies.** A call with `domain="org"` also asks the capabilities in `ForDomain("geo", ...)`. An answer that names a body counts. An answer that names a place counts as no opinion, and `catalogue.allowed(question)` leaves the places out. If `match()` or `search()` fails there, the result is an error with `capability_failed`, unless it is a record of the `org` modules. `explain()` shows the failure in both cases. A failing `rerank()` is always an error. `ForDomain("org", ...)` covers only the records of the `org` modules.

**The name of a domain is an entity type.** `entity_types=["geo"]` or `["org"]` in a context, and `entity_type="geo"` in `within()`, stand for every type of the domain. They matched nothing before.

**A comparison gives the cause when every case failed.** If every case of a baseline or candidate fails with an error, the text of `compare()` gives the first error. The exceptions of `assert_passed()` and `assert_no_regressions()` give the error of each case that failed. For a failed capability, the error names the capability and the exception.

**The hint for a failed capability is exact.** It names the log only if your code raised an exception. That exception is now the `__cause__` of the `ResolutionError`.

**Clearer errors for capabilities and domains.** `variant(capabilities=None)` and a selection without a matching method for a domain now say which list to pass. `from_spec()` says that a spec keeps the settings of a capability, and never its code. The error for an unknown ID in `Corrections` names the domains that were searched, and the hint says so if another domain has the ID. The error for an entity type passed as `domain=`, such as `domain=["geo.country"]`, names the arguments that accept it.

**Bodies and lists of countries have different types.** 36 bodies that published statistics list as areas now have the type `geo.organization` instead of `geo.region`:

- communities and unions: the Andean Common Market and the Andean Integration Group, the Arab Maghreb Union, the Benelux Economic Union, CARICOM, the Central American Common Market, the Commonwealth of Independent States, COMESA, the East African Community, the Economic Community of the Great Lakes Countries, ECOWAS, the Economic and Monetary Community of Central Africa, the Mano River Union, the Southern African Customs Union, and the West African Economic Community
- other organizations: APEC, the Arab League, COCESNA, the Council for Mutual Economic Assistance, EFTA, the Gulf Cooperation Council, the Latin American Integration Association, the Organization of Eastern Caribbean States, the Organization of the Islamic Conference, SAARC, the South Pacific Bureau for Economic Cooperation, and the South Pacific Commission
- patent offices: ARIPO, the Eurasian Patent Organization, the European Patent Office, and OAPI
- second records of a group: those of BRICS, the DAC, the EU with 27 and with 28 members, and the G7

An agreement, such as GATT or NAFTA, is still a `geo.region`. 30 lists of countries now have `geo.region` instead of `geo.organization`: the 22 DAC regions, the four World Bank income groups, the least developed countries, the landlocked developing countries, the small island developing states, and the non-DAC countries.

`entity_types=["geo.organization"]` finds bodies such as NATO, the G20 and ECOWAS, and no longer finds "Least Developed Countries". `entity_types=["geo.region"]` finds areas and lists such as "Least Developed Countries" and "Africa (DAC)", and still accepts bodies. In `suggest()`, each type gives only its own records. The IDs have not changed. The score of 18 of these bodies, such as the European Patent Office, rises by less than 0.001. The `entity_type` column of saved results has the new types when you run the names again. A bundle that you exported before keeps the old types and names, so `domain="org"` in it does not find ECOWAS. To get the new types, build the resolver again with this version and export a new bundle.

**Acronyms of bodies are found.** `resolve()` now finds ANCOM, AMU, APEC, ARIPO, CACM, CEMAC, CIS, COMESA, EAPO, EFTA, EMCCA, EPO, GCC, NAFTA, OAPI, OECS, OIC, SAARC, SACU and SPC. ANCOM gave the company Aecom before. `parse()` links "NAFTA" only in capitals, because "nafta" is crude oil or petrol in several languages.

**A misspelt acronym of a body or group of countries gives no match.** One letter often separates it from the acronym of another body, as in "CEFTA" and "EFTA". The rule covers acronyms of up to five characters, such as NATO, OPEC, OECD and ASEAN, and `snap()` too. It already applied to other organizations. In most cases the body is still among the candidates: "NATOO" lists NATO. Misspelt longer acronyms, such as "COMESSA", and full names still match. Acronyms of countries have not changed.

**Fixed.** `parse()` reads "Am. Samoa" and "Amer. Samoa" as American Samoa, and "Equat. Guinea" as Equatorial Guinea. It gave Samoa and Guinea. `resolve()` finds them too.

**Changed behaviour.** A misspelt name is as ambiguous as the correct one in `resolve()` and `bulk()`. "Ministry of Labuor and Social Affairs" gave a Czech ministry. It is now ambiguous, as the correct name is. The search for longer names that contain the text read only the misspelt text, and now also reads the corrected name. `prefer_types` settles this tie as it does for the correct name. A misspelt name that was ambiguous before stays ambiguous with `prefer_types`.

**Changed behaviour.** `snap()` treats a misspelt name as it treats the correct one. "Vrgin Islands" gave the British Virgin Islands when both groups of islands were candidates. It now gives `None`, as "Virgin Islands" does. A misspelt name of an entity outside the candidates also gives `None`, unless a candidate has a name as close to the text. The checks for shared names and for entities outside the candidates read only the text as typed.

**Changed behaviour.** An answer of your own capability with a code system that is not loaded fails its own text with `capability_failed`, and the hint names the code system and the module that has it. This holds for `match()` and `search()`, in `resolve()`, `bulk()`, `parse()` and evaluations. It used to raise `UnknownCodeSystemError` and stop the whole call. A code system that you pass yourself, as in `from_system="nope"`, still raises.

**Changed behaviour.** An ordinary word, first name or place that is only part of the name of an organization gives no match. "first" gave First Abu Dhabi Bank, "Philip" gave Philip Morris International, "best" gave Best Buy and "write" gave the party Write In. The organization is still among the candidates, with the reason `partial_name`. The rule covers a list of words, which now also holds some that are used as short names, such as "Boston" and "Fidelity", and places, such as "Ningbo" and "Huntington". "Apple" and "Target" still match, because they are the whole name without the legal form, and so do names in your own records.

**Fixed.** Names of countries with another language's word for "and" match again as spelling corrections: "Bosnia dan Herzegovina" and "Antigua ja Barbuda". The words are those of up to three letters that CLDR 49 has for languages in the Latin script. Longer ones, such as the Irish "agus", still give no match, and so do most names whose other words are spelt differently too.

**Changed behaviour.** A one-letter word typed as a capital no longer stands for "and", in `resolve()`, `bulk()` and `snap()`. "Vitamin E Mineral Fund" gave a record of your own called Vitamin and Mineral Fund, and gives no match. "Trinidad e Tobago" still gives Trinidad and Tobago. "Y" is left out of the rule, because title case writes the Spanish "y" so. In a text that is all in capitals, only "A", "D" and "U" do not stand for "and". In a text that is all in lower case the letters cannot be told apart, so "vitamin e mineral fund" still matches.

**Fixed.** `parse()` reads the name of a country directly before 语 or 語 as the name of a language, so "法国语", "中国语" and "英国英语" no longer give the country. Where 语 begins another word, the country still links, as in "泰国语言" (the languages of Thailand), "中国语境" (a Chinese context) and "美国语气" (the tone of the United States).

**Fixed.** `parse()` no longer gives Guinea for "Guinea-Bis.". A name followed by a hyphen and an abbreviated word gives nothing if the longer name of another entity goes on with that word. "Bosnia-Herz." still gives Bosnia and Herzegovina, and "Kenya-Uganda." both countries.

**Fixed.** The error for a recipe that needs several capability classes names all the missing ones. It used to name the first only.

**Changed.** The [API reference](docs/reference/api.md) lists the fields of `Report` and `Row` from `resolvekit.evals`.

**Changed behaviour.** FIPS 10-4 codes match a country only with `from_system="fips104"`. "WA" used to be Namibia, "BP" the Solomon Islands and "SW" Sweden, and 72 more two-letter texts gave a country in this way. "UK" still matches, as a name. "CE" matches only with `from_system="fips104"`. "KS" and "FG" were ambiguous and now give the owner of the code in another list, Kyrgyzstan and Afghanistan. `to="fips104"` does not change.

**Changed.** `print()` of a result, a candidate or an `EntityRecord` gives a short text, as `repr()` of an `EntityRecord` now does. A result with its entity used to print about 7,000 characters. `model_dump()` still gives every field.

**Changed behaviour.** Naming a country or place needs more evidence. Text that is only part of a name no longer matches, as was the case for organizations and groups. "Santa" used to resolve to Vatican City (Santa Sede), "Lakes" to Finland, "Sierra" to Sierra Leone and "Moroccan" to Western Sahara. They now give no match with the reason `partial_name`, and `candidates` lists the names that contain the text. "Male" is no longer Malta, and "Hamas" no longer the Bahamas. Short forms that people use alone are stored as names and match: "Czech", "Burkina", "Trinidad", "St Kitts", "São Tomé", "Falkland", "Faroe" and "Cayman". "Virgin Islands" is ambiguous between the two territories. The kind of a region, district or town can be left out.

**Fixed.** A record of your own matches its full name although a longer name contains it, as organizations did. "Kitale Dispensary" was ambiguous when "Kitale Dispensary II" was loaded too. Names that two records share stay ambiguous.

**Changed behaviour.** `resolve()`, `bulk()` and `snap()` leave out quotation marks around the text and characters that are not seen, such as the byte order mark of a CSV file, and read full-width letters as ordinary ones. A full stop, comma, colon or semicolon at the end no longer hides an exact match. `"Sweden."`, `'"Sweden"'` and `"ＫＥＮ"` used to be ambiguous or give no match. A code with a full stop, such as `"KE."`, now matches too, and `Corrections` apply to such texts. Quoted text gives what the same text gives without the quotation marks, so `'"br"'` no longer matches Brazil. The blocklist also covers its texts in quotation marks and with a full stop, so `'"None"'` and `"Other."` give no match, even if a record has that name.

**Changed behaviour.** A number finds the name that writes it as a Roman numeral, and the other way round, before names that only contain the text. In a name with two numbers, each can be written either way. Names with more are not changed. "Mandera District Hospital 5" finds Mandera District Hospital V, where it used to find "St. Luke's Mandera District Hospital No. 5".

**Fixed.** `entity()` finds a name with a slash, such as "MINEFI/NATEXIS". An ID that is not loaded still gives `None`.

**Changed behaviour.** `suggest()` prefers places whose displayed name matches. When another name of a place matches, three quarters of its prominence count. "arg" gave Algeria first, by its Spanish name "Argelia", and gives Argentina. "new" gives New Zealand and not Australia ("New Holland"), and "pe" gives Peru and not China. A far more prominent place still comes first: "am" gives the United States ("America") before American Samoa, and after the Americas region unless `entity_type` leaves regions out. "de" gives Denmark before Germany ("Deutschland"). A name or abbreviation typed in full, such as "UK", still comes first, and corrections of misspelt names keep their order.

**Fixed.** `highlight_ranges` in `suggest()` is empty when the typed text starts an alias and not the name shown. "rus" used to mark the last letters of Belarus.

**Fixed.** `to="name:es"` and the other languages give the usual name of a country, from CLDR. They used to give the first of its stored names, such as "el País Azteca" for Mexico and "Nordrhodesien" for Zambia. 190 names in 8 languages change, most of them French, Spanish and German. `EntityRecord.aliases` holds all names but the canonical one.

**Changed behaviour.** "Antigua" gives Antigua and Barbuda, where it gave a UN region without codes. "Central Africa" gives the UN region of that name and no longer the Central African Republic. "RCA" gives the Central African Republic, where it gave the Red Crescent Authority of the United Arab Emirates.

**Added.** Labels of UN Comtrade, the World Bank, the WHO and the European Commission, such as "Br. Virgin Isds", "Somalia, Fed. Rep." and "Myanmar/Burma", and everyday names in Arabic, Russian, Chinese and Portuguese, such as "ЮАР" and "Irão". A name of two or three letters with punctuation is no longer refused in a script without capitals, so "刚果(金)" matches.

**Fixed.** JICA is called Japan International Cooperation Agency. Four company names no longer have wrongly decoded letters, and names of organizations no longer have double or closing spaces.

**Fixed.** A misspelt place in records of your own reports `is_spelling_correction`, as other corrections do.

**Fixed.** `from_records(domain="geo")` and `augment()` store the names of places under the key that queries use. A place of your own with a character such as "№", "™" or "…" in its name, such as "Zuri Ward №5", could give no match. `augment()` with `link_on=["name"]` also links more names to places: names with "ß", such as "Weißrussland", with Markdown marks, such as "*France*", and with HTML entities.

**Changed behaviour.** A place of your own is found by its name as you stored it. "Tokyo Annex" for a place stored in full-width letters, or "Wijk IV" for "Wijk Ⅳ", is no longer an exact match and can give no match. A row of `augment()` with the other form no longer links to it. Your own organizations work in the same way.

**Fixed.** Misspelt names in organization records of your own are corrected, as those of the bundled organizations are. This covers `from_records(domain="org")`, and the names and aliases that `augment()` adds to organizations and places. "Horizonn Logistics" gave no match for a record called Horizon Logistics. The tier is `fuzzy` and `is_spelling_correction` is true, so `min_tier="fts"` leaves these matches out.

**Changed.** `errors` in the report of `augment()` has a message for each skipped and ambiguous row, with its position and the reason. It was always empty.

**Fixed.** The folder that `snapshot().export()` writes has the mode that your umask gives, as its files do. It used to be open to its owner only, so a container that builds as root and runs as another user could not open the bundle. The same holds for the entries of the cache folder. Delete entries written by an earlier version if another user has to read them.

**Fixed.** With the bundled data, `suggest()` takes about 20 ms for a text of 280 characters and about 1 ms for one of 500. Both took up to 0.6 seconds after the first calls. A text longer than about twice the longest stored name returns at once. The suggestions are the same.

**Fixed.** `resolve()` and `bulk()` give `no_match` for a text longer than about twice the longest name in your own records, unless another search finds something. With a filter in `context=`, the result used to be ambiguous with the reason `ambiguous_incomplete_evidence` if the text contained more than 500 short names.

**Fixed.** The error of `from_records()`, `augment()` and `catalogues.development_finance()` for a cache folder that cannot be written says to pass `cache=False` or to choose another folder with `RESOLVEKIT_CACHE_DIR`. It is still an `OSError`.

**Fixed.** `add_columns()` on a pandas DataFrame whose columns are a `MultiIndex` gives a new column a label for each level, as in `("iso3", "")`. It used to cause a deprecation warning in pandas 3, and a shorter tuple raised `ValueError` with three levels or more. A name that stands for a group of columns, such as `"place"` in `{"place": "iso3"}`, raises `ValueError`. It used to overwrite every column of the group, also the one with the texts.

**Fixed.** A `ResolutionResult` that was read from JSON or a pickle equals its original. Results are now equal if all their public fields are.

**Changed behaviour.** A resolver does not open with a capability if one class defines both forms of a method, such as `match()` and `match_bulk()`. The `TypeError` says which one to keep. `match()` used to be ignored. The two forms can still come from different classes, as with a base class whose `match_bulk()` calls the `match()` of a subclass.

**Added.** `to_review()` points out answers in the file that newer data makes doubtful. `match_reason` is `capability_unknown_entity` for an ID that is no longer loaded, and `capability_rejected` for an `IGNORE` whose text is now a stored name or code, with the entity as the first candidate. It is `capability_conflict` when a capability disagrees with a stored name. The column was empty in these cases. A question that a filled row with less context answers updates that row, where it used to add an empty row for the narrower context.

**Changed behaviour.** `parse()` reads English words that are also codes as ordinary words in text in capitals. "TURKEY AND GREECE RESUME TALKS AS NATO WATCHES" used to give Andorra for "AND" and American Samoa for "AS". This applies to about 35 words, among them "IT", "SO", "PM", "BE" and "CAN", when only spaces or quotation marks separate them from another word in capitals, and in contractions such as "IT'S". "PM" is also an ordinary word beside a number, as in "3 PM". "IT 2020" and "IT, FR" still link Italy. Codes with only spaces between them lose such a word, as in "USA IT", so separate them with commas, tabs or line breaks. The words are in `dropped_spans` with the reason `deny_list`.

**Fixed.** `parse()` finds names in Chinese, Japanese and Thai text, which has no spaces between words. "中国和俄罗斯" gave nothing and now gives China and Russia. In Arabic it finds a name after an attached "و" ("and"), as in "قطر وإيران". The bundled data has no names in Thai script, so there this helps records of your own. Characters of two words that together make a name can give a wrong link: "今日本を読んだ" (I read a book today) gives Japan. A list of more than 300 words, such as "沿海地区" (coastal area, which holds the name of Haiti), prevents the common ones and is incomplete.

**Changed behaviour.** `parse()` no longer finds a country in a phrase that only holds its name, such as "New Jersey" (Jersey), "New Mexico", "New South Wales", "Guinea pig" and "马里兰" (Maryland, which begins with the name of Mali). If a loaded record is called "New Jersey", as in `geo.admin1`, the phrase links to it.

**Changed behaviour.** An inexact match is refused when the name has numbers and the text holds one that is not among them. "Ward 4 Clinic" no longer matches Ward 3 Clinic, "Amoxicillin 250mg" no longer matches Amoxicillin 500mg, and "Phase III" no longer matches Phase II. The result is `no_match` with the new reason `other_number`, and lists the record in `candidates`. This applies to `resolve()`, `bulk()` and `snap()`, in every domain. A record with another number is no rival either, so "Ward 3 Clnic" finds Ward 3 Clinic where it used to be ambiguous with Ward 11 Clinic. The same holds for points of the compass, with the new reason `other_direction`: "East African Development Bank" no longer matches the West African Development Bank, nor does `parse()` link "African Development Bank" in it, and "East Virginia" no longer matches West Virginia.

**Changed behaviour.** Seven countries have their current name as `name`, in `to="name"`, `canonical_name` and suggestions: North Macedonia (was "Macedonia [FYROM]"), Democratic Republic of the Congo ("Congo [DRC]"), Republic of the Congo ("Congo [Republic]"), Türkiye ("Turkey"), Czechia ("Czech Republic"), Cabo Verde ("Cape Verde") and Timor-Leste ("East Timor"). The old names still match, and what each text resolves to does not change.

**Fixed.** `bulk()` and `group_of()` raise `ValueError` if the values and a column in `context=` or `as_of=` are pandas `Series` with different indexes. They used to pair the rows by position without a warning, so a sorted or filtered column gave rows the context of others. Pass the column as `.to_numpy()` to pair by position.

**Changed behaviour.** The warning of `bulk(to=)` counts the rows that were read as a code, such as "IT" as Italy in a column that also holds names, and numbers that are codes in your own data. Pass `from_system=` if the column holds codes.

**Changed.** `bulk()` and `parse_bulk()` take the column as their first argument, as in `rk.bulk(df["country"], to="iso3")`. This includes `rk.to(...).bulk()` and the methods of `Resolver`. `values=` still works.

**Changed.** The pandas and Polars accessors need no import of their own in most programs. `import resolvekit` adds `.resolvekit` if pandas or Polars is already imported. `import resolvekit.pandas` and `import resolvekit.polars` still add it whatever the order. A Polars Series now has the accessor too. `resolve()` takes the output as its first argument, as in `df["country"].resolvekit.resolve("iso3")`, and `resolver=` for a resolver other than the default one. Without an output, `resolve()` on a Series returns a `BulkResult`.

**Added.** Records of your own can have dates. `valid_from=` and `valid_until=` of `Resolver.from_records()`, `Resolver.augment()`, `RecordSource` and `Overlay` name the columns that hold them, and `context={"as_of": ...}` leaves out the records that are not valid on that day. `valid_until` is the first day on which a record is no longer valid. The same name can stand for one record until 2019 and for another from then on. In `augment()` the dates apply to new entities. An entity that a row links to keeps its own, with a warning.

**Added.** `add_columns()` on pandas and Polars DataFrames, as in `df.resolvekit.add_columns("country", {"code": "iso3", "label": "name"})`. It resolves the column once and returns the frame with a column for each output.

**Added.** `add_columns()` takes `"entity_id"`, `"status"`, `"score"`, `"match_tier"` and `"is_spelling_correction"` as outputs, from the same resolution as the others. A code or attribute of that name in the loaded data comes first. `bulk(to=)` and `resolve(to=)` do not take them, and the hint of `UnknownOutputError` says where to read them.

**Added.** `BulkResult.summary()` has three more counts at the end: `blank` for rows without text, `ignored` for texts that `Corrections` ignores, and `corrected` for resolved rows whose spelling was corrected. `ParseResult.summary()` has them too. A printed `BulkResult` shows those that are not zero. `BulkResult.unnest()` has two more columns at the end, `match_tier` and `is_spelling_correction`.

**Changed behaviour.** `BulkResult.summary()` no longer counts rows without text and texts that `Corrections` ignores in `no_match`, and `BulkResult.failures` leaves them out, as the warning of `bulk(to=)` does. Code that unpacks the summary into five names has to take eight.

**Changed.** The warning of `bulk(to=)` and `BulkResult.to()` gives the name of the column, as in `to='iso3' of column 'country'`. This holds for the accessors and `add_columns()` too. Input without a name keeps the old text.

**Removed.** `bulk()` of the pandas accessor. `resolve()` takes the same arguments, and the error says so.

**Fixed.** Type checkers know that `suggest()` returns `list[SuggestionResult]` and that `bulk()` without `to=` returns a `BulkResult`. An unknown argument of `Resolver.from_records()` is no longer reported as one of `from_datapacks()`. Errors name the argument that helps: `fill_value` for `not_found="UNKNOWN"`, `entity_type=` for `suggest(domain="geo.country")`, `groups(member=...)` for `related(relation="member_of")`, and `RESOLVEKIT_OFFLINE` when it stops a download. The Data Commons builder raises an error at once without an API key.

**Fixed.** `ResolutionResult.to_dict()` gives only JSON values, with dates as ISO 8601 text. `json.dumps()` used to raise a `TypeError` for entities with a date, such as South Sudan.

**Fixed.** A text with half of a surrogate pair, which JSON escapes and undecoded bytes can produce, is read with U+FFFD in its place. It used to raise a `ValidationError`, so one such value stopped `bulk()`. This covers names of groups and entities too, as in `group()`, `related()` and `within()`.

**Fixed.** `BulkResult.unnest()` has its five columns for an empty dataframe column too, and `BulkResult.failures` keeps the index of a pandas column, so failed rows can be joined back to the frame. Its `values` used to be a list for every input.

**Changed behaviour.** `from_records()` and `augment()` raise `ValueError` for a CSV file with a quotation mark that is out of place or never closed, and for one with two columns of the same name. The records after an open quotation mark used to be lost, and the last column of a name used to win. Spaces around an ID are left out, so `"F1 "` repeats the ID `"F1"`.

**Removed.** `resolvekit.extensions`, `resolvekit.core`, `resolvekit.packs` and `resolvekit.shared`. An import from them raises an `ImportError` that names the public modules. The code is in `resolvekit._core`, `resolvekit._packs` and `resolvekit._shared`, which can change in any release. [Stability](docs/reference/stability.md) lists what is stable, provisional and private.

**Added.** `resolvekit.types` has `SuggestionResult`, `MatchClass`, `ResolutionSummary`, `OutputView`, `CodeRecord`, `NameRecord`, `RelationRecord`, `CandidateScorecard`, `CandidateEvidenceSummary`, `PipelineTiming`, `TraceSink`, `TraceEvent`, `EventType`, `TextNormalizer`, `NormalizationProfile` and `NormalizedText`.

**Changed.** The package metadata names the licences of the bundled data beside the MIT licence of the code, and a wheel carries `NOTICE.md` with its licence files. A tool that allows only MIT will now report resolvekit. The terms themselves are unchanged.

**Changed behaviour.** An unknown name in `to=` raises `UnknownOutputError` before any lookup, in every call that takes `to=`. `resolve()`, `bulk()` and `snap()` used to raise `UnknownCodeSystemError`, and only when something matched, so `resolve("Atlantis", to="is03")` returned `None`. `related()`, `within()` and the methods of `Group` raise the new type too. `from_system=` still raises `UnknownCodeSystemError`. Both are `ValueError`. The hint lists the nearest names only, and `available` has all of them.

**Changed behaviour.** `snap()` without `to=` returns the candidate as you wrote it. `snap(query="Tanzanya", candidates=["Tanzania", "Kenya"])` used to return `"country/TZA"`, which is not in the list, and returns `"Tanzania"`. If several candidates name the matched entity, you get the first. A candidate given as an ID returns that ID, also when it is an old one. For the entity ID, pass `to=EntityRecord` and read `entity_id`. Results with `to=` do not change.

**Changed behaviour.** `entity_type=` in `suggest()` and `within()` is checked as `prefer_types=` is. A type that no loaded module has, such as `"geo.countri"`, used to give an empty list. It still matches nothing, and gives a `ResolvekitWarning` that names the nearest type or the module that holds the type. An empty list and a blank type raise `ValueError`, where they used to match nothing, and a value that is not text raises `TypeError`. `suggest()` checks the argument for an empty prefix too. A generator, which both used to accept, raises `TypeError` too. `SuggestCase` in `resolvekit.evals` raises the same errors, and still refuses a set with `ValueError`. A saved evaluation dataset with an empty, blank or renamed `entity_type` in a suggest case no longer loads. Remove the field, or use the new name. A blank type in `entity_types` of `context=` raises `ValueError` and used to give a warning. An empty `entity_types` is still no filter, and a value of a wrong Python type still raises the `ValidationError` of pydantic, which is a `ValueError`. The warning for `prefer_types=` and `PreferTypes` names the module that holds a type.

**Changed behaviour.** An empty list in `domain=` raises `ValueError` in every call. It used to mean every domain in `resolve()`, `resolve_id()`, `bulk()`, `entity()` and `snap()`, and no domain in `suggest()`, `names()` and `parse()`, and in a lookup with `from_system=`. Leave the argument out to search every domain. The cases in `resolvekit.evals` raise the same errors for an empty list and for a dotted name such as `"geo.country"`, and a saved evaluation dataset with either no longer loads. `related()` and `diagnostics.unresolved_relations()` give a `ResolvekitWarning` for a `relation` that no loaded module has, such as `"containedin"`, and name the nearest type. They still return an empty list. A relation type that is loaded, and that the entity does not have, gives no warning.

**Changed behaviour.** `Resolver.from_records()` raises `ValueError` for a blank `entity_type`. An empty string used to give the domain as the type, and spaces were stored as the type. Leave the argument out to use the domain. A blank cell in a type column still gives the domain.

**Fixed.** `highlight_ranges` in `suggest()` covers the right letters of a name whose accents are stored as separate characters, as in file names from macOS. It used to be too far left, by one place for each accent before it. The range includes the accents and vowel signs of its last letter, also in Hindi, Thai and Arabic.

**Changed behaviour.** `resolve()` and `bulk()` find an organization whose name was typed without its accents, as they do for places. With `context={"country": "CZ"}`, `"ministere des finances"` gives the Czech ministry, as `"ministère des finances"` does. It used to be ambiguous with ministries of other countries. A name that only national agencies have needs the country in the context, or is left to full-text search as before. The new matches have the tier `fuzzy` and `is_spelling_correction=True`. Many of these names used to match with the tier `fts`, so `min_tier="fts"` now leaves them out.

**Fixed.** `available_entity_types()` and the warnings about unknown entity types read the types from the loaded records, for resolvekit's own modules too. `org.corporation` and `org.subsidiary`, which no record has, are no longer in `available_entity_types()` or `modules()`. Filtering by them gives the warning for an unknown type.

**Changed behaviour.** A country with a similar name no longer beats places that share the name in the query. With a city and a district that are both called Lagos, `resolve("Lagos")` used to give Laos, and with two places called Philippine it gave the Philippines. It now gives one of the places or lists them. A name with one owner already worked this way. "Guiana" still lists Guyana and French Guiana, and no longer Suriname, so `group("South America").contains("Guiana")` is true. The country is left out before `rerank()` and `diagnostics.search()` too. A name in capitals that only small places have gives no match, also when it is close to that of a country, region or group.

**Fixed.** `resolve()` no longer gives a place that only resembles the text when several places have it as their name. With the city packs loaded, `"Merlin"` gave Berlin, `"Plain Township"` gave Garden Plain Township and `"Nanto"` gave NATO. The result is now one of the places with the name, or ambiguous.

**Changed behaviour.** `as_of` in `context=` follows the rule of `as_of=` in `group()`, `within()` and `related()`. A `datetime` or a text with a time of day gives its day, where it used to raise an error, and a `numpy.datetime64` is accepted. A number always raises an error. The number of seconds from 1970 to a midnight, such as `1577836800`, used to be read as that day. Bytes, and a time that ends in a lower-case `z`, are refused too. `group()`, `within()` and `related()` now accept a text with a time of day, and refuse a week such as `"2020-W05"`, which they read as its Monday.

**Fixed.** `bulk()` with one `context=` for all rows, also with `from_system=`, finds records of your own that link to a parent by an ID that resolvekit has retired, as `resolve()` does. A capability, a result and a review file now have `parent_ids` as you gave them. They used to have the retired IDs too, so a correction reviewed from `bulk()` did not apply in `resolve()`.

**Changed behaviour.** With a backend of your own whose `available_packs` is empty, `domain=` raises `UnknownDomainError` in every call, as it did in `names()`. `resolve()` and `bulk()` used to ignore it, and `parse()` and `snap()` returned nothing.

**Fixed.** The entity types of your own datapack are read from its records, also when its module ID is that of one of resolvekit's modules, such as `geo.countries`. `context={"entity_types": ["geo.city"]}` used to warn that no loaded module has the type when such a datapack had it, and `available_entity_types()` returned the types of resolvekit's module.

**Fixed.** `snap()` no longer returns a candidate that the text does not resemble. With a list of countries, `"Insulin"` gave the Cook Islands, `"RSG"` Singapore and `"doing"` the Dominican Republic, and each now gives `None`. `max_distance=1.0` still accepts such matches. `snap()` finds names whose last word is cut short, such as `"Central African Rep."` and `"Cayman Is."`, as `resolve()` does. Of several inexact candidates with the same score it takes the one whose words are closest, and gives `None` when they are equally close. The answer could depend on the order of the data.

**Fixed.** Footnote marks in brackets no longer hide a name in the bundled data. "Kenya (1)" and "Kenya [a]" gave no match, and "Malta (1)" gave a government agency. They now give the country, for all 263 country names. "Kitale Clinic (2)" does not match a record of your own called Kitale Clinic by this rule.

**Changed behaviour.** Text that writes a stored name in another form matches it exactly. The forms are a "the" at the start or end, the order of "Korea (Republic of)" and "China, People's Republic of", "&" for "and", initials such as "P.D.R.", and abbreviations such as "Rep.", "Dem." and "S." with a full stop. `"The World Bank"`, `"the European Union"` and `"Lao P.D.R."` used to give no match, and `"Korea (Republic of)"` and `"S. Korea"` were ambiguous. The result is the one of the stored name, so `"Congo (the)"` is ambiguous, as `"Congo"` is. `"S. Africa"` gives South Africa.

**Fixed.** Names in your own data match when the text has another form of an apostrophe or dash, or lacks the accents. `"Children's Aid"` did not match a record with a curly apostrophe exactly, and `"Cafe Bonn"` was ambiguous between "Café Bonn" and "Cafe Bonn GmbH". A name typed without its accents has the tier `fuzzy` and `is_spelling_correction=True`, as for places, so `min_tier="fts"` now leaves it out. `snap()` no longer takes "Para" for "Para Fund" when your data has "Pará".

**Fixed.** `suggest()` raises `UnknownDomainError` for a domain that is not loaded, as `resolve()` does, and `ValueError` for an unknown `fuzzy`, also for an empty prefix. `suggest("Fr", domain="goe")` used to return an empty list, a list such as `["geo", "goe"]` gave the results of the loaded domain, and `fuzzy="alway"` used to act as `"never"`. `diagnostics.inspect()` with an unknown domain used to give a report without matches, and `diagnostics.search()` with an empty text used to give an empty list. Both raise `UnknownDomainError`. `rk.to("iso3").snap()` checks `domain`, `context` and `timeout` for an empty list of candidates, and raises `ResolverClosedError` when the resolver is closed, as `snap()` does.

**Fixed.** `parse()` finds a name with "&" for "and", and with "and" for "&", as `resolve()` does. It missed "Foreign, Commonwealth & Development Office" and "Johnson and Johnson", and read "Saint Vincent & the Grenadines" as "Saint Vincent". Between words, "&amp;" counts as "&". A stored "&" without spaces, as in "AT&T", still has to be typed. A text that gave two places now gives the group that has both names, as with "and": "Caribbean & Central America".

**Added.** Bundled countries have a continent: `to="continent"` and `EntityRecord.continent` gave no value for any of them. It is the region of UN M.49, so the United States and Brazil are both in the `Americas`. Five entries, such as Metropolitan France, still have none.

**Added.** Country names that tables use, among them "China, mainland", "China, P.R.: Hong Kong", "West Bank and Gaza", "Venezuela (Bol. Rep. of)", "Bolivia (Plur. State of)" and "TFYR of Macedonia". The Indonesian "Republik Dominika" is the Dominican Republic, and no longer Dominica. Spanish and French names that the pack lacked for nine countries and territories, such as "República Árabe Siria", now resolve too.

**Fixed.** The `ioccountrycode` of Lebanon is LBN (it was LIB) and of Taiwan TPE (it was ROC), and Puerto Rico has PUR. "LIB" and "ROC" no longer find the two countries. The International Development Association has the DAC code 905 in the development finance catalogue, and its old code 904 still finds it.

**Fixed.** `parse()` finds organization names with commas, full stops, brackets or "&", such as "Tesla, Inc.", "Becton, Dickinson and Company" and "Randstad N.V.". It used to miss 552 of the 568 bundled names that have such characters. Other punctuation does not stand for "&", so "Johnson, Johnson" does not match "Johnson & Johnson". A full stop at the end is not part of the mention, so "AT&T Inc." is ambiguous, as "AT&T Inc" is in `resolve()`. Names of one word, such as "ASAP+", are still left out, because the text "asap" would match them.

**Changed behaviour.** `parse()` matches the text of a mention as `resolve()` does. It used to leave out every entity whose type the name in the text does not have. "Central Bank" was linked to the central bank of Brazil, although the Central Bank of West African States fits too, and "EXIM BANK" was ambiguous. Such a name links only if the context leads to one of its owners. Two differences stay. Codes keep their own rule, so "AU" is the African Union in `parse()` and Australia in `resolve()`. The name of a city or district in 4 to 10 capitals, such as "TUNIS", is read as an acronym in `parse()` and is not linked. A `Match` or a suggestion from your own capability can have another type too. With your own data, a name that is part of a longer name can now be ambiguous when the two records have different types. It already was when they have the same type.

**Fixed.** The first suggestions for a misspelt name no longer depend on `top_k`, or on domains that `domain=` leaves out. `suggest("Easten Europe", top_k=1)` used to return Europe, and returns Eastern Europe, as `top_k=10` does. Every `top_k` now compares the 100 closest names of each domain, so some corrections change place, mostly with one domain loaded. There, `suggest("Cossta")` used to return Costa Rica first, and returns Comoros. Some lists are shorter, mostly with a large `top_k`. With `fuzzy="auto"`, `geo.city` or one of `geo.admin2` to `geo.admin5` in a list such as `["geo.country", "geo.city"]` turned off the correction of misspelt names for the whole list, and `entity_type="geo"` corrected names of cities too. Those types are now always left out, and no longer affect the others. A `Reject` from a reranker in `ForDomain` leaves the list of `suggest()` as it is, as the guide to rerankers says. It used to remove the suggestions of its domains.

**Changed behaviour.** `from_records()` and `augment()` raise `RecordsError` for an ID, name, alias, code or type that has no text of its own, such as a list, a dict, bytes or an infinite number, and name the column. They used to store its Python form, such as `"['A', 'B']"`. An alias column still takes a list of names. A name or an ID that `augment()` does not need counts as empty: an ID unless `on_miss="mint"`, and a name unless `on_miss="mint"` or the rows link by name. A whole number that a dataframe holds as a float is stored without the ".0" in IDs, names, aliases and types too, and so is a whole `Decimal`. One empty cell in a column of whole numbers used to change every ID from `custom/250` to `custom/250.0`, so update IDs that you saved with ".0".

**Fixed.** You can query a resolver while you read `names()`. Each unfinished iterator used to hold one of the two database connections, so `resolve()` waited without end once two were open, also with `timeout=`. The same holds for `Catalogue.names()`. When `close()` cancels a lookup in another thread, the lookup raises `ResolverClosedError`. It used to give a result with the status `error` and the reason `internal_error`, and to log a traceback. `bulk()` raises it too, whatever `on_error=` says. An unfinished `names()` iterator raises it after `close()` when it reads its next 1,000 names, and used to read on.

**Fixed.** `info.data_versions` includes the data that `augment()` added. A `max_query_length` below 1 raises `ValueError` when the resolver opens. `0` used to make every text empty, and a negative number cut off the end of each text.

**Fixed.** `from_records()` and `augment()` read files that start with a byte order mark, as Excel writes them. The name of the first column used to keep the mark, so `augment()` could skip every row. A JSONL file can hold the characters U+2028, U+2029 and U+0085 in its strings, and an error in it gives the line number. Rows that are not dicts raise `RecordsError` with their positions, where they used to raise an `AttributeError` or `TypeError` without one, or `ValueError` in a recipe. In a dict of records, a list of pairs in place of a record is refused too.

**Fixed.** `parse()` finds a name whose apostrophes or dashes differ from those of the stored one, such as "Côte d'Or" for "Côte d’Or" and "O’Neil" for "O'Neil". It no longer finds a name that ends before a combining mark, because the word goes on. A name of your own such as "भारत" used to be found in "भारतीय". An Arabic name with a vowel sign after its last letter is not found either.

**Fixed.** The table that a notebook shows for `bulk()` has the name of each match. The column used to be empty.

**Fixed.** `resolve()`, `entity()`, `bulk()` and `parse()` read `None`, NaN, NaT and `pandas.NA` as a missing value, in every kind of column. A list or an array with NaT or `pandas.NA` used to raise `TypeError`. A NumPy context array with NaN, `pandas.NaT` or `pandas.NA` raised too, and now gives that row no hint. `resolve(None)` has the reason `invalid_query`, as a missing row of `bulk()` does. It used to have `invalid_input_type`, which now stands only for a value that is neither text nor a number.

**Changed behaviour.** `parse()`, `parse_bulk()` and `snap()` read values as `resolve()` and `bulk()` do. A number is read as its text, and a value that is neither text nor a number, such as `True`, bytes or a list, raises `TypeError`. `parse_bulk()` used to scan the printed form of the value, `parse()` raised `AttributeError`, also for a number, and `snap()` gave `None` for such a query. `snap()` skips missing candidates, which used to raise `TypeError`. A NumPy array of times or durations is refused too. `bulk()` used to look up those in nanoseconds as numbers.

**Added.** `parse()`, `parse_bulk()`, `suggest()`, `related()`, `within()` and `Group` methods accept attributes in `to=`, as `resolve()` does, and `snap()` accepts a fallback list. In `related()` and `within()`, an entity without the code or attribute gives `None`. It used to raise `UnknownCodeSystemError`. `Group` methods return the values of attributes as text.

**Changed behaviour.** An `EntityStore` of your own must implement `code_systems()` and `attribute_names()`. A name that they leave out raises `UnknownOutputError` in `to=`, also when an entity has it.

**Changed behaviour.** `Resolver.from_records()` raises `ValueError` for a column in `attrs` that is not in the data. It used to ignore it. A column that is listed but empty in every row is saved with the data, and `to=` accepts its name.

**Removed.** The code keywords of `entity()` and `rk.entity()`, such as `iso3=`, `dcid=` and `wikidata=`. Name the code system with `from_system=`, as in `resolve()`: `entity(iso3="FRA")` is now `entity("FRA", from_system="iso3")`. `alpha_2=`, `alpha_3=` and `numeric=` are `from_system="iso2"`, `"iso3"` and `"iso_numeric"`. An old keyword raises a `TypeError` that shows the new call. The first argument is required, and can be a number, as in `resolve()`.

**Changed behaviour.** `entity()` with a code finds the entity that `resolve()` finds with the same `from_system=`. It now follows `Corrections` and other capabilities with `overrides_stored`, which it used to ignore for a code. It raises `ResolutionError` when such a capability fails.

**Changed behaviour.** `from_records()`, `augment()` and recipes raise `RecordsError` for a CSV row with more filled cells than the header, and give the row. An unquoted comma in a value makes such a row. `from_records()` and `augment()` used to ignore the extra cells, so the later columns got the wrong values, and raised a `TypeError` with `attrs="rest"`. A recipe raised a `ValueError` about a column name. Blank extra cells are allowed.

**Fixed.** `attrs` and `add_attrs` accept columns whose names are numbers beside columns with text names, such as years in a dataframe. This used to raise a `TypeError`. The attribute has the number as text, so `to="2020"` returns it.

**Changed behaviour.** `from_records()` and `augment()` raise `ValueError` for a listed attribute with the name of a code that is read from another column, such as `codes={"sku": "new_sku"}` with `attrs=["sku"]`. `to="sku"` returned the code, and nothing said that the attribute was hidden. With `attrs="rest"` the column is loaded with a warning. Read it from `entity.attributes`.

**Removed.** `ResolutionResult.refinement_hints`, `Scorecard.refinement_hints`, `RefinementHint`, and `country_relation_prefixes` and `country_scoped_type_prefixes` of `RoutingHints`. The hints named a filter without trying it, and the calls printed for an ambiguous result were often ambiguous again. An ambiguous result now prints the ID of each candidate, and the country that an organization belongs to, as in "Ministry of Health, Azerbaijan". Hits of `diagnostics.search()` have that country in `parent_name` and `parent_country`. Pass the one you mean to `entity()`, or use it in `Corrections` for a column. A result with no match prints its closest candidates.

**Added.** `Corrections` in `resolvekit.capabilities` holds the answers that a person has checked. `Corrections.from_csv("review.csv")` reads the file that `BulkResult.to_review()` wrote, once the `chosen` column is filled in, and `Corrections({"Congo": "country/COG", "Atlantis": Reject("not a place")})` takes a dictionary. Open a resolver with `capabilities=[corrections]`. `resolve()`, `bulk()`, `parse()` and `group_of()` then follow the answers, also for blocklisted texts and `from_system=` codes. Case, extra spaces and a leading "the" do not count, unless the exact text has an answer of its own. An ID that the loaded data lacks raises `CorrectionsError` when the resolver opens, with the row and the nearest ID.

**Removed.** `Crosswalk`, `IGNORE`, `CrosswalkError`, `BulkResult.to_crosswalk()` and the `crosswalk=` argument of `bulk()` and of the pandas and polars accessors. Use `Corrections`, which reads the files that `Crosswalk.to_csv()` wrote. `Crosswalk.from_dict(answers)` is `Corrections(answers)`, with `Reject()` in place of `IGNORE`. Exact matches are no longer copied into the file, only answers that a person gave. A corrected row counts towards `timeout=`, where a crosswalk row did not. Each removed name raises an error that names the replacement.

**Changed behaviour.** `BulkResult.to_review()` writes a row for each value and context, with columns such as `context.country`. It used to raise `ValueError` when the rows of one value had different outcomes. A filled row applies to calls that have at least its context. The file also has a `match_reason` column, for values that a capability of your own rejected or that a filter of the call excluded. Blank values are left out.

**Fixed.** `BulkResult.to_review()` keeps the rows that a person filled in when the review file exists. It used to replace the file and lose every choice. New values are added below the filled rows, and columns that a person added stay. The old file is replaced only when the new one is complete. A CSV without the columns `value` and `chosen` is no longer overwritten, and raises `ValueError`.

**Removed.** The political parties "None", "Other" and "Unknown" (`politicalParty/None` and so on), which are values for a missing party in the FEC code list. `suggest()` listed them, and `resolve("Unknow")` found one. The codes `NNE`, `OTH` and `UNK` of `fec:party` have no match now. Declared affiliations such as "Independent" and "No Party Preference" stay.

**Fixed.** A misspelt word that is only part of a name no longer matches. "Atlantis" was read as the Faroe Islands, and "belgias" as the Democratic Republic of the Congo when organizations were loaded, although "Atlantic" and "Belgian" are not matched there. They now give no match, and list the names in `candidates`.

**Fixed.** The name of a column in your own data no longer changes matching. Columns called `prominence` and `country_code` used to change scores, the order of suggestions and the country of a candidate, and `snapshot` made a group ignore `as_of`. They are now attributes like any other.

**Fixed.** `Snapshot.open()` and `Resolver.from_bundle()` no longer raise an error when the cache holds data that another version of SQLite wrote, for example after a Python upgrade. The cache now keeps a file for each version of SQLite.

**Fixed.** `Resolver.from_records()` and `augment()` build cached data again for a new version of SQLite. After an upgrade, a resolver with cached data and one with `cache=False` could have different fingerprints for the same records.

**Fixed.** `country` in `context=` chooses between national agencies with the same name, as the documentation said. `resolve("Ministry of Finance", context={"country": "CZ"})` used to be ambiguous between 19 donors, and returns the Czech ministry. In the bundled data, 427 pairs of an agency name and its donor now resolve. A country without an agency of that name changes nothing. The result stays ambiguous when another organization, such as one of your own, has the name too.

**Changed behaviour.** `EntityRecord` has the fields `prominence` and `country_code`, which only resolvekit's own data sets. Read `entity.prominence` in place of `entity.attributes["prominence"]`. The build fields `source`, `source_reference`, `raw_entity_type`, `source_class_family` and `snapshot` of resolvekit's own data are no longer in `attributes`, and have no replacement. `to=` and `attributes` in `context=` no longer accept any of the seven names unless your own data has a column with that name. `centroid_lat` and `centroid_lon` stay.

**Changed behaviour.** `parse()` uses the `parse_policy` of a pack class that you register for a domain, without adding rules for places. If your pack holds continents, set `excluded_types=frozenset({"geo.continent"})` to leave them out as before. Subclasses of `GenericPack` that do not set `parse_policy` keep their results, unless they are registered for `geo` or `org`.

**Changed behaviour.** A subclass of a built-in pack that you register for another domain stores your records by the rules of the built-in pack. `from_records()` with an `OrgPack` subclass, or with a `GenericPack` subclass registered for `geo` or `org`, used to raise `IncompatibleFeatureSchemaError`. The `GenericPack` subclass reads a column such as `iso3` as a code only if you list it in `codes`.

**Changed behaviour.** In `suggest()`, the rules for the types of places apply only in the `geo` domain. They used to apply to every record with a type such as `geo.city`, also in your own domain or in `org`. For `from_records()` with `domain="custom"` and such types, three things change. `fuzzy="auto"` corrects misspelt names of cities and of `geo.admin2` to `geo.admin5`. These names count towards its limit, so with more than 25,000 names in the domain it corrects no name of any type, unless you pass an `entity_type` with fewer. A complete name or alias, such as "Germ", always comes before longer names that start with it. `ranking_quality` is `"unranked"`, because your records have no prominence. To keep the old rules, load the records with `domain="geo"`, which also applies the other matching rules of places. A pack class registered for `geo` has them if it is a subclass of `GeoPack` or declares `suggest_rules`. Results over the bundled data do not change.

**Changed behaviour.** Review files start with a byte order mark, so Excel shows accents correctly. To read one with the `csv` module, use `encoding="utf-8-sig"`. `to_review()` and `Corrections.from_csv()` read files that Excel saved, with a byte order mark or with semicolons or tabs, and ignore capitals in the names of the columns. `Crosswalk.from_csv()` used to raise `ValueError` for them. `to_review()` and `Corrections.from_csv()` raise `ValueError` for a row with more cells than the header, because an unquoted comma moves the choice to another column, and for two columns with the same name.

**Changed behaviour.** `Resolver.from_records()` and recipes with records refuse a table in which two records have the same ID. They used to become one entity with the first name and a mix of the attributes, so the second name was not found. To give an entity several aliases, put a list in the alias column of one record. `augment()` still accepts several rows for one entity. It raises `RecordsError` when these rows create an entity and give it names that would be lost, because it stores one name and the aliases.

**Changed behaviour.** `augment()` with `on_miss="mint"` raises `RecordsError` when two rows give one new ID different codes in the same system, or different values of an attribute. It used to keep the last code and the first value, and drop the others without a message. Rows that link to a loaded entity still do that. When a code system is looked up in one column and added from another, a value to add in any row now wins over the looked-up values of all of them.

**Added.** `RecordsError` lists every record that `from_records()`, `augment()` or a recipe cannot use, and not only the first. The message counts the problems of each kind and gives the first records. Each entry of `problems` has the row, column, code and message, and `same_as` is the row that holds a repeated ID already. `augment()` reports values that cannot be stored before rows that it cannot link, and a recipe reports missing IDs first. It is a `ValueError`, as before. Rows are counted from 0 everywhere. Messages about missing IDs counted from 1.

**Changed behaviour.** `to=` returns your own `flag` or `numeric` column when loaded data has one, as a code or an attribute. An entity without a value in that column has none. Before, `to=` returned the built-in value or `None`. `entity.flag` is still the emoji.

**Changed behaviour.** `Resolver.from_records()`, `augment()` and recipes with records raise `ValueError` for a listed code system or attribute that `to=` cannot return because a built-in output has its name: `name`, `aliases` and names that start with `name:`, a code called `continent` or `numeric`, and an attribute called `iso2` or `iso3`, unless it repeats the code column. The error lists every such column. `to=` raised `OutputMissingError` for them, gave empty cells in `bulk()`, or returned the built-in value. Use another name, such as `codes={"my_name": "name"}`. Declare a `continent` or `numeric` column as an attribute. With `attrs="rest"`, an unlisted column with such a name is loaded with a warning.

**Changed behaviour.** `resolve()`, `bulk()`, `parse()`, `snap()` and the other calls that take `context=` raise a `UserWarning` when `entity_types` or `parent_ids` names something that nothing loaded can match. With organization data, any ISO 3166-1 country is a valid parent, because it limits national agencies to that donor. `entity_types` needs full types, so `{"geo"}` warns. For an unknown type, the warning names the module that holds it, or the nearest loaded type. Results do not change.

**Changed behaviour.** The `context=` of `suggest()` takes only `hints`, for your own rerankers. Filters in it did not change the suggestions, and now raise `TypeError`. `SuggestCase` in `resolvekit.evals` no longer takes `context`, and a dataset JSON with it on a suggest case raises `ValueError`. Remove them, and narrow the suggestions with `domain=` or `entity_type=`.

**Changed behaviour.** A code that several places own is now ambiguous when `from_system=` is not given, unless one of them is a country and the others are regions inside it. The printed result and `AmbiguousResolutionError` name the systems that settle it. `snap()` returns `None` when two of its candidates own the code. "ANT" was the ISO code of the Netherlands Antilles and is the Olympic code of Antigua and Barbuda. It used to give the first, and now lists both.

**Changed behaviour.** `attributes` in `context=` filters by stored attributes in every domain, including your own records. `resolve("Enrolment", context={"attributes": {"sex": "Female"}})` used to ignore the filter, and now accepts only a record with that value. A list accepts any of its values. A record without the attribute does not match, and a name that no loaded record has raises a `UserWarning`.

**Changed behaviour.** A context key that none of the searched domains can apply raises `UnknownContextKeyError`. With a resolver that holds only your own records, `context={"country": "GB"}` used to be ignored, and returned records of other countries. `country`, `parent_ids` and `as_of` apply to places and organizations, and `entity_types` and `attributes` to everything. `UnknownContextKeyError.domains` names the domains searched. `ResolutionContext` refuses fields that it does not have.

**Removed.** The context key `languages` and `RefinementHint.LANGUAGES`, which did not select names by language. Names in every stored language are searched, so leave the key out. Its only effect was that a retired place could be ambiguous with its replacement. The undocumented attribute `membership_org` is gone too. Use `parent_ids` with the group instead.

**Changed behaviour.** Every query is looked up in all loaded domains, and the strongest match wins. The shape of the text used to select the domains, so a resolver that held countries and your own records did not find your codes or your misspelt names. With `"Acme Logistics"` and the code `"A7"` in your data, `"Acme Logistcs"` and `"A7"` now match, as they do without the countries. In the bundled data, of 1,500 names of organizations with one or two typing errors, 43 more match, such as "Reserve Bnak of India", and no match is lost. "Dubai", "Abu Dhabi" and "Pacific" used to be ambiguous with organizations that only contain the word, and now give the place. If a code in your data is also the name of a country, the text now means your record, and if it is also the code of a country, the result is ambiguous. Lowercase and title-case text of up to three letters, such as "in", still does not match the abbreviation of a bundled organization, unless you pass `domain="org"` or organization types. When `country` in the context rules out a country, a match on part of the name of an organization no longer replaces it, so `resolve("Japan", context={"country": "FR"})` gives no match.

**Removed.** `RoutingMode`, the `routing_mode` argument, the `routing_mode` field of `ResolverSpec`, `ResolverInfo` and `ResolverSettings`, and `scoring_fn`, `keywords` and `supported_languages` of `RoutingHints`. The argument and the recipe field raise an error that names `domain=`. Every loaded domain is searched, as with `routing_mode="hybrid"`.

**Changed behaviour.** `Resolver.within()` with no `as_of` now returns the edges valid today. `within("Europe", entity_type="geo.country")` no longer lists Czechoslovakia, East Germany or Yugoslavia. Pass a past date such as `as_of="1980-01-01"` to include them. Continent and subregion walks load each record once.

**Changed behaviour.** Three entities have corrected regions. `Resolver.within()` now returns Kosovo for Europe and Southern Europe. UN M49 has no entry for Kosovo, so its region follows the UN's World Population Prospects 2024. The Netherlands Antilles is returned for the Caribbean only with an `as_of` before its dissolution on 2010-10-10. East Germany moves from Western Europe to Eastern Europe (`m49/151`), following the UN Demographic Yearbook 1985.

**Fixed.** Centre-Val de Loire, Pays de la Loire, Provence-Alpes-Côte d'Azur and Corsica now have `country/FRA` as a parent in `geo.admin1`, as well as Metropolitan France. `within("Europe")` and `within("Western Europe")` left out these four regions and everything below them. With `geo.admin1` and `geo.admin2` loaded, `within("Europe", entity_type="geo.admin1")` now includes Corsica, and `within("Europe")` returns 79 more areas.

**Added.** Places directly in Guadeloupe, Martinique, French Guiana, Réunion and Saint Martin now have the European Union as a parent. These territories are outermost regions, which are part of the EU. `within("EU", entity_type="geo.admin1")` includes Basse-Terre in Guadeloupe. Places in French Polynesia and New Caledonia do not get this parent. Bélep, Koné and Poya, three communes of New Caledonia, lose their direct link to France. They are still within France through New Caledonia.

**Changed behaviour.** A territory no longer inherits the regions, unions and statistical groups of its sovereign, in `within()` and in the `parent_ids` context. It is still within the sovereign's country and its own region. `within("EU", entity_type="geo.country")` returns the 27 member states, where it used to return 39 countries, including French Polynesia. `resolve("French Polynesia", context={"parent_ids": ["EuropeanUnion"]})` returns no match, and `parent_ids=["country/FRA"]` still finds it. The lists for the OECD and the OECD DAC lose their members' territories in the same way, and the UN groups "Americas" and "Northern America" lose American Samoa and Guam. With `parent_ids`, continents and M.49 subregions change too, so Europe no longer accepts French Polynesia or Saint Helena. In `within()`, `entity_type="geo.country"` now only filters the output. In your own data, it used to hide a country linked to an area of another country. Metropolitan France (`country/FXX`) is treated as a territory of France.

**Changed behaviour.** `Resolver.within()` and the `parent_ids` context take the members of a published group from the same lists as `group()`, on `as_of` or today. `within("EU", entity_type="geo.country", as_of="2018-01-01")` returns 28 countries, including the United Kingdom, where it used to return today's 27. `within()` also accepts a `Group`, and `within()` and `parent_ids` take the ID or the name of any group, including a group from your own data. A `contained_in` link that puts a group in an area does not bring the members of the group into that area. Groups that used to contain nothing now contain their members, and the UN's Small Island Developing States gain Anguilla, American Samoa, Guam, Montserrat, the Northern Mariana Islands and the British Virgin Islands. An `as_of` before the published list starts raises `GroupCoverageError`. In `bulk()` with a column of dates, such rows have no match and follow `on_no_match`. An organization or area that contains nothing no longer hides the group with its name, so `within("WTO")` returns the members of the World Trade Organization instead of an empty list.

**Changed behaviour.** `within()` and `parent_ids` read the name of a region as `group()` does. `within("North America", entity_type="geo.country")` gives 41 countries, where it used to give the 5 of Northern America, and `within("World", entity_type="geo.country")` gives 248. An ID such as `wikidataId/Q49` keeps its answer. A name that publishers use for different countries, such as "MENA" or "Middle East and North Africa", raises `AmbiguousGroupError` when no region with that name has any of them. `parent_ids` accepts the name of a region, such as "Africa". In `within()` and `parent_ids`, a name in your own data means your record if a `contained_in` or `member_of` link in your data points to it. Otherwise it means the region or the group.

**Performance.** `Resolver.within()` reads each level of containment with one query. On the full geographic packs, the names of all places in Europe take 1.1 seconds and 172 MB of memory instead of 18 seconds and 1.7 GB, and their 206,341 records take 5.4 seconds and 414 MB instead of 16 seconds and 1.7 GB. The names, codes, relations and attributes of a record are built when they are first used, so `entity()` takes about half the time for a record that was read before. The `geo.countries` database is 18% smaller.

**Changed behaviour.** When the query is a name or code of several candidates, `snap()` returns the one that `resolve()` would choose if only the candidates existed, or `None` if it would find the query ambiguous. `snap(query="Congo", candidates=["Congo-Brazzaville", "Congo-Kinshasa"])` used to return `country/COD`. In the bundled data this applies to 116 names and codes with two to ten owners, most of them ministries, such as "Federal Ministry of Finance" of Austria and Germany. "Cyprus" still means the country and not its aid agency. `PreferTypes` applies to such a choice.

**Changed behaviour.** `snap()` checks inexact matches more strictly at the default `max_distance` or below. An inexact match passes when the query equals one of the candidate's names. Any other query must resemble one of those names or lead to the candidate in an unrestricted search, and must not exactly name an entity outside the list. `snap(query="republic", candidates=["country/CZE"])` now returns `None`. Pass a larger `max_distance` to accept looser matches. In `suggest()`, a complete word inside a name now counts as `token_prefix`, so "york" ranks New York as it ranks North Yorkshire. Names such as "France (FRA)" and "Republic of Moza" now match by name evidence. A name with its code matches when both belong to the same entity, and a geographic name with a cut last word matches by prefix.

**Organization data** adds six entities and publisher identifiers for share-class FIGIs, SEC CIKs, World Bank IDS counterpart areas and FEC party codes. Use explicit systems for codes shared by different registries.

**Changed behaviour.** Countries no longer have links to published groups in `entity().relations` and `related()`. The `geo.countries` pack loses its 1,637 `member_of` links and the 387 `contained_in` links to groups such as the least developed countries, the OECD and the European Union. `groups(member="Kenya")` lists the groups of a country, and `group("NATO").members()` gives the members of one. Links to regions and to other countries stay, as do the names of the groups. In `within()` and `parent_ids`, the least developed countries lose Bhutan, Lao PDR and São Tomé and Príncipe, which have left the category. The G20 loses 24 countries that are in it only through the European Union, and the OECD's Eastern Africa loses the Democratic Republic of the Congo. With a past `as_of`, countries that joined the OECD or the East African Community later are left out. The category "Countries unallocated by income" loses eight members of the East African Community.

**New API** `resolvekit.catalogues.development_finance()` opens an offline DFO and UN resolver with 255 entities and `dcid`, `dac` and `undata:org` identifiers. The separate `resolvekit.catalogues.china_statistical_areas_2023()` resolver covers 1,326 verified historical statistical areas. The geographic packs support `undata:coo` and `undata:counterpart`.

**New API** `group()` and `groups()` give the members of published groups, on `Resolver` and at module level. `group("EU").countries(to="iso3")` returns codes, and `members()` also returns the lines that are not countries, such as "Africa, regional" in the OECD's lists. `groups("Africa")` lists each publisher's definition with its edition, and `group("Africa", source="OECD")` opens one. `groups(member="Kenya")` lists the groups of a country. `as_of` takes a date or an ISO string, and a date before the published list starts raises `GroupCoverageError`. `Group.contains()` tells which values of a table or list are members, and `group_of()` gives the group of each value in lists such as the World Bank income groups, on one date or a date for each row. `group_of(countries, source="EU Member states", as_of=dates)` tells who was a member on the date of each row. `Group.history()` gives the dates on which each member joined and left. `Group.citation` names the publisher, edition and address. `member_of` links in your own data add groups, or add members to a published group. `as_of` also takes a `numpy.datetime64`. The new public names are `group`, `groups`, `group_of`, `Group`, `GroupList`, `Membership`, `AmbiguousGroupError`, `GroupCoverageError`, `GroupTermsWarning` and `UnknownGroupSourceError`.

**Names and values in groups.** `group("South Asia")` and `group("Latin America")` raise `AmbiguousGroupError` with one call for each publisher, because publishers use these names for different countries. So do "MENA", "LMIC" and "LMICs". `group()` also finds "Commonwealth", "CoE", "LAS" and "SSA", and `group()` and `groups()` accept the entity ID of a region, such as the one that `resolve_id("Africa")` returns. `groups(member=)` finds the lines that a publisher adds up without a country, such as "Indus Basin". `group_of()` reads `YUG` and `SUN` as the country that the World Bank's list had on the date. A name that several places share counts as a member if all of them are members, and gets a group if all of them are in the same one.

**Warnings from `contains()` and `group_of()`.** The warning names the values read by correcting their spelling, the publisher's codes that another member has too, such as the World Bank's `CHI`, and, for `contains()`, countries that the list leaves out, such as Kosovo in the UN's Europe. A date before a list that is known only in its current edition raises `GroupCoverageError`, which says to leave out `as_of`.

**Terms of the sources.** Every country group list states what the terms of its source allow: 79 of the 92 lists are `open`, 10 `restricted` and 3 `unstated`. `groups(reuse="open")` returns the groups of the open lists. `Group` has `reuse` and `read_on`, `Group.citation` ends with the licence, `GroupList.citation` has one line for each list, and a printed group shows the terms if its source is not open. `GroupTermsWarning`, a `UserWarning`, names a list that is not open. `group()`, `group_of()`, `within()`, and `resolve()`, `bulk()`, `parse()` and `snap()` with such a group in `parent_ids` give it once for each call. `groups()` does not. `warnings.simplefilter("ignore", resolvekit.GroupTermsWarning)` silences it, and `"error"` raises it. [NOTICE.md](src/resolvekit/NOTICE.md) has the terms of each source.

**Country groups** now come from 92 lists by 62 publishers, with 352 groups. They include the regions of the UN, World Bank, IMF, OECD, FAO, ILO, WHO, UNICEF, UNDP and Our World in Data, income and development categories, and the members of international organizations. The World Bank income groups go back to the fiscal year 1989. The [list of country groups](docs/reference/country-groups.md) gives the edition, source and first date of each one. `scripts.data_maintenance.refresh_groups` reads 37 lists again from their sources and compares 37 more with other data, and a monthly workflow opens a pull request with the changes. A change to a list whose source gives no dates is dated the day on which it was first read, unless the official day is known. A scheduled exit has its date, such as Moldova's from the CIS on 2027-04-08, and a refresh keeps that date while the source still has the member.

**Removed.** `Resolver.members_of()`, `Resolver.is_member()` and `Resolver.known_groups()`. Using one raises `AttributeError` with its replacement.

**Removed.** `Resolver.resolve_explained()`, `resolve_detailed()`, `available_packs`, `data_version_summary()`, `store_for()`, `store_for_domain()` and `pack_normalizers`, which served other parts of the package. Use `resolve(...).explain()` for the first, which gives the same scorecard. Use `resolve()` and `explain()` for `resolve_detailed()`, `domains` for `available_packs`, and `info.data_version` for `data_version_summary()`. The stores and the normalizers are internal and have no replacement. Read the data with `entity()`, `names()`, `related()` and `within()`. An old name raises `AttributeError` that says what to use. A subclass that overrides one of these gets no error, and its method is not called.

| Removed | Use |
| --- | --- |
| `members_of("EU")` | `group("EU").countries()`, or `members()` to include what is no country |
| `members_of("EU", as_codes="iso3")` | `group("EU").countries(to="iso3")` |
| `is_member("France", "EU")` | `group("EU").contains("France")` |
| `known_groups()` | `groups()` |

Four results differ from those of the removed methods. The lists of the DAC, the small island developing States and the ODA recipients start on 2026-12-24, so `group("DAC", as_of="2025-12-31")` raises `GroupCoverageError`, where `members_of()` returned the current members with a warning. Most lists by region have no history either, so use them without `as_of` for a table with several years. Group names are matched exactly and are not corrected for spelling. An ID that two packs hold raises `AmbiguousGroupError`, where it used to raise `AmbiguousResolutionError`. `to=` returns one code for each member.

**Removed.** `resolvekit.diagnostics`, `resolvekit.calibration.train_calibrator()`, `TrainResult` and `CalibrationDataset`, the builder presets `geo_base()` and `all_modules()`, and the `EntityFilter` fields `include_entity_ids` and `include_relation_types`. Use `resolvekit.default().diagnostics` for the first. To fit a calibrator, use `resolvekit.calibration.fitting`. For all modules, build a `BuildPlan` from the recipes of `presets.geo()` and `presets.org()`. `EntityFilter` raises an error for an unknown field, where it used to ignore it, so a build run started with an earlier version cannot be resumed.

**Removed.** `resolvekit.calibration.train_model()` and `ModelTrainResult`, the functions `find_f1_threshold()` and `find_exact_code_min_score()` that only it used, `resolvekit.calibration.fitting.fit_stratified()`, and `resolvekit.builder.pipeline.build_inspection_adapter_registry()`. In place of `fit_stratified()`, build a `StratifiedCalibrator` from two fitted calibrators. In place of the last, use `build_adapter_registry()`.

**Removed.** The helpers of `OrgDataPackBuilder`, such as `add_org()` and `add_acronym()`. Use `add_entity()`, `add_name()`, `add_code()` and `add_relation()`. `GenericDataPackBuilder`, for which `BaseDataPackBuilder` does the same, and `set_base_modules()` on `GeoDataPackBuilder` and `OrgDataPackBuilder` are also removed. To link rows in a builder, call `configure_byod("verified", normalizer=GeoNormalizer())`, with the normalizer of the domain, and pass `borrowed_store=SQLiteEntityStore(path)`, with the `entities.sqlite` of a datapack, to `link_and_add()`. The class is in `resolvekit.core.store`. So are the functions `type_constraint()` and `temporal_constraint()` in `resolvekit.shared`. Use `TypeConstraint` and `TemporalConstraint`. `resolvekit.core.store.CompositeStore` is removed too.

**Changed behaviour.** A row that `augment()` adds as a new entity, and that has no ID of its own, gets an ID such as `my_data/<hash>-0`. It used to be `my_data/0`, which a second table could take as well. The hash changes with the rows, the options and the base data, so name an ID column with `columns={"id": ...}` when you store the IDs.

**Removed.** Names that nothing used, or that held wrong values:

- `ResolutionResult.trace` and the class `Trace`, which were never filled. `to_dict()` and `to_json()` no longer have the key `trace`. Use `result.explain(verbosity="full").trace_events`.
- `ResolutionResultList`. `bulk()` returns a `BulkResult`.
- The reason codes `MODEL_MISSING_FALLBACK_USED`, `CONTEXT_PARENT_NOT_FOUND` and `CONTEXT_TYPE_MISMATCH`, which no result had.
- `get_source()` on the domain packs. Look the source up by name in `pack.sources`.
- `GeoPack.DATAPACK_DIR`.
- `constraints_ms`, `features_ms`, `scoring_ms` and `decision_ms` in the timing of a scorecard, which did not measure those steps.
- `GeoLinker` and `OrgLinker`. Use `BaseLinker`.

**Changed behaviour.** `resolvekit.calibration` raises an error in cases that it used to accept. A failed download or parse and an unknown adapter or domain used to be logged and left out. An example whose resolution ends in an error used to be kept without a label. An example with no match is still labelled. An empty evaluation set used to give metrics of 0.0. In `resolvekit.builder`, a failed CLDR, GeoNames or Wikidata request, or a pack's unreadable `metadata.json`, now fails the build. Multilingual country names no longer fall back to Babel, and `resolvekit[data]` no longer installs it.

**Changed behaviour.** In the builder, `fetch_raw_chunk()` of a source adapter from `adapter_builder=` returns a `RawChunk`, and `normalize_raw_chunk()` takes a `RawChunk` and returns a `NormalizedChunk`. Both are in `resolvekit.builder.sources.datacommons`, and dicts are no longer accepted. The builder uses filtered discovery and inspection when the adapter has the method, and no longer reads `supports_filtered_discovery()` or `supports_inspection()`. `BuildOptions.discovery_parent_batch_size` now applies to every geographic discovery and to `inspect()`.

**Changed behaviour.** A `member_of` link in your own data with a date that is not in ISO form, such as `31/01/2010`, raises `ValueError` in calls that need that date. It used to be compared as text.

**Changed behaviour.** `bulk()` with a column of `parent_ids` or `entity_types` checks the names in every row, where it used to check the first row only. A parent name that several groups share raises `AmbiguousGroupError`, and a link with an unreadable date raises `ValueError`, whatever `on_error` is. An unknown parent or type gives one `UserWarning` for each name in a call. A column of `as_of` with NumPy years, months or weeks raises `ValueError`, where it used to mean their first day.

**Fixed.** `within()` with `entity_type="geo.country"` finds a country that the data of another module links into an area. `within()` and `related()` accept a `numpy.datetime64` as `as_of`, if its unit is a day or shorter. A warning from the Polars accessor points at the line of the expression.

**Matching fixes** preserve the base name and type when augmenting a resolver, enable parsing and suggestions on augmented resolvers, and stop lowercase country codes from matching ordinary words. Organization aliases now support lists, punctuation and exact lookup. Country and parent filters now follow deep administrative paths. Shared village names preserve exact alternatives above the score floor. Module ordering is deterministic.

**Code and alias precedence.** Bundled organization aliases no longer make country codes ambiguous. `resolve("AUS")`, `"CAF"`, `"NCL"`, `"EC"` and `"TL"` resolve to the country again when organization modules are loaded. An alias from your own data (`from_records`, BYOD datapacks, third-party modules, `augment`) that equals a code still makes the result ambiguous. Codes in `fec:party`, `wb:ids:counterpart` and `elstat` from your own data match bare text, and the bundled rows still need an explicit system. A numeric OECD agency alias resolves when the caller's country or parent context names its donor. When exactly one organization candidate matches a name or code exactly and every rival came only from full-text or fuzzy search, the exact match wins. `"IsDB"`, `"AfDB"`, `"ADB"`, `"IDB"`, `"WHO"` and `"EIB"` resolve to the institution instead of tying with funds named after it, and `"IsDB"` and `"Islamic Development Bank"` resolve to the same record. A national OECD agency wins this way only when the country or parent context names its donor, so `"government"` alone stays ambiguous. Hyphenated place names such as Ha-Noi resolve like their spaced forms, and list-valued alias cells read from Parquet split into separate aliases.

**Changed behaviour.** The default resolver, `Resolver.auto()`, `Resolver.from_modules()` without `module_ids` and `ResolverSpec(sources=[Modules()])` load only the modules whose data ships with an installed package, including packages other than resolvekit. They used to add every downloaded module, so two machines with the same packages could give different answers. Load downloaded data by name, with `Resolver.from_modules(module_ids=["geo.countries", "geo.cities"])`, and use `rk.override()` to apply that resolver to module-level functions. `auto_download=True` downloads a module only when a resolver names it. An installed overlay on a module that is downloaded also loads only by name. If the cache holds a named module only as another data release, `DataPackNotAvailableError` says so, and its new attribute `other_release_module_ids` lists the module. `rk.configure()` no longer closes the default resolver that it replaces: a resolver, view or group obtained from it keeps working, and its connections close as soon as nothing uses it. A result needs its resolver to be alive for `explain()`, and for shortcuts such as `iso3` when its `entity` is not populated. `rk.reset()` still closes it.

**Organization names.** `Resolver.auto()` and other resolvers with several domains now find a name that any domain holds exactly. Names such as `"ECOWAS"`, `"Bank of Thailand"` and `"DANONE"` used to return no match, and `"UNIDIR"` returned the United States. Your own organization data loaded beside `geo.countries` is found by every name and alias, including short ones such as `"ec"`. Lowercase words such as "in" and "no" still do not match bundled abbreviations. A name shared by several records returns an ambiguous result, so `"CIRAD"` no longer resolves to a geographic record. Ambiguous results list exact matches before weaker ones. A country name that an aid agency also reports under, such as `"Malta"` or `"Türkiye"`, resolves to the country and lists the agency after it. A multilateral agency's alias that equals a country code, such as `"CAF"`, is listed the same way. Names stored with punctuation, such as `"Amazon.com, Inc."`, now match exactly. The data source records `dc/s/UnitedNationsUn` and `c/s/2` are removed, because `groups/UN` and `groups/OECD.DAC` already hold the United Nations and the OECD Development Assistance Committee.

**Changed behaviour.** `entity()` and `rk.entity()` raise `UnknownCodeSystemError` for a code system that no loaded pack has, such as `entity("DEU", from_system="is03")`, as `resolve()` does. They used to return `None`. A code that matches nothing still returns `None`.

**Fixed.** `domain=` works on a resolver opened with the default options. `resolve("United States", domain="geo")` used to raise `ValueError`. `resolve()`, `resolve_id()`, `bulk()`, `entity()`, `snap()`, `to()` views, the module-level functions and the dataframe accessors now search exactly the domains you name. `domain=` takes precedence over the domains that `entity_types` implies. A domain that is not loaded still raises `UnknownDomainError`. `entity()` now applies both rules to entity IDs and codes as well as names. `entity("country/USA", domain="org")` returns `None`, where it used to return the United States, and `entity("USA", from_system="iso3", domain="typo")` raises, where it used to return `None`.

**Entity IDs and stored names** are accepted by the graph methods. `related()`, `within()` and `diagnostics.unresolved_relations()` take IDs without a slash, such as `"AfricanDevelopmentBank"`, and find any stored name, such as `"Weißrussland"`. An exact ID wins over a name with the same text. A name stored by several records raises `AmbiguousResolutionError`, including when they store it with different punctuation, so `related("Joint United Nations Programme on HIV/AIDS")` no longer follows one of them. An ID that two domains both hold raises the same error in these methods and in `entity()`, where `domain=` selects one record. `within()` still prefers a continent or subregion. In `Resolver.auto()`, `"UNWomen"` now gives the record with that ID instead of `org/oecd:agency:1022:5`.

**Added.** `is_spelling_correction` on `ResolutionResult` and `CandidateSummary` is true when a match was reached only by correcting the query's spelling. `match_tier` is `fuzzy` for these. Across domains, a correction ranks below a code, name or acronym match and level with a full-text match. Of a correction and a full-text match, the more confident one comes first, and the result is ambiguous when they are close.

**Changed behaviour.** A match found by correcting the spelling now reports the tier `fuzzy` and the reason `fuzzy_match`. "Germny" used to report `exact_name` and `exact_name_match`, and some names with two wrong letters reported `fts`. Its score is below that of the same name typed correctly, and usually falls with each wrong letter: "Germany" scores 0.95 and "Germny" 0.81. `min_tier="fts"` now also rejects names with two wrong letters, such as "Mozambqeu". Organization corrections set `is_spelling_correction` too. Names with another hyphen or space, such as "Guinea Bissau" and "Burkina-Faso", are exact. Misspelt names in custom data are labelled as corrections too. A name that only lacks its accents, such as "Republique du Cameroun", also reports `fuzzy`.

**Changed behaviour.** A spelling correction is accepted only when no other name is as likely. A rejected correction is never the answer: the result is no match with the reason `weak_spelling_correction`, and the correction stays in `candidates`. "Portland" no longer resolves to Poland, nor "Juba" to Cuba.

**Changed behaviour.** Text that is only part of the name of an organization, group or statistical region no longer matches it. "Total" used to resolve to the DAC members, "Aviation" to the Croatian Civil Aviation Agency and "Developing countries" to the Landlocked Developing Countries. They now give no match with the reason `partial_name`, and `candidates` lists the names that contain the text. "Canon" and "Croatian Civil Aviation" still resolve, and so does "Resources for the Future" without the bracket at its end. The same check applies to a corrected spelling: "Developping countries" no longer gives the Landlocked Developing Countries. "African" and "European" no longer give the African Union and the European Union. Other short forms that used to resolve, such as "Telekom AG" for Deutsche Telekom AG, now need the full name or an alias of your own, which `Resolver.augment()` adds.

Text that is part of several names, such as "Development Bank", used to be ambiguous and is now also no match. `on_ambiguous="best"` used to pick one of those names and now gives no answer, `on_ambiguous="raise"` no longer raises `AmbiguousResolutionError`, and `require_id()` raises `ResolutionError` with the status `no_match` instead of `AmbiguousResolutionError`. "Middle East" gives the UN region, where it used to give the DAC group, also in `parse()`. `snap()` resolves the candidates that are not entity IDs in the same way, so it skips a candidate such as "Rural Affairs". Pass the full name or the entity ID. Other `parse()` results, the way `snap()` compares a text with its candidates, and `suggest()` are unchanged.

**Changed behaviour.** A company whose name you type in full matches with another legal form, or with one that its stored name lacks. "Canon Ltd", "Danone Ltd" and "Nike Ltd" resolve. They used to give no match. The first words of a name with a legal form, as in "Samsung Ltd", are still no match. Text that ends in a legal form does not match an organization of another type, a group or a statistical region, unless one of its names ends in the same form, or you type a name in full that ends in another one. "World Bank, Inc." is no match, where it used to give the World Bank IDA, and "MCC Ltd" does not match the agency with that acronym. "Pty", "SAS", "BV", "Oy" and other common abbreviations now count as legal forms.

**Changed behaviour.** `augment()` links a row by name to a company whose stored name has no legal form, whatever form the row has, so "Danone SAS" links to Danone, as "Danone Ltd" did. "Canon Ltd" does not link to "Canon Inc.", as before. It no longer links a row to an organization of another type whose names have another legal form or none. "World Bank Ltd" used to link to the World Bank.

**Fixed.** Full-text search finds names with punctuation inside a word. "U.S. Department of Education" and the names of other agencies that start with "U.S." used to give no match without the bracket at their end.

**Fixed.** When no domain matches a name, the result keeps the most confident near miss from any domain, with that domain's reason. It used to come from the first domain in alphabetical order.

**Added.** `min_tier` on `resolve()`, `resolve_id()`, `bulk()`, `Resolver.to()` views and the pandas and polars accessors sets the weakest kind of match to accept: `"exact"` (a code or name) or `"fts"`. Fuzzy matches and spelling corrections never qualify. Weaker candidates are dropped, and an input with none left returns no match with the reason `below_min_tier`. The default accepts every match, as before.

**Changed behaviour.** `min_tier="fts"` now refuses every spelling correction, as documented. It used to accept some corrections reported as `fts`, among them two-edit corrections and names corrected one word at a time. "Untied Kingdm" still resolves to the United Kingdom, now with `is_spelling_correction=True`, and gives no match with `min_tier="fts"`. Expect fewer matches at that setting.

**Fixed.** In `resolve()`, `resolve_id()`, `bulk()` and `snap()`, spelling correction no longer replaces the name of one entity with another's when a name of four or more letters would change by two edits or more. The name can have several words and punctuation around it. "Republic of Slovakia" gave Slovenia, "República de Chipre" gave Chile, "Republic of Niue." gave Niger and "Republic of North Sudan" gave South Sudan. The wrong country is no longer returned or listed as a candidate. "Republic of Nigeria" now resolves to Nigeria instead of being ambiguous. `suggest()` is unchanged: it ranks close spellings, and `suggest("Republic of Slovakia")` still lists Slovenia first.

**Fixed.** `explain()` works for a mention from `parse()` or `parse_bulk()` when the resolver has a `default_timeout` that is shorter than the explanation takes. It used to raise `ExplainNotAvailableError`.

**Fixed.** `explain()` says "Spelling corrected to" only when the match rests on the correction. It used to say so for some exact names too, such as "Delta Air Lines, Inc.", without saying that the name matched exactly.

**Fixed.** `primary_source` on the scorecard from `explain()` names the source that decided the match. It used to name the source with the highest score, which was often the fuzzy comparison that every candidate gets, even for a stored alias such as "Gates Foundation".

**Fixed.** `diagnostics.inspect()` lists code matches in the order of their code systems' names. The order used to change between runs, and so did the system shown for an entity that several systems match.

**Added.** `prefer_types` on the same calls breaks a tie in favour of an entity type. `prefer_types="org.institution"` resolves "OSCE", the acronym of an institution and of an agency in Peru, to the institution. It applies only when exactly one entity of that type carries the text as a code or name.

**Added.** `explain()` says when `min_tier`, `prefer_types` or `PreferTypes` changed the outcome, in the new field `Scorecard.applied_rules` and in every rendered form. For `min_tier` it names the entities refused, the tier they matched at and the tier required. For a type preference it names the type, the entity chosen and the entities it was chosen over. The scorecard used to show only the decision before the rule, so a result with no match could be explained as resolved. Its other fields still describe that decision.

**Added.** When a filter, such as `entity_types` in the context, removed candidates and the reasons include `filtered_by_constraint`, `Scorecard.applied_rules` names the filter. This includes lookups with `from_system=`. If a filter removed the answer of a capability, the rule names the capability too. The filter `domain` stands for the argument `domain=`.

**Fixed.** `total_ms` in the timing of a scorecard used to leave out the work before the first trace event and after the last one, such as the search for close spellings when nothing matches.

**Fixed.** `explain()` gives the name that matched, as in `matched name "holland" exactly`. It used to say that the canonical name matched, also for an alias. "Primary Source" in the rendered forms is the source that decided the match.

**Changed behaviour.** The text, Markdown and HTML forms of a scorecard start with the same fields. "Primary Source" moves there from "Match Details". In Markdown each field is a list item, and names and queries are escaped. The HTML form adds the reasons, capability answers, pack and match tier. It shows the score as a percentage and only with an entity, calls "Source" "Primary Source", and leaves out "Normalized" when it equals the query. `verbosity="minimal"` leaves out the evidence text, as documented.

**Changed behaviour.** `explain(verbosity=)` accepts its values in any case, such as `"FULL"`. `Verbosity.coerce(value)` is removed. Use `Verbosity(value)`.

**Changed behaviour.** A country in the `parent_ids` context, such as `"country/KEN"`, now excludes the national aid agencies of other donors, so "Ministry of Industry and Trade" no longer matches the Czech agency under it. The `country` context is still only a hint. Leave the country out of `parent_ids` to search every donor's agencies.

**Changed behaviour.** The `country` context now accepts the country itself. `resolve("Russia", context={"country": "RU"})` returns `country/RUS`, where it used to return no match, and "Cyprus" with `CY` used to return an aid agency. Codes match too, and names with one wrong letter, in `resolve()`, `bulk()`, `parse()` and `snap()`. A stored name of other entities and a part of a name do not match the country, so "Guinea" with `GW` still returns no match. A name shared by a country and a place inside it, such as "Luxembourg" with `LU`, now gives the country. Add `entity_types` to get the place. `parent_ids` still leaves out the parent. A country code that no loaded country has, such as `"ZZ"`, raises a `UserWarning` when country data is loaded. No record is in such a country, so the result is no match. A country name whose country has no alpha-2 code, such as `{"country": "Kosovo"}`, now restricts the results to that country. It used to have no effect.

**Changed behaviour.** Each organization now has one record. The data used to hold UNICEF five times: as a donor, a lender, two aid agencies and a UN statistics region. The module `org.institutions`, with the entity type `org.institution`, replaces `org.providers` and `org.lenders` and also takes 19 UN bodies out of `geo.regions`. Naming an old module or type raises an error with the new name. A donor has the ID with its OECD donor code, so UNICEF is `org/oecd:provider:963`, and its codes as an agency, a lender and a UN statistics area are on the same record. `"UNICEF"`, `"UNAIDS"` and "World Bank" resolve without `prefer_types`. Of 2,700 names of organizations, 180 that were ambiguous now resolve, 211 give the ID that replaced theirs, and two misspelt names in the old data, such as "Council_of Europe", no longer resolve. With `domain="org"`, 21 more names resolve. With `domain="geo"`, institutions such as UNICEF no longer match.

**Changed behaviour.** The European Union has one record, `EuropeanUnion`. "EU Institutions" and "European Commission" used to have records of their own, `DAC/EUInstitutions` and `org/oecd:agency:918:1`. Their names and codes are now on the record of the Union, and the old IDs still work. "the EC" gives the European Union, where it was ambiguous with Ecuador. "EC" is still the code of Ecuador.

**Added.** IBRD, IDA, IFC and MIGA have a `subsidiary_of` relation to the World Bank, so `related("IDA", relation="subsidiary_of")` returns it. "World Bank" keeps a record of its own. It has no OECD donor code, because the OECD gives one to each of the four and none to the group.

**Added.** The Soviet Union (`country/SUN`), Serbia and Montenegro (`country/SCG`) and South Yemen (`country/YMD`) have records with ISO 3166-3 codes, dates, and names in nine or ten languages besides English. "USSR" and "Serbia and Montenegro" gave no match. They resolve without a date, and with `as_of` only on the days when the state existed. "SUN" was ambiguous between two companies in `resolve()` and is now the Soviet Union. They are also in the lists of the World Bank's income groups, the members of the UN (South Yemen) and the regions of the FAO, UCDP, the Maddison Project and Our World in Data, where these have them. The UN statistics areas "Union of Soviet Socialist Republics" and "Democratic Yemen" are now these records, and their old IDs still work. "Yugoslavia" still means the state that ended in 1992. With a later `as_of` it has no match, and Serbia and Montenegro is the first candidate. In `parse()`, "Serbia and Montenegro" gives the two countries unless `as_of` is a day on which the state existed. The same holds for each record of yours whose dates have ended and whose name lists those of two others.

**Added.** 95 international organizations and groups have names in French, and 91 of them in Spanish. "ONU", "Banco Mundial" and "Organisation mondiale de la santé" resolve, `parse()` links them, and `to="name:fr"` gives the French name. They used to give no match. Short forms that are also words, codes or names of something else, such as "BIRD", are left out. "BID" is the Inter-American Development Bank. `parse()` links a short Russian code only in capitals, as it does for Latin letters, so "сша" and "юар" in small letters no longer link.

**Changed behaviour.** "MSF", "ICE", "WEF" and 43 other codes no longer match a small fund or unit. The OECD's list gives the account codes of the Inter-American Development Bank as acronyms, so "MSF" was the Small Enterprise Investment Fund. The funds still match by name. "MFA", "DEF" and "INT" are now ambiguous among ministries. "ADF" is the African Development Fund, where it was the African Development Foundation of the United States.

**Added.** The 381 retired IDs and their codes still work. `entity("UN_Children_Fund")`, `group()`, `within()`, `augment()`, `Corrections`, `parent_ids` and the candidates of `snap()` read an old ID as the one that replaced it, and return the new ID. `resolve()` and `bulk()` do so for old Data Commons IDs. A link in your own data to an old ID points to the new record. A record of your own that has the old ID is used first. An evaluation whose expected ID is retired fails with an issue that names the new one. When a text is ambiguous and is the ID of one candidate, `entity()` returns that candidate, so `entity("OSCE")` is the Organization for Security and Co-operation in Europe.

**Changed behaviour.** `parse()` decides a name that several domains hold as `resolve()` does. The better match wins, and equal ones give an ambiguous mention, where `parse()` used to pick a domain by score. A name that contains another one wins across domains too, so "U.S. Department of Agriculture (USDA)" is the agency, where `parse()` linked only "U.S.". Of the 8,514 bundled names, each in a sentence, 212 more are found whole and none is lost. Pass `domain="geo"` to find the places inside the names of organizations. A `parse()` call that runs out of time while it looks for names links none of them, and `parse_bulk()` keeps the rows before.

**Changed behaviour.** `resolve()` gives a region before the aid agency listed under exactly its name, so "Hessen" with admin1 data loaded is the region. It was ambiguous.

**Changed behaviour.** `parse()` finds "EU" and "European Union" as `EuropeanUnion`. It found only the full name, as a lender. Continents are still left out. A name with its acronym, such as "African Development Bank (AfDB)", includes the closing bracket. In "the Caribbean Community", `parse()` finds the organization instead of the Caribbean.

**Fixed.** `suggest()` ranks a match on an entity's own name first also for the OECD's records, whose name was treated as an alias. "World T" lists the World Trade Organisation before its groups of member states. This also moves national agencies up, so "Food" lists the Japanese agency FOOD AID before the FAO.

**Changed behaviour.** An OECD donor code such as `"1012"` no longer matches as bare text. Pass `from_system="oecd:provider"`. Donor codes overlap with ISO numeric codes, so `"104"` was ambiguous between Myanmar and the Nordic Development Fund, and is now Myanmar. Data Commons IDs with punctuation, such as `"dc/s/WorldBank"`, now match as bare text.

**Changed behaviour.** Multilateral organizations in the org packs now carry their OECD provider code, so `resolve("959", from_system="oecd:provider")` finds UNDP in a resolver limited to the org domain, `augment(link_on=["oecd:provider"])` links to it, and `to="oecd:provider"` returns the code. "EU Institutions" carries `918`.

**Added.** The bundled module `org.channels` holds the 446 OECD CRS channels of delivery with English and French names and acronyms. The entity type is `org.channel` and the code system is `oecd:channel`. Each channel links to its parent category, and the 26 channels that are also donors carry their provider code, so `resolve("41114", from_system="oecd:channel", to="oecd:provider")` returns `"959"`. `Resolver.auto()` does not load it, because many channels share a name with an institution or an agency. Name it in `Resolver.from_modules()`, and pass `prefer_types="org.channel"` when a name is ambiguous.

**Changed behaviour.** With `as_of`, an organization that has closed resolves to its successor. `"OPIC"`, its full name and agency code `USA:22` give the US International Development Finance Corporation (`USA:34`) from 2019-12-20. Without `as_of`, they all give OPIC. A misspelt name of a closed organization matches nothing after the closing date.

**Fixed.** With `as_of`, `"DFID"`, its full name and agency code `GBR:1` give the UK's Foreign, Commonwealth and Development Office (`GBR:17`) from 2020-09-02. They used to give DFID on every date.

**Fixed.** Twelve undated UN statistics regions that repeated a dated country or group have joined it: the German Democratic Republic, Canton and Enderbury Islands, the Commonwealth of Nations, the euro area, the European Economic Area, the G7, G20 and G77, the OECD, ASEAN, Mercosur and OPEC. `resolve("German Democratic Republic", context={"as_of": "2015-06-01"})` returned the region `undata-geo/G00001180`, and returns no match. Names such as "Group of 20 (G20)" return the group, here `groups/G20`, where they returned the region. The old IDs still work, and the UN and Data Commons codes of the regions are on the records that replaced them.

**Fixed.** `"IFU"` resolves to Impact Fund Denmark, the new name of the Danish Investment Fund for Developing Countries, instead of the International Finance Corporation. Spelling correction no longer changes organization names shorter than four characters. "CDC Group" resolves to British International Investment. A three-letter query that is only part of a national agency's name no longer matches that agency by text search unless `country` or `parent_ids` gives its donor. `"CDC"` finds British International Investment only within the United Kingdom, `"FMO"` and `"CDP"` resolve to the agencies of that name instead of being ambiguous, and `"für"` no longer matches a German agency.

**Fixed.** `"USAID"` and "United States Agency for International Development" resolve to the agency (`org/oecd:agency:USA:1`) instead of the United States or no match. Spelling correction no longer leads to a country abbreviation of up to three letters or an organization acronym of up to five, so `"USAF"`, `"UKRI"` and `"EUAA"` match nothing, where they used to give the United States, Ukraine and the United States. A word of six letters or fewer must be one edit from a country name or only lack letters of it, so "Munich", "Tokyo" and "Miami" no longer resolve to the United States, Togo and Mali when no city data is loaded. "Mexco" and "Grmny" resolve as before.

**Fixed.** "Rep" is read as "Republic" beside a country's name, so `"MALI REP"`, `"NIGER REP"` and "Rep. of Moldova" resolve. `"CONGO REP"` gives the Republic of the Congo. `parse()` links the whole of `"CONGO (DEMOCRATIC REP.)"` to the Democratic Republic of the Congo. "Latin America & Caribbean Regional" resolves to OECD recipient 498, "America, regional". "Africa" still resolves to the continent, and `to="oecd:recipient"` now returns `298` for it, the OECD's "Africa, regional". Europe, Asia, Oceania, South America and the Americas have their codes too. `"NA"` still matches nothing.

**Added.** `correct_spelling=True` on `parse()` and `parse_bulk()` also finds misspelt country names, such as "bangladseh" in "gross income in bangladseh 2020". Corrected entities have `is_spelling_correction=True`. A word of six letters or more may be one edit from the name, and a word of nine or more two edits. It must keep its first letter, must point to one country and must not overlap an exact match. Ordinary words close to a country name, such as "malaria", are left alone, using a list built from Wikidata and Tatoeba. Only names in Latin, Greek or Cyrillic letters are corrected. Cities, admin areas and organizations are not corrected.

**Added.** Names typed without their accents now match. For places, `resolve()`, `bulk()` and `snap()` find "Lodz" for Łódź, "Dak Doa" for Đắk Đoa and "Kirkagac" for Kırkağaç, including names with more missing accents than typo correction allows. `parse()` finds unaccented names of every loaded domain, such as "Turkiye" and "Republique du Cameroun". Each mention links to the records that carry the accented name, even when the text as typed is another record's code or acronym, and it is ambiguous when several records do. A stored name that equals the text as typed always wins, and texts of three letters or fewer are left out. German "ue" for "ü" is not covered. For places, `resolve()`, `bulk()` and `snap()` treat all forms of an apostrophe as the same character, and all forms of a dash, so "Cote d'Ivoire" and "Cote d’Ivoire" match the same names. `parse()` finds a name typed with a plain apostrophe or hyphen, such as "Costa d'Avorio", when the stored name has a typographic one, and marks it as a correction.

**Fixed.** `parse()` links a country or first-level region to the place when an aid agency is listed under the same name. "Comunidad de Madrid" gave the agency of the regional government. An alias that you gave the agency makes the mention ambiguous. `domain="org"` still finds the agency.

These matches have `is_spelling_correction=True`, so `min_tier="exact"` and `"fts"` refuse them.

`parse()` leaves alone ordinary words that equal an unaccented name, such as "suede" (Suède) and "place" (Placé). The list of these words is built from Wikidata and Tatoeba. It includes "Franca" and "Servia", so `parse()` finds França and Sérvia only with their accents.

With admin or city packs loaded, an unaccented place name can be one typing error away from a country. "Cermany" (Čermany or Germany), "Albana" (Albanyà or Albania) and "Almeria" (Almería or Algeria) used to give the country. They no longer do.

**Changed behaviour.** With city or admin data loaded, a city, admin1 or admin2 name of 4 to 10 characters in capitals now matches as it does in title case, in `resolve()`, `bulk()` and `snap()`. Such names used to be refused as acronyms. "NEW YORK" and "DENVER" resolve to the cities, and "DALLAS" to the city in Texas, as "Dallas" does. A country, region, group, loaded organization or custom entity with the same name still wins, also in `snap()`, and so does an organization or custom entity with the text as a code, so "MENA" and "ORANGE" are unchanged. The exceptions are a name you gave the place as an alias, and an organization that `min_tier` or `prefer_types` does not accept. Only names that the context or the candidates of `snap()` allow count, so "GEORGIA" with `country="US"` is the state. The cost is that an acronym or company missing from the loaded data can match a town: "SWIFT" resolves to the town of Swift, and "CANON" to Canon, Georgia, instead of the company. For a column of organizations, pass `entity_types` with organization types, or `domain="org"`. For a column of places, pass the place types. `parse()` still reads these texts as acronyms.

**Added.** A country named with a phrase that the data does not store, such as "Republic of Slovakia", resolves to that country in `resolve()`, `bulk()` and `snap()`. The rest of the text must be the complete name of exactly one country, and the whole text must not be another entity's stored name, whatever its accents and apostrophes. A city or district with that name does not compete, so "Republic of Mexico" gives the country when city data is loaded. The match has the tier `fts` and scores below an exact name. The phrases are the English, French, German, Spanish and Portuguese forms of "republic of" that the country data contains. "State of", "Kingdom of" and "People's Republic of" are not covered, because they also name other places and states. A similar or longer name no longer wins: "Republic of Iran" was ambiguous with Iraq, "República de Islanda" gave Ireland, "Republic of USA" gave Cuba and "República de Guinea" gave Equatorial Guinea. China and Vietnam are left out, under those names in any list of countries, because the Republic of China is Taiwan and the Republic of Vietnam was South Vietnam.

**Changed behaviour.** `ParseResult.to_dataframe()` always includes the `is_spelling_correction` column. It used to appear only with `correct_spelling=True`. `repr(ParsedEntity)` shows the field too.

**Build changes** switch the default Data Commons source to datacommons.org, refresh the dependency lock and fix the gzip timestamp for release assets. The optional calibration extra uses NumPy and pandas for synthetic character edits and preserves results for existing seeds. It installs through standard package resolvers without bringing in Gecko or lxml.

**Added.** `Capability` in `resolvekit.capabilities` adds your own matching to a resolver. Write a class with one or more methods. `match(question)` says which entity a text names, or returns `Reject()` if it names none. `search(question)` lists scored candidates for a text that has no exact match. `rerank(question)` puts the candidates in order. Each has a `_bulk` form that answers many questions in one call. The resolver looks every answer up in the loaded data and applies the filters of the row. An answer from `match()` that contradicts a stored name gives an ambiguous result, unless the class sets `overrides_stored = True`. Such a class is also asked about blocklisted texts and about codes given with `from_system=`. When its answer names an entity that the call allows, the built-in matching is skipped, and `candidates` lists only that answer. An accepted candidate has the tier `suggested`, scores at most 0.89 and always goes to review. `resolve()`, `bulk()`, `parse()`, `parse_bulk()` and the methods built on them ask capabilities, and so do `Group.contains()` and `group_of()`.

**Rerankers.** `rerank(question)` returns a score for each candidate, highest first, and works in `suggest()`, `resolve()`, `bulk()` and `parse()`. A score moves a candidate only among those that match the text equally well, and does not decide an ambiguous text. `None` in place of a score takes a candidate out, `Match(id=...)` chooses one, and `Reject()` says that none is right. Several rerankers run in the order of the list. `Question` has the new fields `candidates`, `answer`, `exact_matches` and `is_prefix`, and `candidate_limit` on the class sets how many inexact candidates it receives. `CandidateSummary` has the new properties `matched_name` and `entity`. See [Rerank candidates](docs/how-to/rerank-candidates.md).

**Lifetime of a capability.** `open(catalogue)` is a context manager for an index or a client. The resolver enters it once before it is returned to you, and leaves it when it closes. `Catalogue` gives the stored names and records, the IDs that pass the filters of a row, and a folder that keeps an index between opens.

**Settings of a capability.** The fields of a dataclass are its settings. A recipe or bundle stores them with the name and version of the class. Pass the classes to `Resolver.from_spec(spec, capability_types=[...])` or `Resolver.from_bundle(path, capability_types=[...])`. A missing class, or one with another `version`, `hint_keys`, `candidate_limit` or `overrides_stored`, raises `CapabilityBindingError`, also a `ValueError`. `fingerprint()` and `snapshot()` need every class to have a `version`, and raise `FingerprintError` otherwise. `resolver.profile.for_domain(domain).custom` lists your capabilities.

**Hints for a capability.** `context={"hints": {...}}` passes values that only your own classes read. A class names its keys in `hint_keys`, and any other key raises `UnknownContextKeyError`. In `bulk()`, a `Series` or an array gives one value for each row.

**Capabilities and call options.** If `match()` returns a `name` that several entities share, `PreferTypes` and `prefer_types` choose between them as they do for typed text. A call with `min_tier` does not ask `search()`, because no tier accepts a suggestion.

**Capability answers in explanations and errors.** `result.explain()` lists what each capability answered, also in the new field `Scorecard.capability_answers`. The hint of an error that a capability caused names it, and the ID, code or name it gave. The log entry for an invalid answer gives the kind of fault and a count, without the texts.

**Failures of a capability.** An exception in a method, or `Fail(reason)`, makes the result an error with the reason `capability_failed`. A failed text does not fall back to built-in matching. In `bulk()`, `on_error=` applies. `parse()` and `parse_bulk()` list the mentions in `dropped_spans` with that reason and give one warning.

**Capabilities in evaluations.** `Dataset.evaluate()` asks capabilities in batches before it grades the cases. `row.observed.capabilities` names those that answered or failed on a case, and `report.capabilities` gives the calls, questions (`texts`), reused answers and seconds of each one. Dataframe exports have a new `capabilities` column, and `baseline_capabilities` and `candidate_capabilities` in comparisons. Saved reports still load. `python -m resolvekit.evals run` refuses a recipe or bundle with a capability of your own, because it cannot supply the class.

**Changed behaviour.** When `timeout=` ends a `parse()` or `parse_bulk()` call, every mention that was found but not linked is in `dropped_spans` with the reason `lookup_failed`. Names found in a domain whose data cannot be read are listed the same way. Both used to be missing.

**Changed behaviour.** `entity()` raises `ResolutionError` when the lookup of a free text fails, for example because a capability raised an error. It used to return `None`, as it does for a text without a match.

**Fixed.** `iso2`, `iso3`, `name` and `flag` on a `ResolutionResult` read the entity from the open resolver when `include_entity` is false, so `resolver.resolve("Germany").iso3` is `"DEU"`. The same holds for the rows of `bulk()`. They used to return `None`, as for an entity without the code. The entity is read once, when you first use one of them, and `result.entity` stays `None`. They raise `ResolutionError` when a result is resolved but its entity cannot be read, because the resolver is closed or the result was loaded from JSON or a pickle. `getattr(result, "iso3", None)` and `hasattr()` raise it too. A result without a match still gives `None`.

**Added.** `Resolver.names()` lists the stored names with their entity IDs.

**Added.** `ParseResult.timed_out` reports whether `timeout=` cut `parse()` or `parse_bulk()` short. A mention whose lookup fails goes to `dropped_spans` with the reason `lookup_failed`.

**Added.** `bulk()` and `snap()` accept `timeout=`, also as module functions and `Resolver.to()` views, and so do the pandas and polars accessors. It is one budget for the whole call. In `bulk()`, rows not reached in time are errors with the reason `timeout` and follow `on_error`. `snap()` raises `ResolutionError`. Without `timeout=`, the resolver's `default_timeout` still applies to each row or candidate label.

**Fixed.** `BulkResult.unnest()` keeps the index of the pandas Series passed to `bulk()`. It used to return rows numbered from 0, so `df.join(result.unnest())` gave rows the result of another row when `df` had been filtered or sorted.

**Changed behaviour.** An unusable `default_timeout`, such as `math.inf` or `0`, raises `ValueError` when the resolver is built. When `parse()` is limited by `entity_types`, a match inside a longer name of another type is left out, such as "Ireland" in "Northern Ireland". `suggest()` falls back to the resolver's `default_timeout` when you give no `timeout=`. In every method, `timeout=math.inf` raises `ValueError`.

**Faster.** `suggest()` runs fuzzy matching only when literal matches leave room for it. The background warm-up gives way to queries, so building the typo index no longer slows a first call that does not need it. Reopening cached records takes less time. Results are unchanged. With `timeout=`, a misspelled prefix can now time out before fuzzy matching starts.

**Added.** `to=` on `resolve()`, `bulk()` and the pandas and polars accessors accepts a list as a fallback chain. `to=["iso3", "name"]` returns the first value that the entity has.

**Changed behaviour.** `resolve()` with an output, from `to=` or a `Resolver.to()` view, raises `ResolutionError` when the lookup fails or times out. It used to return `None`. An empty output list raises `ValueError`.

**Fixed.** A lookup that searches several domains returns the status `error` when one of them fails, with the reasons of the failed domain. It used to return the answer of the other domains as if nothing had failed. `resolve_id()` and `resolve(to=...)` now raise `ResolutionError`, and `bulk()` follows `on_error=`, as they do with a single domain. `entity()`, `groups(member=...)` and `Group.contains()` raise it too when they are given a name. If a domain still answers after one of its searches fails, its answer counts as before.

**Changed behaviour.** A text without a match is an error when part of its search failed. If the full-text or the spelling search could not run, for example because a data file was damaged, `resolve()` used to return `no_match`, as for an unknown name. The status is now `error`, with one reason for each kind of failure, such as `store_error`, and `result.candidates` keeps the near misses. `resolve_id()`, `resolve(to=...)`, `entity()`, `Group.contains()` and `group_of()` raise `ResolutionError` with the original exception as `__cause__`, `bulk()` follows `on_error=`, and `parse()` lists the mention in `dropped_spans` with the reason `lookup_failed`. `snap()` raises `ResolutionError` where it returned `None` after a failed search. The same applies when `min_tier=` or `min_score=` refuses the only match. A match from another search, or the answer of a capability, stands, and so does a `Reject()`. A failed domain that cannot hold the requested `entity_types` is left out.

**Fixed.** `parse()` lists a mention as `lookup_failed` when a database error stops it from reading the types of the entities. It used to raise. If the names of a domain cannot be read, `parse()` raises the original exception, also with `correct_spelling=True`, where it used to leave out the corrections without a sign for some errors. A mistake in the code of a custom store that `parse()` meets while it looks for names is raised, and no longer counts as a failed lookup.

**Added.** A warning in the log when a spelling index cannot be built.

**Fixed.** A data module whose `metadata.json` cannot be read raises `ModuleRegistryError` with the path of the file and the fault. The error used to say that the module was not found. A list of the available modules leaves the module out with a warning in the log.

**Fixed.** Full-text search reads a NUL character in a text as a space. It used to fail on such a text.

**Changed behaviour.** `rk.configure()` no longer takes `default_to` or `on_missing`, and passing either raises `TypeError`. It changed the return type of `rk.resolve()` for the whole process, and `rk.reset()` did not undo it. Use `rk.to("iso3")`, which returns a view with that output and also takes `on_no_value=`.

**Changed behaviour.** Without `to=` a call returns a result, and with it a value, however the resolver was opened. The `default_to=` and `on_missing=` arguments of `Resolver()`, `auto()`, `lite()`, `from_modules()`, `from_datapacks()` and `from_records()` are removed, and so is `as_result=` on `resolve()`. Passing one raises `TypeError`. Replace `Resolver.auto(default_to="iso3", on_missing="null")` with `Resolver.auto().to("iso3", on_no_value="null")`, and `resolve(text, as_result=True)` with `resolve(text)`. `resolve(None, to="iso3")` returns `None`, as it does for a text without a match. It used to return a `ResolutionResult`. An `Ellipsis` for `to=` raises `TypeError`, so leave `to=` out. `ResolverSpec` has neither field, so a saved recipe that contains one raises a validation error, even when its value is null: remove both keys and save it again. Bundles exported by an earlier development version raise `BundleError` and need a new export. A recipe that such a version saved with a `version` in each built-in capability raises a validation error: save it again. `profile.settings` no longer has the two fields, and fingerprints change. In `resolvekit.evals`, a `Case` with an `expected_projection` needs `to=`.

**Changed behaviour.** `bulk(to=...)` warns once when rows have no value, and has one policy for each cause. The `ResolvekitWarning` counts the rows without a match, the ambiguous rows and the matches without the output, with a few texts of each, and names the texts that were read by correcting the spelling. `on_no_match`, `on_ambiguous` and `on_no_value` take `"warn"`, the default, `"null"` for `None` without the warning, and `"raise"`. `on_ambiguous` also takes `"best"`. `on_error` stays `"raise"` by default, and takes `"warn"`, `"null"` and `"keep"`. Empty inputs, and texts that `Corrections` ignores, are never counted, and `bulk()` without `to=` does not warn. This holds for `rk.bulk()`, `Resolver.to()` views and the pandas and polars accessors too. The removed arguments raise `TypeError`:

| Before | After |
| --- | --- |
| `bulk(not_found="null")` | `bulk(on_no_match="null")` |
| `bulk(not_found="raise")` | `bulk(on_no_match="raise")` |
| `bulk(not_found="UNKNOWN")` | `bulk(fill_value="UNKNOWN")` |
| `bulk(on_missing=...)` | `bulk(on_no_value=...)` |
| `rk.to("iso3", on_missing="null")` | `rk.to("iso3", on_no_value="null")` |
| `bulk(output="frame")` or `bulk(output="record")` | `bulk().unnest()` for the columns, `bulk().to("iso3")` for the values |
| `bulk(context={"country": ["FR", "DE"]})` | `bulk(context={"country": pd.Series(["FR", "DE"])})` |

`on_no_value="raise"` raises `OutputMissingError` for the first match without the output. `on_missing="raise"` used to return `None` for outputs such as `iso3` and `flag`, and to raise `UnknownCodeSystemError` for other code systems. `fill_value` fills every row that has an input and would give `None`, whatever the cause. `not_found="UNKNOWN"` filled only the rows without a match. In `context`, a list is one value for every row, as in `resolve()`, and a Series or a NumPy array has one value for each row. A list for a key that takes one value raises `ValueError`. A Polars column of text has the type `String`, also when every value is null, so it can be written to Parquet. It used to have the type `Object`.

**Added.** `BulkResult.to("iso3")` gives the column that `bulk(to="iso3")` gives, without resolving again. It takes a name or a fallback list, `on_no_value=` and `fill_value=`. The result needs its resolver, and raises `ResolverClosedError` without it.

**Changed behaviour.** `except ResolverError` now catches every public error. `DataPackError` and its subclasses, `EvaluationError` in `resolvekit.evals` and `BuildExecutionError` are now `ResolverError` subclasses and keep their earlier base classes. `DataPackError()` and `RegistryError()` without a message raise `TypeError`. If you handle `DataPackError` separately, put that clause before `except ResolverError`. Errors keep their message, hint and attributes when pickled or copied. `AmbiguousResolutionError`, `UnknownDomainError` and others used to fail in `pickle.loads()`, which broke `multiprocessing` workers. Each public error class has a stable `code`, such as `"unknown_code_system"`. `UnknownCodeSystemError` and `UnknownOutputError` suggest names in another letter case, so `to="ISO3"` suggests `iso3`.

**Changed behaviour.** Errors that used to have a general Python class now have one of their own, and keep that class as a base. Using a closed resolver, store or snapshot raises `ResolverClosedError`, also a `RuntimeError`. `fingerprint()` and `snapshot()` used to raise `FingerprintError` there. A call that runs out of time raises `ResolutionTimeoutError`, a `ResolutionError` and a `TimeoutError`. Results keep the status `error` and the reason `timeout`. When a data file cannot be read, the raised `ResolutionError` has the original exception as its `__cause__`. A download that fails for any reason raises `DownloadError`, a `DataPackError` with the module and, if one file is at fault, its URL without a user name or password. It used to raise the original error, such as one of `requests`, so replace `except requests.RequestException` around `rk.download()` with `except rk.DownloadError`. `except ResolverError` now catches all of these.

**Changed behaviour.** Every warning that resolvekit issues at run time is a `ResolvekitWarning`, which is a `UserWarning`. `GroupTermsWarning` is a subclass. `warnings.simplefilter("ignore", rk.ResolvekitWarning)` silences all of them. It covers the warnings about input that a later release will refuse, which used to be `DeprecationWarning`s.

**Changed behaviour.** `RESOLVEKIT_OFFLINE` and `RESOLVEKIT_AUTO_DOWNLOAD` accept `1`, `true`, `yes` and `on`, or `0`, `false`, `no` and `off`, in any letter case. Any other value raises `resolvekit.errors.EnvironmentVariableError`, a `ValueError`. It used to be ignored, so `RESOLVEKIT_OFFLINE=True` allowed downloads. `rk.configure(auto_download=False)` now overrides `RESOLVEKIT_AUTO_DOWNLOAD=1`, as `cache_dir=` overrides `RESOLVEKIT_CACHE_DIR`.

**Changed behaviour.** `resolve(to=...)` and `snap(to=...)` raise `OutputMissingError` when the match has no value for the output, as a list in `to=` and `Resolver.to()` views already did. `resolve("Kosovo", to="numeric")` used to return `None`, and `to="wikidata"` raised `UnknownCodeSystemError` for a match without that code. For `None`, use `rk.to("numeric", on_no_value="null").resolve("Kosovo")`. `bulk(to=...)` still gives `None` per row by default. Attributes from `attrs` and `add_attrs` follow the same rule, so `bulk(to="gdp", on_no_value="null")` gives `None` for an entity without the attribute, where it used to raise. Attribute names are also accepted in `Resolver.to()` views, in a list in `to=` on `resolve()` and `bulk()`, and in `to=` on the polars accessor, which returns them as text. `to=` on `parse()`, `parse_bulk()`, `suggest()`, `related()`, `within()` and `Group` methods still accepts code systems and names only. A name that nothing loaded has still raises. `snap()` checks the type of `to=` before the search, as `resolve()` does.

**Added.** Rebuild records and ordered overlays with named `ResolverSpec` inputs.
Transfer verified catalogues using `snapshot.export()` and `Resolver.from_bundle()`.
Opening a bundle always checks its data files and settings, and an invalid bundle raises
`resolvekit.errors.BundleError`. Bundles and recipes that an earlier
development version saved do not open, so save them again. Comparisons still open.
A report from an earlier development version opens, but it cannot be compared with a new run if it has a parse case, a case with a `ResolutionContext`, or an `Ambiguous()` label without candidates.
If Python, SQLite, a dependency or the resolvekit code that the bundle uses differs from the export, a warning lists the differences.
Pass `strict=True` to raise `BundleError` instead.
A bundle records which modules are resolvekit's own, so it gives the answers of the resolver it was exported from, also in a later version with newer data.

**Changed behaviour.** An unchanged copy of a bundled or downloaded module gets the matching rules of that module at any path. It used to get the rules for your own data, so `resolve("DEM")` on a copy of `org.political_parties` returned the Democratic Party and now returns no match. A pack with the module ID of a resolvekit module and other data gets the rules for your own data. This includes downloaded data of another release that you open by path.

**Fixed.** A recipe that leaves out the `name` of a `Column`, the `value` of an `EntityType` or the `input` of an `Overlay` raises `ValidationError`, and no longer `TypeError`.

**Fixed.** `DataPackNotAvailableError` is raised for a module that is not downloaded, also when the download cache holds unreadable metadata of a later version. The version error of that metadata used to be raised.

**Added.** Full evaluation reports and dataset files have a `version`, which is 1. Bundles and reports stay valid when a later version adds an optional field, because their digests cover the saved JSON. A recipe, dataset, report or bundle in an unknown format raises an error that names its version, before any error about its fields.

**Changed behaviour.** Opening a data pack whose `entity_schema_version` has another major version raises `IncompatibleVersionError`. Only overlays were checked before, so a base pack from a later version could open and find no matches. The error now has `module_id`, `field`, `found` and `supported` in place of `base_version` and `overlay_version`. A pack that needs a later resolvekit now raises `DataPackRuntimeVersionError` even if it has fields that this version does not know. Without a request for it by ID, an installed module that fails either version check is skipped with a logged warning.

**Added.** `RecordSource(codes=...)` and `Overlay(add_codes=...)` accept a `{"system": "column"}` mapping, and `Overlay` accepts `columns=`, as `Resolver.from_records()` and `Resolver.augment()` do.

**Added.** `Resolver.from_records(rows, name="title", id="code", domain="currency")` and `RecordSource(..., domain="currency")` accept any domain name made of letters, digits, `-` and `_` that starts with a letter or digit. Results, `domain=`, `ForDomain`, entity types, snapshots and bundles use that name. Names other than `geo`, `org` and `custom` used to raise an error. They get the matching rules of `custom`.

**Changed behaviour.** `from_datapacks()`, `from_modules()` and `auto()` load data of a domain that has no registered pack, with the matching rules of `custom`. Such data used to be left out, or raised `ValueError` when there was no other. Leave out its module or path to leave it out. `from_records()` now checks `domain=` when `namespace=` is given too.

**Changed behaviour.** A recipe lists its data in `sources`, and one resolver holds all of it. A table of your own can now stand beside the bundled modules:

```python
ResolverSpec(
    sources=[
        Modules("geo.countries"),
        RecordSource("projects", name="title", id="code", domain="projects"),
    ]
)
```

`Modules` and `Datapacks` are new in `resolvekit.specs`. The fields `source`, `module_ids`, `datapack_paths`, `records` and `domains` of `ResolverSpec` are removed, and using one raises an error that names its replacement. Save your recipes again, because JSON with the old fields does not open.

| Before | After |
| --- | --- |
| `source="auto"` | `sources=[Modules()]` |
| `source="lite"` | `sources=[Modules(["geo.countries", "geo.regions", "geo.continents", "geo.continental_unions"])]` |
| `module_ids=["geo.countries"]` | `sources=[Modules("geo.countries")]` |
| `datapack_paths=[path]` | `sources=[Datapacks([path])]` |
| `records=RecordSource(...)` | `sources=[RecordSource(...)]` |
| `domains=["geo"]` | List only the wanted modules, datapacks and tables |

Tables in one recipe need distinct input names and namespaces. `Resolver.from_spec()` on a subclass opens a recipe through `from_datapacks()`, and no longer calls an overridden `auto()`, `lite()`, `from_modules()` or `from_records()`.

**Removed.** The `domains=` argument of `Resolver.from_modules()` and `Resolver.from_datapacks()`. List only the wanted modules or paths. `Resolver.auto(domains=[...])` stays.

**Changed behaviour.** `available_entity_types()` returns the types in your own records and datapacks, such as `"depot"`, and not only their domain. It raises `ResolverClosedError` after `close()`. One table of your own used to turn off the full types and the warnings for the bundled modules too. A type in `entity_types`, `prefer_types=` or `PreferTypes` that no loaded record has now gives a warning with your own data too.

**Added.** Opening a recipe warns when its record table has no `id=` column, because entity IDs then follow the row order. Recipes and `Resolver.augment()` warn when no row of an overlay table is linked or added, and give the row counts. `augment()` also warns when the table has no column for an entry in `link_on`. `Resolver.from_spec(..., return_report=True)` returns an `AugmentResult` for each overlay, by input name. `python -m resolvekit.evals run --spec` accepts `--input name=path` for each table that the recipe names.

**Fixed.** `Resolver.augment()` raises `ValueError` when the table lacks a column named in `add_aliases` or `add_attrs`, or the ID column set with `columns={"id": ...}`. It ignored the column, so aliases or attributes were left out and new entities took generated IDs.

**Added.** `PreferTypes` in `resolvekit.capabilities` sets the type preference for a whole resolver. `capabilities=[PreferTypes("org.institution")]` breaks a tie between exact matches as `prefer_types` does on a call, and also applies to `parse()` and `parse_bulk()`. `prefer_types` on a call replaces it, and `prefer_types=None` turns it off for that call. It is saved in recipes and bundles, shown in `resolver.profile` and included in `fingerprint()`.

**Added.** `resolver.profile.settings` shows `default_timeout`, `max_query_length`, the normalizer and the size of the sentinel blocklist.

**Changed behaviour.** `BulkResult.to_review()` also writes the resolved rows that did not match a code or name as typed, such as spelling corrections. The current match is the first candidate, and the new `match_tier` column gives its tier. `min_tier` sets which matches need no review, with the same values as `resolve()`. The default is `"exact"`, and `min_tier=None` leaves out every resolved row, as before.

**Changed behaviour.** `parse()` and `parse_bulk()` no longer link ordinary words such as "found", "peace" and "orange" to an organization. An organization name that is also an English word links only as it is stored. "google", "Carrefour" and "Orange" no longer link either, because the data store them as "Google", "CARREFOUR" and "ORANGE". `resolve()` and `bulk()` are unchanged.

**Added.** Evaluate parsed spans, ranked suggestions and custom checks. Run,
compare and check saved evidence with `python -m resolvekit.evals`. An expected
entity that the catalogue lacks counts as a miss. `Case` accepts `min_tier` and
`prefer_types`.

**Added.** `Dataset.from_json()` loads the dataset JSON that
`python -m resolvekit.evals run` reads. A case with a missing or unknown field
now raises `ValueError`.

**Changed.** Missing declared record IDs or alias
columns now emit deprecation warnings. A generated fallback for a missing
declared ID disqualifies a catalogue from verified evaluation.

**Added.** Compose matching and decision policies with `resolvekit.capabilities`.
Inspect `resolver.profile` and compare independent `resolver.variant()` instances
on the same catalogue. `ResolverSpec` accepts typed selections and versioned recipes.

**Added.** `ForDomain` in `resolvekit.capabilities` overrides the matching methods or `PreferTypes` declared outside it, for one domain. `capabilities=[ExactMatching(), ForDomain("org", [DefaultMatching()])]` matches exactly in every domain except organizations. The matching methods in the scope replace all the outside ones. A capability of your own in `ForDomain` is added to those outside it.

**Renamed.** `confidence` is now `score`, because it has not been validated as a probability. This applies to `ResolutionResult`, `CandidateSummary` and `ParsedEntity`, to the scorecard and printed results, and to the columns of `unnest()` and `to_dataframe()`. The review file of `BulkResult.to_review()` has `cand_1_score` for `cand_1_conf`. `parse()` and `parse_bulk()` take `min_score=` in place of `confidence_threshold=`. The reason `ReasonCode.BELOW_CONFIDENCE_THRESHOLD` is `BELOW_THRESHOLD`, with the value `"below_threshold"`, also in the dropped spans of `parse()`. Reading `confidence` on the three result classes, or passing `confidence_threshold=`, raises an error that names the replacement. If you build results yourself or load stored ones, rename `confidence` in them, because a result ignores fields it does not have.

**Removed.** The `confidence_threshold=` argument of `Resolver()`, `auto()`, `lite()`, `from_modules()`, `from_datapacks()` and `from_records()`. Each pack scores in its own way, so one number did not have one meaning. Use `min_tier=` on a call to set how strict it is, or compare `result.score` yourself. Passing the argument raises `TypeError`.

**Added.** Evaluate labelled cases and compare paired decisions with
`resolvekit.evals`. Use `resolver.fingerprint()` to verify the effective inputs
and `resolver.snapshot()` to retain them for independent offline runs.
Unverifiable inputs raise `resolvekit.errors.FingerprintError`. For a normalizer,
blocklist, trace sink, domain pack or resolver class of your own, its hint names
a form that can be verified.

**Added.** `ResolverSpec` and `Resolver.from_spec()` for validating, saving, and
opening resolver configuration from dictionaries or JSON. Construction uses the
existing module and datapack loaders, with Python arguments for runtime objects.

**Added.** `ResolverSpec` accepts `sentinel_blocklist` and saves it in the recipe, so a blocked name stays blocked when the recipe is reopened. It used to be lost without a warning. A recipe without the field opens with the default blocklist, and `null` blocks nothing. `sentinel_blocklist=` on `Resolver.from_spec()` replaces the saved one. `SentinelBlocklist` objects that block the same texts now compare equal.

**Changed behaviour.** `parse()` and `parse_bulk()` follow the `sentinel_blocklist` of the resolver, as `resolve()` does, and `None` turns it off. They used to apply the default blocklist always.

**Fixed.** `SentinelBlocklist` blocks entries of more than 20 characters. It used to ignore them without an error.

**Added.** `with rk.override(resolver):` temporarily uses an existing resolver
for module-level lookups in the current Python context.

**Performance.** With the bundled data and warm indexes, `resolve()`, `bulk()`
and `suggest()` take about half the time. `import resolvekit` takes about 25 ms
instead of 200 ms, because most modules now load when first used. The first
lookup does that loading, so it takes about 60 ms longer. Call
`resolvekit.warm()` at startup to avoid that delay in a service. Results are
unchanged.

**Large geographic packs.** With the admin2 to admin5 and cities packs, the first
lookup that needs them takes about 0.1 seconds in each process instead of about
6 seconds, and the process uses about 170 MB of memory instead of 1.5 GB. The
first use after an install takes about 20 seconds instead of 49 seconds. The
spelling index is rebuilt once after the upgrade.

**No parsing extra.** `parse()` and `parse_bulk()` work without the `parsing`
extra. `resolvekit[parsing]` is still accepted and installs nothing.

**First `parse()` and phrase suggestions.** With the admin1 to admin5 and cities
packs, the first `parse()` takes about 2.5 seconds instead of 5.5 seconds with
`correct_spelling=True`, and the process needs about 245 MB of memory at its peak
instead of 530 MB. `suggest()` is faster for text that ends in a one- or two-letter
word: "Large M" takes about 1 ms instead of 64 ms. A misspelt name in a
`from_records()` resolver with 20,000 names takes 10 to 15% less time. Results are
unchanged. `parse()` no longer raises an error when the text holds an unpaired
surrogate outside a name.

**Memory and disk space.** After 10,000 lookups in the admin1 to admin5 and cities
packs, a process uses about 470 MB instead of 1 GB. `SQLiteTuning.cache_size_mb` is 8 by default instead of 64, for
each connection. The combined database of these packs takes about 690 MB on disk instead
of 807 MB, and building it needs less than half the temporary space. It is rebuilt
once after the upgrade. The old file stays, because another process may be using it.
`resolvekit.clear_cache()` deletes it along with all downloaded data.

**Fixed.** A resolver that was dropped without `close()` after `parse()` stayed in
memory with its database connections. It is now freed.

**Fixed.** Type checkers accept `ResolutionContext(as_of="2020-01-01", entity_types={"geo.country"})`. `within()` and `related()` are typed as `list[EntityRecord]` without `to=`, and as a list of values with it.

**Fixed.** `from_records()` and `augment()` read a CSV file with semicolons or tabs, which used to be one column. For a file that is not UTF-8, the error names it and says how to save it.

**Fixed.** `resolve()` with a Series or an array points to `bulk()`, and so does a Polars expression without an output.

## 0.1.13 (2026-10-12)

**Updated.** Data snapshot `2026.10` carries the World Bank FY27 income-group
and OECD DAC region updates. Remote `geo.admin1` through `geo.admin5` and
`geo.cities` payloads are unchanged from the June snapshot.

**Added.** 22 OECD DAC aid-statistics region groups, with 423 country memberships
and qualified names such as `Africa (DAC)` and `Asia, Total`. Memberships include
historical recipients that have graduated from the DAC List. These snapshot groups
follow DAC statistical assignments, which differ from geographic regions. Published
DAC totals also include regional recipients outside the country memberships.

**Updated.** World Bank income groups to the FY27 classification from July 2026.
Low, lower-middle, upper-middle, and high income contain 25, 47, 59, and 82 economies.
High income gains 17 territories and Taiwan, China. Greenland, the Faroe Islands,
American Samoa, and Guam remain excluded because this build places them in
`geo.admin1`. The Channel Islands has no country entity.

**Fixed.** Cached data builds replace memberships for groups that declare a
`members` key in `groups.yaml`, removing obsolete members and updating validity
dates. Entries without a `members` key retain their existing memberships.
The `Caribbean and Central America` and
`South and Central Asia` groups accept both `and` and `&` in their `(DAC)` and
`, Total` labels.

**Updated.** `Middle East` resolves to the DAC Middle East group.
`Far East Asia`, `North of Sahara`, `South of Sahara`, and `South & Central Asia`
resolve to their DAC regions rather than their regional allocation buckets.
`Far East` resolves to Far East Asia. Use qualified `(DAC)` names when selecting
the DAC definitions explicitly.

## 0.1.12 (2026-06-15)

**Added.** OECD Data Explorer codes as a new `oecd:dotstat` code system on DAC
provider and recipient entities, alongside the existing legacy numeric
`oecd:provider` and `oecd:recipient` codes. When the OECD retired OECD.Stat for
the Data Explorer platform in 2024, provider and recipient identifiers changed
from numeric DAC codes (the United States was `302`) to Data Explorer codes —
ISO3 for countries (`USA`), and structured codes such as `1UN001` or `5WB001`
for multilateral providers and aggregates. resolvekit now carries both schemes,
so a value in either resolves to the same entity and converts to the other
(`rk.resolve("302", from_system="oecd:provider", to="oecd:dotstat")` and back),
through the same `to=` / `from_system=` machinery as every other code system.
`oecd:dotstat` is kept distinct from `iso3` even where they coincide — they
diverge for Kosovo (`XKX` vs `XKV`) and for the region and multilateral
aggregates that have no ISO3 — and is excluded from input auto-detection, so it
is reached only via an explicit `to=` or `from_system=`.

The recipient set also gains the graduated territories (Anguilla, Aruba, Hong
Kong, Macao, the Gulf states, and others) that the OECD's live codelist no longer
publishes but that older ODA data still references, so that data continues to
translate. The codelist refresh script now merges additively — it preserves
committed codes, adds new ones, and reports value changes for review — rather than
wholesale-replacing the snapshot with the active-only live feed. One recipient
code has been reused across entities — `361`, Netherlands Antilles until its
2010 dissolution and Sint Maarten since — and currently resolves only to Sint
Maarten; disambiguating it by year would need date-scoped codes, which are not
yet implemented.

## 0.1.11 (2026-06-14)

**Fixed.** Group-membership corrections across the bundled reference data, from a
rebuild of the geo.countries pack. The euro area no longer lists Poland and now
includes Bulgaria (joined 2026-01-01). The G20 drops the 48 African countries that
had been expanded from the African Union's 2023 admission — the AU, like the EU, is
a member as an organization, not through its constituent states. The Commonwealth
adds Canada, Barbados, Brunei, Gabon, and Togo and drops four non-members; the
African Union lists Western Sahara in place of an erroneous Solomon Islands; OPEC
adds Algeria and marks Angola and the UAE as departed; ASEAN adds Timor-Leste; BRICS
adds Indonesia; OECD adds Switzerland; the G77 roster is reconciled to the official
134 members; and the UN list drops Palestine (a non-member observer state) and
corrects Afghanistan's accession year. The four World Bank income groups and the UN
LDC, LLDC, and SIDS lists are regenerated from the current 2026 classifications.

## 0.1.10 (2026-06-14)

**Fixed.** Geo resolution corrections, from a bundled-data rebuild. "Congo, Rep."
and the other World Bank short names now resolve to the correct country; "Taiwan
Province of China" resolves to `country/TWN` (a competing UN region aggregate that
pre-empted it is removed); and "EU Institutions" resolves to the dedicated
`DAC/EUInstitutions` entity instead of hijacking the European Union. Adds DAC
aggregates (Total DAC, DAC Countries), the Euro Area, an OECD Non-DAC group, and a
World entity.

**Added.** Bring-your-own-data composition: overlay packs layer onto the base
resolver, `bulk(..., on_missing=...)` applies to entities that resolve but lack the
requested code, and intake reports a code's availability across all input rows.

## 0.1.9 (2026-06-13)

**Added.** Python 3.14 support. 3.14 is now a classified and tested target; CI
runs the floor (3.12, all OSes) and the ceiling (3.14, Linux). `requires-python`
stays `>=3.12`.

**Performance.** Lower memory, with all results unchanged. Eagerly warming a
resolver (`Resolver(..., warm=True)` or `warm()`) no longer builds the LARGE
fuzzy index (admin2–admin5 / cities) up front. That tier added roughly 800 MB of
sustained memory and a transient peak near 2 GB even for workloads that only ever
query the country/region tier. It is now built lazily on the first city/admin
query — exactly as it already was without `warm=True` — while the small
country/region index still warms eagerly. Separately, bulk frame and series
output (`bulk(..., output="frame")` / `"series"`) is assembled column by column
instead of materializing a per-row dict for every input, so its memory now scales
with the result rather than with intermediate copies. And the per-resolver
suggest-name cache, previously unbounded, is now a bounded LRU.

## 0.1.8 (2026-06-13)

**Performance.** Containment lookups (`within()`) do less redundant work, with
results unchanged. After a traversal, the matched entities are now hydrated in a
single batched fetch across the store stack instead of one lookup per result. And
reverse-relation queries skip any store that provably holds no relations of the
requested type: each store reports the relation types it carries once, at
construction, and a query consults only the stores that can contribute. A store
that cannot characterize its relation types is always queried, so nothing is
pruned by mistake. Single-pack resolvers pay one set-membership check per query;
multi-pack resolvers skip whole stores.

## 0.1.7 (2026-06-12)

**Fixed.** Re-submitting a bring-your-own-data pack that was already cached crashed
with `OSError: [Errno 39] Directory not empty`. A built pack is committed into a
content-hash-keyed cache directory with `os.replace(build_dir, final_dir)`, but on
POSIX `os.replace` cannot rename a directory onto an existing non-empty one. So
whenever a pack with the same content hash was already present — the same CSV built
twice, a retry, or two concurrent builds racing — the commit raised instead of
reusing the cached pack. The commit now tolerates an already-populated target:
because the cache key is a content hash, an existing valid pack is identical to the
one just built, so it is kept and the rebuild discarded (first writer wins). A
corrupt leftover directory with no `metadata.json` is cleared and replaced, and any
other write failure (a full disk, a permission error) still surfaces rather than
being masked.

## 0.1.6 (2026-06-12)

**Fixed.** `Resolver.from_modules(module_ids=[...])` loaded modules you did not
name. Each geo module's metadata declares cross-references to its siblings
(`geo.cities` points at `geo.admin1`–`geo.admin5` and `geo.countries`), and the
loader treated those as dependencies to pull in transitively — but only when
they were already cached. So a machine that had run `download_all()` resolved
against the full geo hierarchy, while a deployment that baked only `geo.cities`
and `geo.admin1` resolved against a smaller set. The same `module_ids` gave
different answers on different machines: `resolve("Paris")` returned the French
city where `geo.admin2` happened to be on disk and stayed ambiguous where it
was not.

An explicit module selection is now authoritative. `from_modules(module_ids=[...])`
loads exactly the modules you name, independent of what is cached or shipped, so
resolution is identical across machines. Declared `module_dependencies` are
advisory — name every module you want (`["geo.cities", "geo.countries"]` for
city resolution with country context). The convenience presets are unchanged:
`auto()` still loads every locally available module, and `lite()` still loads
its curated country-level set. Overlays are the one exception — an overlay is a
patch on a base module, not a standalone dataset, so its base is still loaded
with it.

## 0.1.5 (2026-06-12)

**Fixed.** Typo'd queries no longer abstain on bring-your-own-data packs.
`Resolver.from_records(...)` (the `custom` domain) had a fuzzy _reranker_ but
no fuzzy _generator_, so a query with a within-token typo or an extra junk
token — `resolve("Andean Watr Trust")` against "Andean Water Trust" — produced
no candidates and returned NO_MATCH, even though `suggest()` corrected the same
typo. A new store-backed generating fuzzy-retrieval source now matches over the
pack's own names on the fuzzy tier, so these queries resolve (here at
confidence 0.89) the way the bundled geo/org packs already did. It is always on
and automatic: the engine's existing skip guard keeps it free on clean
exact-name queries, a 25k-name cap and a memoized name list bound the cost, and
exact-code and exact-name matches are never displaced. The capability lives in
shared infrastructure, so any programmatically-built pack inherits it.

## 0.1.4 (2026-06-12)

**Fixed.** Two ranking quirks on installs with remote geo data:
`suggest("germ")` returned Germ — an obscure French commune whose full name
happened to match — over Germany; the exact-match lift now requires minimum
prominence on prominence-ranked tiers, while org acronyms ("UN", "NATO")
keep it. And `resolve("Paris")` on bundled-only installs listed Mauritius as
a sub-threshold candidate via the alias "Moris" at edit distance 2; typo
corrections on queries of six characters or fewer now accept a single edit
only. Both eval gates pass, with overall accuracy improving to 0.8638.

## 0.1.3 (2026-06-12)

Disambiguation release: context hints as plain dicts, per-row context in bulk
operations, prominence-based tiebreaking, and ambiguous results that show
their candidates — plus ~30 verified fixes from a systematic stress-test of
the public API surface.

**Context hints as plain dicts.** Every resolution surface — `resolve()`,
`resolve_id()`, `bulk()`, `snap()`, `suggest()`, `parse()`, `parse_bulk()`,
their module-level wrappers, and the pandas/polars accessors — now accepts
`context=` as a plain dict, no import needed:
`resolve("Paris", context={"country": "FR"})`. The `country` key also takes
country names (`"France"`, `"Korea, Rep."`) and resolves them to ISO codes,
raising a did-you-mean error when the name is ambiguous (`"Korea"`) or
unknown. Unknown context keys raise `UnknownContextKeyError` listing the
valid ones (`country`, `entity_types`, `parent_ids`, `languages`,
`attributes`, `as_of`). `ResolutionContext` still works everywhere.

**Per-row context in bulk.** Context dict values may be a column instead of
a scalar: `df["city"].resolvekit.bulk(context={"country": df["iso"]})`
resolves each row under its own country (pandas Series, polars Expr/Series,
or plain list). Work is deduplicated to unique (text, context) pairs, so a
50k-row frame with a handful of countries costs what its unique pairs cost.
Query-cache keys are content-based now, so equal contexts share cache
entries.

**Ambiguous results teach the fix.** An AMBIGUOUS result's repr lists the
top candidates with their containing region (`Springfield, Vermont` /
`Springfield, New Jersey`) and, when the candidates span different
countries, ends with a copy-pasteable `context={'country': ...}` hint. All
refinement hints emit the dict form.

**Prominence-based tiebreaking.** A dominant entity now beats obscure
same-named peers instead of tying: with remote geo data, bare `"Paris"`
resolves to Paris, France over Paris, Texas and Paris, Illinois, and
`"Sudan"` resolves to the country over Sudan, Texas — while genuinely
ambiguous names (`"Springfield"`) stay AMBIGUOUS. City and admin prominence
is derived from Wikidata sitelink counts, with Data Commons population as
the fallback for unlinked entities; the confidence calibrator was retrained
on the full geo tier mix and decision gaps rescaled to match.
World Bank/IMF comma-form country names (`"Korea, Rep."`,
`"Congo, Dem. Rep."`) resolve via bundled aliases.

**`rk.suggest()`.** The typo-tolerant typeahead is now exported at module
level alongside `resolve()` and friends.

**Resolution correctness.** Dotted abbreviations are no longer misclassified
as missing-value markers: `"U.S.A."` resolves to `country/USA` (it previously
resolved to an unrelated org entity) and `"U.K."` to `country/GBR`, while
genuine null markers (`#N/A`, `--`, `.`) still return no match. Mixed-case
inputs (`"fRaNcE"`, `"SUDan"`) resolve like their standard casings.
Zero-padded ISO numeric codes (`"004"`) now resolve, `to="iso_numeric"` emits
the canonical zero-padded form, and the pycountry-style `numeric` alias works
(`entity("France").numeric` → `"250"`). `snap()` accepts free-text candidate
labels as documented, alongside entity IDs. Punctuation-only inputs (`"."`,
`"?"`) return no match instead of an internal error. `EntityRecord.aliases`
no longer leaks the canonical name or duplicates.

**Crashes.** `bulk()` no longer crashes on polars Series input without a
pivot; `output="record"` builds primitive records that `to_polars()` accepts.
`ResolutionResult` pickles cleanly.

**Validation and errors.** Enum-like parameters are validated eagerly with
did-you-mean suggestions instead of silently accepting typos: `on_ambiguous`
(`resolve_id`), `on_missing`/`on_error`/`on_ambiguous` (`bulk`), `default_to`
types (`configure`), `confidence_threshold` and `domain` (`parse`),
`name:` language segments, and `ResolutionContext.country`.
`AmbiguousResolutionError` hints are candidate-aware (no longer suggesting
`entity_types=` when the tied candidates share one type) and `str()` previews
the top candidates. `to=<typo>` errors suggest the closest code system
instead of dumping all of them, and the `domain=`-with-auto-routing error no
longer references internals. `from_records()` reports the offending row and
column for empty name cells.

**Behavior consistency.** `configure()` no longer clears settings that are
omitted from the call; passing `None` explicitly resets a setting to its
default (`cache_dir`, `default_to`). Mutating a returned result's lists no
longer corrupts the query cache. `as_of=` accepts ISO date strings on
`members_of`/`is_member`/`related`/`within`. `bulk()` pandas output preserves
`None` under pandas 3. `available_entity_types()` returns the fine-grained
types that `entity_types=` accepts. BYOD labels containing
NFKC-compatibility characters (`™`, `№`) now round-trip; existing BYOD disk
caches are rebuilt automatically.

**API consistency.** Scalar `resolve()`/`resolve_id()` now coerce numeric
input the same way `bulk()` does (`resolve_id(840)` → `country/USA`; integral
floats like `840.0` from numeric dataframe columns coerce cleanly in both
paths), and non-string types raise the `TypeError` the docstring always
promised — `bool` included. `ResolutionContext(country=...)` accepts ISO
alpha-3 alongside alpha-2 (`"USA"` and `"US"` behave identically). The pandas
and polars accessors no longer convert caller mistakes into all-`None`
columns: parameter-validation errors propagate (polars previously garbled
them through `map_batches`), and `on_error` is exposed with the same
`"raise"` default as `bulk()`. `ResolutionResult.reasons`, `.candidates`,
and `.refinement_hints` are tuples now — the documented frozen contract is
real, not advisory. Commonly raised errors (`UnknownCodeSystemError`,
`UnknownOutputError`, `UnknownDomainError`, `OutputMissingError`,
`DataPackNotAvailableError`, `CrosswalkError`, `ExplainNotAvailableError`,
`NoModulesInstalledError`) are importable from top-level `resolvekit`;
`resolvekit.errors` remains the canonical home.

**Docs.** Corrected the `snap()` candidate guidance and the
`UnknownOutputError`/`UnknownCodeSystemError` reference entries; refreshed
stale confidence figures in the tutorials; documented that code
auto-detection is case-sensitive by design while `from_system` is
case-insensitive.

**Performance.** The SymSpell typo index is now built in a background daemon
thread during `Resolver` construction (default on), so the build cost no longer
lands on the first query that passes the exact-match tiers. Opt out with
`warm=False` on any constructor (`Resolver.auto(warm=False)`,
`Resolver.from_modules(warm=False)`, etc.) to keep construction fully lazy.
`resolvekit.warm()` and `Resolver.warm()` are new synchronous, idempotent,
thread-safe functions that build all lazy indexes and return when they're ready
— for servers or batch jobs that want deterministic readiness. The large-tier
SymSpell index (706k terms, ~6 s to build on remote-data installs) is now
cached as a locally-generated pickle under `<cache-dir>/compiled/` after its
first build (~150 MB, loads in ~1.4 s on subsequent processes), keyed by the
dictionary files and symspellpy version; existing bundled-only installs are
unaffected.

## 0.1.2 (2026-06-11)

**Fixed.** `download()` crashed on a clean install with "Missing package
'tqdm' required for progress bars": pooch's progress bar needs tqdm, which is
not a resolvekit dependency. Downloads now show a progress bar when tqdm is
installed and run silently when it isn't.

## 0.1.1 (2026-06-11)

**Fixed.** Partial remote caches no longer error: after downloading a single
remote tier (e.g. `download("geo.admin1")`), `Resolver.auto()` raised
`MissingModuleDependencyError` demanding sibling tiers, and explicitly
requesting one tier via `module_ids` transitively queued every declared
sibling (a ~796 MB download). Declared dependencies on remote packs that are
not in the local cache are now skipped during loading and validation; bundled
and cached dependencies are still enforced.

**Docs.** Corrected the OECD DAC entry in NOTICE.md: OECD distributes its
content under CC BY 4.0 (attribution, commercial use permitted) since July
2024 — the previous wording incorrectly claimed a non-commercial restriction.
Also documented the DAC contribution to the org entity store and updated the
upstream URL.

## 0.1.0 (2026-06-11)

First public beta release.

**Resolution surface.** `resolve()` / `resolve_id()` scalar resolution, `bulk()` vectorized batch resolution (list, pandas, polars, ndarray, dict), `snap()` closest-match against a candidate list, `entity()` direct lookup by text, ID, or code, `parse()` / `parse_bulk()` entity-mention extraction (`resolvekit[parsing]`), and `Resolver.suggest()` typo-tolerant typeahead. Calibrated confidence on every result, with `ResolutionResult.explain()` scorecards.

**Entity data.** Geo and org domains, 16 modules total. Bundled in the wheel: countries, regions, continents, continental unions, and all six org modules (providers, lenders, political parties, companies, governments, data sources). Remote, fetched on first use from the pinned GitHub data release ([data-v2026.06](https://github.com/jm-rivera/resolvekit/releases/tag/data-v2026.06)): admin1 through admin5 and cities. Asset integrity is verified against SHA-256 checksums recorded in the shipped manifest.

**Codes and output.** 50+ country code systems (ISO 3166-1 alpha-2/alpha-3/numeric, M49, FIPS 10-4, Wikidata QID, DCID, IOC, ITU, and national-library authority IDs, among others), output pivot grammar (`to="name:fr"`, `iso3`, `continent`, ...), `configure(default_to=)` / `to()` output specs, and bundled country names in 10 languages.

**Graph and groups.** `members_of()` / `is_member()` / `known_groups()` with as-of date support, `related()` forward relation walks, `within()` reverse containment traversal.

**Bring your own data.** `Resolver.from_records()` standalone resolvers, `Resolver.augment()` overlays, `Crosswalk` and the `IGNORE` sentinel for caller-supplied overrides.

**Integrations.** pandas Series accessor (`resolvekit[pandas]`), polars Expr namespace (`resolvekit[polars]`).

Requires Python >= 3.12. Runtime dependencies: packaging, pooch, pydantic, rapidfuzz, symspellpy.

**Known limits.** Multilingual coverage is strongest in en/es/fr/de; `suggest()` fuzzy mode covers bundled tiers only (cities and admin2–5 are exact-prefix for now). See the [roadmap](https://jm-rivera.github.io/resolvekit/roadmap/) for what's next.
