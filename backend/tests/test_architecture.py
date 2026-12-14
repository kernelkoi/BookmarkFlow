"""Rules of the layering that a test can check.

The entry layers hold no SQL, and no route hides another.
"""

import ast
from pathlib import Path

from fastapi import FastAPI
from starlette.routing import Route

from tests.app_helpers import build_test_app

APP_DIR = Path(__file__).resolve().parents[1] / "app"
ENTRY_DIRS = (APP_DIR / "api", APP_DIR / "mcp")
DATABASE_MODULES = frozenset({"sqlite3"})
DATABASE_CALLS = frozenset(
    {"execute", "executemany", "executescript", "connect", "cursor", "transaction"}
)
SQL_STATEMENTS = (
    "SELECT ",
    "INSERT ",
    "UPDATE ",
    "DELETE ",
    "CREATE ",
    "ALTER ",
    "DROP ",
    "PRAGMA ",
    "WITH ",
)


def entry_files() -> list[Path]:
    return sorted(path for folder in ENTRY_DIRS for path in folder.rglob("*.py"))


def docstring_ids(tree: ast.Module) -> set[int]:
    """The string constants that are docstrings: a docstring may talk about SQL, code may not."""
    found: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            first = node.body[0] if node.body else None
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                found.add(id(first.value))
    return found


def holds_sql(text: str) -> bool:
    return text.lstrip().upper().startswith(SQL_STATEMENTS)


def imported_modules(node: ast.AST) -> list[str]:
    """The modules an ``import`` statement names; nothing for any other statement."""
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    if isinstance(node, ast.ImportFrom):
        return [node.module or ""]
    return []


def database_use(path: Path) -> list[str]:
    """How the file at ``path`` reaches into the database itself; empty when it does not."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docstrings = docstring_ids(tree)
    problems: list[str] = []
    for node in ast.walk(tree):
        for module in imported_modules(node):
            if module.split(".")[0] in DATABASE_MODULES:
                problems.append(f"imports {module} (line {node.lineno})")
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr in DATABASE_CALLS:
                problems.append(f"calls .{node.func.attr}() (line {node.lineno})")
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if id(node) not in docstrings and holds_sql(node.value):
                problems.append(f"holds SQL (line {node.lineno}): {node.value[:40]!r}")
    return problems


def endpoints(app: FastAPI) -> list[tuple[str, set[str]]]:
    """Every ``(path, methods)`` the application answers.

    Routers included under a prefix, which ``app.routes`` holds as one object, are flattened.
    """
    found: list[tuple[str, set[str]]] = []
    for route in app.routes:
        if isinstance(route, Route):
            found.append((route.path, set(route.methods or ())))
        elif hasattr(route, "effective_route_contexts"):  # a router included under a prefix
            for context in route.effective_route_contexts():
                found.append((context.path, set(context.methods)))
    return found


def test_the_entry_layers_are_scanned() -> None:
    names = {path.name for path in entry_files()}
    assert {"__init__.py", "deps.py", "sources.py", "system.py", "server.py"} <= names


def test_the_entry_layers_hold_no_sql() -> None:
    offenders = {
        path.relative_to(APP_DIR).as_posix(): problems
        for path in entry_files()
        if (problems := database_use(path))
    }
    assert offenders == {}


def test_health_has_exactly_one_route(tmp_path: Path) -> None:
    found = endpoints(build_test_app(tmp_path))
    assert [methods for path, methods in found if path == "/api/health"] == [{"GET"}]


def test_no_route_is_hidden_behind_another(tmp_path: Path) -> None:
    """A request reaches the first route that matches, so a second one would never run."""
    seen: set[tuple[str, str]] = set()
    for path, methods in endpoints(build_test_app(tmp_path)):
        for method in sorted(methods):
            assert (path, method) not in seen, f"{method} {path} is declared twice"
            seen.add((path, method))
    assert {"/api/sources", "/api/sources/scan"} <= {path for path, _ in seen}


def test_the_children_routes_are_read_only(tmp_path: Path) -> None:
    """The ordered-node page is one GET per scope; no write entry is added with it."""
    found = dict(endpoints(build_test_app(tmp_path)))
    assert found["/api/sources/{source_id}/children"] == {"GET"}
    assert found["/api/workspace/children"] == {"GET"}


def test_the_ordered_node_layer_stays_in_the_service_layer() -> None:
    """The shared reader is a service module: it imports no entry layer."""
    path = APP_DIR / "services" / "library" / "ordered_nodes.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    imported = {module for node in ast.walk(tree) for module in imported_modules(node)}
    entry = {"app.api", "app.mcp", "app.main"}
    assert not {module for module in imported if module in entry}
