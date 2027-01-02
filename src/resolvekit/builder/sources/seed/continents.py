"""Hardcoded seed data for the seven continents, Americas (Q828) and World.

Continents are a closed set with stable Wikidata Q-IDs, so nothing is fetched.
This module provides the seed rows used by
``scripts/build/build_continents.py`` to produce the bundled
``geo.continents`` datapack.

This module also re-exports ``CONTINENT_REUSE_EDGES`` from
``builder.sources.seed.m49`` so that ``build_continents.py`` can write
the two continent-sourced ``contained_in`` reuse edges into the continents
pack.  Those edges are owned by ``geo.continents`` because their source
entities live there.

Entity IDs use the ``wikidataId/Q<n>`` form consistent with how Data
Commons surfaces Wikidata-sourced entities (e.g. ``wikidataId/Q756617``
for the Kingdom of Denmark in the countries pack).  The eval compares
against these IDs directly.

Each seed entry carries:
- ``entity_id``:     ``"wikidataId/Q<n>"`` form
- ``canonical_name``: English name
- ``entity_type``:   ``"geo.continent"``
- ``wikidata_qid``:  bare Q-ID string for the ``codes.wikidata`` row
- ``m49_code``:      three-digit M.49 code, or None
- ``names``:         tuple of (value, lang, name_kind) for retrieval
"""

from __future__ import annotations

from dataclasses import dataclass, field

from resolvekit._core.store.name_index import WHOLE_NAME
from resolvekit.builder.sources.seed.m49 import CONTINENT_REUSE_EDGES

__all__ = ["CONTINENTS", "CONTINENT_REUSE_EDGES", "ENTITY_TYPE", "WORLD_EDGES"]

ENTITY_TYPE = "geo.continent"


@dataclass(frozen=True, slots=True)
class ContinentSeedEntry:
    """One continent's seed data."""

    entity_id: str
    canonical_name: str
    wikidata_qid: str
    m49_code: str | None = None
    names: tuple[tuple[str, str, str], ...] = field(default_factory=tuple)


# Nine entities: the seven continents, the Americas (Q828) and World (m49/001).
# World has an m49 entity_id because aggregates target it. The M.49 code of the
# continent Antarctica is on the country, country/ATA. The record of North America has
# the countries of Northern America, 021, and not those of 003.
#
# The names in Italian, Japanese, Swahili and traditional Chinese, those of World and the
# further ones are from CLDR 49 and https://unstats.un.org/unsd/methodology/m49/.
#
# name tuples: (value, lang, name_kind)
# name_kind values: "canonical" (primary per language), "alias" (alternate), and WHOLE_NAME
# for ordinary words such as "monde", which allow no wrong letter, and for names whose
# words mean another continent, such as "Amerika Kusini"
CONTINENTS: tuple[ContinentSeedEntry, ...] = (
    ContinentSeedEntry(
        entity_id="wikidataId/Q15",
        canonical_name="Africa",
        wikidata_qid="Q15",
        m49_code="002",
        names=(
            ("Africa", "en", "canonical"),
            ("the Dark Continent", "en", "alias"),
            ("Dark Continent", "en", "alias"),
            ("Afrika", "de", "canonical"),
            ("África", "es", "canonical"),
            ("Afrique", "fr", "canonical"),
            ("África", "pt", "canonical"),
            ("Африка", "ru", "canonical"),
            ("非洲", "zh", "canonical"),
            ("أفريقيا", "ar", "canonical"),
            ("Africa", "it", "canonical"),
            ("アフリカ", "ja", "canonical"),
            ("Afrika", "sw", "canonical"),
        ),
    ),
    ContinentSeedEntry(
        entity_id="wikidataId/Q46",
        canonical_name="Europe",
        wikidata_qid="Q46",
        m49_code="150",
        names=(
            ("Europe", "en", "canonical"),
            ("Europa", "de", "canonical"),
            ("Europa", "es", "canonical"),
            ("Europe", "fr", "canonical"),
            ("Europa", "pt", "canonical"),
            ("Европа", "ru", "canonical"),
            ("欧洲", "zh", "canonical"),
            ("أوروبا", "ar", "canonical"),
            ("Europa", "it", "canonical"),
            ("ヨーロッパ", "ja", "canonical"),
            ("Ulaya", "sw", WHOLE_NAME),
            ("歐洲", "zh", "alias"),
        ),
    ),
    ContinentSeedEntry(
        entity_id="wikidataId/Q48",
        canonical_name="Asia",
        wikidata_qid="Q48",
        m49_code="142",
        names=(
            ("Asia", "en", "canonical"),
            ("Asien", "de", "canonical"),
            ("Asia", "es", "canonical"),
            ("Asie", "fr", "canonical"),
            ("Ásia", "pt", "canonical"),
            ("Азия", "ru", "canonical"),
            ("亚洲", "zh", "canonical"),
            ("آسيا", "ar", "canonical"),
            ("Asia", "it", "canonical"),
            ("アジア", "ja", "canonical"),
            ("Asia", "sw", "canonical"),
            ("亞洲", "zh", "alias"),
        ),
    ),
    ContinentSeedEntry(
        entity_id="wikidataId/Q49",
        canonical_name="North America",
        wikidata_qid="Q49",
        m49_code="021",
        names=(
            ("North America", "en", "canonical"),
            ("Northern America", "en", "alias"),
            ("Nordamerika", "de", "canonical"),
            ("América del Norte", "es", "canonical"),
            ("Amérique du Nord", "fr", "canonical"),
            ("América do Norte", "pt", "canonical"),
            ("Северная Америка", "ru", "canonical"),
            ("北美洲", "zh", "canonical"),
            ("أمريكا الشمالية", "ar", "canonical"),
            ("América septentrional", "es", "alias"),
            ("Norteamérica", "es", "alias"),
            ("Amérique septentrionale", "fr", "alias"),
            ("America del Nord", "it", "canonical"),
            ("北アメリカ", "ja", "canonical"),
            ("北アメリカ大陸", "ja", "alias"),
            ("América Setentrional", "pt", "alias"),
            ("Amerika Kaskazini", "sw", WHOLE_NAME),
            ("Amerika ya Kaskazini", "sw", WHOLE_NAME),
            ("北美", "zh", "alias"),
        ),
    ),
    ContinentSeedEntry(
        entity_id="wikidataId/Q18",
        canonical_name="South America",
        wikidata_qid="Q18",
        m49_code="005",
        names=(
            ("South America", "en", "canonical"),
            ("Südamerika", "de", "canonical"),
            ("América del Sur", "es", "canonical"),
            ("Sudamérica", "es", "alias"),
            ("Amérique du Sud", "fr", "canonical"),
            ("América do Sul", "pt", "canonical"),
            ("Южная Америка", "ru", "canonical"),
            ("南美洲", "zh", "canonical"),
            ("南美", "zh", "alias"),
            ("أمريكا الجنوبية", "ar", "canonical"),
            ("America del Sud", "it", "canonical"),
            ("南アメリカ", "ja", "canonical"),
            ("Amerika Kusini", "sw", WHOLE_NAME),
        ),
    ),
    ContinentSeedEntry(
        entity_id="wikidataId/Q55643",
        canonical_name="Oceania",
        wikidata_qid="Q55643",
        m49_code="009",
        names=(
            ("Oceania", "en", "canonical"),
            ("Australia and Oceania", "en", "alias"),
            ("Ozeanien", "de", "canonical"),
            ("Oceanía", "es", "canonical"),
            ("Océanie", "fr", "canonical"),
            ("Океания", "ru", "canonical"),
            ("大洋洲", "zh", "canonical"),
            ("أوقيانوسيا", "ar", "canonical"),
            ("Oceania", "it", "canonical"),
            ("オセアニア", "ja", "canonical"),
            ("Oceânia", "pt", "canonical"),
            ("Oceania", "sw", "canonical"),
        ),
    ),
    ContinentSeedEntry(
        entity_id="wikidataId/Q51",
        canonical_name="Antarctica",
        wikidata_qid="Q51",
        names=(
            ("Antarctica", "en", "canonical"),
            ("Antarktika", "de", "canonical"),
            ("Antártida", "es", "canonical"),
            ("Antarctique", "fr", "canonical"),
            ("Antártica", "pt", "canonical"),
            ("Антарктида", "ru", "canonical"),
            ("南极洲", "zh", "canonical"),
            ("أنتاركتيكا", "ar", "canonical"),
        ),
    ),
    ContinentSeedEntry(
        entity_id="wikidataId/Q828",
        canonical_name="Americas",
        wikidata_qid="Q828",
        m49_code="019",
        names=(
            ("Americas", "en", "canonical"),
            ("New World", "en", "alias"),
            ("Amerika", "de", "canonical"),
            ("América", "es", "canonical"),
            ("Amérique", "fr", "canonical"),
            ("Américas", "pt", "canonical"),
            ("Америка", "ru", "canonical"),
            ("美洲", "zh", "canonical"),
            ("أمريكا", "ar", "canonical"),
            ("Américas", "es", "alias"),
            ("Amériques", "fr", "alias"),
            ("Americhe", "it", "canonical"),
            ("アメリカ大陸", "ja", "canonical"),
            ("Северная и Южная Америка", "ru", "alias"),
            ("Amerika", "sw", "canonical"),
            ("الأمريكتان", "ar", "alias"),
        ),
    ),
    ContinentSeedEntry(
        entity_id="m49/001",
        canonical_name="World",
        wikidata_qid="Q16502",
        m49_code="001",
        names=(
            ("World", "en", "canonical"),
            ("Welt", "de", WHOLE_NAME),
            ("Mundo", "es", WHOLE_NAME),
            ("Monde", "fr", WHOLE_NAME),
            ("Mondo", "it", WHOLE_NAME),
            ("世界", "ja", WHOLE_NAME),
            ("Mundo", "pt", WHOLE_NAME),
            ("Весь мир", "ru", WHOLE_NAME),
            ("Dunia", "sw", WHOLE_NAME),
            ("世界", "zh", WHOLE_NAME),
            ("العالم", "ar", WHOLE_NAME),
        ),
    ),
)

# M.49 puts every continent in the World. North and South America are in it through the
# Americas.
WORLD_EDGES: tuple[tuple[str, str], ...] = tuple(
    (entry.entity_id, "m49/001")
    for entry in CONTINENTS
    if entry.entity_id not in {"m49/001", *dict(CONTINENT_REUSE_EDGES)}
)
