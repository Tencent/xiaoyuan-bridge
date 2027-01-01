"""Shared entity behavior for the XiaoYuan bridge demo."""
from __future__ import annotations

from typing import Any, Callable, Optional

from homeassistant.helpers.device_registry import DeviceInfo

from .const import DOMAIN, TITLE


class XiaoYuanBridgeEntity:
    """Entity mixin bound to one bridge client's status."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, entry: Any, client: Any) -> None:
        self._entry = entry
        self._client = client
        self._remove_status_listener: Optional[Callable[[], None]] = None

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, self._entry.entry_id)},
            name=getattr(self._entry, "title", None) or TITLE,
            manufacturer="XiaoYuan",
            model="HA Outbound Bridge Demo",
        )

    async def async_added_to_hass(self) -> None:
        self._remove_status_listener = self._client.add_status_listener(self.async_write_ha_state)

    async def async_will_remove_from_hass(self) -> None:
        if self._remove_status_listener:
            self._remove_status_listener()
            self._remove_status_listener = None
