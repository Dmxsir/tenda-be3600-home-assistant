"""Per-client bandwidth controls for Tenda BE3600."""

from __future__ import annotations

from typing import Any

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.const import CONF_HOST, EntityCategory, UnitOfDataRate
from homeassistant.core import HomeAssistant, HomeAssistantError, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import TendaConfigEntry
from .coordinator import TendaCoordinator, node_by_sn, node_device_info

# Matches the tested router firmware's QoS maximum.
_MAX_LIMIT_KBPS = 128000
_UNKNOWN_CLIENT_NAMES = {"unknown", "unknow", "--", "n/a"}


def _mac(value: str) -> str:
    return value.lower().replace(":", "").replace("-", "")


def _client_node(
    snapshot: dict[str, Any], client: dict[str, Any]
) -> dict[str, Any] | None:
    return node_by_sn(snapshot, str(client.get("node_sn") or ""))


def _client_name(client: dict[str, Any], fallback: str) -> str:
    hostname = client.get("hostname")
    if (
        isinstance(hostname, str)
        and hostname.strip()
        and hostname.strip().lower() not in _UNKNOWN_CLIENT_NAMES
    ):
        return hostname
    return fallback


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TendaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create upload and download limit controls for each discovered client."""
    coordinator = entry.runtime_data
    known: set[str] = set()

    @callback
    def async_add_new_clients() -> None:
        entities: list[TendaClientBandwidthNumber] = []
        for client in coordinator.data.get("clients", []):
            if not (mac := client.get("mac")) or (key := _mac(mac)) in known:
                continue
            known.add(key)
            entities.extend(
                TendaClientBandwidthNumber(coordinator, entry, client, direction)
                for direction in ("upload", "download")
            )
        if entities:
            async_add_entities(entities)

    async_add_new_clients()
    entry.async_on_unload(coordinator.async_add_listener(async_add_new_clients))


class TendaClientBandwidthNumber(
    CoordinatorEntity[TendaCoordinator], NumberEntity
):
    """Upload or download limit for one router client."""

    _attr_native_min_value = 0
    _attr_native_max_value = _MAX_LIMIT_KBPS
    _attr_native_step = 1
    _attr_native_unit_of_measurement = UnitOfDataRate.KILOBYTES_PER_SECOND
    _attr_mode = NumberMode.BOX
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self,
        coordinator: TendaCoordinator,
        entry: TendaConfigEntry,
        client: dict[str, Any],
        direction: str,
    ) -> None:
        super().__init__(coordinator)
        self._entry = entry
        self._client = client
        self._mac = client["mac"]
        self._direction = direction
        self._key = _mac(self._mac)
        # A name stored from an earlier run beats the MAC when the router only
        # reports a placeholder such as "unknow".
        self._last_client_name = _client_name(
            client, coordinator.client_names.get(client["mac"]) or client["mac"]
        )
        self._attr_unique_id = f"{self._mac}_{direction}_bandwidth_limit"
        self._attr_icon = (
            "mdi:upload-network" if direction == "upload" else "mdi:download-network"
        )

    @property
    def current_client(self) -> dict[str, Any] | None:
        return next(
            (
                client
                for client in self.coordinator.data.get("clients", [])
                if _mac(client.get("mac", "")) == self._key
            ),
            None,
        )

    @property
    def name(self) -> str:
        if client := self.current_client:
            self._last_client_name = _client_name(client, self._last_client_name)
        return f"{self._last_client_name} {self._direction.capitalize()} limit"

    @property
    def native_value(self) -> int | float | None:
        client = self.current_client
        if not client:
            return None
        return client.get(f"{self._direction}_limit_kbps")

    @property
    def available(self) -> bool:
        return super().available and self.current_client is not None

    @property
    def device_info(self) -> dr.DeviceInfo | None:
        client = self.current_client or self._client
        node = _client_node(self.coordinator.data, client)
        if not node:
            return None
        return node_device_info(
            self.hass,
            self._entry.entry_id,
            self.coordinator.data,
            node,
            self._entry.data[CONF_HOST],
        )

    async def async_set_native_value(self, value: float) -> None:
        client = self.current_client
        if not client:
            raise HomeAssistantError("Tenda client is no longer available")
        limit = value
        upload = (
            limit
            if self._direction == "upload"
            else int(client.get("upload_limit_kbps") or 0)
        )
        download = (
            limit
            if self._direction == "download"
            else int(client.get("download_limit_kbps") or 0)
        )
        await self.coordinator.api.async_set_client_bandwidth(
            self._mac, upload, download, self._last_client_name
        )
        await self.coordinator.async_request_refresh()
