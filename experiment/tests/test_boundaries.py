"""The contract is the only path: exp_server imports no backend or tool-server code."""

from __future__ import annotations

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "exp_server"
FORBIDDEN = ("agent_lc", "agent_server", "ucp_mcp", "harness", "langchain", "langgraph")


def test_no_backend_imports() -> None:
    found = []
    for path in SRC.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            for name in names:
                if name.split(".")[0] in FORBIDDEN:
                    found.append(f"{path.name}: {name}")
    assert not found, found
