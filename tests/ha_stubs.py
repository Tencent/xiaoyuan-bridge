"""Lightweight Home Assistant stubs for unit tests that import yb_tools.

Tests run without Home Assistant installed, so every ``homeassistant.*`` module
yb_tools imports is registered here before the real module is imported.
"""
from __future__ import annotations

import enum
import sys
import types
from typing import Any

_installed = False


def install() -> None:
    """Register HA stub modules in sys.modules. Safe to call more than once."""
    global _installed
    if _installed:
        return
    _installed = True

    homeassistant = types.ModuleType("homeassistant")
    components = types.ModuleType("homeassistant.components")
    ha_component = types.ModuleType("homeassistant.components.homeassistant")
    exposed = types.ModuleType(
        "homeassistant.components.homeassistant.exposed_entities"
    )
    exposed.async_should_expose = (
        lambda hass, _assistant, entity_id: entity_id in hass.exposed
    )
    core = types.ModuleType("homeassistant.core")

    class Context:
        pass

    core.Context = Context
    core.HomeAssistant = Any
    core.State = Any

    exceptions = types.ModuleType("homeassistant.exceptions")

    class ConfigEntryAuthFailed(Exception):
        pass

    exceptions.ConfigEntryAuthFailed = ConfigEntryAuthFailed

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
        "homeassistant.exceptions": exceptions,
        "homeassistant.helpers": helpers,
        "homeassistant.helpers.instance_id": instance_id,
    })
    _install_feature_stubs()


def _install_feature_stubs() -> None:
    specs = {
        "homeassistant.components.climate": ("ClimateEntityFeature", {
            "TARGET_TEMPERATURE": 1, "TARGET_TEMPERATURE_RANGE": 2,
            "TARGET_HUMIDITY": 4, "FAN_MODE": 8, "PRESET_MODE": 16, "SWING_MODE": 32,
            "TURN_OFF": 128, "TURN_ON": 256, "SWING_HORIZONTAL_MODE": 512,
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
