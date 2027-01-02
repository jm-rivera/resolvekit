# December 2026 reconciliation

These files are inputs to the release repair. They are outside the installed
package. They record source choices on 20 December 2026 for the 2026.12 build.
The source notices in [NOTICE.md](../../../src/resolvekit/NOTICE.md) apply.

## Administrative names

`admin-names-2026-12.csv.gz` is a UTF-8 CSV with one row per repaired ID.
It contains 3,965 admin2, 19,914 admin3, 22,806 admin4 and 1,223 admin5 names.
The level, ID and complete stored parent set must match the input. The script
requires an ID placeholder in both the entity and its canonical name row.
It preserves every existing real name, code, ID, alias and containment link.
A name can describe a historical subdivision, and several places can share a
label. Use a DCID or an administrative parent to disambiguate.

- **DC** means the public datacommons.org graph. We queried name,
  nameWithLanguage, typeOf and containedInPlace by exact ID. We used the
  builder's unambiguous fallback for base names, English variants and
  agreeing translations. When both sides supplied parents, we required at
  least one to agree. No administrative link was changed.
- **WD** means Wikidata. For ambiguous and missing labels we checked English
  labels, official name (P1448), native label (P1705), multilingual defaults,
  local languages by country (P17), and other tagged translations. A local
  or translated label is a display choice without a claim of official status.
  The reference column records the QID or redirect target. Original IDs
  remain distinct even if Wikidata now redirects one of them.
- **Eurostat GEO** supplies 75 matching NUTS codes. Historical names and
  non-geographic Extra-Regio units use the labels in the official code list.
- **Review** flags include translated titles and two Bangladesh IDs with
  disputed status in Bengali. Their Bishnupriya Manipuri labels agree in both
  graphs. Q66600920 uses the Bengali label from Wikidata revision 998864343,
  supported by its current description and parent. For 428 article-style
  labels, the source title is preserved separately. A matching redirect
  label or a title without the parenthesized qualifier supplies the display name.

This repair covers the existing inventory. It makes no claim that every
subdivision in the world is present. Discovery differences alone are
insufficient grounds for deleting or moving records.

## Ranking and lookup

`sitelinks-2026-12.json` maps each of 260 country-tier IDs to a Wikidata
QID and sitelink count. Q5689 and Q1183 supply missing scoring inputs for
Åland and Puerto Rico. The old Q21590062 redirects to Q10372207. The stored
codes stay unchanged. Normalize the full country tier together, then compute
region scores from distinct reachable countries with the existing builder.
A region without a country signal receives the builder's zero score.

`place-ranks-2026-12.csv.gz` has the Wikidata sitelink count of each city and
administrative area of the optional packs, or its population if it has no count. The
populations are the latest `Count_Person` of public Data Commons. Both were read on
31 December 2026. `replay_remote` turns them into prominence with
`compute_place_prominence`. A place with neither gets 0.
The count belongs to the Wikidata item of the ID or of the Wikidata code, or to the item
that this one was merged into. 6,049 places have neither ID nor code. Theirs comes from
the item with the same FIPS code (P774, P882) or NUTS code (P605), and for Prague,
Innsbruck and Klagenfurt from the item of the city. Two records of
one item and one name, such as `geoId/0613077` and `wikidataId/Q2050926` for
Chilcoot-Vinton, are the same place. About 3,000 of them have the count 0, so that the record
with the official code ranks above its double, or for merged items the record of the
item that remains.

`place-names-2026-12.csv.gz` has 13,583 Wikidata labels and 73,895 other English
names, read on 31 December 2026,
that `replay_remote` adds to the places of the optional packs. 8,675 are
the English label of a place that lacked it, such as "Lombardy". The others are the
label in an official language of the country, where the packs had that name for
another place only. "القاهرة" was the name of a village in Yemen and not of Cairo.
Labels with brackets are left out. The other names are English alternative labels. 948
add "City" to a name of the place, such as "Kisumu City", where no other place has them.
72,947 have a comma, such as "Cambridge, Ontario". Several places can share one. They match only as a whole, because
"Roswell, Mexico" is a part of "Roswell, New Mexico". These are left out:

- names with a digit, an empty part, or more than four parts
- names whose last part is no stored name of an area that the place is linked to, such as "Fargo, AK"
  for a place in Arkansas
- names made of names of countries or of first-level areas of the country, such as "Luxembourg, Belgium"
  and "California, Maryland", because a text can list both
- names that end in a country, such as "Berlin, USA", where `resolve()` gives another place or several
  for the first part in that country

`city-areas-2026-12.txt.gz` has the IDs of the 12,812 administrative areas that public Data
Commons also types as `City`, read on 31 December 2026. `replay_remote` copies their records to
`geo.cities`, with the type `geo.city`. In a random sample of 40 that have a large city of
GeoNames, 38 were the city or its municipality. Al Hoceima is a province, and Yangshuo a county.

`geonames-names-2027-01.csv.gz` has 3,585 names that `replay_remote` adds to the cities and
administrative areas, from the `alternateNamesV2` file of GeoNames, read on 1 January 2027. They are
former names of cities, such as "Saigon" and "Leningrad", short and English names of first-level
areas, such as "Valencia" and "Toyama", and English names of cities of at least 100,000 people.
GeoNames and the packs are matched by Wikidata ID, or by the name and a distance under 15 km for a
city of at least 15,000 people. A name without a language counts only if two other languages have
it too. These are left out:

- a former name that a better-known place has today, such as "Smyrna". The place of the former name
  must have three times the prominence of each present owner.
- another name that a place of more than half the prominence has. An area can share its name with
  a place inside it, such as Lviv.

`place-coordinates-2027-01.csv.gz` has coordinates for 36,513 places without any, such as Delhi
and Moscow, from Wikidata (P625), read on 1 January 2027. 211 places are left out, because Wikidata
has several positions for them that are far apart.

`geonames-towns-2027-01.csv.gz` has 69,509 towns that `replay_remote` adds to `geo.cities`, from
the `cities1000` file of GeoNames (CC BY 4.0), read on 1 January 2027. They have 1,000 people or
more, and no place of `geo.admin2`, `geo.admin3` or `geo.cities` within 50 km has their name. Parts
of a larger town and abandoned places are left out. `geonames-city-areas-2027-01.txt.gz` has the IDs
of 4,593 more, which an administrative module already has. `replay_remote` copies those, as it does
the areas in `city-areas-2026-12.txt.gz`.

- The ID is the Wikidata item that GeoNames or Wikidata (P1566) links to the town, if its
  coordinates are less than 20 km away and no other place has it. 44,636 towns have one. The other
  24,873 have the ID of GeoNames, such as `geonames/1791079`. 1,133 towns are left out, because
  `geo.cities` has their item under another name.
- The parent is the second-level area of GeoNames, or the first-level one, or the country if the
  modules have neither. An area is matched by its Wikidata item, or by its name if one area of
  the country has it. 1,247 towns have only the country.
- `sitelinks` is the count of the item. A town without an item has the median of the towns of its
  size with one: 8 below 10,000 people, 12 below 50,000, and 17 above.

The rows of `retired_ids.json` with a `module` are 93 first-level areas that the packs had twice.
18 had two records under one Wikidata item, such as `nuts/FRH` and `nuts/FR52` for Brittany. The
others had two items for one unit, such as `wikidataId/Q5245991` and `nuts/NO011` for Oslo. Some
items were merged on Wikidata, and some are of Latvian municipalities before and after 2021.
`replay_remote` moves the names, codes and links of the old ID to the one that stays. In Moldova,
the item of a municipality joins that of its city, such as Chișinău. Elsewhere a city and the area
around it stay two records, such as Djibouti.

`first-level-areas-2027-01.json` has the first-level areas that `replay_remote` adds to
`geo.admin1`, from Wikidata, read on 1 January 2027. They are the items with a current ISO 3166-2 code
(P300) that the packs lacked, and the provinces of Angola and the Central African Republic that have
no code yet. Each has its English label and aliases, and its label in the official language of
the country. `names` corrects wrong labels of other records, and `iso3166_2` adds codes that they
lacked, and corrects those of Akershus, of Lankaran and its district, and of the provinces of Iran,
which ISO numbered again. The Iranian codes were read on 2 January 2027 from Wikidata (P300), and agree
with the list of the Debian package `iso-codes`.

`area-links-2027-01.csv` has the links that `replay_remote` adds and drops, checked on 1 January 2027:

- A district gets a link to a first-level area if GeoNames (`allCountries`, by Wikidata item, or by a name
  that one unit of the country has) and Wikidata (P131) both place it there, or if its
  Wikidata parent is one of the added areas. Its link to another area that still exists is dropped. A
  link to a former area stays.
- Each former province of Vietnam has a link to the province that it joined in July 2025, in place of a
  link for each district.
- Towns in an added area are matched with GeoNames by name and a distance under 10 km. GeoNames
  has the older regions of Mali, Algeria and Angola. There, the district and the town with the
  name of the new area are linked to it, and the others are not.
- A place without a country gets a link to that of its Wikidata item (P17), or to its state if its ID is
  that of a place in the United States. 119 places stay without one. Most are historical, such as Polish
  communes before 1939.
- Links to another country that the name of an area caused are replaced, such as those of four
  communes of Vietnam to Luoyang in China. Links to a country that the place is not in, by its
  coordinates and its other links, are dropped, such as that of Middelburg to a former department of France.
- The Russian units in Crimea and Zaporizhzhia are also linked to the Ukrainian ones.

`replay_remote` also stores the `country_code` of each place. The docstring of `store_countries` has the rule.

Each pack also has the `contained_in` links of the areas above its places that are in other packs,
without the areas. `builder/area_links.py` derives them from all packs. So a resolver finds the
country and the province of a town when the packs in between are not loaded.

The seven compatibility spellings lost during the preceding refresh are
nonpreferred aliases. The revised French spelling remains available. US-GU
is also indexed as an ISO subdivision code.

## Inventory and parent evidence

`inventory-2026-12.json.gz` stores the SHA-256 of every staged input database
and per-module operations with source and reference fields. The second pass
adds 152 admin1 and 16,805 city labels. It updates selected city coordinates,
parent links and registry codes. Verified additions by source are as follows.

| Register | Records | How to interpret the hierarchy |
| --- | ---: | --- |
| ELSTAT 2026 | 4,664 | 31 December 2025 register. Parent and child codes differ by two digits. Some existing municipalities and regional units share a pack. |
| Albania and Bangladesh | 18 | OCHA administrative codes, plus one union with a Bangladesh geocode. |
| Côte d’Ivoire | 91 | Sous-préfectures link to their department. |
| Cameroon | 205 | Two arrondissements and 203 communes link to their department. Municipalities retain the pack's admin5 convention. An arrondissement code is never used as a commune ID. |
| Yemen CSO | 180 | Dated 2004 census units in Ibb, including 55 villages. Three existing children now have their missing village links. |

The ELSTAT review also restored 83 direct parent links on previously
published communes. Their codes are indexed in the register namespace.

Pack numbers follow the stored source classification. They can skip a level.
For undated work, check the census year and local class. Do not infer the
legal status of an area from a statistical identifier. The historical China
catalogue ships separately. Each row has an NBS code, parent and vintage.

The organization review covers 906 existing records in four packs. It adds
six entities, retains old spellings and uses the publisher's native codes.
Explicitly name the systems `fec:party`, `wb:ids:counterpart` and `elstat`
when resolving codes. Registry identifiers were withheld for conflicting
issuer and share-class identities.

## Replay the optional packs

From this checkout, use the same uv-managed Python 3.12.14 on Linux as CI
(SQLite 3.53.1). The replay verifies the compressed and unpacked October
inputs, applies the territory migration, both label passes and the inventory, and
adds the names, country links and prominence of places. It rebuilds the search
indexes and compares every output with package metadata.
It creates a **new** cache directory only on success.

The replay needs the IDs of countries and continental unions as owners of
administrative links. It checks the IDs of the bundled packs against
`IDS_SHA256` in `replay_remote.py`, the digests of the reviewed sets. Other
changes to these packs, such as region links, do not affect the optional packs. After a deliberate ID
change, review the inventory links before updating the digest.

```bash
uv sync --frozen --all-groups --all-extras
uv run --no-sync python -m scripts.data_maintenance.replay_remote ../december-cache
export RESOLVEKIT_CACHE_DIR="$PWD/../december-cache"
export RESOLVEKIT_OFFLINE=1
uv run --no-sync python -m benchmarks
uv run --no-sync python -m scripts.benchmark.check_eval_gate
uv run --no-sync python -m scripts.benchmark.check_capitals_eval_gate
```

For offline input add `--inputs DIRECTORY` to the replay command. Supply
the six `geo-*-entities.sqlite.gz` files from [data-v2026.10](https://github.com/jm-rivera/resolvekit/releases/tag/data-v2026.10).
The dictionary files are regenerated. The package already contains the
other ten modules.

## Replay all inventory changes on the intermediate build

For the full inventory pass, stage the ten bundled modules from commit
`4bbc0fd` and the six corresponding uncompressed remote databases under
`STAGED_ROOT/{geo,org}/MODULE` with that commit's metadata. Use a disposable
copy. This is the intermediate build after the earlier `repair_candidate`
step. Avoid applying either pass twice.

```bash
python -m scripts.data_maintenance.reconcile_inventory "$STAGED_ROOT"
```

The script verifies the 16 input fingerprints before any writes. After a
successful replay, follow [the release procedure](../../../data-releases.md)
to prepare assets and sync the manifest. Compare against the previous
release using the retention check before publishing.

## Country regions

`refresh_country_regions` applies the region rules in
`builder/containment.py` to the packaged countries. On 22 December 2026 it
changed three links after the inventory pass.

- Kosovo joined Southern Europe. M49 has no entry for it. The link follows
  [World Population Prospects 2024](https://population.un.org/wpp/assets/Excel%20Files/4_Metadata/WPP2024_F01_LOCATIONS.xlsx),
  LocID 412.
- The German Democratic Republic moved from Western to Eastern Europe,
  following the [Demographic Yearbook 1985](https://unstats.un.org/unsd/demographic-social/products/dyb/dybsets/1985%20DYB.pdf),
  p. 34.
- The Netherlands Antilles link to the Caribbean now carries the dates
  1954-12-15 and 2010-10-10. [M49](https://unstats.un.org/unsd/methodology/m49)
  records the dissolution.

```bash
python -m scripts.data_maintenance.refresh_country_regions src/resolvekit/_data/geo/countries
python -m scripts.release.sync_manifest
```

## Members of published groups

`drop_group_links` applies the rule in `builder/groups.py` to the packaged countries.
The members of a published group are only in `_data/groups/groups.json`, so a country
has no link to one. The script removed 1,637 `member_of` links and 387 `contained_in`
links. The records and names of the groups stay, and so do links from places and
regions to groups. A second run changes nothing.

```bash
python -m scripts.data_maintenance.drop_group_links src/resolvekit/_data/geo/countries
python -m scripts.release.sync_manifest
```

## Organization records

`scripts.build.build_organizations` applies the OECD lists, `oecd_curation.yaml`,
`institutions.yaml`, `organization_names.yaml` and
`_core/linking/data/retired_ids.json` to the packaged organizations and regions, and removes the IDs in `exclude_entity_ids` and
`REMOVED_ENTITY_IDS` of `builder/module_catalog.py`. It gives the bodies in
`INTERGOVERNMENTAL_BODIES` of that file the type `geo.organization`, and each group the
`type` in `groups.yaml`. The sources are in the comments
of the YAML files. It writes only the packs whose rows change, and a second run
changes nothing.

```bash
python -m scripts.build.build_organizations
python -m scripts.release.sync_manifest
```

## OECD channels of delivery

`builder/data/oecd_channels.yaml` holds the 413 channels in the OECD's DAC and CRS
code workbook, with its URL, edition and SHA-256. `org.channels` combines them with
the 446 channels of the online code list in `oecd_dac.yaml`, which has every code
in the workbook. Neither list marks a channel as withdrawn. The workbook's donor
row is kept for the 26 channels where it is a donor code. The other 19 rows, such
as 917 for the European Commission, are not in its donor lists.

```bash
python -I scripts/data_maintenance/refresh_oecd_channels.py DAC-CRS-CODES.xlsx
python -m scripts.build.build_organizations
python -m scripts.release.sync_manifest
```

## Administrative ancestor audit

Of 2,291 previously unlinked records across admin1–4, 2,190 now have a
verified ancestor. The inventory stores the evidence path, including any
intermediate DCIDs absent from the packs. A link can skip tiers. It expresses
geographic containment and does not imply immediate legal parentage.

- 2,115 paths use public Data Commons containment checked against Wikidata
  country statements or the NUTS country code. Fourteen American Samoa
  counties use Census geography under 60 and the existing territorial link.
- Four paths use Wikidata P131 with a matching country and 57 use P17
  country scope alone. Four undated reflexive links were removed while
  retaining the other verified parents.
- 101 historical or conflicting records retain their IDs without a new
  undated parent. These include 67 with no corresponding country in the pack,
  17 with missing or competing countries, 16 with a dissolution or successor,
  and one school whose place type needs review.

The audit also adds `country/FRA` as a second parent of four mainland regions
that Data Commons places only in Metropolitan France (`country/FXX`):
Centre-Val de Loire (`nuts/FR24`), Pays de la Loire (`nuts/FR51`),
Provence-Alpes-Côte d'Azur (`nuts/FR82`) and Corsica (`nuts/FR83`). The other
mainland regions already had that link. Eurostat's
[GEO code list](https://ec.europa.eu/eurostat/api/dissemination/sdmx/2.1/codelist/ESTAT/GEO?format=TSV)
has the four codes under the country code FR. The `add_parent` operation checks
the existing parents before it adds the link. These four rows were checked on
23 December 2026.

The same operation adds the European Union as a parent of the 63 places that
Data Commons puts directly in Guadeloupe, Martinique, French Guiana, Réunion or
Saint Martin. The European Commission
[lists these territories and Mayotte](https://oceans-and-fisheries.ec.europa.eu/coastal-communities/europes-outermost-regions_en)
as outermost regions and "an integral part of the EU". The packs hold no place
directly in Mayotte. The territories themselves get no such link, because
`within("EU", entity_type="geo.country")` lists member states. Places in French
Polynesia, New Caledonia and the other French territories get none either. These
rows were checked on 24 December 2026.

Bélep, Koné and Poya are communes of New Caledonia that Data Commons also places
directly in France, which would put them in the EU. The `drop_parent` operation
removes that link. They keep `country/NCL`, which is itself in `country/FRA`.

All other paths were checked on 20 December 2026. Data Commons records can be
inspected at https://datacommons.org/browser/ followed by the DCID. Wikidata
statements are CC0. See the package notice for Data Commons attribution.

## Optional phrases

`optional_phrases_review.json` accepts or rejects the phrases that
`build_optional_phrases.py` finds before country names in `geo.countries`, such
as "republic of", with a reason for each rejection. Claude decided them on
23 December 2026 and no person has checked them yet. The script writes
`src/resolvekit/_core/matching/data/optional_phrases.json`.

## Spelling exclusions

`spelling_exclusions_review.json` lists texts close to a country name that mean
something else, such as "Columbia" and "the status", and words that equal a
stored name without its accents, such as "suede" (Suède). Claude chose them on
22 and 23 December 2026 and no person has checked them yet. They come from the
candidates that `build_spelling_exclusions.py` found in Tatoeba (CC BY 2.0 FR)
and among the proper nouns of Wikidata's lexemes (CC0). The script adds the
common words from Wikidata by itself and writes
`src/resolvekit/_data/parse/spelling_exclusions.json`, which records the
download date and SHA-256 of both sources. The same script writes `name_words`,
the organization names that are also English words, with its own source record,
and those that the review file lists because they are words of another language,
such as "sida" (AIDS in French and Spanish), or common abbreviations. A language model
chose the latter among the names that the word frequencies of wordfreq have, on 30
December 2026. It also chose "nafta", which is crude oil or petrol in several
languages and the trade bloc in capitals.

## Texts with another meaning

`build_other_meanings.py` writes `src/resolvekit/_core/matching/data/other_meanings.json`,
the texts that `resolve()` does not correct to another entity. Run it again when the
bundled names or the matching change, after `scripts.release.sync_manifest`. It takes a
few minutes and prints the words that the review does not decide, and every other listed
text that would be part of the name of an organization. Add each of them to the review
and run it again. It reads two snapshots.

`other_meanings_sources.json.gz` has the names of the capitals and large cities in
GeoNames (CC BY 4.0) and the common words of six languages in Tatoeba (CC BY 2.0 FR),
with the download date and SHA-256 of each source. `--refresh` rewrites it.

`other_meanings_review.json` decides the words that the bundled data corrects. It also
decides every word, first name and place that is only part of the name of one
organization. `words` go on the list. `kept` texts keep their answer, such as
nationalities, languages, "Columbia", and short names of companies such as "Samsung"
and "Delta". A language model decided them on 30 December 2026 and no person has checked them yet.

## Names of companies

`wikidata_companies.txt.gz` has the English labels of the companies in Wikidata (CC0)
that at least five Wikipedias have an article on, one on each line, retrieved on
1 January 2027. `build_known_names.py --refresh` writes it, and `build_known_names.py`
reads it for `known_names.bin`.
