"""The table of sources."""

from __future__ import annotations

from scripts.data_maintenance.refresh_groups import (
    oecd,
    our_world_in_data,
    population_prospects,
    unctad,
    undp,
    united_nations,
    world_bank,
)
from scripts.data_maintenance.refresh_groups.source import Source

SOURCES: tuple[Source, ...] = (
    Source(
        lists=("WB.IncomeGroup",),
        urls=(world_bank.PAGE,),
        link=world_bank.INCOME_LINK,
        parse=world_bank.parse_income,
    ),
    Source(
        lists=("WB.LendingGroup", "WB.FCV"),
        urls=(world_bank.PAGE,),
        link=world_bank.HISTORY_LINK,
        parse=world_bank.parse_lending_and_fragility,
    ),
    Source(
        lists=("WB.Region", "WB.Aggregate"),
        urls=(world_bank.PAGE,),
        link=world_bank.CLASS_LINK,
        parse=world_bank.parse_regions_and_aggregates,
    ),
    Source(
        lists=("UN.M49", "UN.SDG", "UN.LLDC"),
        urls=(unctad.GROUPS, population_prospects.WORKBOOK),
        parse=united_nations.parse_regions,
    ),
    Source(
        lists=("UN.SIDS",),
        urls=(united_nations.AREA_TREE,),
        parse=united_nations.parse_small_islands,
    ),
    Source(
        lists=("UN.LDC",),
        urls=(unctad.GROUPS,),
        parse=united_nations.parse_least_developed,
    ),
    Source(
        lists=("OHRLLS.SIDS",),
        urls=(unctad.GROUPS,),
        parse=united_nations.parse_ohrlls_small_islands,
    ),
    Source(
        lists=("UN.RegionalGroup",),
        urls=(united_nations.REGIONAL_GROUPS, united_nations.AREA_TREE),
        parse=united_nations.parse_regional_groups,
    ),
    Source(
        lists=("UN.Development", "UN.RegionalCommission", "UNICEF.Region"),
        urls=(population_prospects.WORKBOOK,),
        parse=population_prospects.parse_locations,
    ),
    Source(
        lists=(
            "OECD.DAC.Region",
            "OECD.DAC.IncomeGroup",
            "OECD.DAC.Recipients",
            "OECD.Fragility",
        ),
        urls=(oecd.RECIPIENTS, oecd.NAMES),
        parse=oecd.parse_recipients,
    ),
    Source(
        lists=("OECD.DAC", "OECD.NonDAC"),
        urls=(oecd.DONORS, oecd.NAMES),
        parse=oecd.parse_donors,
    ),
    Source(
        lists=our_world_in_data.LISTS,
        urls=(our_world_in_data.REGIONS,),
        parse=our_world_in_data.parse_regions,
    ),
    Source(
        lists=("UNDP.HumanDevelopment", "UNDP.Region"),
        urls=(undp.PAGE,),
        link=undp.TABLE_LINK,
        parse=undp.parse_human_development,
    ),
    Source(
        lists=("UNCTAD.DevelopmentStatus",),
        urls=(unctad.CLASSIFICATIONS, unctad.GROUPS),
        parse=unctad.parse_development_status,
    ),
)
