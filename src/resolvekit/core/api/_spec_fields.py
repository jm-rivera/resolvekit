"""Common field constraints for persistent resolver recipes."""

from typing import Annotated

from pydantic import BeforeValidator, Field, StringConstraints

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
