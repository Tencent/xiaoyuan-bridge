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
from .entity import XiaoYuanBridgeEntity

STATUS_TEXT = {
    STATUS_CONNECTING: "正在连接小元",
    STATUS_CONNECTED: "已连接小元",
    STATUS_OFFLINE: "长连接离线",
    STATUS_REAUTH_REQUIRED: "需要重新登录",
    STATUS_WAITING_GATEWAY: "等待正式长连接配置",
    STATUS_KICKED_OUT: "登录已在其他连接使用",
    STATUS_STOPPED: "连接已停止",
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

    _attr_name = "连接状态"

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
            "插件版本": self._plugin_version,
            "当前环境": ENV_LABELS.get(
                endpoints_for_entry(self._entry).env, "正式环境"
            ),
            "设备编号": self._entry.data.get(CONF_DEVICE_ID),
            "小元账号": _mask_user_id(self._entry.data.get(CONF_USER_ID)),
            "票据链签发时间": _format_expire_at(
                self._entry.data.get(CONF_CHAIN_ISSUED_AT)
            ),
            "票据到期时间": _format_expire_at(
                self._entry.data.get(CONF_TOKEN_EXPIRES_AT)
            ),
            "最近票据刷新时间": getattr(self._client, "last_token_refresh_at", None),
            "最近连接成功时间": self._client.last_connected_at,
            "最近断开时间": self._client.last_disconnected_at,
            "最近断开原因": self._client.last_disconnect_reason,
            "最近指令": _command_name(command),
            "最近指令时间": command.get("at"),
            "最近指令结果": _command_result(command),
            "最近指令耗时": f"{command['elapsed_ms']} ms" if "elapsed_ms" in command else None,
            "最近错误": self._client.last_error,
            "处理建议": _advice(self._client),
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
        return "登录已在其他连接使用，请检查是否有重复实例"
    if client.status == STATUS_STOPPED:
        return "连接已停止，请检查最近错误或升级插件"
    if client.auth_failed:
        return "重新扫码登录"
    if client.status == STATUS_WAITING_GATEWAY:
        return "等待后台提供正式长连接地址和协议"
    return "检查长连接配置，或点“重新连接”"


def _command_name(command: dict[str, Any]) -> Any:
    method = command.get("method")
    tool = command.get("tool")
    return f"{method} / {tool}" if method and tool else method


def _command_result(command: dict[str, Any]) -> Any:
    if not command:
        return None
    if command.get("success"):
        return "成功"
    return command.get("error") or "失败"
