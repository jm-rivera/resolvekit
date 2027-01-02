"""Tell a code from a word or a name in capitals.

"IT" is Italy in "Italy (IT)" and in "FR, DE, IT", and a department in "our IT team".
``read_codes`` finds the codes of a pack where the text shows a code:

- beside a name of the same entity, with a bracket or another mark between them
- in a list of at least three codes. If any of them has two letters, the list has to
  fill a line, a bracket, or what follows a colon. "HR, IT and PR" are departments too.
- in a row of at least three codes with only white space between them, in the same
  places. An ordinary word in capitals does not count, so "US AND EU" is no row.

A pack also says which short names of its entities are codes. Apart from these places,
they link only in a text without words, or alone in a cell of a table with tabs or
bars.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, NamedTuple

from resolvekit._core.model.query import ResolutionContext
from resolvekit._core.parse.addresses import outside_addresses, without_currency
from resolvekit._core.parse.automaton import _RawHit
from resolvekit._core.parse.denylist import has_other_meaning, is_word_in_capitals
from resolvekit._core.parse.readings import without_unseen

if TYPE_CHECKING:
    from collections.abc import Collection, Iterator, Sequence

    from resolvekit._core.parse.readings import Reading, SourceText
    from resolvekit._core.registry import ParsePolicy
    from resolvekit._core.store import EntityStore

# An apostrophe can be a quotation mark, but "IT'S" and "L'UE" hold no code.
_CODE = re.compile(r"(?<![\w&.-])(?<!\w')[A-Z]{2,3}(?![\w&-])(?!'\w)")
_MOST_LETTERS = 3
_SHORTEST_LIST = 3
# Codes that are English words too, in "NEITHER USA NOR CHN". A list with commas has
# no such words.
_ROW_WORDS = frozenset({"ARE", "NOR"})
# How far from a code to look for what is beside it, and the longest HTML tag.
_REACH = 40
_LONGEST_TAG = 60
_TAG = re.compile(rf"<[^<>\n]{{1,{_LONGEST_TAG}}}>")

# Between two codes of a list, with "|" for an HTML tag. A space alone does not
# separate them.
_MARKS = r"\s\d.,;()\[\]{}\u2022*'\"`\u2013\u2014\u3001\-"
_SEPARATOR = re.compile(rf"(?=.*[^ ])(?:[{_MARKS}:%|/]|\band\b|&)+", re.DOTALL)
_LIST_START = re.compile(rf"(?:^|[\n\t|:(\[{{])[{_MARKS}]*$")
# The last code can have a number in brackets: "KE, UG, TZ (2019)".
_LIST_END = re.compile(
    r"(?:(?>[(\[][\d.,;%/ \u2013\u2014-]*[)\]])|[\d.,;%*'\"` ])*(?:$|[\n\t|)\]}.])"
)
# "5 " in "5 KG".
_COUNT = re.compile(r"(?<![\d.,])\d(?:[\d.,]*\d)?[^\S\n\t]+\Z")
# What can stand before the first text of a line or cell.
_INDENT = " \u00a0*\u2022-"
_CELL_START = re.compile(r"(?:^|[\n\t|]) *[*`]*$")
_CELL_END = re.compile(r"[*`]* *(?:$|[\n\t|])")
_SENTENCE_END = re.compile(r"[.!?]\s")
_BAR = re.compile(r"[\t|]")


class _Token(NamedTuple):
    """A text with the form of a code.

    Attributes:
        start: Its start in the original text.
        end: Its end there.
        first: Its start in ``SourceText.plain``.
        last: Its end there.
        text: The code.
        owners: The entities with this code.
        hit: The stored name that it is, if any.
    """

    start: int
    end: int
    first: int
    last: int
    text: str
    owners: tuple[str, ...]
    hit: _RawHit | None

    @property
    def entity_ids(self) -> tuple[str, ...]:
        names = self.hit.entity_ids if self.hit else ()
        return tuple(dict.fromkeys([*self.owners, *names]))


class PackCodes:
    """The codes of one pack, looked up once in a call.

    Args:
        store: The data of the pack.
        policy: The parse policy of the pack.
        pack_id: The pack.
    """

    def __init__(self, store: EntityStore, policy: ParsePolicy, pack_id: str) -> None:
        self.pack_id = pack_id
        self._store = store
        self._policy = policy
        self._owners: dict[str, tuple[str, ...]] = {}
        self._are_codes: dict[str, bool] = {}
        self._have_codes: dict[tuple[str, ...], bool] = {}

    @property
    def is_empty(self) -> bool:
        return not self._policy.code_systems

    def owners(self, code: str) -> tuple[str, ...]:
        """Return the entities with *code* in the systems that the policy names."""
        if code not in self._owners:
            key = code.casefold()
            found = (
                entity_id
                for system in self._policy.code_systems
                for entity_id in self._store.lookup_code(system, key)
            )
            self._owners[code] = tuple(dict.fromkeys(found))
        return self._owners[code]

    def have_code(self, entity_ids: Collection[str]) -> bool:
        """Tell whether one of the entities has any code in these systems."""
        key = tuple(entity_ids)
        if key not in self._have_codes:
            self._have_codes[key] = any(
                code.system in self._policy.code_systems
                for entity in self._store.bulk_get_entities([*key]).values()
                for code in entity.codes
            )
        return self._have_codes[key]

    def unblocked(self, token: _Token) -> str:
        """Return the code, or the name of its owner if the pack ignores the code.

        "NA" mostly stands for a missing value, but not in "Namibia (NA)".
        """
        is_blocked = self._policy.blocks_short_input
        if is_blocked is None or not is_blocked(token.text, ResolutionContext()):
            return token.text
        owners = self._store.bulk_get_entities([*token.owners]).values()
        return next((owner.canonical_name for owner in owners), token.text)

    def is_added(self, text: str) -> bool:
        """Tell whether the caller's own records have this name."""
        return bool(self._store.lookup_user_name_exact(text.casefold()))

    def is_code(self, text: str, hit: _RawHit) -> bool:
        """Tell whether a stored name is a code, unless the caller added it."""
        reads_as_code = self._policy.reads_as_code
        if reads_as_code is None:
            return False
        if text not in self._are_codes:
            owners = self._store.bulk_get_entities(hit.entity_ids)
            self._are_codes[text] = not self.is_added(text) and any(
                reads_as_code(text, owner) for owner in owners.values()
            )
        return self._are_codes[text]


def read_codes(
    source: SourceText,
    hits: list[_RawHit],
    codes: PackCodes,
    *,
    addresses: Sequence[tuple[int, int]],
) -> list[_RawHit]:
    """Return *hits* with the codes that the text shows, and the others marked.

    A code that the text does not show has ``is_word`` set.

    Args:
        source: The text.
        hits: The names that one pack found in it, by start offset.
        codes: The codes of that pack.
        addresses: The offsets of the web and file addresses, which hold no codes.
    """
    if codes.is_empty:
        return hits
    raw, plain = source.raw, source.plain
    # The surface is longer than the code if it holds unseen characters.
    short = {
        (hit.start, hit.end): hit
        for hit in hits
        if len(hit.surface) <= _MOST_LETTERS or not hit.surface.isascii()
    }
    found = []
    for code in _CODE.finditer(plain.text):
        span = plain.starts[code.start()], plain.ends[code.end() - 1]
        found.append(
            _Token(*span, *code.span(), code[0], codes.owners(code[0]), short.get(span))
        )
    tokens = outside_addresses(found, addresses)
    beside = _beside_names(plain, tokens, hits)
    rows = _in_rows(raw, plain.text, tokens, codes)
    shown = rows | _in_lists(plain.text, tokens, codes) | beside
    words_left = sum(map(str.isalpha, without_currency(plain.text))) - sum(
        token.last - token.first for token in tokens
    )
    alone = {
        token[:2]
        for token in tokens
        if token.hit is not None and (not words_left or _is_cell(plain.text, token))
    }
    read = []
    for token in tokens:
        if (entity_ids := shown.get(token[:2])) is None:
            continue
        surface = raw[token.start : token.end]
        code = codes.unblocked(token) if token[:2] in beside else token.text
        read.append(
            _RawHit(
                token.start,
                token.end,
                surface,
                [*(entity_ids or token.entity_ids)],
                codes.pack_id,
                code_shaped=True,
                word_in_capitals=is_word_in_capitals(raw, token.start, token.end),
                is_word=not entity_ids,
                lookup_text=None if surface == code else code,
            )
        )
    listed = {
        token[:2]
        for group in _separated(plain.text, tokens)
        if any(
            one.owners
            and len(one.text) == _MOST_LETTERS
            and not has_other_meaning(one.text)
            for one in group
        )
        for token in group
    }
    others = []
    for found_hit in hits:
        span = found_hit.start, found_hit.end
        if span in shown:
            continue
        hit = found_hit
        if span in listed and hit.word_in_capitals:
            # "CAN" is Canada in "les pays USA, CAN et MEX", and no football cup.
            hit = hit._replace(word_in_capitals=is_word_in_capitals(raw, *span))
        text = without_unseen(hit.surface) if span in short else ""
        is_word = (
            span not in alone
            and _CODE.fullmatch(text) is not None
            and codes.is_code(text, hit)
        )
        others.append(hit._replace(is_word=True) if is_word else hit)
    return sorted([*others, *read], key=lambda hit: (hit.start, -hit.end))


def _beside_names(
    plain: Reading, tokens: list[_Token], hits: list[_RawHit]
) -> dict[tuple[int, int], tuple[str, ...]]:
    """Return the codes beside a name of their entity, with the entities of both.

    A code found in this way stands for the name in turn: "KE, KEN, Kenya".
    """
    text, starts, ends = plain
    before: dict[int, set[str]] = {}
    after: dict[int, set[str]] = {}
    for hit in hits:
        if (
            len(hit.surface) > _MOST_LETTERS
            or not without_unseen(hit.surface).isascii()
        ):
            before.setdefault(hit.end, set()).update(hit.entity_ids)
            after.setdefault(hit.start, set()).update(hit.entity_ids)
    shown: dict[tuple[int, int], tuple[str, ...]] = {}

    def show(token: _Token, beside: Iterator[set[str]]) -> None:
        for named in beside:
            if entity_ids := tuple(e for e in token.entity_ids if e in named):
                shown.setdefault(token[:2], entity_ids)
                before.setdefault(token.end, set()).update(entity_ids)
                after.setdefault(token.start, set()).update(entity_ids)
                return

    for token in tokens:
        places = _beside(text, token.first, -1)
        show(token, (before.get(ends[at - 1], set()) for at in places if at))
    for token in reversed(tokens):
        places = _beside(text, token.last, 1)
        show(token, (after.get(starts[at], set()) for at in places if at < len(text)))
    return shown


def _beside(text: str, at: int, step: int) -> Iterator[int]:
    """Yield the offsets that only marks separate from *at*, on the same line.

    That is "Kenya (KE)", '"KE","Kenya"', "**Kenya** (KE)", "Kenya's (KE)" and
    "<td>KE</td><td>Kenya</td>". A space alone is no mark.
    """
    has_mark = False
    for _ in range(_REACH):
        char = text[at - 1 : at] if step < 0 else text[at : at + 1]
        if char == ">" and step < 0:
            tag = text.rfind("<", max(0, at - _LONGEST_TAG), at)
            at = tag if tag >= 0 else at - 1
            has_mark = True
        elif char == "<" and step > 0:
            tag = text.find(">", at, at + _LONGEST_TAG) + 1
            at = tag or at + 1
            has_mark = True
        elif step < 0 and char == "s" and text[at - 2 : at] == "'s":
            at -= 2
        elif (
            not char
            or char.isalnum()
            or char == "\n"
            or (char in ".!?" and _SENTENCE_END.match(text, at - 1 if step < 0 else at))
        ):
            return
        else:
            at += step
            has_mark = has_mark or not char.isspace() or char == "\t"
        if has_mark:
            yield at


def _separated(text: str, tokens: list[_Token]) -> list[list[_Token]]:
    """Return *tokens* in groups that only separators divide, such as "KE, UG"."""
    groups: list[list[_Token]] = []
    for token in tokens:
        if groups and _is_separator(text, groups[-1][-1].last, token.first):
            groups[-1].append(token)
        else:
            groups.append([token])
    return groups


def _in_lists(
    text: str, tokens: list[_Token], codes: PackCodes
) -> dict[tuple[int, int], tuple[str, ...]]:
    """Return the codes that are in a list, with their entities."""
    shown: dict[tuple[int, int], tuple[str, ...]] = {}
    for listed in _separated(text, tokens):
        if len({token.text for token in listed}) < _SHORTEST_LIST or not all(
            token.entity_ids for token in listed
        ):
            continue
        if _is_in_place(text, listed) and not _has_quantities(text, listed):
            shown |= _meanings(listed, codes)
    return shown


def _in_rows(
    raw: str, text: str, tokens: list[_Token], codes: PackCodes
) -> dict[tuple[int, int], tuple[str, ...]]:
    """Return the codes that are in a row, with their entities.

    In a row that is not in the place of a list, or that has too many ordinary words, the
    stored names are read as in a sentence. The other codes have no entities here, and
    do not link.
    """
    rows: list[list[_Token]] = [[]]
    for token in tokens:
        if rows[-1] and not text[rows[-1][-1].last : token.first].isspace():
            rows.append([])
        if token.entity_ids:
            rows[-1].append(token)
        else:
            rows.append([])
    found: dict[tuple[int, int], tuple[str, ...]] = {}
    for row in rows:
        if len({token.text for token in row}) < _SHORTEST_LIST:
            continue
        no_words = {
            token.text
            for token in row
            if token.text not in _ROW_WORDS
            and not is_word_in_capitals(raw, token.start, token.end)
        }
        if len(no_words) >= _SHORTEST_LIST and _is_in_place(text, row):
            found |= _meanings(row, codes)
            found |= {
                token[:2]: ()
                for token in row
                if token.text in _ROW_WORDS and token.hit is None
            }
        else:
            found |= {token[:2]: () for token in row if token.hit is None}
    return found


def _is_in_place(text: str, listed: list[_Token]) -> bool:
    """Whether the text can have these codes where it has them."""
    return all(len(token.text) > 2 for token in listed) or bool(
        _LIST_START.search(_before(text, listed[0].first))
        and _LIST_END.match(_after(text, listed[-1].last))
    )


def _meanings(
    listed: list[_Token], codes: PackCodes
) -> dict[tuple[int, int], tuple[str, ...]]:
    """Return the entities that the codes of one list stand for.

    A stored name comes first, unless every entry is a country: "AU" is Australia in
    "AU, NZ, UK", and the African Union in "AU, EU, UN".
    """
    only_codes = all(
        token.owners or codes.have_code(token.entity_ids) for token in listed
    )
    meanings = {}
    for token in listed:
        if token.hit is None or (only_codes and token.owners):
            # The caller's own records come before the codes.
            if token.hit is None or not codes.is_added(token.text):
                meanings[token[:2]] = token.owners
        else:
            meanings[token[:2]] = tuple(token.hit.entity_ids)
    return meanings


def _has_quantities(text: str, listed: list[_Token]) -> bool:
    """Whether the codes are units, as in "5 KG, 3 LB, 2 MG".

    A number before a code counts it, unless each entry of the list starts a line or a
    cell. In "KE 5 UG 6 TZ 7" the numbers follow the codes. A number before the first
    code can be a year, as in "In 2020 KE, UG and TZ".
    """
    has_quantity, all_start = False, True
    previous = listed[0].last
    for token in listed[1:]:
        count = _COUNT.search(text, max(0, token.first - _REACH), token.first)
        at = count.start() if count else token.first
        while at and text[at - 1] in _INDENT:
            at -= 1
        has_quantity |= count is not None and at != previous
        all_start &= at == 0 or text[at - 1] in "\n\t|"
        previous = token.last
    return has_quantity and not all_start


def _is_separator(text: str, start: int, end: int) -> bool:
    if end - start > _REACH + _LONGEST_TAG:
        return False
    return _SEPARATOR.fullmatch(_TAG.sub("|", text[start:end])) is not None


def _is_cell(text: str, token: _Token) -> bool:
    """Whether *token* is alone in a table cell."""
    before = _CELL_START.search(_before(text, token.first))
    after = _CELL_END.match(_after(text, token.last))
    return bool(before and after and _BAR.search(before[0] + after[0]))


def _before(text: str, offset: int) -> str:
    """Return the text just before *offset*, with a letter for what is left out."""
    near = text[max(0, offset - _REACH) : offset]
    return _TAG.sub("|", near if offset <= _REACH else "x" + near)


def _after(text: str, offset: int) -> str:
    """Return the text just after *offset*, with a letter for what is left out."""
    end = offset + _REACH
    return _TAG.sub("|", text[offset:] if end >= len(text) else text[offset:end] + "x")


__all__ = ["PackCodes", "read_codes"]
