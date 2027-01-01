"""Base linker with common link resolution logic."""

from collections.abc import Callable, Collection, Mapping
from datetime import date
from typing import TYPE_CHECKING, NamedTuple

from resolvekit._core.linking.exact_code import lookup_exact_code
from resolvekit._core.linking.linker import LinkResult
from resolvekit._core.linking.record_links import drop_shared_codes
from resolvekit._core.linking.retired import RetiredRecords
from resolvekit._core.util.lookup_input import coerce_lookup_input

if TYPE_CHECKING:
    from resolvekit._core.model import EntityRecord
    from resolvekit._core.store import EntityStore


_SHOWN_IDS = 3


class NameLinkKey(NamedTuple):
    """Name lookup keys for a base pack whose normalizer may predate the current one.

    Attributes:
        current: Name normalized with the current query profile.
        legacy: Name normalized with the older deduplication normalizer.
        original: The display text as the caller supplied it.
        may_link: Tells whether the row may link to an entity that only the legacy key
            finds. None allows every entity.
    """

    current: str
    legacy: str
    original: str
    may_link: "Callable[[EntityRecord], bool] | None" = None


def _link_name(key: NameLinkKey, base_store: "EntityStore") -> list[str]:
    """Return base entity ids for a name with current and legacy keys.

    A display name equal (casefolded) to the original text wins first, since
    the current and legacy keys can point at different owners. Without such a
    match, current-key hits win, and legacy-key hits that ``may_link`` allows
    count only when the current key misses.
    """
    current_hits = base_store.lookup_name_exact(key.current)
    legacy_hits = base_store.lookup_name_exact(key.legacy)
    matches = list(dict.fromkeys([*current_hits, *legacy_hits]))
    if current_hits and len(matches) == 1:
        return matches
    original = key.original.casefold()
    entities = base_store.bulk_get_entities(matches)
    exact = [
        eid
        for eid in matches
        if (entity := entities.get(eid)) is not None
        and (
            entity.canonical_name.casefold() == original
            or any(name.value.casefold() == original for name in entity.names)
        )
    ]
    return (
        exact
        or list(current_hits)
        or [
            eid
            for eid in legacy_hits
            if key.may_link is None
            or ((found := entities.get(eid)) and key.may_link(found))
        ]
    )


def _replaced_owner(system: str, value: str, base_store: "EntityStore") -> list[str]:
    """Return the entity of *base_store* that replaced the one with a code."""
    entity_id = RetiredRecords([base_store]).replacement_for_code(system, value)
    if entity_id is None or not base_store.entity_types_by_id({entity_id}):
        return []
    return [entity_id]


def _holding_in(
    matches: list[str], period: tuple[str | None, str | None], store: "EntityStore"
) -> list[str]:
    """Return the entities that hold on some day of *period*, as ISO dates.

    The end of a period is the first day on which it no longer holds.
    """
    start, end = (None if day is None else date.fromisoformat(day) for day in period)
    if not matches or (start is None and end is None):
        return matches
    entities = store.bulk_get_entities(matches)
    return [
        entity_id
        for entity_id in matches
        if (entity := entities.get(entity_id)) is None
        or not (
            (start and entity.valid_until and entity.valid_until <= start)
            or (end and entity.valid_from and end <= entity.valid_from)
        )
    ]


def current_owners(
    system: str,
    value: str,
    store: "EntityStore",
    *,
    normalize: Callable[[str, str], str],
) -> tuple[str, list[str], list[str]]:
    """Return the normalized code, its owners, and those that now have another one."""
    replaced: list[str] = []

    def lookup(system: str, key: str) -> list[str]:
        owners = store.lookup_code(system, key)
        former = store.owners_with_new_code(system, key, owners) if owners else ()
        replaced.extend(eid for eid in owners if eid in former)
        return [eid for eid in owners if eid not in former]

    normalized, owners = lookup_exact_code(
        system, value, normalize=normalize, lookup=lookup
    )
    return normalized, owners, replaced


def _without_systems(
    entity_ids: list[str],
    systems: Mapping[str, Collection[str]],
    store: "EntityStore",
) -> list[str]:
    """Return the entities that have no code in any of *systems*.

    Each system maps to the entities that had the code of the row, which stay.
    """
    if not entity_ids or not systems:
        return entity_ids
    entities = store.bulk_get_entities(entity_ids)
    return [
        entity_id
        for entity_id in entity_ids
        if (entity := entities.get(entity_id)) is None
        or all(
            entity_id in systems.get(code.system, (entity_id,)) for code in entity.codes
        )
    ]


class BaseLinker:
    """Links an overlay row to an entity of the base, in any domain.

    - Tries link keys in order until one succeeds
    - Leaves out entities with another code in a system that an earlier key tried
    - Links by a code that the entity no longer has only if a later key confirms it
    - Returns linked on single match
    - Returns ambiguous on multiple matches
    - Returns not_found if no keys match
    """

    def resolve_link(
        self,
        overlay_row: dict,
        link_keys: list[str],
        base_store: "EntityStore",
        *,
        valid_systems: frozenset[str] | None = None,
        name_value_norm: str | tuple[str, ...] | NameLinkKey | None = None,
        normalize_code: Callable[[str, str], str] | None = None,
        period: tuple[str | None, str | None] = (None, None),
    ) -> LinkResult:
        """Attempt to link an overlay row to a base entity.

        Tries each key in link_keys order.  Returns as soon as one produces
        a definitive result (linked or ambiguous).

        Args:
            overlay_row: Lookup values keyed by code system.
            link_keys: Ordered list of keys to try.
            base_store: Store to search for matching entities.
            valid_systems: Pre-computed ``frozenset`` of accepted code systems
                (avoids a per-call ``SELECT DISTINCT``).  When ``None``,
                falls back to ``base_store.code_systems()``.
            name_value_norm: One or more normalized names for the key ``"name"``,
                or a ``NameLinkKey`` that tries the current key before the legacy
                key. Without a name, the key is skipped.
            normalize_code: Pack normalizer for raw input values. It can be
                omitted when the values are normalized strings.
            period: The first day on which the row holds, and the first on which it no
                longer does. A name does not link to an entity that holds on none of
                these days. A code does, because it names one record over time.

        Returns:
            LinkResult with status linked/not_found/ambiguous/invalid_key.
        """
        open_vocab: frozenset[str] = (
            valid_systems if valid_systems is not None else base_store.code_systems()
        )

        evaluated = False
        unknown: dict[str, str] = {}
        former: dict[str, list[str]] = {}
        ruled_out: tuple[str, ...] = ()
        reason = "No match for any link key"
        for key in link_keys:
            is_name_key = key == "name"

            # Read the value first. A key that this row lacks is skipped without error.
            lookup_value = name_value_norm if is_name_key else overlay_row.get(key)

            if lookup_value is None or (
                (is_name_key or isinstance(lookup_value, str)) and not lookup_value
            ):
                continue

            # A key with a value but no known code system is a configuration error.
            if not is_name_key and key not in open_vocab:
                return LinkResult.invalid_key(f"Unknown code system: {key}")

            if is_name_key:
                if isinstance(lookup_value, NameLinkKey):
                    matches = _link_name(lookup_value, base_store)
                    lookup_value = lookup_value.original
                else:
                    forms = (
                        (lookup_value,)
                        if isinstance(lookup_value, str)
                        else lookup_value
                    )
                    matches = list(
                        dict.fromkeys(
                            entity_id
                            for form in forms
                            for entity_id in base_store.lookup_name_exact(form)
                        )
                    )
                named = matches
                matches = _holding_in(named, period, base_store)
                if named and not matches:
                    reason += (
                        f". The name belongs to {_listed(named)}, whose dates do not "
                        "overlap with those of the row"
                    )
            else:
                if normalize_code is not None:
                    try:
                        lookup_value = coerce_lookup_input(lookup_value)
                    except TypeError:
                        return LinkResult.invalid_key(
                            f"Invalid link key {key!r}: expected a single string or number"
                        )
                    if lookup_value is None:
                        continue
                assert isinstance(lookup_value, str)
                normalized, matches, replaced = current_owners(
                    key,
                    lookup_value,
                    base_store,
                    normalize=normalize_code or _identity_code,
                )
                if not normalized:
                    continue
                if not matches and replaced:
                    ruled_out = tuple(dict.fromkeys((*ruled_out, *replaced)))
                    reason += (
                        f". {_listed(replaced)} had {key}={lookup_value!r} and has "
                        "another code now"
                    )
                elif not matches:
                    matches = _replaced_owner(key, normalized, base_store)
                if len(matches) > 1:
                    matches = drop_shared_codes(
                        key, matches, base_store.bulk_get_entities(matches)
                    )

            evaluated = True
            if not matches and not is_name_key:
                unknown[key] = str(lookup_value)
                former[key] = replaced
            # No entity has these codes, so one with another code is another record.
            found, matches = (
                matches,
                _without_systems(matches, former, base_store),
            )
            if found and not matches:
                ruled_out = tuple(dict.fromkeys((*ruled_out, *found)))
                codes = ", ".join(f"{name}={code!r}" for name, code in unknown.items())
                reason += f". {_listed(found)} matches {key} and has another code than {codes}"
            if len(matches) == 1:
                return LinkResult.linked(matches[0])
            elif len(matches) > 1:
                return LinkResult.ambiguous(
                    tuple(matches),
                    f"Multiple entities match {key}={lookup_value}",
                )

        if not evaluated and normalize_code is not None:
            return LinkResult.invalid_key("No usable link key")
        return LinkResult.not_found(reason, candidates=ruled_out)


def _listed(entity_ids: list[str]) -> str:
    more = len(entity_ids) - _SHOWN_IDS
    shown = ", ".join(entity_ids[:_SHOWN_IDS])
    return f"{shown} and {more} more" if more > 0 else shown


def _identity_code(_system: str, value: str) -> str:
    return value
