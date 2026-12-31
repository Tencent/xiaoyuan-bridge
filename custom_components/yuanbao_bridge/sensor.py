"""Connection status sensor for the XiaoYuan HA bridge."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.loader import async_get_integration

from .const import (
    CONF_CHAIN_ISSUED_AT,
    CONF_DEVICE_ID,
    CONF_TOKEN_EXPIRES_AT,
    CONF_USER_ID,
    DOMAIN,
    ENV_LABELS,
    STATUS_CONNECTED,
    endpoints_for_entry,
    STATUS_CONNECTING,
    STATUS_KICKED_OUT,
    STATUS_OFFLINE,
    STATUS_REAUTH_REQUIRED,
    STATUS_STOPPED,
    STATUS_WAITING_GATEWAY,
)
from . import strings as txt
from .entity import XiaoYuanBridgeEntity

STATUS_TEXT = {
    STATUS_CONNECTING: txt.HA_STATUS_CONNECTING,
    STATUS_CONNECTED: txt.HA_STATUS_CONNECTED,
    STATUS_OFFLINE: txt.HA_STATUS_OFFLINE,
    STATUS_REAUTH_REQUIRED: txt.HA_STATUS_REAUTH_REQUIRED,
    STATUS_WAITING_GATEWAY: txt.HA_STATUS_WAITING_GATEWAY,
    STATUS_KICKED_OUT: txt.HA_STATUS_KICKED_OUT,
    STATUS_STOPPED: txt.HA_STATUS_STOPPED,
}
STATUS_ICON = {
    STATUS_CONNECTING: "mdi:cloud-sync",
    STATUS_CONNECTED: "mdi:cloud-check",
    STATUS_OFFLINE: "mdi:cloud-off-outline",
    STATUS_REAUTH_REQUIRED: "mdi:account-key",
    STATUS_WAITING_GATEWAY: "mdi:cloud-clock",
    STATUS_KICKED_OUT: "mdi:account-off",
    STATUS_STOPPED: "mdi:cloud-cancel",
}


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback,
) -> None:
    client = hass.data[DOMAIN][entry.entry_id]
    integration = await async_get_integration(hass, DOMAIN)
    version = str(integration.version or "unknown")
    async_add_entities([XiaoYuanBridgeConnectionSensor(entry, client, version)])


class XiaoYuanBridgeConnectionSensor(XiaoYuanBridgeEntity, SensorEntity):
    """Show why the bridge is offline without requiring the user to read logs."""

    _attr_name = txt.HA_CONNECTION_SENSOR

    def __init__(self, entry: ConfigEntry, client: Any, plugin_version: str) -> None:
        super().__init__(entry, client)
        self._plugin_version = plugin_version
        self._attr_unique_id = f"{entry.entry_id}_connection"

    @property
    def native_value(self) -> str:
        return STATUS_TEXT.get(self._client.status, self._client.status)

    @property
    def icon(self) -> str:
        return STATUS_ICON.get(self._client.status, "mdi:cloud-question")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        command = self._client.last_command or {}
        return {
            txt.HA_ATTR_PLUGIN_VERSION: self._plugin_version,
            txt.HA_ATTR_ENV: ENV_LABELS.get(
                endpoints_for_entry(self._entry).env, txt.HA_ENV_RELEASE
            ),
            txt.HA_ATTR_DEVICE_ID: self._entry.data.get(CONF_DEVICE_ID),
            txt.HA_ATTR_ACCOUNT: _mask_user_id(self._entry.data.get(CONF_USER_ID)),
            txt.HA_ATTR_TICKET_ISSUED_AT: _format_expire_at(
                self._entry.data.get(CONF_CHAIN_ISSUED_AT)
            ),
            txt.HA_ATTR_TICKET_EXPIRE_AT: _format_expire_at(
                self._entry.data.get(CONF_TOKEN_EXPIRES_AT)
            ),
            txt.HA_ATTR_LAST_REFRESH: getattr(self._client, "last_token_refresh_at", None),
            txt.HA_ATTR_LAST_CONNECTED: self._client.last_connected_at,
            txt.HA_ATTR_LAST_DISCONNECTED: self._client.last_disconnected_at,
            txt.HA_ATTR_LAST_DISCONNECT_REASON: self._client.last_disconnect_reason,
            txt.HA_ATTR_LAST_COMMAND: _command_name(command),
            txt.HA_ATTR_LAST_COMMAND_AT: command.get("at"),
            txt.HA_ATTR_LAST_COMMAND_RESULT: _command_result(command),
            txt.HA_ATTR_LAST_COMMAND_ELAPSED: f"{command['elapsed_ms']} ms" if "elapsed_ms" in command else None,
            txt.HA_ATTR_LAST_ERROR: self._client.last_error,
            txt.HA_ATTR_ADVICE: _advice(self._client),
        }


def _mask_user_id(value: Any) -> str | None:
    if not value:
        return None
    text = str(value)
    return f"****{text[-4:]}" if len(text) > 4 else "****"


def _format_expire_at(value: Any) -> str | None:
    if not value:
        return None
    try:
        return datetime.fromtimestamp(int(value)).astimezone().isoformat(
            timespec="seconds"
        )
    except (TypeError, ValueError, OSError):
        return None


def _advice(client: Any) -> str:
    if client.status == STATUS_KICKED_OUT:
        return txt.HA_ADVICE_KICKED_OUT
    if client.status == STATUS_STOPPED:
        return txt.HA_ADVICE_STOPPED
    if client.auth_failed:
        return txt.HA_ADVICE_REAUTH
    if client.status == STATUS_WAITING_GATEWAY:
        return txt.HA_ADVICE_WAITING_GATEWAY
    return txt.HA_ADVICE_DEFAULT


def _command_name(command: dict[str, Any]) -> Any:
    method = command.get("method")
    tool = command.get("tool")
    return f"{method} / {tool}" if method and tool else method


def _command_result(command: dict[str, Any]) -> Any:
    if not command:
        return None
    if command.get("success"):
        return txt.HA_COMMAND_SUCCESS
    return command.get("error") or txt.HA_COMMAND_FAILED
