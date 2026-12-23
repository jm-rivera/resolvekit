"""Package exports that are imported on first use.

A package that imports everything it exports makes ``import resolvekit`` load
modules, and build pydantic models, that most programs never use.
"""

import sys
from collections.abc import Callable, Mapping, Sequence
from importlib import import_module


def lazy_exports(
    package: str,
    exports: Mapping[str, Sequence[str]],
    *,
    submodules: Sequence[str] = (),
) -> tuple[Callable[[str], object], Callable[[], list[str]]]:
    """Return the ``__getattr__`` and ``__dir__`` of *package*.

    Args:
        package: The ``__name__`` of the package.
        exports: The exported names, by the module that defines them.
        submodules: Submodules to offer as attributes without an import statement.
    """
    sources = {name: module for module, names in exports.items() for name in names}

    def getattr_(name: str) -> object:
        if name in sources:
            value = getattr(import_module(sources[name]), name)
        elif name in submodules:
            value = import_module(f"{package}.{name}")
        else:
            raise AttributeError(f"module {package!r} has no attribute {name!r}")
        # Later uses then find the name without calling this function.
        setattr(sys.modules[package], name, value)
        return value

    def dir_() -> list[str]:
        return sorted({*vars(sys.modules[package]), *sources, *submodules})

    return getattr_, dir_
