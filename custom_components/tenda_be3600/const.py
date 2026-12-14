"""Constants for the Tenda BE3600 integration."""

from homeassistant.const import Platform

DOMAIN = "tenda_be3600"
CONF_PASSWORD_DIGEST = "password_digest"
DEFAULT_HOST = "tendawifi.com"
UPDATE_INTERVAL = 30
SERVICE_SYNC_CLIENT_NAMES = "sync_client_names"
ATTR_CONFIG_ENTRY_ID = "config_entry_id"

PLATFORMS = (
    Platform.BUTTON,
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
    Platform.DEVICE_TRACKER,
    Platform.NUMBER,
)
