"""Manual reconnect button for the XiaoYuan bridge demo."""
from __future__ import annotations

from typing import Any

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from . import strings as txt
from .entity import XiaoYuanBridgeEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback,
) -> None:
    client = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([XiaoYuanBridgeReconnectButton(entry, client)])


class XiaoYuanBridgeReconnectButton(XiaoYuanBridgeEntity, ButtonEntity):
    """Retry immediately instead of waiting for the next automatic reconnect."""

    _attr_name = txt.HA_RECONNECT_BUTTON
    _attr_icon = "mdi:refresh"

    def __init__(self, entry: ConfigEntry, client: Any) -> None:
        super().__init__(entry, client)
        self._attr_unique_id = f"{entry.entry_id}_reconnect"

    @property
    def available(self) -> bool:
        # A revoked credential cannot be fixed by reconnecting; use reauth instead.
        return not self._client.auth_failed

    async def async_press(self) -> None:
        await self._client.async_reconnect()
