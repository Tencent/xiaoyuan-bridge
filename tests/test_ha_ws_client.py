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
    EVENT_HOMEASSISTANT_STOP,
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


class BackgroundTaskAndStopListenerTest(unittest.IsolatedAsyncioTestCase):
    async def test_ha_lifecycle_startup_nonblocking_and_stop_drains_runner(self):
        hass = FakeHass()
        entry = FakeEntry()
        entry_bg_tasks = []
        hass_bg_calls = []
        once_listeners = []
        unsubscribed = []

        def entry_bg(hass_arg, coro, name):
            task = asyncio.get_running_loop().create_task(coro)
            entry_bg_tasks.append((hass_arg, name, task))
            return task

        def hass_bg(coro, name):
            hass_bg_calls.append(name)
            return asyncio.get_running_loop().create_task(coro)

        def listen_once(event_type, callback):
            once_listeners.append((event_type, callback))
            return lambda: unsubscribed.append(event_type)

        entry.async_create_background_task = entry_bg
        hass.async_create_background_task = hass_bg
        hass.bus = SimpleNamespace(async_listen_once=listen_once)

        started = asyncio.Event()
        stopped = asyncio.Event()

        class FakeTransport:
            def __init__(self, client, config):
                self.stop_calls = 0

            async def async_run(self):
                started.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    stopped.set()

            async def async_stop(self):
                self.stop_calls += 1

        client = make_client(
            hass=hass,
            entry=entry,
            gateway_url="wss://example.invalid/ws",
            protocol_ready=True,
        )
        with patch("custom_components.yuanbao_bridge.ws_transport.HaWsTransport", FakeTransport):
            await client.start()
            await asyncio.wait_for(started.wait(), timeout=2.0)
            # Foreground task list is empty -> HA bootstrap wrap-up is not blocked.
            self.assertEqual(hass.tasks, [])
            self.assertEqual(hass_bg_calls, [])
            self.assertEqual(len(entry_bg_tasks), 1)
            self.assertEqual(entry_bg_tasks[0][:2], (hass, "yuanbao_bridge_ws"))
            runner_task = entry_bg_tasks[0][2]
            self.assertFalse(runner_task.done())
            self.assertEqual([e for e, _ in once_listeners], [EVENT_HOMEASSISTANT_STOP])

            # Firing EVENT_HOMEASSISTANT_STOP cleanly drains the runner task.
            await once_listeners[0][1](SimpleNamespace())
            self.assertTrue(stopped.is_set())
            self.assertTrue(runner_task.done())
            self.assertEqual(unsubscribed, [])
            self.assertEqual(client.status, STATUS_OFFLINE)

            # Reconnect after HA shutdown is ignored.
            await client.async_reconnect()
            self.assertIsNone(client._transport)
            self.assertEqual(len(entry_bg_tasks), 1)

    async def test_ws_transport_falls_back_to_hass_background_task(self):
        hass = FakeHass()
        hass_bg_tasks = []

        def hass_bg(coro, name):
            task = asyncio.get_running_loop().create_task(coro)
            hass_bg_tasks.append((name, task))
            return task

        hass.async_create_background_task = hass_bg
        started = asyncio.Event()

        class FakeTransport:
            def __init__(self, client, config):
                pass

            async def async_run(self):
                started.set()
                await asyncio.Event().wait()

            async def async_stop(self):
                pass

        client = make_client(
            hass=hass,
            gateway_url="wss://example.invalid/ws",
            protocol_ready=True,
        )
        with patch("custom_components.yuanbao_bridge.ws_transport.HaWsTransport", FakeTransport):
            await client.start()
            await asyncio.wait_for(started.wait(), timeout=2.0)
            self.assertEqual(hass_bg_tasks[0][0], "yuanbao_bridge_ws")
            self.assertEqual(hass.tasks, [])
            await client.stop()
            self.assertTrue(hass_bg_tasks[0][1].done())

    async def test_ws_transport_falls_back_to_async_create_task(self):
        hass = FakeHass()
        started = asyncio.Event()

        class FakeTransport:
            def __init__(self, client, config):
                pass

            async def async_run(self):
                started.set()
                await asyncio.Event().wait()

            async def async_stop(self):
                pass

        client = make_client(
            hass=hass,
            gateway_url="wss://example.invalid/ws",
            protocol_ready=True,
        )
        with patch("custom_components.yuanbao_bridge.ws_transport.HaWsTransport", FakeTransport):
            await client.start()
            await asyncio.wait_for(started.wait(), timeout=2.0)
            self.assertEqual(len(hass.tasks), 1)
            await client.stop()
            self.assertTrue(hass.tasks[0].done())

    async def test_concurrent_stop_and_hass_stop_is_serialized(self):
        hass = FakeHass()
        once_listeners = []
        hass.bus = SimpleNamespace(
            async_listen_once=lambda event_type, cb: (
                once_listeners.append((event_type, cb)) or (lambda: None)
            )
        )
        release_stop = asyncio.Event()
        stop_entered = asyncio.Event()
        stop_calls = 0

        class SlowStopTransport:
            def __init__(self, client, config):
                pass

            async def async_run(self):
                await asyncio.Event().wait()

            async def async_stop(self):
                nonlocal stop_calls
                stop_calls += 1
                stop_entered.set()
                await release_stop.wait()

        client = make_client(
            hass=hass,
            gateway_url="wss://example.invalid/ws",
            protocol_ready=True,
        )
        with patch("custom_components.yuanbao_bridge.ws_transport.HaWsTransport", SlowStopTransport):
            await client.start()
            t1 = asyncio.create_task(once_listeners[0][1](SimpleNamespace()))
            await asyncio.wait_for(stop_entered.wait(), timeout=2.0)
            t2 = asyncio.create_task(client.stop())
            # Reconnect during in-flight stop must be ignored.
            await client.async_reconnect()
            self.assertIsNone(client._transport)
            release_stop.set()
            await asyncio.gather(t1, t2)
            self.assertEqual(stop_calls, 1)
            self.assertTrue(all(t.done() for t in hass.tasks))

    async def test_task_factory_failure_rolls_back_transport_and_listeners(self):
        hass = FakeHass()
        entry = FakeEntry()
        unsubscribed = []
        hass.bus = SimpleNamespace(
            async_listen_once=lambda event_type, cb: (lambda: unsubscribed.append(event_type))
        )

        def broken_factory(hass_arg, coro, name):
            raise RuntimeError("scheduler rejected task")

        entry.async_create_background_task = broken_factory
        client = make_client(
            hass=hass,
            entry=entry,
            gateway_url="wss://example.invalid/ws",
            protocol_ready=True,
        )
        with self.assertRaises(RuntimeError):
            await client.start()
        self.assertIsNone(client._transport)
        self.assertEqual(unsubscribed, [EVENT_HOMEASSISTANT_STOP])

    async def test_stop_unsubscribes_hass_stop_listener_on_unload(self):
        hass = FakeHass()
        unsubscribed = []
        hass.bus = SimpleNamespace(
            async_listen_once=lambda event_type, cb: (lambda: unsubscribed.append(event_type))
        )
        client = make_client(hass=hass)
        await client.start()
        await client.stop()
        self.assertEqual(unsubscribed, [EVENT_HOMEASSISTANT_STOP])

    async def test_transport_async_stop_drains_child_tasks(self):
        from custom_components.yuanbao_bridge.ws_transport import HaWsTransport

        client = make_client(
            gateway_url="wss://example.invalid/ws",
            protocol_ready=True,
        )
        transport = HaWsTransport(client, {"url": "wss://example.invalid/ws"})
        cmd_done = asyncio.Event()
        rpt_done = asyncio.Event()

        async def pending_cmd():
            try:
                await asyncio.Event().wait()
            finally:
                cmd_done.set()

        async def pending_rpt():
            try:
                await asyncio.Event().wait()
            finally:
                rpt_done.set()

        cmd_task = asyncio.create_task(pending_cmd())
        transport._tasks.add(cmd_task)
        transport._spawn_report_task(pending_rpt())
        await asyncio.sleep(0)
        await transport.async_stop()
        self.assertTrue(cmd_done.is_set())
        self.assertTrue(rpt_done.is_set())
        self.assertEqual(transport._tasks, set())
        self.assertEqual(transport._report_tasks, set())


if __name__ == "__main__":
    unittest.main()
