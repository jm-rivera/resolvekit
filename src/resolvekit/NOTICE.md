# Data Notices and Attributions

resolvekit bundles data derived from the following upstream sources. Where a
license requires attribution, that attribution is given below.

## GeoNames

- **Contributes:** place names, alternate names, and geographic hierarchy data
  used in the geo entity store (countries, admin divisions, cities).
- **Upstream:** https://www.geonames.org/ / https://download.geonames.org/export/dump/
- **License:** Creative Commons Attribution 4.0 International (CC BY 4.0)
  https://creativecommons.org/licenses/by/4.0/
- **Modifications:** data was extracted, filtered, normalized, and repackaged
  into SQLite.
- **Attribution required:** GeoNames data is used under CC BY 4.0. GeoNames is
  a trademark of GeoNames.

## Data Commons (Google)

- **Contributes:** canonical entity identifiers (`geoId/`, `country/`,
  `wikidataId/`, etc.) and entity metadata for geo and organisation entities.
- **Upstream:** https://datacommons.org/
- **License:** Creative Commons Attribution 4.0 International (CC BY 4.0)
  https://creativecommons.org/licenses/by/4.0/
- **Modifications:** data was extracted, filtered, normalized, and repackaged
  into SQLite.

## Development Finance Observatory

The offline development finance catalogue uses the organization and aggregate
export and curated aliases from [Development Finance Observatory APIs](https://github.com/DevelopmentFinanceObservatory/apis/tree/9c2916be5c2242dada67dbd50baa252cbdda3475).
Country spellings were checked against the same repository's place names.
The repository's MIT notice is included in `catalogues/data/DFO-LICENSE`.
The [Observatory](https://developmentfinance.org/) does not maintain this snapshot.

## UN System Data Commons

[UN Data](https://data.un.org/) supplies the identifiers and labels for
country of origin, geography counterpart and international organization
dimension members. ResolveKit maps these to places and organizations offline.
The data comes from the [UN System Data Commons deployment](https://unsd-datacommons.gcp.un-icc.cloud/).
See the [United Nations terms of use](https://www.un.org/en/about-us/terms-of-use).
The mappings and any errors in them are ResolveKit's responsibility.

## Wikidata

- **Contributes:** labels, aliases, and entity relationships for geo and
  organisation entities.
- **Upstream:** https://www.wikidata.org/
- **License:** Creative Commons CC0 1.0 Universal (public domain dedication)
  https://creativecommons.org/publicdomain/zero/1.0/

Wikidata lexemes also supply most of the ordinary words in
`_data/parse/spelling_exclusions.json`, which `parse()` does not take for a
misspelt country name or for a name without its accents. The `name_words` in that
file, organization names that are also English words, come from the same lexemes.

## Tatoeba

- **Contributes:** some of the words and short phrases in
  `_data/parse/spelling_exclusions.json`. No sentence is redistributed.
- **Upstream:** https://tatoeba.org/en/downloads
- **License:** Creative Commons Attribution 2.0 France (CC BY 2.0 FR)
  https://creativecommons.org/licenses/by/2.0/fr/
- **Modifications:** texts of one or a few words within two letters of a country
  name, and words that equal a stored name without its accents, were extracted,
  normalized and selected by a language model or by how often they occur. No
  person has checked the selection.
- **Attribution required:** Tatoeba (https://tatoeba.org) and its contributors.

## Eurostat

The December 2026 geography repair uses the English names of 112 NUTS codes
from the [Eurostat GEO code list](https://ec.europa.eu/eurostat/api/dissemination/sdmx/2.1/codelist/ESTAT/GEO)
retrieved on 20 December 2026. Historical designations were retained. ResolveKit
matched IDs and normalized the labels for search. See the [Eurostat copyright
and reuse policy](https://ec.europa.eu/eurostat/about-us/policies/copyright).

## Unicode CLDR (Common Locale Data Repository)

- **Contributes:** canonical country names and locale-specific display names
  across languages used in the entity store and resolver.
- **Upstream:** https://cldr.unicode.org/ / https://github.com/unicode-org/cldr-json
- **License:** Unicode License (permissive)
  https://www.unicode.org/license.txt

## OECD DAC (Development Assistance Committee)

- **Contributes:** DAC recipient, provider, channel, and agency codes with
  their English/French names and an ISO3 crosswalk. These populate DAC codes
  on countries and regions in the geo entity store and provider,
  government-agency and channel entities in the org entity store.
- **Upstream:** https://development-finance-codelists.oecd.org/ (DAC and CRS
  code lists) and the DAC and CRS code workbook, updated January 2026
  (https://webfs.oecd.org/oda/DataCollection/Resources/DAC-CRS-CODES.xlsx), for
  French channel names, channel acronyms and the provider codes of channels.
- **License:** OECD Terms and Conditions. Since 1 July 2024 most OECD data and
  content is published under Creative Commons Attribution 4.0 International
  (CC BY 4.0), which permits reuse — including commercial use — with
  attribution; earlier content is available on terms similar to CC BY 4.0.
  https://www.oecd.org/en/about/terms-conditions.html
  https://creativecommons.org/licenses/by/4.0/
  The workbook states no licence of its own, and we have not confirmed with the
  OECD which licence applies to it. The workbook is not redistributed.
- **Modifications:** only the codelists (codes, names, and the ISO3 crosswalk)
  were extracted and repackaged; no OECD statistical, financial, or aid-flow
  data is redistributed.
- **Attribution required:** OECD DAC codelists are used under the OECD Terms
  and Conditions (CC BY 4.0). Source: OECD Development Assistance Committee
  (DAC). The OECD logo and branding are not covered by this license and are
  not used.

## HDX Python Country / UN M49

- **Contributes:** a small set of UN M49 official short-form country names in
  Spanish and French (e.g. "Botswana", "Bolivia (Estado Plurinacional de)")
  that are not present in Wikidata or CLDR. These are the lines marked
  `# UN-OCHA M49` in `builder/data/formal_names.yaml`; all other multilingual
  aliases are sourced from Wikidata (CC0) or CLDR.
- **Upstream:** https://github.com/OCHA-DAP/hdx-python-country (UN M49 standard,
  https://unstats.un.org/unsd/methodology/m49/)
- **License:** hdx-python-country library is MIT-licensed; the underlying M49
  country-name data is published by the UN Statistics Division.

## pycountry / Debian iso-codes

- **Contributes:** ISO 3166-1 and ISO 4217 code definitions used at BUILD time
  to validate and normalize country codes and currency codes.
- **Upstream:** https://github.com/flyingcircusio/pycountry (wraps Debian iso-codes,
  https://salsa.debian.org/iso-codes-team/iso-codes)
- **License:** GNU Lesser General Public License v2.1 (LGPL-2.1)
  https://www.gnu.org/licenses/old-licenses/lgpl-2.1.html
- **Note:** pycountry and iso-codes are used at build time only and are not
  redistributed in the wheel data.

## Administrative and statistical registers

ResolveKit matched selected names, place codes and parent relationships to
existing IDs, added translations or aliases and normalized names for search.
The following Common Operational Datasets on HDX are used under
[CC BY 3.0 IGO](https://creativecommons.org/licenses/by/3.0/igo/).

- [Albania](https://data.humdata.org/dataset/cod-ab-alb), GADM and UNHCR
- [Bangladesh](https://data.humdata.org/dataset/cod-ab-bgd), Bangladesh Bureau of Statistics
- [Cameroon](https://data.humdata.org/dataset/cod-ab-cmr), Institut National de Cartographie
- [Côte d’Ivoire](https://data.humdata.org/dataset/cod-ab-civ), Comité National de Télédétection et d’Information Géographique

Other comparisons used the [Greek statistical register, 2026](https://www.statistics.gr/el/statistics/-/publication/SKA01/2026)
from ELSTAT (31 December 2025 boundaries), the [CVUC municipal directory](https://cvuc-uccc.com/annuaire-des-communes/),
[Bangladesh geocodes](https://github.com/nuhil/bangladesh-geocode),
[Yemen CSO's 2004 Ibb census](https://archive.org/download/cso2004-ibb/ibb.pdf),
[OCHA Yemen district boundaries](https://data.humdata.org/dataset/cod-ab-yem)
and the [US Census Bureau's 2010 geography records](https://www.census.gov/geographies/reference-files/time-series/geo/gazetteer-files.2010.html).
Census settlement identities refer to the indicated vintage.

The separate Chinese statistical catalogue matches Wikidata and Data Commons
IDs to the National Bureau of Statistics' [2023 statistical codes](https://github.com/modood/Administrative-divisions-of-China/tree/c49d495b40ac73eb1a66f6eeae5f8fd10696f035/dist)
via the modood snapshot, dated 30 June 2023. It includes a verified subset.

## Organization identifiers

Registry comparisons used [OpenFIGI](https://www.openfigi.com/),
the [SEC issuer list](https://www.sec.gov/files/company_tickers.json),
the [FEC reporting code table](https://www.fec.gov/campaign-finance-data/party-code-descriptions/),
[World Bank International Debt Statistics](https://api.worldbank.org/v2/sources/6/counterpart-area?format=json&per_page=1000)
and [OECD development finance code lists](https://development-finance-codelists.oecd.org/CodesList.aspx).
ResolveKit matched issuer and organization names, preserved historical
spellings and added selected identifiers in their publisher namespaces.
