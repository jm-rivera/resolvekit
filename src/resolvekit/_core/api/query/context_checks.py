"""Checks of the types, attributes, parents and country that a call names."""

import sqlite3
import time
import weakref
from collections import defaultdict
from collections.abc import Collection, Iterable
from contextlib import suppress
from functools import cached_property
from typing import TYPE_CHECKING

from resolvekit._core.api.query.match_policy import warn_caller, warn_unknown_types
from resolvekit._core.engine import MultiPackRunner
from resolvekit._core.linking.containment import COUNTRY_TYPE, countries_with_code
from resolvekit._core.model import ResolutionContext
from resolvekit._core.util.normalization import NormalizationError

if TYPE_CHECKING:
    from resolvekit._core.api.resolver import Resolver
    from resolvekit._core.groups import PublishedList

# A column can hold a different parent in each row.
_MAX_LIMITED_LISTS = 256
# Relations whose target ``parent_ids`` can name.
_PARENT_RELATIONS = ("contained_in", "member_of", "part_of", "subsidiary_of")


class ContextChecks:
    """Warns about what a call names and the loaded data does not have.

    It keeps what it found, so that repeated calls do not read the store. A
    resolver has one, for as long as it lives.
    """

    def __init__(self, resolver: "Resolver") -> None:
        self._resolver_ref = weakref.ref(resolver)
        self._runner = resolver._runner
        self._found_parents: set[str] = set()
        #: Country codes that are known to be loaded.
        self.found_countries: set[str] = set()
        # What _limited_lists_of found for the last parents.
        self._limited_lists: dict[str, tuple[PublishedList, ...]] = {}

    @property
    def _resolver(self) -> "Resolver":
        # The resolver keeps this object, so a strong reference would be a cycle.
        resolver = self._resolver_ref()
        assert resolver is not None, "only the resolver itself uses this object"
        return resolver

    def warn(
        self,
        context: ResolutionContext | None,
        text: str,
        *,
        deadline: float | None = None,
    ) -> bool:
        """Give the warnings of a call that has one context.

        ``bulk()`` has a context for each row, so it calls ``warn_unmatchable()``
        and ``warn_parent_terms()`` itself. The arguments, the result and the errors
        are those of ``warn_unmatchable()``.
        """
        checked = self.warn_unmatchable(context, text, deadline=deadline)
        if checked and context is not None and context.parent_ids:
            self.warn_parent_terms(context.parent_ids)
        return checked

    def warn_unmatchable(
        self,
        context: ResolutionContext | None,
        text: str,
        *,
        deadline: float | None = None,
        checked: set[tuple[str, str]] | None = None,
    ) -> bool:
        """Warn about types, attributes, parents and a country that nothing loaded has.

        Does nothing when *text* is answered without a lookup, because the check
        reads the store.

        Args:
            context: The context of a row.
            text: The text of the row.
            deadline: When to stop.
            checked: The types, attributes and parents that the call has checked. The
                check leaves them out, and adds the new ones.

        Returns:
            Whether the check is done, so that a context needs it only once.

        Raises:
            GroupCoverageError: If a parent is a group whose list does not go back to
                ``as_of``. The pipeline would report this error, and the two below, as
                an internal error.
            AmbiguousGroupError: If a parent is a name that several groups have.
            ValueError: If a ``member_of`` link in the user's data has a bad date.
        """
        if context is None or not (
            context.entity_types
            or context.attributes
            or context.parent_ids
            or context.country
        ):
            return True
        if self.answers_without_data(text, deadline):
            return False
        checked = set() if checked is None else checked
        kinds = context.entity_types and {
            kind
            for kind in context.entity_types
            if ("entity_types", kind) not in checked
        }
        if kinds and (known := self.known_types()) is not None:
            self.warn_unknown(
                self._unmatchable_types(frozenset(kinds), known),
                "entity_types",
                allow_prefix=False,
            )
            checked.update(
                ("entity_types", kind) for kind in context.entity_types or ()
            )
        names = {
            name for name in context.attributes if ("attributes", name) not in checked
        }
        if names:
            # The pipeline reports a failing store.
            with suppress(sqlite3.Error):
                for name in sorted(names - self._runner.available_attributes):
                    warn_caller(
                        f"attributes: no loaded record has the attribute {name!r}"
                    )
            checked.update(("attributes", name) for name in names)
        if not self._resolver._loaded_modules:
            return True
        if context.parent_ids and context.as_of is not None:
            # The pipeline reports a failing store.
            with suppress(sqlite3.Error):
                self._resolver._group_finder.check_parents(
                    context.parent_ids, context.as_of
                )
        for parent in context.parent_ids or ():
            if parent in self._found_parents or ("parent_ids", parent) in checked:
                continue
            if deadline is not None and time.monotonic() >= deadline:
                break
            try:
                if isinstance(
                    self._runner, MultiPackRunner
                ) and self._runner._accepts_parent(parent):
                    if context.as_of is None:
                        self._resolver._group_finder.check_parents((parent,), None)
                    self._found_parents.add(parent)
                    continue
                # A parent can be a link target that only another module describes.
                found = self._runner.get_entity(parent) is not None or any(
                    self._runner.get_reverse_relations(
                        entity_id=parent, relation_type=relation
                    )
                    for relation in _PARENT_RELATIONS
                )
            except sqlite3.Error:
                # Unknown. The pipeline reports the failing store.
                continue
            if found:
                self._found_parents.add(parent)
            else:
                warn_caller(f"parent_ids: no loaded module has the entity {parent!r}")
                checked.add(("parent_ids", parent))
        country = context.country
        if (
            country
            and ("country", country) not in checked
            and not self._has_country(country, deadline)
        ):
            warn_caller(
                f"country: no loaded module has a country with the code {country!r}"
            )
            checked.add(("country", country))
        return True

    def _has_country(self, code: str, deadline: float | None) -> bool:
        """Whether a loaded country has the *code*, or the check cannot tell."""
        if code in self.found_countries:
            return True
        if deadline is not None and time.monotonic() >= deadline:
            return True
        try:
            packs = self._country_packs
            found = not packs or any(
                countries_with_code(code, self._runner.store_for_domain(pack))
                for pack in packs
            )
        except sqlite3.Error:
            # Unknown. The pipeline reports the failing store.
            return True
        if found:
            self.found_countries.add(code)
        return found

    def warn_parent_terms(self, parents: Iterable[str]) -> None:
        """Warn once about the lists of the parents of one call that are not open."""
        lists = [
            published
            for parent in parents
            for published in self._limited_lists_of(parent)
        ]
        if lists:
            from resolvekit._core.api.groups import warn_terms

            warn_terms(lists)

    def _limited_lists_of(self, parent: str) -> "tuple[PublishedList, ...]":
        """Return the lists that a parent stands for and that are not open."""
        lists = self._limited_lists.get(parent)
        if lists is None:
            lists = ()
            try:
                if isinstance(
                    self._runner, MultiPackRunner
                ) and self._runner._accepts_parent(parent):
                    lists = self._resolver._group_finder.limited_lists(parent)
            except sqlite3.Error:
                return ()  # Unknown. The pipeline reports the failing store.
            except ValueError:
                pass  # A name of several groups, which stands for none of them.
            if len(self._limited_lists) >= _MAX_LIMITED_LISTS:
                self._limited_lists.clear()
            self._limited_lists[parent] = lists
        return lists

    def answers_without_data(self, text: str, deadline: float | None) -> bool:
        """Whether the budget is spent, or no pack has anything left to look up."""
        if not text.strip() or (deadline is not None and time.monotonic() >= deadline):
            return True
        text = text[: self._resolver._max_query_length]
        for pack_id in self._runner.available_packs:
            with suppress(NormalizationError):
                if self._resolver._query_preparer.normalize(text, pack_id).normalized:
                    return False
        return True

    def _unmatchable_types(
        self, requested: frozenset[str], known: frozenset[str]
    ) -> frozenset[str]:
        """Return the requested types that no loaded type satisfies."""
        unknown = requested - known
        if not unknown:
            return unknown
        widenings = [
            widen
            for pack_id in self._resolver._loaded_modules
            if (widen := self._resolver._parse_policy_for(pack_id).compatible_types)
        ]
        return frozenset(
            kind
            for kind in unknown
            if not any(widen(kind) & known for widen in widenings)
        )

    @cached_property
    def _catalogue_modules_by_type(self) -> dict[str, list[str]]:
        """Map each entity type in the catalogue to the modules that hold it."""
        from resolvekit._core.api.modules import modules as _list_modules

        holders: defaultdict[str, list[str]] = defaultdict(list)
        for module in _list_modules():
            for kind in module.entity_types:
                holders[kind].append(module.module_id)
        return holders

    @cached_property
    def _country_packs(self) -> frozenset[str]:
        """The loaded domains that hold countries."""
        # One name is enough. Listing the countries would read every record.
        kinds = frozenset({COUNTRY_TYPE})
        return frozenset(
            pack
            for pack in self._runner.available_packs
            if any(
                True
                for _ in self._runner.store_for_domain(pack).iter_names(
                    entity_type_prefixes=kinds
                )
            )
        )

    def warn_unknown(
        self,
        kinds: Collection[str],
        argument: str,
        *,
        allow_prefix: bool = True,
        of_domains: bool = True,
    ) -> None:
        """Warn about the types in *argument* that no loaded module has.

        A prefix stands for its subtypes if *allow_prefix* is true. If *of_domains* is
        true, the name of a domain also stands for the types that it has in any pack.
        """
        if of_domains and isinstance(self._runner, MultiPackRunner):
            kinds = frozenset(kinds) - self._runner.domain_names(kinds)
        if kinds and (known := self.known_types()) is not None:
            warn_unknown_types(
                kinds,
                available=known,
                argument=argument,
                allow_prefix=allow_prefix,
                catalogue=lambda: self._catalogue_modules_by_type,
            )

    def warn_unknown_relation(self, relation: str) -> None:
        """Warn if no loaded module has relations of the type *relation*.

        Does nothing when a store cannot list its relation types.
        """
        known: set[str] = set()
        for pack_id in self._runner.available_packs:
            kinds = self._runner.store_for_domain(pack_id).relation_types()
            if kinds is None:
                return
            known |= kinds
        if relation == "member_of" and relation not in known:
            # Memberships of the shipped groups are kept apart from the records.
            warn_caller(
                "relation: the loaded modules have no 'member_of' relations; "
                "groups(member=...) lists the groups that a country belongs to"
            )
            return
        warn_unknown_types(
            [relation],
            available=frozenset(known),
            argument="relation",
            allow_prefix=False,
            catalogue=dict,
        )

    def known_types(self) -> frozenset[str] | None:
        """The entity types to check a call against, or None to check nothing.

        They are None when the types are unknown, and when the data has no records.
        """
        try:
            return self._resolver._full_entity_types or None
        except sqlite3.Error:
            return None  # The lookup reports a failing store.
