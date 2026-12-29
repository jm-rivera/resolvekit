"""Base linker with common link resolution logic."""

from collections.abc import Callable
from typing import TYPE_CHECKING, NamedTuple

from resolvekit.core.linking.exact_code import lookup_exact_code
from resolvekit.core.linking.linker import LinkResult
from resolvekit.core.linking.record_links import drop_shared_codes
from resolvekit.core.linking.retired import RetiredRecords
from resolvekit.core.util.lookup_input import coerce_lookup_input

if TYPE_CHECKING:
    from resolvekit.core.model import EntityRecord
    from resolvekit.core.store import EntityStore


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


class BaseLinker:
    """Base class for domain-specific linkers.

    Implements the common link resolution algorithm:
    - Tries link keys in order until one succeeds
    - Returns linked on single match
    - Returns ambiguous on multiple matches
    - Returns not_found if no keys match

    Subclasses only need to define KNOWN_CODE_SYSTEMS.
    The KNOWN_CODE_SYSTEMS frozenset is a *priority hint* for ordering and
    auto-detect paths.
    """

    KNOWN_CODE_SYSTEMS: frozenset[str] = frozenset()

    def resolve_link(
        self,
        overlay_row: dict,
        link_keys: list[str],
        base_store: "EntityStore",
        *,
        valid_systems: frozenset[str] | None = None,
        name_value_norm: str | tuple[str, ...] | NameLinkKey | None = None,
        normalize_code: Callable[[str, str], str] | None = None,
    ) -> LinkResult:
        """Attempt to link an overlay row to a base entity.

        Tries each key in link_keys order.  Returns as soon as one produces
        a definitive result (linked or ambiguous).

        Supply name forms separately for verified rows so that a real
        code system called ``__name__`` remains usable. Independent builders
        can still pass a normalized name as ``overlay_row["__name__"]``.

        Args:
            overlay_row: Lookup values keyed by code system. For ``"name"``,
                independent builders may store the normalized name under
                ``overlay_row["__name__"]`` as a string, a tuple of forms, or a
                ``NameLinkKey``.
            link_keys: Ordered list of keys to try.
            base_store: Store to search for matching entities.
            valid_systems: Pre-computed ``frozenset`` of accepted code systems
                (avoids a per-call ``SELECT DISTINCT``).  When ``None``,
                falls back to ``base_store.code_systems()``.
            name_value_norm: One or more normalized names, or a
                ``NameLinkKey`` that tries the current key before the legacy
                key. An empty tuple disables the legacy name fallback.
            normalize_code: Pack normalizer for raw input values. Independent
                builders can omit it when supplying normalized strings.

        Returns:
            LinkResult with status linked/not_found/ambiguous/invalid_key.
        """
        open_vocab: frozenset[str] = (
            valid_systems if valid_systems is not None else base_store.code_systems()
        )

        evaluated = False
        for key in link_keys:
            is_name_key = key == "name"

            # Read the value first. A key that this row lacks is skipped without error.
            if is_name_key:
                lookup_value = (
                    name_value_norm
                    if name_value_norm is not None
                    else overlay_row.get("__name__")
                )
            else:
                lookup_value = overlay_row.get(key)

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
                normalized, matches = lookup_exact_code(
                    key,
                    lookup_value,
                    normalize=normalize_code or _identity_code,
                    lookup=base_store.lookup_code,
                )
                if not normalized:
                    continue
                if not matches:
                    matches = _replaced_owner(key, normalized, base_store)
                if len(matches) > 1:
                    matches = drop_shared_codes(
                        key, matches, base_store.bulk_get_entities(matches)
                    )

            evaluated = True
            if len(matches) == 1:
                return LinkResult.linked(matches[0])
            elif len(matches) > 1:
                return LinkResult.ambiguous(
                    tuple(matches),
                    f"Multiple entities match {key}={lookup_value}",
                )

        if not evaluated and normalize_code is not None:
            return LinkResult.invalid_key("No usable link key")
        return LinkResult.not_found("No match for any link key")


def _identity_code(_system: str, value: str) -> str:
    return value
