"""A test inside another function never runs and nobody notices. That happened once, with the Black Death stories."""

import ast
from pathlib import Path


def test_no_test_is_hidden_inside_a_function():
    hidden = []
    for path in sorted(Path(__file__).parent.glob("test_*.py")):
        for outer in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(outer, (ast.FunctionDef, ast.AsyncFunctionDef)):
                hidden += [f"{path.name}:{inner.lineno} {inner.name}" for inner in ast.walk(outer)
                           if inner is not outer and isinstance(inner, ast.FunctionDef) and inner.name.startswith("test")]
    assert hidden == []
