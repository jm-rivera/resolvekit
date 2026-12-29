"""Errors and warnings that import nothing, so that any module can use them."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, ClassVar


class ResolverError(Exception):
    """Base class for all public ResolveKit errors.

    Every subclass carries an optional ``hint`` that surfaces as a PEP 678
    ``__notes__`` entry so it appears in tracebacks automatically.

    Errors keep their message, hint and attributes when pickled or copied.
    This includes subclasses with their own ``__init__`` signature.

    Attributes:
        code: Stable identifier of the error class, for logs and dispatch. A
            subclass that does not set its own inherits its parent's.
        hint: Short suggestion for the caller, or None.
    """

    code: ClassVar[str] = "resolver_error"
    hint: str | None

    def __init__(self, message: str, *, hint: str | None = None) -> None:
        super().__init__(message)
        self.hint = hint
        if hint is not None:
            self.add_note(f"Hint: {hint}")

    def __reduce__(self) -> tuple[Any, ...]:
        # The default calls the class with ``args``, which holds only the message.
        # Skipping __init__ also keeps it from adding the hint note again.
        cls, args, *state = super().__reduce__()
        return (_restore, (cls, args), *state)


def _restore(cls: type[ResolverError], args: tuple[object, ...]) -> ResolverError:
    """Create an error with *args* without calling its ``__init__``."""
    error = cls.__new__(cls)
    error.args = args
    return error


class ResolverClosedError(ResolverError, RuntimeError):
    """A resolver, store, snapshot or catalogue was used after it was closed."""

    code = "resolver_closed"


class EnvironmentVariableError(ResolverError, ValueError):
    """An environment variable has a value that resolvekit does not accept.

    Attributes:
        variable: The name of the variable.
        value: The value that was read.
        accepted: The accepted values.
    """

    code = "environment_variable"

    def __init__(self, variable: str, value: str, *, accepted: Sequence[str]) -> None:
        self.variable = variable
        self.value = value
        self.accepted = tuple(accepted)
        super().__init__(
            f"{variable}={value!r} is not valid",
            hint=f"use one of {', '.join(self.accepted)}, or leave it unset",
        )


class ResolvekitWarning(UserWarning):
    """Base class of every warning that resolvekit issues at run time."""


class FingerprintError(ResolverError):
    """The effective resolver generation or implementation cannot be verified."""

    code = "fingerprint_error"


class BundleError(ResolverError):
    """A portable resolver bundle could not be verified or transferred."""

    code = "bundle_error"


class CapabilityBindingError(ResolverError, ValueError):
    """The ``capability_types=`` differ from those that a recipe or bundle used."""

    code = "capability_binding"


class ExplainNotAvailableError(ResolverError):
    """Raised when ``result.explain()`` is called on a detached result.

    A ``ResolutionResult`` is detached when it was constructed outside a live
    ``Resolver`` (e.g. deserialised from JSON, or returned by a Resolver that
    has since been closed).
    """

    code = "explain_not_available"

    def __init__(self, *, hint: str | None = None) -> None:
        super().__init__(
            "explain() requires a live resolver",
            hint=hint
            or "call resolver.resolve(text, to=None).explain() to re-acquire one",
        )
