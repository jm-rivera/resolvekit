"""Text normalization utilities.

Core primitives for text normalization. Domain packs can create
custom profiles for domain-specific normalization rules.
"""

import html
import re
import unicodedata
from collections import Counter
from functools import lru_cache
from typing import Any, Final

from pydantic import BaseModel, ConfigDict, Field

from resolvekit._core.model.query import NormalizedText

# Cache size for normalization results
NORMALIZATION_CACHE_SIZE: Final[int] = 4096


class NormalizationError(ValueError):
    """Raised when normalization produces an invalid result."""

    pass


class NormalizationProfile(BaseModel):
    """Configuration for text normalization.

    Domain packs can create custom profiles:
    - Geo: conservative diacritics, language-aware rules
    - Org: corporate suffix normalization, acronym handling

    Preset levels:
    - STRICT: Minimal normalization (NFC + casefold only)
    - STANDARD: Default normalization (NFC + casefold + whitespace)
    - AGGRESSIVE: Maximum normalization (all options enabled + diacritics removal)
    """

    model_config = ConfigDict(frozen=True)

    unicode_nfc: bool = Field(default=True, description="Apply NFC normalization")
    casefold: bool = Field(default=True, description="Apply Unicode casefolding")
    strip_whitespace: bool = Field(default=True, description="Normalize whitespace")
    strip_punctuation: bool = Field(default=False, description="Remove punctuation")
    preserve_digits: bool = Field(default=True, description="Keep numeric characters")
    strip_diacritics: bool = Field(
        default=False, description="Remove diacritical marks (accents)"
    )
    strip_markdown_formatting: bool = Field(
        default=False,
        description=(
            "Strip markdown emphasis markers (*/_/~/`) around words and "
            "leading block markers (#/@/>) before normalization."
        ),
    )
    decode_html_entities: bool = Field(
        default=False,
        description="Decode HTML entities (e.g. &amp; → &) before normalization.",
    )


# Preset normalization profiles
STRICT_PROFILE = NormalizationProfile(
    unicode_nfc=True,
    casefold=True,
    strip_whitespace=False,
    strip_punctuation=False,
    preserve_digits=True,
    strip_diacritics=False,
)

STANDARD_PROFILE = NormalizationProfile(
    unicode_nfc=True,
    casefold=True,
    strip_whitespace=True,
    strip_punctuation=False,
    preserve_digits=True,
    strip_diacritics=False,
)

AGGRESSIVE_PROFILE = NormalizationProfile(
    unicode_nfc=True,
    casefold=True,
    strip_whitespace=True,
    strip_punctuation=True,
    preserve_digits=True,
    strip_diacritics=True,
)


# Short-circuit guard: a single cheap search before running html.unescape and
# the markdown subs.  Inputs without any hint character skip the whole branch,
# which is ~10x faster than always running both passes.
_MD_HTML_HINT_RE: Final = re.compile(r"[&#@>*_~`]")

# Strip inline emphasis: *text*, **text**, _text_, ~~text~~, `text`, etc.
_MD_EMPHASIS_RE: Final = re.compile(r"[*_~`]+([^*_~`\n]+)[*_~`]+")

# Strip leading block markers: # heading, > blockquote, @mention at line start.
_MD_LEADING_RE: Final = re.compile(r"^[#@>]\s*", re.MULTILINE)


class TextNormalizer:
    """Core text normalizer with configurable profile.

    Provides shared normalization primitives used by all domain packs.
    Features LRU caching for improved batch performance.
    """

    _WHITESPACE = re.compile(r"\s+")
    # Punctuation pattern (preserves hyphens and apostrophes by default)
    _PUNCTUATION = re.compile(r"[^\w\s\-']")
    _DIGITS = re.compile(r"\d")

    def __init__(self, profile: NormalizationProfile | None = None) -> None:
        self._profile = profile or NormalizationProfile()
        self._cached_normalize = lru_cache(maxsize=NORMALIZATION_CACHE_SIZE)(
            self._normalize_impl
        )

    def _strip_diacritics(self, text: str) -> str:
        """Remove combining marks of category ``Mn`` from the NFD form of *text*."""
        decomposed = unicodedata.normalize("NFD", text)
        return "".join(c for c in decomposed if unicodedata.category(c) != "Mn")

    def _normalize_impl(self, text: str) -> str:
        """Apply the profile to *text*. The result can be empty."""
        result = text

        # Markdown and HTML preprocessing runs BEFORE NFC, so that entity
        # decoding and stripped markers don't interfere with Unicode composition.
        # Short-circuit: one cheap regex.search before the heavier unescape/sub calls.
        if (
            self._profile.decode_html_entities
            or self._profile.strip_markdown_formatting
        ) and _MD_HTML_HINT_RE.search(result) is not None:
            if self._profile.decode_html_entities:
                result = html.unescape(result)
            if self._profile.strip_markdown_formatting:
                result = _MD_LEADING_RE.sub("", result)
                result = _MD_EMPHASIS_RE.sub(r"\1", result)

        if self._profile.unicode_nfc:
            result = unicodedata.normalize("NFC", result)

        # Diacritics removal (before casefolding for better results)
        if self._profile.strip_diacritics:
            result = self._strip_diacritics(result)
            # Re-normalize to NFC after diacritics removal
            if self._profile.unicode_nfc:
                result = unicodedata.normalize("NFC", result)

        if self._profile.strip_whitespace:
            result = self._WHITESPACE.sub(" ", result).strip()

        if self._profile.strip_punctuation:
            # A curly apostrophe or a dash is kept as its plain form is.
            result = self._PUNCTUATION.sub("", straighten_punctuation(result))
            if self._profile.strip_whitespace:
                result = self._WHITESPACE.sub(" ", result).strip()

        if not self._profile.preserve_digits:
            result = self._DIGITS.sub("", result)
            if self._profile.strip_whitespace:
                result = self._WHITESPACE.sub(" ", result).strip()

        if self._profile.casefold:
            result = result.casefold()

        return result

    def normalize(self, text: str) -> str:
        """Normalize text according to profile.

        Results are cached for improved batch performance.

        Args:
            text: Input text (must be non-empty)

        Returns:
            Normalized text (guaranteed non-empty)

        Raises:
            ValueError: If input is empty or normalization produces empty result
        """
        if not text:
            raise NormalizationError("Cannot normalize empty string")

        result = self._cached_normalize(text)

        if not result:
            raise NormalizationError(
                f"Normalization produced empty result from input: {text!r}"
            )

        return result

    def normalize_with_original(self, text: str) -> NormalizedText:
        """Normalize and return both original and normalized forms.

        Args:
            text: Input text (must be non-empty)

        Returns:
            NormalizedText with both forms

        Raises:
            ValueError: If input is empty or normalization produces empty result
        """
        return NormalizedText(
            original=text,
            normalized=self.normalize(text),
        )

    def tokenize(self, text: str) -> list[str]:
        """Split normalized text into tokens.

        Args:
            text: Normalized text

        Returns:
            List of tokens
        """
        return text.split()

    def cache_info(self) -> Any:
        """Return cache statistics for monitoring."""
        return self._cached_normalize.cache_info()

    def cache_clear(self) -> None:
        """Clear the normalization cache."""
        self._cached_normalize.cache_clear()


class _WithoutMarks(dict[int, int | str | None]):
    """A table for ``str.translate`` that drops marks of the category ``Mn``.

    It holds the characters seen so far. The size limit bounds the memory that
    unusual text can take.
    """

    _MAX_SIZE = 4096

    def __missing__(self, code: int) -> int | str | None:
        kept = None if unicodedata.category(chr(code)) == "Mn" else code
        if len(self) < self._MAX_SIZE:
            self[code] = kept
        return kept


# Letters that Arabic writers use for one another at the end of a word: teh marbuta for
# heh, and alef maksura for yeh. Lucene's ArabicNormalizer folds the same pairs. The
# hamza and madda of an alef are marks, which decomposition splits off.
_ARABIC_PAIRS: Final = str.maketrans(
    {
        "\N{ARABIC LETTER TEH MARBUTA}": "\N{ARABIC LETTER HEH}",
        "\N{ARABIC LETTER ALEF MAKSURA}": "\N{ARABIC LETTER YEH}",
    }
)

_WITHOUT_MARKS: Final = _WithoutMarks(_ARABIC_PAIRS)


def _casefold_and_decompose(text: str) -> str:
    casefolded = unicodedata.normalize("NFC", text).casefold()
    return unicodedata.normalize("NFD", casefolded)


def fold_for_match(text: str) -> str:
    """Fold ``text`` for diacritic-insensitive matching.

    Applies NFC normalization, Unicode casefolding, and strips combining
    diacritical marks (Unicode category ``Mn``), among them the hamza of an Arabic
    alef.  Two Arabic letters also become the ones written for them.  The result is
    suitable for ``str.startswith`` / ``str.find`` comparisons against a folded query.

    Example::

        fold_for_match("São Paulo") == "sao paulo"
        fold_for_match("Côte d'Ivoire") == "cote d'ivoire"

    Args:
        text: Input string.

    Returns:
        Folded string with diacritics removed.
    """
    if text.isascii():
        # ASCII has no accents and is already in every normal form.
        return text.casefold()
    return _casefold_and_decompose(text).translate(_WITHOUT_MARKS)


_WORD_BREAK: Final = re.compile(r"[\W_]+")


@lru_cache(maxsize=16_384)
def match_text(text: str) -> str:
    """Fold *text* and put one space between words, as the FTS tokenizer splits them.

    "St. Louis" and "st louis" compare equal, as do "Guinea-Bissau" and
    "guinea bissau". Cached because successive keystrokes read the same names.
    """
    return _WORD_BREAK.sub(" ", fold_for_match(text)).strip()


def _letters_that_fold_together() -> str:
    letters = "".join(map(chr, range(0x0621, 0x064B)))  # The letters of Arabic.
    folded = Counter(map(fold_for_match, letters))
    return "".join(x for x in letters if folded[fold_for_match(x)] > 1)


_ARABIC_LETTER: Final = re.compile(f"[{_letters_that_fold_together()}]")


def has_arabic_spellings(text: str) -> bool:
    """Return whether *text* has an Arabic letter that folds to that of another one."""
    return _ARABIC_LETTER.search(text) is not None


# Latin letters that Unicode does not split into a base letter and a mark.
_UNDECOMPOSED_LATIN: Final = str.maketrans(
    {
        "æ": "ae",
        "đ": "d",
        "ð": "d",
        "ə": "e",
        "ħ": "h",
        "\N{LATIN SMALL LETTER DOTLESS I}": "i",
        "ł": "l",
        "ø": "o",
        "œ": "oe",
        "ŧ": "t",
        "þ": "th",
    }
)


# Apostrophes and dashes that a keyboard gives as "'" and "-". The Hawaiian okina
# (U+02BB) is a letter and is left alone.
_TYPED_PUNCTUATION: Final = str.maketrans(
    dict.fromkeys("`\u00b4\u2018\u2019\u201b\u02bc\u2032\uff07", "'")
    | dict.fromkeys("\u2010\u2011\u2012\u2013\u2014\u2015\u2212\ufe58\ufe63\uff0d", "-")
)


def straighten_punctuation(text: str) -> str:
    """Return ``text`` with every apostrophe as ``'`` and every dash as ``-``."""
    return text.translate(_TYPED_PUNCTUATION)


_TO_ASCII: Final = _WithoutMarks({**_UNDECOMPOSED_LATIN, **_TYPED_PUNCTUATION})


def fold_to_ascii(text: str) -> str | None:
    """Return ``text`` as typed on a keyboard without accents.

    Extends :func:`fold_for_match` with letters such as ``"ø"`` and ``"ł"``, and
    with the apostrophes and dashes of :func:`straighten_punctuation`.

    Example::

        fold_to_ascii("Łódź") == "lodz"
        fold_to_ascii("Weißensee") == "weissensee"
        fold_to_ascii("Ελλάδα") is None

    Args:
        text: Input string.

    Returns:
        Folded ASCII string, or None when another script or symbol remains.
    """
    folded = _casefold_and_decompose(text).translate(_TO_ASCII)
    return folded if folded.isascii() else None


def fold_to_keyboard(text: str) -> str | None:
    """Return ``text`` as people type it who leave accents out.

    That is :func:`fold_to_ascii` for Latin letters. An Arabic text loses the hamza of
    its alefs, and has the letters that Arabic writers use for one another as one.

    Returns:
        Folded string, or None when the text is in another script.
    """
    folded = fold_to_ascii(text)
    if folded is None and has_arabic_spellings(text):
        return fold_for_match(text)
    return folded


_PLAIN_LETTERS: Final = _UNDECOMPOSED_LATIN | _ARABIC_PAIRS

# Combining class of the lowest accent. Vowel signs and other marks that are part
# of the spelling, as in Hindi and Arabic, are in lower classes.
_LOWEST_ACCENT_CLASS: Final = 200


def without_accents(text: str) -> str:
    """Return ``text`` casefolded and without accents, for counting wrong letters.

    Treats letters, apostrophes and dashes as :func:`fold_to_ascii` does, and
    keeps the vowel signs of other scripts.
    """
    if text.isascii():
        # Only the grave accent needs replacing.
        return straighten_punctuation(text.casefold())
    decomposed = unicodedata.normalize("NFD", text.casefold())
    kept = (c for c in decomposed if unicodedata.combining(c) < _LOWEST_ACCENT_CLASS)
    composed = unicodedata.normalize("NFC", "".join(kept))
    return straighten_punctuation(composed).translate(_PLAIN_LETTERS)


def fold_with_offsets(text: str) -> tuple[str, list[int]]:
    """Fold ``text`` and return a code-point offset map.

    Applies the same folding as :func:`fold_for_match` but also builds
    ``offset_map`` where ``offset_map[i]`` is the code-point index in ``text``
    for folded index ``i``.  This handles casefold expansions
    (``"ß"`` becomes ``"ss"``, both mapping back to index 0) so that
    highlight span detection can round-trip across the normalization boundary.

    Example::

        folded, offsets = fold_with_offsets("Côte")
        # folded == "cote", offsets == [0, 1, 2, 3]

        folded, offsets = fold_with_offsets("ß")
        # folded == "ss", offsets == [0, 0]

    Args:
        text: Input string.

    Returns:
        A 2-tuple ``(folded_str, offset_map)`` where ``offset_map`` has
        one entry per code point in ``folded_str``.
    """
    folded_chars: list[str] = []
    offset_map: list[int] = []

    for orig_idx, orig_char in enumerate(text):
        # Casefold may expand one char into several ("ß" becomes "ss").
        expanded = orig_char.casefold()
        # Strip diacritics from the expanded form.
        decomposed = unicodedata.normalize("NFD", expanded)
        for c in decomposed.translate(_WITHOUT_MARKS):
            folded_chars.append(c)
            offset_map.append(orig_idx)

    return "".join(folded_chars), offset_map


_WORD = re.compile(r"[^\W_]+")


def text_key(text: str) -> str:
    """Return the words of *text* without case, accents or punctuation.

    An apostrophe does not end a word, so "Tai'an" and "Taian" have the same key.
    """
    folded = fold_for_match(straighten_punctuation(text)).replace("'", "")
    return " ".join(_WORD.findall(folded))
