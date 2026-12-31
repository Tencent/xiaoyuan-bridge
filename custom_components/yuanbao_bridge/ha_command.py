"""ha_bridge command messages, biz_data codec and dispatcher (protocol v0.12 section 4)."""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from typing import Any

from . import strings as txt
from .result_codes import RESULT_INTERNAL_ERROR, RESULT_OK

_LOGGER = logging.getLogger(__name__)

TYPE_LIST_DEVICES = "list_devices"
TYPE_CONTROL = "control"
TYPE_RENAME = "rename"
# 推送 type → 插件工具（协议 4.2 对应表）
COMMAND_TOOLS = {
    TYPE_LIST_DEVICES: "yb_list_devices",
    TYPE_CONTROL: "yb_call_action",
    TYPE_RENAME: "yb_rename_ha",
}
RESULT_RETRY_DELAYS = (1.0, 2.0)
RESULT_RETRY_CODES = {5000}
# timeout_ms 缺省或非正值时按 10 秒处理，与 HA 动作超时一致
DEFAULT_TIMEOUT_MS = 10_000


class BizDataError(ValueError):
    """biz_data is not a JSON object (protocol 1.2 / 4.9 1001)."""


def _as_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


@dataclass(frozen=True)
class HaCommandPush:
    request_id: str
    type: str
    biz_data: str
    timeout_ms: int

    @classmethod
    def from_payload(cls, payload: dict[str, Any]) -> "HaCommandPush":
        timeout_ms = _as_int(payload.get("timeout_ms"))
        if timeout_ms <= 0:
            timeout_ms = DEFAULT_TIMEOUT_MS
        return cls(
            request_id=str(payload.get("request_id") or ""),
            type=str(payload.get("type") or ""),
            biz_data=payload.get("biz_data") or "",
            timeout_ms=timeout_ms,
        )


@dataclass(frozen=True)
class HaCommandResultReq:
    request_id: str
    type: str
    code: int
    message: str
    biz_data: str
    exec_ms: int

    def to_payload(self) -> dict[str, Any]:
        return {
            "request_id": self.request_id,
            "type": self.type,
            "code": self.code,
            "message": self.message,
            "biz_data": self.biz_data,
            "exec_ms": self.exec_ms,
        }


@dataclass(frozen=True)
class HaCommandResultRsp:
    code: int
    message: str

    @classmethod
    def from_payload(cls, payload: dict[str, Any]) -> "HaCommandResultRsp":
        return cls(
            code=_as_int(payload.get("code")),
            message=str(payload.get("message") or ""),
        )


def _as_text(raw: Any) -> str:
    if raw is None:
        return ""
    if isinstance(raw, bytes):
        return raw.decode("utf-8")
    if not isinstance(raw, str):
        raise BizDataError(txt.VALIDATION_BIZ_DATA_TYPE)
    return raw


def decode_biz_data(raw: Any) -> dict[str, Any]:
    """Protocol 1.2: an empty string and \"{}\" both mean an empty object."""
    text = _as_text(raw)
    if not text or text.strip() == "{}":
        return {}
    try:
        value = json.loads(text)
    except (TypeError, ValueError) as err:
        raise BizDataError(txt.VALIDATION_BIZ_DATA_JSON) from err
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise BizDataError(txt.VALIDATION_BIZ_DATA_OBJECT)
    return value


def encode_biz_data(data: dict[str, Any] | None) -> str:
    return json.dumps(data or {}, ensure_ascii=False)


def _tool_arguments(push: HaCommandPush) -> tuple[str, dict[str, Any]]:
    tool_name = COMMAND_TOOLS[push.type]
    if push.type == TYPE_LIST_DEVICES:
        return tool_name, {}
    data = decode_biz_data(push.biz_data)
    if push.type == TYPE_RENAME:
        return tool_name, {"ha_name": data.get("ha_name")}
    return tool_name, {
        "entity_id": data.get("entity_id"),
        "action": data.get("action"),
        "params": data.get("params") or {},
        "model": data.get("model"),
        "timeout_ms": push.timeout_ms,
    }


def _build_result(
    push: HaCommandPush, result: dict[str, Any], started: float,
) -> HaCommandResultReq:
    code = _as_int(result.get("code", RESULT_OK))
    message = str(result.get("message") or "")
    if code:
        # Protocol 4.9 says biz_data is empty when code != 0. We extend this
        # only for 5001: that code carries no sub-semantics, so the stable
        # error_kind rides along for backend localization. Every other code
        # keeps the protocol's empty biz_data untouched.
        error_kind = str(result.get("error_kind") or "")
        biz_data = (
            encode_biz_data({"error_kind": error_kind})
            if error_kind and code == RESULT_INTERNAL_ERROR
            else ""
        )
    else:
        biz_data = encode_biz_data(result.get("data"))
    exec_ms = max(0, int((time.monotonic() - started) * 1000))
    return HaCommandResultReq(
        request_id=push.request_id,
        type=push.type,
        code=code,
        message=message,
        biz_data=biz_data,
        exec_ms=exec_ms,
    )


async def async_dispatch(
    adapter: Any,
    push: HaCommandPush,
    *,
    elapsed_ms: float = 0.0,
    now: float | None = None,
) -> HaCommandResultReq | None:
    """Run one push and build its result; None means no reply (4.9 / 6.1)."""
    started = time.monotonic() if now is None else now
    if elapsed_ms >= push.timeout_ms:
        return None
    if push.type not in COMMAND_TOOLS:
        _LOGGER.warning("Unknown ha_command type: %s", push.type)
        return None
    try:
        tool_name, arguments = _tool_arguments(push)
    except BizDataError as err:
        _LOGGER.warning("Invalid ha_command biz_data: %s", err)
        return None
    result = await adapter.async_call_tool(
        tool_name, arguments, request_id=push.request_id,
    )
    built = _build_result(push, result, started)
    _LOGGER.info(
        "ha_command done: type=%s tool=%s code=%s exec_ms=%s",
        push.type,
        tool_name,
        built.code,
        built.exec_ms,
    )
    return built


def result_retry_delays(remaining_ms: float) -> list[float]:
    """Protocol 6.2: retry at 1s and 2s, never beyond the remaining budget."""
    delays: list[float] = []
    remaining = remaining_ms / 1000.0
    for delay in RESULT_RETRY_DELAYS:
        if delay > remaining:
            break
        delays.append(delay)
        remaining -= delay
    return delays


def should_retry_result(rsp: HaCommandResultRsp | None) -> bool:
    return rsp is None or rsp.code in RESULT_RETRY_CODES
