"""``group()`` and ``groups()``: country groups as their publishers define them.

The shipped groups come from ``_core/groups/``. The ``member_of`` links in the user's
own data make groups too, or add members to a shipped one. ``_core/api/group.py`` has
what these calls return.

``Resolver.within`` and ``parent_ids`` load this module for any place, so what only
groups and columns need is imported where it is used.
"""

from __future__ import annotations

import sqlite3
import weakref
from collections import defaultdict
from collections.abc import Iterable, Set
from contextlib import nullcontext
from datetime import date
from functools import cached_property
from itertools import combinations
from typing import TYPE_CHECKING, Any, get_args

from resolvekit._core.api.entities.containment import (
    ContainmentStart,
    StartNode,
)
from resolvekit._core.api.entities.lookup import name_owners
from resolvekit._core.api.entities.ownership import (
    ambiguous_owners_error,
    entity_owners,
)
from resolvekit._core.api.query.match_policy import warn_caller
from resolvekit._core.engine import (
    LoadedGroups,
    MultiPackRunner,
    OwnRecords,
)
from resolvekit._core.engine.tier_utils import EXACT_TIERS
from resolvekit._core.errors import (
    AmbiguousResolutionError,
    EntityNotFoundError,
    GroupTermsWarning,
    ResolutionError,
    _resolution_error,
)
from resolvekit._core.linking.containment import COUNTRY_TYPE
from resolvekit._core.model import CandidateSummary, EntityRecord, ResolutionStatus
from resolvekit._core.model.min_tier import winning_match
from resolvekit._core.util.lookup_input import without_lone_surrogates
from resolvekit._core.util.row_notes import listed
from resolvekit._lazy import lazy_exports

if TYPE_CHECKING:
    from collections.abc import Mapping

    from resolvekit._core.api.group import Group, GroupList, Membership
    from resolvekit._core.api.group_values import TextMatcher
    from resolvekit._core.api.resolver import Resolver
    from resolvekit._core.engine.loaded_groups import Container
    from resolvekit._core.groups import (
        GroupDefinition,
        GroupIndex,
        Member,
        PublishedList,
        Reuse,
    )
else:
    __getattr__, __dir__ = lazy_exports(
        __name__,
        {"resolvekit._core.api.group": ["Group", "GroupList", "Membership"]},
    )

__all__ = ["Group", "GroupFinder", "GroupList", "Membership", "warn_terms"]

# How many entity types a resolver remembers. The shipped groups have 288 members.
_TYPES_KEPT = 1024


def terms_of(published: PublishedList) -> str:
    """Say what the source allows, with its licence where that adds something."""
    if published.reuse is None:
        return "your own data"
    if published.reuse == "unstated":
        return published.reuse
    return f"{published.reuse}: {published.licence}"


def _limited(lists: Iterable[PublishedList]) -> tuple[PublishedList, ...]:
    """Return the published lists that are not open."""
    return tuple(one for one in lists if one.reuse not in (None, "open"))


def warn_terms(lists: Iterable[PublishedList]) -> None:
    """Issue one warning that names the lists of a call that are not open."""
    terms = [
        f"{one.label}: "
        f"{'the source states no terms' if one.reuse == 'unstated' else one.licence}."
        for one in dict.fromkeys(_limited(lists))
    ]
    if terms:
        warn_caller(
            f"{' '.join(terms)} resolvekit reports the terms of the source and does "
            "not judge whether they apply to your use. "
            'See NOTICE.md, "Country groups".',
            GroupTermsWarning,
        )


class GroupFinder:
    """Finds the groups that a resolver knows. A resolver keeps one while open."""

    def __init__(self, resolver: Resolver) -> None:
        self._resolver_ref = weakref.ref(resolver)
        self._runner = resolver._runner
        self._names_by_list: dict[str, Mapping[str, str]] = {}
        # None for an ID that no store holds.
        self._types: dict[str, str | None] = {}

    @property
    def _resolver(self) -> Resolver:
        # The resolver keeps this object, so a strong reference would be a cycle.
        resolver = self._resolver_ref()
        assert resolver is not None, "only the resolver itself uses this object"
        return resolver

    def entity_types(self, entity_ids: Set[str]) -> dict[str, str]:
        """Return the type of each ID that a store holds, and remember it.

        Most calls ask about the members of the shipped groups. A long column is
        read each time, because its texts would take more memory than they are worth.
        """
        if len(entity_ids) > _TYPES_KEPT:
            return self._runner.entity_types_by_id(set(entity_ids))
        # Only ever added to, so that another thread can go on reading it.
        known = self._types
        if new := {one for one in entity_ids if one not in known}:
            if len(known) + len(new) > _TYPES_KEPT:
                known, new = {}, set(entity_ids)
            read = self._runner.entity_types_by_id(new)
            known.update((one, read.get(one)) for one in new)
            self._types = known
        return {one: kind for one in entity_ids if (kind := known[one]) is not None}

    @cached_property
    def texts(self) -> TextMatcher:
        """What the texts of columns mean."""
        from resolvekit._core.api.group_values import TextMatcher

        return TextMatcher(self._resolver)

    def member_names(self, list_id: str) -> Mapping[str, str]:
        """Map the canonical names of the members of a list to their keys.

        The names are normalized. One that two members have is left out.
        """
        names = self._names_by_list.get(list_id)
        if names is None:
            from resolvekit._core.groups.lookup import name_key

            found: defaultdict[str, list[str]] = defaultdict(list)
            keys = set(self._index.placements(list_id))
            for key, name in self._runner.canonical_names_by_id(keys).items():
                found[name_key(name)].append(key)
            names = {name: same[0] for name, same in found.items() if len(same) == 1}
            self._names_by_list[list_id] = names
        return names

    def group(self, name: str, *, source: str | None, as_of: date | None) -> Group:
        """Return one group. See ``Resolver.group``."""
        name = without_lone_surrogates(name)
        known = self._known_name(name)
        definition = self._index.get(known, source=source)
        if as_of is not None and definition.list.fixed:
            warn_caller(
                f"as_of is ignored for {definition.name!r}: its members are frozen"
            )
        opened = self._open([definition], as_of, asked=known)[0]
        warn_terms([definition.list])
        return opened

    def check_parents(self, entity_ids: Iterable[str], as_of: date | None) -> None:
        """Raise the error of a parent group whose members on a date are unknown.

        The pipeline would report it as an internal error.
        """
        for entity_id in entity_ids:
            for definition in self.loaded.container(entity_id).groups:
                self.loaded.member_ids(definition, as_of)

    def limited_lists(self, parent: str) -> tuple[PublishedList, ...]:
        """Return the lists that a parent stands for and that are not open."""
        return _limited(one.list for one in self.loaded.container(parent).groups)

    def containment_start(
        self, container: str | EntityRecord | Group, as_of: date | None
    ) -> ContainmentStart:
        """Return where ``Resolver.within`` starts: at a place, or at a group's members.

        A group is a container by its ID, by its name or by a record that stands for
        it. ``LoadedGroups.container`` has the rule for names. If nothing has the name,
        "the" and words for members are left out around that of a group or a region.
        """
        if not isinstance(container, (str, EntityRecord)):
            from resolvekit._core.api.group import Group

            if isinstance(container, Group):
                as_of = as_of or container.as_of
                return self._start((container._definition,), {}, as_of)

        nodes: dict[str, StartNode] = {}
        try:
            record = self._resolver._resolve_container(container)
        except EntityNotFoundError:
            # Most groups have no record in the packs. A place has another name here.
            found = self._container(str(container))
            if found.place is not None and found.place != container:
                return self.containment_start(found.place, as_of)
            definitions = found.groups
            if not definitions:
                raise
        except AmbiguousResolutionError:
            # The packs can hold several records of one published group.
            definitions = self._containers(str(container))
            if not (definitions and definitions[0].list.shipped):
                raise
        else:
            definitions = self._containers(record.entity_id)
            if (
                not definitions
                and isinstance(container, str)
                and record.entity_type != COUNTRY_TYPE  # A country keeps its name.
                and (definitions := self._containers(container))
            ):
                # The name means the group, and not the record that has it too.
                return self._start(definitions, {}, as_of)
            # Links to an ID that one pack holds can only mean its entity.
            pack_id = None
            if len(self._runner.available_packs) > 1:
                owners, _ = entity_owners(record.entity_id, runner=self._runner)
                if len(owners) > 1:
                    pack_id = next(
                        (pack for pack, held in owners if held == record), None
                    )
            if pack_id is not None:
                definitions = tuple(
                    one
                    for one in definitions
                    if one.list.shipped or one.list.id == pack_id
                )
            nodes[record.entity_id] = StartNode(
                record.entity_id, record.entity_type, pack_id
            )
        return self._start(definitions, nodes, as_of)

    def _start(
        self,
        definitions: tuple[GroupDefinition, ...],
        nodes: dict[str, StartNode],
        as_of: date | None,
    ) -> ContainmentStart:
        """Add the groups and their members to the nodes that the walk starts from."""
        members: set[str] = set()
        for definition in definitions:
            # The list of a group in the user's own data has the ID of its pack.
            published = definition.list
            pack_id = None if published.shipped else published.id
            for entity_id in (definition.id, *definition.entities):
                nodes.setdefault(entity_id, StartNode(entity_id, None, pack_id))
            members |= self.loaded.member_ids(definition, as_of)
        warn_terms(definition.list for definition in definitions)
        return ContainmentStart(list(nodes.values()), sorted(members), as_of)

    def own_records(self, name: str) -> OwnRecords:
        """Return the records to which the user's own data gives a name."""
        try:
            return self.loaded.own_records(name)
        except sqlite3.Error as error:
            raise _unread("the groups in your data") from error

    def _containers(self, reference: str) -> tuple[GroupDefinition, ...]:
        return self._container(reference).groups

    def _container(self, reference: str) -> Container:
        try:
            return self.loaded.container(reference)
        except sqlite3.Error as error:
            raise _unread("the groups in your data") from error

    def groups(
        self,
        name: str | None,
        *,
        source: str | None,
        member: str | None,
        as_of: date | None,
        reuse: Reuse | None,
    ) -> GroupList:
        """Return the groups that match every argument. See ``Resolver.groups``."""
        from resolvekit._core.api.group import GroupList
        from resolvekit._core.groups import Reuse, members_on

        known = get_args(Reuse.__value__)
        if reuse not in (None, *known):
            raise ValueError(
                f"reuse={reuse!r} is not one of {', '.join(map(repr, known))}"
            )
        member_id = None if member is None else self._member_id(member)
        found = self._index.find(
            None if name is None else self._known_name(name),
            source=source,
            member=member_id,
        )
        if reuse is not None:
            if name is not None or source is not None:
                self._report_terms(found, reuse, member_id, as_of)
            found = [one for one in found if one.list.reuse == reuse]
        covered = [definition for definition in found if definition.list.covers(as_of)]
        if name is not None and found and not covered:
            members_on(found[0], as_of)  # Raises the error for the first list.
        if len(covered) < len(found):
            labels = [d.list.label for d in found if not d.list.covers(as_of)]
            labels = list(dict.fromkeys(labels))
            noun = "list does" if len(labels) == 1 else "lists do"
            warn_caller(
                f"{len(labels)} {noun} not go back to {as_of}, so the result leaves "
                f"out: {listed(labels)}"
            )
        opened = self._open(covered, as_of, asked=name)
        if member_id is not None:
            opened = [group for group in opened if member_id in group.members()]
        return GroupList(opened)

    def _report_terms(
        self,
        found: Iterable[GroupDefinition],
        reuse: Reuse,
        member_id: str | None,
        as_of: date | None,
    ) -> None:
        """Warn about the lists that match everything but ``reuse``."""
        from resolvekit._core.groups import members_on

        left_out = dict.fromkeys(
            f"{one.list.label} ({terms_of(one.list)})"
            for one in found
            if one.list.reuse != reuse
            and one.list.covers(as_of)
            and (
                member_id is None
                or any(member.key == member_id for member in members_on(one, as_of))
            )
        )
        if left_out:
            noun = "list" if len(left_out) == 1 else "lists"
            warn_caller(
                f"reuse={reuse!r} leaves out {len(left_out)} {noun}: "
                f"{listed([*left_out])}"
            )

    def group_of(
        self, values: Any, *, source: str, as_of: Any, from_system: str | None
    ) -> Any:
        """Return the group of each value. See ``Resolver.group_of``."""
        from resolvekit._core.api.group_values import group_of

        published = self._partition(source)
        return group_of(self, values, published, as_of=as_of, from_system=from_system)

    def _partition(self, source: str) -> PublishedList:
        """Return the one list that a source names, if it places a member once."""
        lists = self._index.lists(source)
        if len(lists) > 1:
            message = f"{source!r} has {len(lists)} lists"
        elif (overlap := self._overlap(lists[0])) is None:
            return lists[0]
        else:
            key, first, second = overlap
            name = self._runner.canonical_names_by_id({key}).get(key, key)
            message = (
                f"{lists[0].label} has {name} in {first.name!r} and in "
                f"{second.name!r}, and group_of() returns one group. Ask about one "
                f"group at a time:\n  {self._index.call(first)}.contains(values)"
            )
        publishers = {published.publisher for published in lists}
        usable = [
            f'  group_of(values, source="{self._index.source_of(published)}")'
            for publisher in sorted(publishers)
            for published in self._index.lists(publisher)
            if published.publisher == publisher
            and (published.partition or len(lists) > 1)
            and self._overlap(published) is None
        ]
        if usable:
            message += "\nThese lists have each country once:\n" + "\n".join(usable)
        raise ValueError(message)

    def _overlap(
        self, published: PublishedList
    ) -> tuple[str, GroupDefinition, GroupDefinition] | None:
        """Return a member that a list has in two groups on one date, and the groups."""
        # The user's own links can put a member in a second group.
        if published.partition and not any(
            group.added for group in self._index.groups if group.list is published
        ):
            return None
        for key, periods in self._index.placements(published.id).items():
            for (one, first), (other, second) in combinations(periods, 2):
                if first is not second and _share_a_day(one, other):
                    return key, first, second
        return None

    def _open(
        self,
        definitions: list[GroupDefinition],
        as_of: date | None,
        *,
        asked: str | None,
    ) -> list[Group]:
        """Read the members of groups on a date, and tell countries from other lines."""
        from resolvekit._core.api.group import Group
        from resolvekit._core.groups import members_on

        resolver = self._resolver
        members = [
            {one.entity_id or one.key: one for one in members_on(definition, as_of)}
            for definition in definitions
        ]
        types = self.entity_types(
            {
                member.entity_id
                for found in members
                for member in found.values()
                if member.entity_id
            }
        )
        held = {key for key, kind in types.items() if kind == COUNTRY_TYPE}
        opened = []
        for definition, found in zip(definitions, members, strict=True):
            keys = sorted(found)
            countries = tuple([found[key] for key in keys if key in held])
            lines: tuple[Member, ...] = ()
            if len(countries) < len(keys):
                lines = tuple([found[key] for key in keys if key not in held])
            # Without any country, a member that no pack holds may be one.
            unknown = not countries and any(
                line.entity_id and line.entity_id not in types for line in lines
            )
            published = definition.list
            added: frozenset[str] = frozenset()
            if published.shipped and definition.added:
                # A link can also repeat a member that the publisher lists.
                as_published = members_on(definition._replace(added=()), as_of)
                added = frozenset(found.keys() - {one.key for one in as_published})
            opened.append(
                Group(
                    id=definition.id,
                    name=definition.name,
                    publisher=published.publisher,
                    list_name=published.name or None,
                    edition=published.edition,
                    code=definition.code,
                    as_of=None if published.fixed else as_of,
                    url=published.url,
                    licence=published.licence,
                    reuse=published.reuse,
                    read_on=published.read,
                    _countries=None if unknown else countries,
                    _lines=lines,
                    _added=added,
                    _definition=definition,
                    _index=self._index,
                    _resolver=lambda: nullcontext(resolver),
                    _asked=asked,
                )
            )
        return opened

    def _known_name(self, name: str) -> str:
        """Return the name, or the ID of the group if only the packs hold the name.

        A retired ID gives the one that replaced it. For a name that neither has,
        "the" and words for members are left out, as in "members of ASEAN".
        """
        from resolvekit._core.groups.lookup import with_shorter_names

        for form in with_shorter_names(name):
            current = self.loaded.group_id(form)
            if self._index.named(current):
                return current
            if (group_id := self._id_in_packs(current)) is not None:
                return group_id
        return self.loaded.group_id(name)

    def _id_in_packs(self, name: str) -> str | None:
        """Return the ID of the record of a group to which the packs give a name."""
        try:
            owners = name_owners(
                name, runner=self._runner, normalize=self._resolver._name_key
            )
        except sqlite3.Error as error:
            raise _unread(repr(name)) from error
        linked = [
            owner for owner in owners if self._index.for_entity(owner.record.entity_id)
        ]
        if len(linked) > 1:
            raise ambiguous_owners_error(linked)
        return linked[0].record.entity_id if linked else None

    def _member_id(self, text: str) -> str:
        """Return the key of a member.

        An entity ID or a publisher's code for a line of its own comes first, then
        what ``resolve()`` matches exactly, then the publishers' names for members, and
        last what ``resolve()`` matches inexactly.
        """
        from resolvekit._core.groups import read_label

        failure = None
        line = None
        if isinstance(text, str):
            owners, failure = entity_owners(text, runner=self._runner)
            if len(owners) > 1:
                raise ambiguous_owners_error(owners)
            if owners:
                return owners[0].record.entity_id
            line = self._index.own_line(text)
            if line is None and self._index.holding(text):
                return text  # An entity that the lists hold and no loaded pack does.
        result = self._resolver._resolve_flow.resolve_label(text)
        found = result.entity_id if result.is_resolved else None
        exact = found is not None and winning_match(result).match_tier in EXACT_TIERS
        if line is not None:
            if not exact:
                return line.key
            raise AmbiguousResolutionError(
                candidates=[
                    *(one for one in result.candidates if one.entity_id == found),
                    CandidateSummary(entity_id=line.key, canonical_name=line.label),
                ],
                hint=f"pass {found!r}, or {line.label!r} for the line that a "
                f"publisher of groups has under the code {line.key!r}",
            )
        if exact and found is not None:
            return found
        if result.is_ambiguous:
            raise AmbiguousResolutionError(
                candidates=list(result.candidates),
                hint="pass the entity_id of one of them as member",
            )
        if result.status == ResolutionStatus.ERROR:
            raise _resolution_error(text, result)
        if isinstance(text, str) and (labelled := read_label(text)) is not None:
            return labelled
        if found is not None:
            return found
        if failure is not None:
            raise _unread(repr(text)) from failure
        raise EntityNotFoundError(f"no entity found for {text!r}")

    @cached_property
    def loaded(self) -> LoadedGroups:
        """The reader that the constraints of the runner share."""
        runner = self._runner
        if isinstance(runner, MultiPackRunner):
            return runner.groups
        return LoadedGroups(
            {pack: runner.store_for_domain(pack) for pack in runner.available_packs}
        )

    @property
    def _index(self) -> GroupIndex:
        """The shipped groups, together with the groups in the user's own data."""
        try:
            return self.loaded.index
        except sqlite3.Error as error:
            raise _unread("the groups in your data") from error


def _share_a_day(one: Member, other: Member) -> bool:
    """Whether two periods of membership overlap."""
    start = max(one.valid_from or date.min, other.valid_from or date.min)
    end = min(one.valid_until or date.max, other.valid_until or date.max)
    return start < end


def _unread(text: str) -> ResolutionError:
    return ResolutionError(
        ResolutionStatus.ERROR, message=f"cannot look up {text}: a data file failed"
    )
