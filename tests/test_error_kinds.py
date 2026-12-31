"""Classification tests for vendor errors (protocol v0.13 error_kind).

Every string in the parametrized cases was taken from real vendor source code:
HisenseHA climate/water_heater/fridge/media_player/remote, ha_xiaomi_home
climate, HA core gree, and HA core tuya/entity.py.
"""
from __future__ import annotations

import unittest

import ha_stubs

ha_stubs.install()

from custom_components.yuanbao_bridge import error_kinds as ek  # noqa: E402
from custom_components.yuanbao_bridge import yb_tools  # noqa: E402

# Short aliases keep the vendor message tables inside the line limit.
OFF = ek.ERROR_KIND_DEVICE_OFF
NO_TEMP = ek.ERROR_KIND_MODE_NOT_SUPPORT_TEMP
RANGE = ek.ERROR_KIND_VALUE_OUT_OF_RANGE
NO_MODE = ek.ERROR_KIND_MODE_NOT_SUPPORTED
OFFLINE = ek.ERROR_KIND_DEVICE_OFFLINE
NO_RESPONSE = ek.ERROR_KIND_DEVICE_NOT_RESPONDING
AUTH = ek.ERROR_KIND_AUTH_EXPIRED
REJECTED = ek.ERROR_KIND_COMMAND_REJECTED
BAD_PARAM = ek.ERROR_KIND_INVALID_PARAMS


class FakeHomeAssistantError(Exception):
    """Stand-in for homeassistant.exceptions.HomeAssistantError."""

    def __init__(self, *args, translation_domain=None, translation_key=None):
        super().__init__(*args)
        self.translation_domain = translation_domain
        self.translation_key = translation_key


class MessageKindTest(unittest.TestCase):
    """Vendor strings map to the expected semantic kind."""

    CASES = (
        # --- Hisense: AC ---
        ("Cannot set temperature when power is off", OFF),
        ("Cannot set temperature in 'Fan Only' mode", NO_TEMP),
        ("Temperature is outside the configured range", RANGE),
        ("Failed to set Hisense AC temperature", REJECTED),
        ("Cannot set fan mode when power is off", OFF),
        ("Unsupported Hisense fan mode", NO_MODE),
        ("Failed to set Hisense AC automatic wind", REJECTED),
        ("Failed to set Hisense AC fan mode", REJECTED),
        ("Unsupported Hisense AC swing mode: vertical", NO_MODE),
        ("Cannot set swing mode when power is off", OFF),
        ("Failed to set Hisense AC swing mode", REJECTED),
        ("Unsupported climate mode", NO_MODE),
        ("Failed to set Hisense AC HVAC mode", REJECTED),
        ("Failed to turn on Hisense AC", REJECTED),
        ("Failed to turn off Hisense AC", REJECTED),
        # --- Hisense: water heater / fridge / TV / remote ---
        ("Failed to set Hisense water heater temperature", REJECTED),
        ("Failed to set Hisense water heater mode", REJECTED),
        ("Failed to turn on Hisense water heater", REJECTED),
        ("Failed to turn off Hisense water heater", REJECTED),
        ("Failed to set Hisense fridge zone to freeze", REJECTED),
        ("Failed to start Hisense fridge degerming", REJECTED),
        ("Failed to stop Hisense fridge degerming", REJECTED),
        ("Failed to turn on Hisense fridge quick_freeze", REJECTED),
        ("Hisense could not set quick_cool", REJECTED),
        ("Failed to set Hisense fridge fridge temperature", REJECTED),
        ("Failed to refresh Hisense device status", REJECTED),
        ("Failed to set fan speed", REJECTED),
        ("TV controls are disabled", REJECTED),
        ("TV power-off failed", REJECTED),
        ("TV key command failed", REJECTED),
        ("TV mute state is unknown", REJECTED),
        ("Unsupported TV remote command", NO_MODE),
        # --- Xiaomi: climate + miot layer ---
        ("set climate prop.mode failed, cool, climate.ac", REJECTED),
        ("set climate prop.fan_mode failed, high, climate.ac", REJECTED),
        ("set climate prop.on failed, off, climate.ac", REJECTED),
        ("unknown swing_mode, vertical, climate.ac", REJECTED),
        ("set property failed, not writable, light.x, Lamp", NO_MODE),
        ("set property failed, unknown property, light.x, Lamp", REJECTED),
        ("did not exist, 123456", OFFLINE),
        ("device may be removed or offline, 123456", OFFLINE),
        # --- Gree ---
        ("Missing parameter temperature", REJECTED),
        ("Invalid hvac_mode: heat_cool", NO_MODE),
        ("Invalid preset mode: turbo", NO_MODE),
        ("Invalid fan mode: max", NO_MODE),
        # --- Auth wording from Hisense cloud ---
        ("accessToken is illegal", AUTH),
        ("unauthorized request", AUTH),
        ("登录过期，请重新登录", AUTH),
        # --- Device not answering ---
        ("device is not responding", NO_RESPONSE),
        # --- Unknown text falls back to a generic command failure ---
        ("something entirely unexpected", REJECTED),
    )

    def test_vendor_messages_map_to_expected_kind(self) -> None:
        for message, expected in self.CASES:
            with self.subTest(message=message):
                # _message_kind returns None for unmatched text; classify_error
                # is what applies the generic fallback.
                self.assertEqual(
                    yb_tools._message_kind(message) or REJECTED,
                    expected,
                )

    def test_classify_uses_message_when_no_translation_key(self) -> None:
        for message, expected in self.CASES:
            with self.subTest(message=message):
                self.assertEqual(
                    yb_tools.classify_error(RuntimeError(message)), expected,
                )


class TranslationKeyTest(unittest.TestCase):
    """HA's structured translation_key wins over text matching."""

    def test_tuya_keys(self) -> None:
        cases = {
            "command_not_accepted": REJECTED,
            "command_rejected": REJECTED,
            "command_rejected_with_reason": REJECTED,
            "command_sign_invalid": ek.ERROR_KIND_AUTH_EXPIRED,
            "command_rate_limited": REJECTED,
            "send_command_failed": ek.ERROR_KIND_DEVICE_OFFLINE,
        }
        for key, expected in cases.items():
            with self.subTest(key=key):
                err = FakeHomeAssistantError(
                    translation_domain="tuya", translation_key=key,
                )
                self.assertEqual(yb_tools.classify_error(err), expected)

    def test_ha_core_climate_keys(self) -> None:
        cases = {
            "temp_out_of_range": RANGE,
            "humidity_out_of_range": RANGE,
            "not_valid_hvac_mode": NO_MODE,
            "not_valid_fan_mode": NO_MODE,
            "not_valid_swing_mode": NO_MODE,
            "not_valid_preset_mode": NO_MODE,
            "low_temp_higher_than_high_temp": RANGE,
            "missing_target_temperature_entity_feature": (
                NO_TEMP
            ),
        }
        for key, expected in cases.items():
            with self.subTest(key=key):
                err = FakeHomeAssistantError(
                    translation_domain="climate", translation_key=key,
                )
                self.assertEqual(yb_tools.classify_error(err), expected)

    def test_other_domain_keys(self) -> None:
        cases = (
            ("fan", "not_valid_preset_mode", NO_MODE),
            ("humidifier", "humidity_out_of_range", RANGE),
            ("water_heater", "not_valid_operation_mode", NO_MODE),
            ("water_heater", "operation_list_not_defined", NO_MODE),
            ("number", "out_of_range", RANGE),
            ("select", "not_valid_option", NO_MODE),
            ("select", "no_options", NO_MODE),
            ("lock", "add_default_code", BAD_PARAM),
        )
        for domain, key, expected in cases:
            with self.subTest(domain=domain, key=key):
                err = FakeHomeAssistantError(
                    translation_domain=domain, translation_key=key,
                )
                self.assertEqual(yb_tools.classify_error(err), expected)

    def test_midea_official_keys(self) -> None:
        # HA core "midea" differs from the HACS "midea_ac_lan" integration.
        cases = {
            "device_communication_error": OFFLINE,
            "e1_device_off": OFF,
            "unable_connect_device": OFFLINE,
            "unable_initialize_device": OFFLINE,
            "unsupported_hvac_mode": NO_MODE,
        }
        for key, expected in cases.items():
            with self.subTest(key=key):
                err = FakeHomeAssistantError(
                    translation_domain="midea", translation_key=key,
                )
                self.assertEqual(yb_tools.classify_error(err), expected)

    def test_roborock_keys(self) -> None:
        cases = {
            "command_failed": REJECTED,
            "invalid_command": NO_MODE,
            "invalid_fan_speed": NO_MODE,
            "invalid_q10_zone": RANGE,
            "segment_id_parse_error": BAD_PARAM,
            "map_not_found": OFFLINE,
            "position_not_found": NO_RESPONSE,
            "mqtt_unauthorized": AUTH,
            "invalid_credentials": AUTH,
            "no_user_agreement": AUTH,
            "update_options_failed": REJECTED,
        }
        for key, expected in cases.items():
            with self.subTest(key=key):
                err = FakeHomeAssistantError(
                    translation_domain="roborock", translation_key=key,
                )
                self.assertEqual(yb_tools.classify_error(err), expected)

    def test_ecovacs_keys(self) -> None:
        cases = {
            "vacuum_send_command_not_supported": NO_MODE,
            "vacuum_send_command_params_dict": BAD_PARAM,
            "vacuum_send_command_params_required": BAD_PARAM,
            "device_verification_required": AUTH,
            "invalid_auth": AUTH,
            "setup_error": OFFLINE,
        }
        for key, expected in cases.items():
            with self.subTest(key=key):
                err = FakeHomeAssistantError(
                    translation_domain="ecovacs", translation_key=key,
                )
                self.assertEqual(yb_tools.classify_error(err), expected)

    def test_broadlink_keys(self) -> None:
        cases = {
            "send_command_failed": OFFLINE,
            "connect_failed": OFFLINE,
            "device_not_found": OFFLINE,
            "command_not_found": NO_MODE,
            "frequency_not_supported": NO_MODE,
            "rf_not_supported": NO_MODE,
            "invalid_rf_timings": BAD_PARAM,
            "timing_too_long": RANGE,
            "setpoint_limits_inverted": RANGE,
            "transmit_failed": REJECTED,
            "learn_command_failed": REJECTED,
            "unload_failed": ek.ERROR_KIND_INTERNAL,
        }
        for key, expected in cases.items():
            with self.subTest(key=key):
                err = FakeHomeAssistantError(
                    translation_domain="broadlink", translation_key=key,
                )
                self.assertEqual(yb_tools.classify_error(err), expected)

    def test_yeelight_orvibo_miio_keys(self) -> None:
        cases = (
            ("yeelight", "set_music_mode_failed", REJECTED),
            ("orvibo", "turn_on_error", REJECTED),
            ("orvibo", "turn_off_error", REJECTED),
            ("orvibo", "init_error", OFFLINE),
            ("xiaomi_miio", "invalid_fan_speed", NO_MODE),
            ("xiaomi_miio", "unsupported_model", NO_MODE),
        )
        for domain, key, expected in cases:
            with self.subTest(domain=domain, key=key):
                err = FakeHomeAssistantError(
                    translation_domain=domain, translation_key=key,
                )
                self.assertEqual(yb_tools.classify_error(err), expected)

    def test_haier_has_no_translation_keys_and_falls_back_to_text(self) -> None:
        # banto6/haier raises plain strings; text matching must handle them.
        cases = (
            ("Unsupported operation mode: heat", NO_MODE),
            ("invalid targetTemperature value: 99", RANGE),
            ("unsupported runningMode: 99", NO_MODE),
            ("runningMode out of range (1..15): 99", RANGE),
            ("[abc]无法被转为bool", BAD_PARAM),
        )
        for message, expected in cases:
            with self.subTest(message=message):
                self.assertEqual(
                    yb_tools.classify_error(RuntimeError(message)), expected,
                )

    def test_translation_key_beats_contradicting_text(self) -> None:
        # Text says "failed to set" (command_rejected) but the structured key
        # says out-of-range, and the structured key must win.
        err = FakeHomeAssistantError(
            "Failed to set something odd",
            translation_domain="number",
            translation_key="out_of_range",
        )
        self.assertEqual(yb_tools.classify_error(err), RANGE)

    def test_unknown_key_falls_back_to_text(self) -> None:
        err = FakeHomeAssistantError(
            "Cannot set temperature when power is off",
            translation_domain="tuya",
            translation_key="some_future_key",
        )
        self.assertEqual(yb_tools.classify_error(err), ek.ERROR_KIND_DEVICE_OFF)

    def test_key_without_domain_matches_when_unique(self) -> None:
        err = FakeHomeAssistantError(translation_key="temp_out_of_range")
        self.assertEqual(yb_tools.classify_error(err), RANGE)


class ChainedErrorTest(unittest.TestCase):
    """Classification walks __cause__/__context__ and survives cycles."""

    def test_cause_chain_is_inspected(self) -> None:
        try:
            try:
                raise RuntimeError("Cannot set temperature when power is off")
            except RuntimeError as inner:
                raise RuntimeError("outer wrapper") from inner
        except RuntimeError as err:
            self.assertEqual(yb_tools.classify_error(err), ek.ERROR_KIND_DEVICE_OFF)

    def test_structured_key_in_chain_beats_outer_generic_message(self) -> None:
        # Real vendor pattern: wrap a structured error in a generic one.
        #   except SomeStructuredError as err:
        #       raise RuntimeError("Failed to set something") from err
        try:
            try:
                raise FakeHomeAssistantError(
                    translation_domain="midea", translation_key="e1_device_off",
                )
            except FakeHomeAssistantError as inner:
                raise RuntimeError("Failed to set something") from inner
        except RuntimeError as err:
            self.assertEqual(yb_tools.classify_error(err), ek.ERROR_KIND_DEVICE_OFF)

    def test_inner_cause_message_beats_outer_generic_message(self) -> None:
        try:
            try:
                raise RuntimeError("Cannot set temperature when power is off")
            except RuntimeError as inner:
                raise RuntimeError("Failed to set something") from inner
        except RuntimeError as err:
            self.assertEqual(yb_tools.classify_error(err), ek.ERROR_KIND_DEVICE_OFF)

    def test_cyclic_chain_terminates(self) -> None:
        first = RuntimeError("first")
        second = RuntimeError("second")
        first.__cause__ = second
        second.__cause__ = first
        self.assertEqual(
            yb_tools.classify_error(first), REJECTED,
        )


class VendorMessageTest(unittest.TestCase):
    """Chinese fallback text is produced for every kind and stays Chinese."""

    def test_every_supported_kind_has_a_message(self) -> None:
        for kind in ek.ERROR_KINDS:
            if kind in {
                ek.ERROR_KIND_FORBIDDEN, ek.ERROR_KIND_DEVICE_BUSY,
                ek.ERROR_KIND_ENTITY_NOT_FOUND, ek.ERROR_KIND_MODEL_MISMATCH,
                BAD_PARAM, ek.ERROR_KIND_COMMAND_TIMEOUT,
            }:
                continue
            with self.subTest(kind=kind):
                message = yb_tools._vendor_error_message("空调", kind)
                self.assertIn("空调", message)

    def test_unknown_kind_falls_back_to_internal_message(self) -> None:
        message = yb_tools._vendor_error_message("空调", "no_such_kind")
        self.assertIn("空调", message)
        self.assertIn("控制失败", message)

    def test_message_is_never_english(self) -> None:
        # "Home Assistant" is a product name and stays in Latin script.
        allowed = "Home Assistant"
        for kind in ek.ERROR_KINDS:
            with self.subTest(kind=kind):
                message = yb_tools._vendor_error_message("灯", kind)
                stripped = message.replace(allowed, "")
                self.assertFalse(
                    any("a" <= ch.lower() <= "z" for ch in stripped),
                    f"kind {kind} produced latin characters: {message}",
                )


class ToolErrorKindTest(unittest.TestCase):
    """YBToolError derives a kind from its result code when not given one."""

    def test_kind_defaults_from_code(self) -> None:
        cases = (
            (4001, BAD_PARAM),
            (4003, ek.ERROR_KIND_FORBIDDEN),
            (4004, ek.ERROR_KIND_ENTITY_NOT_FOUND),
            (4005, ek.ERROR_KIND_DEVICE_OFFLINE),
            (4009, ek.ERROR_KIND_MODEL_MISMATCH),
            (4029, ek.ERROR_KIND_DEVICE_BUSY),
            (5001, ek.ERROR_KIND_INTERNAL),
        )
        for code, expected in cases:
            with self.subTest(code=code):
                self.assertEqual(yb_tools.YBToolError("x", code).error_kind, expected)

    def test_explicit_kind_wins(self) -> None:
        err = yb_tools.YBToolError("x", 4005, ek.ERROR_KIND_AUTH_EXPIRED)
        self.assertEqual(err.error_kind, ek.ERROR_KIND_AUTH_EXPIRED)

    def test_unknown_code_falls_back_to_internal(self) -> None:
        err = yb_tools.YBToolError("x", 9999)
        self.assertEqual(err.error_kind, ek.ERROR_KIND_INTERNAL)


class SilentFailureTest(unittest.TestCase):
    """Integrations that never raise must still report a failed control."""

    def test_silent_failure_set_contents(self) -> None:
        self.assertIn("midea_ac_lan", yb_tools.SILENT_FAILURE_INTEGRATIONS)
        self.assertIn("haier", yb_tools.SILENT_FAILURE_INTEGRATIONS)
        self.assertIn("xiaomi_home", yb_tools.SILENT_FAILURE_INTEGRATIONS)
        self.assertIn("opple", yb_tools.SILENT_FAILURE_INTEGRATIONS)

    def test_ir_blasters_are_never_treated_as_silent_failure(self) -> None:
        # IR blasters have no state feedback, so "unchanged" is not a failure.
        for domain in yb_tools.NO_STATE_FEEDBACK_INTEGRATIONS:
            with self.subTest(domain=domain):
                self.assertNotIn(domain, yb_tools.SILENT_FAILURE_INTEGRATIONS)

    def test_lookup_uses_integration_domain(self) -> None:
        from unittest.mock import patch

        class Entry:
            domain = "midea_ac_lan"
            entry_id = "e"
            title = "ignored"

        with patch.object(yb_tools, "_entity_config_entry", return_value=Entry()):
            self.assertTrue(
                yb_tools._is_silent_failure_integration(None, "light.x")
            )
        with patch.object(yb_tools, "_entity_config_entry", return_value=None):
            self.assertFalse(
                yb_tools._is_silent_failure_integration(None, "light.x")
            )

    def test_structured_vendors_are_not_in_silent_set(self) -> None:
        # These raise properly, so they must not be double-reported.
        for domain in ("hisense", "roborock", "broadlink", "tuya", "midea"):
            with self.subTest(domain=domain):
                self.assertNotIn(domain, yb_tools.SILENT_FAILURE_INTEGRATIONS)


class DeadRuleTest(unittest.TestCase):
    """No keyword rule may contain an unsubstituted format placeholder."""

    def test_no_placeholder_in_rules(self) -> None:
        for pattern, _kind in yb_tools._MESSAGE_KINDS:
            with self.subTest(pattern=pattern):
                self.assertNotIn("{", pattern)
                self.assertNotIn("}", pattern)


class WireScopeTest(unittest.TestCase):
    """Only code 5001 carries error_kind; every other code keeps biz_data empty."""

    def _build(self, code: int, error_kind: str) -> str:
        from custom_components.yuanbao_bridge import ha_command

        push = ha_command.HaCommandPush(
            request_id="r", type="control", biz_data="", timeout_ms=10000,
        )
        result = ha_command._build_result(
            push, {"code": code, "message": "x", "error_kind": error_kind}, 0.0,
        )
        return result.biz_data

    def test_5001_carries_error_kind(self) -> None:
        import json

        payload = self._build(5001, "device_off")
        self.assertEqual(json.loads(payload), {"error_kind": "device_off"})

    def test_other_codes_keep_empty_biz_data(self) -> None:
        for code in (4001, 4003, 4004, 4005, 4009, 4029):
            with self.subTest(code=code):
                self.assertEqual(self._build(code, "device_off"), "")

    def test_5001_without_kind_is_empty(self) -> None:
        self.assertEqual(self._build(5001, ""), "")

    def test_wire_kinds_exclude_code_mirrors(self) -> None:
        # A code-mirror kind must never be sent: the backend derives it.
        for kind in ek.CODE_MIRROR_KINDS:
            with self.subTest(kind=kind):
                self.assertNotIn(kind, ek.WIRE_ERROR_KINDS)

    def test_wire_kinds_are_the_seven_new_semantics(self) -> None:
        self.assertEqual(len(ek.WIRE_ERROR_KINDS), 7)
        for kind in (
            "device_off", "mode_not_support_temp", "value_out_of_range",
            "mode_not_supported", "device_not_responding", "auth_expired",
            "command_rejected",
        ):
            with self.subTest(kind=kind):
                self.assertIn(kind, ek.WIRE_ERROR_KINDS)


class InternationalVendorTest(unittest.TestCase):
    """International vendors use standard translation_key; spot-check coverage."""

    CASES = (
        # LG ThinQ
        ("lg_thinq", "connection_error", OFFLINE),
        ("lg_thinq", "device_not_connected", OFFLINE),
        # Bosch SHC
        ("bosch_shc", "unsupported_hvac_mode", NO_MODE),
        # Electrolux: the key that maps a state conflict onto device_off
        ("electrolux", "unsupported_state_for_command", OFF),
        ("electrolux", "remote_control_disabled", ek.ERROR_KIND_FORBIDDEN),
        ("electrolux", "authorization_failed", AUTH),
        # Miele
        ("miele", "invalid_option", NO_MODE),
        ("miele", "set_state_error", REJECTED),
        # Daikin: zone temperature gated by main mode -> mode_not_support_temp
        ("daikin", "zone_hvac_mode_unsupported", NO_TEMP),
        ("daikin", "zone_inactive", OFF),
        ("daikin", "cannot_connect", OFFLINE),
        # Honeywell
        ("honeywell", "temp_failed_range", RANGE),
        ("honeywell", "hold_until_temperature_mode", NO_TEMP),
        ("honeywell", "hold_until_invalid_mode", NO_MODE),
        # Bosch/Siemens appliances
        ("home_connect", "appliance_disconnected", OFFLINE),
        ("home_connect", "auth_error", AUTH),
        ("home_connect", "turn_off_not_supported", NO_MODE),
        ("home_connect", "no_program_to_start", BAD_PARAM),
        # Viessmann
        ("vicare", "api_error", OFFLINE),
        ("vicare", "holiday_not_supported", NO_MODE),
        ("vicare", "holiday_end_before_start", BAD_PARAM),
        ("vicare", "schedule_time_off_grid", RANGE),
        # VeSync
        ("vesync", "command_failed_no_response", NO_RESPONSE),
        ("vesync", "power_not_supported", NO_MODE),
        ("vesync", "invalid_auth", AUTH),
        # SmartThings
        ("smartthings", "dishwasher_machine_state", OFF),
        ("smartthings", "remote_control_status", ek.ERROR_KIND_FORBIDDEN),
        ("smartthings", "missing_token", AUTH),
        # ecobee / Netatmo / YoLink
        ("ecobee", "mfa_reauthentication_needed", AUTH),
        ("ecobee", "invalid_preset", NO_MODE),
        ("netatmo", "cannot_connect", OFFLINE),
        ("yolink", "cannot_connect", OFFLINE),
    )

    def test_international_keys_resolve(self) -> None:
        for domain, key, expected in self.CASES:
            with self.subTest(domain=domain, key=key):
                err = FakeHomeAssistantError(
                    translation_domain=domain, translation_key=key,
                )
                self.assertEqual(yb_tools.classify_error(err), expected)


class MessageFormatTest(unittest.TestCase):
    """Device names must not be padded with spaces inside the Chinese text."""

    def test_no_space_around_device_name(self) -> None:
        # "Home Assistant" is a product name and keeps its space.
        for kind in ek.ERROR_KINDS:
            with self.subTest(kind=kind):
                message = yb_tools._vendor_error_message("空调", kind)
                self.assertNotIn("空调 ", message, f"trailing space: {message}")
                self.assertNotIn(" 空调", message, f"leading space: {message}")

    def test_device_name_is_glued_to_chinese(self) -> None:
        message = yb_tools._vendor_error_message("空调", ek.ERROR_KIND_DEVICE_OFF)
        self.assertEqual(message, "家居设备空调已关闭，请先开启后再操作")

    def test_preflight_message_has_no_padding(self) -> None:
        from unittest.mock import patch

        class Entry:
            domain = "hisense"
            entry_id = "e"
            title = "x"

        class St:
            entity_id = "climate.ac"
            state = "off"
            domain = "climate"
            name = "海信空调"
            attributes = {"hvac_mode": "off"}
            last_changed = None

        with patch.object(yb_tools, "_entity_config_entry", return_value=Entry()):
            try:
                yb_tools._check_powered_off(None, St(), "climate.set_temperature")
            except yb_tools.YBToolError as err:
                self.assertNotIn("空调 ", str(err))
                self.assertEqual(
                    str(err), "家居设备海信空调已关闭，请先开启后再设置温度",
                )
            else:
                self.fail("expected YBToolError")


class ProtocolConstantTest(unittest.TestCase):
    """Wire values must stay stable across releases."""

    def test_wire_values(self) -> None:
        self.assertEqual(ek.ERROR_KIND_DEVICE_OFF, "device_off")
        self.assertEqual(NO_TEMP, "mode_not_support_temp")
        self.assertEqual(RANGE, "value_out_of_range")
        self.assertEqual(NO_MODE, "mode_not_supported")
        self.assertEqual(ek.ERROR_KIND_DEVICE_OFFLINE, "device_offline")
        self.assertEqual(ek.ERROR_KIND_DEVICE_NOT_RESPONDING, "device_not_responding")
        self.assertEqual(ek.ERROR_KIND_AUTH_EXPIRED, "auth_expired")
        self.assertEqual(ek.ERROR_KIND_FORBIDDEN, "forbidden")
        self.assertEqual(REJECTED, "command_rejected")
        self.assertEqual(ek.ERROR_KIND_COMMAND_TIMEOUT, "command_timeout")
        self.assertEqual(ek.ERROR_KIND_DEVICE_BUSY, "device_busy")
        self.assertEqual(ek.ERROR_KIND_ENTITY_NOT_FOUND, "entity_not_found")
        self.assertEqual(BAD_PARAM, "invalid_params")
        self.assertEqual(ek.ERROR_KIND_MODEL_MISMATCH, "model_mismatch")
        self.assertEqual(ek.ERROR_KIND_INTERNAL, "internal")

    def test_every_result_code_maps_to_a_known_kind(self) -> None:
        for code, kind in ek.RESULT_CODE_KINDS.items():
            with self.subTest(code=code):
                self.assertIn(kind, ek.ERROR_KINDS)


if __name__ == "__main__":
    unittest.main()
