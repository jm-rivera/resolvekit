"""Texts that name something other than the entity they resemble.

"Luanda" is one letter from Ruanda, "index" from India, and "Trevor" is close to the
short name of a French agency. The bundled data has no cities, no words and the names
of countries in eleven languages only, so the shipped list tells the sources what these
texts are.
"""

import json
import re
from collections.abc import Collection
from functools import cache
from importlib.resources import files

from resolvekit._core.engine.tier_utils import SPELLING_EDITS_SIGNAL
from resolvekit._core.explain.helpers import emit_candidate_evidence
from resolvekit._core.model import CandidateEvidence, GenerationContext
from resolvekit._core.util.normalization import fold_for_match, straighten_punctuation

_WORD = re.compile(r"[^\W_]+")


def text_key(text: str) -> str:
    """Return the words of *text* without case, accents or punctuation.

    An apostrophe does not end a word, so "Tai'an" and "Taian" have the same key.
    """
    folded = fold_for_match(straighten_punctuation(text)).replace("'", "")
    return " ".join(_WORD.findall(folded))


def listed_texts(lists: dict[str, list[str]]) -> frozenset[str]:
    """Return the key of every text in *lists*."""
    return frozenset(text_key(text) for texts in lists.values() for text in texts)


@cache
def _load_texts() -> frozenset[str]:
    data = json.loads(
        files("resolvekit._shared")
        .joinpath("data/other_meanings.json")
        .read_text(encoding="utf-8")
    )
    return listed_texts(data["texts"])


def has_other_meaning(text: str) -> bool:
    """Tell whether the shipped list has *text*, however it is written."""
    return text_key(text) in _load_texts()


def without_other_meanings(
    ctx: GenerationContext,
    evidence: list[CandidateEvidence],
    *,
    source_name: str,
    never: Collection[str] = (),
) -> list[CandidateEvidence]:
    """Drop what a listed text only resembles.

    The sources that correct spelling pass their evidence through here. A correction to
    a name in the caller's own data stays, because the list does not know that data. Of
    the rest, a text that is part of a name as typed stays, except for the entity types
    in *never*.
    """
    if not evidence or not has_other_meaning(ctx.text_norm):
        return evidence
    types = ctx.store.entity_types_by_id({item.entity_id for item in evidence})
    kept = [
        item
        for item in evidence
        if item.entity_id in ctx.store.lookup_user_name_exact(item.matched_value or "")
        or (
            not item.signals.get(SPELLING_EDITS_SIGNAL)
            and types.get(item.entity_id) not in never
        )
    ]
    if not kept:
        # Whatever was cut off was a correction too.
        ctx.incomplete = False
    emit_candidate_evidence(
        ctx.trace, source_name, kept, query=ctx.text_norm, reason="other_meaning"
    )
    return kept
