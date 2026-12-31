"""Regression tests for protocol v0.5 client-side alignment."""
from __future__ import annotations

import asyncio
import json
import unittest
from unittest.mock import patch

from test_yb_tools import FakeHass, FakeState
from test_ha_ws_client import make_client
from custom_components.yuanbao_bridge import account_login, ha_adapter, ha_report, yb_tools
from custom_components.yuanbao_bridge.conn_protocol import (
    CONFLICT_MESSAGE_41102,
    ConnectionAction,
    classify_close_code,
    classify_kickout_status,
    reconnect_delay_seconds,
)
from custom_components.yuanbao_bridge.const import (
    REPORT_CODE_UNBOUND,
    STATUS_REAUTH_REQUIRED,
)
from custom_components.yuanbao_bridge.ha_adapter import HAAssistAdapter
from custom_components.yuanbao_bridge.request_store import RequestDeduplicator
from custom_components.yuanbao_bridge.result_codes import (
    RESULT_BUSY,
    RESULT_ENTITY_NOT_FOUND,
    RESULT_FORBIDDEN,
    RESULT_INTERNAL_ERROR,
    RESULT_INVALID_PARAMS,
    RESULT_OK,
    RESULT_UNAVAILABLE,
    RESULT_MODEL_MISMATCH,
    RESULT_SERVICE_CODES,
)


class ResultCodeTest(unittest.TestCase):
    def test_service_code_mapping(self):
        expected = {
            RESULT_OK: 0,
            RESULT_INVALID_PARAMS: 1001,
            RESULT_FORBIDDEN: 2005,
            RESULT_ENTITY_NOT_FOUND: 2005,
            RESULT_UNAVAILABLE: 2009,
            RESULT_MODEL_MISMATCH: 2008,
            RESULT_BUSY: 4290,
            RESULT_INTERNAL_ERROR: 2006,
        }
        for code, service_code in expected.items():
            with self.subTest(code=code):
                self.assertEqual(RESULT_SERVICE_CODES[code], service_code)


class AccountVersionHeaderTest(unittest.TestCase):
    def test_version_headers_within_limit(self):
        with patch.object(account_login, "get_ha_version", return_value="2026.11.1"), \
             patch.object(account_login, "PLUGIN_VERSION", "2.0.0"):
            headers = account_login._headers("device-1", os_version="13.1")
        self.assertEqual(headers["X-Bot-Version"], "2026.11.1")
        self.assertEqual(headers["X-AppVersion"], "2.0.0")
        self.assertEqual(headers["X-OperationSystem"], "HomeAssistance")
        self.assertEqual(headers["X-OS_VERSION"], "13.1")

    def test_oversized_version_headers_are_empty(self):
        with patch.object(account_login, "get_ha_version", return_value="v" * 40), \
             patch.object(account_login, "PLUGIN_VERSION", "w" * 40):
            headers = account_login._headers("device-1", os_version="o" * 40)
        self.assertEqual(headers["X-Bot-Version"], "")
        self.assertEqual(headers["X-AppVersion"], "")
        self.assertEqual(headers["X-OS_VERSION"], "")


class EntityFieldsTest(unittest.IsolatedAsyncioTestCase):
    async def test_new_entity_fields_default_to_empty_strings(self):
        hass = FakeHass()
        hass.add(FakeState("switch.demo", "on"))
        result = await yb_tools.async_call_yb_tool(hass, "yb_list_devices", {})
        device = result["devices"][0]
        for key in ("model", "ha_device_id", "device_name"):
            with self.subTest(key=key):
                self.assertEqual(device[key], "")
        self.assertNotIn("vendor", device)
        self.assertNotIn("truncated", result)

    async def test_entity_fields_from_registries(self):
        hass = FakeHass()
        hass.add(FakeState("switch.demo", "on"))

        class Entry:
            device_id = "dev-1"
            area_id = None

        class Device:
            model = "demo.plug.m3"
            name = "示例插座"
            area_id = None

        class EntityRegistry:
            def async_get(self, entity_id):
                return Entry() if entity_id == "switch.demo" else None

        class DeviceRegistry:
            def async_get(self, device_id):
                return Device() if device_id == "dev-1" else None

        with patch.object(yb_tools.er, "async_get", return_value=EntityRegistry()), \
             patch.object(yb_tools.dr, "async_get", return_value=DeviceRegistry()):
            result = await yb_tools.async_call_yb_tool(hass, "yb_list_devices", {})
        device = result["devices"][0]
        self.assertNotIn("vendor", device)
        self.assertEqual(device["model"], "demo.plug.m3")
        self.assertEqual(device["ha_device_id"], "dev-1")
        self.assertEqual(device["device_name"], "示例插座")

    async def test_list_devices_truncates_at_500(self):
        hass = FakeHass()
        for index in range(yb_tools.MAX_LIST_DEVICES + 2):
            hass.add(FakeState(f"sensor.s{index}", "1"))
        result = await yb_tools.async_call_yb_tool(hass, "yb_list_devices", {})
        self.assertEqual(len(result["devices"]), yb_tools.MAX_LIST_DEVICES)
        self.assertTrue(result["truncated"])


class ControlAlignmentTest(unittest.IsolatedAsyncioTestCase):
    def _hass_with(self, entity_id: str, state: str, **attributes) -> FakeHass:
        hass = FakeHass()
        hass.add(FakeState(entity_id, state, attributes))
        return hass

    async def test_model_mismatch_returns_4009(self):
        hass = self._hass_with("switch.demo", "on")
        with self.assertRaises(yb_tools.YBToolError) as ctx:
            await yb_tools.async_call_yb_tool(hass, "yb_call_action", {
                "entity_id": "switch.demo", "action": "switch.turn_on",
                "model": "demo.other.m3",
            })
        self.assertEqual(ctx.exception.code, RESULT_MODEL_MISMATCH)
        self.assertIn("型号与实体不符", str(ctx.exception))

    async def test_vendor_argument_is_rejected(self):
        hass = self._hass_with("switch.demo", "on")
        with self.assertRaises(yb_tools.YBToolError) as ctx:
            await yb_tools.async_call_yb_tool(hass, "yb_call_action", {
                "entity_id": "switch.demo", "action": "switch.turn_on",
                "vendor": "demo-vendor",
            })
        self.assertEqual(ctx.exception.code, RESULT_INVALID_PARAMS)

    async def test_action_check_precedes_availability(self):
        hass = self._hass_with("climate.offline", "unavailable")
        with self.assertRaises(yb_tools.YBToolError) as ctx:
            await yb_tools.async_call_yb_tool(hass, "yb_call_action", {
                "entity_id": "climate.offline", "action": "light.turn_on",
            })
        self.assertEqual(ctx.exception.code, RESULT_FORBIDDEN)

    async def test_availability_check_precedes_params(self):
        hass = self._hass_with("switch.offline", "unavailable")
        with self.assertRaises(yb_tools.YBToolError) as ctx:
            await yb_tools.async_call_yb_tool(hass, "yb_call_action", {
                "entity_id": "switch.offline", "action": "switch.turn_on",
                "params": "bad",
            })
        self.assertEqual(ctx.exception.code, RESULT_UNAVAILABLE)

    async def test_parameter_error_carries_4001(self):
        hass = self._hass_with("switch.demo", "on")
        with self.assertRaises(yb_tools.YBToolError) as ctx:
            await yb_tools.async_call_yb_tool(hass, "yb_call_action", {
                "entity_id": "switch.demo", "action": "switch.turn_on",
                "extra": True,
            })
        self.assertEqual(ctx.exception.code, RESULT_INVALID_PARAMS)

    def test_timeout_ms_is_capped_at_10s(self):
        cases = [
            ({}, yb_tools.ACTION_TIMEOUT_SECONDS),
            ({"timeout_ms": 3000}, 3.0),
            ({"timeout_ms": 30000}, 10.0),
            ({"timeout_ms": True}, yb_tools.ACTION_TIMEOUT_SECONDS),
            ({"timeout_ms": -1}, yb_tools.ACTION_TIMEOUT_SECONDS),
        ]
        for arguments, expected in cases:
            with self.subTest(arguments=arguments):
                self.assertEqual(yb_tools._action_timeout(arguments), expected)


class AdapterAlignmentTest(unittest.IsolatedAsyncioTestCase):
    async def test_structured_result_codes(self):
        hass = FakeHass()
        hass.add(FakeState("switch.demo", "on"))
        adapter = HAAssistAdapter(hass)
        ok = await adapter.async_call_tool("yb_list_devices", {})
        self.assertEqual(ok["code"], RESULT_OK)
        self.assertFalse(ok["error"])
        self.assertIn("devices", ok["data"])

        bad = await adapter.async_call_tool("yb_call_action", {
            "entity_id": "bad", "action": "switch.turn_on",
        })
        self.assertEqual(bad["code"], RESULT_ENTITY_NOT_FOUND)
        self.assertTrue(bad["error"])
        self.assertIn("message", bad)

    async def test_integration_auth_failure_flows_through_command_dispatch(self):
        from custom_components.yuanbao_bridge import ha_command
        from test_yb_tools import ConfigEntryAuthFailed

        hass = FakeHass()
        state = hass.add(FakeState("climate.hisense_ac", "off", {
            "hvac_modes": ["off", "cool", "heat"],
        }))
        state.name = "海信空调"

        async def fail_auth(*_args, **_kwargs):
            raise ConfigEntryAuthFailed("Sign in to AIHome again")

        hass.services.async_call = fail_auth
        adapter = HAAssistAdapter(hass)
        push = ha_command.HaCommandPush(
            request_id="req-auth-1",
            type="control",
            biz_data=json.dumps({
                "entity_id": "climate.hisense_ac",
                "action": "climate.set_hvac_mode",
                "params": {"hvac_mode": "heat"},
            }),
            timeout_ms=10000,
        )
        result = await ha_command.async_dispatch(adapter, push)
        self.assertIsNotNone(result)
        self.assertEqual(result.code, RESULT_UNAVAILABLE)
        self.assertIn("登录态已失效", result.message)
        # Protocol 4.9: only code 5001 carries error_kind; 4005 stays empty and
        # the backend maps it from the code alone.
        self.assertEqual(result.biz_data, "")

    async def test_concurrency_limit_returns_4029_without_queueing(self):
        started = asyncio.Event()
        release = asyncio.Event()

        async def slow(_hass, _name, _arguments):
            started.set()
            await release.wait()
            return {}

        adapter = HAAssistAdapter(FakeHass(), max_concurrent_commands=1)
        with patch.object(ha_adapter, "async_call_yb_tool", slow):
            task = asyncio.create_task(adapter.async_call_tool("yb_list_devices", {}))
            await asyncio.wait_for(started.wait(), 1)
            busy = await adapter.async_call_tool("yb_list_devices", {})
            self.assertEqual(busy["code"], RESULT_BUSY)
            release.set()
            await task

    async def test_request_id_replays_first_result(self):
        calls = []

        async def counting(_hass, _name, _arguments):
            calls.append(1)
            return {"devices": []}

        adapter = HAAssistAdapter(FakeHass(), deduplicator=RequestDeduplicator())
        with patch.object(ha_adapter, "async_call_yb_tool", counting):
            first = await adapter.async_call_tool(
                "yb_list_devices", {}, request_id="req-1",
            )
            second = await adapter.async_call_tool(
                "yb_list_devices", {}, request_id="req-1",
            )
        self.assertEqual(first, second)
        self.assertEqual(len(calls), 1)

    async def test_concurrent_request_id_executes_only_once(self):
        started = asyncio.Event()
        release = asyncio.Event()
        calls = []

        async def slow(_hass, _name, _arguments):
            calls.append(1)
            started.set()
            await release.wait()
            return {"devices": []}

        adapter = HAAssistAdapter(FakeHass(), deduplicator=RequestDeduplicator())
        with patch.object(ha_adapter, "async_call_yb_tool", slow):
            first = asyncio.create_task(
                adapter.async_call_tool("yb_list_devices", {}, request_id="req-1")
            )
            await asyncio.wait_for(started.wait(), 1)
            second = asyncio.create_task(
                adapter.async_call_tool("yb_list_devices", {}, request_id="req-1")
            )
            await asyncio.sleep(0)
            self.assertEqual(len(adapter._inflight), 1)
            release.set()
            results = await asyncio.gather(first, second)
        self.assertEqual(len(calls), 1)
        self.assertEqual(results[0], results[1])
        self.assertEqual(adapter._inflight, {})

    async def test_cancelled_waiter_keeps_shared_command(self):
        started = asyncio.Event()
        release = asyncio.Event()
        calls = []

        async def slow(_hass, _name, _arguments):
            calls.append(1)
            started.set()
            await release.wait()
            return {"devices": []}

        adapter = HAAssistAdapter(FakeHass())
        with patch.object(ha_adapter, "async_call_yb_tool", slow):
            first = asyncio.create_task(
                adapter.async_call_tool("yb_list_devices", {}, request_id="req-1")
            )
            await asyncio.wait_for(started.wait(), 1)
            second = asyncio.create_task(
                adapter.async_call_tool("yb_list_devices", {}, request_id="req-1")
            )
            await asyncio.sleep(0)
            second.cancel()
            await asyncio.gather(second, return_exceptions=True)
            release.set()
            result = await first
        self.assertEqual(len(calls), 1)
        self.assertEqual(result["data"], {"devices": []})
        self.assertEqual(adapter._inflight, {})


class ConnectionPolicyTest(unittest.TestCase):
    def test_41102_in_close_and_kickout_tables(self):
        self.assertEqual(classify_close_code(41102), ConnectionAction.CONFLICT)
        self.assertEqual(classify_kickout_status(41102), ConnectionAction.CONFLICT)

    def test_backoff_formula(self):
        cases = [
            ((0, False, 0.5), 0.5),
            ((3, False, 0.5), 4.0),
            ((10, False, 0.5), 30.0),
            ((0, True, 0.5), 30.0),
        ]
        for (attempt, overload, value), expected in cases:
            with self.subTest(attempt=attempt, overload=overload):
                self.assertEqual(
                    reconnect_delay_seconds(
                        attempt, overload=overload, random_value=value,
                    ),
                    expected,
                )

    def test_41102_uses_protocol_message(self):
        client = make_client()
        client.handle_close_code(41102)
        self.assertEqual(client.last_disconnect_reason, CONFLICT_MESSAGE_41102)


class ReportAlignmentTest(unittest.IsolatedAsyncioTestCase):
    async def test_2001_stops_reconnect_and_clears_ticket(self):
        client = make_client()
        self.assertTrue(client.handle_report_code(REPORT_CODE_UNBOUND))
        self.assertEqual(client.status, STATUS_REAUTH_REQUIRED)
        self.assertTrue(client.auth_failed)
        await client.async_reconnect()
        self.assertEqual(client.status, STATUS_REAUTH_REQUIRED)
        await client.stop()

    async def test_other_report_codes_do_not_stop_reconnect(self):
        client = make_client()
        self.assertFalse(client.handle_report_code(0))
        await client.stop()

    def test_online_payload(self):
        payload = json.loads(ha_report.build_online_biz_data(
            "我的家", "2026.11.1", "2.0.0",
            [{"domain": "demo_integration", "version": "0.5.0"}],
        ))
        self.assertEqual(payload["ha_name"], "我的家")
        self.assertEqual(payload["ha_version"], "2026.11.1")
        self.assertEqual(payload["plugin_version"], "2.0.0")
        self.assertEqual(payload["integrations"][0]["domain"], "demo_integration")

    def test_online_payload_defaults_integrations_to_empty_array(self):
        payload = json.loads(ha_report.build_online_biz_data("Home", "1", "1"))
        self.assertEqual(payload["integrations"], [])

    def test_online_payload_limits(self):
        invalid = [
            ("", "1", "1", None),
            ("x" * 129, "1", "1", None),
            ("Home", "v" * 33, "1", None),
            ("Home", "1", "v" * 33, None),
            ("Home", "1", "1", [{"domain": "d" * 600, "version": "1"}]),
        ]
        for name, ha_version, plugin_version, integrations in invalid:
            with self.subTest(name=name[:12], ha_version=ha_version[:12]):
                with self.assertRaises(ha_report.ReportDataError):
                    ha_report.build_online_biz_data(
                        name, ha_version, plugin_version, integrations,
                    )

    def test_logout_payload(self):
        for reason in (
            ha_report.LOGOUT_INTEGRATION_REMOVED,
            ha_report.LOGOUT_USER_LOGOUT,
        ):
            with self.subTest(reason=reason):
                self.assertEqual(
                    json.loads(ha_report.build_logout_biz_data(reason)),
                    {"reason": reason},
                )


if __name__ == "__main__":
    unittest.main()
