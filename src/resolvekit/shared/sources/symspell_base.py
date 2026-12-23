"""Shared SymSpell-based typo-tolerant source implementation.

Provides typo correction using SymSpell dictionary lookup.
The index is built lazily on first use so resolver construction stays fast;
most queries hit exact-code/exact-name/FTS tiers and never need SymSpell.
"""

import contextlib
import hashlib
import json
import logging
import os
import sys
import threading
import time
import uuid
import warnings
import weakref
from collections.abc import Callable, Generator, Iterable, Iterator
from functools import cache
from importlib import import_module
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _pkg_version
from pathlib import Path
from typing import Any, cast

from rapidfuzz.distance import OSA

from resolvekit.core._retrieval_health import record_retrieval_failure
from resolvekit.core._warmup import in_background_warmup
from resolvekit.core.catalogue.inputs import observed_artifact
from resolvekit.core.config import get_cache_dir
from resolvekit.core.datapack import ArtifactFile
from resolvekit.core.engine import CandidateSource
from resolvekit.core.explain.helpers import emit_candidate_evidence
from resolvekit.core.model import (
    CandidateEvidence,
    GenerationContext,
)
from resolvekit.core.store import EntityStore
from resolvekit.shared.sources._symspell_cache import (
    read_authenticated_cache,
    write_authenticated_cache,
)

logger = logging.getLogger(__name__)

# SymSpell scoring constants
SYMSPELL_BASE_SCORE = 0.9
SYMSPELL_DISTANCE_PENALTY = 0.15
SYMSPELL_MIN_SCORE = 0.5

# Queries this short get a tighter edit-distance bound: two edits in a ≤6-char
# string rewrite a third of it, which surfaces unrelated short names as
# candidates ("paris" → "moris"/Mauritius at distance 2) rather than fixing
# typos. Longer queries keep the source's configured max distance.
SYMSPELL_SHORT_QUERY_MAX_LENGTH = 6
SYMSPELL_SHORT_QUERY_MAX_DISTANCE = 1

# A name of this many letters or fewer is an abbreviation ("usa", "drc"). One or two
# edits turn an unrelated acronym into it, so correction never leads to one.
ABBREVIATION_MAX_LENGTH = 3

# Latin, Greek and Cyrillic come before this character. Many other scripts write
# whole names in two or three characters, such as Qatar in Arabic or Japan in Kanji.
_FIRST_UNCHECKED_CHAR = "\u0530"

# With an entity-type filter or scope, at most this multiple of the candidate budget in
# suggestions is looked up, so a query with no eligible spelling stops early.
SYMSPELL_TYPED_SUGGESTION_MULTIPLE = 4

# Temp cache files older than this are presumed leaked by a crashed writer and
# safe to reap; live builds finish in seconds.
_STALE_TMP_AGE_SECONDS = 3600.0

# How long a background build works before it pauses, and how long each pause
# lasts. Pauses shorter than the work between them would leave other threads waiting
# most of the time.
_PACE_SECONDS = 0.001

# Reading the names of a store with more of them than this delays a query too much.
# The check that needs them then waits until it has been worth it this many times.
_QUICK_CHECK_NAMES = 20_000
_CHECK_AFTER_COMPOUNDS = 200

# What the compiled cache records about the names of a store.
_COVERED = b"covered"
_NOT_COVERED = b"not covered"

# Live sources needing their build lock re-initialized in a forked child.
_LIVE_SOURCES: "weakref.WeakSet[SymSpellSource]" = weakref.WeakSet()


def _reset_sources_after_fork() -> None:
    """Re-initialize build locks (and in-flight build state) in a forked child.

    A fork can happen while another thread — typically the resolver's
    background warm-up — holds a source's build lock.  The child would inherit
    a permanently-held lock and deadlock on its first query that reaches the
    source.  Fresh locks fix that.  Sources whose build was in flight at fork
    time are reset to unbuilt so the child rebuilds from scratch instead of
    reading a half-built index; fully built indexes are immutable and kept.
    """
    for source in list(_LIVE_SOURCES):
        source._build_lock = threading.Lock()
        source._wanted = threading.Event()
        if not source._built:
            source._build_attempted = False
            source._sym_spell = None


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reset_sources_after_fork)


def _load_symspell_class() -> Any | None:
    """Load resolvekit's SymSpell index at runtime, if symspellpy is installed."""
    try:
        return import_module("resolvekit.shared.sources._symspell_index").SymSpellIndex
    except ImportError:
        return None


@cache
def _symspell_verbosity() -> Any:
    return import_module("symspellpy").Verbosity


def _load_symspell_verbosity() -> Any | None:
    """Load the optional SymSpell verbosity enum at runtime."""
    try:
        return _symspell_verbosity()
    except ImportError:
        return None


def _paced(
    items: Iterable[str], *, wanted: threading.Event, pause: float
) -> Iterator[str]:
    """Yield *items*, pausing after each short stretch of work until *wanted* is set.

    Indexing is pure Python and holds the GIL. A query that reads SQLite rows
    releases the GIL at every row and would wait up to a switch interval (5 ms)
    each time to get it back.
    """
    resume = time.perf_counter() + _PACE_SECONDS
    for item in items:
        if time.perf_counter() >= resume and not wanted.is_set():
            wanted.wait(pause)
            resume = time.perf_counter() + _PACE_SECONDS
        yield item


def _symspell_warns_on_bad_counts() -> bool:
    """Whether symspellpy warns when it skips a malformed count, as 6.9 and later do.

    Earlier versions skip it silently. A warning there would abort the build in
    a process that turns warnings into errors.
    """
    major, minor = _pkg_version("symspellpy").split(".")[:2]
    return (int(major), int(minor)) >= (6, 9)


def _add_entry(words: dict[str, int], term: str, count: int) -> None:
    """Add to the count of *term*, as symspellpy's ``create_dictionary_entry`` does."""
    if count > 0:
        words[term] = min(words.get(term, 0) + count, sys.maxsize)


def corrects_to_abbreviation(text_norm: str, corrected: str) -> bool:
    """Tell whether correcting *text_norm* gives the letters of an abbreviation.

    A leading "the", periods and spaces do not count, so "theu.s.a" may still
    become "the u.s.a.". Neither does a query that already ends with the
    abbreviation, as "teh usa" does.
    """
    letters = corrected.removeprefix("the ").replace(".", "").replace(" ", "")
    query = text_norm.replace(".", "")
    return (
        len(letters) <= ABBREVIATION_MAX_LENGTH
        and query.replace(" ", "") not in (letters, f"the{letters}")
        and query.split()[-1:] != [letters]
        and all(char < _FIRST_UNCHECKED_CHAR for char in letters)
    )


def is_scoped(ctx: GenerationContext) -> bool:
    """Tell whether the caller gave the entity types or the candidates."""
    return bool(ctx.context.entity_types) or ctx.allowed_entity_ids is not None


def max_correction_distance(text: str, limit: int) -> int:
    """Return how many edits a correction of *text* may have, at most *limit*."""
    if len(text) <= SYMSPELL_SHORT_QUERY_MAX_LENGTH:
        return min(limit, SYMSPELL_SHORT_QUERY_MAX_DISTANCE)
    return limit


def _by_prominence(
    entity_ids: list[str], store: EntityStore
) -> tuple[list[str], list[float]]:
    """Order same-name owners by prominence, so a cut keeps the likeliest."""
    entities = store.bulk_get_entities(entity_ids)

    def prominence(entity_id: str) -> float:
        entity = entities.get(entity_id)
        value = entity.attributes.get("prominence") if entity is not None else None
        # Matches the neutral value the feature extractors use when it is missing.
        return float(value) if isinstance(value, int | float) else 0.5

    ordered = sorted(entity_ids, key=lambda eid: (-prominence(eid), eid))
    return ordered, [prominence(entity_id) for entity_id in ordered]


class SymSpellSource(CandidateSource):
    """SymSpell-based typo correction source.

    Uses a pre-built dictionary of names for fast edit-distance correction.
    Falls back gracefully if dictionary unavailable or symspellpy not installed.

    The SymSpell index is built **lazily** on the first query that reaches
    this source.  Construction is guarded by a per-instance lock so concurrent
    first queries (if the resolver is shared across threads) never double-build.
    Most resolutions terminate at exact-code/exact-name/FTS tiers and never
    trigger the build at all.

    Configurable parameters:
    - name: Source name for tracing
    - domain: Domain pack ID this source supports
    - dictionary_path: Path to SymSpell dictionary file
    - max_edit_distance: Maximum edit distance for corrections (default: 2)
    - prefix_length: Prefix length for SymSpell index (default: 7)
    - min_query_length: Minimum query length to process (default: 3)
    - matched_field: Field name for evidence (default: "symspell")
    - name_kinds: Set of name kinds to search (default: None = all)
    - use_compiled_cache: Cache the built index as an authenticated local file
      under the resolvekit cache dir; intended for large dictionaries where the
      text build is expensive.  Keyed on symspellpy version, build params, and
      source-file fingerprints so stale entries are evicted automatically.

    Subclasses can override:
    - _generate_fallback: Called when SymSpell is unavailable
    """

    def __init__(
        self,
        name: str,
        domain: str,
        dictionary_path: str | None = None,
        max_edit_distance: int = 2,
        prefix_length: int = 7,
        min_query_length: int = 3,
        matched_field: str = "symspell",
        name_kinds: set[str] | None = None,
        *,
        use_compiled_cache: bool = False,
    ) -> None:
        """Create a SymSpell source.

        The dictionary is NOT loaded here; it is loaded on first use.

        Args:
            name: Unique name for this source
            domain: Domain pack ID this source supports
            dictionary_path: Path to SymSpell dictionary file
            max_edit_distance: Maximum edit distance for corrections
            prefix_length: Prefix length for SymSpell index
            min_query_length: Minimum query length to process
            matched_field: Field name for evidence
            name_kinds: Set of name kinds to search when looking up corrected terms
            use_compiled_cache: Cache the built index as an authenticated
                local file under the resolvekit cache dir.  Intended for large
                dictionaries where the text build is expensive.
        """
        self._name = name
        self._domain = domain
        self._dict_path = dictionary_path
        # Additional dictionary paths queued via load_additional_dictionary()
        # before the index has been built.  Kept after the build so a rebuild
        # (load_dictionary() reset, after-fork reset) covers the full set.
        self._extra_dict_paths: list[str] = []
        self._max_edit = max_edit_distance
        self._prefix_len = prefix_length
        self._min_query_length = min_query_length
        self._matched_field = matched_field
        self._name_kinds = name_kinds
        self._use_compiled_cache = use_compiled_cache
        # _sym_spell is None until the first query that needs it.
        self._observed_dicts: dict[str, ArtifactFile] = {}
        if dictionary_path is not None:
            self._observe_dictionary(dictionary_path)
        self._sym_spell: Any | None = None
        # Guards the one-time lazy build.
        self._build_lock = threading.Lock()
        # Set by the first caller that needs the index now. A background build
        # gives way to other threads until then.
        self._wanted = threading.Event()
        # _build_attempted: set True inside the lock once a build attempt starts
        # (success or failure).  Prevents retries; callers that see _sym_spell=None
        # after a failed build degrade gracefully via the None-guard in generate().
        self._build_attempted = False
        # _built: set True inside the lock ONLY after _do_build() (or the
        # share_symspell_from borrow) completes successfully.  This is the flag
        # guarding the lock-free fast-path so no thread ever observes a half-built
        # index.
        self._built = False
        # Whether the index has every name of a store: see _covers().
        self._coverage: weakref.WeakKeyDictionary[EntityStore, bool | None] = (
            weakref.WeakKeyDictionary()
        )
        # Lookups that a check of a large store's names would have saved.
        self._compound_lookups = 0
        # Registered for the after-fork lock reset (see _reset_sources_after_fork).
        _LIVE_SOURCES.add(self)

    # ------------------------------------------------------------------
    # Lazy build
    # ------------------------------------------------------------------

    def warm(self) -> None:
        """Build the SymSpell index now instead of on first query.

        Idempotent and thread-safe.  Overrides a no-op ``warm()`` on
        ``CandidateSource`` so callers can pre-warm expensive indexes.
        """
        self._ensure_built()

    def share_symspell_from(self, provider: "SymSpellSource") -> None:
        """Share the SymSpell instance from *provider* instead of building one.

        After this call, ``_ensure_built()`` will trigger *provider*'s lazy
        build and then borrow its ``_sym_spell`` instance.  The two sources
        share one in-memory index (no duplication).

        Raises ``ValueError`` if the index has already been built on this source.
        """
        if self._build_attempted:
            raise ValueError(
                "share_symspell_from() called after the index was already built"
            )
        self._symspell_provider: SymSpellSource | None = provider

    def _ensure_built(self) -> None:
        """Build the SymSpell index if it hasn't been built yet.

        Double-checked locking: cheap lock-free fast-path once the index is
        fully built (``_built=True``).  The flag is set inside the lock ONLY
        after a successful build so no thread ever sees a half-built index.

        Failure handling: if ``_do_build()`` raises, ``_build_attempted`` is
        set True (preventing retries) but ``_built`` stays False.  Callers
        that reach this source after a failed build see ``_sym_spell=None``
        and fall through to the graceful no-index path.

        When a provider is set (via ``share_symspell_from``), the provider
        builds first and this source borrows its instance.
        """
        if self._built:
            return
        provider = getattr(self, "_symspell_provider", None)
        if not in_background_warmup():
            # Set before taking the lock, which a background build may hold.
            self._wanted.set()
            if provider is not None:
                provider._wanted.set()
        with self._build_lock:
            if self._built:
                return
            if self._build_attempted:
                # A previous attempt failed; degrade without retrying.
                record_retrieval_failure()
                return
            self._build_attempted = True
            if provider is not None:
                # Delegate to the provider; share its live instance.
                provider._ensure_built()
                self._sym_spell = provider._sym_spell
                # A shared provider can still be in the failed-build state.
                self._built = provider._built
            else:
                try:
                    self._do_build()
                except Exception:
                    for file in self._observed_dicts.values():
                        file.mark_unverifiable()
                    raise
                # Mark built only after _do_build() returns without raising.
                self._built = True

    def _do_build(self) -> None:
        """Actually construct the SymSpell instance and load all queued dicts."""
        all_paths: list[str] = []
        if self._dict_path:
            all_paths.append(self._dict_path)
        # Keep _extra_dict_paths intact (not drained): an after-fork reset or a
        # load_dictionary() reset must rebuild with the full path set.
        all_paths.extend(self._extra_dict_paths)

        if not all_paths:
            return

        symspell_class = _load_symspell_class()
        if symspell_class is None:
            for file in self._observed_dicts.values():
                file.mark_unverifiable()
            return

        files = self._dictionary_inputs(all_paths)
        for file in files:
            if file is not None:
                file.assert_unchanged()
        fully_observed = all(raw in self._observed_dicts for raw in all_paths)
        partially_observed = bool(self._observed_dicts) and not fully_observed
        if partially_observed:
            for file in self._observed_dicts.values():
                file.mark_unverifiable()
        digest = (
            self._compiled_cache_key(files)
            if self._use_compiled_cache and not partially_observed
            else None
        )
        if digest is not None and self._try_load_from_cache(symspell_class, digest):
            try:
                for file in files:
                    if file is not None:
                        file.assert_unchanged()
            except BaseException:
                self._sym_spell = None
                raise
            return

        t0 = time.perf_counter()
        words: dict[str, int] = {}
        for file in files:
            if file is not None:
                file.assert_unchanged()
                self._load_dictionary_from_path(file.path, words)
                file.assert_unchanged()
        index = self._new_index(symspell_class)
        index.load(words)
        index.cache_digest = digest
        self._sym_spell = index
        logger.debug(
            "SymSpell index built for '%s' (text build): %d paths, %.2fs",
            self._name,
            len(all_paths),
            time.perf_counter() - t0,
        )
        if digest is not None:
            self._save_to_cache(self._cache_path(digest))

    def _new_index(self, symspell_class: Any) -> Any:
        """Create an empty SymSpell index with this source's parameters."""
        return symspell_class(
            max_dictionary_edit_distance=self._max_edit,
            prefix_length=self._prefix_len,
        )

    def _observe_dictionary(self, path: str) -> None:
        if (file := observed_artifact(path)) is not None:
            self._observed_dicts[path] = file

    def _dictionary_inputs(self, paths: list[str]) -> list[ArtifactFile | None]:
        files = []
        for raw in paths:
            file = self._observed_dicts.get(raw)
            if file is None:
                # Standalone sources allow missing optional dictionaries.
                with contextlib.suppress(FileNotFoundError):
                    file = ArtifactFile.observe(Path(raw))
            files.append(file)
        return files

    def _compiled_cache_key(self, files: list[ArtifactFile | None]) -> str | None:
        """Key the local cache by ordered input bytes and build parameters."""
        try:
            symspell_version = _pkg_version("symspellpy")
        except PackageNotFoundError:
            return None
        payload = [
            4,  # Bump when changing how the index is laid out.
            "observed" if self._observed_dicts else "standalone",
            [type(self).__module__, type(self).__qualname__],
            symspell_version,
            sys.byteorder,
            self._max_edit,
            self._prefix_len,
            [file.digest if file is not None else None for file in files],
        ]
        return hashlib.sha256(json.dumps(payload).encode()).hexdigest()

    def _cache_path(self, digest: str) -> Path:
        return get_cache_dir() / "compiled" / f"symspell-{self._name}-{digest}.bin"

    def _try_load_from_cache(self, symspell_class: Any, digest: str) -> bool:
        """Load an authenticated local derivation or fall back to text."""
        try:
            payload = read_authenticated_cache(self._cache_path(digest))
            if payload is None:
                return False
            instance = self._new_index(symspell_class)
            instance.load_bytes(payload)
            instance.cache_digest = digest
        except FileNotFoundError:
            return False
        except Exception as exc:
            logger.debug(
                "SymSpell cache load failed for '%s' (will rebuild): %s",
                self._name,
                exc,
            )
            return False
        self._sym_spell = instance
        return True

    def _save_to_cache(self, cache_path: Path) -> None:
        """Persist the current SymSpell index to *cache_path* atomically.

        After a successful save, any OTHER ``symspell-<name>-*`` files in the same
        directory are removed (old keys from previous data versions, and the
        pickles of earlier releases), and temp files past a generous age threshold
        are reaped.
        """
        sym_spell = self._sym_spell
        if sym_spell is None:
            return
        if not self._write_cache(cache_path, sym_spell.to_bytes):
            return
        try:
            logger.debug(
                "SymSpell index for '%s' saved to cache: %s",
                self._name,
                cache_path,
            )
            # Evict stale keys for this source name.  Temp files are reaped
            # only past a generous age threshold so a concurrent writer's
            # in-flight temp file is never deleted under it.
            prefix = f"symspell-{self._name}-"
            now = time.time()
            for sibling in cache_path.parent.glob(f"{prefix}*"):
                if sibling == cache_path:
                    continue
                with contextlib.suppress(OSError):
                    if sibling.suffix in (".bin", ".pkl") or (
                        ".tmp." in sibling.name
                        and now - sibling.stat().st_mtime > _STALE_TMP_AGE_SECONDS
                    ):
                        sibling.unlink(missing_ok=True)
        except Exception as exc:
            logger.debug(
                "SymSpell cache clean-up failed for '%s' (non-fatal): %s",
                self._name,
                exc,
            )

    def _write_cache(self, path: Path, serialize: Callable[[], bytes]) -> bool:
        """Write an authenticated file atomically, and tell whether that worked.

        Uses a uniquely-named sibling temp file + os.replace so concurrent
        writers and readers never see a partial write.

        All save errors are caught and logged at DEBUG; a read-only or full
        cache dir must never break resolution — and never discard the
        successfully built in-memory index by propagating out of _do_build().
        """
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            # Unique per writer: two sources with the same name and key in one
            # process (each on its own warm thread) must never interleave
            # writes into a shared temp file.
            tmp_path = path.with_suffix(f".tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}")
            # Authenticate bytes returned from the in-memory builder. A
            # temporary file in the configurable cache is not a trusted input.
            return write_authenticated_cache(path, tmp_path, serialize)
        except Exception as exc:
            logger.debug(
                "SymSpell cache save failed for '%s' (non-fatal): %s",
                self._name,
                exc,
            )
            return False

    def _init_symspell(self) -> None:
        """No-op: kept for any subclasses that call super()._init_symspell()."""

    def _load_dictionary_from_path(self, path: Path, words: dict[str, int]) -> None:
        """Add a dictionary file to *words*, auto-detecting separator.

        Supports:
        - Tab-separated: term<TAB>frequency
        - Space-separated: term frequency (last token is numeric)
        - Single column: term (uses frequency=1)
        """
        # Read only first line to detect format (streaming, memory-safe)
        with open(path, encoding="utf-8") as f:
            first_line = f.readline()

        if "\t" in first_line:
            # Tab-separated: term<TAB>frequency
            with open(path, encoding="utf-8") as f:
                for number, line in enumerate(self._paced(f), 1):
                    fields = line.rstrip().split("\t")
                    if len(fields) < 2:
                        continue
                    try:
                        count = int(fields[1])
                    except ValueError:
                        count = None
                    if count is None or not -(2**63) <= count < 2**63:
                        if _symspell_warns_on_bad_counts():
                            warnings.warn(
                                f"{path}:{number}: skipped, the count is not a"
                                " 64-bit integer",
                                stacklevel=2,
                            )
                        continue
                    _add_entry(words, fields[0], count)
        elif self._is_space_delimited_with_count(first_line):
            # Space-separated: term count (last token is numeric)
            # Must use rsplit to handle multi-word terms like "world bank 123"
            self._load_space_delimited_dictionary(path, words)
        else:
            # Single column dictionary - create entries with default frequency
            with open(path, encoding="utf-8") as f:
                for line in self._paced(f):
                    term = line.strip()
                    if term:
                        _add_entry(words, term, 1)

    def _paced(self, lines: Iterable[str]) -> Iterable[str]:
        """Yield *lines*, pausing in a background build until the index is wanted."""
        if not in_background_warmup():
            return lines
        return _paced(lines, wanted=self._wanted, pause=_PACE_SECONDS)

    def _is_space_delimited_with_count(self, line: str) -> bool:
        """Check if line appears to be space-delimited with numeric count."""
        parts = line.strip().split()
        if len(parts) >= 2:
            try:
                int(parts[-1])
                return True
            except ValueError:
                pass
        return False

    def _load_space_delimited_dictionary(
        self, path: Path, words: dict[str, int]
    ) -> None:
        """Load space-delimited dictionary where last token is frequency."""
        with open(path, encoding="utf-8") as f:
            for raw_line in self._paced(f):
                line = raw_line.strip()
                if not line:
                    continue
                parts = line.rsplit(maxsplit=1)
                if len(parts) == 2:
                    term, count_str = parts
                    try:
                        count = int(count_str)
                        _add_entry(words, term, count)
                    except ValueError:
                        # Not a valid count, treat as single-column
                        _add_entry(words, line, 1)
                else:
                    # Single word, no count
                    _add_entry(words, line, 1)

    def _load_into_live_index(self, dict_path: str) -> None:
        path = Path(dict_path)
        if self._sym_spell is not None and path.exists():
            words = self._sym_spell.words
            self._load_dictionary_from_path(path, words)
            self._sym_spell.load(words)
            self._coverage = weakref.WeakKeyDictionary()

    def load_dictionary(self, dict_path: str) -> None:
        """Replace the primary dictionary path.

        If the index has already been built (first query has happened), the
        new dictionary is loaded immediately into the live instance.
        Otherwise the path is queued for the next lazy build.

        Args:
            dict_path: Path to symspell dictionary file
        """
        if self._built and self._sym_spell is not None:
            # Already built — load immediately into the live instance.
            self._load_into_live_index(dict_path)
        else:
            # Not yet built — replace the primary path; extra paths stay.
            self._dict_path = dict_path
            self._observe_dictionary(dict_path)
            # Reset so the next _ensure_built() triggers a fresh build.
            with self._build_lock:
                self._build_attempted = False
                self._built = False
                self._sym_spell = None
                self._coverage = weakref.WeakKeyDictionary()

    def load_additional_dictionary(self, dict_path: str) -> None:
        """Queue an additional dictionary file for merging.

        If the index has already been built, the new dictionary is loaded
        immediately.  Otherwise the path is queued to be merged during the
        lazy build triggered by the first query.

        Args:
            dict_path: Path to an additional symspell dictionary file
        """
        if self._built and self._sym_spell is not None:
            # Already built — load immediately.
            self._load_into_live_index(dict_path)
        else:
            # Queue for lazy build.
            self._extra_dict_paths.append(dict_path)
            self._observe_dictionary(dict_path)

    @property
    def name(self) -> str:
        return self._name

    def supports(self, domain_pack_id: str) -> bool:
        return domain_pack_id == self._domain

    def spelling_suggestions(
        self, text: str, *, max_edit_distance: int | None = None
    ) -> list[Any]:
        """Return SymSpell suggestions for *text*, or [] if unavailable.

        Public interface used by the runner to produce ``DID_YOU_MEAN`` hints
        without reaching into the source's internal dictionary.
        Triggers the lazy build on first call.
        """
        self._ensure_built()
        if self._sym_spell is None:
            return []
        verbosity = _load_symspell_verbosity()
        if verbosity is None:
            return []
        distance = self._max_edit if max_edit_distance is None else max_edit_distance
        try:
            return list(
                self._sym_spell.lookup(
                    text, verbosity.CLOSEST, max_edit_distance=distance
                )
            )
        except Exception:
            return []

    def generate(self, ctx: GenerationContext) -> list[CandidateEvidence]:
        text_norm = ctx.text_norm

        if len(text_norm) < self._min_query_length:
            return []

        deadline = ctx.deadline
        if deadline is not None and time.monotonic() >= deadline:
            return []

        # Trigger the lazy build on first query that reaches this source.
        self._ensure_built()

        # Use SymSpell if available, otherwise try fallback
        if self._sym_spell is not None:
            evidence = self._generate_with_symspell(
                text_norm,
                ctx.store,
                ctx.budget,
                deadline=deadline,
                entity_types=ctx.context.entity_types
                if self._domain == "org"
                else None,
                retain_eligible=ctx.retain_eligible
                if ctx.has_retrieval_scope or ctx.allowed_entity_ids is not None
                else None,
                exhaustive=ctx.allowed_entity_ids is not None,
                mark_incomplete=ctx.mark_incomplete,
                scoped=is_scoped(ctx),
            )
        else:
            evidence = self._generate_fallback(text_norm, ctx.store, ctx.budget)
            if not evidence:
                emit_candidate_evidence(
                    ctx.trace,
                    self.name,
                    (),
                    query=text_norm,
                    reason="no_symspell",
                )
                return []

        emit_candidate_evidence(
            ctx.trace,
            self.name,
            evidence,
            query=text_norm,
        )

        return evidence

    def _owners(
        self, text_norm: str, corrected: str, store: EntityStore, *, scoped: bool
    ) -> list[str]:
        """Return the entities that correcting *text_norm* to *corrected* may find.

        An abbreviation finds an entity only when the query is the start of one of
        its names, as "swed" is for Sweden. With *scoped*, the caller has given the
        entity types or the candidates, and one edit is accepted too.
        """
        entity_ids = store.lookup_name_exact(corrected, name_kinds=self._name_kinds)
        if not entity_ids or not corrects_to_abbreviation(text_norm, corrected):
            return entity_ids
        if scoped and OSA.distance(text_norm, corrected) <= 1:
            return entity_ids
        entities = store.bulk_get_entities(entity_ids)
        return [
            eid
            for eid in entity_ids
            if eid in entities
            and any(
                name.value_norm.startswith(text_norm) for name in entities[eid].names
            )
        ]

    def _process_suggestion(
        self,
        *,
        corrected: str,
        edit_distance: int,
        entity_id: str,
        text_norm: str,
        rank: int,
    ) -> list[CandidateEvidence]:
        """Build evidence record(s) for one (corrected term → entity_id) pair.

        Base emits a single record. Subclasses override to stamp tiers / add
        signals / emit synthetic promotion records.
        """
        score = max(
            SYMSPELL_MIN_SCORE,
            SYMSPELL_BASE_SCORE - (edit_distance * SYMSPELL_DISTANCE_PENALTY),
        )
        return [
            CandidateEvidence(
                entity_id=entity_id,
                source_name=self.name,
                raw_score=score,
                rank=rank,
                matched_field=self._matched_field,
                matched_value=corrected,
            )
        ]

    def _suggestions_to_evidence(
        self,
        suggestions: list,
        text_norm: str,
        store: EntityStore,
        budget: int,
        start_rank: int,
        deadline: float | None = None,
        entity_types: frozenset[str] | None = None,
        retain_eligible: Callable[[list[str]], list[str]] | None = None,
        mark_incomplete: Callable[[], None] | None = None,
        scoped: bool = False,
    ) -> tuple[list[CandidateEvidence], int]:
        """Convert SymSpell suggestions into candidate evidence.

        Deadline checks are cooperative — they occur between iterations, not
        within a single SymSpell lookup call. A blocking C-level lookup cannot
        be preempted mid-call.

        Returns:
            Tuple of (evidence list, final rank counter).
        """
        evidence: list[CandidateEvidence] = []
        rank = start_rank
        closest_eligible: int | None = None
        for i, suggestion in enumerate(suggestions):
            if i % 4 == 0 and deadline is not None and time.monotonic() >= deadline:
                break
            corrected = suggestion.term
            edit_distance = suggestion.distance
            # SymSpell ALL is distance-sorted. Once a tier has eligible
            # suggestions, farther spellings should not compete with them.
            if closest_eligible is not None and edit_distance > closest_eligible:
                break
            if corrected == text_norm:
                continue
            if edit_distance > max_correction_distance(text_norm, self._max_edit):
                continue
            entity_ids = self._owners(text_norm, corrected, store, scoped=scoped)
            # Only owners inside the caller's scope consume the budget.
            if retain_eligible is not None:
                entity_ids = retain_eligible(entity_ids)
            if entity_types:
                # The closest spelling may belong exclusively to another
                # organization type. Only eligible IDs consume this budget.
                entities = store.bulk_get_entities(entity_ids)
                entity_ids = [
                    eid
                    for eid in entity_ids
                    if eid in entities and entities[eid].entity_type in entity_types
                ]
                if entity_ids:
                    closest_eligible = edit_distance
            room = budget - rank
            if len(entity_ids) > room:
                entity_ids, prominence = _by_prominence(entity_ids, store)
                # An owner cut off here matters only if it ties the leader.
                if mark_incomplete is not None and prominence[room] == prominence[0]:
                    mark_incomplete()
            for entity_id in entity_ids:
                rank += 1
                evidence.extend(
                    self._process_suggestion(
                        corrected=corrected,
                        edit_distance=edit_distance,
                        entity_id=entity_id,
                        text_norm=text_norm,
                        rank=rank,
                    )
                )
                if rank >= budget:
                    break
            if rank >= budget:
                break
        return evidence, rank

    def _covers(self, store: EntityStore, deadline: float | None = None) -> bool:
        """Tell whether the index has every name in *store*, checked once per store.

        A store that can gain names or cannot list them, such as a custom one, is
        not covered. A large store counts as not covered until enough queries have
        asked, and until one without a *deadline* has checked it, because reading
        its names takes long. The compiled cache keeps the answer for the next
        process.
        """
        index = self._sym_spell
        if index is None or not getattr(store, "_rows_are_fixed", False):
            return False
        # A dictionary loaded meanwhile replaces this, so an old answer is not kept.
        coverage = self._coverage
        try:
            if store not in coverage:
                coverage[store] = self._read_coverage(store)
            covered = coverage[store]
        except TypeError:  # The store has no hash or allows no weak reference.
            return False
        if covered is not None:
            return covered
        if index.word_count > _QUICK_CHECK_NAMES:
            self._compound_lookups += 1
            if deadline is not None or self._compound_lookups <= _CHECK_AFTER_COMPOUNDS:
                return False
        record = self._coverage_path(store)
        try:
            rows = cast(Generator[tuple[str, str]], store.iter_names())
            # Close on an early exit too, because the iterator holds a connection.
            with contextlib.closing(rows):
                covered = index.has_all(name for name, _ in rows)
        except NotImplementedError:
            covered = False
        except Exception:
            # It may work next time, so do not keep the answer.
            logger.debug(
                "SymSpell source '%s' could not read the store's names",
                self.name,
                exc_info=True,
            )
            return False
        coverage[store] = covered
        # A dictionary loaded meanwhile has cleared the digest that the path needs.
        if record is not None and record == self._coverage_path(store):
            answer = _COVERED if covered else _NOT_COVERED
            self._write_cache(record, lambda: answer)
        return covered

    def _coverage_path(self, store: EntityStore) -> Path | None:
        """Return where the answer is cached for these exact names and this index."""
        digest = self._sym_spell and self._sym_spell.cache_digest
        snapshot = getattr(store, "_snapshot", None)
        if not digest or snapshot is None:
            return None
        # One digest, because two would make the path too long for Windows.
        both = hashlib.sha256(f"{digest} {snapshot.digest}".encode()).hexdigest()
        return self._cache_path(f"covers-{both}")

    def _read_coverage(self, store: EntityStore) -> bool | None:
        """Return the cached answer, or None without one."""
        path = self._coverage_path(store)
        try:
            answer = read_authenticated_cache(path) if path is not None else None
        except OSError:
            return None
        return {_COVERED: True, _NOT_COVERED: False}.get(answer or b"")

    def _generate_with_symspell(
        self,
        text_norm: str,
        store: EntityStore,
        budget: int,
        deadline: float | None = None,
        entity_types: frozenset[str] | None = None,
        retain_eligible: Callable[[list[str]], list[str]] | None = None,
        exhaustive: bool = False,
        mark_incomplete: Callable[[], None] | None = None,
        scoped: bool = False,
    ) -> list[CandidateEvidence]:
        """Generate candidates using SymSpell typo correction."""
        try:
            verbosity = _load_symspell_verbosity()
            if self._sym_spell is None or verbosity is None:
                return []

            evidence: list[CandidateEvidence] = []

            suggestions = self._sym_spell.lookup(
                text_norm,
                verbosity.ALL if exhaustive else verbosity.CLOSEST,
                max_edit_distance=self._max_edit,
            )

            # A type filter or scope can reject whole suggestions, so look past
            # the first `budget` of them, but cap the store lookups at a multiple.
            # A caller's own ID list is searched in full.
            considered = budget * SYMSPELL_TYPED_SUGGESTION_MULTIPLE
            if exhaustive:
                pool = suggestions
            elif entity_types or retain_eligible is not None:
                pool = suggestions[:considered]
            else:
                pool = suggestions[:budget]
            evidence, rank = self._suggestions_to_evidence(
                pool,
                text_norm,
                store,
                budget,
                0,
                deadline=deadline,
                entity_types=entity_types,
                retain_eligible=retain_eligible,
                mark_incomplete=mark_incomplete,
                scoped=scoped,
            )

            # CLOSEST returns only the nearest distance tier. When the type
            # filter rejects all of it, widen to farther tiers. ALL costs
            # several times more than CLOSEST, so it runs only on that miss.
            if entity_types and not exhaustive and not evidence:
                nearest = suggestions[0].distance if suggestions else -1
                farther = [
                    s
                    for s in self._sym_spell.lookup(
                        text_norm,
                        verbosity.ALL,
                        max_edit_distance=self._max_edit,
                    )
                    if s.distance > nearest
                ]
                evidence, rank = self._suggestions_to_evidence(
                    farther[:considered],
                    text_norm,
                    store,
                    budget,
                    rank,
                    deadline=deadline,
                    entity_types=entity_types,
                    retain_eligible=retain_eligible,
                    mark_incomplete=mark_incomplete,
                    scoped=scoped,
                )

            # Fallback: for multi-word queries where lookup() found nothing,
            # try lookup_compound() which corrects each word independently.
            # Its result counts only if it is a stored name within max_edit of the
            # query. If the index has every stored name, lookup() finds any such name.
            if (
                not evidence
                and " " in text_norm
                and (suggestions or not self._covers(store, deadline))
            ):
                lookup_compound = getattr(self._sym_spell, "lookup_compound", None)
                if lookup_compound is not None:
                    try:
                        compound_suggestions = lookup_compound(
                            text_norm, max_edit_distance=self._max_edit
                        )
                        compound_ev, rank = self._suggestions_to_evidence(
                            compound_suggestions
                            if exhaustive
                            else compound_suggestions[:budget],
                            text_norm,
                            store,
                            budget,
                            rank,
                            deadline=deadline,
                            entity_types=entity_types,
                            retain_eligible=retain_eligible,
                            mark_incomplete=mark_incomplete,
                            scoped=scoped,
                        )
                        evidence.extend(compound_ev)
                    except Exception as e:
                        record_retrieval_failure()
                        logger.debug(
                            "SymSpell lookup_compound failed for query '%s': %s",
                            text_norm,
                            e,
                        )

            return evidence

        except Exception as e:
            record_retrieval_failure()
            logger.warning(
                "SymSpell lookup failed for query '%s': %s",
                text_norm,
                e,
                exc_info=True,
            )
            return []

    def _generate_fallback(
        self, text_norm: str, store: EntityStore, budget: int
    ) -> list[CandidateEvidence]:
        """Fallback when SymSpell is unavailable.

        Override in subclasses to provide domain-specific fallback behavior.
        Default implementation returns empty list.
        """
        return []
