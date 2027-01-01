"""WSS transport for the HA long connection."""
from __future__ import annotations

import asyncio
import contextlib
import logging
import random
import time
from typing import Any, Optional

import websockets
from google.protobuf.message import DecodeError
from websockets.exceptions import ConnectionClosed

from . import pb_codec
from .conn_protocol import (
    CMD_AUTH_BIND,
    CMD_HA_COMMAND,
    CMD_HA_COMMAND_RESULT,
    CMD_HA_REPORT,
    CMD_KICKOUT,
    CMD_PING,
    CMD_TYPE_PUSH,
    CMD_TYPE_RESPONSE,
    MODULE_CONN_ACCESS,
    MODULE_HA_BRIDGE,
    OVERLOAD_CODES,
    STABLE_CONNECTION_SECONDS,
    AuthBindIdentity,
    ConnectionAction,
    SeqNoGenerator,
    build_head,
    build_push_ack,
    reconnect_delay_seconds,
)
from .const import (
    PLUGIN_VERSION,
    WS_AUTH_TIMEOUT_SECONDS,
    WS_FIRST_PING_DELAY_SECONDS,
    WS_MAX_CONCURRENT_COMMANDS,
    WS_MAX_MISSED_PINGS,
    WS_RESPONSE_TIMEOUT_SECONDS,
    get_ha_version,
    get_haos_version,
)
from .ha_command import (
    HaCommandPush,
    HaCommandResultRsp,
    async_dispatch,
    result_retry_delays,
    should_retry_result,
)
from .ha_report import (
    REPORT_CODE_INTERNAL_ERROR,
    REPORT_TYPE_ONLINE,
    REPORT_TYPE_UPDATE,
    build_online_biz_data,
    collect_integrations,
    report_retry_delay,
)

_LOGGER = logging.getLogger(__name__)


def _close_code(err: ConnectionClosed) -> int:
    frame = getattr(err, "rcvd", None) or getattr(err, "sent", None)
    return int(getattr(frame, "code", None) or 1006)


class HaWsTransport:
    """Own one WSS session: auth-bind, heartbeat, push ACK and result replies."""

    def __init__(
        self,
        client: Any,
        config: dict[str, Any],
        connect_factory: Any = None,
    ) -> None:
        self._client = client
        self._config = config
        self._connect = connect_factory or websockets.connect
        self._seq = SeqNoGenerator()
        self._pending: dict[str, asyncio.Future] = {}
        self._tasks: set[asyncio.Task] = set()
        self._sem = asyncio.Semaphore(
            config.get("max_concurrent", WS_MAX_CONCURRENT_COMMANDS)
        )
        self._ws: Any = None
        self._heartbeat: Optional[asyncio.Task] = None
        self._retry_wake: Optional[asyncio.Event] = None
        self._report_tasks: set[asyncio.Task] = set()
        self._online_attempt = 0
        # 本次会话已发 online 后才允许发 update；记录最近一次上报的 ha_name 用于识别名称变化
        self._session_ready = False
        self._reported_ha_name: Optional[str] = None
        self._stopping = False
        self._missed_pings = 0
        self._push_handlers = {
            CMD_HA_COMMAND: self._handle_ha_command,
            CMD_KICKOUT: self._handle_kickout,
        }

    async def async_run(self) -> None:
        attempt = 0
        while not self._stopping and not self._client.auth_failed:
            close_code: Optional[int] = None
            stable = False
            try:
                stable = await self._connect_once()
            except asyncio.CancelledError:
                raise
            except ConnectionClosed as err:
                close_code = _close_code(err)
                _LOGGER.info("WSS closed: code=%s", close_code)
                self._client.handle_close_code(close_code)
            except Exception:  # pylint: disable=broad-except
                _LOGGER.warning("HA WSS session ended unexpectedly", exc_info=True)
            finally:
                await self._cleanup_session()
            if self._stopping or self._client.auth_failed:
                return
            if stable:
                attempt = 0
            delay = self._retry_delay(attempt, close_code)
            _LOGGER.info(
                "WSS reconnect scheduled: attempt=%s delay=%.1fs close_code=%s",
                attempt,
                delay,
                close_code,
            )
            await self._wait_retry(delay)
            attempt += 1

    @staticmethod
    def _retry_delay(attempt: int, close_code: Optional[int]) -> float:
        overload = close_code in OVERLOAD_CODES if close_code is not None else False
        return reconnect_delay_seconds(
            attempt, overload=overload, random_value=random.random()
        )

    async def _wait_retry(self, delay: float) -> None:
        wake = asyncio.Event()
        self._retry_wake = wake
        try:
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(wake.wait(), timeout=delay)
        finally:
            self._retry_wake = None

    async def async_force_reconnect(self) -> None:
        if self._ws is not None:
            with contextlib.suppress(Exception):
                await self._ws.close()
        if self._retry_wake is not None:
            self._retry_wake.set()

    async def async_stop(self) -> None:
        self._stopping = True
        if self._retry_wake is not None:
            self._retry_wake.set()
        if self._ws is not None:
            with contextlib.suppress(Exception):
                await self._ws.close()
        await self._cancel_and_drain(self._tasks)
        await self._cancel_and_drain(self._report_tasks)

    async def _cancel_and_drain(self, tasks: set[asyncio.Task]) -> None:
        pending = list(tasks)
        tasks.clear()
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    def _spawn_report_task(self, coroutine: Any) -> None:
        task = asyncio.create_task(coroutine)
        self._report_tasks.add(task)
        task.add_done_callback(self._report_tasks.discard)

    def _cancel_report_tasks(self) -> None:
        for task in list(self._report_tasks):
            task.cancel()
        self._report_tasks.clear()

    async def _connect_once(self) -> bool:
        _LOGGER.info(
            "WSS connecting: url=%s package_type=%s env_name=%s",
            self._config.get("url"),
            self._config.get("package_type"),
            self._config.get("env_name") or "",
        )
        async with self._connect(self._config["url"], ping_interval=None) as ws:
            self._ws = ws
            if not await self._authenticate(ws):
                return False
            connected_at = time.monotonic()
            self._session_ready = True
            await self._send_online(ws)
            self._heartbeat = asyncio.create_task(self._heartbeat_loop(ws))
            self._spawn_report_task(self._send_pending_logout(ws))
            async for raw in ws:
                await self._dispatch_frame(ws, raw)
        return time.monotonic() - connected_at >= STABLE_CONNECTION_SECONDS

    async def _authenticate(self, ws: Any) -> bool:
        head = build_head(CMD_AUTH_BIND, MODULE_CONN_ACCESS, self._seq.next())
        await self._send(ws, head, pb_codec.encode_auth_bind(self._identity()))
        raw = await asyncio.wait_for(ws.recv(), WS_AUTH_TIMEOUT_SECONDS)
        try:
            rsp_head, body = pb_codec.decode_conn_msg(raw)
        except DecodeError:
            _LOGGER.warning("Invalid auth-bind response frame")
            return False
        if rsp_head.cmd_type != CMD_TYPE_RESPONSE or rsp_head.cmd != CMD_AUTH_BIND:
            _LOGGER.warning("Unexpected auth-bind response head")
            return False
        rsp = pb_codec.decode_auth_bind_rsp(body)
        action = self._client.handle_auth_code(rsp["code"], rsp["message"])
        _LOGGER.info(
            "auth-bind result: code=%s action=%s",
            rsp["code"],
            getattr(action, "name", action),
        )
        return action == ConnectionAction.CONNECTED

    def _identity(self) -> AuthBindIdentity:
        return AuthBindIdentity.from_config_entry(
            self._client.entry,
            device_id=self._client.device_id,
            instance_id=self._config["instance_id"],
            app_bundle_id=self._config["app_bundle_id"],
            env_name=self._config.get("env_name", ""),
            bind_mode=self._config.get("bind_mode", 0),
            package_type=self._config.get("package_type", "release"),
            bot_version=get_ha_version(),
            os_version=get_haos_version(self._client.hass),
        )

    def _build_report_biz_data(self, report_type: str) -> Optional[str]:
        """online / update share the same full-value biz_data (protocol 4.5 / 4.6)."""
        ha_name = self._ha_name()
        try:
            biz_data = build_online_biz_data(
                ha_name,
                get_ha_version(),
                PLUGIN_VERSION,
                collect_integrations(self._client.hass),
            )
        except Exception:  # pylint: disable=broad-except
            _LOGGER.warning("Failed to build %s report", report_type, exc_info=True)
            return None
        self._reported_ha_name = ha_name
        return biz_data

    async def _send_online(self, ws: Any) -> None:
        biz_data = self._build_report_biz_data(REPORT_TYPE_ONLINE)
        if biz_data is None:
            return
        head = build_head(CMD_HA_REPORT, MODULE_HA_BRIDGE, self._seq.next())
        body = pb_codec.encode_ha_report_req(
            {"type": REPORT_TYPE_ONLINE, "biz_data": biz_data}
        )
        await self._send(ws, head, body)
        _LOGGER.info("online report sent")

    def schedule_update_report(self) -> bool:
        """Protocol 4.6: report update when location_name changed during a session."""
        ws = self._ws
        if self._stopping or ws is None or not self._session_ready:
            return False
        if self._ha_name() == self._reported_ha_name:
            return False
        self._spawn_report_task(self._send_update(ws))
        return True

    async def _send_update(self, ws: Any) -> None:
        attempt = 0
        while not self._stopping:
            biz_data = self._build_report_biz_data(REPORT_TYPE_UPDATE)
            if biz_data is None:
                return
            head = build_head(CMD_HA_REPORT, MODULE_HA_BRIDGE, self._seq.next())
            body = pb_codec.encode_ha_report_req(
                {"type": REPORT_TYPE_UPDATE, "biz_data": biz_data}
            )
            rsp = await self._send_and_wait(ws, head, body)
            code = REPORT_CODE_INTERNAL_ERROR
            if rsp is not None:
                try:
                    code = pb_codec.decode_ha_report_rsp(rsp[1])["code"]
                except DecodeError:
                    _LOGGER.warning("Invalid update report response")
                    return
            if self._client.handle_report_code(code):
                self._stopping = True
                await ws.close()
                return
            delay = report_retry_delay(code, REPORT_TYPE_UPDATE, attempt)
            if delay is None:
                if code != 0:
                    _LOGGER.warning("update report rejected: code=%s", code)
                return
            attempt += 1
            await asyncio.sleep(delay)

    async def _send_pending_logout(self, ws: Any) -> None:
        biz_data = self._client.pending_logout_biz_data
        if biz_data is None:
            return
        head = build_head(CMD_HA_REPORT, MODULE_HA_BRIDGE, self._seq.next())
        body = pb_codec.encode_ha_report_req(
            {"type": "logout", "biz_data": biz_data}
        )
        rsp = await self._send_and_wait(ws, head, body)
        if rsp is None:
            return
        try:
            code = pb_codec.decode_ha_report_rsp(rsp[1])["code"]
        except DecodeError:
            return
        if code == 0:
            self._client.clear_logout_credentials()

    def _handle_report_rsp(self, ws: Any, body: bytes) -> None:
        code = pb_codec.decode_ha_report_rsp(body)["code"]
        if self._client.handle_report_code(code):
            self._stopping = True
            return
        if code == 0:
            self._online_attempt = 0
            return
        delay = report_retry_delay(code, "online", self._online_attempt)
        if delay is None:
            return
        self._online_attempt += 1
        self._spawn_report_task(self._retry_online(ws, delay))

    async def _retry_online(self, ws: Any, delay: float) -> None:
        await asyncio.sleep(delay)
        await self._send_online(ws)

    def _ha_name(self) -> str:
        cfg = getattr(self._client.hass, "config", None)
        return str(getattr(cfg, "location_name", "") or "Home Assistant")

    async def _heartbeat_loop(self, ws: Any) -> None:
        interval = float(WS_FIRST_PING_DELAY_SECONDS)
        while not self._stopping:
            await asyncio.sleep(interval)
            head = build_head(CMD_PING, MODULE_CONN_ACCESS, self._seq.next())
            rsp = await self._send_and_wait(ws, head, pb_codec.encode_ping())
            if rsp is None:
                self._missed_pings += 1
                if self._missed_pings >= WS_MAX_MISSED_PINGS:
                    await ws.close()
                    return
                continue
            self._missed_pings = 0
            _head, body = rsp
            interval = max(1, pb_codec.decode_ping_rsp(body)["heart_interval"])

    async def _send_and_wait(
        self, ws: Any, head: Any, body: bytes
    ) -> Optional[tuple[Any, bytes]]:
        future = asyncio.get_running_loop().create_future()
        self._pending[head.msg_id] = future
        try:
            await self._send(ws, head, body)
            return await asyncio.wait_for(future, WS_RESPONSE_TIMEOUT_SECONDS)
        except asyncio.TimeoutError:
            return None
        finally:
            self._pending.pop(head.msg_id, None)

    async def _dispatch_frame(self, ws: Any, raw: bytes) -> None:
        received_at = time.monotonic()
        try:
            head, body = pb_codec.decode_conn_msg(raw)
        except DecodeError:
            _LOGGER.warning("Invalid ConnMsg frame")
            return
        if head.cmd_type == CMD_TYPE_RESPONSE:
            future = self._pending.pop(head.msg_id, None)
            if future is not None and not future.done():
                future.set_result((head, body))
                return
            if head.cmd == CMD_HA_REPORT:
                self._handle_report_rsp(ws, body)
                if self._stopping:
                    await ws.close()
            return
        if head.cmd_type == CMD_TYPE_PUSH:
            await self._handle_push(ws, head, body, received_at)

    async def _handle_push(
        self, ws: Any, head: Any, body: bytes, received_at: float
    ) -> None:
        if head.need_ack:
            await self._send(ws, build_push_ack(head, self._seq.next()))
        handler = self._push_handlers.get(head.cmd)
        if handler is None:
            _LOGGER.debug("Unhandled push cmd: %s", head.cmd)
            return
        task = asyncio.create_task(handler(ws, head, body, received_at))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _handle_ha_command(
        self, ws: Any, head: Any, body: bytes, received_at: float
    ) -> None:
        async with self._sem:
            try:
                push = HaCommandPush.from_payload(
                    pb_codec.decode_ha_command_push(body)
                )
            except (DecodeError, ValueError):
                _LOGGER.warning("Invalid ha_command push")
                return
            started = time.monotonic()
            elapsed_ms = (started - received_at) * 1000
            result = await async_dispatch(
                self._client.adapter, push, elapsed_ms=elapsed_ms
            )
            self._client.record_command(push, result, started)
            if result is None:
                return
            await self._send_result(ws, push, result, received_at)

    async def _send_result(
        self, ws: Any, push: Any, result: Any, received_at: float
    ) -> None:
        remaining_ms = push.timeout_ms - (time.monotonic() - received_at) * 1000
        delays = result_retry_delays(max(0.0, remaining_ms))
        for index in range(len(delays) + 1):
            head = build_head(
                CMD_HA_COMMAND_RESULT, MODULE_HA_BRIDGE, self._seq.next()
            )
            body = pb_codec.encode_ha_command_result_req(result.to_payload())
            rsp = await self._send_and_wait(ws, head, body)
            parsed = None
            if rsp is not None:
                parsed = HaCommandResultRsp.from_payload(
                    pb_codec.decode_ha_command_result_rsp(rsp[1])
                )
            if not should_retry_result(parsed):
                return
            if index < len(delays):
                await asyncio.sleep(delays[index])

    async def _handle_kickout(
        self, ws: Any, head: Any, body: bytes, received_at: float
    ) -> None:
        msg = pb_codec.decode_kickout(body)
        self._client.handle_kickout_status(msg["status"], msg["reason"])
        await ws.close()

    async def _send(self, ws: Any, head: Any, body: bytes = b"") -> None:
        await ws.send(pb_codec.encode_conn_msg(head, body))

    async def _cleanup_session(self) -> None:
        if self._heartbeat is not None:
            heartbeat = self._heartbeat
            self._heartbeat = None
            heartbeat.cancel()
            await asyncio.gather(heartbeat, return_exceptions=True)
        for future in self._pending.values():
            if not future.done():
                future.cancel()
        self._pending.clear()
        await self._cancel_and_drain(self._report_tasks)
        self._session_ready = False
        self._reported_ha_name = None
        self._ws = None
