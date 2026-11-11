"""Python source checks: syntax, package-facade purity, wildcard imports, and test placement."""

from __future__ import annotations

import ast
from pathlib import Path
from typing import List

from .common import Finding, ROOT

PYTHON_ROOTS = ("tools", "python")
EXCLUDED_PARTS = {"__pycache__", ".venv", "data", ".local"}
FACADE_ASSIGNMENTS = {"__all__", "__version__"}


def python_source_paths() -> List[Path]:
    """Maintained Python sources under `tools/` and `python/`, excluding vendored and generated trees."""
    return sorted(
        path
        for root in PYTHON_ROOTS
        for path in (ROOT / root).rglob("*.py")
        if not EXCLUDED_PARTS.intersection(path.relative_to(ROOT).parts)
    )


def _facade_findings(tree: ast.Module, path: str) -> List[Finding]:
    findings: List[Finding] = []
    for node in tree.body:
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            continue
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        if (
            isinstance(node, ast.Assign)
            and all(isinstance(target, ast.Name) and target.id in FACADE_ASSIGNMENTS for target in node.targets)
        ):
            continue
        findings.append(Finding("implementation_in_python_facade", path, node.lineno,
                                "package facades contain only docs, imports, __all__, and __version__"))
    return findings


def python_findings(text: str, path: str) -> List[Finding]:
    """Validate Python syntax, package-facade purity, wildcard imports, and test placement."""
    try:
        tree = ast.parse(text, filename=path)
    except SyntaxError as error:
        return [Finding("invalid_python_source", path, error.lineno or 1, error.msg)]
    findings: List[Finding] = []
    test_file = "tests" in Path(path).parts
    if Path(path).name == "__init__.py" and not test_file:
        findings.extend(_facade_findings(tree, path))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and any(alias.name == "*" for alias in node.names):
            findings.append(Finding("python_wildcard_import", path, node.lineno, "name imported symbols explicitly"))
        if test_file:
            continue
        is_case = isinstance(node, ast.ClassDef) and any(ast.unparse(base).rsplit(".", 1)[-1] == "TestCase" for base in node.bases)
        is_test = isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_")
        if is_case or is_test:
            findings.append(Finding("python_test_in_production", path, node.lineno, "tests belong under python/tests/"))
    return findings


def collect_python_findings() -> List[Finding]:
    """Run the Python source checks over every maintained Python tree."""
    return [
        finding
        for path in python_source_paths()
        for finding in python_findings(path.read_text(encoding="utf-8"), path.relative_to(ROOT).as_posix())
    ]
