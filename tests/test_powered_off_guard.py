"""Pre-flight guards for actions a powered-off device cannot take.

Gree and Midea apply a target temperature while powered off, so the guard must
stay out of their way; Hisense raises and Xiaomi silently drops, so those are
rejected with a Chinese message before the vendor is ever called.
"""
from __future__ import annotations

import unittest
from typing import Any
from unittest.mock import patch

import ha_stubs

ha_stubs.install()

from custom_components.yuanbao_bridge import error_kinds as ek  # noqa: E402
from custom_components.yuanbao_bridge import yb_tools  # noqa: E402


class FakeState:
    def __init__(self, entity_id: str, state: str, attributes: dict[str, Any]) -> None:
        self.entity_id = entity_id
        self.state = state
        self.attributes = attributes
        self.domain = entity_id.split(".")[0]
        self.name = "海信空调"
        self.last_changed = None


class FakeConfigEntry:
    def __init__(self, domain: str) -> None:
        self.domain = domain
        self.entry_id = "entry-1"
        self.title = "ignored"


class PoweredOffGuardTest(unittest.TestCase):
    """The guard is driven by the integration domain, not the entity state alone."""

    def _run(self, domain: str, action: str, state: str = "off") -> str | None:
        entity = FakeState(
            "climate.ac",
            state,
            {"hvac_modes": ["off", "cool", "heat"], "hvac_mode": state},
        )
        config_entry = FakeConfigEntry(domain)
        with patch.object(
            yb_tools, "_entity_config_entry", return_value=config_entry,
        ):
            try:
                yb_tools._check_powered_off(None, entity, action)
            except yb_tools.YBToolError as err:
                # 5001, not 4005: the entity is "off", not "unavailable".
                self.assertEqual(err.code, 5001)
                self.assertEqual(err.error_kind, ek.ERROR_KIND_DEVICE_OFF)
                return str(err)
        return None

    def test_hisense_rejects_temperature_while_off(self) -> None:
        message = self._run("hisense", "climate.set_temperature")
        self.assertIsNotNone(message)
        self.assertIn("请先开启", message)
        self.assertIn("温度", message)

    def test_hisense_rejects_fan_and_swing_while_off(self) -> None:
        self.assertIn("风速", self._run("hisense", "climate.set_fan_mode"))
        self.assertIn("扫风", self._run("hisense", "climate.set_swing_mode"))

    def test_xiaomi_rejects_temperature_while_off(self) -> None:
        message = self._run("xiaomi_home", "climate.set_temperature")
        self.assertIn("温度", message)

    def test_xiaomi_fan_is_not_guarded(self) -> None:
        # Xiaomi has no off-state fan guard and no vendor error; stay out of it.
        self.assertIsNone(self._run("xiaomi_home", "climate.set_fan_mode"))

    def test_gree_applies_temperature_while_off(self) -> None:
        # Gree's async_set_temperature has no power check: blocking breaks it.
        self.assertIsNone(self._run("gree", "climate.set_temperature"))

    def test_midea_applies_temperature_while_off(self) -> None:
        self.assertIsNone(self._run("midea_ac_lan", "climate.set_temperature"))

    def test_tuya_is_left_to_cloud_error_codes(self) -> None:
        self.assertIsNone(self._run("tuya", "climate.set_temperature"))

    def test_no_guard_when_device_is_on(self) -> None:
        self.assertIsNone(self._run("hisense", "climate.set_temperature", state="cool"))

    def test_other_actions_are_not_guarded(self) -> None:
        self.assertIsNone(self._run("hisense", "climate.turn_on"))
        self.assertIsNone(self._run("hisense", "climate.set_hvac_mode"))

    def test_non_climate_domains_are_ignored(self) -> None:
        light = FakeState("light.lamp", "off", {})
        light.name = "台灯"
        # Should not raise: only climate carries the off-state guard.
        yb_tools._check_powered_off(None, light, "light.turn_on")

    def test_unknown_integration_is_not_guarded(self) -> None:
        self.assertIsNone(self._run("some_future_ac", "climate.set_temperature"))

    def test_message_has_no_english(self) -> None:
        message = self._run("hisense", "climate.set_temperature")
        self.assertFalse(any("a" <= ch.lower() <= "z" for ch in message))


class GuardConstantsTest(unittest.TestCase):
    """The allow/deny sets document measured vendor behaviour."""

    def test_hisense_is_fully_guarded(self) -> None:
        self.assertIn("hisense", yb_tools.CLIMATE_OFF_REJECTS_TEMP)
        self.assertIn("hisense", yb_tools.CLIMATE_OFF_REJECTS_FAN)
        self.assertIn("hisense", yb_tools.CLIMATE_OFF_REJECTS_SWING)

    def test_gree_and_midea_are_never_guarded(self) -> None:
        for domain in ("gree", "midea_ac_lan", "tuya"):
            with self.subTest(domain=domain):
                self.assertNotIn(domain, yb_tools.CLIMATE_OFF_REJECTS_TEMP)
                self.assertNotIn(domain, yb_tools.CLIMATE_OFF_REJECTS_FAN)
                self.assertNotIn(domain, yb_tools.CLIMATE_OFF_REJECTS_SWING)


if __name__ == "__main__":
    unittest.main()
