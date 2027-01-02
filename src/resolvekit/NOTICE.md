# Data Notices and Attributions

resolvekit bundles data derived from the following upstream sources. Where a
license requires attribution, that attribution is given below.

## GeoNames

- **Contributes:** 69,509 towns of `geo.cities`, place names, alternate names, and
  geographic hierarchy data of the geo entity store (countries, admin divisions, cities), and some of
  the city names in `_core/matching/data/other_meanings.json`.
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

`_core/matching/data/known_names.bin` has hashes of the first word of the names of
companies.

Most names of organizations and groups in
`builder/data/organization_names.yaml` are labels, short names and aliases of the
items named there, retrieved on 30 December 2026. A language model chose them, and no
person has checked the choice. The others have their source beside them in the file. A
language model gave those with a web address, and the names that
`builder/data/oecd_curation.yaml` lists in its header. Another one checked them against
the summaries of web search results. No person has checked them. A language model also
gave the Spanish and French names of ministries and offices, and nobody has compared them
with a source.

Wikidata lexemes also supply most of the ordinary words in
`_data/parse/spelling_exclusions.json`, which `parse()` does not take for a
misspelt country name or for a name without its accents. The `name_words` in that
file, organization names that are also ordinary words, come from the same lexemes, and
a language model added words of other languages. It looked them up in the word
frequencies of [wordfreq](https://github.com/rspeer/wordfreq), which are not included.

## Tatoeba

- **Contributes:** some of the words and short phrases in
  `_data/parse/spelling_exclusions.json`, the words in
  `_packs/geo/ordinary_words.json`, some of the Chinese and Japanese words
  in `_data/parse/deny_list.json`, and most of the words in
  `_core/matching/data/other_meanings.json`. No sentence is redistributed.
- **Upstream:** https://tatoeba.org/en/downloads
- **License:** Creative Commons Attribution 2.0 France (CC BY 2.0 FR)
  https://creativecommons.org/licenses/by/2.0/fr/
- **Modifications:** texts of one or a few words within two letters of the name of a
  country, region or organization, and words that equal a stored name without its
  accents, were extracted, normalized and selected by a language model or by how
  often they occur. The words in `ordinary_words.json` are names of places that the
  sentences mostly have in small letters. No person has checked the selection.
- **Attribution required:** Tatoeba (https://tatoeba.org) and its contributors.

## US Census Bureau

- **Contributes:** the personal names in `_core/matching/data/other_meanings.json`, from
  the lists of frequent names of the 1990 census. They were read from the PyPI
  package `names` 0.3.0. `_core/matching/data/known_names.bin` has hashes of surnames
  from the 2010 census, read from a copy at https://github.com/fivethirtyeight/data
  (CC BY 4.0).
- **Upstream:** https://www.census.gov/topics/population/genealogy/data/1990_census.html
- **License:** public domain, as a work of the US Government
- **Modifications:** only names that `resolve()` would correct to a country, region
  or organization were extracted.

## Chinese and Japanese word lists

- **Contributes:** some of the Chinese and Japanese words in
  `_data/parse/deny_list.json`, which hold the name of a country without meaning
  it. The word lists themselves are not redistributed.
- **Upstream and license:**
  - jieba, `extra_dict/dict.txt.big` (https://github.com/fxsjy/jieba), MIT License,
    Copyright (c) 2013 Sun Junyi
  - SudachiDict 20250825 (https://github.com/WorksApplications/SudachiDict), Apache
    License 2.0, Copyright (c) 2017-2023 Works Applications Co., Ltd. It includes
    part of UniDic, Copyright (c) 2011-2013, The UniDic Consortium, under the
    BSD 3-Clause License, and part of NEologd, Apache License 2.0
  - IPADIC, `mecab-ipadic` (https://github.com/taku910/mecab), Copyright 2000, 2001,
    2002, 2003 Nara Institute of Science and Technology. All Rights Reserved. Use,
    reproduction and distribution are permitted under the terms in its `COPYING`
    file, which also has the terms of ICOT Free Software.
- **Modifications:** the words that hold a bundled Chinese or Japanese country name
  were extracted, and a language model selected and shortened those that do not
  mean the country. No person has checked the selection.

## Eurostat

The December 2026 geography repair uses the English names of 112 NUTS codes
from the [Eurostat GEO code list](https://ec.europa.eu/eurostat/api/dissemination/sdmx/2.1/codelist/ESTAT/GEO)
retrieved on 20 December 2026. Historical designations were retained. ResolveKit
matched IDs and normalized the labels for search. See the [Eurostat copyright
and reuse policy](https://ec.europa.eu/eurostat/about-us/policies/copyright).

## Unicode CLDR (Common Locale Data Repository)

- **Contributes:** canonical country names and locale-specific display names
  across languages used in the entity store and resolver, and the country names
  and some of the city names in `_core/matching/data/other_meanings.json`. Also names of
  continents and UN regions in `builder/data/regions.yaml` and
  `builder/sources/seed/continents.py`.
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
- **License:** OECD Terms and Conditions. The terms for data allow any use,
  including commercial use, with attribution. Most written content published
  since 1 July 2024 is under Creative Commons Attribution 4.0 International
  (CC BY 4.0), and earlier written content can be reused with attribution.
  https://www.oecd.org/en/about/terms-conditions.html
  https://creativecommons.org/licenses/by/4.0/
  The workbook states no licence of its own, and we have not confirmed with the
  OECD which licence applies to it. The workbook is not redistributed.
- **Modifications:** only the codelists (codes, names, and the ISO3 crosswalk)
  were extracted and repackaged; no OECD statistical, financial, or aid-flow
  data is redistributed.
- **Attribution required:** OECD DAC codelists are used under the OECD Terms
  and Conditions. Source: OECD Development Assistance Committee
  (DAC). The OECD logo and branding are not covered by this license and are
  not used.

## HDX Python Country / UN M49

- **Contributes:** a small set of UN M49 official short-form country names in
  Spanish and French (e.g. "Botswana", "Bolivia (Estado Plurinacional de)")
  that are not present in Wikidata or CLDR. These are the lines marked
  `# UN-OCHA M49` in `builder/data/formal_names.yaml`. The other lists in that
  file say where their names come from: Wikidata (CC0), CLDR, or the section below.
  Most names of UN regions in Chinese, French, Russian and Spanish in
  `builder/data/regions.yaml` are from the M49 page itself. Its header names the others.
- **Upstream:** https://github.com/OCHA-DAP/hdx-python-country (UN M49 standard,
  https://unstats.un.org/unsd/methodology/m49/)
- **License:** hdx-python-country library is MIT-licensed; the underlying M49
  country-name data is published by the UN Statistics Division.

## Country names without a source

A language model wrote about 1,600 country names in
`builder/data/formal_names.yaml`. They are the formal names in Arabic, Chinese,
French, German, Italian, Japanese, Portuguese, Russian and Spanish, some Swahili
names, their abbreviations, most names of former
countries, and labels in the style of the Penn World Table, the Maddison Project,
the Correlates of War project, UN Comtrade, UNCTAD, V-Dem and the World Bank.
They are the section `whole_names` and the lists marked in the comments of that
file. The formal names in German, Italian, Japanese and Portuguese were compared with
the translations of Debian iso-codes, and no person has checked them. The traditional
Chinese forms were converted from the simplified ones with OpenCC (Apache-2.0). Nobody has
compared the others with a source, and no file of those publishers was read for them.

A language model also gave six names of UN regions in `builder/data/regions.yaml`: those of
Southern Africa in Arabic, Italian and Swahili, of Middle Africa in Chinese, and of
Micronesia in Japanese and Russian. No person has checked them.

## pycountry / Debian iso-codes

- **Contributes:** ISO 3166-1 and ISO 4217 code definitions used at BUILD time
  to validate and normalize country codes and currency codes. The names of 16
  ISO 3166-2 subdivisions that hold the name of another country, such as "New
  Jersey", are in `_data/parse/deny_list.json`, some in their English form.
- **Upstream:** https://github.com/flyingcircusio/pycountry (wraps Debian iso-codes,
  https://salsa.debian.org/iso-codes-team/iso-codes)
- **License:** GNU Lesser General Public License v2.1 (LGPL-2.1)
  https://www.gnu.org/licenses/old-licenses/lgpl-2.1.html
- **Note:** the wheel redistributes the subdivision names above, taken from
  pycountry 26.2.16 under LGPL-2.1. It has no code of pycountry or iso-codes, and
  no other part of their data.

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

The lists of country groups in `_data/groups/groups.json` name countries and the groups they belong to, with dates. They hold no statistics and no text from the publishers. The [country group lists](https://github.com/jm-rivera/resolvekit/blob/main/docs/reference/country-groups.md) page gives the source, edition, licence and reuse terms of every list. The sections below name each list by its ID, the name of its [source file](https://github.com/jm-rivera/resolvekit/tree/main/src/resolvekit/builder/data/groups). `IMF.*` stands for every ID that starts with `IMF.`.

`reuse` reports the terms of the source that was read:

- `open`: any use, including commercial use, with credit at most.
- `restricted`: the source asks for permission for some use.
- `unstated`: the source gives no terms of reuse.

`resolvekit.groups(reuse="open")` returns the groups of the open lists.

These terms are those of the source. Which countries belong to an organization, or to a region that a publisher defines, is a publicly known fact, and terms on a web page or a file may not reach it. This differs by country and by list. A list of the members of an organization records only facts, and a publisher makes choices when it draws regions of its own. resolvekit reports the terms and does not judge whether they apply to your use. It has no permission from the publishers of the restricted lists beyond their published terms.

resolvekit changes what it reads: it matches members to its own entity IDs, adds other names of the groups, and compiles the lists into one file. Some lists carry corrections and dates from other sources, including Wikipedia, worldstatesmen.org and official records. The `note` of the list in [the source files](https://github.com/jm-rivera/resolvekit/tree/main/src/resolvekit/builder/data/groups) names them. The publishers have not endorsed resolvekit, and errors in the lists as shipped are resolvekit's responsibility.

### Open: CC BY 4.0

[Creative Commons Attribution 4.0 International](https://creativecommons.org/licenses/by/4.0/).

- European Union: member states, euro area, its past compositions, and Schengen Area (`EU`, `Eurozone`, `EU.EuroArea`, `Schengen`).
- New Zealand Ministry of Foreign Affairs and Trade: parties to the CPTPP, and signatories of RCEP (`CPTPP`, `RCEP`).
- OECD: all OECD lists (`OECD`, `OECD.*`). The [OECD terms](https://www.oecd.org/en/about/terms-conditions.html) put most written content under this licence and allow any use of data with attribution.
- World Bank: all World Bank lists (`WB.*`).
- Ember, FAO, ILO, Maddison Project and UCDP: regions, read from the file of Our World in Data (`Ember.Region`, `FAO.Region`, `FAO.Subregion`, `ILO.Region`, `ILO.Subregion`, `Maddison.Region`, `UCDP.Region`). The terms are those of [Ember](https://ember-energy.org/creative-commons/), the [FAO databases](https://www.fao.org/contact-us/terms/db-terms-of-use/en/), the [ILO](https://www.ilo.org/rights-and-permissions), the [Maddison Project Database](https://www.rug.nl/ggdc/historicaldevelopment/maddison/releases/maddison-project-database-2023) and [UCDP](https://ucdp.uu.se/downloads/).

### Open: CC BY 3.0 IGO

[Creative Commons Attribution 3.0 IGO](https://creativecommons.org/licenses/by/3.0/igo/).

- United Nations, read from the classification of [UNCTAD](https://unctadstat.unctad.org/EN/Classifications.html): M.49, SDG regions, least developed countries, and landlocked developing countries (`UN.M49`, `UN.SDG`, `UN.LDC`, `UN.LLDC`).
- UN-OHRLLS, read from the same classification of UNCTAD: small island developing States (`OHRLLS.SIDS`).
- United Nations Department of Economic and Social Affairs, read from [World Population Prospects 2024](https://population.un.org/wpp/): development regions, regional commissions, the regions of UNICEF, the parts of Oceania in M.49, and the members of IGAD, OIC and WAEMU (`UN.Development`, `UN.RegionalCommission`, `UNICEF.Region`, `IGAD`, `OIC`, `WAEMU`).
- UNCTAD: development status, and the members of the G77 (`UNCTAD.DevelopmentStatus`, `G77`).
- UNDP: human development groups and developing regions (`UNDP.HumanDevelopment`, `UNDP.Region`).

### Open: CC0 1.0

[Creative Commons CC0 1.0 Universal](https://creativecommons.org/publicdomain/zero/1.0/). These lists are read from [Wikidata](https://www.wikidata.org/).

`AES`, African Union (`AU`), `AMU`, Andean Community (`AndeanCommunity`), `APEC`, Arab League (`ArabLeague`), `ASEAN`, `BRIC`, `BRICS`, `CARICOM`, `CEMAC`, `CIS`, `COMESA`, `Commonwealth`, Council of Europe (`CoE`), `CPLP`, `EAC`, `EAEU`, `ECCAS`, `ECOWAS`, the past and present compositions of the European Union (`EU.Composition`), `G7`, `G8`, `G20`, `MERCOSUR`, `NATO`, `OPEC`, `OSCE`, `SACU`, `SADC`, `SCO`, and the Member States of the United Nations (`UN`).

### Open: works of the United States Government

Works of the United States Government have no copyright protection in the United States ([17 U.S.C. 105](https://www.law.cornell.edu/uscode/text/17/105)).

- `OECS`: members, from the CIA World Factbook 2010.
- Pacific Islands Forum (`PIF`): members, from a report of the Congressional Research Service.
- `WTO`: members, from the 2024 Annual Report of the United States Trade Representative.

### Open: other terms

- EEAS: members of the `GCC` and of `SAARC`, under the [legal notice](https://www.eeas.europa.eu/eeas/legal-notice_en) of the European External Action Service, which authorizes reuse if the source is acknowledged.
- EFTA: members of EFTA and contracting parties to the EEA Agreement (`EFTA`, `EEA`), under the [copyright notice](https://www.efta.int/legal-notice) of the European Free Trade Association, which asks for acknowledgement.
- Our World in Data: continents (`OWID.Continent`), under the MIT licence below.
- Pew Research Center: regions (`Pew.Region`), under the [Pew terms](https://www.pewresearch.org/about/terms-and-conditions/), which allow reuse with credit, and do not allow a report to be republished in whole or in principal part.

### Restricted: the source asks for permission for some use

- IMF: all IMF lists (`IMF.*`), from the statistical appendix of the World Economic Outlook, October 2026. The [IMF terms](https://www.imf.org/en/about/copyright-and-terms) allow reuse of statistical data with attribution, and ask users to request permission for commercial reuse. For other content, such as the text of a publication, they require permission beyond personal, non-commercial use and fair use. They do not say which of the two a list of countries is.
- IHME: regions and super-regions of the Global Burden of Disease study (`IHME.*`). The [IHME terms](https://www.healthdata.org/data-tools-practices/data-practices/terms-and-conditions) allow non-commercial use.
- WHO: regions (`WHO.Region`). The [WHO terms](https://www.who.int/about/policies/publishing/copyright) require permission for commercial use.
- United Nations: small island developing States in M.49, and regional groups of Member States (`UN.SIDS`, `UN.RegionalGroup`). The [UN terms](https://www.un.org/en/about-us/terms-of-use) allow personal, non-commercial use of material from its website, without redistribution.

### Unstated: the source gives no terms of reuse

Energy Institute (`EI.Region`), `G24` and World Inequality Database (`WID.Region`). The page of the G24 has a copyright line only.

### Lists read from Our World in Data

The regions of Ember, the Energy Institute, FAO, IHME, ILO, the Maddison Project, Our World in Data, Pew Research Center, UCDP, WHO and the World Inequality Database are read from the file of regions kept by [Our World in Data](https://github.com/owid/etl), which has the MIT licence. That licence covers the file. The institution named for each list defines its regions, and the terms given above for the list are those of that institution.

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
