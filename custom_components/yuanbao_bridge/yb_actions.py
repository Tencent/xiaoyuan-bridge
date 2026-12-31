"""HA action catalog used by connectors.

Each exposed entity advertises the actions it can actually perform. Callers
pass one ``domain.service`` plus the parameters of that action. Ranges and
enums come from the entity, not from a device model.
"""
from __future__ import annotations

import json
import math
from typing import Any, Callable, Optional

from . import strings as txt
from .result_codes import RESULT_FORBIDDEN, RESULT_INVALID_PARAMS

ActionExpectation = Optional[Callable[[Any], bool]]


class ActionRejected(Exception):
    """The requested action is not valid for this entity."""

    def __init__(self, message: str, code: int = RESULT_INVALID_PARAMS) -> None:
        super().__init__(message)
        self.code = code


_ORDER = (
    "switch.turn_on", "switch.turn_off",
    "light.turn_on", "light.turn_off",
    "climate.turn_on", "climate.turn_off", "climate.set_temperature",
    "climate.set_hvac_mode", "climate.set_fan_mode", "climate.set_swing_mode",
    "climate.set_humidity",
    "cover.open_cover", "cover.close_cover", "cover.stop_cover", "cover.set_cover_position",
    "fan.turn_on", "fan.turn_off", "fan.set_percentage", "fan.set_preset_mode",
    "fan.oscillate", "fan.set_direction",
    "humidifier.turn_on", "humidifier.turn_off", "humidifier.set_humidity", "humidifier.set_mode",
    "media_player.volume_set", "media_player.volume_mute",
    "media_player.volume_up", "media_player.volume_down",
    "media_player.media_play", "media_player.media_pause", "media_player.media_stop",
    "media_player.media_previous_track", "media_player.media_next_track",
    "media_player.select_sound_mode",
    "number.set_value", "button.press", "notify.send_message",
)
# These complete when HA accepts the call. They have no stable target state.
_ACCEPTED_ONLY = {
    "button.press", "notify.send_message",
    "media_player.media_previous_track", "media_player.media_next_track",
}
_SERVICES = {
    "switch.turn_on": ("switch", "turn_on"),
    "switch.turn_off": ("switch", "turn_off"),
    "light.turn_on": ("light", "turn_on"),
    "light.turn_off": ("light", "turn_off"),
    "climate.turn_on": ("climate", "turn_on"),
    "climate.turn_off": ("climate", "turn_off"),
    "climate.set_temperature": ("climate", "set_temperature"),
    "climate.set_hvac_mode": ("climate", "set_hvac_mode"),
    "climate.set_fan_mode": ("climate", "set_fan_mode"),
    "climate.set_swing_mode": ("climate", "set_swing_mode"),
    "climate.set_humidity": ("climate", "set_humidity"),
    "cover.open_cover": ("cover", "open_cover"),
    "cover.close_cover": ("cover", "close_cover"),
    "cover.stop_cover": ("cover", "stop_cover"),
    "cover.set_cover_position": ("cover", "set_cover_position"),
    "fan.turn_on": ("fan", "turn_on"),
    "fan.turn_off": ("fan", "turn_off"),
    "fan.set_percentage": ("fan", "set_percentage"),
    "fan.set_preset_mode": ("fan", "set_preset_mode"),
    "fan.oscillate": ("fan", "oscillate"),
    "fan.set_direction": ("fan", "set_direction"),
    "humidifier.turn_on": ("humidifier", "turn_on"),
    "humidifier.turn_off": ("humidifier", "turn_off"),
    "humidifier.set_humidity": ("humidifier", "set_humidity"),
    "humidifier.set_mode": ("humidifier", "set_mode"),
    "media_player.volume_set": ("media_player", "volume_set"),
    "media_player.volume_mute": ("media_player", "volume_mute"),
    "media_player.volume_up": ("media_player", "volume_up"),
    "media_player.volume_down": ("media_player", "volume_down"),
    "media_player.media_play": ("media_player", "media_play"),
    "media_player.media_pause": ("media_player", "media_pause"),
    "media_player.media_stop": ("media_player", "media_stop"),
    "media_player.media_previous_track": ("media_player", "media_previous_track"),
    "media_player.media_next_track": ("media_player", "media_next_track"),
    "media_player.select_sound_mode": ("media_player", "select_sound_mode"),
    "number.set_value": ("number", "set_value"),
    "button.press": ("button", "press"),
    "notify.send_message": ("notify", "send_message"),
}


class PreparedAction:
    """One validated service call."""

    def __init__(
        self, domain: str, service: str, data: dict[str, Any],
        skipped: bool, expected: ActionExpectation,
    ) -> None:
        self.domain = domain
        self.service = service
        self.data = data
        self.skipped = skipped
        self.expected = expected


def action_catalog(state: Any) -> list[dict[str, Any]]:
    """Return the actions this entity can perform right now."""
    schemas = _schemas(state)
    return [{"action": name, "params": schemas[name]} for name in _ORDER if name in schemas]


def prepare_action(state: Any, action: Any, params: Any) -> PreparedAction:
    """Validate one action against the entity's current catalog."""
    if not isinstance(action, str) or not action:
        raise ActionRejected(txt.APP_ACTION_REQUIRED)
    if action not in _SERVICES:
        raise ActionRejected(txt.APP_ACTION_UNSUPPORTED.format(action=action), RESULT_FORBIDDEN)
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise ActionRejected(txt.APP_PARAMS_NOT_OBJECT)
    schemas = _schemas(state)
    schema = schemas.get(action)
    if schema is None:
        raise ActionRejected(txt.APP_ACTION_NOT_SUPPORTED.format(name=state.name, action=action), RESULT_FORBIDDEN)
    data = _validate_params(action, params, schema)
    if action in _ACCEPTED_ONLY:
        return PreparedAction(*_SERVICES[action], data, False, None)
    skipped = _already(state, action, data)
    before_volume = _as_float(state.attributes.get("volume_level"))
    expected = None if skipped else (
        lambda current, _action=action, _data=dict(data), _before=before_volume:
        _reached(_before, current, _action, _data)
    )
    return PreparedAction(*_SERVICES[action], data, skipped, expected)


def _schemas(state: Any) -> dict[str, dict[str, Any]]:
    domain = state.domain
    if domain == "switch":
        return {"switch.turn_on": {}, "switch.turn_off": {}}
    if domain == "light":
        return _light_schemas(state)
    if domain == "climate":
        return _climate_schemas(state)
    if domain == "cover":
        return _flag_schemas(state, _cover_feature(), {
            "OPEN": ("cover.open_cover", {}),
            "CLOSE": ("cover.close_cover", {}),
            "STOP": ("cover.stop_cover", {}),
            "SET_POSITION": ("cover.set_cover_position", {
                "position": {"type": "integer", "minimum": 0, "maximum": 100},
            }),
        })
    if domain == "fan":
        return _fan_schemas(state)
    if domain == "humidifier":
        return _humidifier_schemas(state)
    if domain == "media_player":
        return _media_schemas(state)
    if domain == "number":
        return _number_schema(state)
    if domain == "button":
        return {"button.press": {}}
    if domain == "notify":
        return {"notify.send_message": {"message": {
            "type": "string",
            "description": "YAML text, [text, silent], or [seconds]",
        }}}
    return {}


def _light_schemas(state: Any) -> dict[str, dict[str, Any]]:
    params: dict[str, Any] = {}
    modes = _string_set(state.attributes.get("supported_color_modes"))
    if "brightness" in modes:
        params["brightness"] = {"type": "integer", "minimum": 0, "maximum": 255}
    minimum = _as_float(state.attributes.get("min_color_temp_kelvin"))
    maximum = _as_float(state.attributes.get("max_color_temp_kelvin"))
    if "color_temp" in modes and minimum is not None and maximum is not None:
        params["color_temp_kelvin"] = {
            "type": "integer", "minimum": int(round(minimum)), "maximum": int(round(maximum)),
        }
    if "rgb" in modes:
        params["rgb_color"] = {
            "type": "array",
            "items": {"type": "integer", "minimum": 0, "maximum": 255},
            "minItems": 3, "maxItems": 3,
        }
    effects = _string_list(state.attributes.get("effect_list"))
    if effects:
        params["effect"] = {"type": "string", "enum": effects}
    return {"light.turn_on": params, "light.turn_off": {}}


def _climate_schemas(state: Any) -> dict[str, dict[str, Any]]:
    actions: dict[str, dict[str, Any]] = {}
    feature = _climate_feature()
    if _has_feature(state, feature.TURN_ON):
        actions["climate.turn_on"] = {}
    if _has_feature(state, feature.TURN_OFF):
        actions["climate.turn_off"] = {}
    modes = _string_list(state.attributes.get("hvac_modes"))
    if modes:
        actions["climate.set_hvac_mode"] = {"hvac_mode": {"type": "string", "enum": modes}}
    minimum = _as_float(state.attributes.get("min_temp"))
    maximum = _as_float(state.attributes.get("max_temp"))
    if minimum is not None and maximum is not None:
        step = _as_float(state.attributes.get("target_temp_step")) or 1.0
        actions["climate.set_temperature"] = {"temperature": {
            "type": "number", "minimum": minimum, "maximum": maximum, "step": step,
        }}
    fan_modes = _string_list(state.attributes.get("fan_modes"))
    if fan_modes:
        actions["climate.set_fan_mode"] = {"fan_mode": {"type": "string", "enum": fan_modes}}
    swing_modes = _string_list(state.attributes.get("swing_modes"))
    if swing_modes:
        actions["climate.set_swing_mode"] = {"swing_mode": {"type": "string", "enum": swing_modes}}
    low = _as_float(state.attributes.get("min_humidity"))
    high = _as_float(state.attributes.get("max_humidity"))
    if low is not None and high is not None:
        actions["climate.set_humidity"] = {"humidity": {
            "type": "number", "minimum": low, "maximum": high,
        }}
    return actions


def _fan_schemas(state: Any) -> dict[str, dict[str, Any]]:
    feature = _fan_feature()
    actions: dict[str, dict[str, Any]] = {}
    if _has_feature(state, feature.TURN_ON):
        actions["fan.turn_on"] = {}
    if _has_feature(state, feature.TURN_OFF):
        actions["fan.turn_off"] = {}
    if _has_feature(state, feature.SET_SPEED):
        actions["fan.set_percentage"] = {"percentage": {
            "type": "integer", "minimum": 0, "maximum": 100, "step": 1,
        }}
    presets = _string_list(state.attributes.get("preset_modes"))
    if _has_feature(state, feature.PRESET_MODE) and presets:
        actions["fan.set_preset_mode"] = {"preset_mode": {"type": "string", "enum": presets}}
    if _has_feature(state, feature.OSCILLATE):
        actions["fan.oscillate"] = {"oscillating": {"type": "boolean"}}
    if _has_feature(state, feature.DIRECTION):
        actions["fan.set_direction"] = {"direction": {
            "type": "string", "enum": ["forward", "reverse"],
        }}
    return actions


def _humidifier_schemas(state: Any) -> dict[str, dict[str, Any]]:
    actions: dict[str, dict[str, Any]] = {
        "humidifier.turn_on": {}, "humidifier.turn_off": {},
    }
    low = _as_float(state.attributes.get("min_humidity"))
    high = _as_float(state.attributes.get("max_humidity"))
    if low is not None and high is not None:
        actions["humidifier.set_humidity"] = {"humidity": {
            "type": "integer", "minimum": int(round(low)), "maximum": int(round(high)),
        }}
    modes = _string_list(state.attributes.get("available_modes"))
    if modes:
        actions["humidifier.set_mode"] = {"mode": {"type": "string", "enum": modes}}
    return actions


def _media_schemas(state: Any) -> dict[str, dict[str, Any]]:
    feature = _media_feature()
    actions: dict[str, dict[str, Any]] = {}
    if _has_feature(state, feature.VOLUME_SET):
        actions["media_player.volume_set"] = {"volume_level": {
            "type": "number", "minimum": 0, "maximum": 1, "step": 0.01,
        }}
    if _has_feature(state, feature.VOLUME_MUTE):
        actions["media_player.volume_mute"] = {"is_volume_muted": {"type": "boolean"}}
    if _has_feature(state, feature.VOLUME_STEP):
        actions["media_player.volume_up"] = {}
        actions["media_player.volume_down"] = {}
    if _has_feature(state, feature.PLAY):
        actions["media_player.media_play"] = {}
    if _has_feature(state, feature.PAUSE):
        actions["media_player.media_pause"] = {}
    if _has_feature(state, feature.STOP):
        actions["media_player.media_stop"] = {}
    if _has_feature(state, feature.PREVIOUS_TRACK):
        actions["media_player.media_previous_track"] = {}
    if _has_feature(state, feature.NEXT_TRACK):
        actions["media_player.media_next_track"] = {}
    sound_modes = _string_list(state.attributes.get("sound_mode_list"))
    if _has_feature(state, feature.SELECT_SOUND_MODE) and sound_modes:
        actions["media_player.select_sound_mode"] = {"sound_mode": {
            "type": "string", "enum": sound_modes,
        }}
    return actions


def _number_schema(state: Any) -> dict[str, dict[str, Any]]:
    minimum = _as_float(state.attributes.get("min"))
    maximum = _as_float(state.attributes.get("max"))
    step = _as_float(state.attributes.get("step"))
    if minimum is None or maximum is None or step is None or step <= 0:
        return {}
    return {"number.set_value": {"value": {
        "type": "number", "minimum": minimum, "maximum": maximum, "step": step,
    }}}


def _flag_schemas(
    state: Any, feature: Any, mapping: dict[str, tuple[str, dict[str, Any]]],
) -> dict[str, dict[str, Any]]:
    actions = {}
    for flag_name, (action, params) in mapping.items():
        if _has_feature(state, getattr(feature, flag_name)):
            actions[action] = params
    return actions


def _validate_params(action: str, params: dict[str, Any], schema: dict[str, Any]) -> dict[str, Any]:
    unknown = set(params) - set(schema)
    if unknown:
        raise ActionRejected(txt.APP_UNSUPPORTED_ARGUMENTS)
    if action == "light.turn_on":
        if len(params) > 1:
            raise ActionRejected(txt.APP_ONLY_ONE_PARAM)
        if not params:
            return {}
        key = next(iter(params))
        return {key: _validate_value(key, params[key], schema[key])}
    if not schema:
        return {}
    if set(params) != set(schema):
        missing = ", ".join(sorted(set(schema) - set(params)))
        raise ActionRejected(txt.APP_MISSING_PARAM.format(param=missing))
    key = next(iter(params))
    return {key: _validate_value(key, params[key], schema[key])}


def _validate_value(key: str, value: Any, schema: dict[str, Any]) -> Any:
    kind = schema["type"]
    if kind == "integer":
        # JSON may decode a whole number as float.
        if isinstance(value, float) and value.is_integer():
            value = int(value)
        if isinstance(value, bool) or not isinstance(value, int):
            raise ActionRejected(txt.APP_PARAM_MUST_BE_INT.format(key=key))
        _check_bounds(key, value, schema)
        return value
    if kind == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ActionRejected(txt.APP_PARAM_MUST_BE_NUMBER.format(key=key))
        number = float(value)
        if not math.isfinite(number):
            raise ActionRejected(txt.APP_PARAM_MUST_BE_NUMBER.format(key=key))
        _check_bounds(key, number, schema)
        return number
    if kind == "boolean":
        if not isinstance(value, bool):
            raise ActionRejected(txt.APP_PARAM_MUST_BE_BOOL.format(key=key))
        return value
    if kind == "string":
        if not isinstance(value, str) or not value:
            raise ActionRejected(txt.APP_PARAM_MUST_BE_STRING.format(key=key))
        options = schema.get("enum")
        if options is not None and value not in options:
            raise ActionRejected(txt.APP_PARAM_BAD_ENUM.format(key=key, value=value, options=", ".join(options)))
        if key == "message":
            _validate_notify_message(value)
        return value
    if kind == "array":
        return _validate_rgb(value)
    raise ActionRejected(txt.APP_PARAM_UNCHECKABLE.format(key=key))


def _check_bounds(key: str, value: float, schema: dict[str, Any]) -> None:
    minimum = schema.get("minimum")
    maximum = schema.get("maximum")
    if minimum is not None and maximum is not None and not minimum <= value <= maximum:
        raise ActionRejected(txt.APP_PARAM_OUT_OF_BOUNDS.format(key=key, min=minimum, max=maximum))
    step = schema.get("step")
    if step:
        if abs((value - (minimum or 0)) / step - round((value - (minimum or 0)) / step)) > 1e-6:
            raise ActionRejected(txt.APP_PARAM_BAD_STEP.format(key=key, step=step))


def _validate_rgb(value: Any) -> list[int]:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise ActionRejected(txt.APP_RGB_INVALID)
    colors = []
    for item in value:
        if isinstance(item, bool) or not isinstance(item, int) or not 0 <= item <= 255:
            raise ActionRejected(txt.APP_RGB_INVALID)
        colors.append(item)
    return colors


def _validate_notify_message(message: str) -> None:
    text = message.strip()
    if text.startswith("["):
        try:
            value = json.loads(text)
        except json.JSONDecodeError as err:
            raise ActionRejected(txt.APP_NOTIFY_MESSAGE_INVALID) from err
        if _is_seek(value) or _is_command(value):
            return
        raise ActionRejected(txt.APP_NOTIFY_MESSAGE_INVALID)
    if len(text) >= 2 and text[0] == text[-1] and text[0] in {'"', "'"}:
        inner = text[1:-1]
        if inner and text[0] not in inner and "\n" not in inner:
            return
        raise ActionRejected(txt.APP_NOTIFY_MESSAGE_INVALID)
    if any(char in text for char in ":[]{}") or "\n" in text:
        raise ActionRejected(txt.APP_NOTIFY_MESSAGE_INVALID)


def _is_seek(value: Any) -> bool:
    return (
        isinstance(value, list) and len(value) == 1
        and isinstance(value[0], int) and not isinstance(value[0], bool)
    )


def _is_command(value: Any) -> bool:
    return (
        isinstance(value, list) and len(value) == 2
        and isinstance(value[0], str) and bool(value[0])
        and isinstance(value[1], bool)
    )


def _already(state: Any, action: str, data: dict[str, Any]) -> bool:
    if action == "media_player.volume_up":
        volume = _as_float(state.attributes.get("volume_level"))
        return volume is not None and volume >= 0.995
    if action == "media_player.volume_down":
        volume = _as_float(state.attributes.get("volume_level"))
        return volume is not None and volume <= 0.005
    return _target_met(state, action, data)


def _reached(before_volume: float | None, current: Any, action: str, data: dict[str, Any]) -> bool:
    volume = _as_float(current.attributes.get("volume_level"))
    if action == "media_player.volume_up":
        return before_volume is not None and volume is not None and volume >= min(1.0, before_volume + 0.005)
    if action == "media_player.volume_down":
        return before_volume is not None and volume is not None and volume <= max(0.0, before_volume - 0.005)
    return _target_met(current, action, data)


_TURN_ON_ACTIONS = {"switch.turn_on", "fan.turn_on", "humidifier.turn_on"}
_TURN_OFF_ACTIONS = {"switch.turn_off", "fan.turn_off", "humidifier.turn_off", "light.turn_off"}


def _target_met(state: Any, action: str, data: dict[str, Any]) -> bool:
    if action in _TURN_ON_ACTIONS:
        return state.state == "on"
    if action in _TURN_OFF_ACTIONS:
        return state.state == "off"
    if action == "light.turn_on":
        return _light_met(state, data)
    domain = action.partition(".")[0]
    checker = _DOMAIN_TARGET_MET.get(domain)
    return checker(state, action, data) if checker is not None else False


def _climate_met(state: Any, action: str, data: dict[str, Any]) -> bool:
    if action == "climate.turn_on":
        return state.state not in {"off", "unavailable", "unknown"}
    if action == "climate.turn_off":
        return state.state == "off" or state.attributes.get("hvac_mode") == "off"
    if action == "climate.set_temperature":
        step = _as_float(state.attributes.get("target_temp_step")) or 1.0
        return _close(state, ("temperature",), data["temperature"], max(0.05, step / 2))
    if action == "climate.set_hvac_mode":
        mode = data["hvac_mode"]
        return state.state == mode or state.attributes.get("hvac_mode") == mode
    if action == "climate.set_fan_mode":
        return state.attributes.get("fan_mode") == data["fan_mode"]
    if action == "climate.set_swing_mode":
        return state.attributes.get("swing_mode") == data["swing_mode"]
    if action == "climate.set_humidity":
        return _close(state, ("humidity", "target_humidity"), data["humidity"], 0.5)
    return False


def _cover_met(state: Any, action: str, data: dict[str, Any]) -> bool:
    if action == "cover.open_cover":
        position = _as_float(state.attributes.get("current_cover_position"))
        return (
            state.state in {"open", "opening"}
            or state.attributes.get("is_opening") is True
            or position == 100
        )
    if action == "cover.close_cover":
        position = _as_float(state.attributes.get("current_cover_position"))
        return (
            state.state in {"closed", "closing"}
            or state.attributes.get("is_closing") is True
            or state.attributes.get("is_closed") is True
            or position == 0
        )
    if action == "cover.stop_cover":
        return (
            state.state not in {"opening", "closing"}
            and state.attributes.get("is_opening") is not True
            and state.attributes.get("is_closing") is not True
        )
    if action == "cover.set_cover_position":
        return _close(state, ("current_cover_position",), data["position"], 1)
    return False


def _fan_met(state: Any, action: str, data: dict[str, Any]) -> bool:
    if action == "fan.set_percentage":
        if data["percentage"] == 0:
            return state.state == "off"
        return state.state == "on" and _close(state, ("percentage",), data["percentage"], 1)
    if action == "fan.set_preset_mode":
        return state.attributes.get("preset_mode") == data["preset_mode"]
    if action == "fan.set_direction":
        return state.attributes.get("current_direction") == data["direction"]
    if action == "fan.oscillate":
        return state.attributes.get("oscillating") is data["oscillating"]
    return False


def _humidifier_met(state: Any, action: str, data: dict[str, Any]) -> bool:
    if action == "humidifier.set_humidity":
        return _close(state, ("humidity",), data["humidity"], 0.5)
    if action == "humidifier.set_mode":
        return state.attributes.get("mode") == data["mode"]
    return False


def _media_player_met(state: Any, action: str, data: dict[str, Any]) -> bool:
    if action == "media_player.volume_set":
        return _close(state, ("volume_level",), data["volume_level"], 0.02)
    if action == "media_player.volume_mute":
        return state.attributes.get("is_volume_muted") is data["is_volume_muted"]
    if action == "media_player.media_play":
        return state.state == "playing"
    if action == "media_player.media_pause":
        return state.state in {"paused", "idle", "off"}
    if action == "media_player.media_stop":
        return state.state in {"idle", "off", "standby"}
    if action == "media_player.select_sound_mode":
        return state.attributes.get("sound_mode") == data["sound_mode"]
    return False


def _number_met(state: Any, action: str, data: dict[str, Any]) -> bool:
    if action != "number.set_value":
        return False
    step = _as_float(state.attributes.get("step")) or 1.0
    current = _as_float(state.state)
    return current is not None and abs(current - data["value"]) <= max(1e-6, step / 2)


_DOMAIN_TARGET_MET: dict[str, Callable[[Any, str, dict[str, Any]], bool]] = {
    "climate": _climate_met,
    "cover": _cover_met,
    "fan": _fan_met,
    "humidifier": _humidifier_met,
    "media_player": _media_player_met,
    "number": _number_met,
}


def _light_met(state: Any, data: dict[str, Any]) -> bool:
    if "brightness" in data:
        current = _as_float(state.attributes.get("brightness"))
        if current is None or abs(current - data["brightness"]) > 1:
            return False
        return data["brightness"] == 0 or state.state == "on"
    if "color_temp_kelvin" in data:
        return state.state == "on" and _close(state, ("color_temp_kelvin",), data["color_temp_kelvin"], 1)
    if "rgb_color" in data:
        return state.state == "on" and _rgb(state) == data["rgb_color"]
    if "effect" in data:
        return state.state == "on" and state.attributes.get("effect") == data["effect"]
    return state.state == "on"


def _close(state: Any, keys: tuple[str, ...], target: float, tolerance: float) -> bool:
    for key in keys:
        current = _as_float(state.attributes.get(key))
        if current is not None and abs(current - target) <= tolerance:
            return True
    return False


def _rgb(state: Any) -> list[int] | None:
    value = state.attributes.get("rgb_color")
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        return None
    colors = []
    for item in value:
        number = _as_float(item)
        if number is None or not float(number).is_integer():
            return None
        colors.append(int(number))
    return colors


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, (list, tuple)):
        return []
    return [item for item in value if isinstance(item, str) and item]


def _string_set(value: Any) -> set[str]:
    return set(_string_list(value))


def _as_float(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _features(state: Any) -> int:
    value = state.attributes.get("supported_features")
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return int(value)


def _has_feature(state: Any, flag: Any) -> bool:
    return bool(_features(state) & int(flag))


def _climate_feature() -> Any:
    from homeassistant.components.climate import ClimateEntityFeature
    return ClimateEntityFeature


def _cover_feature() -> Any:
    from homeassistant.components.cover import CoverEntityFeature
    return CoverEntityFeature


def _fan_feature() -> Any:
    from homeassistant.components.fan import FanEntityFeature
    return FanEntityFeature


def _media_feature() -> Any:
    from homeassistant.components.media_player import MediaPlayerEntityFeature
    return MediaPlayerEntityFeature
