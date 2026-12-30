"""Modules load only when used, and lazy exports behave like imported names."""

import importlib
import os
import pickle
import subprocess
import sys

import pytest

import resolvekit

LAZY_PACKAGES = [
    "resolvekit",
    "resolvekit.calibration",
    "resolvekit._core",
    "resolvekit._core.api",
    "resolvekit._core.api.groups",
    "resolvekit._core.byod",
    "resolvekit._core.catalogue",
    "resolvekit._core.explain",
    "resolvekit._core.parse",
    "resolvekit._shared",
    "resolvekit._shared.build",
]


def _run(code: str) -> str:
    """Run *code* in a fresh process and return what it prints."""
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def test_import_loads_neither_pydantic_nor_the_engine() -> None:
    loaded = _run(
        "import sys, resolvekit;"
        "print(*sorted(m for m in sys.modules if m.startswith('resolvekit')));"
        "print({'pydantic', 'importlib.metadata', 'sqlite3'} & sys.modules.keys())"
    )
    assert loaded.splitlines() == [
        "resolvekit resolvekit._convenience resolvekit._core"
        " resolvekit._core.arguments resolvekit._core.config resolvekit._lazy",
        "set()",
    ]


@pytest.mark.parametrize("library", ["pandas", "polars"])
@pytest.mark.parametrize(
    "order", ["{0}, resolvekit", "resolvekit, {0}, resolvekit.{0}"]
)
def test_import_registers_the_accessors(library: str, order: str) -> None:
    pytest.importorskip(library)
    assert (
        _run(
            f"import sys, {order.format(library)};"
            f"print({library}.Series.resolvekit.__name__, 'pydantic' in sys.modules)"
        )
        == "SeriesAccessor False"
    )


def test_threads_can_import_the_package_and_an_accessor_together() -> None:
    pytest.importorskip("pandas")
    pytest.importorskip("polars")
    assert (
        _run(
            "from concurrent.futures import ThreadPoolExecutor;"
            "from importlib import import_module;"
            "from threading import Barrier;"
            "names = ['pandas', 'resolvekit.polars', 'resolvekit'];"
            "start = Barrier(3);"
            "load = lambda name: (start.wait(), import_module(name));"
            "print(len([*ThreadPoolExecutor(3).map(load, names)]))"
        )
        == "3"
    )


@pytest.mark.parametrize("module", ["None", "types.ModuleType('stub')"])
def test_import_ignores_a_blocked_or_stubbed_library(module: str) -> None:
    code = (
        "import sys, types;"
        f"sys.modules['pandas'] = sys.modules['polars'] = {module};"
        "import resolvekit; print('ok')"
    )
    assert _run(code) == "ok"


def test_first_resolve_skips_modules_it_does_not_use() -> None:
    loaded = _run(
        "import sys, resolvekit;"
        "assert resolvekit.resolve_id('France') == 'country/FRA';"
        "resolvekit.reset();"
        "print(*sys.modules)"
    ).split()
    unused = (
        "resolvekit.calibration.dataset",
        "resolvekit.calibration.evaluation",
        "resolvekit.catalogues",
        "resolvekit._core.api.bulk",
        "resolvekit._core.byod",
        "resolvekit._core.catalogue.snapshot",
        "resolvekit._core.explain.renderers",
        "resolvekit._core.groups",
        "resolvekit._core.parse",
        "resolvekit._shared.build.base_builder",
    )
    assert not [module for module in loaded if module.startswith(unused)]


def test_a_place_as_parent_skips_what_only_groups_need() -> None:
    loaded = _run(
        "import sys, resolvekit;"
        "resolver = resolvekit.Resolver.auto(domains=['geo'], warm=False);"
        "assert resolver.within('country/FRA', to='iso3');"
        "assert resolver.within('Austria') == [];"
        "scope = {'parent_ids': ['country/FRA']};"
        "assert resolver.resolve_id('Guadeloupe', context=scope) == 'country/GLP';"
        "print(*sys.modules)"
    ).split()
    unused = (
        "resolvekit._core.api.bulk",
        "resolvekit._core.api.group_columns",
        "resolvekit._core.api.group_values",
        "resolvekit._core.groups",
    )
    assert not [module for module in loaded if module.startswith(unused)]
    assert "resolvekit._core.api.group" not in loaded


def test_submodules_need_no_import_statement() -> None:
    assert (
        _run(
            "import resolvekit as rk;"
            "print(rk.catalogues.__name__, rk.specs.Column.__name__)"
        )
        == "resolvekit.catalogues Column"
    )


@pytest.mark.parametrize(
    "statement",
    [
        "from resolvekit.core.model import SuggestionResult",
        "from resolvekit.extensions import TraceSink",
        "import resolvekit.packs.geo",
        "from resolvekit import shared",
        "import resolvekit; resolvekit.core.model",
    ],
)
def test_private_packages_name_the_public_modules(statement: str) -> None:
    with pytest.raises(ImportError, match=r"resolvekit\.types"):
        exec(statement, {})


def test_the_error_for_a_pickle_of_an_earlier_version_names_the_pickle() -> None:
    with pytest.raises(ImportError, match="pickle"):
        pickle.loads(b"cresolvekit.core.model.result\nResolutionResult\n.")


@pytest.mark.parametrize("package", LAZY_PACKAGES)
def test_every_lazy_name_resolves(package: str) -> None:
    module = importlib.import_module(package)
    assert module.__all__
    names = [name for name in dir(module) if not name.startswith("__")]
    assert set(module.__all__) <= set(dir(module))
    for name in names:
        assert getattr(module, name) is not None
    with pytest.raises(AttributeError, match="has no attribute 'missing'"):
        module.missing  # noqa: B018 - the access is what raises


def test_threads_can_use_different_names_first() -> None:
    # A pause before each import lets the threads meet inside the import cycles.
    assert (
        _run(
            """
import sys, threading, time
import resolvekit as rk

class Pause:
    def find_spec(self, name, path=None, target=None):
        if name.startswith("resolvekit"):
            time.sleep(0.002)

sys.meta_path.insert(0, Pause())
uses = [
    lambda: rk.BulkResult,
    lambda: rk.ParseResult,
    lambda: rk.ResolutionContext,
    lambda: rk.AmbiguousResolutionError,
    lambda: rk.Snapshot,
    lambda: rk.catalogues,
    lambda: rk.configure(),
    lambda: rk.resolve_id("France"),
    lambda: rk.modules(),
]
start = threading.Barrier(len(uses))
errors = []

def run(use):
    start.wait()
    try:
        use()
    except Exception as error:
        errors.append(repr(error))

threads = [threading.Thread(target=run, args=[use]) for use in uses]
for thread in threads:
    thread.start()
for thread in threads:
    thread.join()
print(errors)
"""
        )
        == "[]"
    )


def test_lazy_exports_are_the_defining_objects() -> None:
    from resolvekit._core.errors import ResolutionError
    from resolvekit._core.model.result import ResolutionResult

    assert resolvekit.ResolutionError is ResolutionError
    assert resolvekit.ResolutionResult is ResolutionResult
    assert pickle.loads(pickle.dumps(resolvekit.EntityRecord)) is (
        resolvekit.EntityRecord
    )
    assert "__version__" in dir(resolvekit)
    assert isinstance(resolvekit.__version__, str)


def test_star_import_binds_the_public_names() -> None:
    assert (
        _run(
            "from resolvekit import *; import resolvekit;"
            "print(all(n in globals() for n in resolvekit.__all__))"
        )
        == "True"
    )
