"""Build the custom capabilities of a saved selection from their classes."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import is_dataclass

from pydantic import TypeAdapter, ValidationError

from resolvekit._core.errors_base import CapabilityBindingError
from resolvekit.capabilities._corrections import Corrections
from resolvekit.capabilities._declarations import (
    Capability,
    ForDomain,
    SavedCapability,
    class_name,
)

# The attributes outside the settings that change answers. The batch size does not.
_COMPARED = ("version", "hint_keys", "overrides_stored", "candidate_limit")


def restore_capabilities(
    selection: Sequence[Capability] | None, by_name: Mapping[str, type[Capability]]
) -> tuple[Capability, ...] | None:
    """Build each saved custom capability from the class that has its name.

    Args:
        selection: The selection as it was read.
        by_name: What :func:`capability_classes` returns.

    Raises:
        CapabilityBindingError: If a class is missing, or what a class builds differs
            from what was saved.
    """

    def restore(declaration: Capability) -> Capability:
        if isinstance(declaration, ForDomain):
            scoped = [restore(inner) for inner in declaration.capabilities]
            return ForDomain(declaration.domain, scoped)
        if isinstance(declaration, SavedCapability):
            return _restored(declaration, by_name)
        return declaration

    return None if selection is None else tuple(map(restore, selection))


def capability_classes(
    types: Sequence[type[Capability]],
) -> dict[str, type[Capability]]:
    """Return the classes that a caller supplies, by the name in a saved file.

    Raises:
        TypeError: If *types* is not a sequence of ``Capability`` classes.
        CapabilityBindingError: If two classes have one name.
    """
    if not isinstance(types, Sequence) or isinstance(types, str):
        raise TypeError("capability_types must be a sequence of Capability classes")
    # A recipe needs no help to find the ones that ResolveKit has.
    by_name: dict[str, type[Capability]] = {class_name(Corrections): Corrections}
    for index, kind in enumerate(types):
        if not isinstance(kind, type) or not issubclass(kind, Capability):
            raise TypeError(
                f"capability_types[{index}] must be a subclass of Capability, "
                f"got {kind!r}"
            )
        name = class_name(kind)
        if by_name.setdefault(name, kind) is not kind:
            raise CapabilityBindingError(
                f"Two classes in capability_types are named {name!r}"
            )
    return by_name


def _restored(
    saved: SavedCapability, by_name: Mapping[str, type[Capability]]
) -> Capability:
    kind = by_name.get(saved.name)
    if kind is None:
        raise CapabilityBindingError(
            f"No class is given for the capability {saved.name!r}. A spec keeps the "
            "settings of a capability, and never its code. Pass the class in "
            "capability_types=[...]"
        )
    if is_dataclass(kind):
        try:
            restored = TypeAdapter(kind).validate_python(saved.settings)
        except ValidationError as error:
            raise CapabilityBindingError(
                f"The class of {saved.name!r} does not accept the settings in the selection: {error}"
            ) from error
    elif saved.settings:
        raise CapabilityBindingError(
            f"The class of {saved.name!r} has no fields for the settings "
            f"{', '.join(saved.settings)}"
        )
    else:
        restored = kind()
    differences = [
        f"{field} is {given!r}, in the selection {expected!r}"
        for field in _COMPARED
        if (given := getattr(restored, field)) != (expected := getattr(saved, field))
    ]
    if differences:
        raise CapabilityBindingError(
            f"The class of {saved.name!r} differs from the one in the selection: "
            f"{'; '.join(differences)}"
        )
    return restored
