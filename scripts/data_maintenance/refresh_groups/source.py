"""What a source of group lists is, and how its files are read."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date
from urllib.request import Request, urlopen

from resolvekit.builder.group_snapshots import ListSnapshot
from scripts.data_maintenance.refresh_groups.packs import Packs

_HEADERS = {"User-Agent": "python-client/1.0"}
_TIMEOUT_SECONDS = 120


class SourceError(ValueError):
    """A source does not hold what its parser expects."""


@dataclass(frozen=True, slots=True)
class Download:
    """A file that was read, and its address."""

    url: str
    content: bytes


type Fetch = Callable[[str], bytes]
type Parser = Callable[[Sequence[Download], Packs, date], Sequence[ListSnapshot]]


@dataclass(frozen=True, slots=True)
class Source:
    """Files of one publisher, and the function that turns them into lists.

    Attributes:
        lists: IDs of the lists that the parser returns.
        urls: Addresses of the files, in the order the parser takes them.
        parse: Turns the files into lists. A field that it sets belongs to the
            publisher. A field that it leaves out is edited in the snapshot.
        link: For a file whose address changes. ``urls`` then holds the page with
            the link, and this pattern matches the address in its first group.
    """

    lists: tuple[str, ...]
    urls: tuple[str, ...]
    parse: Parser
    link: str | None = None

    def read(self, fetch: Fetch) -> tuple[Download, ...]:
        """Fetch the files, following the link when there is one."""
        urls = self.urls
        if self.link is not None:
            urls = tuple(_find_link(fetch(url), self.link, url) for url in urls)
        return tuple(Download(url, fetch(url)) for url in urls)


def _find_link(page: bytes, pattern: str, url: str) -> str:
    links = set(re.findall(pattern, page.decode()))
    if len(links) != 1:
        raise SourceError(f"{url} has {len(links)} links that match {pattern}")
    return links.pop()


def fetch_url(url: str) -> bytes:
    """Read one address over the network."""
    with urlopen(Request(url, headers=_HEADERS), timeout=_TIMEOUT_SECONDS) as response:
        return response.read()


def month_edition(day: date) -> str:
    """Return the edition of a list that its publisher does not date."""
    return f"{day:%B %Y}"


def year_after(day: date) -> date:
    """Return the check date of a list whose publisher keeps no calendar."""
    return date(day.year + 1, day.month, min(day.day, 28))
