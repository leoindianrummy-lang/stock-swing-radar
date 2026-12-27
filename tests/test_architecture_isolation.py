"""Static architecture isolation tests for core/."""

from __future__ import annotations

import ast
from pathlib import Path
import re

CORE_DIR = Path(__file__).resolve().parent.parent / "core"
FORBIDDEN_LITERALS = {"US", "HK", "CN"}
FORBIDDEN_RAW_PATTERN = re.compile(r"""(['"])(US|HK|CN)\1""")


def test_core_contains_no_market_hardcoding_or_imports() -> None:
    py_files = sorted(CORE_DIR.rglob("*.py"))
    assert py_files, "Expected Python modules under core/"

    for py_file in py_files:
        source = py_file.read_text(encoding="utf-8")

        # 1. Raw text regex scan for quoted "US" / "HK" / "CN" literals anywhere in source.
        match = FORBIDDEN_RAW_PATTERN.search(source)
        assert match is None, (
            f"Hardcoded market literal {match.group(0)} found in {py_file.relative_to(CORE_DIR.parent)}"
        )

        # 2. AST scan for string constants and forbidden imports from markets.*.
        tree = ast.parse(source, filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                assert node.value.strip().upper() not in FORBIDDEN_LITERALS, (
                    f"Forbidden market string constant {node.value!r} in {py_file.name}:{node.lineno}"
                )
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith("markets"), (
                        f"core/ must not import markets ({alias.name}) in {py_file.name}"
                    )
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                assert not mod.startswith("markets"), (
                    f"core/ must not import from markets ({mod}) in {py_file.name}"
                )
