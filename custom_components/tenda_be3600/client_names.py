"""Client names: what Home Assistant calls each client, by MAC address.

Names Home Assistant knows for a client are written to the router with
setDeviceInfo, keeping the client's current bandwidth limits. The MAC-to-name
map is stored so the names survive a Home Assistant restart, and serves as the
fallback name when the router reports a placeholder such as ``unknow``.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
import logging
import re
from typing import Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.storage import Store

from .api import TendaError
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 1
# Seconds to wait before writing name changes to disk.
_SAVE_DELAY = 10
_UNKNOWN_CLIENT_NAMES = {"unknown", "unknow", "--", "n/a"}
_MAC_TEXT = re.compile(r"(?:[0-9A-Fa-f]{2}[:\-]?){5}[0-9A-Fa-f]{2}")


def normalize_mac(value: Any) -> str | None:
    """Return a MAC address as lowercase colon-separated pairs, or None."""
    if not isinstance(value, str):
        return None
    compact = re.sub(r"[^0-9A-Fa-f]", "", value)
    if len(compact) != 12:
        return None
    return ":".join(compact[index : index + 2] for index in range(0, 12, 2)).lower()


def valid_client_name(value: Any) -> str | None:
    """Return a usable client name, or None for placeholders and MAC addresses."""
    if not isinstance(value, str):
        return None
    name = " ".join(value.split())
    if not name or name.lower() in _UNKNOWN_CLIENT_NAMES:
        return None
    if _MAC_TEXT.fullmatch(name):
        return None
    return name


def collect_client_names(
    macs: Iterable[str],
    *sources: Mapping[str, Any],
) -> dict[str, str]:
    """Pick each client's name from the first source holding a valid one."""
    names: dict[str, str] = {}
    for raw_mac in macs:
        if not (mac := normalize_mac(raw_mac)):
            continue
        for source in sources:
            if name := valid_client_name(source.get(mac)):
                names[mac] = name
                break
    return names


def registry_client_names(
    hass: HomeAssistant, entry_id: str
) -> tuple[dict[str, str], dict[str, str]]:
    """Return names Home Assistant knows, by MAC address.

    The first map holds names the user gave this integration's client trackers;
    the second holds names of devices from other integrations that list the MAC
    as a connection, preferring names the user set.
    """
    tracker_names: dict[str, str] = {}
    entity_registry = er.async_get(hass)
    for entity in er.async_entries_for_config_entry(entity_registry, entry_id):
        if (
            entity.domain == "device_tracker"
            and entity.platform == DOMAIN
            and (mac := normalize_mac(entity.unique_id))
            and (name := valid_client_name(entity.name))
        ):
            tracker_names[mac] = name

    user_names: dict[str, str] = {}
    device_names: dict[str, str] = {}
    device_registry = dr.async_get(hass)
    for item in device_registry.devices:
        # Iterating yields device entries on Home Assistant 2026.12 and newer
        # (mapping access is deprecated there) and device IDs before that.
        device = (
            device_registry.async_get(item) if isinstance(item, str) else item
        )
        if device is None:
            continue
        if any(identifier[0] == DOMAIN for identifier in device.identifiers):
            continue
        for connection_type, value in device.connections:
            if connection_type != dr.CONNECTION_NETWORK_MAC or not (
                mac := normalize_mac(value)
            ):
                continue
            if name := valid_client_name(device.name_by_user):
                user_names.setdefault(mac, name)
            if name := valid_client_name(device.name):
                device_names.setdefault(mac, name)
    return tracker_names, {**device_names, **user_names}


class ClientNameStore:
    """MAC-to-name map kept in Home Assistant storage."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        self._store: Store[dict[str, Any]] = Store(
            hass,
            STORAGE_VERSION,
            f"{DOMAIN}.{entry_id}.client_names",
            private=True,
        )
        self.names: dict[str, str] = {}

    async def async_load(self) -> None:
        data = await self._store.async_load()
        stored = data.get("names") if isinstance(data, dict) else None
        self.names = {
            mac: name
            for raw_mac, raw_name in (
                stored.items() if isinstance(stored, dict) else ()
            )
            if (mac := normalize_mac(raw_mac)) and (name := valid_client_name(raw_name))
        }

    def get(self, mac: Any) -> str | None:
        return self.names.get(normalize_mac(mac) or "")

    @callback
    def async_update(self, names: Mapping[str, str]) -> None:
        """Remember valid names, writing to disk only when something changed."""
        changed = False
        for raw_mac, raw_name in names.items():
            if (
                (mac := normalize_mac(raw_mac))
                and (name := valid_client_name(raw_name))
                and self.names.get(mac) != name
            ):
                self.names[mac] = name
                changed = True
        if changed:
            self._store.async_delay_save(
                lambda: {"names": dict(self.names)}, _SAVE_DELAY
            )

    @callback
    def async_learn(self, clients: Iterable[Mapping[str, Any]]) -> None:
        """Remember the real names the router reports."""
        self.async_update(
            {
                client["mac"]: client["hostname"]
                for client in clients
                if isinstance(client.get("mac"), str)
                and valid_client_name(client.get("hostname"))
            }
        )

    async def async_remove(self) -> None:
        await self._store.async_remove()


async def async_sync_client_names(hass: HomeAssistant, entry: Any) -> dict[str, int]:
    """Write the names Home Assistant knows to the router.

    Each client's current limits are read from the router first and sent back
    unchanged with the new name; if they cannot be read, nothing is written.
    """
    coordinator = entry.runtime_data
    api = coordinator.api
    store: ClientNameStore = coordinator.client_names
    async with coordinator.sync_lock:
        try:
            snapshot = await api.async_get_snapshot(require_qos=True)
        except TendaError as err:
            raise HomeAssistantError(
                f"Could not read the current client limits; no names were changed ({err})"
            ) from err

        clients = [
            client
            for client in snapshot.get("clients", [])
            if normalize_mac(client.get("mac"))
        ]
        tracker_names, device_names = registry_client_names(hass, entry.entry_id)
        names = collect_client_names(
            (client["mac"] for client in clients),
            tracker_names,
            device_names,
            store.names,
        )

        result = {"updated": 0, "unchanged": 0, "skipped": 0, "failed": 0}
        synced: dict[str, str] = {}
        for client in clients:
            mac = normalize_mac(client["mac"])
            if not (name := names.get(mac)):
                result["skipped"] += 1
                continue
            current = client.get("hostname")
            if isinstance(current, str) and " ".join(current.split()) == name:
                result["unchanged"] += 1
                synced[mac] = name
                continue
            try:
                await api.async_set_client_bandwidth(
                    client["mac"],
                    client.get("upload_limit_kbps") or 0,
                    client.get("download_limit_kbps") or 0,
                    name,
                )
            except (TendaError, ValueError) as err:
                result["failed"] += 1
                _LOGGER.debug(
                    "Tenda client name update failed (%s)",
                    str(err) or type(err).__name__,
                )
                continue
            result["updated"] += 1
            synced[mac] = name

        store.async_update(synced)
        _LOGGER.info(
            "Tenda client name sync: %d updated, %d unchanged, %d without a known "
            "name, %d failed",
            result["updated"],
            result["unchanged"],
            result["skipped"],
            result["failed"],
        )
    if result["updated"]:
        await coordinator.async_request_refresh()
    return result
