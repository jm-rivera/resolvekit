"""Version check for the JSON files that users save."""

from collections.abc import Sequence

from pydantic_core import PydanticCustomError

UNSUPPORTED_VERSION = "unsupported_version"


def check_format_version(
    value: object, *, kind: str, supported: Sequence[int] = (1,)
) -> None:
    """Refuse a saved file whose format this version of resolvekit cannot read.

    Call this before reading other fields, because a later format can change them.

    Raises:
        PydanticCustomError: A ``ValueError`` with the type
            ``UNSUPPORTED_VERSION``, which a Pydantic validator reports.
    """
    # True and 1.0 equal 1, and are not versions.
    if type(value) is not int or value not in supported:
        # The command line prints this, so the message leaves out other values.
        shown = value if type(value) is int else f"of type {type(value).__name__}"
        raise PydanticCustomError(
            UNSUPPORTED_VERSION,
            "unsupported {kind} version {value}; this resolvekit reads {supported}",
            {
                "kind": kind,
                "value": str(shown),
                "supported": " and ".join(map(str, supported)),
            },
        )
