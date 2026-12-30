"""Raise an error that names the public modules."""

from resolvekit._lazy import PUBLIC_MODULES

# Unpickling an object of 0.1 imports this module, and shows the user this error.
raise ImportError(
    f"{__name__} is removed; use {PUBLIC_MODULES}. A pickle that 0.1 wrote can only be "
    "opened with 0.1; store a result with to_dict() or to_json()"
)
