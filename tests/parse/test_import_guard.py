"""Tests for the import boundary of the parse package."""

from __future__ import annotations

import ast
import importlib.util
from importlib.resources import files


def test_parse_modules_do_not_import_api_or_packs() -> None:
    parse_package = "resolvekit._core.parse"
    forbidden_packages = ("resolvekit._core.api", "resolvekit._packs")
    violations: list[str] = []
    for path in files(parse_package).iterdir():
        if not path.name.endswith(".py"):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imports = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                module = importlib.util.resolve_name(
                    "." * node.level + (node.module or ""), parse_package
                )
                imports = [module, *(f"{module}.{alias.name}" for alias in node.names)]
            else:
                continue
            if any(
                name == package or name.startswith(f"{package}.")
                for name in imports
                for package in forbidden_packages
            ):
                violations.append(f"{path.name}:{node.lineno}")
    assert not violations
