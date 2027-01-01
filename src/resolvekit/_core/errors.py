"""Error types and warnings, and the helpers that build their messages."""

from __future__ import annotations

import difflib
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING, Any, Literal

from resolvekit._core.errors_base import (
    ExplainNotAvailableError,
    ResolvekitWarning,
    ResolverError,
)
from resolvekit._core.model.result import CandidateSummary, ReasonCode, ResolutionStatus
from resolvekit._core.renamed import RENAMED_MODULES

if TYPE_CHECKING:
    from resolvekit._core.model.result import ResolutionResult

__all__ = [
    "ExplainNotAvailableError",
    "ResolverError",
    "UnknownContextKeyError",
]


class DataPackError(ResolverError):
    """Base class of all datapack errors."""

    code = "datapack_error"


class LinkError(DataPackError):
    """Base class for link resolution errors.

    Link errors occur when attempting to resolve overlay rows to base entities.
    """

    code = "link_error"


class AmbiguousLinkError(LinkError):
    """Multiple base entities match the link key.

    Raised when a link key matches multiple entities and the domain-specific
    tie-breaking rules cannot disambiguate.

    Attributes:
        overlay_row: The overlay row data that caused the ambiguity
        candidates: Tuple of entity_ids that matched
        link_key: The link key that was tried
    """

    code = "ambiguous_link"

    def __init__(
        self,
        overlay_row: dict[str, Any],
        candidates: tuple[str, ...],
        link_key: str,
    ) -> None:
        self.overlay_row = overlay_row
        self.candidates = candidates
        self.link_key = link_key
        candidates_str = ", ".join(candidates)
        super().__init__(
            f"ambiguous link for key '{link_key}': "
            f"multiple entities match [{candidates_str}]"
        )


class InvalidKeyError(LinkError):
    """Link key format is invalid or unsupported.

    Raised when a link key value is malformed or the key system
    is not recognized by the domain linker.

    Attributes:
        key: The link key name (e.g., "iso3", "dcid")
        value: The invalid value
    """

    code = "invalid_key"

    def __init__(self, key: str, value: str, message: str | None = None) -> None:
        self.key = key
        self.value = value
        msg = message or f"invalid link key '{key}' with value '{value}'"
        super().__init__(msg)


class IncompatibleVersionError(DataPackError):
    """A datapack has a schema that this resolvekit cannot read.

    Attributes:
        module_id: The module of the datapack
        field: The metadata field with the version (e.g., "entity_schema_version")
        found: The version in the datapack
        supported: The version that this resolvekit reads
    """

    code = "incompatible_version"

    def __init__(
        self, *, module_id: str, field: str, found: str, supported: str
    ) -> None:
        self.module_id = module_id
        self.field = field
        self.found = found
        self.supported = supported
        super().__init__(
            f"datapack '{module_id}' has {field} {found}, and this resolvekit reads "
            f"{supported}. Install a resolvekit version that reads {found}, or "
            "rebuild the datapack with this one."
        )


class DataPackRuntimeVersionError(DataPackError):
    """DataPack requires a newer resolvekit runtime.

    Raised when ``metadata.min_resolvekit_version`` is set and the installed
    resolvekit version is older than required.

    Attributes:
        required_version: Minimum resolvekit version required by the pack
        installed_version: Currently installed resolvekit version
        module_id: Module that triggered the error
    """

    code = "datapack_runtime_version"

    def __init__(
        self,
        *,
        required_version: str,
        installed_version: str,
        module_id: str,
    ) -> None:
        self.required_version = required_version
        self.installed_version = installed_version
        self.module_id = module_id
        super().__init__(
            f"datapack '{module_id}' requires resolvekit>={required_version}, "
            f"but {installed_version} is installed. "
            f"Upgrade with: pip install 'resolvekit>={required_version}'"
        )


class DataPackNormalizerVersionError(DataPackError):
    """DataPack was built under a different code-normalizer than this runtime expects."""

    code = "datapack_normalizer_version"

    def __init__(self, *, expected: str, found: str, module_id: str) -> None:
        self.expected = expected
        self.found = found
        self.module_id = module_id
        super().__init__(
            f"DataPack '{module_id}' was built under code-normalizer version "
            f"'{found}', but this resolvekit runtime expects '{expected}'. Code "
            f"lookups would silently mismatch. Rebuild the pack: for a BYOD/from_records "
            f"pack call from_records()/augment() again (the content-hash cache will "
            f"produce a fresh pack under the current normalizer); for a bundled pack, "
            f"upgrade resolvekit to a matching release."
        )


class IncompatibleFeatureSchemaError(DataPackError):
    """Feature schema versions are incompatible."""

    code = "incompatible_feature_schema"

    def __init__(
        self,
        *,
        pack_id: str,
        datapack_version: str,
        extractor_version: str,
    ) -> None:
        self.pack_id = pack_id
        self.datapack_version = datapack_version
        self.extractor_version = extractor_version
        super().__init__(
            f"incompatible feature_schema_version for pack '{pack_id}': "
            f"datapack has {datapack_version}, extractor expects {extractor_version}"
        )


class UnsupportedStoreError(DataPackError):
    """Store type is not implemented.

    Raised when a datapack specifies a store_type that is not supported
    by the current runtime.

    Attributes:
        store_type: The unsupported store type name
    """

    code = "unsupported_store"

    def __init__(self, store_type: str) -> None:
        self.store_type = store_type
        super().__init__(
            f"unsupported store type: '{store_type}'. Supported types: sqlite"
        )


class OverlayConstraintError(DataPackError):
    """Overlay violates its declared constraints."""

    code = "overlay_constraint"


class RegistryError(DataPackError):
    """Pack registry operation failed.

    Raised for registry-related failures such as:
    - Pack ID not found in registry
    - Registry file corrupted
    - Permission errors
    """

    code = "registry_error"


class ModuleRegistryError(RegistryError):
    """Module registry operation failed."""

    code = "module_registry_error"


class DataModuleNotFoundError(ModuleRegistryError):
    """No installed or registered module was found for the requested module ID."""

    code = "data_module_not_found"

    def __init__(self, module_id: str, searched: list[str] | None = None) -> None:
        self.module_id = module_id
        self.searched = searched or []
        locations = ", ".join(self.searched) if self.searched else "none"
        message = f"no module found for '{module_id}'"
        if (renamed := RENAMED_MODULES.get(module_id)) is not None:
            message = f"the module '{module_id}' is now '{renamed}'"
        super().__init__(f"{message}; searched providers: {locations}")


class NoModulesInstalledError(ModuleRegistryError):
    """No resolution modules are installed.

    Raised when the resolver is asked to discover modules but none are
    installed or registered. This typically means no ResolveKit module extra
    or ``resolvekit-*`` module package has been pip-installed.
    """

    code = "no_modules_installed"

    def __init__(self) -> None:
        super().__init__(
            "no resolution modules installed",
            hint="install at least one data module, e.g.: pip install 'resolvekit[geo]'",
        )


class MissingModuleDependencyError(DataPackError):
    """A datapack composition is missing one or more required modules."""

    code = "missing_module_dependency"

    def __init__(self, module_id: str, missing_module_ids: list[str]) -> None:
        self.module_id = module_id
        self.missing_module_ids = list(missing_module_ids)
        missing = ", ".join(self.missing_module_ids)
        super().__init__(f"module '{module_id}' requires missing modules: {missing}")


class ModuleConflictError(DataPackError):
    """Loaded base modules for the same domain overlap on entity IDs."""

    code = "module_conflict"

    def __init__(
        self,
        *,
        domain: str,
        left_module_id: str,
        right_module_id: str,
        overlapping_entity_ids: list[str],
    ) -> None:
        self.domain = domain
        self.left_module_id = left_module_id
        self.right_module_id = right_module_id
        self.overlapping_entity_ids = list(overlapping_entity_ids)
        preview = ", ".join(self.overlapping_entity_ids[:5])
        super().__init__(
            f"conflicting base modules for domain '{domain}': "
            f"'{left_module_id}' overlaps '{right_module_id}' on entity IDs "
            f"[{preview}]"
        )


class DataPackNotAvailableError(DataPackError):
    """Remote data pack is not available locally and auto-download is disabled.

    Raised when a resolver needs a remote module's SQLite data but it hasn't
    been downloaded yet.

    Attributes:
        module_ids: Module IDs that are missing
        total_size_mb: Combined download size in MB
        other_release_module_ids: The missing modules for which the cache holds
            data of another release, which this version does not read
    """

    code = "datapack_not_available"

    def __init__(
        self,
        module_ids: list[str],
        total_size_mb: float | None = None,
        *,
        other_release_module_ids: Sequence[str] = (),
        offline: bool = False,
    ) -> None:
        self.module_ids = list(module_ids)
        self.total_size_mb = total_size_mb
        self.other_release_module_ids = list(other_release_module_ids)

        if len(module_ids) == 1:
            size_str = f" ({total_size_mb:.0f} MB)" if total_size_mb else ""
            modules_str = f"module '{module_ids[0]}'{size_str}"
        else:
            size_str = f" (total: {total_size_mb:.0f} MB)" if total_size_mb else ""
            listing = ", ".join(f"'{m}'" for m in module_ids)
            modules_str = f"modules {listing}{size_str}"

        other_release = ""
        if self.other_release_module_ids:
            listing = ", ".join(f"'{m}'" for m in self.other_release_module_ids)
            other_release = (
                f"The cached data for {listing} belongs to another data release, "
                "which this version of resolvekit does not read.\n"
            )

        msg = (
            f"Data for {modules_str} is not available locally.\n"
            f"{other_release}"
            "\n"
            "These modules' data is too large to bundle in the PyPI package\n"
            "and must be downloaded separately.\n"
            "\n"
        )
        if offline:
            msg += (
                "RESOLVEKIT_OFFLINE is set, so nothing is downloaded. Unset it first,\n"
                "or set RESOLVEKIT_CACHE_DIR to a cache that holds the data.\n"
                "\n"
            )
        msg += "To download:\n    import resolvekit\n"
        if len(module_ids) == 1:
            msg += f'    resolvekit.download("{module_ids[0]}")\n'
        else:
            msg += "    resolvekit.download_all()  # all remote modules\n"
            for mid in module_ids:
                msg += f'    resolvekit.download("{mid}")  # individual\n'
        msg += (
            "\n"
            "To enable auto-download:\n"
            "    resolvekit.configure(auto_download=True)\n"
            "\n"
            "Environment variables:\n"
            "    RESOLVEKIT_AUTO_DOWNLOAD=1    Enable automatic downloads\n"
            "    RESOLVEKIT_CACHE_DIR=/path    Custom cache location\n"
            "    RESOLVEKIT_OFFLINE=1          Never attempt downloads"
        )
        super().__init__(msg)


class DownloadError(DataPackError):
    """The data of a remote module could not be downloaded, or arrived corrupt.

    ``__cause__`` is the error that stopped the download.

    Attributes:
        module_id: The module whose data was requested.
        url: The address of the file that failed, without a user name or
            password. None if no single file is at fault, for example when the
            cache directory is not writable.
    """

    code = "download_failed"

    def __init__(self, *, module_id: str, url: str | None, reason: str) -> None:
        self.module_id = module_id
        self.url = url
        source = f" from {url}" if url is not None else ""
        super().__init__(f"cannot download module {module_id!r}{source}: {reason}")


class CorrectionsError(ValueError, ResolverError):
    """``Corrections`` name entity IDs that the loaded data does not have.

    Raised when a resolver opens with them, unless they have ``strict=False``.

    Attributes:
        offenders: The unknown IDs, one for each row that has one.
    """

    code = "corrections_error"

    def __init__(
        self, offenders: Sequence[str], *, lines: Sequence[str], file: str = ""
    ) -> None:
        self.offenders = list(offenders)
        count = len(self.offenders)
        text = (
            "answer names an ID that was not found"
            if count == 1
            else "answers name IDs that were not found"
        )
        held = f"{file}: " if file else ""
        shown = [f"  {line}" for line in lines]
        if (left := count - len(shown)) > 0:
            shown.append(f"  and {left} more")
        ResolverError.__init__(
            self,
            "\n".join(
                [
                    f"{held}{count} {text}:",
                    *shown,
                    "With strict=False the resolver opens, such a text has no match, "
                    "and to_review() lists the closest candidates of the loaded data.",
                ]
            ),
            hint=(
                "write entity IDs such as 'country/COG', and load the data that holds "
                "them"
            ),
        )

    def _name_holders(self, holders: Mapping[str, str]) -> None:
        """Say which domains have the IDs, if ``ForDomain`` named another one."""
        if not holders:
            return
        entity_id, domain = next(iter(holders.items()))
        self.hint = (
            f"{entity_id!r} is an entity of the domain {domain!r}. Put Corrections in "
            f"ForDomain({domain!r}, [...]), or leave ForDomain out"
        )
        self.__notes__ = [f"Hint: {self.hint}"]


class ResolutionError(ResolverError):
    """A resolution attempt did not produce a unique entity.

    Also raised by ``iso2``, ``iso3``, ``name`` and ``flag`` of a resolved result
    whose entity cannot be read. ``status`` is then ``resolved``.

    ``__cause__`` is the original exception when the data could not be read.

    Attributes:
        status: The resolution status that triggered the error
        candidates: Candidate summaries (if available)
    """

    code = "resolution_error"

    def __init__(
        self,
        status: ResolutionStatus,
        candidates: Sequence[CandidateSummary] | None = None,
        message: str | None = None,
        *,
        hint: str | None = None,
    ) -> None:
        self.status = status
        self.candidates = candidates or []
        msg = message or (
            f"resolution failed with status '{status}'; "
            "use resolver.resolve() for the full result with its candidates"
        )
        super().__init__(msg, hint=hint)


class ResolutionTimeoutError(ResolutionError, TimeoutError):
    """A call ran out of the time that ``timeout`` or ``default_timeout`` gives it."""

    code = "resolution_timeout"

    def __init__(self, message: str, *, hint: str | None = None) -> None:
        super().__init__(status=ResolutionStatus.ERROR, message=message, hint=hint)


def separating_code_systems(
    candidates: Sequence[CandidateSummary] | None,
) -> list[str]:
    """Return one code system for each candidate that only it owns the text in.

    The list is empty unless there are several candidates and each has a system.
    """
    owned = [
        {
            evidence.matched_field.removeprefix("code.")
            for evidence in candidate.top_evidence
            if evidence.matched_field and evidence.matched_field.startswith("code.")
        }
        for candidate in candidates or ()
    ]
    systems: list[str] = []
    for index, own in enumerate(owned):
        sole = own.difference(*owned[:index], *owned[index + 1 :])
        if not sole:
            return []
        systems.append(min(sole))
    return systems if len(systems) > 1 else []


def _ambiguous_resolution_hint(
    candidates: Sequence[CandidateSummary] | None,
) -> str:
    """Return how to settle the tie.

    A code that belongs to several entities needs its code system.
    """
    if systems := separating_code_systems(candidates):
        return (
            f"the text is a code in several systems; pass from_system= with one of "
            f"{', '.join(map(repr, systems))}"
        )
    return "pass the ID of the one you mean to entity(), or for a column to Corrections"


def _candidate_preview(
    candidates: Sequence[CandidateSummary], *, limit: int = 3
) -> str:
    """Render ``entity_id (score)`` for the top *limit* candidates."""
    parts: list[str] = []
    for c in candidates[:limit]:
        score = f" ({c.score:.2f})" if c.score is not None else ""
        parts.append(f"{c.entity_id}{score}")
    suffix = ", ..." if len(candidates) > limit else ""
    return ", ".join(parts) + suffix


class AmbiguousResolutionError(ResolutionError):
    """Multiple plausible entities matched the query.

    Attributes:
        candidates: The ambiguous candidate summaries
    """

    code = "ambiguous_resolution"

    def __init__(
        self,
        candidates: Sequence[CandidateSummary] | None = None,
        *,
        hint: str | None = None,
    ) -> None:
        n = len(candidates) if candidates else 0
        if candidates:
            preview = _candidate_preview(candidates)
            message = (
                f"ambiguous resolution: {n} candidates [{preview}]; "
                "see .candidates for the full set"
            )
        else:
            message = f"ambiguous resolution: {n} candidates"
        super().__init__(
            status=ResolutionStatus.AMBIGUOUS,
            candidates=candidates,
            message=message,
            hint=hint or _ambiguous_resolution_hint(candidates),
        )


class GroupNotFoundError(ResolutionError):
    """No group has the given name, or none in the given source.

    Attributes:
        name: The group name that was not found, if known.
        source: The source that was searched, or None for all of them.
        suggestions: Nearest names of groups in the source.
        sources: Publishers in other sources that have a group with the name.
    """

    code = "group_not_found"

    def __init__(
        self,
        message: str,
        *,
        hint: str | None = None,
        name: str | None = None,
        source: str | None = None,
        suggestions: Sequence[str] = (),
        sources: Sequence[str] = (),
    ) -> None:
        self.name = name
        self.source = source
        self.suggestions = tuple(suggestions)
        self.sources = tuple(sources)
        if hint is None:
            parts = []
            if self.suggestions:
                parts.append(f"did you mean: {list(self.suggestions)}")
            if self.sources:
                parts.append(f"sources that have it: {list(self.sources)}")
            hint = "; ".join(parts) or "groups() lists every group"
        super().__init__(
            status=ResolutionStatus.NO_MATCH,
            message=message,
            hint=hint,
        )


class UnknownGroupSourceError(ValueError, ResolverError):
    """No publisher or list of groups has the given name.

    Attributes:
        source: The unknown source.
        name: The group asked for, if at least one source has it.
        available: Publishers that have the group, or all of them without one.
    """

    code = "unknown_group_source"

    def __init__(
        self, source: str, *, available: Sequence[str], name: str | None = None
    ) -> None:
        self.source = source
        self.name = name
        self.available = tuple(available)
        scope = f"sources that have {name!r}" if name else "available"
        ResolverError.__init__(
            self,
            f"unknown group source {source!r}",
            hint=f"{scope}: {list(self.available)}",
        )


class AmbiguousGroupError(ValueError, ResolverError):
    """Several published lists have a group with the given name.

    Attributes:
        name: The group name.
        source: The source that was searched, or None for all of them.
        choices: Group ID, publisher and list name of each group.
        calls: The call that opens each group, as Python text.
    """

    code = "ambiguous_group"

    def __init__(
        self,
        name: str,
        *,
        choices: Sequence[tuple[str, str, str]],
        calls: Sequence[str],
        source: str | None = None,
    ) -> None:
        self.name = name
        self.source = source
        self.choices = tuple(choices)
        self.calls = tuple(calls)
        ResolverError.__init__(
            self,
            f"{len(self.choices)} groups match {name!r}. Use one of:"
            + "".join(f"\n  {call}" for call in self.calls),
        )


class GroupCoverageError(ValueError, ResolverError):
    """A list of groups does not go back to the given date.

    Attributes:
        name: The group name.
        publisher: The publisher of the list.
        as_of: The date asked for.
        history_from: First date the list can answer for.
    """

    code = "group_coverage"

    def __init__(
        self,
        name: str,
        *,
        publisher: str,
        as_of: date,
        history_from: date,
        single_edition: bool = False,
    ) -> None:
        self.name = name
        self.publisher = publisher
        self.as_of = as_of
        self.history_from = history_from
        if single_edition:
            # The first date can be the day on which the list was read, which says
            # nothing about the publisher.
            message = (
                f"resolvekit has only the current edition of the {publisher} list "
                f"with {name!r}, and no members for {as_of}"
            )
            hint = f"leave out as_of to use it; it answers from {history_from} on"
        else:
            message = (
                f"the {publisher} list with {name!r} starts on {history_from}, "
                f"after {as_of}"
            )
            hint = f'the first date it can answer for is as_of="{history_from}"'
        ResolverError.__init__(self, message, hint=hint)


class GroupTermsWarning(ResolvekitWarning):
    """A call used a group list whose source does not allow every use.

    The message names each list and its terms. ``Group.reuse`` has them too.
    """


class EntityNotFoundError(ResolutionError):
    """No entity matches a reference, such as the ``entity_or_id`` of ``related()``."""

    code = "entity_not_found"

    def __init__(self, message: str, *, hint: str | None = None) -> None:
        super().__init__(
            status=ResolutionStatus.NO_MATCH,
            message=message,
            hint=hint,
        )


class UnknownDomainError(ValueError, ResolverError):
    """A requested domain is not available in the resolver.

    Attributes:
        unknown: The unknown domain names
        available: The available domain names
    """

    code = "unknown_domain"

    def __init__(self, unknown: list[str], available: list[str]) -> None:
        self.unknown = unknown
        self.available = available
        close_matches = []
        for name in unknown:
            close = difflib.get_close_matches(name, available, n=1, cutoff=0.5)
            if close:
                close_matches.append(f"'{name}' → did you mean '{close[0]}'?")
        hint = (
            "; ".join(close_matches) + f"; available: {sorted(available)}"
            if close_matches
            else f"available: {sorted(available)}"
        )
        unknown_str = ", ".join(f"'{u}'" for u in unknown)
        ResolverError.__init__(
            self,
            f"unknown domain(s): {unknown_str}",
            hint=hint,
        )


# The context keys of earlier versions, and why none is needed now.
_REMOVED_CONTEXT_KEYS = {"languages": "names in every language are searched"}


class UnknownContextKeyError(ValueError, ResolverError):
    """A context has keys that the call cannot use.

    Raised when a ``dict`` passed as ``context=`` carries keys that are not
    fields of :class:`~resolvekit.ResolutionContext`, or when none of
    the domains searched can apply a key.

    Attributes:
        unknown: The key names that the call cannot use.
        valid: The sorted list of keys that it can use.
        domains: The domains searched, if no domain can apply the keys. ``None`` if
            they are no context keys at all.

    A hint has the name ``hints.<key>`` in both lists.
    """

    code = "unknown_context_key"

    def __init__(
        self,
        unknown: list[str],
        valid: list[str],
        domains: list[str] | None = None,
        *,
        hints: bool = False,
    ) -> None:
        self.unknown = unknown
        self.valid = valid
        self.domains = domains
        unknown_str = ", ".join(f"'{u}'" for u in unknown)
        if hints:
            ResolverError.__init__(
                self,
                f"no capability in {', '.join(map(repr, domains or ()))} reads "
                f"{unknown_str}",
                hint=f"declared hints: {valid}"
                if valid
                else "no capability declares any. Name the keys in hint_keys of the "
                "class that reads them",
            )
            return
        if domains is not None:
            ResolverError.__init__(
                self,
                f"no data in {', '.join(map(repr, domains))} can apply context "
                f"key(s): {unknown_str}. To filter your own records by a column in "
                "attrs=, use context={'attributes': {column: value}}",
                hint=f"valid keys: {valid}",
            )
            return
        close_matches = []
        for name in unknown:
            if name in _REMOVED_CONTEXT_KEYS:
                close_matches.append(
                    f"leave out '{name}': {_REMOVED_CONTEXT_KEYS[name]}"
                )
                continue
            close = difflib.get_close_matches(name, valid, n=1, cutoff=0.5)
            if close:
                close_matches.append(f"'{name}' → did you mean '{close[0]}'?")
        hint = (
            "; ".join(close_matches) + f"; valid keys: {valid}"
            if close_matches
            else f"valid keys: {valid}"
        )
        ResolverError.__init__(
            self,
            f"unknown context key(s): {unknown_str}",
            hint=hint,
        )


# What people call the country codes, without punctuation and in small letters.
_OTHER_NAMES = {
    "alpha2": ("iso2",),
    "alpha3": ("iso3",),
    "isoalpha2": ("iso2",),
    "isoalpha3": ("iso3",),
    "iso31661alpha2": ("iso2",),
    "iso31661alpha3": ("iso3",),
    "iso31661numeric": ("iso_numeric",),
    "isocode": ("iso3", "iso2"),
    "country": ("iso3", "iso2"),
    "countrycode": ("iso3", "iso2"),
}


def _plain_name(name: str) -> str:
    return "".join(filter(str.isalnum, name.casefold()))


def _close_names(name: str, available: Sequence[str]) -> list[str]:
    """Return the names that *name* could stand for.

    These are the names that differ only in capitals or punctuation, or the codes
    that the name is another word for. Without any, they are the most similar names.
    """
    plain = _plain_name(name)
    same = [one for one in available if plain and _plain_name(one) == plain]
    known = [one for one in _OTHER_NAMES.get(plain, ()) if one in available]
    if same or known:
        return same or known
    by_folded: dict[str, list[str]] = {}
    for candidate in available:
        by_folded.setdefault(candidate.casefold(), []).append(candidate)
    close = difflib.get_close_matches(name.casefold(), by_folded, n=3, cutoff=0.6)
    return [candidate for folded in close for candidate in by_folded[folded]]


def _unknown_name(
    what: str, name: str, available: Sequence[str], *, listing: str
) -> str:
    """Say in one line that a name is unknown, with the names it could stand for.

    The line is part of the message, because callers that log or return ``str(error)``
    leave out the notes.
    """
    if names := _close_names(name, available):
        return f"{what}; did you mean {' or '.join(map(repr, names))}?"
    return f"{what}; {listing} {', '.join(available) or 'none'}"


class UnknownCodeSystemError(ValueError, ResolverError):
    """The requested code system is not available.

    Raised by ``from_system=``, and by ``EntityRecord.to()`` for a name that the
    entity lacks.

    Attributes:
        system: The requested code system name.
        available: Code system names available in the relevant scope.
    """

    code = "unknown_code_system"

    def __init__(
        self,
        system: str,
        available: list[str] | None = None,
        *,
        hint: str | None = None,
    ) -> None:
        self.system = system
        self.available = available or []
        message = f"code system {system!r} not available"
        if hint is None and available:
            message = _unknown_name(
                message, system, available, listing="the code systems are"
            )
        ResolverError.__init__(self, message, hint=hint)


class UnknownOutputError(ValueError, ResolverError):
    """Nothing loaded has an output named in ``to=``, or its name grammar is malformed.

    Attributes:
        token: The unrecognised token.
        available: Code and pivot names available in the relevant scope.
    """

    code = "unknown_output"

    def __init__(
        self,
        token: str,
        available: list[str],
        *,
        hint: str | None = None,
    ) -> None:
        self.token = token
        self.available = available
        message = f"unknown output token {token!r}"
        if hint is None:
            message = _unknown_name(
                message, token, available, listing="the outputs are"
            )
            hint = "name:<language> gives a name"
        ResolverError.__init__(self, message, hint=hint)


@dataclass(frozen=True, slots=True)
class RecordProblem:
    """One fault in a table of records.

    Attributes:
        row: Position of the record in the data, counted from 0.
        column: Column that holds the fault, or None when no single one does.
        code: Kind of fault. ``"missing_id"``, ``"repeated_id"``,
            ``"empty_name"`` and ``"invalid_value"`` concern the record itself.
            ``"not_found"``, ``"ambiguous"``, ``"invalid_key"``, ``"id_in_use"`` and
            ``"conflicting_values"`` concern a record that ``augment()`` cannot add.
        message: Description for a person. Its wording can change.
        same_as: For ``"repeated_id"``, the row that holds the ID already, and for
            ``"conflicting_values"`` the first row for the same entity.
    """

    row: int
    column: str | None
    code: Literal[
        "missing_id",
        "repeated_id",
        "empty_name",
        "invalid_value",
        "not_found",
        "ambiguous",
        "invalid_key",
        "id_in_use",
        "conflicting_values",
    ]
    message: str
    same_as: int | None = None


# What the message calls several problems of one kind.
_PROBLEM_NOUNS = {
    "missing_id": "missing IDs",
    "repeated_id": "repeated IDs",
    "empty_name": "empty names",
    "invalid_value": "invalid values or rows",
    "not_found": "records that match no entity",
    "ambiguous": "records that match several entities",
    "invalid_key": "records without a usable link key",
    "id_in_use": "records with the ID of a loaded entity",
    "conflicting_values": "records that disagree about a loaded entity",
}
# The message of one such problem says no more than its kind.
_TOLD_BY_KIND = frozenset({"missing_id", "empty_name"})
_LISTED_KINDS = 10
_LISTED_ROWS = 5


class RecordsError(ValueError, ResolverError):
    """A table has records that ``from_records()`` or ``augment()`` cannot use.

    The message counts the problems of each kind and gives the first records.
    ``problems`` holds them all.

    Attributes:
        problems: Every problem found, in record order. A check that needs valid
            records runs once an earlier one passes: rows that cannot be read come
            first, ``augment()`` links rows once every value is valid, and a recipe
            looks for missing IDs before invalid values.
        table: Name of the recipe input, or None outside a recipe.
    """

    code = "invalid_records"

    def __init__(
        self,
        problems: Sequence[RecordProblem],
        *,
        table: str | None = None,
    ) -> None:
        self.problems = tuple(problems)
        self.table = table
        kinds: dict[tuple[str, str | None], list[RecordProblem]] = {}
        for problem in self.problems:
            kinds.setdefault((problem.code, problem.column), []).append(problem)
        largest = sorted(kinds.values(), key=len, reverse=True)
        lines = [_describe_kind(kind) for kind in largest[:_LISTED_KINDS]]
        if (left := len(largest) - _LISTED_KINDS) > 0:
            hidden = Counter(
                problem.code for kind in largest[-left:] for problem in kind
            )
            others = [f"{_PROBLEM_NOUNS[code]} ({n})" for code, n in hidden.items()]
            lines.append(f"and {hidden.total()} more: {', '.join(others)}")
        count = len(self.problems)
        header = f"{count} {'problem' if count == 1 else 'problems'} in the records"
        if table is not None:
            header += f" of input {table!r}"
        hint = (
            "records are counted from 0, as in df.iloc, without the header of a file. "
            "All problems are in .problems."
        )
        if any(problem.code == "repeated_id" for problem in self.problems):
            hint += (
                " To give one entity several names, use one record with a list in "
                "its alias column."
            )
        ResolverError.__init__(
            self, "\n".join([f"{header}:", *(f"  {line}" for line in lines)]), hint=hint
        )


def _describe_kind(problems: Sequence[RecordProblem]) -> str:
    """Describe the problems that share a code and a column."""
    first = problems[0]
    if len(problems) == 1:
        return f"record {first.row}: {first.message}"
    text = f"{len(problems)} {_PROBLEM_NOUNS[first.code]}"
    if first.column is not None:
        text += f" in {first.column!r}"
    rows = [
        str(problem.row)
        if problem.same_as is None
        else f"{problem.row} (same as {problem.same_as})"
        for problem in problems[:_LISTED_ROWS]
    ]
    more = ", ..." if len(problems) > _LISTED_ROWS else ""
    text += f": records {', '.join(rows)}{more}"
    if first.code in _TOLD_BY_KIND:
        return text
    return f"{text}{' ' if more else '. '}Record {first.row}: {first.message}"


class OutputMissingError(ResolverError):
    """An entity (and the whole fallback chain) lacks the requested output.

    Raised by ``resolve()`` and ``snap()`` for one value, by ``bulk()`` with
    ``on_no_value="raise"``, and by ``Group.members`` when a member has no such code.

    Attributes:
        entity_id: The entity that lacked the output. For a group, the first one.
        requested: The output token that was requested (last in chain).
        available_codes: Code systems the entity does carry.
    """

    code = "output_missing"

    def __init__(
        self,
        *,
        entity_id: str,
        requested: str,
        available_codes: list[str],
        hint: str | None = None,
        message: str | None = None,
    ) -> None:
        self.entity_id = entity_id
        self.requested = requested
        self.available_codes = available_codes
        if hint is None and available_codes:
            hint = f"entity has: {available_codes}"
        ResolverError.__init__(
            self,
            message or f"entity {entity_id!r} has no output for {requested!r}",
            hint=hint,
        )


def _resolution_error(text: str, result: ResolutionResult) -> ResolutionError:
    """Build the error for a result that is neither resolved nor ambiguous."""
    if ReasonCode.TIMEOUT in result.reasons:
        return ResolutionTimeoutError(
            f"the lookup of {text!r} ran out of time",
            hint=" ".join(result._applied_rules) or None,
        )
    message = (
        f"Resolution error for {text!r}: reasons={[r.value for r in result.reasons]}"
    )
    answers = result._capability_answers
    if answers is not None and ReasonCode.CAPABILITY_FAILED in result.reasons:
        message += f" from the capability {answers.failed!r}"
    error = ResolutionError(
        status=result.status,
        candidates=list(result.candidates),
        message=message,
        hint=_capability_hint(result),
    )
    if result._cause is not None:
        error.__cause__ = result._cause.error
    return error


def _ambiguous_error(result: ResolutionResult) -> AmbiguousResolutionError:
    """Build the error for an ambiguous result."""
    return AmbiguousResolutionError(
        candidates=list(result.candidates), hint=_capability_hint(result)
    )


def _capability_hint(result: ResolutionResult) -> str | None:
    """Advise on a result that a custom capability caused, or return None."""
    answers = result._capability_answers
    if answers is None:
        return None
    if ReasonCode.CAPABILITY_FAILED in result.reasons:
        why = f" ({answers.failure})" if answers.failure else ""
        log = "; the exception that it raised is in the log" if answers.cause else ""
        return f"the capability {answers.failed!r} failed{why}{log}"
    lines = answers.describe()
    said = ", ".join(lines[:3]) + (", ..." if len(lines) > 3 else "")
    if ReasonCode.CAPABILITY_UNKNOWN_ENTITY in result.reasons:
        return " ".join(
            [
                "a capability named an entity that is not in the loaded data, or not in "
                f"the domain of its ForDomain. Check the answers ({said}).",
                *result._applied_rules,
            ]
        )
    if ReasonCode.CAPABILITY_REJECTED in result.reasons:
        return f"a capability rejected the text or its candidates ({said})"
    if ReasonCode.CAPABILITY_CONFLICT in result.reasons:
        return " ".join(
            [
                f"capabilities answered ({said}). An answer missing from .candidates is "
                "not in the loaded data, not in the domain of its ForDomain, or excluded "
                "by the filters, so check it. Otherwise select an entity_id from "
                ".candidates.",
                *result._applied_rules,
            ]
        )
    return None
