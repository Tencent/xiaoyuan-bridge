import asyncio
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from websockets.exceptions import ConnectionClosed
from websockets.frames import Close

from custom_components.yuanbao_bridge import const, pb_codec, ws_transport
from custom_components.yuanbao_bridge.conn_protocol import (
    CMD_AUTH_BIND,
    CMD_HA_COMMAND,
    CMD_HA_COMMAND_RESULT,
    CMD_HA_REPORT,
    CMD_KICKOUT,
    CMD_TYPE_PUSH,
    CMD_TYPE_PUSH_ACK,
    CMD_TYPE_REQUEST,
    CMD_TYPE_RESPONSE,
    MODULE_CONN_ACCESS,
    MODULE_HA_BRIDGE,
    ConnectionAction,
    build_head,
)
from custom_components.yuanbao_bridge.const import (
    ACCOUNT_INSTANCE_ID,
    CONF_ACCESS_TOKEN,
    CONF_USER_ID,
    HA_APP_BUNDLE_ID,
    HA_WS_APP_BUNDLE_ID,
    HA_WS_INSTANCE_ID,
    HA_WS_PACKAGE_TYPE,
    PLUGIN_VERSION,
    STATUS_WAITING_GATEWAY,
)
from custom_components.yuanbao_bridge.ha_ws_client import (
    REQUIRED_GATEWAY_PARAMS,
    HaBridgeClient,
    default_ws_config,
)
from custom_components.yuanbao_bridge.pb import (
    conn_common_pb2,
    ha_command_pb2,
    ha_command_result_pb2,
    ha_report_pb2,
)
from custom_components.yuanbao_bridge.ws_transport import HaWsTransport

CONFIG = {
    "url": "wss://gateway.example/wss/connection",
    "instance_id": "24",
    "app_bundle_id": "ha-plugin",
    "env_name": "test-env",
    "bind_mode": 0,
}


def closed_with(code: int) -> ConnectionClosed:
    return ConnectionClosed(Close(code, "test"), None)


async def run_retry_loop(transport, outcomes) -> list[float]:
    delays: list[float] = []
    index = 0

    async def fake_connect_once() -> bool:
        nonlocal index
        outcome = outcomes[index]
        index += 1
        if isinstance(outcome, BaseException):
            raise outcome
        return bool(outcome)

    async def fake_wait_retry(delay: float) -> None:
        delays.append(delay)
        if len(delays) >= len(outcomes):
            transport._stopping = True

    with patch.object(transport, "_connect_once", new=fake_connect_once), \
            patch.object(transport, "_wait_retry", new=fake_wait_retry), \
            patch.object(ws_transport.random, "random", return_value=1.0):
        await transport.async_run()
    return delays


class FakeWebSocket:
    def __init__(self):
        self.sent = []
        self._queue = asyncio.Queue()
        self.closed = False

    async def send(self, raw):
        self.sent.append(raw)

    async def recv(self):
        return await self._queue.get()

    def feed(self, raw):
        self._queue.put_nowait(raw)

    def __aiter__(self):
        return self

    async def __anext__(self):
        raw = await self._queue.get()
        if raw is None:
            raise StopAsyncIteration
        return raw

    async def close(self):
        self.closed = True
        self._queue.put_nowait(None)


class FakeConnect:
    def __init__(self, ws):
        self.ws = ws
        self.url = None
        self.kwargs = None

    def __call__(self, url, **kwargs):
        self.url = url
        self.kwargs = kwargs
        return self

    async def __aenter__(self):
        return self.ws

    async def __aexit__(self, *exc):
        return False


class FakeAdapter:
    async def async_call_tool(self, name, arguments, *, request_id=None):
        return {"data": {"devices": []}, "error": False, "code": 0, "message": ""}


class FakeClient:
    def __init__(self):
        self.auth_failed = False
        self.adapter = FakeAdapter()
        self.hass = SimpleNamespace(
            config=SimpleNamespace(location_name="Test HA")
        )
        self.entry = SimpleNamespace(
            data={CONF_ACCESS_TOKEN: "formal-token", CONF_USER_ID: "user-1234"}
        )
        self.device_id = "d" * 36
        self.commands = []
        self.report_codes = []
        self.kickouts = []
        self.close_codes = []
        self.pending_logout_biz_data = None
        self.logout_cleared = False

    def mark_logout(self, biz_data):
        self.pending_logout_biz_data = biz_data

    def clear_logout_credentials(self):
        self.pending_logout_biz_data = None
        self.logout_cleared = True

    def handle_auth_code(self, code, reason=""):
        if code == 0:
            return ConnectionAction.CONNECTED
        return ConnectionAction.STOP

    def handle_report_code(self, code):
        self.report_codes.append(code)
        return False

    def handle_kickout_status(self, status, reason=""):
        self.kickouts.append(status)
        return ConnectionAction.CONFLICT

    def handle_close_code(self, code, reason=""):
        self.close_codes.append(code)
        return ConnectionAction.RECONNECT

    def record_command(self, push, result, started):
        self.commands.append((push, result))


class WsTransportTest(unittest.IsolatedAsyncioTestCase):
    async def test_first_frames_are_auth_bind_and_online(self):
        ws = FakeWebSocket()
        auth_rsp = pb_codec.encode_conn_msg(
            build_head(
                CMD_AUTH_BIND, MODULE_CONN_ACCESS, 1,
                cmd_type=CMD_TYPE_RESPONSE,
            ),
            conn_common_pb2.AuthBindRsp(code=0).SerializeToString(),
        )
        ws.feed(auth_rsp)
        ws.feed(None)
        connect = FakeConnect(ws)
        transport = HaWsTransport(FakeClient(), CONFIG, connect_factory=connect)
        try:
            await transport._connect_once()
        finally:
            await transport._cleanup_session()

        self.assertEqual(connect.url, CONFIG["url"])
        self.assertIsNone(connect.kwargs.get("ping_interval"))
        first, body = pb_codec.decode_conn_msg(ws.sent[0])
        self.assertEqual(first.cmd, CMD_AUTH_BIND)
        self.assertEqual(first.module, MODULE_CONN_ACCESS)
        self.assertEqual(first.cmd_type, CMD_TYPE_REQUEST)
        bind = conn_common_pb2.AuthBindReq.FromString(body)
        self.assertEqual(bind.biz_id, "homeAssistant")
        self.assertEqual(bind.auth_info.product, "bot")
        self.assertEqual(bind.device_info.app_version, PLUGIN_VERSION)

        second, online_body = pb_codec.decode_conn_msg(ws.sent[1])
        self.assertEqual(second.cmd, CMD_HA_REPORT)
        report = ha_report_pb2.HaReportReq.FromString(online_body)
        self.assertEqual(report.type, "online")
        self.assertIn("ha_name", report.biz_data)

    async def test_push_ack_sent_before_result_reply(self):
        ws = FakeWebSocket()
        client = FakeClient()
        transport = HaWsTransport(
            client, CONFIG, connect_factory=FakeConnect(ws)
        )
        push_body = ha_command_pb2.HaCommandPush(
            request_id="r-1", type="list_devices", biz_data="{}",
            timeout_ms=5000,
        ).SerializeToString()
        head = build_head(
            CMD_HA_COMMAND, MODULE_HA_BRIDGE, 5,
            cmd_type=CMD_TYPE_PUSH, msg_id="m-5", need_ack=True,
        )
        with patch.object(ws_transport, "WS_RESPONSE_TIMEOUT_SECONDS", 0.02), \
                patch.object(ws_transport, "result_retry_delays", return_value=[]):
            await transport._handle_push(ws, head, push_body, time.monotonic())
            await asyncio.gather(*list(transport._tasks))

        self.assertEqual(len(ws.sent), 2)
        ack, _ = pb_codec.decode_conn_msg(ws.sent[0])
        self.assertEqual(ack.cmd_type, CMD_TYPE_PUSH_ACK)
        self.assertEqual(ack.msg_id, "m-5")
        result_head, result_body = pb_codec.decode_conn_msg(ws.sent[1])
        self.assertEqual(result_head.cmd, CMD_HA_COMMAND_RESULT)
        result = ha_command_result_pb2.HaCommandResultReq.FromString(result_body)
        self.assertEqual(result.request_id, "r-1")
        self.assertEqual(len(client.commands), 1)

    async def test_elapsed_ms_is_passed_to_dispatch(self):
        ws = FakeWebSocket()
        client = FakeClient()
        transport = HaWsTransport(
            client, CONFIG, connect_factory=FakeConnect(ws)
        )
        push_body = ha_command_pb2.HaCommandPush(
            request_id="r-1", type="list_devices", biz_data="{}",
            timeout_ms=5000,
        ).SerializeToString()
        head = build_head(
            CMD_HA_COMMAND, MODULE_HA_BRIDGE, 5, cmd_type=CMD_TYPE_PUSH
        )
        stale = time.monotonic() - 0.25
        dispatch = AsyncMock(return_value=None)
        with patch.object(ws_transport, "async_dispatch", new=dispatch):
            await transport._handle_push(ws, head, push_body, stale)
            await asyncio.gather(*list(transport._tasks))
        self.assertGreaterEqual(dispatch.await_args.kwargs["elapsed_ms"], 250)

    async def test_stale_push_is_dropped_without_result(self):
        ws = FakeWebSocket()
        client = FakeClient()
        transport = HaWsTransport(
            client, CONFIG, connect_factory=FakeConnect(ws)
        )
        push_body = ha_command_pb2.HaCommandPush(
            request_id="r-1", type="list_devices", biz_data="{}",
            timeout_ms=5000,
        ).SerializeToString()
        head = build_head(
            CMD_HA_COMMAND, MODULE_HA_BRIDGE, 5,
            cmd_type=CMD_TYPE_PUSH, msg_id="m-5", need_ack=True,
        )
        stale = time.monotonic() - 10.0
        await transport._handle_push(ws, head, push_body, stale)
        await asyncio.gather(*list(transport._tasks))
        self.assertEqual(len(ws.sent), 1)
        ack, _ = pb_codec.decode_conn_msg(ws.sent[0])
        self.assertEqual(ack.cmd_type, CMD_TYPE_PUSH_ACK)
        self.assertIsNone(client.commands[0][1])

    async def test_kickout_closes_session(self):
        ws = FakeWebSocket()
        client = FakeClient()
        transport = HaWsTransport(
            client, CONFIG, connect_factory=FakeConnect(ws)
        )
        head = build_head(
            CMD_KICKOUT, MODULE_CONN_ACCESS, 6, cmd_type=CMD_TYPE_PUSH
        )
        body = conn_common_pb2.KickoutMsg(
            status=4014, reason="other device"
        ).SerializeToString()
        await transport._handle_push(ws, head, body, time.monotonic())
        await asyncio.gather(*list(transport._tasks))
        self.assertEqual(client.kickouts, [4014])
        self.assertTrue(ws.closed)

    async def test_overload_close_code_enforces_min_delay(self):
        for code in (50503, 51002):
            with self.subTest(code=code):
                transport = HaWsTransport(
                    FakeClient(), CONFIG,
                    connect_factory=FakeConnect(FakeWebSocket()),
                )
                delays = await run_retry_loop(transport, [closed_with(code)])
                self.assertGreaterEqual(delays[0], 30.0)

    async def test_normal_close_code_uses_exponential_backoff(self):
        transport = HaWsTransport(
            FakeClient(), CONFIG,
            connect_factory=FakeConnect(FakeWebSocket()),
        )
        delays = await run_retry_loop(transport, [closed_with(1000)] * 3)
        self.assertEqual(delays, [1.0, 2.0, 4.0])

    async def test_short_session_does_not_reset_backoff(self):
        transport = HaWsTransport(
            FakeClient(), CONFIG,
            connect_factory=FakeConnect(FakeWebSocket()),
        )
        delays = await run_retry_loop(transport, [False, False, False])
        self.assertEqual(delays, [1.0, 2.0, 4.0])

    async def test_stable_session_resets_backoff(self):
        transport = HaWsTransport(
            FakeClient(), CONFIG,
            connect_factory=FakeConnect(FakeWebSocket()),
        )
        delays = await run_retry_loop(
            transport, [closed_with(1000), closed_with(1000), True]
        )
        self.assertEqual(delays, [1.0, 2.0, 1.0])

    async def test_force_reconnect_wakes_backoff_and_closes_socket(self):
        ws = FakeWebSocket()
        transport = HaWsTransport(
            FakeClient(), CONFIG, connect_factory=FakeConnect(ws)
        )
        transport._ws = ws
        wake = asyncio.Event()
        transport._retry_wake = wake
        await transport.async_force_reconnect()
        self.assertTrue(ws.closed)
        self.assertTrue(wake.is_set())

    async def test_wait_retry_can_be_woken_and_clears_handle(self):
        transport = HaWsTransport(
            FakeClient(), CONFIG,
            connect_factory=FakeConnect(FakeWebSocket()),
        )
        task = asyncio.create_task(transport._wait_retry(60.0))
        await asyncio.sleep(0)
        wake = transport._retry_wake
        self.assertIsNotNone(wake)
        wake.set()
        await asyncio.wait_for(task, 1.0)
        self.assertIsNone(transport._retry_wake)

    async def test_result_retry_budget_starts_at_receive_time(self):
        ws = FakeWebSocket()
        transport = HaWsTransport(
            FakeClient(), CONFIG, connect_factory=FakeConnect(ws)
        )
        push = SimpleNamespace(timeout_ms=5000)
        result = SimpleNamespace(
            to_payload=lambda: {"request_id": "r1", "code": 0, "message": ""}
        )
        stale = time.monotonic() - 4.9
        budgets = []

        def fake_delays(remaining_ms):
            budgets.append(remaining_ms)
            return []

        with patch.object(
            ws_transport, "result_retry_delays", side_effect=fake_delays
        ), patch.object(ws_transport, "WS_RESPONSE_TIMEOUT_SECONDS", 0.02):
            await transport._send_result(ws, push, result, stale)
        self.assertEqual(len(budgets), 1)
        self.assertLess(budgets[0], 1000)
        self.assertGreater(budgets[0], 0)

    async def test_pending_logout_is_sent_and_credentials_cleared(self):
        ws = FakeWebSocket()
        client = FakeClient()
        client.mark_logout('{"reason": "integration_removed"}')
        transport = HaWsTransport(
            client, CONFIG, connect_factory=FakeConnect(ws)
        )
        rsp_body = ha_report_pb2.HaReportRsp(code=0).SerializeToString()

        async def confirmed(_ws, head, body):
            await _ws.send(pb_codec.encode_conn_msg(head, body))
            return None, rsp_body

        with patch.object(transport, "_send_and_wait", new=confirmed):
            await transport._send_pending_logout(ws)
        self.assertEqual(len(ws.sent), 1)
        head, body = pb_codec.decode_conn_msg(ws.sent[0])
        self.assertEqual(head.cmd, CMD_HA_REPORT)
        report = ha_report_pb2.HaReportReq.FromString(body)
        self.assertEqual(report.type, "logout")
        self.assertEqual(report.biz_data, '{"reason": "integration_removed"}')
        self.assertTrue(client.logout_cleared)
        self.assertIsNone(client.pending_logout_biz_data)

    async def test_pending_logout_keeps_credentials_without_confirmation(self):
        cases = (
            ("timeout", None),
            ("rejected", ha_report_pb2.HaReportRsp(code=5000).SerializeToString()),
            ("invalid_body", b"\xff\xff\xff"),
        )
        for label, rsp_body in cases:
            with self.subTest(case=label):
                ws = FakeWebSocket()
                client = FakeClient()
                client.mark_logout('{"reason": "integration_removed"}')
                transport = HaWsTransport(
                    client, CONFIG, connect_factory=FakeConnect(ws)
                )
                reply = None if rsp_body is None else (None, rsp_body)

                async def answered(_ws, head, body, reply=reply):
                    await _ws.send(pb_codec.encode_conn_msg(head, body))
                    return reply

                with patch.object(transport, "_send_and_wait", new=answered):
                    await transport._send_pending_logout(ws)
                self.assertFalse(client.logout_cleared)
                self.assertEqual(
                    client.pending_logout_biz_data,
                    '{"reason": "integration_removed"}',
                )

    async def test_connect_once_spawns_pending_logout(self):
        ws = FakeWebSocket()
        auth_rsp = pb_codec.encode_conn_msg(
            build_head(
                CMD_AUTH_BIND, MODULE_CONN_ACCESS, 1,
                cmd_type=CMD_TYPE_RESPONSE,
            ),
            conn_common_pb2.AuthBindRsp(code=0).SerializeToString(),
        )
        ws.feed(auth_rsp)
        ws.feed(None)
        transport = HaWsTransport(
            FakeClient(), CONFIG, connect_factory=FakeConnect(ws)
        )
        logout = AsyncMock()
        with patch.object(transport, "_send_pending_logout", new=logout):
            await transport._connect_once()
            await asyncio.sleep(0)
        logout.assert_awaited_once()
        await transport._cleanup_session()

    def test_report_rsp_4290_schedules_online_retry(self):
        ws = FakeWebSocket()
        transport = HaWsTransport(
            FakeClient(), CONFIG, connect_factory=FakeConnect(ws)
        )
        body = ha_report_pb2.HaReportRsp(code=4290).SerializeToString()
        spawned = []

        def capture(coroutine):
            coroutine.close()
            spawned.append(coroutine)

        with patch.object(transport, "_spawn_report_task", side_effect=capture):
            transport._handle_report_rsp(ws, body)
        self.assertEqual(len(spawned), 1)
        self.assertEqual(transport._online_attempt, 1)

    def test_report_rsp_success_resets_attempt(self):
        ws = FakeWebSocket()
        transport = HaWsTransport(
            FakeClient(), CONFIG, connect_factory=FakeConnect(ws)
        )
        transport._online_attempt = 3
        body = ha_report_pb2.HaReportRsp(code=0).SerializeToString()
        transport._handle_report_rsp(ws, body)
        self.assertEqual(transport._online_attempt, 0)

    def test_report_rsp_2001_stops_loop(self):
        ws = FakeWebSocket()
        client = FakeClient()
        transport = HaWsTransport(
            client, CONFIG, connect_factory=FakeConnect(ws)
        )
        body = ha_report_pb2.HaReportRsp(code=2001).SerializeToString()
        with patch.object(client, "handle_report_code", return_value=True):
            transport._handle_report_rsp(ws, body)
        self.assertTrue(transport._stopping)

    async def test_report_rsp_2001_closes_session(self):
        ws = FakeWebSocket()
        client = FakeClient()
        transport = HaWsTransport(
            client, CONFIG, connect_factory=FakeConnect(ws)
        )
        head = build_head(
            CMD_HA_REPORT, MODULE_HA_BRIDGE, 1,
            cmd_type=CMD_TYPE_RESPONSE, msg_id="m-1",
        )
        body = ha_report_pb2.HaReportRsp(code=2001).SerializeToString()
        raw = pb_codec.encode_conn_msg(head, body)
        with patch.object(client, "handle_report_code", return_value=True):
            await transport._dispatch_frame(ws, raw)
        self.assertTrue(transport._stopping)
        self.assertTrue(ws.closed)

    async def test_auth_bind_rejects_unexpected_response_head(self):
        heads = (
            build_head(CMD_AUTH_BIND, MODULE_CONN_ACCESS, 1, cmd_type=CMD_TYPE_PUSH),
            build_head(
                CMD_HA_REPORT, MODULE_HA_BRIDGE, 1, cmd_type=CMD_TYPE_RESPONSE,
            ),
        )
        for head in heads:
            with self.subTest(cmd_type=head.cmd_type, cmd=head.cmd):
                ws = FakeWebSocket()
                ws.feed(pb_codec.encode_conn_msg(
                    head,
                    conn_common_pb2.AuthBindRsp(code=0).SerializeToString(),
                ))
                transport = HaWsTransport(
                    FakeClient(), CONFIG, connect_factory=FakeConnect(ws)
                )
                self.assertFalse(await transport._authenticate(ws))

    async def test_auth_bind_rejects_invalid_frame(self):
        ws = FakeWebSocket()
        ws.feed(b"\xff\xff\xff")
        transport = HaWsTransport(
            FakeClient(), CONFIG, connect_factory=FakeConnect(ws)
        )
        self.assertFalse(await transport._authenticate(ws))

    async def test_dispatch_frame_avoids_double_handling(self):
        ws = FakeWebSocket()
        client = FakeClient()
        transport = HaWsTransport(
            client, CONFIG, connect_factory=FakeConnect(ws)
        )
        head = build_head(
            CMD_HA_REPORT, MODULE_HA_BRIDGE, 1,
            cmd_type=CMD_TYPE_RESPONSE, msg_id="m-1",
        )
        body = ha_report_pb2.HaReportRsp(code=0).SerializeToString()
        future = asyncio.get_running_loop().create_future()
        transport._pending["m-1"] = future
        raw = pb_codec.encode_conn_msg(head, body)
        await transport._dispatch_frame(ws, raw)
        self.assertTrue(future.done())
        self.assertEqual(client.report_codes, [])
        with patch.object(transport, "_handle_report_rsp") as handler:
            await transport._dispatch_frame(ws, raw)
        handler.assert_called_once()

    async def test_client_waits_without_gateway_params(self):
        client = HaBridgeClient(
            SimpleNamespace(config_entries=None),
            SimpleNamespace(data={}),
            object(),
            gateway_url="wss://gateway.example",
            protocol_ready=True,
            token="t",
            user_id="u",
            device_id="d",
            transport_config={"url": "wss://gateway.example"},
        )
        try:
            await client.start()
            self.assertEqual(client.status, STATUS_WAITING_GATEWAY)
            self.assertIn("instance_id", client.last_error)
        finally:
            await client.stop()

    def test_default_instance_id_matches_account_header(self):
        self.assertEqual(HA_WS_INSTANCE_ID, ACCOUNT_INSTANCE_ID)
        self.assertEqual(
            default_ws_config("wss://gateway.example")["instance_id"],
            ACCOUNT_INSTANCE_ID,
        )

    def test_default_app_bundle_id_is_fixed_package_name(self):
        self.assertEqual(HA_WS_APP_BUNDLE_ID, HA_APP_BUNDLE_ID)
        self.assertNotEqual(HA_WS_APP_BUNDLE_ID, PLUGIN_VERSION)
        self.assertEqual(
            default_ws_config("wss://gateway.example")["app_bundle_id"],
            HA_APP_BUNDLE_ID,
        )

    def test_default_config_has_package_type(self):
        self.assertIn(HA_WS_PACKAGE_TYPE, ("dev", "release", "pre"))
        self.assertEqual(
            default_ws_config("wss://gateway.example")["package_type"],
            HA_WS_PACKAGE_TYPE,
        )

    def test_dev_override_priority_and_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(const._load_file_settings(root), {})

            (root / const.ENDPOINTS_FILENAME).write_text("{not-json", encoding="utf-8")
            self.assertEqual(const._load_file_settings(root), {})

            (root / const.ENDPOINTS_FILENAME).write_text(
                json.dumps({
                    "YB_ACCOUNT_BASE_URL": "https://prod.example",
                    "YB_HA_WS_GATEWAY_URL": "wss://prod.example/wss/connection",
                    "YB_HA_WS_PACKAGE_TYPE": "release",
                }),
                encoding="utf-8",
            )
            (root / const.DEV_OVERRIDE_FILENAME).write_text(
                json.dumps({
                    "YB_ACCOUNT_BASE_URL": "https://override.example",
                    "YB_HA_WS_PACKAGE_TYPE": "dev",
                }),
                encoding="utf-8",
            )
            merged = const._load_file_settings(root)
            self.assertEqual(
                const._setting("YB_ACCOUNT_BASE_URL", "https://default.example", merged),
                "https://override.example",
            )
            self.assertEqual(
                const._setting("YB_HA_WS_GATEWAY_URL", "wss://default.example", merged),
                "wss://prod.example/wss/connection",
            )
            self.assertEqual(
                const._setting("YB_ROUTE_ENV", "", merged),
                "",
            )
            with patch.dict(os.environ, {"YB_ACCOUNT_BASE_URL": "https://env.example"}):
                self.assertEqual(
                    const._setting("YB_ACCOUNT_BASE_URL", "https://default.example", merged),
                    "https://env.example",
                )

    def test_default_config_has_all_required_gateway_params(self):
        config = default_ws_config("wss://gateway.example")
        self.assertEqual(
            [key for key in REQUIRED_GATEWAY_PARAMS if not config.get(key)],
            [],
        )

    def test_plugin_version_comes_from_manifest(self):
        manifest = json.loads(
            Path(const.__file__).with_name("manifest.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(PLUGIN_VERSION, str(manifest["version"]))
        self.assertTrue(PLUGIN_VERSION)

    def test_plugin_version_tracks_manifest_updates(self):
        with patch.object(
            const.Path, "read_text", return_value='{"version": "9.9.9"}'
        ):
            self.assertEqual(const._read_plugin_version(), "9.9.9")

    def test_bot_version_uses_ha_core_version(self):
        transport = HaWsTransport(
            FakeClient(), CONFIG,
            connect_factory=FakeConnect(FakeWebSocket()),
        )
        with patch.object(
            ws_transport, "get_ha_version", return_value="2026.11.0"
        ):
            info = transport._identity().to_payload()["device_info"]
        self.assertEqual(info["bot_version"], "2026.11.0")
        self.assertEqual(info["app_version"], PLUGIN_VERSION)
        self.assertNotEqual(info["bot_version"], PLUGIN_VERSION)

    def test_os_version_uses_haos_version(self):
        transport = HaWsTransport(
            FakeClient(), CONFIG,
            connect_factory=FakeConnect(FakeWebSocket()),
        )
        with patch.object(
            ws_transport, "get_haos_version", return_value="13.1"
        ) as haos:
            info = transport._identity().to_payload()["device_info"]
        self.assertEqual(info["os_version"], "13.1")
        haos.assert_called_once_with(transport._client.hass)

    def _ready_transport(self, client=None):
        ws = FakeWebSocket()
        client = client or FakeClient()
        transport = HaWsTransport(client, CONFIG, connect_factory=FakeConnect(ws))
        transport._ws = ws
        transport._session_ready = True
        transport._reported_ha_name = "Test HA"
        return transport, client, ws

    @staticmethod
    def _reply_with(*codes):
        replies = list(codes)

        async def answered(_ws, head, body):
            await _ws.send(pb_codec.encode_conn_msg(head, body))
            code = replies.pop(0)
            if code is None:
                return None
            return None, ha_report_pb2.HaReportRsp(code=code).SerializeToString()

        return answered

    async def test_online_records_reported_ha_name(self):
        transport, _client, ws = self._ready_transport()
        transport._reported_ha_name = None
        await transport._send_online(ws)
        self.assertEqual(transport._reported_ha_name, "Test HA")

    async def test_update_skipped_before_online_or_without_name_change(self):
        transport, client, _ws = self._ready_transport()
        self.assertFalse(transport.schedule_update_report())
        transport._session_ready = False
        client.hass.config.location_name = "爸妈家"
        self.assertFalse(transport.schedule_update_report())
        transport._session_ready = True
        transport._ws = None
        self.assertFalse(transport.schedule_update_report())
        self.assertEqual(transport._report_tasks, set())

    async def test_name_change_sends_full_update_report(self):
        transport, client, ws = self._ready_transport()
        client.hass.config.location_name = "爸妈家"
        with patch.object(transport, "_send_and_wait", new=self._reply_with(0)), \
                patch.object(ws_transport, "get_ha_version", return_value="2026.11.1"):
            self.assertTrue(transport.schedule_update_report())
            await asyncio.gather(*list(transport._report_tasks))
        self.assertEqual(len(ws.sent), 1)
        head, body = pb_codec.decode_conn_msg(ws.sent[0])
        self.assertEqual(head.cmd, CMD_HA_REPORT)
        report = ha_report_pb2.HaReportReq.FromString(body)
        self.assertEqual(report.type, "update")
        biz = json.loads(report.biz_data)
        self.assertEqual(biz["ha_name"], "爸妈家")
        self.assertEqual(biz["ha_version"], "2026.11.1")
        self.assertEqual(biz["plugin_version"], PLUGIN_VERSION)
        self.assertIn("integrations", biz)
        self.assertEqual(transport._reported_ha_name, "爸妈家")
        self.assertEqual(client.report_codes, [0])
        self.assertFalse(transport.schedule_update_report())

    async def test_update_5000_retries_once_after_5s(self):
        transport, client, ws = self._ready_transport()
        client.hass.config.location_name = "爸妈家"
        sleeps = []

        async def fake_sleep(delay):
            sleeps.append(delay)

        with patch.object(transport, "_send_and_wait", new=self._reply_with(5000, 5000)), \
                patch.object(ws_transport.asyncio, "sleep", new=fake_sleep):
            await transport._send_update(ws)
        self.assertEqual(sleeps, [5.0])
        self.assertEqual(len(ws.sent), 2)
        self.assertEqual(client.report_codes, [5000, 5000])

    async def test_update_timeout_is_treated_as_5000(self):
        transport, client, ws = self._ready_transport()
        sleeps = []

        async def fake_sleep(delay):
            sleeps.append(delay)

        with patch.object(transport, "_send_and_wait", new=self._reply_with(None, 0)), \
                patch.object(ws_transport.asyncio, "sleep", new=fake_sleep):
            await transport._send_update(ws)
        self.assertEqual(sleeps, [5.0])
        self.assertEqual(client.report_codes, [5000, 0])

    async def test_update_2001_stops_and_closes_session(self):
        transport, client, ws = self._ready_transport()
        with patch.object(transport, "_send_and_wait", new=self._reply_with(2001)), \
                patch.object(client, "handle_report_code", return_value=True):
            await transport._send_update(ws)
        self.assertTrue(transport._stopping)
        self.assertTrue(ws.closed)

    async def test_cleanup_resets_update_state(self):
        transport, _client, _ws = self._ready_transport()
        await transport._cleanup_session()
        self.assertFalse(transport._session_ready)
        self.assertIsNone(transport._reported_ha_name)

    async def test_rename_push_replies_effective_name(self):
        ws = FakeWebSocket()
        client = FakeClient()
        client.adapter = SimpleNamespace(
            async_call_tool=AsyncMock(return_value={
                "data": {"ha_name": "爸妈家"}, "error": False, "code": 0,
                "message": "",
            })
        )
        transport = HaWsTransport(client, CONFIG, connect_factory=FakeConnect(ws))
        push_body = ha_command_pb2.HaCommandPush(
            request_id="r-rename", type="rename",
            biz_data='{"ha_name":"爸妈家"}', timeout_ms=5000,
        ).SerializeToString()
        head = build_head(
            CMD_HA_COMMAND, MODULE_HA_BRIDGE, 5,
            cmd_type=CMD_TYPE_PUSH, msg_id="m-rename", need_ack=True,
        )
        with patch.object(ws_transport, "WS_RESPONSE_TIMEOUT_SECONDS", 0.02), \
                patch.object(ws_transport, "result_retry_delays", return_value=[]):
            await transport._handle_push(ws, head, push_body, time.monotonic())
            await asyncio.gather(*list(transport._tasks))
        client.adapter.async_call_tool.assert_awaited_once_with(
            "yb_rename_ha", {"ha_name": "爸妈家"}, request_id="r-rename",
        )
        _head, result_body = pb_codec.decode_conn_msg(ws.sent[1])
        result = ha_command_result_pb2.HaCommandResultReq.FromString(result_body)
        self.assertEqual(result.type, "rename")
        self.assertEqual(result.code, 0)
        self.assertEqual(json.loads(result.biz_data), {"ha_name": "爸妈家"})

    def test_record_command_maps_rename_tool(self):
        client = HaBridgeClient(
            SimpleNamespace(), SimpleNamespace(data={}), object(),
            gateway_url="", protocol_ready=False, token="t", user_id="u",
            device_id="d",
        )
        client.record_command(
            SimpleNamespace(type="rename"),
            SimpleNamespace(code=0, message=""),
            time.monotonic(),
        )
        self.assertEqual(client.last_command["tool"], "yb_rename_ha")

    def test_record_command_contract(self):
        client = HaBridgeClient(
            SimpleNamespace(), SimpleNamespace(data={}), object(),
            gateway_url="", protocol_ready=False, token="t", user_id="u",
            device_id="d",
        )
        client.record_command(
            SimpleNamespace(type="list_devices"),
            SimpleNamespace(code=0, message=""),
            time.monotonic(),
        )
        command = client.last_command
        self.assertEqual(command["tool"], "yb_list_devices")
        self.assertTrue(command["success"])
        self.assertIn("elapsed_ms", command)
        self.assertIn("at", command)


if __name__ == "__main__":
    unittest.main()
