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

from . import strings as txt
from .ha_report import MAX_HA_NAME_CHARS
from .error_kinds import (
    ERROR_KIND_AUTH_EXPIRED,
    ERROR_KIND_COMMAND_REJECTED,
    ERROR_KIND_DEVICE_NOT_RESPONDING,
    ERROR_KIND_DEVICE_OFF,
    ERROR_KIND_DEVICE_OFFLINE,
    ERROR_KIND_FORBIDDEN,
    ERROR_KIND_INTERNAL,
    ERROR_KIND_INVALID_PARAMS,
    ERROR_KIND_MODE_NOT_SUPPORTED,
    ERROR_KIND_MODE_NOT_SUPPORT_TEMP,
    ERROR_KIND_VALUE_OUT_OF_RANGE,
    RESULT_CODE_KINDS,
)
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

ConfigEntryAuthFailed: type[Exception] | None
try:
    from homeassistant.exceptions import (
        ConfigEntryAuthFailed as _ConfigEntryAuthFailed,
    )
except ImportError:  # pragma: no cover - lightweight unit test stubs
    ConfigEntryAuthFailed = None
else:
    ConfigEntryAuthFailed = _ConfigEntryAuthFailed

ASSISTANT = "conversation"
SOURCE_REAUTH = "reauth"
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

    def __init__(
        self, message: str, code: int = RESULT_INTERNAL_ERROR, kind: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        # Stable semantic kind for backend/App localization; derived from code
        # when the raise site has nothing finer to say.
        self.error_kind = kind or RESULT_CODE_KINDS.get(code, ERROR_KIND_INTERNAL)


async def async_call_yb_tool(hass: HomeAssistant, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    if name in ALLOWED_ARGUMENTS and set(arguments) - ALLOWED_ARGUMENTS[name]:
        raise YBToolError(txt.APP_UNSUPPORTED_ARGUMENTS, RESULT_INVALID_PARAMS)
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
        raise YBToolError(txt.APP_RENAME_MISSING, RESULT_INVALID_PARAMS)
    ha_name = raw_name.strip()
    if not ha_name:
        raise YBToolError(txt.APP_RENAME_EMPTY, RESULT_INVALID_PARAMS)
    if len(ha_name) > MAX_HA_NAME_CHARS:
        raise YBToolError(
            txt.APP_RENAME_TOO_LONG.format(max=MAX_HA_NAME_CHARS), RESULT_INVALID_PARAMS,
        )
    try:
        await hass.config.async_update(location_name=ha_name)
    except Exception as err:
        _LOGGER.warning("Failed to rename HA location_name", exc_info=True)
        raise YBToolError(txt.APP_RENAME_FAILED.format(error=err), RESULT_INTERNAL_ERROR) from err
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
        raise YBToolError(txt.APP_ENTITY_ID_INVALID, RESULT_ENTITY_NOT_FOUND)
    if not async_should_expose(hass, ASSISTANT, entity_id):
        raise YBToolError(
            txt.APP_ENTITY_NOT_FOUND.format(entity_id=entity_id),
            RESULT_ENTITY_NOT_FOUND,
        )
    state = hass.states.get(entity_id)
    if state is None:
        label = _reauth_integration_label(hass, entity_id)
        if label is not None:
            raise YBToolError(
                _reauth_error_message(_registry_entity_name(hass, entity_id), label),
                RESULT_UNAVAILABLE,
                ERROR_KIND_AUTH_EXPIRED,
            )
        raise YBToolError(
            txt.APP_ENTITY_NOT_FOUND.format(entity_id=entity_id),
            RESULT_ENTITY_NOT_FOUND,
        )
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


# Integrations whose climate entity rejects temperature changes while powered
# off (Hisense raises) or silently ignores them (Xiaomi sends but the device
# drops it). Gree and Midea apply the target without powering on, so they stay
# out of this set: blocking them would break a working feature.
CLIMATE_OFF_REJECTS_TEMP = frozenset({"hisense", "xiaomi_home"})
CLIMATE_OFF_REJECTS_FAN = frozenset({"hisense"})
CLIMATE_OFF_REJECTS_SWING = frozenset({"hisense"})


def _climate_off_mode(state: State) -> bool:
    return state.state == "off" or state.attributes.get("hvac_mode") == "off"


def _check_powered_off(
    hass: HomeAssistant, state: State, action: Any,
) -> None:
    """Reject operations a powered-off device cannot take, before we call it.

    Only integrations known to reject (or silently drop) the command are
    guarded, so brands that apply a target while off keep working.
    """
    if state.domain != "climate" or not _climate_off_mode(state):
        return
    if not isinstance(action, str):
        return
    rules = {
        "climate.set_temperature": (
            CLIMATE_OFF_REJECTS_TEMP, txt.APP_POWERED_OFF_TEMP,
        ),
        "climate.set_fan_mode": (
            CLIMATE_OFF_REJECTS_FAN, txt.APP_POWERED_OFF_FAN,
        ),
        "climate.set_swing_mode": (
            CLIMATE_OFF_REJECTS_SWING, txt.APP_POWERED_OFF_SWING,
        ),
    }
    rule = rules.get(action)
    if rule is None:
        return
    guarded, suffix = rule
    if _integration_label(hass, state.entity_id) not in guarded:
        return
    # 5001 (not 4005): the entity is "off", not "unavailable". 4005 means the
    # entity state is unavailable, and the App maps it to a fixed "check power
    # and network" text, which would mislead a user who simply powered off.
    raise YBToolError(
        txt.APP_POWERED_OFF_PREFIX.format(name=state.name, reason=suffix),
        RESULT_INTERNAL_ERROR,
        ERROR_KIND_DEVICE_OFF,
    )


async def _call_action(hass: HomeAssistant, arguments: dict[str, Any]) -> dict[str, Any]:
    state = _exposed_state(hass, arguments.get("entity_id"))
    _check_model(hass, state, arguments)
    _check_action_allowed(state, arguments.get("action"))
    _check_available(hass, state)
    _check_powered_off(hass, state, arguments.get("action"))
    if "params" in arguments and not isinstance(arguments.get("params"), dict):
        raise YBToolError(txt.APP_PARAMS_NOT_OBJECT, RESULT_INVALID_PARAMS)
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
            txt.APP_SENSITIVE_FORBIDDEN.format(entity_id=state.entity_id, action=action), RESULT_FORBIDDEN,
        )
    if not isinstance(action, str) or not action:
        return
    advertised = {item["action"] for item in action_catalog(state)}
    if action not in advertised:
        raise YBToolError(txt.APP_ENTITY_UNSUPPORTED_ACTION.format(name=state.name, action=action), RESULT_FORBIDDEN)


def _check_available(hass: HomeAssistant, state: State) -> None:
    # Button and notify entities stay "unknown" until used; that is not offline.
    if state.state == "unavailable" or (
        state.state == "unknown" and state.domain not in {"button", "notify"}
    ):
        label = _reauth_integration_label(hass, state.entity_id)
        if label is not None:
            raise YBToolError(
                _reauth_error_message(state.name, label),
                RESULT_UNAVAILABLE,
                ERROR_KIND_AUTH_EXPIRED,
            )
        raise YBToolError(
            txt.APP_ENTITY_UNAVAILABLE.format(name=state.name),
            RESULT_UNAVAILABLE,
            ERROR_KIND_DEVICE_OFFLINE,
        )


def _reauth_error_message(device_name: str, integration_label: str) -> str:
    return txt.auth_expired(device_name, integration_label)


def _vendor_error_message(device_name: str, kind: str) -> str:
    return txt.vendor_error(kind, device_name)


def _entity_registry_entry(hass: HomeAssistant, entity_id: str) -> Any | None:
    try:
        entity_registry = er.async_get(hass)
        if entity_registry is None:
            return None
        return entity_registry.async_get(entity_id)
    except Exception:  # pylint: disable=broad-except
        _LOGGER.debug(
            "Failed to look up entity registry for %s", entity_id, exc_info=True,
        )
        return None


def _entity_config_entry(hass: HomeAssistant, entity_id: str) -> Any | None:
    entry_item = _entity_registry_entry(hass, entity_id)
    config_entry_id = str(getattr(entry_item, "config_entry_id", "") or "")
    if not config_entry_id:
        return None
    config_entries = getattr(hass, "config_entries", None)
    get_entry = getattr(config_entries, "async_get_entry", None)
    if not callable(get_entry):
        return None
    try:
        return get_entry(config_entry_id)
    except Exception:  # pylint: disable=broad-except
        _LOGGER.debug(
            "Failed to look up config entry %s", config_entry_id, exc_info=True,
        )
        return None


def _config_entry_label(config_entry: Any | None) -> str:
    """Return the integration domain only; avoid entry.title which may contain PII."""
    if config_entry is None:
        return ""
    return str(getattr(config_entry, "domain", "") or "").strip()


def _integration_label(hass: HomeAssistant, entity_id: str) -> str:
    return _config_entry_label(_entity_config_entry(hass, entity_id))


def _registry_entity_name(hass: HomeAssistant, entity_id: str) -> str:
    entry_item = _entity_registry_entry(hass, entity_id)
    if entry_item is None:
        return entity_id
    for attr in ("name", "original_name"):
        value = str(getattr(entry_item, attr, "") or "").strip()
        if value:
            return value
    return entity_id


def _iter_config_flows(hass: HomeAssistant, config_entry: Any, entry_id: str) -> Any:
    flow_mgr = getattr(getattr(hass, "config_entries", None), "flow", None)
    if flow_mgr is None:
        return ()
    domain = _config_entry_label(config_entry)
    progress_by_handler = getattr(flow_mgr, "async_progress_by_handler", None)
    progress_all = getattr(flow_mgr, "async_progress", None)
    try:
        if domain and callable(progress_by_handler):
            return progress_by_handler(domain) or ()
        if callable(progress_all):
            return progress_all() or ()
    except Exception:  # pylint: disable=broad-except
        _LOGGER.debug(
            "Failed to inspect config flows for %s", entry_id, exc_info=True,
        )
    return ()


def _is_matching_reauth_flow(flow: Any, entry_id: str) -> bool:
    if not isinstance(flow, dict):
        return False
    context = flow.get("context")
    if not isinstance(context, dict):
        return False
    return (
        context.get("source") == SOURCE_REAUTH
        and str(context.get("entry_id") or "") == entry_id
    )


def _has_active_reauth_flow(hass: HomeAssistant, config_entry: Any) -> bool:
    entry_id = str(getattr(config_entry, "entry_id", "") or "")
    if not entry_id:
        return False
    active_flows = getattr(config_entry, "async_get_active_flows", None)
    if callable(active_flows):
        try:
            flows = active_flows(hass, {SOURCE_REAUTH})
            if next(iter(flows), None) is not None:
                return True
        except Exception:  # pylint: disable=broad-except
            _LOGGER.debug(
                "Failed to inspect active flows for %s", entry_id, exc_info=True,
            )
    return any(
        _is_matching_reauth_flow(flow, entry_id)
        for flow in _iter_config_flows(hass, config_entry, entry_id)
    )


def _reauth_integration_label(hass: HomeAssistant, entity_id: str) -> str | None:
    config_entry = _entity_config_entry(hass, entity_id)
    if config_entry is None or not _has_active_reauth_flow(hass, config_entry):
        return None
    return _config_entry_label(config_entry)


def _is_auth_failed_error(err: BaseException) -> bool:
    seen: set[int] = set()
    current: BaseException | None = err
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if (
            ConfigEntryAuthFailed is not None
            and isinstance(current, ConfigEntryAuthFailed)
        ):
            return True
        mro = type(current).__mro__
        if any(cls.__name__ == "ConfigEntryAuthFailed" for cls in mro):
            return True
        current = current.__cause__ or current.__context__
    return False


# --- Vendor error classification -------------------------------------------
# HA's HomeAssistantError.__str__ is always English regardless of locale, so
# every vendor string has to be mapped here. Rules are matched against the
# lowercased message text. Order matters: the first hit wins.
#
# Tuya and the HA core use translation_key, which is matched structurally
# before any text rule runs (see _translation_key_kind).
_TRANSLATION_KEY_KINDS = {
    ("tuya", "command_not_accepted"): ERROR_KIND_COMMAND_REJECTED,
    ("tuya", "command_rejected"): ERROR_KIND_COMMAND_REJECTED,
    ("tuya", "command_rejected_with_reason"): ERROR_KIND_COMMAND_REJECTED,
    ("tuya", "command_sign_invalid"): ERROR_KIND_AUTH_EXPIRED,
    ("tuya", "command_rate_limited"): ERROR_KIND_COMMAND_REJECTED,
    ("tuya", "send_command_failed"): ERROR_KIND_DEVICE_OFFLINE,
    # Midea official integration (HA core), distinct from HACS midea_ac_lan.
    ("midea", "device_communication_error"): ERROR_KIND_DEVICE_OFFLINE,
    ("midea", "e1_device_off"): ERROR_KIND_DEVICE_OFF,
    ("midea", "unable_connect_device"): ERROR_KIND_DEVICE_OFFLINE,
    ("midea", "unable_initialize_device"): ERROR_KIND_DEVICE_OFFLINE,
    ("midea", "unsupported_hvac_mode"): ERROR_KIND_MODE_NOT_SUPPORTED,
    # Roborock
    ("roborock", "command_failed"): ERROR_KIND_COMMAND_REJECTED,
    ("roborock", "invalid_command"): ERROR_KIND_MODE_NOT_SUPPORTED,
    ("roborock", "invalid_fan_speed"): ERROR_KIND_MODE_NOT_SUPPORTED,
    ("roborock", "invalid_q10_coordinate"): ERROR_KIND_VALUE_OUT_OF_RANGE,
    ("roborock", "invalid_q10_zone"): ERROR_KIND_VALUE_OUT_OF_RANGE,
    ("roborock", "segment_id_parse_error"): ERROR_KIND_INVALID_PARAMS,
    ("roborock", "map_not_found"): ERROR_KIND_DEVICE_OFFLINE,
    ("roborock", "position_not_found"): ERROR_KIND_DEVICE_NOT_RESPONDING,
    ("roborock", "button_press_failed"): ERROR_KIND_COMMAND_REJECTED,
    ("roborock", "select_option_failed"): ERROR_KIND_COMMAND_REJECTED,
    ("roborock", "no_dock_error_to_resolve"): ERROR_KIND_COMMAND_REJECTED,
    ("roborock", "request_fail"): ERROR_KIND_DEVICE_OFFLINE,
    ("roborock", "update_data_fail"): ERROR_KIND_DEVICE_OFFLINE,
    ("roborock", "map_failure"): ERROR_KIND_COMMAND_REJECTED,
    ("roborock", "mqtt_unauthorized"): ERROR_KIND_AUTH_EXPIRED,
    ("roborock", "invalid_credentials"): ERROR_KIND_AUTH_EXPIRED,
    ("roborock", "invalid_user_agreement"): ERROR_KIND_AUTH_EXPIRED,
    ("roborock", "no_user_agreement"): ERROR_KIND_AUTH_EXPIRED,
    ("roborock", "home_data_fail"): ERROR_KIND_DEVICE_OFFLINE,
    ("roborock", "update_options_failed"): ERROR_KIND_COMMAND_REJECTED,
    # Ecovacs
    ("ecovacs", "vacuum_send_command_not_supported"): ERROR_KIND_MODE_NOT_SUPPORTED,
    ("ecovacs", "vacuum_send_command_params_dict"): ERROR_KIND_INVALID_PARAMS,
    ("ecovacs", "vacuum_send_command_params_required"): ERROR_KIND_INVALID_PARAMS,
    ("ecovacs", "vacuum_raw_get_positions_not_supported"): (
        ERROR_KIND_MODE_NOT_SUPPORTED
    ),
    ("ecovacs", "device_verification_required"): ERROR_KIND_AUTH_EXPIRED,
    ("ecovacs", "invalid_auth"): ERROR_KIND_AUTH_EXPIRED,
    ("ecovacs", "setup_error"): ERROR_KIND_DEVICE_OFFLINE,
    # Broadlink
    ("broadlink", "send_command_failed"): ERROR_KIND_DEVICE_OFFLINE,
    ("broadlink", "connect_failed"): ERROR_KIND_DEVICE_OFFLINE,
    ("broadlink", "device_not_found"): ERROR_KIND_DEVICE_OFFLINE,
    ("broadlink", "command_not_found"): ERROR_KIND_MODE_NOT_SUPPORTED,
    ("broadlink", "commands_not_found"): ERROR_KIND_MODE_NOT_SUPPORTED,
    ("broadlink", "invalid_command"): ERROR_KIND_INVALID_PARAMS,
    ("broadlink", "frequency_not_supported"): ERROR_KIND_MODE_NOT_SUPPORTED,
    ("broadlink", "rf_not_supported"): ERROR_KIND_MODE_NOT_SUPPORTED,
    ("broadlink", "rf_learn_frequency_not_supported"): ERROR_KIND_MODE_NOT_SUPPORTED,
    ("broadlink", "invalid_rf_timings"): ERROR_KIND_INVALID_PARAMS,
    ("broadlink", "timing_too_long"): ERROR_KIND_VALUE_OUT_OF_RANGE,
    ("broadlink", "setpoint_limits_inverted"): ERROR_KIND_VALUE_OUT_OF_RANGE,
    ("broadlink", "transmit_failed"): ERROR_KIND_COMMAND_REJECTED,
    ("broadlink", "learn_command_failed"): ERROR_KIND_COMMAND_REJECTED,
    ("broadlink", "learn_commands_failed"): ERROR_KIND_COMMAND_REJECTED,
    ("broadlink", "update_failed"): ERROR_KIND_DEVICE_OFFLINE,
    ("broadlink", "setup_failed"): ERROR_KIND_DEVICE_OFFLINE,
    ("broadlink", "unload_failed"): ERROR_KIND_INTERNAL,
    # Yeelight / Orvibo / legacy Xiaomi miio
    ("yeelight", "set_music_mode_failed"): ERROR_KIND_COMMAND_REJECTED,
    ("orvibo", "turn_on_error"): ERROR_KIND_COMMAND_REJECTED,
    ("orvibo", "turn_off_error"): ERROR_KIND_COMMAND_REJECTED,
    ("orvibo", "init_error"): ERROR_KIND_DEVICE_OFFLINE,
    ("xiaomi_miio", "invalid_fan_speed"): ERROR_KIND_MODE_NOT_SUPPORTED,
    ("xiaomi_miio", "unsupported_model"): ERROR_KIND_MODE_NOT_SUPPORTED,
    # --- International vendors: all use standard translation_key ---
    # LG ThinQ
    ("lg_thinq", "connection_error"): ERROR_KIND_DEVICE_OFFLINE,
    ("lg_thinq", "device_not_connected"): ERROR_KIND_DEVICE_OFFLINE,
    ("lg_thinq", "failed_to_connect_mqtt"): ERROR_KIND_DEVICE_OFFLINE,
    # Bosch SHC
    ("bosch_shc", "unsupported_hvac_mode"): ERROR_KIND_MODE_NOT_SUPPORTED,
    ("bosch_shc", "update_install_failed"): ERROR_KIND_COMMAND_REJECTED,
    ("bosch_shc", "update_not_ready"): ERROR_KIND_COMMAND_REJECTED,
    # Electrolux
    ("electrolux", "authorization_failed"): ERROR_KIND_AUTH_EXPIRED,
    ("electrolux", "command_validation_failed"): ERROR_KIND_INVALID_PARAMS,
    ("electrolux", "fan_speed_not_available"): ERROR_KIND_MODE_NOT_SUPPORTED,
    ("electrolux", "generic_error"): ERROR_KIND_INTERNAL,
    ("electrolux", "no_map_selected"): ERROR_KIND_INVALID_PARAMS,
    ("electrolux", "read_only_option"): ERROR_KIND_MODE_NOT_SUPPORTED,
    ("electrolux", "remote_control_disabled"): ERROR_KIND_FORBIDDEN,
    ("electrolux", "unsupported_operation"): ERROR_KIND_MODE_NOT_SUPPORTED,
    ("electrolux", "unsupported_state_for_command"): ERROR_KIND_DEVICE_OFF,
    # Miele
    ("miele", "invalid_option"): ERROR_KIND_MODE_NOT_SUPPORTED,
    ("miele", "set_state_error"): ERROR_KIND_COMMAND_REJECTED,
    ("miele", "set_program_error"): ERROR_KIND_COMMAND_REJECTED,
    ("miele", "set_program_oven_error"): ERROR_KIND_COMMAND_REJECTED,
    ("miele", "get_programs_error"): ERROR_KIND_DEVICE_OFFLINE,
    # Daikin
    ("daikin", "cannot_connect"): ERROR_KIND_DEVICE_OFFLINE,
    ("daikin", "error_communicating"): ERROR_KIND_DEVICE_OFFLINE,
    ("daikin", "not_ready"): ERROR_KIND_DEVICE_OFFLINE,
    ("daikin", "unsupported_device"): ERROR_KIND_MODE_NOT_SUPPORTED,
    ("daikin", "zone_hvac_mode_unsupported"): ERROR_KIND_MODE_NOT_SUPPORT_TEMP,
    ("daikin", "zone_hvac_read_only"): ERROR_KIND_MODE_NOT_SUPPORTED,
    ("daikin", "zone_inactive"): ERROR_KIND_DEVICE_OFF,
    ("daikin", "zone_missing"): ERROR_KIND_INVALID_PARAMS,
    ("daikin", "zone_set_failed"): ERROR_KIND_COMMAND_REJECTED,
    ("daikin", "zone_temperature_missing"): ERROR_KIND_INVALID_PARAMS,
    # Honeywell
    ("honeywell", "temp_failed"): ERROR_KIND_COMMAND_REJECTED,
    ("honeywell", "temp_failed_range"): ERROR_KIND_VALUE_OUT_OF_RANGE,
    ("honeywell", "temp_failed_value"): ERROR_KIND_INVALID_PARAMS,
    ("honeywell", "hold_until_invalid_temperature"): ERROR_KIND_VALUE_OUT_OF_RANGE,
    ("honeywell", "hold_until_invalid_mode"): ERROR_KIND_MODE_NOT_SUPPORTED,
    ("honeywell", "hold_until_temperature_mode"): ERROR_KIND_MODE_NOT_SUPPORT_TEMP,
    ("honeywell", "fan_mode_failed"): ERROR_KIND_COMMAND_REJECTED,
    ("honeywell", "sys_mode_failed"): ERROR_KIND_COMMAND_REJECTED,
    ("honeywell", "away_mode_failed"): ERROR_KIND_COMMAND_REJECTED,
    # Bosch/Siemens home appliances
    ("home_connect", "appliance_disconnected"): ERROR_KIND_DEVICE_OFFLINE,
    ("home_connect", "auth_error"): ERROR_KIND_AUTH_EXPIRED,
    ("home_connect", "turn_on_not_supported"): ERROR_KIND_MODE_NOT_SUPPORTED,
    ("home_connect", "turn_off_not_supported"): ERROR_KIND_MODE_NOT_SUPPORTED,
    ("home_connect", "start_program_option_not_writable"): (
        ERROR_KIND_MODE_NOT_SUPPORTED
    ),
    ("home_connect", "execute_command"): ERROR_KIND_COMMAND_REJECTED,
    ("home_connect", "start_program"): ERROR_KIND_COMMAND_REJECTED,
    ("home_connect", "stop_program"): ERROR_KIND_COMMAND_REJECTED,
    ("home_connect", "set_option"): ERROR_KIND_COMMAND_REJECTED,
    ("home_connect", "set_setting"): ERROR_KIND_COMMAND_REJECTED,
    ("home_connect", "fetch_api_error"): ERROR_KIND_DEVICE_OFFLINE,
    ("home_connect", "no_program_to_start"): ERROR_KIND_INVALID_PARAMS,
    # Viessmann ViCare
    ("vicare", "api_error"): ERROR_KIND_DEVICE_OFFLINE,
    ("vicare", "holiday_not_supported"): ERROR_KIND_MODE_NOT_SUPPORTED,
    ("vicare", "schedule_mode_not_supported"): ERROR_KIND_MODE_NOT_SUPPORTED,
    ("vicare", "program_not_selectable"): ERROR_KIND_MODE_NOT_SUPPORTED,
    ("vicare", "program_not_activated"): ERROR_KIND_COMMAND_REJECTED,
    ("vicare", "program_not_deactivated"): ERROR_KIND_COMMAND_REJECTED,
    ("vicare", "holiday_end_before_start"): ERROR_KIND_INVALID_PARAMS,
    ("vicare", "schedule_slots_overlap"): ERROR_KIND_INVALID_PARAMS,
    ("vicare", "schedule_too_many_slots"): ERROR_KIND_INVALID_PARAMS,
    ("vicare", "schedule_time_off_grid"): ERROR_KIND_VALUE_OUT_OF_RANGE,
    # VeSync / Levoit
    ("vesync", "command_failed"): ERROR_KIND_COMMAND_REJECTED,
    ("vesync", "command_failed_no_response"): ERROR_KIND_DEVICE_NOT_RESPONDING,
    ("vesync", "invalid_mode"): ERROR_KIND_MODE_NOT_SUPPORTED,
    ("vesync", "invalid_auth"): ERROR_KIND_AUTH_EXPIRED,
    ("vesync", "server_error"): ERROR_KIND_DEVICE_OFFLINE,
    ("vesync", "api_response_error"): ERROR_KIND_DEVICE_OFFLINE,
    ("vesync", "update_failed"): ERROR_KIND_DEVICE_OFFLINE,
    ("vesync", "power_not_supported"): ERROR_KIND_MODE_NOT_SUPPORTED,
    ("vesync", "oscillation_not_supported"): ERROR_KIND_MODE_NOT_SUPPORTED,
    ("vesync", "child_lock_not_supported"): ERROR_KIND_MODE_NOT_SUPPORTED,
    ("vesync", "display_not_supported"): ERROR_KIND_MODE_NOT_SUPPORTED,
    ("vesync", "nightlight_not_supported"): ERROR_KIND_MODE_NOT_SUPPORTED,
    ("vesync", "mute_not_supported"): ERROR_KIND_MODE_NOT_SUPPORTED,
    ("vesync", "drying_mode_not_supported"): ERROR_KIND_MODE_NOT_SUPPORTED,
    ("vesync", "auto_preference_not_supported"): ERROR_KIND_MODE_NOT_SUPPORTED,
    ("vesync", "auto_stop_not_supported"): ERROR_KIND_MODE_NOT_SUPPORTED,
    # SmartThings
    ("smartthings", "authentication_failed"): ERROR_KIND_AUTH_EXPIRED,
    ("smartthings", "missing_token"): ERROR_KIND_AUTH_EXPIRED,
    ("smartthings", "cannot_connect"): ERROR_KIND_DEVICE_OFFLINE,
    ("smartthings", "option_not_supported"): ERROR_KIND_MODE_NOT_SUPPORTED,
    ("smartthings", "dishwasher_machine_state"): ERROR_KIND_DEVICE_OFF,
    ("smartthings", "remote_control_status"): ERROR_KIND_FORBIDDEN,
    ("smartthings", "entitlement_required"): ERROR_KIND_FORBIDDEN,
    ("smartthings", "quota_exceeded"): ERROR_KIND_FORBIDDEN,
    # ecobee / tado / Netatmo / YoLink
    ("ecobee", "credentials_rejected"): ERROR_KIND_AUTH_EXPIRED,
    ("ecobee", "failed_to_refresh_tokens"): ERROR_KIND_AUTH_EXPIRED,
    ("ecobee", "mfa_reauthentication_needed"): ERROR_KIND_AUTH_EXPIRED,
    ("ecobee", "invalid_preset"): ERROR_KIND_MODE_NOT_SUPPORTED,
    ("ecobee", "invalid_sensor"): ERROR_KIND_MODE_NOT_SUPPORTED,
    ("netatmo", "cannot_connect"): ERROR_KIND_DEVICE_OFFLINE,
    ("yolink", "cannot_connect"): ERROR_KIND_DEVICE_OFFLINE,
    # HA core device domains
    ("climate", "temp_out_of_range"): ERROR_KIND_VALUE_OUT_OF_RANGE,
    ("climate", "humidity_out_of_range"): ERROR_KIND_VALUE_OUT_OF_RANGE,
    ("climate", "not_valid_hvac_mode"): ERROR_KIND_MODE_NOT_SUPPORTED,
    ("climate", "not_valid_fan_mode"): ERROR_KIND_MODE_NOT_SUPPORTED,
    ("climate", "not_valid_swing_mode"): ERROR_KIND_MODE_NOT_SUPPORTED,
    ("climate", "not_valid_horizontal_swing_mode"): ERROR_KIND_MODE_NOT_SUPPORTED,
    ("climate", "not_valid_preset_mode"): ERROR_KIND_MODE_NOT_SUPPORTED,
    ("climate", "low_temp_higher_than_high_temp"): ERROR_KIND_VALUE_OUT_OF_RANGE,
    ("climate", "missing_target_temperature_entity_feature"): (
        ERROR_KIND_MODE_NOT_SUPPORT_TEMP
    ),
    ("climate", "missing_target_temperature_range_entity_feature"): (
        ERROR_KIND_MODE_NOT_SUPPORT_TEMP
    ),
    ("fan", "not_valid_preset_mode"): ERROR_KIND_MODE_NOT_SUPPORTED,
    ("humidifier", "humidity_out_of_range"): ERROR_KIND_VALUE_OUT_OF_RANGE,
    ("water_heater", "not_valid_operation_mode"): ERROR_KIND_MODE_NOT_SUPPORTED,
    ("water_heater", "operation_list_not_defined"): ERROR_KIND_MODE_NOT_SUPPORTED,
    ("number", "out_of_range"): ERROR_KIND_VALUE_OUT_OF_RANGE,
    ("select", "not_valid_option"): ERROR_KIND_MODE_NOT_SUPPORTED,
    ("select", "no_options"): ERROR_KIND_MODE_NOT_SUPPORTED,
    ("lock", "add_default_code"): ERROR_KIND_INVALID_PARAMS,
}

# Substring rules, checked in order. Every pattern is lowercase.
_MESSAGE_KINDS: tuple[tuple[str, str], ...] = (
    # --- Device powered off (Hisense, generic wording) ---
    ("when power is off", ERROR_KIND_DEVICE_OFF),
    ("power is off", ERROR_KIND_DEVICE_OFF),
    ("device is off", ERROR_KIND_DEVICE_OFF),
    ("device is turned off", ERROR_KIND_DEVICE_OFF),
    # --- Mode blocks the operation ---
    ("fan only", ERROR_KIND_MODE_NOT_SUPPORT_TEMP),
    ("fan_only", ERROR_KIND_MODE_NOT_SUPPORT_TEMP),
    ("cannot set temperature in", ERROR_KIND_MODE_NOT_SUPPORT_TEMP),
    ("not support temperature", ERROR_KIND_MODE_NOT_SUPPORT_TEMP),
    ("mode_not_support_temp", ERROR_KIND_MODE_NOT_SUPPORT_TEMP),
    # --- Value / range ---
    ("outside the configured range", ERROR_KIND_VALUE_OUT_OF_RANGE),
    ("out of range", ERROR_KIND_VALUE_OUT_OF_RANGE),
    ("outside valid range", ERROR_KIND_VALUE_OUT_OF_RANGE),
    ("is not valid. accepted range", ERROR_KIND_VALUE_OUT_OF_RANGE),
    ("exceeds the maximum", ERROR_KIND_VALUE_OUT_OF_RANGE),
    ("invalid targettemperature", ERROR_KIND_VALUE_OUT_OF_RANGE),
    ("targettemperature value", ERROR_KIND_VALUE_OUT_OF_RANGE),
    # --- Parameter problems (Haier and others raise plain strings) ---
    ("requires an integer", ERROR_KIND_INVALID_PARAMS),
    ("invalid boolean", ERROR_KIND_INVALID_PARAMS),
    (txt.KEYWORD_INVALID_BOOL, ERROR_KIND_INVALID_PARAMS),
    ("invalid value", ERROR_KIND_INVALID_PARAMS),
    # --- Unsupported mode / option / capability ---
    ("unsupported", ERROR_KIND_MODE_NOT_SUPPORTED),
    ("not supported", ERROR_KIND_MODE_NOT_SUPPORTED),
    ("not valid", ERROR_KIND_MODE_NOT_SUPPORTED),
    ("invalid hvac_mode", ERROR_KIND_MODE_NOT_SUPPORTED),
    ("invalid preset mode", ERROR_KIND_MODE_NOT_SUPPORTED),
    ("invalid fan mode", ERROR_KIND_MODE_NOT_SUPPORTED),
    ("not writable", ERROR_KIND_MODE_NOT_SUPPORTED),
    # --- Offline / removed ---
    ("device is offline", ERROR_KIND_DEVICE_OFFLINE),
    ("device offline", ERROR_KIND_DEVICE_OFFLINE),
    ("removed or offline", ERROR_KIND_DEVICE_OFFLINE),
    ("did not exist", ERROR_KIND_DEVICE_OFFLINE),
    ("did not exist,", ERROR_KIND_DEVICE_OFFLINE),
    ("not exist", ERROR_KIND_DEVICE_OFFLINE),
    ("unavailable", ERROR_KIND_DEVICE_OFFLINE),
    ("no route", ERROR_KIND_DEVICE_OFFLINE),
    ("network", ERROR_KIND_DEVICE_OFFLINE),
    ("connection", ERROR_KIND_DEVICE_OFFLINE),
    ("timeout", ERROR_KIND_DEVICE_OFFLINE),
    ("timed out", ERROR_KIND_DEVICE_OFFLINE),
    # --- Auth ---
    ("access_token", ERROR_KIND_AUTH_EXPIRED),
    ("access token", ERROR_KIND_AUTH_EXPIRED),
    ("unauthorized", ERROR_KIND_AUTH_EXPIRED),
    ("unauthorised", ERROR_KIND_AUTH_EXPIRED),
    ("authentication", ERROR_KIND_AUTH_EXPIRED),
    ("token is illegal", ERROR_KIND_AUTH_EXPIRED),
    (txt.KEYWORD_LOGIN_EXPIRED, ERROR_KIND_AUTH_EXPIRED),
    (txt.KEYWORD_TOKEN, ERROR_KIND_AUTH_EXPIRED),
    (txt.KEYWORD_AUTH, ERROR_KIND_AUTH_EXPIRED),
    # --- Device did not answer ---
    ("not responding", ERROR_KIND_DEVICE_NOT_RESPONDING),
    ("no response", ERROR_KIND_DEVICE_NOT_RESPONDING),
    ("did not respond", ERROR_KIND_DEVICE_NOT_RESPONDING),
    # --- Generic command failure (must stay near the end) ---
    ("failed to set", ERROR_KIND_COMMAND_REJECTED),
    ("failed to turn", ERROR_KIND_COMMAND_REJECTED),
    ("failed to start", ERROR_KIND_COMMAND_REJECTED),
    ("failed to stop", ERROR_KIND_COMMAND_REJECTED),
    ("failed to send", ERROR_KIND_COMMAND_REJECTED),
    ("failed to refresh", ERROR_KIND_COMMAND_REJECTED),
    ("could not set", ERROR_KIND_COMMAND_REJECTED),
    ("missing parameter", ERROR_KIND_COMMAND_REJECTED),
    ("is unknown", ERROR_KIND_COMMAND_REJECTED),
    ("disabled", ERROR_KIND_COMMAND_REJECTED),
    ("unknown ", ERROR_KIND_COMMAND_REJECTED),
    ("rejected", ERROR_KIND_COMMAND_REJECTED),
    ("not accepted", ERROR_KIND_COMMAND_REJECTED),
    # Bare "failed" last: vendor messages almost always end this way and none
    # of the rules above are more specific than a generic command failure.
    ("failed", ERROR_KIND_COMMAND_REJECTED),
)


def _translation_key_kind(err: BaseException) -> str | None:
    """Match HA's structured translation_key before falling back to text."""
    domain = getattr(err, "translation_domain", None)
    key = getattr(err, "translation_key", None)
    if not key:
        return None
    if domain is not None:
        kind = _TRANSLATION_KEY_KINDS.get((str(domain), str(key)))
        if kind is not None:
            return kind
    # Domain unknown/absent: accept a unique match on the key alone.
    matches = {
        kind for (_dom, key_name), kind in _TRANSLATION_KEY_KINDS.items()
        if key_name == str(key)
    }
    return matches.pop() if len(matches) == 1 else None


def _message_kind(message: str) -> str | None:
    text = message.lower()
    for pattern, kind in _MESSAGE_KINDS:
        if pattern in text:
            return kind
    return None


def classify_error(err: BaseException) -> str:
    """Map a vendor exception to a stable error kind for backend localization.

    Walks the whole __cause__/__context__ chain in two passes so that a
    structured translation_key found deep in the chain wins over a generic
    English message raised by a wrapper. Vendors commonly do:

        except SomeStructuredError as err:
            raise RuntimeError("Failed to set something") from err
    """
    if _is_auth_failed_error(err):
        return ERROR_KIND_AUTH_EXPIRED
    chain = _exception_chain(err)
    # Pass 1: structured translation_key anywhere in the chain (most reliable).
    for current in chain:
        kind = _translation_key_kind(current)
        if kind is not None:
            return kind
    # Pass 2: message text, innermost cause first.
    for current in reversed(chain):
        kind = _message_kind(str(current))
        if kind is not None:
            return kind
    return ERROR_KIND_COMMAND_REJECTED


def _exception_chain(err: BaseException) -> list[BaseException]:
    """Return the exception plus its causes/contexts, cycle-safe."""
    chain: list[BaseException] = []
    seen: set[int] = set()
    current: BaseException | None = err
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        chain.append(current)
        current = current.__cause__ or current.__context__
    return chain


async def _async_call_service(
    hass: HomeAssistant, state: State, domain: str, service: str, data: dict[str, Any],
) -> None:
    try:
        await hass.services.async_call(
            domain, service, {"entity_id": state.entity_id, **data},
            blocking=True, context=Context(),
        )
    except Exception as err:  # pylint: disable=broad-except
        if _is_auth_failed_error(err):
            label = _integration_label(hass, state.entity_id)
            raise YBToolError(
                _reauth_error_message(state.name, label),
                RESULT_UNAVAILABLE,
                ERROR_KIND_AUTH_EXPIRED,
            ) from err
        # Give a freshly scheduled entry.async_start_reauth(hass) task one loop
        # turn to register its flow before checking active reauth state.
        await asyncio.sleep(0)
        label = _reauth_integration_label(hass, state.entity_id)
        if label is not None:
            raise YBToolError(
                _reauth_error_message(state.name, label),
                RESULT_UNAVAILABLE,
                ERROR_KIND_AUTH_EXPIRED,
            ) from err
        # No auth problem: classify the vendor error so the backend can render
        # localized text. The Chinese message stays as a fallback for old apps.
        kind = classify_error(err)
        _LOGGER.warning(
            "Vendor action failed: entity=%s action=%s.%s kind=%s error=%s",
            state.entity_id, domain, service, kind, err,
        )
        raise YBToolError(
            _vendor_error_message(state.name, kind),
            RESULT_INTERNAL_ERROR,
            kind,
        ) from err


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
    await _async_call_service(hass, state, domain, service, data)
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


# Integrations that never raise on a failed control, so an unchanged state is
# the only failure signal we get. Infrared-only integrations are excluded: they
# have no state feedback at all, so "unchanged" means nothing there.
SILENT_FAILURE_INTEGRATIONS = frozenset({
    "midea_ac_lan",   # HACS Midea: 0 raises on control failure
    "haier",          # banto6/haier: control layer barely raises
    "xiaomi_home",    # Xiaomi: every domain except climate has 0 raises
    "opple",          # Opple: 0 raises
})
# IR blasters never report state; never treat "unchanged" as a failure.
NO_STATE_FEEDBACK_INTEGRATIONS = frozenset({
    "hisense_aehw4a1",
    "gree_infrared",
})


def _is_silent_failure_integration(hass: HomeAssistant, entity_id: str) -> bool:
    return _integration_label(hass, entity_id) in SILENT_FAILURE_INTEGRATIONS


async def _execute_and_confirm(
    hass: HomeAssistant, state: State, domain: str, service: str, data: dict[str, Any],
    expected: str | Callable[[State], bool],
) -> dict[str, Any]:
    await _async_call_service(hass, state, domain, service, data)
    confirmed = await _wait_for_state(hass, state.entity_id, expected)
    result = _describe(hass, hass.states.get(state.entity_id) or state)
    result["confirmed"] = confirmed
    result["action_status"] = "success" if confirmed else "unconfirmed"
    if not confirmed and _is_silent_failure_integration(hass, state.entity_id):
        # The vendor reported success but the state never moved. This is the
        # only failure signal for integrations that never raise, so surface it
        # instead of telling the user everything worked.
        raise YBToolError(
            _vendor_error_message(state.name, ERROR_KIND_DEVICE_NOT_RESPONDING),
            RESULT_INTERNAL_ERROR,
            ERROR_KIND_DEVICE_NOT_RESPONDING,
        )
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
