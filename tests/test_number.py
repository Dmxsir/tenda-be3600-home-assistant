"""Regression checks for stable bandwidth-control names."""

from __future__ import annotations

import ast
from pathlib import Path
import unittest


class NumberNameTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.path = (
            Path(__file__).parents[1]
            / "custom_components"
            / "tenda_be3600"
            / "number.py"
        )
        tree = ast.parse(cls.path.read_text(encoding="utf-8"))
        selected = [
            node
            for node in tree.body
            if isinstance(node, (ast.Assign, ast.FunctionDef))
            and (
                any(
                    isinstance(target, ast.Name)
                    and target.id == "_UNKNOWN_CLIENT_NAMES"
                    for target in getattr(node, "targets", [])
                )
                or getattr(node, "name", None) == "_client_name"
            )
        ]
        module = ast.Module(
            body=[ast.parse("from __future__ import annotations").body[0], *selected],
            type_ignores=[],
        )
        namespace: dict[str, object] = {}
        exec(compile(module, str(cls.path), "exec"), namespace)
        cls.client_name = staticmethod(namespace["_client_name"])

    def test_unknown_router_placeholder_keeps_previous_name(self) -> None:
        self.assertEqual(
            self.client_name({"hostname": "unknow"}, "Garden Water"),
            "Garden Water",
        )

    def test_real_router_name_replaces_fallback(self) -> None:
        self.assertEqual(
            self.client_name({"hostname": "home assistant"}, "MAC"),
            "home assistant",
        )


if __name__ == "__main__":
    unittest.main()
