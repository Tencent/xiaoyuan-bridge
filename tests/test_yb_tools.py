"""Unit tests for the real yb_* tools with lightweight HA test doubles."""
from __future__ import annotations

import asyncio
import enum
import hashlib
import sys
import types
import unittest
from datetime import datetime
from typing import Any


def _install_ha_stubs() -> None:
    homeassistant = types.ModuleType("homeassistant")
    components = types.ModuleType("homeassistant.components")
    ha_component = types.ModuleType("homeassistant.components.homeassistant")
    exposed = types.ModuleType("homeassistant.components.homeassistant.exposed_entities")
    exposed.async_should_expose = lambda hass, _assistant, entity_id: entity_id in hass.exposed
    core = types.ModuleType("homeassistant.core")

    class Context:
        pass

    core.Context = Context
    core.HomeAssistant = Any
    core.State = Any
    helpers = types.ModuleType("homeassistant.helpers")
    instance_id = types.ModuleType("homeassistant.helpers.instance_id")

    async def async_get_installation_id(hass):
        return hass.installation_id

    instance_id.async_get = async_get_installation_id
    helpers.instance_id = instance_id

    class EmptyRegistry:
        def async_get(self, _entity_id: str) -> None:
            return None

    for name in ("area_registry", "device_registry", "entity_registry"):
        module = types.ModuleType(f"homeassistant.helpers.{name}")
        module.async_get = lambda _hass: EmptyRegistry()
        setattr(helpers, name, module)
        sys.modules[module.__name__] = module
    sys.modules.update({
        "homeassistant": homeassistant,
        "homeassistant.components": components,
        "homeassistant.components.homeassistant": ha_component,
        "homeassistant.components.homeassistant.exposed_entities": exposed,
        "homeassistant.core": core,
        "homeassistant.helpers": helpers,
        "homeassistant.helpers.instance_id": instance_id,
    })
    _install_feature_stubs()


def _install_feature_stubs() -> None:
    specs = {
        "homeassistant.components.climate": ("ClimateEntityFeature", {
            "TARGET_TEMPERATURE": 1, "TARGET_TEMPERATURE_RANGE": 2, "TARGET_HUMIDITY": 4,
            "FAN_MODE": 8, "PRESET_MODE": 16, "SWING_MODE": 32, "TURN_OFF": 128,
            "TURN_ON": 256, "SWING_HORIZONTAL_MODE": 512,
        }),
        "homeassistant.components.cover": ("CoverEntityFeature", {
            "OPEN": 1, "CLOSE": 2, "SET_POSITION": 4, "STOP": 8, "OPEN_TILT": 16,
            "CLOSE_TILT": 32, "STOP_TILT": 64, "SET_TILT_POSITION": 128, "SPEED": 256,
        }),
        "homeassistant.components.fan": ("FanEntityFeature", {
            "SET_SPEED": 1, "OSCILLATE": 2, "DIRECTION": 4, "PRESET_MODE": 8,
            "TURN_OFF": 16, "TURN_ON": 32,
        }),
        "homeassistant.components.media_player": ("MediaPlayerEntityFeature", {
            "PAUSE": 1, "SEEK": 2, "VOLUME_SET": 4, "VOLUME_MUTE": 8,
            "PREVIOUS_TRACK": 16, "NEXT_TRACK": 32, "TURN_ON": 128, "TURN_OFF": 256,
            "PLAY_MEDIA": 512, "VOLUME_STEP": 1024, "SELECT_SOURCE": 2048, "STOP": 4096,
            "CLEAR_PLAYLIST": 8192, "PLAY": 16384, "SHUFFLE_SET": 32768,
            "SELECT_SOUND_MODE": 65536, "BROWSE_MEDIA": 131072, "REPEAT_SET": 262144,
            "GROUPING": 524288,
        }),
    }
    for module_name, (class_name, members) in specs.items():
        feature = enum.IntFlag(class_name, members)
        module = types.ModuleType(module_name)
        setattr(module, class_name, feature)
        sys.modules[module_name] = module


_install_ha_stubs()
from custom_components.yuanbao_bridge import yb_tools  # noqa: E402
from custom_components.yuanbao_bridge.identity import async_get_ha_identity  # noqa: E402


class FakeState:
    def __init__(self, entity_id: str, state: str, attributes: dict[str, Any] | None = None) -> None:
        self.entity_id = entity_id
        self.state = state
        self.attributes = dict(attributes or {})
        self.name = entity_id
        self.last_changed = datetime.now().astimezone()

    @property
    def domain(self) -> str:
        return self.entity_id.split(".", 1)[0]


class FakeStates:
    def __init__(self) -> None:
        self.items: dict[str, FakeState] = {}

    def async_all(self) -> list[FakeState]:
        return list(self.items.values())

    def get(self, entity_id: str) -> FakeState | None:
        return self.items.get(entity_id)


class FakeServices:
    def __init__(self, hass: FakeHass) -> None:
        self.hass = hass
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.confirm = True
        self.delay = 0.0

    async def async_call(self, domain: str, service: str, data: dict[str, Any], **_kwargs: Any) -> None:
        self.calls.append((domain, service, data))
        if self.delay:
            await asyncio.sleep(self.delay)
        if not self.confirm:
            return
        state = self.hass.states.get(data["entity_id"])
        if state is not None:
            self._apply(state, domain, service, data)

    def _apply(self, state: FakeState, domain: str, service: str, data: dict[str, Any]) -> None:
        if domain in {"switch", "light", "fan", "humidifier"} and service in {"turn_on", "turn_off"}:
            self._apply_power_toggle(state, domain, service, data)
            return
        handlers = {
            "climate": self._apply_climate,
            "cover": self._apply_cover,
            "fan": self._apply_fan,
            "humidifier": self._apply_humidifier,
            "media_player": self._apply_media_player,
            "number": self._apply_number,
        }
        handler = handlers.get(domain)
        if handler is not None:
            handler(state, service, data)

    @staticmethod
    def _apply_power_toggle(
        state: FakeState, domain: str, service: str, data: dict[str, Any],
    ) -> None:
        state.state = "on" if service == "turn_on" else "off"
        if domain == "light" and "brightness_pct" in data:
            state.attributes["brightness"] = round(data["brightness_pct"] / 100 * 255)
        if domain == "light" and "brightness" in data:
            state.attributes["brightness"] = data["brightness"]
            if data["brightness"] > 0:
                state.state = "on"
        for key in ("color_temp_kelvin", "rgb_color", "effect"):
            if key in data:
                state.attributes[key] = data[key]
                state.state = "on"

    @staticmethod
    def _apply_climate(state: FakeState, service: str, data: dict[str, Any]) -> None:
        if service == "set_temperature":
            state.attributes["temperature"] = data["temperature"]
        elif service == "set_hvac_mode":
            state.state = data["hvac_mode"]
            state.attributes["hvac_mode"] = data["hvac_mode"]
        elif service == "turn_on":
            if state.state == "off":
                state.state = "cool"
        elif service == "turn_off":
            state.state = "off"
            state.attributes["hvac_mode"] = "off"
        elif service == "set_fan_mode":
            state.attributes["fan_mode"] = data["fan_mode"]
        elif service == "set_swing_mode":
            state.attributes["swing_mode"] = data["swing_mode"]
        elif service == "set_humidity":
            state.attributes["target_humidity"] = data["humidity"]

    @staticmethod
    def _apply_cover(state: FakeState, service: str, data: dict[str, Any]) -> None:
        if service == "open_cover":
            state.state = "open"
            state.attributes["current_cover_position"] = 100
        elif service == "close_cover":
            state.state = "closed"
            state.attributes["current_cover_position"] = 0
        elif service == "stop_cover":
            state.state = "open"
            state.attributes["is_opening"] = False
            state.attributes["is_closing"] = False
        elif service == "set_cover_position":
            state.attributes["current_cover_position"] = data["position"]
            state.state = "open" if data["position"] else "closed"

    @staticmethod
    def _apply_fan(state: FakeState, service: str, data: dict[str, Any]) -> None:
        if service == "set_percentage":
            state.attributes["percentage"] = data["percentage"]
            state.state = "off" if data["percentage"] == 0 else "on"
        elif service == "set_preset_mode":
            state.attributes["preset_mode"] = data["preset_mode"]
        elif service == "oscillate":
            state.attributes["oscillating"] = data["oscillating"]
        elif service == "set_direction":
            state.attributes["current_direction"] = data["direction"]

    @staticmethod
    def _apply_humidifier(state: FakeState, service: str, data: dict[str, Any]) -> None:
        if service == "set_humidity":
            state.attributes["humidity"] = data["humidity"]
        elif service == "set_mode":
            state.attributes["mode"] = data["mode"]

    @staticmethod
    def _apply_media_player(state: FakeState, service: str, data: dict[str, Any]) -> None:
        if service == "volume_set":
            state.attributes["volume_level"] = data["volume_level"]
        elif service == "volume_mute":
            state.attributes["is_volume_muted"] = data["is_volume_muted"]
        elif service == "volume_up":
            state.attributes["volume_level"] = min(1, state.attributes.get("volume_level", 0) + 0.01)
        elif service == "volume_down":
            state.attributes["volume_level"] = max(0, state.attributes.get("volume_level", 0) - 0.01)
        elif service == "media_play":
            state.state = "playing"
        elif service == "media_pause":
            state.state = "paused"
        elif service == "select_sound_mode":
            state.attributes["sound_mode"] = data["sound_mode"]

    @staticmethod
    def _apply_number(state: FakeState, service: str, data: dict[str, Any]) -> None:
        if service == "set_value":
            state.state = str(data["value"])


class FakeHass:
    def __init__(self) -> None:
        self.states = FakeStates()
        self.services = FakeServices(self)
        self.exposed: set[str] = set()

    def add(self, state: FakeState, exposed: bool = True) -> FakeState:
        self.states.items[state.entity_id] = state
        if exposed:
            self.exposed.add(state.entity_id)
        return state


class HAIdentityTest(unittest.IsolatedAsyncioTestCase):
    async def test_identity_is_stable_and_does_not_expose_installation_id(self) -> None:
        hass = types.SimpleNamespace(
            installation_id="test-installation-uuid",
            config=types.SimpleNamespace(location_name="我的家"),
        )
        expected = hashlib.sha256(
            b"yb-ha:v1:test-installation-uuid"
        ).hexdigest()[:36]
        first = await async_get_ha_identity(hass)
        second = await async_get_ha_identity(hass)
        self.assertEqual(first, second)
        self.assertEqual(first, {"device_id": expected, "ha_name": "我的家"})
        self.assertEqual(len(first["device_id"]), 36)
        self.assertNotIn(hass.installation_id, first.values())

    async def test_identity_name_fallback_and_invalid_installation_id(self) -> None:
        hass = types.SimpleNamespace(
            installation_id="test-installation-uuid",
            config=types.SimpleNamespace(location_name=""),
        )
        identity = await async_get_ha_identity(hass)
        self.assertEqual(identity["ha_name"], "Home Assistant")
        hass.installation_id = ""
        with self.assertRaises(ValueError):
            await async_get_ha_identity(hass)


class YBToolsTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:  # pylint: disable=invalid-name
        self.hass = FakeHass()
        self.old_timeout = yb_tools.CONFIRM_TIMEOUT_SECONDS
        self.old_poll = yb_tools.CONFIRM_POLL_SECONDS
        self.old_action_timeout = yb_tools.ACTION_TIMEOUT_SECONDS
        yb_tools.CONFIRM_TIMEOUT_SECONDS = 0.02
        yb_tools.CONFIRM_POLL_SECONDS = 0.001

    async def asyncTearDown(self) -> None:  # pylint: disable=invalid-name
        yb_tools.CONFIRM_TIMEOUT_SECONDS = self.old_timeout
        yb_tools.CONFIRM_POLL_SECONDS = self.old_poll
        yb_tools.ACTION_TIMEOUT_SECONDS = self.old_action_timeout

    async def test_legacy_switch_contract_and_new_capabilities(self) -> None:
        self.hass.add(FakeState("switch.demo", "off"))
        self.hass.add(FakeState("climate.demo", "cool", {
            "min_temp": 16, "max_temp": 30, "target_temp_step": 1,
            "hvac_modes": ["cool", "heat"], "temperature": 24,
        }))
        result = await self._action("switch.demo", "switch.turn_on")
        self.assertTrue(result["confirmed"])
        self.assertEqual(result["action_status"], "success")
        self.assertEqual(self.hass.states.get("switch.demo").state, "on")

        devices = (await yb_tools.async_call_yb_tool(self.hass, "yb_list_devices", {}))["devices"]
        climate = next(device for device in devices if device["domain"] == "climate")
        self.assertFalse(climate["controllable"])
        self.assertTrue(climate["scene_controllable"])
        self.assertEqual(climate["capabilities"]["set_temperature"]["max"], 30)

    async def test_light_brightness_confirm_skip_and_unconfirmed(self) -> None:
        self.hass.add(FakeState("light.demo", "off", {
            "brightness": 0, "supported_color_modes": ["brightness"],
        }))
        result = await self._action("light.demo", "light.turn_on", {"brightness": 128})
        self.assertTrue(result["confirmed"])
        self.assertEqual(result["action_status"], "success")
        self.assertEqual(result["attributes"]["brightness_pct"], 50)

        repeated = await self._action("light.demo", "light.turn_on", {"brightness": 128})
        self.assertEqual(repeated["action_status"], "skipped")
        self.assertEqual(len(self.hass.services.calls), 1)

        self.hass.services.confirm = False
        unconfirmed = await self._action("light.demo", "light.turn_on", {"brightness": 153})
        self.assertFalse(unconfirmed["confirmed"])
        self.assertEqual(unconfirmed["action_status"], "unconfirmed")

    async def test_climate_temperature_and_mode(self) -> None:
        self.hass.add(FakeState("climate.demo", "cool", {
            "min_temp": 16, "max_temp": 30, "target_temp_step": 1,
            "hvac_modes": ["cool", "heat"], "temperature": 24,
        }))
        temperature = await self._action("climate.demo", "climate.set_temperature", {"temperature": 26})
        self.assertEqual(temperature["action_status"], "success")
        self.assertEqual(temperature["attributes"]["temperature"], 26)

        mode = await self._action("climate.demo", "climate.set_hvac_mode", {"hvac_mode": "heat"})
        self.assertEqual(mode["action_status"], "success")
        self.assertEqual(mode["state"], "heat")

        with self.assertRaises(yb_tools.YBToolError):
            await self._action("climate.demo", "climate.set_temperature", {"temperature": 31})
        with self.assertRaises(yb_tools.YBToolError):
            await self._action("climate.demo", "climate.set_hvac_mode", {"hvac_mode": "auto"})
        with self.assertRaises(yb_tools.YBToolError):
            await yb_tools.async_call_yb_tool(self.hass, "yb_call_action", {
                "entity_id": "climate.demo", "action": "climate.set_hvac_mode", "extra": True,
            })
        self.assertEqual(len(self.hass.services.calls), 2)

    async def test_action_deadline_returns_unknown_and_allows_late_success(self) -> None:
        self.hass.add(FakeState("switch.delayed", "off"))
        self.hass.services.delay = 0.05
        yb_tools.ACTION_TIMEOUT_SECONDS = 0.01
        result = await self._action("switch.delayed", "switch.turn_on")
        self.assertFalse(result["confirmed"])
        self.assertTrue(result["timeout"])
        self.assertEqual(len(self.hass.services.calls), 1)
        await asyncio.sleep(0.08)
        self.assertEqual(self.hass.states.get("switch.delayed").state, "on")
        self.assertEqual(len(self.hass.services.calls), 1)

    async def test_climate_repeated_temperature_and_mode_are_skipped(self) -> None:
        state = self.hass.add(FakeState("climate.demo", "cool", {
            "min_temp": 16, "max_temp": 30, "target_temp_step": 1,
            "hvac_modes": ["cool", "heat"], "temperature": 24,
        }))
        await self._action("climate.demo", "climate.set_temperature", {"temperature": 26})
        await self._action("climate.demo", "climate.set_hvac_mode", {"hvac_mode": "heat"})
        repeated_temperature = await self._action(
            "climate.demo", "climate.set_temperature", {"temperature": 26},
        )
        repeated_mode = await self._action(
            "climate.demo", "climate.set_hvac_mode", {"hvac_mode": "heat"},
        )
        self.assertEqual(repeated_temperature["action_status"], "skipped")
        self.assertEqual(repeated_mode["action_status"], "skipped")
        self.assertEqual(len(self.hass.services.calls), 2)
        self.assertEqual(state.attributes["temperature"], 26)
        self.assertEqual(state.state, "heat")

    async def test_climate_offline_is_rejected(self) -> None:
        attributes = {
            "min_temp": 16, "max_temp": 30, "hvac_modes": ["cool", "heat"],
        }
        self.hass.add(FakeState("climate.offline", "unavailable", attributes))
        self.hass.add(FakeState("climate.unknown", "unknown", attributes))
        with self.assertRaises(yb_tools.YBToolError):
            await self._action("climate.offline", "climate.set_temperature", {"temperature": 26})
        with self.assertRaises(yb_tools.YBToolError):
            await self._action("climate.unknown", "climate.set_hvac_mode", {"hvac_mode": "heat"})
        self.assertEqual(self.hass.services.calls, [])

    async def test_climate_deadline_allows_late_success_without_retry(self) -> None:
        state = self.hass.add(FakeState("climate.delayed", "cool", {
            "min_temp": 16, "max_temp": 30, "target_temp_step": 1,
            "hvac_modes": ["cool", "heat"], "temperature": 24,
        }))
        self.hass.services.delay = 0.05
        yb_tools.ACTION_TIMEOUT_SECONDS = 0.01
        result = await self._action("climate.delayed", "climate.set_temperature", {"temperature": 26})
        self.assertFalse(result["confirmed"])
        self.assertTrue(result["timeout"])
        self.assertEqual(result["action_status"], "timeout")
        await asyncio.sleep(0.08)
        self.assertEqual(state.attributes["temperature"], 26)
        self.assertEqual(len(self.hass.services.calls), 1)

    async def test_sensitive_cover_is_not_listed_or_executed_as_controllable(self) -> None:
        self.hass.add(FakeState("cover.garage", "closed", {"device_class": "garage"}))
        device = (await yb_tools.async_call_yb_tool(
            self.hass, "yb_list_devices", {},
        ))["devices"][0]
        self.assertTrue(device["sensitive"])
        self.assertFalse(device["controllable"])
        self.assertFalse(device["scene_controllable"])
        self.assertEqual(device["capabilities"], {})
        self.assertEqual(device["actions"], [])
        with self.assertRaises(yb_tools.YBToolError):
            await self._action("cover.garage", "cover.open_cover")
        self.assertEqual(self.hass.services.calls, [])

    async def test_door_device_class_outside_cover_is_not_sensitive(self) -> None:
        self.hass.add(FakeState("binary_sensor.door", "off", {"device_class": "door"}))
        device = (await yb_tools.async_call_yb_tool(
            self.hass, "yb_list_devices", {},
        ))["devices"][0]
        self.assertFalse(device["sensitive"])
        self.assertEqual(device["actions"], [])

    async def test_unavailable_and_unexposed_devices_are_rejected(self) -> None:
        self.hass.add(FakeState("light.offline", "unavailable", {"supported_color_modes": ["brightness"]}))
        self.hass.add(FakeState("climate.hidden", "cool", {
            "min_temp": 16, "max_temp": 30, "hvac_modes": ["cool"],
        }), exposed=False)
        with self.assertRaises(yb_tools.YBToolError):
            await self._action("light.offline", "light.turn_on", {"brightness": 128})
        with self.assertRaises(yb_tools.YBToolError):
            await self._action("climate.hidden", "climate.set_temperature", {"temperature": 26})
        self.assertEqual(self.hass.services.calls, [])

    async def _action(self, entity_id: str, action: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        arguments: dict[str, Any] = {"entity_id": entity_id, "action": action}
        if params is not None:
            arguments["params"] = params
        return await yb_tools.async_call_yb_tool(self.hass, "yb_call_action", arguments)

    def _actions_of(self, device: dict[str, Any]) -> dict[str, dict[str, Any]]:
        return {item["action"]: item["params"] for item in device["actions"]}

    async def test_light_actions_follow_entity_capabilities(self) -> None:
        self.hass.add(FakeState("light.color", "off", {
            "supported_color_modes": ["brightness", "color_temp", "rgb"],
            "min_color_temp_kelvin": 2700, "max_color_temp_kelvin": 6500,
            "effect_list": ["夜灯", "mode 2"],
        }))
        self.hass.add(FakeState("light.indicator", "off", {"supported_color_modes": ["onoff"]}))
        self.hass.add(FakeState("light.effect_only", "on", {
            "supported_color_modes": ["onoff"], "effect_list": ["低", "高"], "brightness": 10,
        }))
        devices = (await yb_tools.async_call_yb_tool(self.hass, "yb_list_devices", {}))["devices"]
        by_id = {device["entity_id"]: self._actions_of(device) for device in devices}
        self.assertEqual(by_id["light.color"]["light.turn_on"]["brightness"]["maximum"], 255)
        self.assertEqual(by_id["light.color"]["light.turn_on"]["color_temp_kelvin"]["minimum"], 2700)
        self.assertIn("rgb_color", by_id["light.color"]["light.turn_on"])
        self.assertEqual(by_id["light.indicator"]["light.turn_on"], {})
        self.assertNotIn("brightness", by_id["light.effect_only"]["light.turn_on"])
        self.assertEqual(by_id["light.effect_only"]["light.turn_on"]["effect"]["enum"], ["低", "高"])

        turned_on = await self._action("light.color", "light.turn_on")
        self.assertTrue(turned_on["confirmed"])
        self.assertTrue(turned_on["accepted"])
        color = await self._action("light.color", "light.turn_on", {"color_temp_kelvin": 4000})
        self.assertEqual(color["action_status"], "success")
        self.assertEqual(color["attributes"]["color_temp_kelvin"], 4000)
        rgb = await self._action("light.color", "light.turn_on", {"rgb_color": [255, 80, 0]})
        self.assertEqual(rgb["attributes"]["rgb_color"], [255, 80, 0])
        effect = await self._action("light.effect_only", "light.turn_on", {"effect": "低"})
        self.assertEqual(effect["action_status"], "success")
        self.hass.states.get("light.color").attributes["rgb_color"] = (1, 2, 3)
        described = await yb_tools.async_call_yb_tool(
            self.hass, "yb_get_state", {"entity_id": "light.color"},
        )
        self.assertEqual(described["attributes"]["rgb_color"], [1, 2, 3])
        with self.assertRaises(yb_tools.YBToolError):
            await self._action("light.indicator", "light.turn_on", {"brightness": 100})
        with self.assertRaises(yb_tools.YBToolError):
            await self._action("light.color", "light.turn_on", {"brightness": 10, "effect": "夜灯"})
        with self.assertRaises(yb_tools.YBToolError):
            await self._action("light.color", "light.turn_on", {"brightness": 256})
        with self.assertRaises(yb_tools.YBToolError):
            await self._action("light.effect_only", "light.turn_on", {"effect": "不存在"})

    async def test_climate_cover_fan_and_humidifier_actions(self) -> None:
        from homeassistant.components.climate import ClimateEntityFeature
        from homeassistant.components.cover import CoverEntityFeature
        from homeassistant.components.fan import FanEntityFeature

        self.hass.add(FakeState("climate.room", "off", {
            "supported_features": int(ClimateEntityFeature.TURN_ON | ClimateEntityFeature.TURN_OFF),
            "min_temp": 16, "max_temp": 30, "target_temp_step": 1,
            "hvac_modes": ["off", "cool", "heat"], "fan_modes": ["auto", "low"],
            "swing_modes": ["off", "vertical"], "min_humidity": 30, "max_humidity": 70,
            "temperature": 24,
        }))
        self.hass.add(FakeState("cover.curtain", "closed", {
            "supported_features": int(
                CoverEntityFeature.OPEN | CoverEntityFeature.CLOSE
                | CoverEntityFeature.STOP | CoverEntityFeature.SET_POSITION
            ),
            "current_cover_position": 0,
        }))
        self.hass.add(FakeState("cover.garage_door", "closed", {
            "device_class": "garage",
            "supported_features": int(CoverEntityFeature.OPEN),
        }))
        self.hass.add(FakeState("fan.living", "on", {
            "supported_features": int(
                FanEntityFeature.SET_SPEED | FanEntityFeature.OSCILLATE
                | FanEntityFeature.DIRECTION | FanEntityFeature.PRESET_MODE
                | FanEntityFeature.TURN_ON | FanEntityFeature.TURN_OFF
            ),
            "percentage": 40, "preset_modes": ["自然风", "睡眠"],
        }))
        self.hass.add(FakeState("humidifier.room", "off", {
            "min_humidity": 40, "max_humidity": 80, "available_modes": ["auto", "sleep"],
        }))
        devices = (await yb_tools.async_call_yb_tool(self.hass, "yb_list_devices", {}))["devices"]
        by_id = {device["entity_id"]: self._actions_of(device) for device in devices}
        self.assertIn("climate.set_fan_mode", by_id["climate.room"])
        self.assertIn("climate.set_swing_mode", by_id["climate.room"])
        self.assertIn("climate.set_humidity", by_id["climate.room"])
        self.assertEqual(by_id["cover.garage_door"], {})
        self.assertIn("cover.set_cover_position", by_id["cover.curtain"])
        self.assertIn("fan.set_percentage", by_id["fan.living"])
        self.assertIn("humidifier.set_mode", by_id["humidifier.room"])

        powered = await self._action("climate.room", "climate.turn_on")
        self.assertEqual(powered["state"], "cool")
        fan_mode = await self._action("climate.room", "climate.set_fan_mode", {"fan_mode": "low"})
        self.assertEqual(fan_mode["attributes"]["fan_mode"], "low")
        with self.assertRaises(yb_tools.YBToolError):
            await self._action("climate.room", "climate.set_fan_mode", {"fan_mode": "high"})
        position = await self._action("cover.curtain", "cover.set_cover_position", {"position": 40})
        self.assertTrue(position["confirmed"])
        self.assertEqual(position["attributes"]["current_cover_position"], 40)
        with self.assertRaises(yb_tools.YBToolError):
            await self._action("cover.garage_door", "cover.open_cover")
        speed = await self._action("fan.living", "fan.set_percentage", {"percentage": 0})
        self.assertEqual(speed["state"], "off")
        self.assertTrue(speed["confirmed"])
        humidity = await self._action("humidifier.room", "humidifier.set_humidity", {"humidity": 55.0})
        self.assertEqual(humidity["attributes"]["humidity"], 55)
        with self.assertRaises(yb_tools.YBToolError):
            await self._action("humidifier.room", "humidifier.set_humidity", {"humidity": 20})
        with self.assertRaises(yb_tools.YBToolError):
            await self._action("fan.living", "vacuum.start")

    async def test_speaker_volume_sound_notify_and_button(self) -> None:
        from homeassistant.components.media_player import MediaPlayerEntityFeature

        features = (
            MediaPlayerEntityFeature.VOLUME_SET | MediaPlayerEntityFeature.VOLUME_MUTE
            | MediaPlayerEntityFeature.VOLUME_STEP | MediaPlayerEntityFeature.PLAY
            | MediaPlayerEntityFeature.PAUSE | MediaPlayerEntityFeature.PREVIOUS_TRACK
            | MediaPlayerEntityFeature.NEXT_TRACK | MediaPlayerEntityFeature.SELECT_SOUND_MODE
        )
        self.hass.add(FakeState("media_player.speaker", "idle", {
            "supported_features": int(features),
            "volume_level": 0.2, "sound_mode_list": ["单曲循环"],
        }))
        self.hass.add(FakeState("number.ringtone", "1", {"min": 1, "max": 5, "step": 1}))
        self.hass.add(FakeState("button.wake", "unknown"))
        self.hass.add(FakeState("notify.speak", "unknown"))
        self.hass.add(FakeState("switch.microphone", "on"))
        devices = (await yb_tools.async_call_yb_tool(self.hass, "yb_list_devices", {}))["devices"]
        speaker = self._actions_of(next(device for device in devices if device["entity_id"] == "media_player.speaker"))
        self.assertIn("media_player.volume_set", speaker)
        self.assertNotIn("media_player.play_media", speaker)
        self.assertEqual(speaker["media_player.select_sound_mode"]["sound_mode"]["enum"], ["单曲循环"])
        self.assertIn("number.set_value", self._actions_of(next(
            device for device in devices if device["entity_id"] == "number.ringtone"
        )))

        volume = await self._action("media_player.speaker", "media_player.volume_set", {"volume_level": 0.4})
        self.assertTrue(volume["confirmed"])
        self.assertEqual(volume["attributes"]["volume_level"], 0.4)
        louder = await self._action("media_player.speaker", "media_player.volume_up")
        self.assertTrue(louder["confirmed"])
        self.assertGreater(louder["attributes"]["volume_level"], 0.4)
        playing = await self._action("media_player.speaker", "media_player.media_play")
        self.assertEqual(playing["state"], "playing")
        sound = await self._action(
            "media_player.speaker", "media_player.select_sound_mode", {"sound_mode": "单曲循环"},
        )
        self.assertTrue(sound["confirmed"])
        ringtone = await self._action("number.ringtone", "number.set_value", {"value": 3})
        self.assertEqual(ringtone["state"], "3.0")
        wake = await self._action("button.wake", "button.press")
        self.assertTrue(wake["accepted"])
        self.assertFalse(wake["confirmed"])
        self.assertEqual(wake["action_status"], "accepted")
        spoken = await self._action("notify.speak", "notify.send_message", {"message": '"你好"'})
        command = await self._action("notify.speak", "notify.send_message", {"message": '["明天七点提醒我", false]'})
        seek = await self._action("notify.speak", "notify.send_message", {"message": "[30]"})
        self.assertTrue(spoken["accepted"] and command["accepted"] and seek["accepted"])
        self.assertFalse(spoken["confirmed"])
        microphone = await self._action("switch.microphone", "switch.turn_off")
        self.assertEqual(microphone["state"], "off")

        self.hass.services.confirm = False
        unconfirmed = await self._action("media_player.speaker", "media_player.media_pause")
        self.assertTrue(unconfirmed["accepted"])
        self.assertFalse(unconfirmed["confirmed"])
        self.assertEqual(unconfirmed["action_status"], "unconfirmed")

        before = len(self.hass.services.calls)
        with self.assertRaises(yb_tools.YBToolError):
            await self._action("media_player.speaker", "media_player.volume_set", {"volume_level": 1.2})
        with self.assertRaises(yb_tools.YBToolError):
            await self._action("media_player.speaker", "media_player.volume_set", {"volume_level": 0.015})
        with self.assertRaises(yb_tools.YBToolError):
            await self._action("media_player.speaker", "media_player.select_sound_mode", {"sound_mode": "随机"})
        with self.assertRaises(yb_tools.YBToolError):
            await self._action("notify.speak", "notify.send_message", {"message": "[30, false]"})
        with self.assertRaises(yb_tools.YBToolError):
            await self._action("notify.speak", "notify.send_message", {"message": "not: [yaml"})
        with self.assertRaises(yb_tools.YBToolError):
            await self._action("number.ringtone", "number.set_value", {"value": 6})
        self.assertEqual(len(self.hass.services.calls), before)


class FakeCoreConfig:
    def __init__(self, location_name: str = "我的家") -> None:
        self.location_name = location_name
        self.updates: list[dict[str, Any]] = []
        self.error: Exception | None = None

    async def async_update(self, **kwargs: Any) -> None:
        if self.error is not None:
            raise self.error
        self.updates.append(kwargs)
        if "location_name" in kwargs:
            self.location_name = kwargs["location_name"]


class RenameHaToolTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:  # pylint: disable=invalid-name
        self.hass = FakeHass()
        self.hass.config = FakeCoreConfig()

    async def _rename(self, arguments: dict[str, Any]) -> dict[str, Any]:
        return await yb_tools.async_call_yb_tool(self.hass, "yb_rename_ha", arguments)

    async def test_rename_updates_location_name(self) -> None:
        result = await self._rename({"ha_name": "  爸妈家 "})
        self.assertEqual(result, {"ha_name": "爸妈家"})
        self.assertEqual(self.hass.config.updates, [{"location_name": "爸妈家"}])
        self.assertEqual(self.hass.config.location_name, "爸妈家")

    async def test_rename_accepts_128_chars(self) -> None:
        name = "家" * 128
        self.assertEqual((await self._rename({"ha_name": name}))["ha_name"], name)

    async def test_rename_rejects_invalid_names_with_4001(self) -> None:
        cases = (
            ({}, "缺少参数 ha_name"),
            ({"ha_name": None}, "缺少参数 ha_name"),
            ({"ha_name": 123}, "缺少参数 ha_name"),
            ({"ha_name": "   "}, "ha_name 不能为空"),
            ({"ha_name": "家" * 129}, "ha_name 不能超过 128 个字符"),
        )
        for arguments, message in cases:
            with self.subTest(arguments=arguments):
                with self.assertRaises(yb_tools.YBToolError) as ctx:
                    await self._rename(arguments)
                self.assertEqual(ctx.exception.code, yb_tools.RESULT_INVALID_PARAMS)
                self.assertEqual(str(ctx.exception), message)
        self.assertEqual(self.hass.config.updates, [])

    async def test_rename_rejects_unknown_arguments(self) -> None:
        with self.assertRaises(yb_tools.YBToolError) as ctx:
            await self._rename({"ha_name": "爸妈家", "extra": 1})
        self.assertEqual(ctx.exception.code, yb_tools.RESULT_INVALID_PARAMS)

    async def test_rename_failure_returns_5001(self) -> None:
        self.hass.config.error = RuntimeError("storage locked")
        with self.assertRaises(yb_tools.YBToolError) as ctx:
            await self._rename({"ha_name": "爸妈家"})
        self.assertEqual(ctx.exception.code, yb_tools.RESULT_INTERNAL_ERROR)
        self.assertIn("storage locked", str(ctx.exception))
        self.assertEqual(self.hass.config.location_name, "我的家")

    def test_rename_tool_is_advertised(self) -> None:
        self.assertIn("yb_rename_ha", yb_tools.YB_TOOL_NAMES)


class ConfigEntryAuthFailed(Exception):
    """Lightweight test double matching homeassistant.exceptions.ConfigEntryAuthFailed."""


class IntegrationAuthFallbackTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:  # pylint: disable=invalid-name
        self.hass = FakeHass()
        self.old_timeout = yb_tools.CONFIRM_TIMEOUT_SECONDS
        self.old_poll = yb_tools.CONFIRM_POLL_SECONDS
        yb_tools.CONFIRM_TIMEOUT_SECONDS = 0.02
        yb_tools.CONFIRM_POLL_SECONDS = 0.001

    async def asyncTearDown(self) -> None:  # pylint: disable=invalid-name
        yb_tools.CONFIRM_TIMEOUT_SECONDS = self.old_timeout
        yb_tools.CONFIRM_POLL_SECONDS = self.old_poll

    @staticmethod
    def _setup_registry_and_flows(
        hass: FakeHass,
        entity_id: str,
        *,
        entry_id: str = "entry-hisense",
        domain: str = "hisense",
        title: str = "Hisense Smart Control",
        entity_name: str = "海信空调",
        active_flows_on_entry: list[dict[str, Any]] | None = None,
        progress_flows: list[dict[str, Any]] | None = None,
    ):
        from unittest.mock import patch

        class FakeConfigEntry:
            def __init__(self) -> None:
                self.entry_id = entry_id
                self.domain = domain
                self.title = title

            def async_get_active_flows(self, _hass: Any, sources: set[str]):
                if active_flows_on_entry is None:
                    return iter(())
                return iter(
                    flow for flow in active_flows_on_entry
                    if flow.get("context", {}).get("source") in sources
                )

        config_entry = FakeConfigEntry()

        class FakeFlowManager:
            def __init__(self, items: list[dict[str, Any]]) -> None:
                self.items = items

            def async_progress_by_handler(self, handler: str) -> list[dict[str, Any]]:
                return [f for f in self.items if f.get("handler") == handler]

        class FakeConfigEntries:
            def __init__(self) -> None:
                self.flow = FakeFlowManager(list(progress_flows or []))

            def async_get_entry(self, cid: str):
                return config_entry if cid == entry_id else None

        class FakeEntityRegistry:
            def async_get(self, eid: str):
                if eid != entity_id:
                    return None
                return types.SimpleNamespace(
                    entity_id=eid,
                    config_entry_id=entry_id,
                    device_id=None,
                    area_id=None,
                    name=entity_name,
                    original_name="空调",
                )

        hass.config_entries = FakeConfigEntries()
        return patch.object(yb_tools.er, "async_get", return_value=FakeEntityRegistry())

    async def test_unavailable_entity_with_active_reauth_reports_reauth_reason(self) -> None:
        state = self.hass.add(FakeState("climate.hisense_ac", "unavailable", {
            "hvac_modes": ["off", "cool", "heat"],
        }))
        state.name = "海信空调"
        reauth_flow = {
            "handler": "hisense",
            "context": {"source": "reauth", "entry_id": "entry-hisense"},
        }
        with self._setup_registry_and_flows(
            self.hass, "climate.hisense_ac", active_flows_on_entry=[reauth_flow],
        ):
            with self.assertRaises(yb_tools.YBToolError) as ctx:
                await yb_tools.async_call_yb_tool(self.hass, "yb_call_action", {
                    "entity_id": "climate.hisense_ac",
                    "action": "climate.set_hvac_mode",
                    "params": {"hvac_mode": "heat"},
                })
        self.assertEqual(ctx.exception.code, yb_tools.RESULT_UNAVAILABLE)
        self.assertIn("hisense", str(ctx.exception))
        self.assertNotIn("Hisense Smart Control", str(ctx.exception))
        self.assertIn("登录态已失效", str(ctx.exception))

    async def test_unavailable_entity_falls_back_to_flow_progress_and_ignores_unrelated_flows(self) -> None:
        state = self.hass.add(FakeState("climate.hisense_ac", "unavailable", {
            "hvac_modes": ["off", "cool", "heat"],
        }))
        state.name = "海信空调"
        unrelated = [
            {"handler": "hisense", "context": {"source": "reconfigure", "entry_id": "entry-hisense"}},
            {"handler": "hisense", "context": {"source": "reauth", "entry_id": "other-entry"}},
        ]
        with self._setup_registry_and_flows(
            self.hass, "climate.hisense_ac", progress_flows=unrelated,
        ):
            with self.assertRaises(yb_tools.YBToolError) as ctx:
                await yb_tools.async_call_yb_tool(self.hass, "yb_call_action", {
                    "entity_id": "climate.hisense_ac",
                    "action": "climate.set_hvac_mode",
                    "params": {"hvac_mode": "heat"},
                })
        self.assertEqual(ctx.exception.code, yb_tools.RESULT_UNAVAILABLE)
        self.assertIn("请检查电源、网络或集成", str(ctx.exception))

        matching = [
            {"handler": "hisense", "context": {"source": "reauth", "entry_id": "entry-hisense"}},
        ]
        with self._setup_registry_and_flows(
            self.hass, "climate.hisense_ac", progress_flows=matching,
        ):
            with self.assertRaises(yb_tools.YBToolError) as ctx:
                await yb_tools.async_call_yb_tool(self.hass, "yb_call_action", {
                    "entity_id": "climate.hisense_ac",
                    "action": "climate.set_hvac_mode",
                    "params": {"hvac_mode": "heat"},
                })
        self.assertEqual(ctx.exception.code, yb_tools.RESULT_UNAVAILABLE)
        self.assertIn("登录态已失效", str(ctx.exception))

    async def test_missing_state_with_reauth_reports_unavailable_only_when_exposed(self) -> None:
        reauth_flow = {
            "handler": "hisense",
            "context": {"source": "reauth", "entry_id": "entry-hisense"},
        }
        # Exposed entity missing from hass.states because setup failed on reauth
        self.hass.exposed.add("climate.hisense_ac")
        with self._setup_registry_and_flows(
            self.hass, "climate.hisense_ac", progress_flows=[reauth_flow],
        ):
            with self.assertRaises(yb_tools.YBToolError) as ctx:
                await yb_tools.async_call_yb_tool(self.hass, "yb_call_action", {
                    "entity_id": "climate.hisense_ac",
                    "action": "climate.turn_on",
                })
            self.assertEqual(ctx.exception.code, yb_tools.RESULT_UNAVAILABLE)
            self.assertIn("海信空调", str(ctx.exception))
            self.assertIn("hisense", str(ctx.exception))
            self.assertNotIn("Hisense Smart Control", str(ctx.exception))

            with self.assertRaises(yb_tools.YBToolError) as state_ctx:
                await yb_tools.async_call_yb_tool(
                    self.hass, "yb_get_state", {"entity_id": "climate.hisense_ac"},
                )
            self.assertEqual(state_ctx.exception.code, yb_tools.RESULT_UNAVAILABLE)

        # Unexposed entity must NOT leak reauth status
        self.hass.exposed.discard("climate.hisense_ac")
        with self._setup_registry_and_flows(
            self.hass, "climate.hisense_ac", progress_flows=[reauth_flow],
        ):
            with self.assertRaises(yb_tools.YBToolError) as hidden_ctx:
                await yb_tools.async_call_yb_tool(self.hass, "yb_call_action", {
                    "entity_id": "climate.hisense_ac",
                    "action": "climate.turn_on",
                })
        self.assertEqual(hidden_ctx.exception.code, yb_tools.RESULT_ENTITY_NOT_FOUND)

    async def test_service_call_raising_config_entry_auth_failed_returns_unavailable(self) -> None:
        state = self.hass.add(FakeState("climate.hisense_ac", "off", {
            "hvac_modes": ["off", "cool", "heat"],
        }))
        state.name = "海信空调"

        async def fail_direct(*_args: Any, **_kwargs: Any) -> None:
            raise ConfigEntryAuthFailed("Sign in to AIHome again")

        self.hass.services.async_call = fail_direct
        with self._setup_registry_and_flows(self.hass, "climate.hisense_ac"):
            with self.assertRaises(yb_tools.YBToolError) as ctx:
                await yb_tools.async_call_yb_tool(self.hass, "yb_call_action", {
                    "entity_id": "climate.hisense_ac",
                    "action": "climate.set_hvac_mode",
                    "params": {"hvac_mode": "heat"},
                })
        self.assertEqual(ctx.exception.code, yb_tools.RESULT_UNAVAILABLE)
        self.assertIn("hisense", str(ctx.exception))
        self.assertNotIn("Hisense Smart Control", str(ctx.exception))
        self.assertIn("登录态已失效", str(ctx.exception))

        # Also works for chained exception on accepted-only actions (button.press)
        btn = self.hass.add(FakeState("button.hisense_refresh", "unknown"))
        btn.name = "强制刷新"

        async def fail_chained(*_args: Any, **_kwargs: Any) -> None:
            try:
                raise ConfigEntryAuthFailed("token expired")
            except ConfigEntryAuthFailed as err:
                raise RuntimeError("Failed to refresh Hisense AC status") from err

        self.hass.services.async_call = fail_chained
        with self._setup_registry_and_flows(
            self.hass, "button.hisense_refresh", title="alice@example.com",
        ):
            with self.assertRaises(yb_tools.YBToolError) as btn_ctx:
                await yb_tools.async_call_yb_tool(self.hass, "yb_call_action", {
                    "entity_id": "button.hisense_refresh",
                    "action": "button.press",
                })
        self.assertEqual(btn_ctx.exception.code, yb_tools.RESULT_UNAVAILABLE)
        self.assertIn("hisense", str(btn_ctx.exception))
        self.assertNotIn("alice@example.com", str(btn_ctx.exception))

    async def test_service_call_scheduling_reauth_then_raising_generic_error_is_detected(self) -> None:
        state = self.hass.add(FakeState("climate.hisense_ac", "off", {
            "hvac_modes": ["off", "cool", "heat"],
        }))
        state.name = "海信空调"

        with self._setup_registry_and_flows(self.hass, "climate.hisense_ac"):
            async def fail_and_schedule_reauth(*_args: Any, **_kwargs: Any) -> None:
                async def register_reauth() -> None:
                    self.hass.config_entries.flow.items.append({
                        "handler": "hisense",
                        "context": {"source": "reauth", "entry_id": "entry-hisense"},
                    })

                asyncio.create_task(register_reauth())
                raise RuntimeError("Failed to turn on Hisense AC")

            self.hass.services.async_call = fail_and_schedule_reauth
            with self.assertRaises(yb_tools.YBToolError) as ctx:
                await yb_tools.async_call_yb_tool(self.hass, "yb_call_action", {
                    "entity_id": "climate.hisense_ac",
                    "action": "climate.set_hvac_mode",
                    "params": {"hvac_mode": "heat"},
                })
        self.assertEqual(ctx.exception.code, yb_tools.RESULT_UNAVAILABLE)
        self.assertIn("hisense", str(ctx.exception))
        self.assertNotIn("Hisense Smart Control", str(ctx.exception))
        self.assertIn("登录态已失效", str(ctx.exception))

    async def test_ordinary_service_error_is_classified_and_localized(self) -> None:
        from custom_components.yuanbao_bridge.ha_adapter import HAAssistAdapter
        from custom_components.yuanbao_bridge.result_codes import RESULT_INTERNAL_ERROR

        self.hass.add(FakeState("climate.hisense_ac", "off", {
            "hvac_modes": ["off", "cool", "heat"],
        }))

        async def fail_generic(*_args: Any, **_kwargs: Any) -> None:
            raise RuntimeError("Failed to turn on Hisense AC")

        self.hass.services.async_call = fail_generic
        adapter = HAAssistAdapter(self.hass)
        with self._setup_registry_and_flows(self.hass, "climate.hisense_ac"):
            result = await adapter.async_call_tool("yb_call_action", {
                "entity_id": "climate.hisense_ac",
                "action": "climate.set_hvac_mode",
                "params": {"hvac_mode": "heat"},
            })
        self.assertEqual(result["code"], RESULT_INTERNAL_ERROR)
        # English vendor text must never reach the app.
        self.assertNotIn("Failed to turn on", result["message"])
        self.assertEqual(result["error_kind"], "command_rejected")
        self.assertIn("拒绝了该指令", result["message"])


if __name__ == "__main__":
    unittest.main()
