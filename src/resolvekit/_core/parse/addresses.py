"""Find the web addresses, file names and currency signs with letters in a text.

``parse()`` reads no name in them.
"""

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

# "US$" and "$US". A space ends the sign, because "US $3bn" can be the country and an
# amount.
_SIGN = r"[$\u00a2-\u00a5\u20a0-\u20cf\uff04\uffe0\uffe1\uffe5\uffe6]"
_LETTERS = r"(?:[A-Z]\.?){1,3}"
_CURRENCY = re.compile(
    rf"(?<!{_CHAR}){_LETTERS}{_SIGN}|{_SIGN}{_LETTERS}(?!{_CHAR})",
)


def address_spans(raw: str) -> list[tuple[int, int]]:
    """Return the offsets of the texts in *raw* that hold no name, in order.

    These are web, e-mail and file addresses, and currency signs with letters.
    """
    spans: list[tuple[int, int]] = []
    for span in sorted(
        found.span() for form in (_ADDRESS, _CURRENCY) for found in form.finditer(raw)
    ):
        if spans and span[0] < spans[-1][1]:
            spans[-1] = spans[-1][0], max(span[1], spans[-1][1])
        else:
            spans.append(span)
    return spans


def without_currency(text: str) -> str:
    """Return *text* without its currency signs with letters."""
    return _CURRENCY.sub("", text)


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


__all__ = ["address_spans", "outside_addresses", "without_currency"]
