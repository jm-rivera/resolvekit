# How to work with country groups

Filter or label a table by a group such as the EU, "Africa" or the World Bank's income groups, choose whose definition to use, and look up a past date.

## Filter a table to a group

`contains()` returns True or False for each row. The column can hold names, codes or entity IDs.

```python
import pandas as pd
import resolvekit as rk

aid = pd.DataFrame({
    "recipient": ["Kenya", "Congo", "Africa unspecified", "Nepal", "Ghana"],
    "usd_m": [2900, 210, 1924, 1100, 1400],
})
africa = rk.group("Africa", source="OECD")
aid[africa.contains(aid["recipient"])]
```

```
            recipient  usd_m
0               Kenya   2900
1               Congo    210
2  Africa unspecified   1924
4               Ghana   1400
```

`source="OECD"` selects the OECD's definition. The OECD counts money for the region as a whole, and by "Congo" it means the Republic of the Congo. The UN's definition has only countries, so the same table gives a warning:

```python
rk.group("Africa").contains(aid["recipient"])
# UserWarning: Africa (UN M.49) counts these as False:
#   1 row for no single country: 'Africa unspecified'. group("Africa", source="OECD") counts them.
```

One warning covers the whole column. It counts the rows whose value was not recognized, could mean several places, or is not a country. Read it before you sum the column. A missing value is False without a warning.

Lists, tuples, NumPy arrays, and pandas and Polars columns give the same shape back. One value gives one answer:

```python
rk.group("EU").contains("France")    # True
```

### Codes

Codes made of letters, such as `"KEN"`, need nothing more. A publisher's groups also recognize that publisher's own codes. Name the code system for numbers:

```python
rk.group("Africa", source="OECD").contains(["KEN", "F_X"])            # [True, True]
rk.group("Africa").contains([404, 840], from_system="iso_numeric")    # [True, False]
```

A number without `from_system=` raises `ValueError`, because several systems use the same numbers. The message names the systems that have your codes.

## Label a table with the group of each country

`group_of()` returns the name of the group that holds each value:

```python
rk.group_of(["Kenya", "France", "Nepal"], source="World Bank income groups")
# ['Lower middle income', 'High income', 'Lower middle income']
```

`source=` has to name a list that has each country in one group at most. A source with several lists, such as `"World Bank"`, raises `ValueError` with the calls you can use.

For a table with several years, pass a column of dates as `as_of`. Each row then gets the group of its own date:

```python
panel = pd.DataFrame({"country": ["Kenya", "Kenya", "Kenya"], "year": [1980, 2010, 2020]})
panel["income"] = rk.group_of(
    panel["country"],
    source="World Bank income groups",
    as_of=panel["year"].astype(str) + "-12-31",
)
# UserWarning: World Bank Income groups has no group for these:
#   1 row before 1988-07-01, the first date of the list.
panel
```

```
  country  year               income
0   Kenya  1980                 None
1   Kenya  2010           Low income
2   Kenya  2020  Lower middle income
```

A year on its own raises `ValueError`, because groups change during a year. A country that the publisher puts in no group gives None, and a warning counts these rows.

### World Bank income groups by data year

The World Bank changes its income groups on 1 July. `as_of` gives the classification in force on that day.

The World Bank's own table has two header rows, the fiscal year and the calendar year of the income data. For data year 2010 it gives the classification that came into force on 1 July 2011. If your years are data years, pass 1 July of the next year:

```python
china = pd.DataFrame({"country": ["China", "China"], "year": [2009, 2010]})
rk.group_of(
    china["country"],
    source="World Bank income groups",
    as_of=[f"{year + 1}-07-01" for year in china["year"]],
).tolist()
# ['Lower middle income', 'Upper middle income']
```

With `as_of="2010-12-31"`, China is in the lower middle income group.

### Membership on a date for each row

A list with one group, such as the EU's member states, tells who was a member on the date of each row:

```python
trade = pd.DataFrame({
    "country": ["United Kingdom", "United Kingdom", "France"],
    "date": ["2018-06-30", "2022-06-30", "2022-06-30"],
})
trade["eu"] = rk.group_of(trade["country"], source="EU Member states", as_of=trade["date"])
trade[trade["eu"].notna()]
```

```
          country        date              eu
0  United Kingdom  2018-06-30  European Union
2          France  2022-06-30  European Union
```

`contains()` compares every row with the members on one date, the date of the group.

## Get the countries of a group

```python
eu = rk.group("EU")
eu
# <Group European Union | EU Member states, February 2020 | 27 countries and territories>

eu.countries()              # ['country/AUT', 'country/BEL', ...]
eu.countries(to="iso3")     # ['AUT', 'BEL', 'BGR', ...]
eu.countries(to="name")     # ['Austria', 'Belgium', 'Bulgaria', ...]
```

`group()` takes a name, an abbreviation or an entity ID, so `"EU"`, `"European Union"` and `"EuropeanUnion"` open the same group. It ignores case and does not correct spelling. A name it does not know raises `GroupNotFoundError` with the nearest names.

`to=` takes any code system or name that [`resolve()`](../reference/api.md#resolve) can return as one value. A country without the code is left out, and a `UserWarning` names it.

## List the groups of a country

Pass `member=` with a name, a code or an entity ID:

```python
rk.groups(member="Kenya")
rk.groups(member="KEN", source="World Bank")
```

## Choose whose definition to use

Several organizations publish a group called "Africa". `groups()` lists them:

```python
rk.groups("Africa")
```

```
9 groups

Name    Source                        Edition                Countries  Other lines  Open with
Africa  UN M.49                       read December 2026     60                      group("Africa")
Africa  OECD DAC regions              Code list version 1.7  56         8            group("Africa", source="OECD")
Africa  FAO Regions                   read December 2026     60                      group("Africa", source="FAO")
Africa  ILO Regions                   read December 2026     57                      group("Africa", source="ILO")
Africa  Ember Regions                 read December 2026     57                      group("Africa", source="Ember")
Africa  Energy Institute Regions      read December 2026     58                      group("Africa", source="Energy Institute")
Africa  Our World in Data Continents  read December 2026     58                      group("Africa", source="Our World in Data")
Africa  WHO Regions                   read December 2026     47                      group("Africa", source="WHO")
Africa  UCDP Regions                  read December 2026     53                      group("Africa", source="UCDP")
```

`group("Africa")` returns the UN M.49 group, which is the default for this name. The last column shows the call that opens each of the others. When a name has several definitions and no default, `group()` raises `AmbiguousGroupError` and lists the calls to choose from.

`source=` takes a publisher (`"OECD"`), a published list (`"World Bank income groups"`) or a list ID (`"WB.IncomeGroup"`).

```python
rk.groups(source="World Bank income groups")
rk.groups()     # one row for each published list
```

## Include the lines that are not countries

Some lists have lines such as "Africa, regional", which stand for spending that no country received. `countries()` leaves them out and `members()` includes them:

```python
africa = rk.group("Africa", source="OECD")
len(africa.countries())          # 56
len(africa.members())            # 64
africa.members(to="name")[-1]    # 'Africa, regional'
```

`members(to=...)` raises `OutputMissingError` when a line has no value for the code, so that no line is lost without notice. Use `countries(to="iso3")` for country codes.

## Look up a past date

Pass `as_of` as a date or an ISO string. The United Kingdom was a member of the EU until 31 January 2020:

```python
rk.group("EU", as_of="2018-01-01").contains("United Kingdom")    # True
rk.group("EU").contains("United Kingdom")                        # False
len(rk.group("EU", as_of="2018-01-01").countries())              # 28
```

Each published list has a first date. An earlier `as_of` raises `GroupCoverageError`, which gives that date in `history_from`. When `groups()` finds some lists that go back far enough and some that do not, it leaves out the others and names them in a `UserWarning`.

Most lists by region, such as UN M.49 and the World Bank's regions, are known only in their current edition. For a table with several years, use them without `as_of`:

```python
rk.group_of(["Kenya", "France"], source="World Bank regions")
# ['Sub-Saharan Africa', 'Europe & Central Asia']
```

Some groups have fixed members, such as `"EU28"`, `"G8"` and `"BRIC"`. For these, `as_of` has no effect and raises a `UserWarning`.

```python
len(rk.group("EU28").countries())    # 28
len(rk.group("G8").countries())      # 8
```

## When did a country join?

`history()` returns every period of membership that the list records:

```python
eu = pd.DataFrame(rk.group("EU").history(to="iso3"))
eu[eu["member"].isin(["GBR", "HRV"])]
```

```
   member  valid_from valid_until
7     GBR  1973-01-01  2020-02-01
27    HRV  2013-07-01        None
```

`valid_until` is the first day after membership. It is empty for a current member, and `valid_from` is empty where the source gives no date. A list that is known only in its current edition has no dates.

## Cite the group you used

`citation` gives the publisher, list, edition and address:

```python
print(rk.group("EU").citation)
# European Union (EU Member states, edition February 2020): 27 countries and territories. https://european-union.europa.eu/principles-countries-history/eu-countries_en (read 2026-12-24).
```

The parts are also attributes: `publisher`, `list_name`, `edition`, `url` and `licence`.

## Use groups from your own data

An entity in your own data pack is a group when other entities have a `member_of` link to it. `group()` and `groups()` find it by any stored name or by its ID, with your module's ID as the publisher, or `custom` if you load several modules. Links to a published group, such as `groups/NATO`, add members to that group in the resolver that loads your pack. The printed group and its `citation` count these members apart from those that the publisher lists.

A group of yours that shares a name with a published group makes the name ambiguous. The error lists one call for each.

## Next

- [`group()`, `groups()` and `group_of()` reference](../reference/api.md#group) for every parameter, attribute and error.
- [List entities in a region](list-entities-in-a-region.md) for the places inside a region at any level, from `within()`.
