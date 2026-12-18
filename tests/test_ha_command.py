"""Regression tests for the A-group ha_bridge command layer."""
from __future__ import annotations

import json
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from custom_components.yuanbao_bridge import ha_command, ha_report, ha_ws_client
from custom_components.yuanbao_bridge.conn_protocol import (
    CMD_HA_COMMAND,
    ConnectionAction,
    CMD_HA_COMMAND_RESULT,
    CMD_HA_REPORT,
    MODULE_HA_BRIDGE,
    PACKAGE_HA_BRIDGE,
)
from custom_components.yuanbao_bridge.const import (
    CONF_ACCESS_TOKEN,
    DOMAIN,
    REPORT_CODE_UNBOUND,
)
from custom_components.yuanbao_bridge.ha_command import (
    BizDataError,
    HaCommandPush,
    HaCommandResultRsp,
)
from custom_components.yuanbao_bridge.result_codes import RESULT_INVALID_PARAMS
from test_ha_ws_client import FakeEntry, FakeHass, make_client


class FakeAdapter:
    def __init__(self, result=None):
        self.result = result or {
            "data": {"devices": []}, "error": False, "code": 0, "message": "",
        }
        self.calls = []

    async def async_call_tool(self, name, arguments, *, request_id=None):
        self.calls.append((name, arguments, request_id))
        return self.result


def control_push(**overrides):
    payload = {
        "request_id": "req-1",
        "type": "control",
        "biz_data": json.dumps({
            "entity_id": "switch.demo", "action": "switch.turn_on",
            "params": {}, "model": "demo.plug.m3",
        }),
        "timeout_ms": 10000,
    }
    payload.update(overrides)
    return HaCommandPush.from_payload(payload)


class ProtocolConstantsTest(unittest.TestCase):
    def test_cmd_and_module_constants(self):
        self.assertEqual(CMD_HA_COMMAND, "ha_command")
        self.assertEqual(CMD_HA_REPORT, "ha_report")
        self.assertEqual(CMD_HA_COMMAND_RESULT, "ha_command_result")
        self.assertEqual(MODULE_HA_BRIDGE, "ha_bridge")
        self.assertEqual(PACKAGE_HA_BRIDGE, "trpc.yuanbao.yuanbao_conn.ha_bridge")


class BizDataCodecTest(unittest.TestCase):
    def test_empty_values_are_accepted(self):
        for raw in ("", "{}", "  {} ", None, b""):
            with self.subTest(raw=raw):
                self.assertEqual(ha_command.decode_biz_data(raw), {})

    def test_object_and_bytes(self):
        self.assertEqual(
            ha_command.decode_biz_data('{"model":"m"}'), {"model": "m"},
        )
        self.assertEqual(
            ha_command.decode_biz_data(b'{"model":"m"}'), {"model": "m"},
        )

    def test_invalid_values(self):
        for raw in ("not-json", "[1,2]", 123, '"a string"'):
            with self.subTest(raw=raw):
                with self.assertRaises(BizDataError):
                    ha_command.decode_biz_data(raw)
        self.assertEqual(ha_command.decode_biz_data("null"), {})

    def test_encode(self):
        self.assertEqual(ha_command.encode_biz_data(None), "{}")
        self.assertEqual(json.loads(ha_command.encode_biz_data({"a": 1})), {"a": 1})


class MessageStructTest(unittest.TestCase):
    def test_push_from_payload(self):
        push = control_push(timeout_ms="5000")
        self.assertEqual(push.request_id, "req-1")
        self.assertEqual(push.timeout_ms, 5000)
        self.assertEqual(push.type, "control")

    def test_result_payloads(self):
        result = ha_command.HaCommandResultReq(
            "req-1", "control", 0, "", '{"devices":[]}', 12,
        )
        self.assertEqual(result.to_payload()["exec_ms"], 12)
        self.assertEqual(result.to_payload()["request_id"], "req-1")
        self.assertEqual(
            HaCommandResultRsp.from_payload({"code": "5000"}).code, 5000,
        )


class DispatcherTest(unittest.IsolatedAsyncioTestCase):
    async def test_list_devices_result(self):
        adapter = FakeAdapter()
        push = HaCommandPush("req-1", "list_devices", "{}", 5000)
        result = await ha_command.async_dispatch(adapter, push)
        self.assertIsNotNone(result)
        self.assertEqual(result.code, 0)
        self.assertEqual(result.request_id, "req-1")
        self.assertEqual(result.type, "list_devices")
        self.assertIn("devices", json.loads(result.biz_data))
        self.assertGreaterEqual(result.exec_ms, 0)
        self.assertEqual(adapter.calls[0][0], "yb_list_devices")
        self.assertEqual(adapter.calls[0][1], {})
        self.assertEqual(adapter.calls[0][2], "req-1")

    async def test_control_arguments(self):
        adapter = FakeAdapter()
        result = await ha_command.async_dispatch(adapter, control_push())
        self.assertEqual(result.code, 0)
        name, arguments, request_id = adapter.calls[0]
        self.assertEqual(name, "yb_call_action")
        self.assertEqual(arguments["model"], "demo.plug.m3")
        self.assertEqual(arguments["timeout_ms"], 10000)
        self.assertEqual(request_id, "req-1")

    async def test_failed_tool_result(self):
        adapter = FakeAdapter({
            "data": {"error": "bad"}, "error": True,
            "code": RESULT_INVALID_PARAMS, "message": "参数错误",
        })
        result = await ha_command.async_dispatch(adapter, control_push())
        self.assertEqual(result.code, RESULT_INVALID_PARAMS)
        self.assertEqual(result.message, "参数错误")
        self.assertEqual(result.biz_data, "")

    async def test_rename_arguments_and_result(self):
        adapter = FakeAdapter({
            "data": {"ha_name": "爸妈家"}, "error": False, "code": 0, "message": "",
        })
        push = HaCommandPush(
            "req-rename", "rename", '{"ha_name":"爸妈家"}', 5000,
        )
        result = await ha_command.async_dispatch(adapter, push)
        self.assertEqual(
            adapter.calls, [("yb_rename_ha", {"ha_name": "爸妈家"}, "req-rename")],
        )
        self.assertEqual(result.type, "rename")
        self.assertEqual(result.code, 0)
        self.assertEqual(json.loads(result.biz_data), {"ha_name": "爸妈家"})

    async def test_rename_failure_has_empty_biz_data(self):
        adapter = FakeAdapter({
            "data": {"error": "x"}, "error": True,
            "code": RESULT_INVALID_PARAMS, "message": "ha_name 不能超过 128 个字符",
        })
        push = HaCommandPush("req-rename", "rename", '{"ha_name":""}', 5000)
        result = await ha_command.async_dispatch(adapter, push)
        self.assertEqual(result.code, RESULT_INVALID_PARAMS)
        self.assertEqual(result.message, "ha_name 不能超过 128 个字符")
        self.assertEqual(result.biz_data, "")

    async def test_rename_invalid_biz_data_does_not_reply(self):
        adapter = FakeAdapter()
        push = HaCommandPush("req-rename", "rename", "not-json", 5000)
        self.assertIsNone(await ha_command.async_dispatch(adapter, push))
        self.assertEqual(adapter.calls, [])

    async def test_unknown_type_does_not_reply(self):
        adapter = FakeAdapter()
        push = HaCommandPush("req-1", "unknown", "{}", 5000)
        self.assertIsNone(await ha_command.async_dispatch(adapter, push))
        self.assertEqual(adapter.calls, [])

    async def test_expired_push_is_dropped(self):
        adapter = FakeAdapter()
        self.assertIsNone(
            await ha_command.async_dispatch(
                adapter, control_push(timeout_ms=5000), elapsed_ms=5000,
            )
        )
        self.assertEqual(adapter.calls, [])

    async def test_non_positive_timeout_ms_uses_default(self):
        for raw in ({}, {"timeout_ms": 0}, {"timeout_ms": -1}, {"timeout_ms": None}):
            with self.subTest(raw=raw):
                payload = {
                    "request_id": "req-1", "type": "list_devices", "biz_data": "{}",
                }
                payload.update(raw)
                push = HaCommandPush.from_payload(payload)
                self.assertEqual(push.timeout_ms, ha_command.DEFAULT_TIMEOUT_MS)

    async def test_zero_timeout_ms_push_still_dispatches(self):
        adapter = FakeAdapter()
        result = await ha_command.async_dispatch(
            adapter, control_push(timeout_ms=0), elapsed_ms=0.0,
        )
        self.assertIsNotNone(result)
        self.assertEqual(len(adapter.calls), 1)
        self.assertEqual(
            adapter.calls[0][1]["timeout_ms"], ha_command.DEFAULT_TIMEOUT_MS,
        )

    async def test_invalid_biz_data_does_not_reply(self):
        adapter = FakeAdapter()
        push = HaCommandPush("req-1", "control", "not-json", 5000)
        self.assertIsNone(await ha_command.async_dispatch(adapter, push))
        self.assertEqual(adapter.calls, [])


class RetryPolicyTest(unittest.TestCase):
    def test_result_retry_delays(self):
        self.assertEqual(ha_command.result_retry_delays(10000), [1.0, 2.0])
        self.assertEqual(ha_command.result_retry_delays(2500), [1.0])
        self.assertEqual(ha_command.result_retry_delays(500), [])

    def test_should_retry_result(self):
        self.assertTrue(ha_command.should_retry_result(None))
        self.assertTrue(
            ha_command.should_retry_result(HaCommandResultRsp(5000, "err"))
        )
        self.assertFalse(
            ha_command.should_retry_result(HaCommandResultRsp(0, ""))
        )
        self.assertFalse(
            ha_command.should_retry_result(HaCommandResultRsp(1001, "bad"))
        )

    def test_report_retry_delay(self):
        cases = [
            ((0, "online", 0), None),
            ((1001, "online", 0), None),
            ((2001, "online", 0), None),
            ((4290, "online", 0), 60.0),
            ((2010, "online", 0), 1800.0),
            ((5000, "update", 0), 5.0),
            ((5000, "update", 1), None),
            ((5000, "logout", 0), None),
            ((5000, "online", 0), 5.0),
            ((5000, "online", 10), 300.0),
            ((9999, "online", 0), None),
        ]
        for (code, report_type, attempt), expected in cases:
            with self.subTest(code=code, type=report_type, attempt=attempt):
                self.assertEqual(
                    ha_report.report_retry_delay(code, report_type, attempt),
                    expected,
                )


class IntegrationCollectionTest(unittest.TestCase):
    def test_collect_integrations(self):
        entries = [
            SimpleNamespace(domain="z_integration", version="3"),
            SimpleNamespace(domain="a_integration", version="1"),
            SimpleNamespace(domain=DOMAIN, version="9"),
            SimpleNamespace(domain="a_integration", version="2"),
        ]
        hass = SimpleNamespace(
            config_entries=SimpleNamespace(async_entries=lambda: entries),
        )
        self.assertEqual(
            ha_report.collect_integrations(hass),
            [
                {"domain": "a_integration", "version": "2"},
                {"domain": "z_integration", "version": "3"},
            ],
        )

    def test_collect_integrations_without_registry(self):
        self.assertEqual(ha_report.collect_integrations(object()), [])

    def test_collect_integrations_respects_byte_limit(self):
        entries = [
            SimpleNamespace(domain=f"integration_{'x' * 40}_{i}", version="1")
            for i in range(30)
        ]
        hass = SimpleNamespace(
            config_entries=SimpleNamespace(async_entries=lambda: entries),
        )
        items = ha_report.collect_integrations(hass)
        self.assertLess(
            len(json.dumps(items, ensure_ascii=False).encode("utf-8")),
            ha_report.MAX_INTEGRATIONS_BYTES + 1,
        )


class LifecycleTest(unittest.IsolatedAsyncioTestCase):
    async def test_2001_clears_config_entry(self):
        entry = FakeEntry({CONF_ACCESS_TOKEN: "formal-token"})
        client = make_client(hass=FakeHass(), entry=entry)
        self.assertTrue(client.handle_report_code(REPORT_CODE_UNBOUND))
        self.assertEqual(entry.data, {})
        await client.stop()

    def test_mark_logout(self):
        client = make_client()
        self.assertIsNone(client.pending_logout_biz_data)
        client.mark_logout('{"reason":"integration_removed"}')
        self.assertEqual(
            client.pending_logout_biz_data, '{"reason":"integration_removed"}',
        )

    async def test_remove_entry_queues_logout(self):
        from custom_components.yuanbao_bridge import async_remove_entry

        client = make_client()
        hass = SimpleNamespace(data={DOMAIN: {"entry-1": client}})
        entry = SimpleNamespace(entry_id="entry-1")
        await async_remove_entry(hass, entry)
        self.assertEqual(
            json.loads(hass.data[DOMAIN]["logout_biz_data"]),
            {"reason": "integration_removed"},
        )
        self.assertEqual(
            client.pending_logout_biz_data,
            hass.data[DOMAIN]["logout_biz_data"],
        )

    async def test_scheduled_refresh_keeps_connection(self):
        client = make_client(
            gateway_url="wss://example.invalid/ws", protocol_ready=True,
        )
        refreshed = {
            "token": "new-token",
            "expires_at": int(time.time()) + 100000,
        }
        with patch.object(
            ha_ws_client, "async_refresh_token", new=AsyncMock(return_value=refreshed),
        ), patch.object(client, "_schedule_refresh"), \
             patch.object(client, "async_reconnect", new_callable=AsyncMock) as reconnect:
            await client._async_refresh_ticket_now()
        reconnect.assert_not_awaited()
        self.assertEqual(client.last_error, "票据已刷新")
        self.assertFalse(client._reconnect_after_refresh)

    async def test_auth_failure_refresh_reconnects(self):
        hass = FakeHass()
        client = make_client(
            hass=hass,
            gateway_url="wss://example.invalid/ws",
            protocol_ready=True,
        )
        refreshed = {
            "token": "new-token",
            "expires_at": int(time.time()) + 100000,
        }
        with patch.object(
            ha_ws_client, "async_refresh_token", new=AsyncMock(return_value=refreshed),
        ), patch.object(client, "_schedule_refresh"), \
             patch.object(client, "async_reconnect", new_callable=AsyncMock) as reconnect:
            action = client.handle_close_code(41104, "token expired")
            self.assertEqual(action, ConnectionAction.REFRESH_TOKEN)
            await hass.tasks[0]
        reconnect.assert_awaited_once()
        self.assertFalse(client._reconnect_after_refresh)

    def test_request_store_path(self):
        from custom_components.yuanbao_bridge import _request_store_path

        hass = SimpleNamespace(
            config=SimpleNamespace(path=lambda name: f"/config/{name}"),
        )
        self.assertEqual(
            _request_store_path(hass), "/config/.yuanbao_bridge_requests.json",
        )
        self.assertIsNone(_request_store_path(object()))


if __name__ == "__main__":
    unittest.main()
