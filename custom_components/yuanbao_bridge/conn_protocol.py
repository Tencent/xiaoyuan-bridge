"""Language-independent constants and policy for the XiaoYuan connection channel.

This module intentionally contains no protobuf serialization or WebSocket I/O.
It defines channel protocol constants (conn_common.proto, auth-bind, heartbeat
and close codes); pb_codec.py provides the protobuf serialization and
ws_transport.py the WSS transport.
"""
from __future__ import annotations

from . import strings as txt

from dataclasses import dataclass
from enum import Enum
from typing import Any
from uuid import uuid4

from .const import (
    ACCOUNT_PRODUCT,
    ACCOUNT_SOURCE,
    CONF_ACCESS_TOKEN,
    CONF_USER_ID,
    HA_OPERATION_SYSTEM,
    PLUGIN_VERSION,
)

CMD_TYPE_REQUEST = 0
CMD_TYPE_RESPONSE = 1
CMD_TYPE_PUSH = 2
CMD_TYPE_PUSH_ACK = 3

MODULE_CONN_ACCESS = "conn_access"
MODULE_HA_BRIDGE = "ha_bridge"
PACKAGE_HA_BRIDGE = "trpc.yuanbao.yuanbao_conn.ha_bridge"
CMD_AUTH_BIND = "auth-bind"
CMD_PING = "ping"
CMD_KICKOUT = "kickout"
CMD_UPDATE_META = "update-meta"
CMD_HA_COMMAND = "ha_command"
CMD_HA_REPORT = "ha_report"
CMD_HA_COMMAND_RESULT = "ha_command_result"


class ConnectionAction(str, Enum):
    CONNECTED = "connected"
    RECONNECT = "reconnect"
    REFRESH_TOKEN = "refresh_token"
    REAUTH = "reauth"
    CONFLICT = "conflict"
    UPGRADE = "upgrade"
    STOP = "stop"


AUTH_SUCCESS_CODES = {0, 41101}
AUTH_REFRESH_CODES = {41103, 41104, 41108}
AUTH_TRANSIENT_CODES = {50400, 50503, 90001, 90003}
AUTH_CONFLICT_CODES = {41102}
AUTH_UPGRADE_CODES = {41109}
AUTH_REAUTH_CODES = {41106, 41107}

CLOSE_RECONNECT_CODES = {
    1000,
    1006,
    4003,
    4009,
    50400,
    50503,
    51002,
    90001,
    90003,
}
CLOSE_REFRESH_CODES = {4002, 41103, 41104, 41108}
CLOSE_CONFLICT_CODES = {4014, 41102}
CLOSE_REAUTH_CODES = {4015, 4016, 4017, 4021}
CLOSE_STOP_CODES = {4012, 4013, 4018, 4019}
CLOSE_UPGRADE_CODES = {41109}

KICKOUT_RECONNECT_CODES = {1000, 4003, 4009}
KICKOUT_REFRESH_CODES = {4002, 41103, 41104, 41108}
KICKOUT_CONFLICT_CODES = {4014, 41102}
KICKOUT_REAUTH_CODES = {4015, 4016, 4017, 4021}
KICKOUT_STOP_CODES = {4012, 4013, 4018, 4019}
KICKOUT_UPGRADE_CODES = {41109}

OVERLOAD_CODES = {50503, 51002}
RECONNECT_MIN_OVERLOAD_DELAY_SECONDS = 30
RECONNECT_MAX_DELAY_SECONDS = 60
STABLE_CONNECTION_SECONDS = 60
CONFLICT_MESSAGE_41102 = txt.HA_CONFLICT_OTHER_CONNECTION


def reconnect_delay_seconds(
    attempt: int, *, overload: bool = False, random_value: float = 0.5
) -> float:
    """Protocol 4.1: random(0, min(60s, 1s * 2^n))."""
    ceiling = min(RECONNECT_MAX_DELAY_SECONDS, 2 ** max(0, attempt))
    delay = ceiling * random_value
    if overload:
        return float(max(RECONNECT_MIN_OVERLOAD_DELAY_SECONDS, delay))
    return float(delay)


def classify_auth_code(code: int) -> ConnectionAction:
    if code in AUTH_SUCCESS_CODES:
        return ConnectionAction.CONNECTED
    if code in AUTH_REFRESH_CODES:
        return ConnectionAction.REFRESH_TOKEN
    if code in AUTH_TRANSIENT_CODES:
        return ConnectionAction.RECONNECT
    if code in AUTH_CONFLICT_CODES:
        return ConnectionAction.CONFLICT
    if code in AUTH_UPGRADE_CODES:
        return ConnectionAction.UPGRADE
    if code in AUTH_REAUTH_CODES:
        return ConnectionAction.REAUTH
    return ConnectionAction.STOP


def classify_close_code(code: int) -> ConnectionAction:
    if code in CLOSE_RECONNECT_CODES:
        return ConnectionAction.RECONNECT
    if code in CLOSE_REFRESH_CODES:
        return ConnectionAction.REFRESH_TOKEN
    if code in CLOSE_CONFLICT_CODES:
        return ConnectionAction.CONFLICT
    if code in CLOSE_REAUTH_CODES:
        return ConnectionAction.REAUTH
    if code in CLOSE_STOP_CODES:
        return ConnectionAction.STOP
    if code in CLOSE_UPGRADE_CODES:
        return ConnectionAction.UPGRADE
    return ConnectionAction.RECONNECT


def classify_kickout_status(status: int) -> ConnectionAction:
    if status in KICKOUT_RECONNECT_CODES:
        return ConnectionAction.RECONNECT
    if status in KICKOUT_REFRESH_CODES:
        return ConnectionAction.REFRESH_TOKEN
    if status in KICKOUT_CONFLICT_CODES:
        return ConnectionAction.CONFLICT
    if status in KICKOUT_REAUTH_CODES:
        return ConnectionAction.REAUTH
    if status in KICKOUT_STOP_CODES:
        return ConnectionAction.STOP
    if status in KICKOUT_UPGRADE_CODES:
        return ConnectionAction.UPGRADE
    return ConnectionAction.STOP


def generate_msg_id() -> str:
    return uuid4().hex


class SeqNoGenerator:
    def __init__(self, start: int = 0) -> None:
        self._value = start

    def next(self) -> int:
        self._value += 1
        if self._value >= 2**53:
            self._value = 1
        return self._value


@dataclass(frozen=True)
class ConnHead:
    cmd_type: int
    cmd: str
    seq_no: int
    msg_id: str
    module: str
    need_ack: bool = False
    status: int = 0


@dataclass(frozen=True)
class ConnMsg:
    head: ConnHead
    data: bytes = b""


def build_head(
    cmd: str,
    module: str,
    seq_no: int,
    *,
    cmd_type: int = CMD_TYPE_REQUEST,
    msg_id: str | None = None,
    need_ack: bool = False,
    status: int = 0,
) -> ConnHead:
    return ConnHead(
        cmd_type=cmd_type,
        cmd=cmd,
        seq_no=seq_no,
        msg_id=msg_id or generate_msg_id(),
        module=module,
        need_ack=need_ack,
        status=status,
    )


def build_push_ack(head: ConnHead, seq_no: int) -> ConnHead:
    return ConnHead(
        cmd_type=CMD_TYPE_PUSH_ACK,
        cmd=head.cmd,
        seq_no=seq_no,
        msg_id=head.msg_id,
        module=head.module,
        need_ack=False,
        status=0,
    )


@dataclass(frozen=True)
class AuthBindIdentity:
    """Transport identity fields for the client access protocol.

    product, source, biz_id and the credential mapping are confirmed for the HA
    tenant; instance_id defaults to ACCOUNT_INSTANCE_ID and app_bundle_id to the
    fixed HA package name, both overridable through environment variables.
    """

    biz_id: str
    uid: str
    source: str
    product: str
    token: str
    device_id: str
    instance_id: str
    app_bundle_id: str
    app_version: str = PLUGIN_VERSION
    app_operation_system: str = HA_OPERATION_SYSTEM
    package_type: str = "release"
    bot_version: str = ""
    os_version: str = ""
    env_name: str = ""
    bind_mode: int = 0

    @classmethod
    def from_config_entry(
        cls,
        entry: Any,
        *,
        device_id: str,
        instance_id: str,
        app_bundle_id: str,
        biz_id: str = "homeAssistant",
        env_name: str = "",
        bind_mode: int = 0,
        package_type: str = "release",
        bot_version: str = "",
        os_version: str = "",
        app_operation_system: str = HA_OPERATION_SYSTEM,
    ) -> "AuthBindIdentity":
        """Build the auth-bind identity from a stored HA config entry."""
        data = getattr(entry, "data", {}) or {}
        return cls(
            biz_id=biz_id,
            uid=str(data.get(CONF_USER_ID) or ""),
            source=ACCOUNT_SOURCE,
            product=ACCOUNT_PRODUCT,
            token=str(data.get(CONF_ACCESS_TOKEN) or ""),
            device_id=device_id,
            instance_id=instance_id,
            app_bundle_id=app_bundle_id,
            app_operation_system=app_operation_system,
            package_type=package_type,
            bot_version=bot_version,
            os_version=os_version,
            env_name=env_name,
            bind_mode=bind_mode,
        )

    def to_payload(self) -> dict[str, Any]:
        auth_info = {
            "uid": self.uid,
            "source": self.source,
            "token": self.token,
            "product": self.product,
        }
        device_info = {
            "device_id": self.device_id,
            "instance_id": self.instance_id,
            "app_bundle_id": self.app_bundle_id,
            "app_version": self.app_version,
            "app_operation_system": self.app_operation_system,
            "package_type": self.package_type,
            "bot_version": self.bot_version,
            "os_version": self.os_version,
        }
        payload: dict[str, Any] = {
            "biz_id": self.biz_id,
            "auth_info": auth_info,
            "device_info": device_info,
            "bind_mode": self.bind_mode,
        }
        if self.env_name:
            payload["env_name"] = self.env_name
        return payload
