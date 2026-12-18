import asyncio
import unittest
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from custom_components.yuanbao_bridge import ha_ws_client
from custom_components.yuanbao_bridge.conn_protocol import ConnectionAction
from custom_components.yuanbao_bridge.const import (
    CONF_ACCESS_TOKEN,
    CONF_CHAIN_ISSUED_AT,
    CONF_TOKEN_EXPIRES_AT,
    EVENT_CORE_CONFIG_UPDATE,
    STATUS_CONNECTED,
    STATUS_KICKED_OUT,
    STATUS_OFFLINE,
    STATUS_REAUTH_REQUIRED,
    STATUS_STOPPED,
    STATUS_WAITING_GATEWAY,
    TOKEN_REFRESH_SKEW_SECONDS,
)
from custom_components.yuanbao_bridge.ha_ws_client import HaBridgeClient


class FakeEntry:
    def __init__(self, data=None):
        self.data = dict(data or {})


class FakeConfigEntries:
    def async_update_entry(self, entry, data=None, **kwargs):
        if data is not None:
            entry.data = dict(data)


class FakeHass:
    def __init__(self):
        self.config_entries = FakeConfigEntries()
        self.tasks = []

    def async_create_task(self, coroutine):
        task = asyncio.get_running_loop().create_task(coroutine)
        self.tasks.append(task)
        return task


def make_tracker():
    calls = []
    cancelled = []

    def tracker(hass, action, refresh_at):
        calls.append((hass, action, refresh_at))
        return lambda: cancelled.append(True)

    return tracker, calls, cancelled


def make_client(hass=None, entry=None, **overrides):
    options = {
        "gateway_url": "",
        "protocol_ready": False,
        "token": "formal-token",
        "user_id": "user-1234",
        "device_id": "device-1234",
        "expires_at": 0,
        "chain_issued_at": 0,
    }
    options.update(overrides)
    return HaBridgeClient(
        hass or FakeHass(),
        entry or FakeEntry(),
        object(),
        **options,
    )


class HaWsClientTest(unittest.TestCase):
    def test_waits_for_gateway_without_opening_demo_connection(self):
        client = make_client()

        async def scenario():
            await client.start()
            self.assertEqual(client.status, STATUS_WAITING_GATEWAY)
            self.assertFalse(client.is_connected)
            self.assertFalse(client.auth_failed)
            await client.stop()

        asyncio.run(scenario())

    def test_missing_ticket_requires_reauth(self):
        client = make_client(
            gateway_url="wss://example.invalid/ws",
            protocol_ready=True,
            token="",
            user_id="",
        )

        async def scenario():
            await client.start()
            self.assertEqual(client.status, STATUS_REAUTH_REQUIRED)
            self.assertTrue(client.auth_failed)
            await client.stop()

        asyncio.run(scenario())

    def test_conflict_kickout_stops_reconnect_without_reauth(self):
        callbacks = []
        client = make_client(
            gateway_url="wss://example.invalid/ws",
            protocol_ready=True,
            on_auth_failed=lambda: callbacks.append(True),
        )

        async def scenario():
            action = client.handle_close_code(4014, "replaced by reconnect")
            self.assertEqual(action, ConnectionAction.CONFLICT)
            self.assertEqual(client.status, STATUS_KICKED_OUT)
            self.assertTrue(client.auth_failed)
            self.assertEqual(callbacks, [])
            await client.async_reconnect()
            self.assertEqual(client.status, STATUS_KICKED_OUT)
            await client.stop()

        asyncio.run(scenario())

    def test_reconnect_action_does_not_overwrite_terminal_state(self):
        setups = (
            ("kickout", lambda c: c.handle_kickout_status(4014, "replaced"),
             STATUS_KICKED_OUT),
            ("reauth", lambda c: c.handle_auth_code(41106),
             STATUS_REAUTH_REQUIRED),
            ("upgrade", lambda c: c.handle_auth_code(41109),
             STATUS_STOPPED),
        )
        for label, setup, expected in setups:
            with self.subTest(case=label):
                client = make_client()
                setup(client)
                self.assertEqual(client.status, expected)
                self.assertTrue(client.auth_failed)
                reason = client.last_disconnect_reason
                action = client.handle_close_code(1000, "")
                self.assertEqual(action, ConnectionAction.RECONNECT)
                self.assertEqual(client.status, expected)
                self.assertTrue(client.auth_failed)
                self.assertEqual(client.last_disconnect_reason, reason)

        client = make_client()
        action = client.handle_close_code(1000, "")
        self.assertEqual(action, ConnectionAction.RECONNECT)
        self.assertEqual(client.status, STATUS_OFFLINE)
        self.assertFalse(client.auth_failed)

    def test_reconnect_uses_existing_transport(self):
        client = make_client()
        transport = AsyncMock()
        client._transport = transport

        async def scenario():
            await client.async_reconnect()

        asyncio.run(scenario())
        transport.async_force_reconnect.assert_awaited_once()
        transport.async_stop.assert_not_awaited()
        self.assertIs(client._transport, transport)

    def test_reconnect_without_transport_starts(self):
        client = make_client()
        start = AsyncMock()

        async def scenario():
            with patch.object(client, "start", new=start):
                await client.async_reconnect()

        asyncio.run(scenario())
        start.assert_awaited_once()

    def test_clear_logout_credentials(self):
        client = make_client()
        client.mark_logout('{"reason":"integration_removed"}')
        client.clear_logout_credentials()
        self.assertIsNone(client.pending_logout_biz_data)
        self.assertEqual(client.status, STATUS_REAUTH_REQUIRED)

    def test_server_initiated_disconnect_codes_stop_reconnect(self):
        cases = (
            (4014, STATUS_KICKED_OUT),
            (4018, STATUS_STOPPED),
            (4019, STATUS_STOPPED),
            (4021, STATUS_REAUTH_REQUIRED),
        )
        for code, expected in cases:
            for path in ("close", "kickout"):
                with self.subTest(code=code, path=path):
                    client = make_client()
                    if path == "close":
                        client.handle_close_code(code, "server initiated")
                    else:
                        client.handle_kickout_status(code, "server initiated")
                    self.assertEqual(client.status, expected)
                    self.assertTrue(client.auth_failed)
                    client.handle_close_code(1000, "")
                    self.assertEqual(client.status, expected)
                    self.assertTrue(client.auth_failed)

    def test_kickout_device_removed_requires_reauth(self):
        callbacks = []
        client = make_client(on_auth_failed=lambda: callbacks.append(True))

        async def scenario():
            action = client.handle_kickout_status(4021, "device removed")
            self.assertEqual(action, ConnectionAction.REAUTH)
            self.assertEqual(client.status, STATUS_REAUTH_REQUIRED)
            self.assertTrue(client.auth_failed)
            self.assertEqual(callbacks, [True])
            await client.stop()

        asyncio.run(scenario())

    def test_upgrade_action_does_not_trigger_reauth(self):
        callbacks = []
        client = make_client(
            gateway_url="wss://example.invalid/ws",
            protocol_ready=True,
            on_auth_failed=lambda: callbacks.append(True),
        )

        async def scenario():
            action = client.handle_close_code(41109, "version banned")
            self.assertEqual(action, ConnectionAction.UPGRADE)
            self.assertEqual(client.status, STATUS_STOPPED)
            self.assertEqual(callbacks, [])
            await client.stop()

        asyncio.run(scenario())

    def test_auth_success_sets_connected(self):
        client = make_client(gateway_url="wss://example.invalid/ws", protocol_ready=True)

        async def scenario():
            action = client.handle_auth_code(0)
            self.assertEqual(action, ConnectionAction.CONNECTED)
            self.assertEqual(client.status, STATUS_CONNECTED)
            self.assertTrue(client.is_connected)
            await client.stop()

        asyncio.run(scenario())

    def test_schedules_one_shot_timer_for_7_day_ticket(self):
        hass = FakeHass()
        client = make_client(
            hass=hass,
            expires_at=1000 + 604800,
            chain_issued_at=1000,
        )
        tracker, track_calls, cancelled = make_tracker()

        async def scenario():
            await client.start()
            self.assertEqual(client.status, STATUS_WAITING_GATEWAY)
            self.assertEqual(hass.tasks, [])
            self.assertEqual(len(track_calls), 1)
            self.assertEqual(
                track_calls[0][2],
                1000 + 604800 - TOKEN_REFRESH_SKEW_SECONDS,
            )
            await client.stop()
            self.assertEqual(cancelled, [True])

        with ExitStack() as stack:
            stack.enter_context(
                patch.object(ha_ws_client, "_track_point_in_utc_time", new=tracker)
            )
            stack.enter_context(
                patch.object(ha_ws_client.time, "time", return_value=1000)
            )
            asyncio.run(scenario())

    def test_start_expired_ticket_requires_reauth(self):
        callbacks = []
        hass = FakeHass()
        client = make_client(
            hass=hass,
            expires_at=999,
            chain_issued_at=0,
            on_auth_failed=lambda: callbacks.append(True),
        )
        tracker, track_calls, _cancelled = make_tracker()
        refresh_mock = AsyncMock()

        async def scenario():
            await client.start()
            self.assertEqual(client.status, STATUS_REAUTH_REQUIRED)
            self.assertEqual(callbacks, [True])
            self.assertEqual(refresh_mock.await_count, 0)
            self.assertEqual(track_calls, [])
            self.assertEqual(hass.tasks, [])
            await client.stop()

        with ExitStack() as stack:
            stack.enter_context(
                patch.object(ha_ws_client, "_track_point_in_utc_time", new=tracker)
            )
            stack.enter_context(
                patch.object(ha_ws_client, "async_refresh_token", new=refresh_mock)
            )
            stack.enter_context(
                patch.object(ha_ws_client.time, "time", return_value=1000)
            )
            asyncio.run(scenario())

    def test_start_near_expiry_refreshes_immediately(self):
        callbacks = []
        hass = FakeHass()
        entry = FakeEntry({CONF_CHAIN_ISSUED_AT: 900})
        client = make_client(
            hass=hass,
            entry=entry,
            expires_at=1000 + 300,
            chain_issued_at=900,
            on_auth_failed=lambda: callbacks.append(True),
        )
        tracker, track_calls, _cancelled = make_tracker()
        refresh_mock = AsyncMock(
            return_value={
                "token": "new-token",
                "expires_at": 1000 + 604800,
                "need_update": True,
            }
        )

        async def scenario():
            await client.start()
            await hass.tasks[0]
            self.assertEqual(refresh_mock.await_count, 1)
            self.assertEqual(client.status, STATUS_WAITING_GATEWAY)
            self.assertEqual(callbacks, [])
            self.assertEqual(client._token, "new-token")
            self.assertEqual(entry.data[CONF_ACCESS_TOKEN], "new-token")
            self.assertEqual(entry.data[CONF_TOKEN_EXPIRES_AT], 1000 + 604800)
            self.assertEqual(entry.data[CONF_CHAIN_ISSUED_AT], 900)
            self.assertEqual(len(track_calls), 1)
            self.assertEqual(
                track_calls[0][2],
                1000 + 604800 - TOKEN_REFRESH_SKEW_SECONDS,
            )
            await client.stop()

        with ExitStack() as stack:
            stack.enter_context(
                patch.object(ha_ws_client, "_track_point_in_utc_time", new=tracker)
            )
            stack.enter_context(
                patch.object(ha_ws_client, "async_refresh_token", new=refresh_mock)
            )
            stack.enter_context(
                patch.object(ha_ws_client.time, "time", return_value=1000)
            )
            asyncio.run(scenario())

    def test_timer_callback_refreshes_and_rearms(self):
        hass = FakeHass()
        client = make_client(
            hass=hass,
            expires_at=1000 + 604800,
            chain_issued_at=1000,
        )
        tracker, track_calls, _cancelled = make_tracker()
        refresh_mock = AsyncMock(
            return_value={
                "token": "refreshed-token",
                "expires_at": 1000 + 2 * 604800,
                "need_update": True,
            }
        )

        async def scenario():
            await client.start()
            self.assertEqual(len(track_calls), 1)
            timer_action = track_calls[0][1]
            timer_action(None)
            await hass.tasks[0]
            self.assertEqual(refresh_mock.await_count, 1)
            self.assertEqual(client._token, "refreshed-token")
            self.assertEqual(len(track_calls), 2)
            self.assertEqual(
                track_calls[1][2],
                1000 + 2 * 604800 - TOKEN_REFRESH_SKEW_SECONDS,
            )
            await client.stop()

        with ExitStack() as stack:
            stack.enter_context(
                patch.object(ha_ws_client, "_track_point_in_utc_time", new=tracker)
            )
            stack.enter_context(
                patch.object(ha_ws_client, "async_refresh_token", new=refresh_mock)
            )
            stack.enter_context(
                patch.object(ha_ws_client.time, "time", return_value=1000)
            )
            asyncio.run(scenario())

    def test_refresh_without_future_expiry_stops_without_spin(self):
        callbacks = []
        hass = FakeHass()
        client = make_client(
            hass=hass,
            expires_at=1000 + 300,
            chain_issued_at=900,
            on_auth_failed=lambda: callbacks.append(True),
        )
        tracker, track_calls, _cancelled = make_tracker()
        refresh_mock = AsyncMock(
            return_value={
                "token": "formal-token",
                "expires_at": 1000 + 100,
                "need_update": False,
            }
        )

        async def scenario():
            await client.start()
            await hass.tasks[0]
            self.assertEqual(refresh_mock.await_count, 1)
            self.assertEqual(client.status, STATUS_REAUTH_REQUIRED)
            self.assertEqual(callbacks, [True])
            self.assertEqual(track_calls, [])
            await client.stop()

        with ExitStack() as stack:
            stack.enter_context(
                patch.object(ha_ws_client, "_track_point_in_utc_time", new=tracker)
            )
            stack.enter_context(
                patch.object(ha_ws_client, "async_refresh_token", new=refresh_mock)
            )
            stack.enter_context(
                patch.object(ha_ws_client.time, "time", return_value=1000)
            )
            asyncio.run(scenario())

    def test_refresh_token_action_refreshes_ticket_without_reauth(self):
        callbacks = []
        hass = FakeHass()
        entry = FakeEntry({CONF_CHAIN_ISSUED_AT: 900})
        client = make_client(
            hass=hass,
            entry=entry,
            expires_at=1000 + 604800,
            chain_issued_at=900,
            on_auth_failed=lambda: callbacks.append(True),
        )
        tracker, track_calls, _cancelled = make_tracker()
        refresh_mock = AsyncMock(
            return_value={
                "token": "new-token",
                "expires_at": 1000 + 2 * 604800,
                "need_update": True,
            }
        )

        async def scenario():
            action = client.handle_close_code(41104, "token expired")
            self.assertEqual(action, ConnectionAction.REFRESH_TOKEN)
            self.assertEqual(client.status, STATUS_OFFLINE)
            self.assertEqual(callbacks, [])
            await hass.tasks[0]
            self.assertEqual(client.status, STATUS_WAITING_GATEWAY)
            self.assertEqual(client._token, "new-token")
            self.assertEqual(entry.data[CONF_ACCESS_TOKEN], "new-token")
            self.assertEqual(entry.data[CONF_CHAIN_ISSUED_AT], 900)
            self.assertEqual(refresh_mock.await_count, 1)
            self.assertEqual(len(track_calls), 1)
            self.assertFalse(client._reconnect_after_refresh)
            await client.stop()

        with ExitStack() as stack:
            stack.enter_context(
                patch.object(ha_ws_client, "_track_point_in_utc_time", new=tracker)
            )
            stack.enter_context(
                patch.object(ha_ws_client, "async_refresh_token", new=refresh_mock)
            )
            stack.enter_context(
                patch.object(ha_ws_client.time, "time", return_value=1000)
            )
            asyncio.run(scenario())


class CoreConfigListenerTest(unittest.IsolatedAsyncioTestCase):
    def _hass_with_bus(self):
        hass = FakeHass()
        listeners = []
        unsubscribed = []

        def listen(event_type, callback):
            listeners.append((event_type, callback))
            return lambda: unsubscribed.append(event_type)

        hass.bus = SimpleNamespace(async_listen=listen)
        return hass, listeners, unsubscribed

    async def test_location_name_change_schedules_update(self):
        hass, listeners, unsubscribed = self._hass_with_bus()
        client = make_client(
            hass=hass, gateway_url="wss://example.invalid/ws", protocol_ready=True,
        )
        transport = SimpleNamespace(
            schedule_update_report=Mock(return_value=True),
            async_stop=AsyncMock(),
        )
        with patch.object(
            client, "_start_transport",
            side_effect=lambda: setattr(client, "_transport", transport),
        ):
            await client.start()
            await client.start()
        self.assertEqual(
            [event for event, _ in listeners], [EVENT_CORE_CONFIG_UPDATE],
        )
        self.assertEqual(EVENT_CORE_CONFIG_UPDATE, "core_config_updated")
        await listeners[0][1](SimpleNamespace(data={"location_name": "爸妈家"}))
        transport.schedule_update_report.assert_called_once_with()
        await client.stop()
        self.assertEqual(unsubscribed, [EVENT_CORE_CONFIG_UPDATE])
        await listeners[0][1](SimpleNamespace(data={}))
        transport.schedule_update_report.assert_called_once_with()

    async def test_no_listener_without_protocol_or_bus(self):
        hass, listeners, _ = self._hass_with_bus()
        client = make_client(hass=hass)
        await client.start()
        self.assertEqual(listeners, [])
        await client.stop()
        bare = make_client(
            gateway_url="wss://example.invalid/ws", protocol_ready=True,
        )
        with patch.object(bare, "_start_transport"):
            await bare.start()
        await bare._async_handle_core_config_updated(None)
        await bare.stop()


if __name__ == "__main__":
    unittest.main()
