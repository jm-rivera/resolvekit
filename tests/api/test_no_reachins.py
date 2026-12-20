"""Guard: api/ must contain no getattr reach-ins on private runner attributes."""

import ast
import re
from importlib.util import resolve_name
from pathlib import Path

_API_DIR = Path(__file__).parent.parent.parent / "src" / "resolvekit" / "core" / "api"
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
