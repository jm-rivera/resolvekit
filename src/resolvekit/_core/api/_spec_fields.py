"""Common field constraints for persistent resolver recipes."""

from typing import Annotated

from pydantic import (
    BeforeValidator,
    Field,
    PlainSerializer,
    PlainValidator,
    StringConstraints,
    WithJsonSchema,
)

from resolvekit._core.util.sentinel import SentinelBlocklist

type Items[T] = list[T] | tuple[T, ...]


def require_ordered_items(value: object) -> object:
    if not isinstance(value, (list, tuple)):
        raise ValueError("use a list or tuple")
    return value


NonBlankText = Annotated[str, StringConstraints(strict=True, pattern=r"\S")]
OrderedText = Annotated[
    tuple[NonBlankText, ...],
    Field(min_length=1),
    BeforeValidator(require_ordered_items),
]


def _read_blocklist(value: object) -> SentinelBlocklist | None:
    if value is None or type(value) is SentinelBlocklist:
        return value
    if isinstance(value, SentinelBlocklist):
        raise ValueError(
            "a recipe cannot store a subclass of SentinelBlocklist; pass it to "
            "Resolver.from_spec(sentinel_blocklist=...)"
        )
    if not isinstance(value, (list, tuple)):
        raise ValueError("use a SentinelBlocklist, a list of texts, or None")
    texts: set[str] = set()
    for item in value:
        if not isinstance(item, str):
            raise ValueError(f"every blocked text must be a string; got {item!r}")
        texts.add(item)
    return SentinelBlocklist(replace=texts)


def _write_blocklist(value: SentinelBlocklist | None) -> list[str] | None:
    return None if value is None else sorted(value._blocked)


Blocklist = Annotated[
    SentinelBlocklist | None,
    PlainValidator(_read_blocklist),
    PlainSerializer(_write_blocklist),
    WithJsonSchema(
        {"anyOf": [{"type": "array", "items": {"type": "string"}}, {"type": "null"}]}
    ),
]
