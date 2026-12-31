# Country group lists

Each file holds one published list and is named after its `id`. `publishers.yaml` holds the names of the publishers. The compiler turns the files into `_data/groups/groups.json` and `docs/reference/country-groups.md`.

A refresh reads the lists in `scripts/data_maintenance/refresh_groups/sources.py` from their publishers, compares most of the others with Wikidata or an official file, and prints what changed and what needs a person:

```bash
uv run python -m scripts.data_maintenance.refresh_groups
```

- `--check` prints the lists that are due for a check, without reading the network.
- `--list ID` reads one list.
- `--allow-losses` accepts a list that loses groups, members or history. Use it with `--list`, after checking that the publisher made the change.
- `--baseline DIR` counts losses and changes from the lists in another folder.

A refresh refuses a list in which a country leaves every group, a former member is missing from the history that a source gives, or a group loses more than a tenth of its members. A publisher can make such a change, so check its page and accept the change with `--allow-losses`.

A refresh replaces the members of the lists that it reads. If a member is wrong, correct the parser. If a date is wrong, correct it in the list file. Later runs keep a day that is earlier than the one they wrote, unless the parser gives the dates itself.

Some exits are known before the source has them. Add `until` and `scheduled: true` to the line of the member. While the source still has the member, a refresh keeps the line, also after that day, and the summary names it. Once the source drops the member, the refresh removes `scheduled`. A source that gives the dates of its members replaces these lines too, so put such a day in its parser.

Many sources give neither the dates of members nor the day on which an edition came into force. For these lists the refresh writes the day on which it first read a change, and the summary has the line "Dates to replace". Find the real day on an official page and put it in the file before you merge, because `history()` and `as_of=` use it.

`.github/workflows/refresh-groups.yml` runs the refresh once a month. It puts changes in a pull request, and opens the issue "Country groups need attention" for everything that needs a person. While the pull request is open, each run counts losses from `main` and rewrites the description, which gives the whole difference from `main`. Replace the dates that the summary names, wait for the Tests workflow of the branch, and merge. If you accept a loss, do it on the branch of the pull request.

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
| `url`, `licence` | The source that was read, and the name of its terms. |
| `reuse` | What those terms allow: `open`, `restricted` or `unstated`. See [Terms of a source](#terms-of-a-source). |
| `via` | The organization whose copy was read, if `url` is not the publisher's. |
| `history_from` | The first date the list can answer for. The default is `published`. |
| `check_after` | The day to read the source again. |
| `partition` | `true` if a country is in one group at most on any date. |
| `default` | `true` if the list answers for a name that several lists have. |
| `fixed` | `true` if the groups never change. No dates are needed then. |
| `code_system` | The system of the `code` of members, such as `oecd:dotstat`. |
| `note` | What a reader has to know, and the sources of dates. |

A group has an `id`, a `name` and `members`. It can have the publisher's `code`, other `names`, the `entities` in the packs that are the same thing, and the region that it `defines`. `shared_names` also find the group, but other lists use them for other countries, so `group()` never takes this list as the default for them. The group's own `name` belongs in `shared_names` too if another list of the publisher has a group of that name. A name of another publisher belongs here, unless one of the lists is marked `default`: the compiler refuses it among `names`. `group()` finds a group by the group's own names, so add an abbreviation to the group as well as to the publisher. Groups of different publishers can have the same name. `group()` then asks for `source=`, unless one of the lists is marked `default`, so try a new name with `group()` before you add it.

A member is `{iso3: KEN}`, or `{entity: EuropeanUnion}` for a record without an ISO3 code. `from` is the first day of membership and `until` is the first day after it. `label` is the publisher's name, if it could mean another country. `scheduled: true` says that `until` was entered before the source had it. It needs `until`, and it is not compiled.

## Terms of a source

`reuse` is set by hand, after reading the terms. No code works it out from `licence`.

- `open`: any use, including commercial use, with credit at most.
- `restricted`: the source asks for permission for some use.
- `unstated`: the source gives no terms of reuse, or only a copyright line.

If in doubt, a list is not `open`. Prefer a source with open terms, provided that it gives the same members as the publisher on every date. The licence on a copy counts if the organization that made the copy holds the rights to it, as UNCTAD and UN DESA do for the lists of the UN, or if the list only records who is a member of an organization. Otherwise give the terms of the publisher, as for the regions read from Our World in Data.

The publisher of a list stays the same when the copy changes, and `via` names the copy. If the copy is wrong, correct the member or the date, and name the treaty, resolution or decision that shows it in `note`. Each source is also listed with its terms in `NOTICE.md`.

## A member joins or leaves

1. Find the day on an official page.
2. Add a line with `from`, or add `until` to the line of the member. A future date is allowed, with `scheduled: true` if the source still has the member. A member that returns gets a second line.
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

1. Read the terms of the source, and choose the source and its `reuse` as in [Terms of a source](#terms-of-a-source).
2. Add the file, with every field that applies. A list needs `reuse`, and it needs `published` or `history_from`, and `check_after`, unless it is `fixed`.
3. Add the publisher if it is new.
4. Add the organization to `WIKIDATA_ITEMS` in `hand_kept.py`, if its item in Wikidata holds every member.
5. Name the list in `src/resolvekit/NOTICE.md`, with its ID in backticks, in a section whose heading starts with its `reuse`. The compiler refuses a list that is missing there.
6. Compile.

`group()` then opens the group. For `resolve()` to find its name too, add it to `../groups.yaml`, with the type `geo.organization` for a body or `geo.region` for a list of countries, and rebuild the packs with `uv run python -m scripts.build.build_data`. This needs a key for the Data Commons API. [data-releases.md](../../../../../data-releases.md) has the steps.

## A new publisher

Add its `name` to `publishers.yaml`, with the `aliases` that a user may type for `source=`.

## A new automatic source

1. Write a parser in `scripts/data_maintenance/refresh_groups/`. It takes the files read, the records in the packs and today's date, and returns one `ListSnapshot` for each list. `undp.py` is a short example.
2. Set the fields that belong to the publisher, and the `licence` and `reuse` of the source. A field that the parser leaves out, such as `names` or `default`, stays as it is in the file.
3. Leave out the dates of members if the source has none. The refresh then dates each change with `published`, or with the day of reading if there is no `published`.
4. Raise `SourceError` if the source does not have what the parser expects. `read_columns` does this for tables.
5. Add a `Source` to `sources.py` and a test to `tests/builder/test_refresh_groups.py`.
6. Run the refresh with `--list` and the ID of the list.
