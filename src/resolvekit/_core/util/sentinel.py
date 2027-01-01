"""Sentinel blocklist for resolver short-circuit.

Inputs that normalize to a known placeholder/junk value (e.g. "unknown",
"n/a", "999") should never resolve to an entity.  They are blocked early,
before the pipeline runs, and return a NO_MATCH / SENTINEL_BLOCKED result.

The default blocklist targets:
- Common placeholder strings ("unknown", "none", "null", "n/a", ...)
- Keyboard-mash / obvious test strings ("qwerty", "test", ...)
- Pure punctuation / separator sequences ("---", "...", "###", "????")
- Junk digit strings ("000", "999", "00", "9999")

What is explicitly NOT blocked:
- ISO country codes ("US", "DE")
- Short but real names ("Mali", "Chad", "Niue", "Oman", "Iran")

Matching is performed on the casefold-stripped form so "Unknown",
" unknown ", "UNKNOWN" all hit without extra entries.
"""

from __future__ import annotations

from functools import cached_property

# Normalized forms (casefold and strip). ``SentinelBlocklist`` can extend or
# replace them.
_DEFAULT_BLOCKED: frozenset[str] = frozenset(
    {
        # Generic placeholders
        "unknown",
        "none",
        "null",
        "n/a",
        # Bare "na" is not blocked because it is the ISO 3166-1 alpha-2 code for
        # Namibia. "<NA>" is how pandas writes a missing value as text.
        "<na>",
        "n.a.",
        "n.a",
        "not applicable",
        "not available",
        "not set",
        "not defined",
        "not specified",
        "undefined",
        "unspecified",
        "unset",
        # Workflow placeholders
        "tbd",
        "tba",
        "tbc",
        "pending",
        "todo",
        "to do",
        # Generic / catch-all values
        "various",
        "other",
        "others",
        "misc",
        "miscellaneous",
        "worldwide",
        "international",
        # Test junk. Bare "foo", "bar" and "baz" are left out because short
        # strings can be real codes, such as BAR for Barbados.
        "test",
        "testing",
        "test string",
        "example",
        "sample",
        "placeholder",
        "dummy",
        "foo bar",
        "foobar",
        "lorem ipsum",
        "lorem",
        # Keyboard mash / gibberish
        "qwerty",
        "asdf",
        "asdfghjkl",
        "asdfgh",
        "zxcvbnm",
        "mnbvcxz",
        "lkjhgfdsa",
        "xkcd",
        # Empty-ish punctuation / separator strings
        "---",
        "--",
        "...",
        "..",
        "###",
        "****",
        "????",
        "!!!!",
        "////",
        "----",
        "====",
        "____",
        "~~~~",
    }
)

# Digit strings blocked on exact match. "001" to "998" stay open because they are
# ISO 3166-1 numeric codes.
_DEFAULT_BLOCKED_DIGITS: frozenset[str] = frozenset(
    {
        "0",
        "00",
        "000",
        "0000",
        "9999",
        "999",
        # "999" is also a real OECD region code (oecd:999). It is blocked on
        # purpose.
    }
)


class SentinelBlocklist:
    """Immutable set of normalized forms that the resolver should never resolve.

    Construct with the defaults::

        blocklist = SentinelBlocklist()

    Extend the defaults::

        blocklist = SentinelBlocklist(extra={"lorem", "ipsum"})

    Replace entirely::

        blocklist = SentinelBlocklist(replace={"only_this"})

    Args:
        extra: Additional normalized forms to block (merged with defaults).
        replace: When given, completely replaces the default set.  ``extra``
            is ignored when ``replace`` is provided.
    """

    def __init__(
        self,
        *,
        extra: frozenset[str] | set[str] | None = None,
        replace: frozenset[str] | set[str] | None = None,
    ) -> None:
        if replace is not None:
            self._blocked = frozenset(t.casefold().strip() for t in replace)
        else:
            base = _DEFAULT_BLOCKED | _DEFAULT_BLOCKED_DIGITS
            if extra:
                base = base | frozenset(t.casefold().strip() for t in extra)
            self._blocked = base

    def is_blocked(self, text: str) -> bool:
        """Return True if *text* normalizes to a blocked sentinel value.

        Matching is case-insensitive and strips leading/trailing whitespace.
        """
        return text.casefold().strip() in self._blocked

    @cached_property
    def _added(self) -> frozenset[str]:
        """The blocked forms that are not in the default set."""
        return self._blocked - _DEFAULT_BLOCKED - _DEFAULT_BLOCKED_DIGITS

    def __contains__(self, item: object) -> bool:
        """Support ``"unknown" in blocklist`` membership syntax."""
        if not isinstance(item, str):
            return False
        return self.is_blocked(item)

    def __eq__(self, other: object) -> bool:
        """Compare the blocked forms of two blocklists of the same type."""
        if type(other) is not type(self):
            return NotImplemented
        return self._blocked == other._blocked

    def __hash__(self) -> int:
        return hash(self._blocked)

    def __repr__(self) -> str:
        return f"SentinelBlocklist(size={len(self._blocked)})"


# Used by Resolver when no custom blocklist is given.
DEFAULT_BLOCKLIST = SentinelBlocklist()
