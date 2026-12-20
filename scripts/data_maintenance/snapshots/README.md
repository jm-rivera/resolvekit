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

The seven compatibility spellings lost during the preceding refresh are
nonpreferred aliases. The revised French spelling remains available. US-GU
is also indexed as an ISO subdivision code.

## Replay

Use a disposable checkout of the staged candidate at `e8b5b24`. Copy the
repair module and this folder into it. Provide the six uncompressed optional
packs matching that checkout's metadata under their respective module
folders. Admin2–5 and cities are the 2026.10 assets. Admin1 is the staged
territory migration with twelve rows already moved into countries.
From that checkout, with the development dependencies installed, run

```bash
python -m scripts.data_maintenance.repair_candidate src/resolvekit/_data
RESOLVEKIT_RELEASE_CALVER=2026.12 RESOLVEKIT_RELEASE_EXECUTE=1 python -m scripts.release.release_data
python -m scripts.release.sync_manifest
RESOLVEKIT_VERIFY_STRICT=1 python -m scripts.release.verify_bundled_data
python -m scripts.release.check_retention "$PREVIOUS_DATA_ROOT" src/resolvekit/_data --before-cache "$PREVIOUS_PACK_CACHE"
```

The commands prepare local assets. The release script refuses a published
tag. Keep the optional databases, dictionaries and compressed assets outside
the wheel. Verify that every remote asset and dictionary downloads and that
the retention check reports no losses before publishing.

## Name collisions

The wheel includes `packs/geo/data/name_redirects.json`. Its 940 pairs are
the intersection of Wikidata redirects (owl:sameAs) for repaired IDs with
admin records whose current destination already owns the same normalized
name. If both match a query, exact name search prefers the active destination
before truncating candidates. The original codes and IDs continue to work.
A missing destination, explicit geographic, historical or language context,
or a type restriction excluding the target preserves access to the old match.
