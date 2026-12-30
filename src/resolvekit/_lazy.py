"""Package exports that are imported on first use.

Importing every export up front would make ``import resolvekit`` load modules, and
build pydantic models, that most programs never use.
"""

import sys
from collections.abc import Callable, Mapping, Sequence
from importlib import import_module

# What to use instead of a package that is now private.
PUBLIC_MODULES = (
    "resolvekit, resolvekit.types, resolvekit.errors or resolvekit.capabilities"
)


def load_core() -> None:
    """Import the resolver, and with it most modules that lazy names come from.

    Those modules import each other. Threads that entered them at different points
    would wait for one another, so every public entry point starts here.
    """
    import_module("resolvekit._core.api.resolver")


def lazy_exports(
    package: str,
    exports: Mapping[str, Sequence[str]],
    *,
    submodules: Sequence[str] = (),
    before: Callable[[], None] | None = None,
    removed: Mapping[str, str] | None = None,
) -> tuple[Callable[[str], object], Callable[[], list[str]]]:
    """Return the ``__getattr__`` and ``__dir__`` of *package*.

    Args:
        package: The ``__name__`` of the package.
        exports: The exported names, by the module that defines them.
        submodules: Submodules to offer as attributes without an import statement.
        before: Called before a module is imported.
        removed: What to use instead of each name that the package used to have.
    """
    sources = {name: module for module, names in exports.items() for name in names}

    def getattr_(name: str) -> object:
        if removed is not None and name in removed:
            # ``from package import name`` hides the text of an AttributeError.
            raise ImportError(f"{package}.{name} is removed; use {removed[name]}")
        if name not in sources and name not in submodules:
            raise AttributeError(f"module {package!r} has no attribute {name!r}")
        if before is not None:
            before()
        if name in sources:
            value = getattr(import_module(sources[name]), name)
        else:
            value = import_module(f"{package}.{name}")
        # Later uses then find the name without calling this function.
        setattr(sys.modules[package], name, value)
        return value

    def dir_() -> list[str]:
        return sorted({*vars(sys.modules[package]), *sources, *submodules})

    return getattr_, dir_
