"""Public exact-evidence source declarations and trusted binding identities."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, Literal, cast

from pydantic import BaseModel, ConfigDict, Field

from resolvekit.capabilities._declarations import Capability

if TYPE_CHECKING:
    from resolvekit.core.engine.interfaces import CandidateSource

EvidenceRole = Literal["exact_code", "exact_name"]
type _ParameterizedFactory = Callable[[Mapping[str, object]], CandidateSource]
type _ZeroArgumentFactory = Callable[[], CandidateSource]
type _SourceFactory = _ZeroArgumentFactory | _ParameterizedFactory

CUSTOM_BUILTIN_IDS = frozenset(
    {
        "custom_exact_code",
        "custom_exact_name",
        "custom_folded_exact_name",
        "custom_fts",
        "custom_fuzzy_retrieval",
        "custom_fuzzy",
    }
)

# A literal $ can match before a trailing newline in Python JSON Schema validators.
_END = r"(?![\s\S])"
_SourceText = Annotated[str, Field(pattern=r"^\S(?:[\s\S]*\S)?" + _END)]


@dataclass(frozen=True, slots=True)
class _SourceDescriptor(Capability):
    id: str
    version: str
    domain: str
    provides: EvidenceRole
    requires_code_system: str
    implementation: str | None
    parameters_json: str

    def identity(self) -> tuple[str, str, str, EvidenceRole, str, str | None, str]:
        return (
            self.id,
            self.version,
            self.domain,
            self.provides,
            self.requires_code_system,
            self.implementation,
            self.parameters_json,
        )

    @property
    def parameters(self) -> dict[str, object]:
        return json.loads(self.parameters_json)


@dataclass(frozen=True, slots=True, init=False)
class SourceCapability(Capability):
    """Contribute a fresh candidate source to a pack's exact evidence roles.

    Each open calls the factory without arguments when ``parameters`` is
    omitted or empty. With nonempty parameters, the factory accepts one mapping
    containing a detached copy of the declared JSON values.

    The factory and its output execute in-process. A supplied implementation
    identity is the binding author's commitment to the implementation and any
    behavior it obtains from its environment. An omitted implementation
    identity allows local use and marks the binding as opaque.
    """

    _descriptor: _SourceDescriptor
    factory: _SourceFactory

    def __init__(
        self,
        *,
        id: str,
        version: str,
        domain: str,
        factory: _SourceFactory,
        provides: EvidenceRole,
        requires_code_system: str,
        implementation: str | None = None,
        parameters: Mapping[str, object] | None = None,
    ) -> None:
        if not callable(factory):
            raise TypeError("SourceCapability.factory must be callable")
        if parameters is not None and not isinstance(parameters, Mapping):
            raise TypeError("SourceCapability.parameters must be a mapping")
        descriptor = _SourceFields(
            id=id,
            source_version=version,
            domain=domain,
            provides=provides,
            requires_code_system=requires_code_system,
            implementation=implementation,
            parameters=dict(parameters) if parameters is not None else {},
        ).descriptor()
        object.__setattr__(self, "_descriptor", descriptor)
        object.__setattr__(self, "factory", factory)

    @property
    def id(self) -> str:
        return self._descriptor.id

    @property
    def version(self) -> str:
        return self._descriptor.version

    @property
    def domain(self) -> str:
        return self._descriptor.domain

    @property
    def provides(self) -> EvidenceRole:
        return self._descriptor.provides

    @property
    def requires_code_system(self) -> str:
        return self._descriptor.requires_code_system

    @property
    def implementation(self) -> str | None:
        return self._descriptor.implementation

    @property
    def parameters(self) -> dict[str, object]:
        return self._descriptor.parameters

    def _instantiate(self) -> CandidateSource:
        parameters = self.parameters
        if parameters:
            return cast(_ParameterizedFactory, self.factory)(parameters)
        return cast(_ZeroArgumentFactory, self.factory)()


class _SourceFields(BaseModel):
    """The same declarative fields are required for local and persisted sources."""

    model_config = ConfigDict(
        defer_build=True, strict=True, extra="forbid", regex_engine="python-re"
    )

    id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*" + _END)
    source_version: _SourceText
    domain: _SourceText
    provides: EvidenceRole
    requires_code_system: _SourceText
    implementation: _SourceText | None
    parameters: dict[str, object]

    def descriptor(self) -> _SourceDescriptor:
        try:
            parameters_json = json.dumps(
                _json_parameter(self.parameters, 0),
                sort_keys=True,
                allow_nan=False,
                separators=(",", ":"),
            )
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"SourceCapability.parameters must contain finite JSON values: {exc}"
            ) from exc
        return _SourceDescriptor(
            self.id,
            self.source_version,
            self.domain,
            self.provides,
            self.requires_code_system,
            self.implementation,
            parameters_json,
        )


def _json_parameter(value: object, depth: int) -> object:
    if depth > 32:
        raise ValueError("Exceeded the maximum JSON parameter nesting depth")
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    if isinstance(value, (list, tuple)):
        return [_json_parameter(item, depth + 1) for item in value]
    if isinstance(value, Mapping) and all(isinstance(key, str) for key in value):
        return {key: _json_parameter(item, depth + 1) for key, item in value.items()}
    raise TypeError("Expected a JSON scalar, array, or object with string keys")
