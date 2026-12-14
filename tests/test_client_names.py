"""Checks for syncing client names from Home Assistant to the router."""

from __future__ import annotations

import ast
import asyncio
import logging
from pathlib import Path
from types import SimpleNamespace
import unittest


class TendaError(Exception):
    pass


class HomeAssistantError(Exception):
    pass


class Store:
    """In-memory stand-in for homeassistant.helpers.storage.Store."""

    saved: dict[str, dict] = {}

    def __init__(self, hass, version, key, private=False) -> None:
        self.key, self.private = key, private
        self.saves = 0

    async def async_load(self):
        return Store.saved.get(self.key)

    def async_delay_save(self, data_func, delay) -> None:
        self.saves += 1
        Store.saved[self.key] = data_func()

    async def async_remove(self) -> None:
        Store.saved.pop(self.key, None)


def load_module() -> dict:
    path = (
        Path(__file__).parents[1] / "custom_components" / "tenda_be3600" / "client_names.py"
    )
    tree = ast.parse(path.read_text(encoding="utf-8"))
    body = [
        node
        for node in tree.body
        if not isinstance(node, (ast.Import, ast.ImportFrom))
    ]
    namespace = {
        "Any": object,
        "Iterable": object,
        "Mapping": object,
        "HomeAssistant": object,
        "HomeAssistantError": HomeAssistantError,
        "Store": Store,
        "TendaError": TendaError,
        "DOMAIN": "tenda_be3600",
        "callback": lambda function: function,
        "logging": logging,
        "re": __import__("re"),
        "dr": SimpleNamespace(CONNECTION_NETWORK_MAC="mac"),
        "er": SimpleNamespace(),
    }
    module = ast.Module(
        body=[ast.parse("from __future__ import annotations").body[0], *body],
        type_ignores=[],
    )
    exec(compile(module, str(path), "exec"), namespace)
    return namespace


NS = load_module()


class FakeApi:
    def __init__(self, clients, fail_read=False, fail_macs=()) -> None:
        self.clients = clients
        self.fail_read = fail_read
        self.fail_macs = set(fail_macs)
        self.reads: list[bool] = []
        self.writes: list[tuple] = []

    async def async_get_snapshot(self, *, require_qos=False):
        self.reads.append(require_qos)
        if self.fail_read:
            raise TendaError("Missing encrypted response data")
        return {"clients": [dict(client) for client in self.clients]}

    async def async_set_client_bandwidth(self, mac, upload, download, hostname=None):
        if mac in self.fail_macs:
            raise TendaError("Router rejected client settings")
        self.writes.append((mac, upload, download, hostname))


def registry(entities=(), devices=(), new_style=False):
    entity_registry = SimpleNamespace(entities=list(entities))
    by_id = {str(i): d for i, d in enumerate(devices)}
    # Home Assistant 2026.12+ yields entries when iterating; older versions IDs.
    device_registry = SimpleNamespace(
        devices=list(devices) if new_style else by_id, async_get=by_id.get
    )
    NS["er"] = SimpleNamespace(
        async_get=lambda hass: entity_registry,
        async_entries_for_config_entry=lambda reg, entry_id: [
            entity for entity in reg.entities if entity.config_entry_id == entry_id
        ],
    )
    NS["dr"] = SimpleNamespace(
        CONNECTION_NETWORK_MAC="mac", async_get=lambda hass: device_registry
    )


def tracker(mac, name, entry_id="entry"):
    return SimpleNamespace(
        domain="device_tracker",
        platform="tenda_be3600",
        unique_id=mac,
        name=name,
        config_entry_id=entry_id,
    )


def device(mac, name, name_by_user=None, identifiers=()):
    return SimpleNamespace(
        connections={("mac", mac)},
        identifiers=set(identifiers),
        name=name,
        name_by_user=name_by_user,
    )


def entry_for(api, stored=None):
    Store.saved = {}
    store = NS["ClientNameStore"](None, "entry")
    store.names = dict(stored or {})
    refreshes = []

    async def refresh():
        refreshes.append(True)

    coordinator = SimpleNamespace(
        api=api,
        client_names=store,
        sync_lock=asyncio.Lock(),
        async_request_refresh=refresh,
    )
    return SimpleNamespace(entry_id="entry", runtime_data=coordinator), refreshes


class NameRuleTests(unittest.TestCase):
    def test_placeholders_and_mac_addresses_are_not_names(self) -> None:
        valid = NS["valid_client_name"]
        for value in ("unknown", " Unknow ", "--", "n/a", "", None, 3,
                      "02:10:00:00:00:01", "02-10-00-00-00-01", "021000000001"):
            self.assertIsNone(valid(value), value)
        self.assertEqual(valid("  Garden   Pump "), "Garden Pump")
        self.assertEqual(valid("deadbeef cafe"), "deadbeef cafe")

    def test_first_valid_source_wins(self) -> None:
        names = NS["collect_client_names"](
            ["02-10-00-00-00-01", "02:10:00:00:00:02", "bad"],
            {"02:10:00:00:00:01": "unknow"},
            {"02:10:00:00:00:01": "Kitchen TV", "02:10:00:00:00:02": "Phone"},
            {"02:10:00:00:00:02": "Old phone"},
        )
        self.assertEqual(
            names,
            {"02:10:00:00:00:01": "Kitchen TV", "02:10:00:00:00:02": "Phone"},
        )

    def test_registry_names_skip_tenda_devices_and_prefer_user_names(self) -> None:
        registry(
            entities=[
                tracker("02:10:00:00:00:01", "My Laptop"),
                tracker("02:10:00:00:00:09", "Other entry", entry_id="other"),
                tracker("02:10:00:00:00:03", None),
            ],
            devices=[
                device("02:10:00:00:00:02", "esp-1234", name_by_user="Boiler"),
                device("02-10-00-00-00-03", "Printer"),
                device("02:10:00:00:00:04", "Mesh", identifiers={("tenda_be3600", "SN")}),
            ],
        )
        trackers, devices = NS["registry_client_names"](None, "entry")
        self.assertEqual(trackers, {"02:10:00:00:00:01": "My Laptop"})
        self.assertEqual(
            devices,
            {"02:10:00:00:00:02": "Boiler", "02:10:00:00:00:03": "Printer"},
        )

    def test_registry_names_with_iterable_device_entries(self) -> None:
        registry(
            devices=[device("02:10:00:00:00:02", "esp-1234", name_by_user="Boiler")],
            new_style=True,
        )
        _, devices = NS["registry_client_names"](None, "entry")
        self.assertEqual(devices, {"02:10:00:00:00:02": "Boiler"})


class StoreTests(unittest.IsolatedAsyncioTestCase):
    async def test_names_survive_a_new_store_and_skip_placeholders(self) -> None:
        Store.saved = {}
        store = NS["ClientNameStore"](None, "entry")
        await store.async_load()
        store.async_learn(
            [
                {"mac": "02:10:00:00:00:01", "hostname": "pump"},
                {"mac": "02:10:00:00:00:02", "hostname": "unknow"},
            ]
        )
        store.async_update({"02-10-00-00-00-03": "TV", "02:10:00:00:00:04": "unknown"})
        store.async_learn([{"mac": "02:10:00:00:00:01", "hostname": "pump"}])
        self.assertEqual(store._store.saves, 2)
        self.assertTrue(store._store.private)

        restarted = NS["ClientNameStore"](None, "entry")
        await restarted.async_load()
        self.assertEqual(
            restarted.names,
            {"02:10:00:00:00:01": "pump", "02:10:00:00:00:03": "TV"},
        )
        self.assertEqual(restarted.get("02-10-00-00-00-03"), "TV")

        await restarted.async_remove()
        self.assertEqual(Store.saved, {})


class SyncTests(unittest.IsolatedAsyncioTestCase):
    async def test_sync_writes_known_names_and_keeps_limits(self) -> None:
        registry(
            entities=[tracker("02:10:00:00:00:01", "Laptop")],
            devices=[device("02:10:00:00:00:02", "Boiler")],
        )
        api = FakeApi(
            [
                {
                    "mac": "02:10:00:00:00:01",
                    "hostname": "unknow",
                    "upload_limit_kbps": 512,
                    "download_limit_kbps": 0,
                },
                {
                    "mac": "02:10:00:00:00:02",
                    "hostname": "Boiler",
                    "upload_limit_kbps": 0,
                    "download_limit_kbps": 0,
                },
                {
                    "mac": "02:10:00:00:00:03",
                    "hostname": "unknow",
                    "upload_limit_kbps": 128,
                    "download_limit_kbps": 64,
                },
                {
                    "mac": "02:10:00:00:00:04",
                    "hostname": "old-name",
                    "upload_limit_kbps": 0,
                    "download_limit_kbps": 1024,
                },
            ]
        )
        entry, refreshes = entry_for(api, {"02:10:00:00:00:04": "Doorbell"})

        result = await NS["async_sync_client_names"](None, entry)

        self.assertEqual(api.reads, [True])
        self.assertEqual(
            api.writes,
            [
                ("02:10:00:00:00:01", 512, 0, "Laptop"),
                ("02:10:00:00:00:04", 0, 1024, "Doorbell"),
            ],
        )
        self.assertEqual(
            result, {"updated": 2, "unchanged": 1, "skipped": 1, "failed": 0}
        )
        self.assertEqual(
            entry.runtime_data.client_names.names,
            {
                "02:10:00:00:00:01": "Laptop",
                "02:10:00:00:00:02": "Boiler",
                "02:10:00:00:00:04": "Doorbell",
            },
        )
        self.assertEqual(refreshes, [True])

    async def test_unreadable_limits_write_nothing(self) -> None:
        registry(entities=[tracker("02:10:00:00:00:01", "Laptop")])
        api = FakeApi(
            [{"mac": "02:10:00:00:00:01", "hostname": "unknow"}], fail_read=True
        )
        entry, refreshes = entry_for(api)

        with self.assertRaises(HomeAssistantError):
            await NS["async_sync_client_names"](None, entry)
        self.assertEqual(api.writes, [])
        self.assertEqual(refreshes, [])

    async def test_one_failure_does_not_stop_the_rest(self) -> None:
        registry(
            entities=[
                tracker("02:10:00:00:00:01", "Laptop"),
                tracker("02:10:00:00:00:02", "Phone"),
            ]
        )
        api = FakeApi(
            [
                {"mac": "02:10:00:00:00:01", "hostname": "a"},
                {"mac": "02:10:00:00:00:02", "hostname": "b"},
            ],
            fail_macs={"02:10:00:00:00:01"},
        )
        entry, _ = entry_for(api)

        result = await NS["async_sync_client_names"](None, entry)

        self.assertEqual(result["failed"], 1)
        self.assertEqual(result["updated"], 1)
        self.assertEqual(api.writes, [("02:10:00:00:00:02", 0, 0, "Phone")])
        self.assertNotIn("02:10:00:00:00:01", entry.runtime_data.client_names.names)



class WiringTests(unittest.TestCase):
    def test_service_button_and_translations_agree(self) -> None:
        import json

        root = Path(__file__).parents[1] / "custom_components" / "tenda_be3600"
        services = (root / "services.yaml").read_text(encoding="utf-8")
        const = (root / "const.py").read_text(encoding="utf-8")
        self.assertTrue(services.startswith("sync_client_names:"))
        self.assertIn('SERVICE_SYNC_CLIENT_NAMES = "sync_client_names"', const)
        self.assertIn("Platform.BUTTON", const)
        for name in ("strings.json", "translations/en.json", "translations/he.json"):
            strings = json.loads((root / name).read_text(encoding="utf-8"))
            self.assertIn("sync_client_names", strings["entity"]["button"])
            service = strings["services"]["sync_client_names"]
            self.assertIn("config_entry_id", service["fields"])
            self.assertTrue(service["name"] and service["description"])


if __name__ == "__main__":
    unittest.main()
