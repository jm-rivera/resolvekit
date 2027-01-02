"""Build BYOD packs.

``build_byod_pack`` serves both ``Resolver.from_records``, which mints every row,
and ``Resolver.augment``, which builds an overlay linked to a base."""

from __future__ import annotations

import itertools
import os
import shutil
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, NamedTuple

from resolvekit._core.byod.cache import (
    BuildTally,
    byod_build_identity,
    cache_key_for_build,
    cached_pack_dir,
    commit_build,
    prepare_build_dir,
    read_cached_tally,
    write_cache_manifest,
)
from resolvekit._core.byod.intake import (
    ByodRecord,
    Period,
    RecordSchema,
    normalize_records,
)
from resolvekit._core.datapack import (
    ByodOverlayMetadata,
    DataPackLoader,
    LoadedDataPack,
)
from resolvekit._core.errors import RecordProblem, RecordsError
from resolvekit._core.linking.base_linker import NameLinkKey, current_owners
from resolvekit._core.linking.exact_code import code_spellings
from resolvekit._core.overlay_loader import OverlayLoader, is_legacy_byod
from resolvekit._core.registry import (
    builtin_record_rules,
    record_rules_for,
)
from resolvekit._core.util.normalization import NormalizationError, TextNormalizer
from resolvekit._shared.build.base_builder import BaseDataPackBuilder, looked_up_codes

if TYPE_CHECKING:
    from resolvekit._core.datapack import PackContent
    from resolvekit._core.model.entity import EntityRecord
    from resolvekit._core.registry import RecordRules
    from resolvekit._core.store.interface import EntityStore
    from resolvekit._shared.build.base_builder import ByodWriteMode


class _EntityRow(NamedTuple):
    """A row of ``augment()`` and what it gives its entity.

    Attributes:
        row: Position of the row.
        record: The row.
        forms: The normalized forms of its name.
        aliases: The normalized aliases of the row.
        looked_up: The codes of the row that stand in for output codes.
        named: The row gives a name, and not only an alias or a code.
    """

    row: int
    record: ByodRecord
    forms: tuple[str, ...]
    aliases: frozenset[str]
    looked_up: dict[str, str]
    named: bool


# The message about one row names this many of the values that it would lose, or of
# the entities that it matches.
_LISTED_VALUES = 3


def _lost_values(
    rows: Sequence[_EntityRow],
    id_column: str | None,
    *,
    normalize: Callable[[str, str], str],
) -> Iterator[RecordProblem]:
    """Report the rows of one new entity with values that would not be stored.

    An entity has the name of its first row, the aliases of all, the dates of the first
    row with dates, and one value for each code system and attribute. A looked-up code
    counts only in a system for which no row gives an output code.
    """
    first = rows[0]
    stored = set(first.forms).union(*(row.aliases for row in rows))
    given = set().union(*(row.record.codes for row in rows))
    dated = next(((p, row.row) for row in rows if (p := row.record.period)), None)
    conflicts = _conflicts(
        [
            (
                row.row,
                row.record.codes
                | {
                    system: value
                    for system, value in row.looked_up.items()
                    if system not in given
                },
                row.record.attrs,
            )
            for row in rows
        ],
        normalize=normalize,
    )
    for row, conflicting in zip(rows, conflicts, strict=True):
        lost = []
        if row.named and row.forms and stored.isdisjoint(row.forms):
            lost.append(
                f"the name {row.record.canonical_name!r} (record {first.row} has "
                f"{first.record.canonical_name!r}, so put it in an alias column)"
            )
        period = row.record.period
        if period and dated and period != dated[0]:
            lost.append(
                f"the dates {_period_text(period)!r} (record {dated[1]} has "
                f"{_period_text(dated[0])!r})"
            )
        lost += conflicting
        if lost:
            yield RecordProblem(
                row.row,
                id_column,
                "repeated_id",
                f"the ID {row.record.entity_id_seed!r} is repeated, and these values "
                f"would be lost: {_listed(lost)}",
                same_as=first.row,
            )


def _conflicting_links(
    entity_id: str,
    rows: Sequence[tuple[int, ByodRecord]],
    *,
    normalize: Callable[[str, str], str],
) -> Iterator[RecordProblem]:
    """Report the rows linked to one loaded entity that disagree about a value."""
    conflicts = _conflicts(
        [(row, record.codes, record.attrs) for row, record in rows],
        normalize=normalize,
    )
    for (row, _), conflicting in zip(rows, conflicts, strict=True):
        if conflicting:
            yield RecordProblem(
                row,
                None,
                "conflicting_values",
                f"several records link to {entity_id!r}, and these values would be "
                f"lost: {_listed(conflicting)}",
                same_as=rows[0][0],
            )


def _conflicts(
    rows: Sequence[tuple[int, Mapping[str, str], Mapping[str, Any]]],
    *,
    normalize: Callable[[str, str], str],
) -> list[list[str]]:
    """Describe the codes and attributes of each row that differ from an earlier row."""
    kept: dict[tuple[str, str], tuple[object, object, int]] = {}
    described = []
    for position, codes, attrs in rows:
        values: list[tuple[str, str, object, object]] = [
            ("code", system, value, normalize(system, value))
            for system, value in codes.items()
        ]
        values += [
            # True equals 1, and is stored as another value.
            ("attribute", name, value, (isinstance(value, bool), value))
            for name, value in attrs.items()
        ]
        lost = []
        for role, name, value, key in values:
            held, shown, holder = kept.setdefault((role, name), (key, value, position))
            if held != key:
                lost.append(
                    f"the {name!r} {role} {value!r} (record {holder} has {shown!r})"
                )
        described.append(lost)
    return described


class _GivenCode(NamedTuple):
    """A code that a row of ``augment()`` gives its entity."""

    row: int
    entity_id: str
    system: str
    value: str
    creates: bool


def _given_codes(
    created: Mapping[str, Sequence[_EntityRow]],
    updated: Mapping[str, Sequence[tuple[int, ByodRecord]]],
) -> Iterator[_GivenCode]:
    """Yield the codes that are stored, as ``_lost_values`` describes them."""
    for entity_id, rows in created.items():
        given = set().union(*(row.record.codes for row in rows))
        for row in rows:
            for system, value in (row.looked_up | row.record.codes).items():
                if system in row.record.codes or system not in given:
                    yield _GivenCode(row.row, entity_id, system, value, True)
    for entity_id, linked in updated.items():
        for position, record in linked:
            for system, value in record.codes.items():
                yield _GivenCode(position, entity_id, system, value, False)


def _shared_codes(
    codes: Iterable[_GivenCode],
    *,
    store: EntityStore,
    normalize: Callable[[str, str], str],
) -> Iterator[tuple[int, str]]:
    """Describe the codes that a row gives its entity and another one has or had."""
    shown: dict[tuple[str, str], str] = {}
    holders: dict[tuple[str, str], dict[str, _GivenCode]] = {}
    for code in codes:
        normalized = normalize(code.system, code.value)
        key = (code.system, code_spellings(code.system, normalized)[0])
        shown[code.entity_id, code.system] = key[1]
        holders.setdefault(key, {}).setdefault(code.entity_id, code)

    for (system, key), given in holders.items():
        loaded: dict[str, None] = {}
        former: dict[str, None] = {}
        for spelling in code_spellings(system, key):
            _, owners, replaced = current_owners(
                system, spelling, store, normalize=lambda _system, value: value
            )
            loaded |= dict.fromkeys(owners)
            former |= dict.fromkeys(replaced)
        # A row can give a loaded entity another code in the same call.
        kept = [eid for eid in loaded if shown.get((eid, system), key) == key]
        holders_now = list(dict.fromkeys([*kept, *given]))
        for entity_id, code in given.items():
            if entity_id in loaded:
                continue
            asked = f"record {code.row} ({system}={code.value!r})"
            if len(holders_now) > 1:
                # Enough for the message. Thousands of rows can give one code.
                others = [
                    eid for eid in holders_now[: _LISTED_VALUES + 1] if eid != entity_id
                ][:_LISTED_VALUES]
                listed = _listed(others, total=len(holders_now) - 1)
                yield (
                    code.row,
                    f"{asked}: {entity_id} gets a code that {listed} also has, "
                    "which makes the code ambiguous",
                )
            elif code.creates and former:
                yield (
                    code.row,
                    f"{asked}: {entity_id} is a new entity, and {_listed(list(former))} "
                    "had its code before",
                )


def _unlike_record(
    record: ByodRecord,
    entity: EntityRecord,
    *,
    namespace: str,
    name_forms: Callable[[str], Iterable[str]],
) -> str | None:
    """Say how a row differs from the entity that its code links it to.

    Only an ID of *namespace* is comparable. A table can have its own ID for a country
    beside the name that it gives the country.
    """
    name, seed = record.canonical_name, record.entity_id_seed
    if name is None or seed is None or not entity.entity_id.startswith(f"{namespace}/"):
        return None
    known = {entity.canonical_name, *(name.value for name in entity.names)}
    known_forms = {form for value in known for form in name_forms(value)}
    if entity.entity_id in (seed, f"{namespace}/{seed}") or any(
        known_forms.intersection(name_forms(value)) for value in (name, *record.aliases)
    ):
        return None
    return (
        f"links to {entity.entity_id} ({entity.canonical_name}) by its code, and has "
        f"the ID {seed!r} and the name {name!r}"
    )


def _period_text(period: Period) -> str:
    start, end = period
    return " ".join(
        text for text in (start and f"from {start}", end and f"until {end}") if text
    )


def _asked(record: ByodRecord, link_on: Sequence[str]) -> str:
    """Return the values of a row that ``augment()`` looks up, in brackets."""
    codes = {**record.codes, **(record.lookup_codes or {})}
    values = {
        key: record.canonical_name if key == "name" else codes.get(key)
        for key in link_on
    }
    shown = ", ".join(f"{key}={value!r}" for key, value in values.items() if value)
    return f" ({shown})" if shown else ""


def _listed(values: Sequence[str], *, total: int | None = None) -> str:
    """Return the first values. *total* counts them if *values* is only a part."""
    listed = ", ".join(values[:_LISTED_VALUES])
    if (left := (total or len(values)) - _LISTED_VALUES) > 0:
        listed += f" and {left} more"
    return listed


class _IdInUseError(ValueError):
    """A record that creates an entity has the ID of a visible one."""


class ByodBuildOutcome(NamedTuple):
    """Result of a ``build_byod_pack`` call.

    Attributes:
        pack_dir: Path to the finished pack directory.
        private: Whether the directory belongs to the caller, who removes it. A cached
            build may be shared.
        linked: Rows linked to an existing base entity.
        minted: Rows minted as new entities.
        skipped: Unlinked rows silently dropped (``on_miss="skip"``).
        ambiguous: Rows with >1 base match (always skipped).
        errors: One message for each skipped and ambiguous row, for each code of a
            row that another entity has or had, and for each row in ``unlike``.
        unused_dates: Linked rows with dates, which the entity does not take.
        left_out: The messages of rows that ``on_miss`` does not ask to leave out.
        shared_codes: The messages of codes that another entity has or had.
        unlike: The messages of rows that link by a code to an entity with another ID
            and another name.
        numbered: Whether the position of a row gave its entity the ID.
    """

    pack_dir: Path
    private: bool
    linked: int
    minted: int
    skipped: int
    ambiguous: int
    errors: list[str]
    unused_dates: int
    left_out: list[str]
    shared_codes: list[str]
    unlike: list[str]
    verified_pack: LoadedDataPack | None = None
    numbered: bool = False


def build_byod_pack(
    *,
    records: list[dict[str, Any]],
    schema: RecordSchema,
    domain: str,
    namespace: str,
    pack_type: str,
    link_on: list[str] | None = None,
    on_miss: Literal["mint", "skip", "error"] = "skip",
    cache: bool = True,
    base_packs: Sequence[LoadedDataPack] = (),
    parents: Sequence[LoadedDataPack] | None = None,
    borrowed_store: EntityStore | None = None,
    byod_missing_declared_id: bool = False,
    parents_verified: bool = False,
) -> ByodBuildOutcome:
    """Build a BYOD DataPack directory from normalised records.

    Called by both ``Resolver.from_records`` (``pack_type="base"``,
    all rows mint) and ``Resolver.augment``
    (``pack_type="overlay"``, ``borrowed_store`` given).

    Args:
        records: Raw row dicts from ``read_records``.
        schema: Resolved ``RecordSchema`` for the row set.
        domain: Domain string. Its pack declares how records are stored.
        namespace: Entity-ID prefix (e.g. ``"my_cities"``).
        pack_type: ``"base"`` or ``"overlay"``.
        link_on: Ordered list of systems to try for linking.  ``None`` or
            ``[]`` means pure-mint (all rows become new entities).
        on_miss: What to do with a row that does not link: ``"mint"``, ``"skip"``
            or ``"error"``.
        cache: Whether to cache the built pack.  ``False`` builds to a fresh
            temp dir kept for the resolver's lifetime, and so does a pack from
            outside that declares record rules.
        base_packs: Already loaded base artifact snapshots, in lookup order.
        parents: Prior overlay artifacts in visible composition order.
        borrowed_store: Live read-only catalogue used by public augmentation.
        byod_missing_declared_id: Whether an explicit ID was missing during standalone intake.
        parents_verified: The staged loader has already validated the parent prefix.

    Returns:
        A ``ByodBuildOutcome`` with the pack directory and tally counters.
    """
    resolved_link_on: list[str] = list(link_on) if link_on else []

    key_options: dict[str, Any] = {
        "link_on": resolved_link_on,
        "on_miss": on_miss,
        "pack_type": pack_type,
    }

    declared_outputs = schema.output_names(records)
    # A column without values leaves the normalized records unchanged.
    key_options["declared_outputs"] = declared_outputs
    if byod_missing_declared_id:
        key_options["byod_missing_declared_id"] = True
    rules = record_rules_for(domain)
    # Nothing in the key identifies the rules of a pack from outside.
    cache = cache and rules is builtin_record_rules(domain)

    base_packs = tuple(base_packs)
    mode: ByodWriteMode = "verified" if borrowed_store is not None else "standalone"
    parents = tuple(parents) if parents is not None else ()
    for pack in parents:
        if is_legacy_byod(pack.metadata):
            raise ValueError(
                f"Unverified legacy BYOD overlay {pack.module_id!r}. "
                "Rebuild it from its original rows and verified parents before augmenting."
            )
    if mode == "verified":
        key_options["verified_overlay"] = True
        key_options["parents"] = [
            pack.content.model_dump(mode="json") for pack in parents
        ]
    inputs = (*base_packs, *parents)
    for pack in inputs:
        pack.assert_unchanged()

    def validate_output(
        path: Path, staged_content: PackContent | None = None
    ) -> LoadedDataPack | None:
        pack = None
        if mode == "verified":
            pack = DataPackLoader().load(path)
            if pack.metadata.byod is None:
                raise ValueError(f"Missing verified BYOD metadata at {path}")
            if staged_content is None or pack.content != staged_content:
                OverlayLoader().validate_stack(
                    {base.module_id: base for base in base_packs},
                    [pack] if parents_verified else [*parents, pack],
                    _verified_prefix=parents if parents_verified else (),
                )
        for source in inputs:
            source.assert_unchanged()
        return pack

    normalized = normalize_records(records, schema, all_new=not resolved_link_on)
    identity = byod_build_identity(
        records=normalized,
        domain=domain,
        namespace=namespace,
        pack_type=pack_type,
        options=key_options,
        base_identity=[pack.content for pack in base_packs],
    )
    key = cache_key_for_build(identity)

    if cache:
        hit_dir = cached_pack_dir(key)
        # Path.exists() raises for a folder that this user may not enter.
        if os.path.exists(hit_dir):
            verified_pack = validate_output(hit_dir)
            tally = read_cached_tally(hit_dir, key, len(records))
            if tally is not None:
                if verified_pack is not None:
                    verified_pack.assert_unchanged()
                return ByodBuildOutcome(
                    hit_dir, False, *_report_fields(tally), verified_pack
                )

    build_dir, final_dir = prepare_build_dir(key, cache=cache)

    try:
        tally = _run_build(
            records=normalized,
            rows=records,
            schema=schema,
            domain=domain,
            rules=rules,
            namespace=namespace,
            pack_type=pack_type,
            mode=mode,
            base_packs=base_packs,
            resolved_link_on=resolved_link_on,
            on_miss=on_miss,
            build_dir=build_dir,
            identity=identity,
            parents=parents,
            borrowed_store=borrowed_store,
            byod_missing_declared_id=byod_missing_declared_id,
            declared_outputs=declared_outputs,
        )
        verified_pack = validate_output(build_dir)
        if final_dir is None:
            return ByodBuildOutcome(
                build_dir, True, *_report_fields(tally), verified_pack
            )

        write_cache_manifest(build_dir, key, tally)
        staged_content = verified_pack.content if verified_pack is not None else None
        for pack in inputs:
            pack.assert_unchanged()
        commit_build(build_dir, final_dir)
        verified_pack = validate_output(final_dir, staged_content)
        winner = read_cached_tally(final_dir, key, len(records))
        if winner is None:
            raise ValueError(f"Published BYOD cache entry is missing: {final_dir}")
        if verified_pack is not None:
            verified_pack.assert_unchanged()
        return ByodBuildOutcome(
            final_dir, False, *_report_fields(winner), verified_pack
        )
    except BaseException:
        shutil.rmtree(build_dir, ignore_errors=True)
        raise
    finally:
        if final_dir is not None:
            shutil.rmtree(build_dir, ignore_errors=True)


def _report_fields(
    tally: BuildTally,
) -> tuple[int, int, int, int, list[str], int, list[str], list[str], list[str]]:
    return (
        tally.linked,
        tally.minted,
        tally.skipped,
        tally.ambiguous,
        tally.errors,
        tally.unused_dates,
        tally.left_out,
        tally.shared_codes,
        tally.unlike,
    )


def _run_build(
    *,
    records: list[ByodRecord],
    rows: Sequence[dict[str, Any]],
    schema: RecordSchema,
    domain: str,
    rules: RecordRules,
    namespace: str,
    pack_type: str,
    mode: ByodWriteMode,
    base_packs: Sequence[LoadedDataPack],
    resolved_link_on: list[str],
    on_miss: Literal["mint", "skip", "error"],
    build_dir: Path,
    identity: str,
    parents: Sequence[LoadedDataPack],
    borrowed_store: EntityStore | None,
    byod_missing_declared_id: bool,
    declared_outputs: tuple[str, ...],
) -> BuildTally:
    """Execute the build inside *build_dir* and return tallies."""
    verified = mode == "verified"
    normalizer = rules.normalizer
    with BaseDataPackBuilder(output_dir=build_dir) as builder:
        builder.configure_byod(mode, normalizer=normalizer)
        valid_systems = (
            borrowed_store.code_systems() if borrowed_store is not None else None
        )

        builder.create_database()

        linked = 0
        minted = 0
        skipped = 0
        ambiguous = 0
        unused_dates = 0
        errors: list[tuple[int, str]] = []
        shared_codes: list[tuple[int, str]] = []
        unlike: list[tuple[int, str]] = []
        left_out: list[str] = []
        problems: list[RecordProblem] = []
        created: dict[str, list[_EntityRow]] = {}
        updated: dict[str, list[tuple[int, ByodRecord]]] = {}

        reserved_seeds = {
            seed for record in records if (seed := record.entity_id_seed) is not None
        }
        counter = itertools.count()
        scope = f"{identity[:24]}-" if verified else ""

        def allocate_id(seed: str | None) -> str:
            if seed is not None:
                entity_id = f"{namespace}/{seed}"
                if (
                    borrowed_store is not None
                    and borrowed_store.get_entity(entity_id) is not None
                ):
                    raise _IdInUseError(f"Cannot mint existing entity {entity_id!r}")
                return entity_id
            for index in counter:
                generated = f"{scope}{index}"
                entity_id = f"{namespace}/{generated}"
                if generated in reserved_seeds:
                    continue
                if (
                    borrowed_store is None
                    or borrowed_store.get_entity(entity_id) is None
                ):
                    return entity_id
            raise RuntimeError("Entity ID allocator exhausted")

        query_normalizer = (
            TextNormalizer(rules.name_profile) if rules.name_profile else None
        )

        def name_forms(name: str) -> tuple[str, ...]:
            stored = normalizer.normalize_name(name)
            if query_normalizer is not None:
                try:
                    return tuple(
                        dict.fromkeys(
                            filter(None, (query_normalizer.normalize(name), stored))
                        )
                    )
                except NormalizationError:
                    pass
            return (stored,) if stored else ()

        for row_index, record in enumerate(records):
            canonical_name = record.canonical_name
            if verified and canonical_name is None and len(record.aliases) == 1:
                canonical_name = record.aliases[0]
            forms = name_forms(canonical_name) if canonical_name is not None else ()
            # Older packs store names under the build normalizer's key, so
            # a name link tries the current key before that legacy key.
            name_value_norm: tuple[str, ...] | NameLinkKey = forms
            if canonical_name is not None and len(forms) == 2:
                name_value_norm = NameLinkKey(
                    current=forms[0],
                    legacy=forms[1],
                    original=canonical_name,
                    may_link=partial(rules.may_link, canonical_name)
                    if rules.may_link is not None
                    else None,
                )
            names: list[dict[str, Any]] = [
                {
                    "name_kind": "alias",
                    "value": alias,
                    "value_norm": alias_forms[0],
                    "is_preferred": False,
                }
                for alias in record.aliases
                if (alias_forms := name_forms(alias))
            ]

            # A row's name stands in for a name only on a minted entity. A linked
            # row keeps the base entity's name, type and dates.
            valid_from, valid_until = record.period or (None, None)
            try:
                result = builder.link_and_add(
                    codes=record.codes,
                    valid_from=valid_from,
                    valid_until=valid_until,
                    names=names or None,
                    attrs=record.attrs or None,
                    link_keys=resolved_link_on,
                    name_value_norm=name_value_norm,
                    valid_systems=valid_systems,
                    # A miss is reported below, with every other one.
                    on_miss="skip" if on_miss == "error" else on_miss,
                    mint_entity_id=partial(allocate_id, record.entity_id_seed),
                    mint_canonical_name=canonical_name,
                    mint_canonical_name_norm=forms[0] if forms else None,
                    mint_entity_type=record.entity_type or domain,
                    borrowed_store=borrowed_store,
                    lookup_codes=record.lookup_codes if verified else None,
                )
            except _IdInUseError as exc:
                problems.append(RecordProblem(row_index, None, "id_in_use", str(exc)))
                continue
            except ValueError as exc:
                if not verified:
                    raise
                raise ValueError(f"record {row_index}: {exc}") from exc

            if result.action == "link":
                linked += 1
                assert result.entity_id is not None
                updated.setdefault(result.entity_id, []).append((row_index, record))
                unused_dates += record.period is not None
                if (
                    borrowed_store is not None
                    and schema.gives_name(rows[row_index])
                    and (entity := borrowed_store.get_entity(result.entity_id))
                    and (
                        difference := _unlike_record(
                            record, entity, namespace=namespace, name_forms=name_forms
                        )
                    )
                ):
                    asked = _asked(record, resolved_link_on)
                    unlike.append(
                        (row_index, f"record {row_index}{asked} {difference}")
                    )
            elif result.action == "mint":
                minted += 1
                assert result.entity_id is not None
                if pack_type == "overlay":
                    created.setdefault(result.entity_id, []).append(
                        _EntityRow(
                            row_index,
                            record,
                            forms,
                            frozenset(name["value_norm"] for name in names),
                            looked_up_codes(
                                record.codes,
                                record.lookup_codes if verified else None,
                                normalize=normalizer.normalize_code,
                            ),
                            schema.gives_name(rows[row_index]),
                        )
                    )
            elif on_miss == "error":
                assert result.status != "linked"
                problems.append(
                    RecordProblem(
                        row_index,
                        None,
                        result.status,
                        f"no single entity to link to ({result.status})"
                        f"{_asked(record, resolved_link_on)}: {result.message}",
                    )
                )
            elif result.status == "ambiguous":
                ambiguous += 1
                message = (
                    f"record {row_index}{_asked(record, resolved_link_on)}: "
                    f"Multiple entities match: {_listed(result.candidates)}"
                )
                errors.append((row_index, message))
                left_out.append(message)
            else:
                skipped += 1
                message = (
                    f"record {row_index}{_asked(record, resolved_link_on)}: "
                    f"{result.message}"
                )
                errors.append((row_index, message))
                if on_miss == "mint" or result.candidates:
                    left_out.append(message)

        for creating in created.values():
            problems += _lost_values(
                creating, schema.id, normalize=normalizer.normalize_code
            )
        for entity_id, linking in updated.items():
            problems += _conflicting_links(
                entity_id, linking, normalize=normalizer.normalize_code
            )
        if problems:
            raise RecordsError(sorted(problems, key=lambda problem: problem.row))
        if borrowed_store is not None:
            shared_codes = sorted(
                _shared_codes(
                    _given_codes(created, updated),
                    store=borrowed_store,
                    normalize=normalizer.normalize_code,
                )
            )
        builder.finalize()

        if pack_type == "overlay":
            byod = ByodOverlayMetadata(
                version=1,
                base=tuple(pack.content for pack in base_packs),
                parents=tuple(pack.content for pack in parents),
                created_ids=tuple(created),
            )
            builder.build_overlay_metadata(
                datapack_id=f"{namespace}-byod-{identity[:24]}",
                source_datasets=[namespace],
                domain_pack_id=domain,
                # An overlay must declare the feature schema of its base.
                feature_schema_version=base_packs[0].metadata.feature_schema_version,
                link_keys=resolved_link_on,
                base_module_ids=[pack.module_id for pack in base_packs],
                allow_new_entities=True,
                byod=byod,
                declared_outputs=declared_outputs,
            )
        else:
            datapack_id = f"{namespace}-byod"
            builder.build_metadata(
                datapack_id=datapack_id,
                source_datasets=[namespace],
                domain_pack_id=domain,
                feature_schema_version=rules.feature_schema_version,
                module_id=namespace,
                byod_missing_declared_id=byod_missing_declared_id,
                declared_outputs=declared_outputs,
            )

    return BuildTally(
        linked=linked,
        minted=minted,
        skipped=skipped,
        ambiguous=ambiguous,
        errors=[message for _, message in sorted([*errors, *shared_codes, *unlike])],
        unused_dates=unused_dates,
        left_out=left_out,
        shared_codes=[message for _, message in shared_codes],
        unlike=[message for _, message in unlike],
    )
