"""What a source of group lists is, and how its files are read."""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from http.client import HTTPException
from typing import Any
from urllib.request import Request, urlopen

import openpyxl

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
    """Read one address over the network.

    Raises:
        SourceError: If it cannot be read. It names the address without its query.
    """
    request = Request(url, headers=_HEADERS)
    try:
        with urlopen(request, timeout=_TIMEOUT_SECONDS) as response:
            return response.read()
    except (OSError, HTTPException) as error:
        address = url.partition("?")[0]
        raise SourceError(f"{address} cannot be read: {error}") from error


def read_sheet(file: Download, name: str) -> list[tuple[Any, ...]]:
    """Return the rows of one sheet of a workbook."""
    workbook = openpyxl.load_workbook(
        io.BytesIO(file.content), read_only=True, data_only=True
    )
    if name not in workbook.sheetnames:
        raise SourceError(f"{file.url} has no sheet {name!r}")
    return list(workbook[name].iter_rows(values_only=True))


def read_csv(file: Download, encoding: str) -> list[list[str]]:
    """Return the rows of a CSV file that are not empty."""
    return [
        row for row in csv.reader(io.StringIO(file.content.decode(encoding))) if row
    ]


def read_columns(
    rows: Iterable[Sequence[Any]], columns: Sequence[str], file: Download
) -> list[tuple[Any, ...]]:
    """Return the named columns of a table, whose first row holds the names.

    Raises:
        SourceError: If a column is missing. It names the missing ones.
    """
    header, *body = rows or [()]
    if missing := [column for column in columns if column not in header]:
        raise SourceError(f"{file.url} has no column {', '.join(map(repr, missing))}")
    places = [header.index(column) for column in columns]
    return [tuple(row[place] for place in places) for row in body]


def year_after(day: date) -> date:
    """Return the check date of a list whose publisher keeps no calendar."""
    return date(day.year + 1, day.month, min(day.day, 28))
