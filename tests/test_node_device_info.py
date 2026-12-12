"""Checks for mesh-node Device Registry metadata."""

from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace
from typing import Any
import unittest

DOMAIN = "tenda_be3600"
SNAPSHOT = {
    "nodes": [
        {"sn": "NODE-A", "node_type": "controller", "name": "Main"},
        {"sn": "NODE-B", "node_type": "agent", "name": "Agent"},
    ]
}


class DeviceRegistry:
    def __init__(self, devices: dict[tuple[str, str], str]) -> None:
        self.devices = devices

    def async_get_device(self, *, identifiers):
        (identifier,) = identifiers
        device_id = self.devices.get(identifier)
        return SimpleNamespace(id=device_id) if device_id else None


class NodeDeviceInfoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        path = (
            Path(__file__).parents[1]
            / "custom_components"
            / "tenda_be3600"
            / "coordinator.py"
        )
        tree = ast.parse(path.read_text(encoding="utf-8"))
        functions = [
            node
            for node in tree.body
            if isinstance(node, ast.FunctionDef)
            and node.name in {"controller_sn", "node_device_info"}
        ]
        module = ast.Module(
            body=[ast.parse("from __future__ import annotations").body[0], *functions],
            type_ignores=[],
        )
        cls.namespace: dict[str, Any] = {}
        exec(compile(module, str(path), "exec"), cls.namespace)

    def _info(self, node_sn: str, *, supports_via_id: bool, devices=None) -> dict:
        registry = DeviceRegistry(devices or {})
        self.namespace.update(
            DOMAIN=DOMAIN,
            DeviceInfo=dict,
            _SUPPORTS_VIA_DEVICE_ID=supports_via_id,
            dr=SimpleNamespace(async_get=lambda hass: registry),
        )
        node = next(node for node in SNAPSHOT["nodes"] if node["sn"] == node_sn)
        return self.namespace["node_device_info"](None, SNAPSHOT, node, "192.0.2.1")

    def test_satellite_uses_via_device_id(self) -> None:
        info = self._info(
            "NODE-B",
            supports_via_id=True,
            devices={(DOMAIN, "NODE-A"): "controller-device-id"},
        )
        self.assertEqual(info["via_device_id"], "controller-device-id")
        self.assertNotIn("via_device", info)

    def test_satellite_omits_link_until_controller_is_registered(self) -> None:
        info = self._info("NODE-B", supports_via_id=True)
        self.assertNotIn("via_device_id", info)
        self.assertNotIn("via_device", info)

    def test_older_home_assistant_keeps_via_device(self) -> None:
        info = self._info("NODE-B", supports_via_id=False)
        self.assertEqual(info["via_device"], (DOMAIN, "NODE-A"))
        self.assertNotIn("via_device_id", info)

    def test_controller_has_no_via_link(self) -> None:
        info = self._info(
            "NODE-A",
            supports_via_id=True,
            devices={(DOMAIN, "NODE-A"): "controller-device-id"},
        )
        self.assertEqual(info["configuration_url"], "http://192.0.2.1")
        self.assertNotIn("via_device_id", info)
        self.assertNotIn("via_device", info)


if __name__ == "__main__":
    unittest.main()
