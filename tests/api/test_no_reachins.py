"""Architecture tests for limits between parts and private reach-ins in api/."""

import ast
import re
from collections.abc import Iterator
from functools import cache
from importlib.util import resolve_name
from pathlib import Path
from typing import NamedTuple

import pytest

_SRC = Path(__file__).parents[2] / "src"
_API_DIR = _SRC / "resolvekit" / "core" / "api"
_PATTERN = re.compile(r'getattr\([^,]+,\s*"_(packs|stores|pack_id)"')


def test_no_private_runner_reachins() -> None:
    """Require API modules to use backend methods for runner data."""
    violations: list[str] = []
    for path in sorted(_API_DIR.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        for lineno, line in enumerate(text.splitlines(), 1):
            if _PATTERN.search(line):
                violations.append(
                    f"{path.relative_to(_API_DIR)}:{lineno}: {line.strip()}"
                )
    assert not violations, (
        "Found getattr reach-ins on private runner attributes:\n"
        + "\n".join(violations)
    )


def test_query_collaborators_do_not_import_api_consumers() -> None:
    """Reject runtime dependencies including deferred imports in functions."""
    api = "resolvekit.core.api"
    consumers = {
        f"{api}.{name}"
        for name in ("bulk", "entities", "loading", "resolver", "search")
    }
    for path in sorted((_API_DIR / "query").glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        # Context coercion refers to Resolver only in type annotations.
        type_only = {
            child
            for guard in tree.body
            if isinstance(guard, ast.If)
            and isinstance(guard.test, ast.Name)
            and guard.test.id == "TYPE_CHECKING"
            for child in guard.body
        }
        for node in ast.walk(tree):
            if node in type_only:
                continue
            if isinstance(node, ast.Import):
                targets = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                module = resolve_name(
                    "." * node.level + (node.module or ""), f"{api}.query"
                )
                targets = [f"{module}.{alias.name}" for alias in node.names]
            else:
                continue
            for target in targets:
                assert not any(
                    target == consumer or target.startswith(f"{consumer}.")
                    for consumer in consumers
                ), f"{path.name}:{node.lineno} imports {target}"


class _Rule(NamedTuple):
    """Modules under `importers` must not import anything under `forbidden`.

    A module may always import the forbidden part that contains it.
    """

    importers: str
    forbidden: tuple[str, ...]


_PACKS = tuple(
    f"resolvekit.packs.{init.parent.name}"
    for init in sorted((_SRC / "resolvekit" / "packs").glob("*/__init__.py"))
)

# The "Must not" import limits of the layout table in CONTRIBUTING.md.
_IMPORT_RULES = {
    "evals": _Rule("resolvekit", ("resolvekit.evals",)),
    "packs": _Rule("resolvekit.packs", (*_PACKS, "resolvekit.core.api")),
    "shared": _Rule("resolvekit.shared", _PACKS),
    "core-engine": _Rule("resolvekit.core.engine", (*_PACKS, "resolvekit.core.api")),
    "calibration": _Rule("resolvekit.calibration", ("resolvekit.core.api",)),
    "builder": _Rule("resolvekit", ("resolvekit.builder",)),
}


def _within(module: str, part: str) -> bool:
    return module == part or module.startswith(f"{part}.")


def _type_checking_nodes(tree: ast.Module) -> set[ast.AST]:
    return {
        node
        for guard in ast.walk(tree)
        if isinstance(guard, ast.If)
        and ast.unparse(guard.test) in ("TYPE_CHECKING", "typing.TYPE_CHECKING")
        for statement in guard.body
        for node in ast.walk(statement)
    }


def _forbidden_imports(
    tree: ast.Module, *, module: str, is_package: bool, rule: _Rule
) -> Iterator[tuple[int, str]]:
    """Yield the line and target of each runtime import that breaks the rule."""
    package = module if is_package else module.rpartition(".")[0]
    forbidden = [part for part in rule.forbidden if not _within(module, part)]
    type_only = _type_checking_nodes(tree)
    for node in ast.walk(tree):
        if node in type_only:
            continue
        if isinstance(node, ast.Import):
            base, targets = None, [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = resolve_name("." * node.level + (node.module or ""), package)
            targets = [f"{base}.{alias.name}" for alias in node.names]
        else:
            continue
        # `from x import y` may load the submodule x.y, so check both forms.
        if base and any(_within(base, part) for part in forbidden):
            targets = [base]
        for target in targets:
            if any(_within(target, part) for part in forbidden):
                yield node.lineno, target


@cache
def _source_modules() -> tuple[tuple[Path, str, ast.Module], ...]:
    modules = []
    for path in sorted(_SRC.rglob("*.py")):
        parts = path.relative_to(_SRC).with_suffix("").parts
        name = ".".join(parts[:-1] if parts[-1] == "__init__" else parts)
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        modules.append((path, name, tree))
    return tuple(modules)


@pytest.mark.parametrize("rule", _IMPORT_RULES.values(), ids=_IMPORT_RULES.keys())
def test_import_limits(rule: _Rule) -> None:
    """Enforce one row of the layout table, including function-level imports."""
    modules = _source_modules()
    checked = [
        (path, name, tree)
        for path, name, tree in modules
        if _within(name, rule.importers)
    ]
    # A renamed directory must not leave a rule with nothing to check.
    assert checked, f"no files to check under {rule.importers}"
    assert _PACKS, "no packs found"
    assert set(rule.forbidden) <= {name for _, name, _ in modules}
    violations = [
        f"{path.relative_to(_SRC.parent)}:{line}: imports {target}"
        for path, name, tree in checked
        for line, target in _forbidden_imports(
            tree,
            module=name,
            is_package=path.name == "__init__.py",
            rule=rule,
        )
    ]
    assert not violations, "Forbidden imports:\n" + "\n".join(violations)


def test_import_limits_catch_forbidden_imports() -> None:
    """Catch absolute, relative and deferred imports, but not type-only ones."""
    source = """
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from resolvekit.packs.geo import GeoPack

import resolvekit.packs.org.pack


def load():
    from ..packs import custom
"""
    found = _forbidden_imports(
        ast.parse(source),
        module="resolvekit.shared.example",
        is_package=False,
        rule=_IMPORT_RULES["shared"],
    )
    assert sorted(found) == [
        (7, "resolvekit.packs.org.pack"),
        (11, "resolvekit.packs.custom"),
    ]


# A string that is a domain, a dotted type or module of one, or the path of a pack.
_DOMAIN_STRING = re.compile(
    rf"(?:{'|'.join(part.rpartition('.')[2] for part in _PACKS)})(?:\.\S*)?"
    r"|resolvekit\.packs(?:\.\S*)?"
)
_DOMAIN_FREE = ("core", "shared", "capabilities")
# The files that still name a domain or import a pack.
_NAMES_DOMAINS = {
    "capabilities/_compiler.py",
    # "custom" is also a kind of capability.
    "capabilities/_declarations.py",
    "core/api/loading/module_catalog.py",
    "core/api/loading/pack_loader.py",
    "core/api/query/context.py",
    "core/api/resolver.py",
    "core/byod/build.py",
    "core/byod/builder.py",
    "core/byod/prepare.py",
    "core/catalogue/identity.py",
    "core/engine/suggest_rank.py",
    "core/linking/containment.py",
    "core/registry/__init__.py",
    "core/renamed.py",
    "shared/build/base_builder.py",
    "shared/sources/symspell_base.py",
}


def _domain_mentions(
    tree: ast.Module, *, module: str, is_package: bool
) -> Iterator[tuple[int, str]]:
    """Yield each domain name in a string, docstrings aside, and each pack import."""
    docstrings = {node.value for node in ast.walk(tree) if isinstance(node, ast.Expr)}
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and node not in docstrings
            and _DOMAIN_STRING.fullmatch(node.value)
        ):
            yield node.lineno, repr(node.value)
    rule = _Rule(module, ("resolvekit.packs",))
    yield from _forbidden_imports(tree, module=module, is_package=is_package, rule=rule)


def test_only_listed_files_name_domains() -> None:
    """Domain names and rules belong to the packs."""
    found: dict[str, list[tuple[int, str]]] = {}
    for part in _DOMAIN_FREE:
        modules = [
            source
            for source in _source_modules()
            if _within(source[1], f"resolvekit.{part}")
        ]
        assert modules, f"no files to check under {part}"
        for path, name, tree in modules:
            mentions = _domain_mentions(
                tree, module=name, is_package=path.name == "__init__.py"
            )
            if mentions := sorted(mentions):
                found[path.relative_to(_SRC / "resolvekit").as_posix()] = mentions
    unlisted = {file: found[file] for file in found.keys() - _NAMES_DOMAINS}
    assert not unlisted, f"Move these to a pack: {unlisted}"
    stale = _NAMES_DOMAINS - found.keys()
    assert not stale, f"Remove these from _NAMES_DOMAINS: {sorted(stale)}"


def test_domain_mentions_are_found_outside_docstrings_and_type_imports() -> None:
    source = """
'''geo'''
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from resolvekit.packs.geo import GeoPack

RANK = {"geo": 0}
PREFIX = f"org.{RANK}"
OTHER = ("a custom rule", "geography")


def load():
    from resolvekit.packs import _places
    return import_module("resolvekit.packs.org")
"""
    found = _domain_mentions(
        ast.parse(source), module="resolvekit.core.example", is_package=False
    )
    assert sorted(found) == [
        (8, "'geo'"),
        (9, "'org.'"),
        (14, "resolvekit.packs"),
        (15, "'resolvekit.packs.org'"),
    ]
