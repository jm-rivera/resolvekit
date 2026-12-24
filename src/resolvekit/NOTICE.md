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

## Country groups

The lists of country groups in `_data/groups/groups.json` keep the terms of their sources, set out below. The [country group lists](https://github.com/jm-rivera/resolvekit/blob/main/docs/reference/country-groups.md) page gives the source address, edition and licence of every list.

resolvekit changes what it reads: it matches members to its own entity IDs, adds other names of the groups, and compiles the lists into one file. Some lists also carry corrections and dates from other sources, which the `note` of the list in [the source files](https://github.com/jm-rivera/resolvekit/tree/main/src/resolvekit/builder/data/groups) describes. The publishers have not endorsed resolvekit, and errors in the lists as shipped are resolvekit's responsibility.

### CC BY 4.0

[Creative Commons Attribution 4.0 International](https://creativecommons.org/licenses/by/4.0/).

- European Union: member states, euro area and Schengen Area.
- New Zealand Ministry of Foreign Affairs and Trade: parties to the CPTPP.
- OECD: all OECD lists.
- World Bank: all World Bank lists.

### CC BY 3.0 IGO

[Creative Commons Attribution 3.0 IGO](https://creativecommons.org/licenses/by/3.0/igo/).

- United Nations: development regions and regional commissions from World Population Prospects 2024.
- UNCTAD: development status, and the members of the G77.
- UNDP: human development groups and developing regions.
- UNICEF: regions, read from World Population Prospects 2024.

### CC0 1.0

[Creative Commons CC0 1.0 Universal](https://creativecommons.org/publicdomain/zero/1.0/). These lists are read from [Wikidata](https://www.wikidata.org/).

AES, African Union, AMU, Andean Community, Arab League, ASEAN, BRIC, CARICOM, CEMAC, CIS, COMESA, Commonwealth, Council of Europe, CPLP, EAC, EAEU, ECCAS, ECOWAS, the past and present compositions of the European Union, G8, MERCOSUR, OPEC, OSCE, SACU and SADC.

### United Nations terms of use

[Terms of use of the United Nations](https://www.un.org/en/about-us/terms-of-use). These lists cover Member States, M.49, SDG regions, least developed countries, landlocked developing countries, small island developing States, and regional groups of Member States.

### APEC terms of use, reuse with credit

The member economies of APEC, from the Asia-Pacific Economic Cooperation.

### EEAS legal notice, reuse with acknowledgement

The member states of the GCC and of SAARC, from the European External Action Service.

### EFTA copyright notice, reuse with acknowledgement

The member states of EFTA and the contracting parties to the EEA Agreement, from the European Free Trade Association.

### IMF terms, permission needed for commercial reuse

The IMF lists come from the statistical appendix of the World Economic Outlook, October 2026. The [IMF terms](https://www.imf.org/en/about/copyright-and-terms) allow reuse with attribution and require permission for commercial reuse. resolvekit has no such permission, and commercial users need to ask the IMF. Only the names of the groups and their members are used.

### All rights reserved

The pages of G24, IGAD, OIC, RCEP and SCO reserve all rights. Only the names of the members are used, with the dates of membership.

### No terms of reuse stated

The pages of BRICS, G20, G7, NATO, OECS, Pacific Islands Forum, WAEMU and WTO state no terms of reuse. Only the names of the members are used, with the dates of membership.

### MIT

These lists are read from the file of regions kept by [Our World in Data](https://github.com/owid/etl): Ember, Energy Institute, FAO, IHME, ILO, Maddison Project, Our World in Data, Pew Research Center, UCDP, WHO, and World Inequality Database. The institution named for each list defines its regions.

The notice below is the text of the `LICENSE` file of that repository.

```text
MIT License

Copyright (c) 2022 Global Change Data Lab

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```
