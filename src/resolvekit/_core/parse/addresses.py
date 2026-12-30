"""Find the web addresses and file names in a text. ``parse()`` reads no name in them."""

from __future__ import annotations

import re
from bisect import bisect_right
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from collections.abc import Sequence


class _Span(Protocol):
    @property
    def start(self) -> int: ...

    @property
    def end(self) -> int: ...


# Chinese, Japanese and Thai have no space after an address, so their letters end it.
_UNSPACED = r"\u0e00-\u0e7f\u2e80-\u9fff\uf900-\ufaff\uff00-\uffef\U00020000-\U0003ffff"
_CHAR = rf"[^\W{_UNSPACED}]"
_CHAR_OR = rf"(?:{_CHAR}|[%s])"
# What can follow the host. Quotation marks, commas and bars end an address in HTML
# and in tables.
_REST = rf"[^\s\"'<>|,{_UNSPACED}]"
_HOST = rf"(?:{_CHAR_OR % '-'}++\.)+{_CHAR_OR % '-'}+"

# Each part starts where a word does, so that a long text is read once. The last part
# is a domain or a file name, such as "kenya.org" and "data/kenya.csv". Its ending is
# in small Latin letters, because a sentence can start right after a full stop.
_ADDRESS = re.compile(
    rf"(?<!{_CHAR})(?<![.@/\\+-])(?:"
    rf"[A-Za-z][A-Za-z0-9+.-]*://{_REST}+"
    rf"|www\.{_REST}+"
    rf"|{_CHAR_OR % '.+-'}++@{_HOST}"
    rf"|(?:[A-Za-z]:|\\)\\{_REST}+"
    rf"|(?:~|\.\.?)?/(?:{_CHAR_OR % '.-'}+/)+{_CHAR_OR % '.-'}*"
    rf"|(?:{_CHAR_OR % '-'}+[/\\])*(?:{_CHAR_OR % '-'}{{2,}}\.)+"
    rf"(?:[a-z][a-z0-9]+|\u0440\u0444)(?!{_CHAR}|-)"
    rf"(?:[/?\#:]{_REST}+)?"
    r")"
)


def address_spans(raw: str) -> list[tuple[int, int]]:
    """Return the offsets of the web, e-mail and file addresses in *raw*, in order."""
    return [address.span() for address in _ADDRESS.finditer(raw)]


def outside_addresses[Hit: _Span](
    hits: list[Hit], addresses: Sequence[tuple[int, int]]
) -> list[Hit]:
    """Drop the hits in *addresses*. A name can be a whole address: "Booking.com"."""
    if not addresses:
        return hits
    ends = [end for _, end in addresses]

    def is_free(hit: _Span) -> bool:
        place = bisect_right(ends, hit.start)
        if place == len(addresses):
            return True
        start, end = addresses[place]
        return hit.end <= start or (hit.start <= start and end <= hit.end)

    return [hit for hit in hits if is_free(hit)]


__all__ = ["address_spans", "outside_addresses"]
