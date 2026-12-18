"""Entity-id based tools for the XiaoYuan App (yb_list_devices / yb_get_state / yb_call_action).

Every tool only touches entities the user exposed to Assist, so the HA
"Expose to Assist" setting stays the single permission boundary.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import re
from typing import Any, Callable

from homeassistant.components.homeassistant.exposed_entities import async_should_expose
from homeassistant.core import Context, HomeAssistant, State
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from .ha_report import MAX_HA_NAME_CHARS
from .result_codes import (
    MODEL_MISMATCH_MESSAGE,
    RESULT_ENTITY_NOT_FOUND,
    RESULT_FORBIDDEN,
    RESULT_INTERNAL_ERROR,
    RESULT_INVALID_PARAMS,
    RESULT_MODEL_MISMATCH,
    RESULT_UNAVAILABLE,
)
from .yb_actions import ActionRejected, action_catalog, prepare_action

ASSISTANT = "conversation"
_LOGGER = logging.getLogger(__name__)
ACTION_TIMEOUT_SECONDS = 10.0
# ``controllable`` remains the legacy App switch semantics. Scene capabilities
# are reported separately so climate devices never appear as App power switches.
CONTROLLABLE_DOMAINS = {"switch", "light"}
SCENE_DOMAINS = {"switch", "light", "climate"}
SENSITIVE_DOMAINS = {"lock", "camera", "valve"}
SENSITIVE_DEVICE_CLASSES = {"door", "garage", "gate"}
CONFIRM_TIMEOUT_SECONDS = 6.0
CONFIRM_POLL_SECONDS = 0.25
DOMAIN_ORDER = {"switch": 0, "light": 1, "sensor": 2, "binary_sensor": 3}
ENTITY_ID_PATTERN = re.compile(r"^[a-z_]+\.[a-z0-9_]+$")
MAX_LIST_DEVICES = 500
MAX_LIST_BYTES = 512 * 1024
ALLOWED_ARGUMENTS = {
    "yb_list_devices": set(),
    "yb_get_state": {"entity_id"},
    "yb_call_action": {
        "entity_id", "action", "params", "model", "timeout_ms",
    },
    "yb_rename_ha": {"ha_name"},
}

YB_TOOL_SPECS: list[dict[str, Any]] = [
    {
        "name": "yb_list_devices",
        "description": "List entities exposed to Assist, including state and the actions each entity can perform.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "yb_get_state",
        "description": "Get the current state of one exposed entity by entity_id.",
        "inputSchema": {
            "type": "object",
            "properties": {"entity_id": {"type": "string"}},
            "required": ["entity_id"],
        },
    },
    {
        "name": "yb_call_action",
        "description": "Call one advertised HA action on an exposed entity. Send at most one parameter.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "entity_id": {"type": "string"},
                "action": {"type": "string"},
                "params": {"type": "object"},
                "model": {"type": "string"},
                "timeout_ms": {"type": "integer"},
            },
            "required": ["entity_id", "action"],
        },
    },
    {
        "name": "yb_rename_ha",
        "description": "Rename this Home Assistant (hass.config.location_name).",
        "inputSchema": {
            "type": "object",
            "properties": {"ha_name": {"type": "string"}},
            "required": ["ha_name"],
        },
    },
]
YB_TOOL_NAMES = {spec["name"] for spec in YB_TOOL_SPECS}


class YBToolError(Exception):
    """A user-facing tool error with its protocol 5.1 result code."""

    def __init__(self, message: str, code: int = RESULT_INTERNAL_ERROR) -> None:
        super().__init__(message)
        self.code = code


async def async_call_yb_tool(hass: HomeAssistant, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    if name in ALLOWED_ARGUMENTS and set(arguments) - ALLOWED_ARGUMENTS[name]:
        raise YBToolError("包含未支持的参数", RESULT_INVALID_PARAMS)
    if name == "yb_list_devices":
        return _list_devices(hass)
    if name == "yb_get_state":
        return _describe(hass, _exposed_state(hass, arguments.get("entity_id")))
    if name == "yb_call_action":
        return await _call_action(hass, arguments)
    if name == "yb_rename_ha":
        return await _rename_ha(hass, arguments.get("ha_name"))
    raise YBToolError(f"Unknown tool: {name}")


async def _rename_ha(hass: HomeAssistant, raw_name: Any) -> dict[str, Any]:
    """Protocol 4.10: update hass.config.location_name, reply the effective name."""
    if not isinstance(raw_name, str):
        raise YBToolError("缺少参数 ha_name", RESULT_INVALID_PARAMS)
    ha_name = raw_name.strip()
    if not ha_name:
        raise YBToolError("ha_name 不能为空", RESULT_INVALID_PARAMS)
    if len(ha_name) > MAX_HA_NAME_CHARS:
        raise YBToolError(
            f"ha_name 不能超过 {MAX_HA_NAME_CHARS} 个字符", RESULT_INVALID_PARAMS,
        )
    try:
        await hass.config.async_update(location_name=ha_name)
    except Exception as err:
        _LOGGER.warning("Failed to rename HA location_name", exc_info=True)
        raise YBToolError(f"修改 HA 名称失败：{err}", RESULT_INTERNAL_ERROR) from err
    return {"ha_name": str(getattr(hass.config, "location_name", "") or ha_name)}


def _list_devices(hass: HomeAssistant) -> dict[str, Any]:
    states = [s for s in hass.states.async_all() if async_should_expose(hass, ASSISTANT, s.entity_id)]
    states.sort(key=lambda s: (DOMAIN_ORDER.get(s.domain, 9), s.entity_id))
    devices = _trim_to_bytes([_describe(hass, state) for state in states[:MAX_LIST_DEVICES]])
    result: dict[str, Any] = {"devices": devices}
    if len(devices) < len(states):
        result["truncated"] = True
    return result


def _trim_to_bytes(devices: list[dict[str, Any]]) -> list[dict[str, Any]]:
    while devices and len(json.dumps(devices, ensure_ascii=False).encode("utf-8")) > MAX_LIST_BYTES:
        devices.pop()
    return devices


def _exposed_state(hass: HomeAssistant, entity_id: Any) -> State:
    if not isinstance(entity_id, str) or not ENTITY_ID_PATTERN.fullmatch(entity_id):
        raise YBToolError("entity_id 格式无效", RESULT_ENTITY_NOT_FOUND)
    state = hass.states.get(entity_id)
    if state is None or not async_should_expose(hass, ASSISTANT, entity_id):
        raise YBToolError(f"{entity_id} 不存在或未开放给 Assist", RESULT_ENTITY_NOT_FOUND)
    return state


def _describe(hass: HomeAssistant, state: State) -> dict[str, Any]:
    sensitive = _is_sensitive(state)
    capabilities = {} if sensitive else _capabilities(state)
    result = {
        "entity_id": state.entity_id,
        "name": state.name,
        "domain": state.domain,
        "state": state.state,
        "unit": state.attributes.get("unit_of_measurement"),
        "device_class": state.attributes.get("device_class"),
        "area": _area_name(hass, state.entity_id),
        # Kept for App compatibility: only the existing power-switch domains.
        "controllable": state.domain in CONTROLLABLE_DOMAINS and not sensitive,
        "scene_controllable": state.domain in SCENE_DOMAINS and bool(capabilities) and not sensitive,
        "sensitive": sensitive,
        "attributes": _safe_attributes(state),
        "capabilities": capabilities,
        "actions": [] if sensitive else action_catalog(state),
        "last_changed": state.last_changed.isoformat(),
    }
    result.update(_device_fields(hass, state.entity_id))
    return result


def _device_fields(hass: HomeAssistant, entity_id: str) -> dict[str, str]:
    entry = er.async_get(hass).async_get(entity_id)
    if entry is None:
        return {"model": "", "ha_device_id": "", "device_name": ""}
    device_id = str(getattr(entry, "device_id", "") or "")
    device = dr.async_get(hass).async_get(device_id) if device_id else None
    return {
        "model": str(getattr(device, "model", "") or ""),
        "ha_device_id": device_id,
        "device_name": str(getattr(device, "name", "") or ""),
    }


def _is_sensitive(state: State) -> bool:
    if state.domain in SENSITIVE_DOMAINS:
        return True
    return (
        state.domain == "cover"
        and state.attributes.get("device_class") in SENSITIVE_DEVICE_CLASSES
    )


def _safe_attributes(state: State) -> dict[str, Any]:
    keys = (
        "brightness", "supported_color_modes", "color_temp_kelvin",
        "min_color_temp_kelvin", "max_color_temp_kelvin", "rgb_color", "effect", "effect_list",
        "current_temperature", "temperature", "hvac_mode", "hvac_modes",
        "min_temp", "max_temp", "target_temp_step", "fan_mode", "fan_modes",
        "swing_mode", "swing_modes", "current_humidity", "humidity", "target_humidity",
        "min_humidity", "max_humidity", "current_cover_position", "is_opening",
        "is_closing", "is_closed", "percentage", "preset_mode", "preset_modes",
        "current_direction", "oscillating", "mode", "available_modes",
        "volume_level", "is_volume_muted", "sound_mode", "sound_mode_list",
        "min", "max", "step",
    )
    result = {key: _json_safe(state.attributes[key]) for key in keys if key in state.attributes}
    brightness = _as_float(state.attributes.get("brightness"))
    if brightness is not None:
        result["brightness_pct"] = round(brightness / 255 * 100)
    return result


def _capabilities(state: State) -> dict[str, dict[str, Any]]:
    if state.domain in CONTROLLABLE_DOMAINS:
        capabilities: dict[str, dict[str, Any]] = {"turn_on": {}, "turn_off": {}}
        if state.domain == "light" and _supports_brightness(state):
            capabilities["set_brightness"] = {"min": 1, "max": 100, "step": 1, "unit": "%"}
        return capabilities
    if state.domain != "climate":
        return {}
    capabilities = {}
    modes = state.attributes.get("hvac_modes")
    if isinstance(modes, (list, tuple)) and modes:
        capabilities["set_hvac_mode"] = {"options": list(modes)}
    minimum = _as_float(state.attributes.get("min_temp"))
    maximum = _as_float(state.attributes.get("max_temp"))
    if minimum is not None and maximum is not None:
        step = _as_float(state.attributes.get("target_temp_step")) or 1.0
        capabilities["set_temperature"] = {"min": minimum, "max": maximum, "step": step}
    return capabilities


def _json_safe(value: Any) -> Any:
    """HA color and mode attributes are often tuples; the bridge response is JSON."""
    if isinstance(value, tuple):
        return [_json_safe(item) for item in value]
    if isinstance(value, list):
        return [_json_safe(item) for item in value]
    return value


def _supports_brightness(state: State) -> bool:
    # Enumerated MIoT brightness becomes an effect, not a continuous level.
    modes = state.attributes.get("supported_color_modes")
    return isinstance(modes, (list, tuple, set)) and "brightness" in modes


def _as_float(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def _area_name(hass: HomeAssistant, entity_id: str) -> str | None:
    entity = er.async_get(hass).async_get(entity_id)
    if entity is None:
        return None
    area_id = entity.area_id
    if area_id is None and entity.device_id:
        device = dr.async_get(hass).async_get(entity.device_id)
        area_id = device.area_id if device else None
    area = ar.async_get(hass).async_get_area(area_id) if area_id else None
    return area.name if area else None


async def _call_action(hass: HomeAssistant, arguments: dict[str, Any]) -> dict[str, Any]:
    state = _exposed_state(hass, arguments.get("entity_id"))
    _check_model(hass, state, arguments)
    _check_action_allowed(state, arguments.get("action"))
    _check_available(state)
    if "params" in arguments and not isinstance(arguments.get("params"), dict):
        raise YBToolError("params 必须是对象", RESULT_INVALID_PARAMS)
    params = arguments.get("params") or {}
    try:
        prepared = prepare_action(state, arguments.get("action"), params)
    except ActionRejected as err:
        raise YBToolError(str(err), err.code) from err
    timeout = _action_timeout(arguments)
    if prepared.skipped:
        result = _skipped_result(hass, state)
        result["accepted"] = False
        return result
    if prepared.expected is None:
        return await _execute_accepted(
            hass, state, prepared.domain, prepared.service, prepared.data, timeout,
        )
    result = await _execute(
        hass, state, prepared.domain, prepared.service, prepared.data,
        prepared.expected, timeout,
    )
    result["accepted"] = not result.get("timeout", False)
    return result


def _check_model(
    hass: HomeAssistant, state: State, arguments: dict[str, Any]
) -> None:
    if "model" not in arguments:
        return
    fields = _device_fields(hass, state.entity_id)
    model = arguments.get("model") or ""
    if model != fields["model"]:
        raise YBToolError(
            MODEL_MISMATCH_MESSAGE.format(model=fields["model"]),
            RESULT_MODEL_MISMATCH,
        )


def _check_action_allowed(state: State, action: Any) -> None:
    if _is_sensitive(state):
        raise YBToolError(
            f"不允许对敏感家居设备 {state.entity_id} 执行 {action}", RESULT_FORBIDDEN,
        )
    if not isinstance(action, str) or not action:
        return
    advertised = {item["action"] for item in action_catalog(state)}
    if action not in advertised:
        raise YBToolError(f"家居设备 {state.name} 不支持 {action}", RESULT_FORBIDDEN)


def _check_available(state: State) -> None:
    # Button and notify entities stay "unknown" until used; that is not offline.
    if state.state == "unavailable" or (
        state.state == "unknown" and state.domain not in {"button", "notify"}
    ):
        raise YBToolError(
            f"家居设备 {state.name} 当前不可用，请检查电源、网络或集成",
            RESULT_UNAVAILABLE,
        )


def _action_timeout(arguments: dict[str, Any]) -> float:
    raw = arguments.get("timeout_ms")
    if isinstance(raw, bool) or not isinstance(raw, int) or raw <= 0:
        return ACTION_TIMEOUT_SECONDS
    return min(ACTION_TIMEOUT_SECONDS, raw / 1000.0)


async def _execute_accepted(
    hass: HomeAssistant, state: State, domain: str, service: str,
    data: dict[str, Any], timeout: float,
) -> dict[str, Any]:
    action = asyncio.create_task(_call_and_accept(hass, state, domain, service, data))
    done, _ = await asyncio.wait({action}, timeout=timeout)
    if done:
        return action.result()
    action.add_done_callback(lambda task: _log_late_action(task, state.entity_id))
    result = _describe(hass, hass.states.get(state.entity_id) or state)
    result.update(accepted=False, confirmed=False, timeout=True, action_status="timeout")
    return result


async def _call_and_accept(
    hass: HomeAssistant, state: State, domain: str, service: str, data: dict[str, Any],
) -> dict[str, Any]:
    await hass.services.async_call(
        domain, service, {"entity_id": state.entity_id, **data},
        blocking=True, context=Context(),
    )
    result = _describe(hass, hass.states.get(state.entity_id) or state)
    result.update(accepted=True, confirmed=False, action_status="accepted")
    return result


async def _execute(
    hass: HomeAssistant, state: State, domain: str, service: str,
    data: dict[str, Any], expected: str | Callable[[State], bool],
    timeout: float,
) -> dict[str, Any]:
    action = asyncio.create_task(
        _execute_and_confirm(hass, state, domain, service, data, expected)
    )
    done, _ = await asyncio.wait({action}, timeout=timeout)
    if done:
        return action.result()

    # Do not cancel or retry an in-flight device operation: cancellation cannot
    # undo a command already accepted by the platform. Keep it observable.
    action.add_done_callback(
        lambda task: _log_late_action(task, state.entity_id)
    )
    result = _describe(hass, hass.states.get(state.entity_id) or state)
    result.update(confirmed=False, timeout=True, action_status="timeout")
    return result


async def _execute_and_confirm(
    hass: HomeAssistant, state: State, domain: str, service: str, data: dict[str, Any],
    expected: str | Callable[[State], bool],
) -> dict[str, Any]:
    await hass.services.async_call(
        domain, service, {"entity_id": state.entity_id, **data},
        blocking=True, context=Context(),
    )
    confirmed = await _wait_for_state(hass, state.entity_id, expected)
    result = _describe(hass, hass.states.get(state.entity_id) or state)
    result["confirmed"] = confirmed
    result["action_status"] = "success" if confirmed else "unconfirmed"
    return result


def _log_late_action(task: "asyncio.Task[dict[str, Any]]", entity_id: str) -> None:
    try:
        result = task.result()
    except Exception as err:  # pylint: disable=broad-except
        _LOGGER.warning("Late device action failed: entity=%s, error=%s", entity_id, err)
        return
    _LOGGER.warning(
        "Late device action completed after deadline: entity=%s, state=%s, confirmed=%s",
        entity_id, result.get("state"), result.get("confirmed"),
    )


def _skipped_result(hass: HomeAssistant, state: State) -> dict[str, Any]:
    result = _describe(hass, state)
    result.update(confirmed=True, action_status="skipped")
    return result


async def _wait_for_state(
    hass: HomeAssistant, entity_id: str, expected: str | Callable[[State], bool]
) -> bool:
    """Wait until HA reports the expected state; the service call alone is not proof."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + CONFIRM_TIMEOUT_SECONDS
    while loop.time() < deadline:
        current = hass.states.get(entity_id)
        if current is not None:
            matches = expected(current) if callable(expected) else current.state == expected
            if matches:
                return True
        await asyncio.sleep(CONFIRM_POLL_SECONDS)
    return False
