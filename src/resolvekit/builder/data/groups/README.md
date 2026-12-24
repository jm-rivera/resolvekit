# Country group lists

Each file holds one published list and is named after its `id`. `publishers.yaml` holds the names of the publishers. The compiler turns the files into `_data/groups/groups.json` and `docs/reference/country-groups.md`.

A refresh reads the lists in `scripts/data_maintenance/refresh_groups/sources.py` from their publishers, compares most of the others with Wikidata or an official file, and prints what changed and what needs a person:

```bash
uv run python -m scripts.data_maintenance.refresh_groups
```

- `--check` prints the lists that are due for a check, without reading the network.
- `--list ID` reads one list.
- `--allow-losses` accepts a list that loses groups, members or history. Use it with `--list`, after checking that the publisher made the change.

A refresh replaces the members of the lists that it reads. If such a list is wrong, correct its parser.

`.github/workflows/refresh-groups.yml` runs the refresh once a month. It puts changes in a pull request, and opens the issue "Country groups need attention" for everything that needs a person. Review the pull request against the summary in it, and merge it.

The other lists are kept by hand. After an edit, run:

```bash
uv run python -m scripts.build.compile_groups
```

It names the file and the member if something is wrong. It also puts the members in order. Do not write comments in a list file. Use `note`.

## Fields of a list

| Field | Meaning |
| --- | --- |
| `id` | The name of the file. The IDs of new groups start with `groups/` and this ID. |
| `publisher` | A name in `publishers.yaml`. |
| `name`, `names` | The name of the list, and other names for `source=`. |
| `edition` | The publisher's edition, such as `FY27`. Leave it out if the publisher states none. |
| `published` | The day the edition came into force. |
| `read` | The day on which the source was read. A refresh that finds no change moves it only if the list was due. |
| `url`, `licence` | The source that was read, and its terms. |
| `via` | The organization whose copy was read, if `url` is not the publisher's. |
| `history_from` | The first date the list can answer for. The default is `published`. |
| `check_after` | The day to read the source again. |
| `partition` | `true` if a country is in one group at most on any date. |
| `default` | `true` if the list answers for a name that several lists have. |
| `fixed` | `true` if the groups never change. No dates are needed then. |
| `code_system` | The system of the `code` of members, such as `oecd:dotstat`. |
| `note` | What a reader has to know, and the sources of dates. |

A group has an `id`, a `name` and `members`. It can have the publisher's `code`, other `names`, the `entities` in the packs that are the same thing, and the region that it `defines`. `group()` finds a group by its own names, so give it the abbreviation as well as the publisher.

A member is `{iso3: KEN}`, or `{entity: EuropeanUnion}` for a record without an ISO3 code. `from` is the first day of membership and `until` is the first day after it. `label` is the publisher's name, if it could mean another country.

## A member joins or leaves

1. Find the day on an official page.
2. Add a line with `from`, or add `until` to the line of the member. A future date is allowed. A member that returns gets a second line.
3. Set `edition` and `published` to those of the change once it is in force. Set `read` to today and `check_after` to the next date to look.
4. If the country is in `KNOWN_DIFFERENCES` in `scripts/data_maintenance/refresh_groups/hand_kept.py`, check that the entry is still right.
5. Compile, and open the group on the day before and on the day of the change with `as_of=`.

## A check that finds no change

For a list kept by hand, record the check. This sets `read` to today and `check_after` to a year from now:

```bash
uv run python -m scripts.data_maintenance.refresh_groups --checked ASEAN
```

For a list that the refresh reads, run the refresh. If the list is still due, the publisher is late or its new edition has a new address.

## A new edition of the IMF lists

The IMF publishes the World Economic Outlook each April and October. Its site refuses automated requests, so open the statistical appendix in a browser and update the five `IMF.*` files from Online Tables B, D and E. The number of members of each group is in Online Table A. Syria is in the regions but not in the income or export groups.

## A new list

1. Add the file, with every field that applies. A list needs `published` or `history_from`, and `check_after`, unless it is `fixed`.
2. Add the publisher if it is new.
3. Add the organization to `WIKIDATA_ITEMS` in `hand_kept.py`, if its item in Wikidata holds every member.
4. Compile.

`group()` then opens the group. For `resolve()` to find its name too, add it to `../groups.yaml` and rebuild the packs.

## A new publisher

Add its `name` to `publishers.yaml`, with the `aliases` that a user may type for `source=`.

## A new automatic source

1. Write a parser in `scripts/data_maintenance/refresh_groups/`. It takes the files read, the records in the packs and today's date, and returns one `ListSnapshot` for each list. `undp.py` is a short example.
2. Set the fields that belong to the publisher. A field that the parser leaves out, such as `names` or `default`, stays as it is in the file.
3. Leave out the dates of members if the source has none. The refresh then dates each change.
4. Raise `SourceError` if the source does not have what the parser expects. `read_columns` does this for tables.
5. Add a `Source` to `sources.py` and a test to `tests/builder/test_refresh_groups.py`.
6. Run the refresh with `--list` and the ID of the list.
