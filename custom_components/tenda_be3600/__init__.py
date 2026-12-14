"""Tenda BE3600 Mesh integration."""

from __future__ import annotations

import logging
import socket

import aiohttp
from aiohttp.resolver import ThreadedResolver
import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import CONF_HOST
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
)
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.typing import ConfigType

from .api import TendaApi
from .client_names import ClientNameStore, async_sync_client_names
from .const import (
    ATTR_CONFIG_ENTRY_ID,
    CONF_PASSWORD_DIGEST,
    DOMAIN,
    PLATFORMS,
    SERVICE_SYNC_CLIENT_NAMES,
)
from .coordinator import TendaCoordinator

TendaConfigEntry = ConfigEntry[TendaCoordinator]
_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
_SYNC_SCHEMA = vol.Schema({vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string})


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the integration's services."""

    async def async_handle_sync(call: ServiceCall) -> ServiceResponse:
        entry_id = call.data.get(ATTR_CONFIG_ENTRY_ID)
        entries = [
            entry
            for entry in hass.config_entries.async_entries(DOMAIN)
            if entry.state is ConfigEntryState.LOADED
            and (entry_id is None or entry.entry_id == entry_id)
        ]
        if not entries:
            raise ServiceValidationError(
                "No loaded Tenda BE3600 config entry matches the request"
            )
        results = {
            entry.entry_id: await async_sync_client_names(hass, entry)
            for entry in entries
        }
        return {"entries": results}

    hass.services.async_register(
        DOMAIN,
        SERVICE_SYNC_CLIENT_NAMES,
        async_handle_sync,
        schema=_SYNC_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
    return True


def _enable_integration_disabled_entities(
    hass: HomeAssistant, entry: TendaConfigEntry
) -> None:
    """Enable this entry's entities that the integration disabled."""
    entity_registry = er.async_get(hass)
    enabled = 0
    for entity in er.async_entries_for_config_entry(entity_registry, entry.entry_id):
        if (
            entity.platform != DOMAIN
            or entity.disabled_by is not er.RegistryEntryDisabler.INTEGRATION
        ):
            continue
        entity_registry.async_update_entity(entity.entity_id, disabled_by=None)
        enabled += 1
    if enabled:
        _LOGGER.info(
            "Enabled %d Tenda BE3600 entities previously disabled by integration",
            enabled,
        )


def _cleanup_foreign_devices(hass: HomeAssistant, entry: TendaConfigEntry) -> None:
    """Remove this config entry from devices owned by another integration."""
    device_registry = dr.async_get(hass)
    for device in dr.async_entries_for_config_entry(device_registry, entry.entry_id):
        if not any(identifier[0] == DOMAIN for identifier in device.identifiers):
            device_registry.async_update_device(
                device.id, remove_config_entry_id=entry.entry_id
            )


async def async_setup_entry(hass: HomeAssistant, entry: TendaConfigEntry) -> bool:
    """Set up Tenda BE3600 from a config entry."""
    session = aiohttp.ClientSession(
        connector=aiohttp.TCPConnector(
            family=socket.AF_INET, resolver=ThreadedResolver()
        )
    )
    api = TendaApi(
        session,
        entry.data[CONF_HOST],
        entry.data[CONF_PASSWORD_DIGEST],
    )
    coordinator = TendaCoordinator(hass, entry, api)
    try:
        await coordinator.client_names.async_load()
        await coordinator.async_config_entry_first_refresh()
    except Exception:
        await session.close()
        raise
    entry.runtime_data = coordinator
    _enable_integration_disabled_entities(hass, entry)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    _cleanup_foreign_devices(hass, entry)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: TendaConfigEntry) -> bool:
    """Unload a config entry."""
    if unloaded := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        await entry.runtime_data.api.async_close()
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: TendaConfigEntry) -> None:
    """Delete the stored client names of a removed config entry."""
    await ClientNameStore(hass, entry.entry_id).async_remove()
