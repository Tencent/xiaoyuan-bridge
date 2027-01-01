"""Formal long-connection client shell for the XiaoYuan HA bridge.

Owns credential refresh, status exposure, the error-code policy and the WSS
transport lifecycle. The transport uses the conn_common / ha_bridge protobuf
bindings vendored under pb/.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from datetime import datetime, timezone
from typing import Any, Callable, Optional

from .account_login import async_refresh_token, push_endpoints, reset_endpoints
from . import strings as txt
from .conn_protocol import (
    CMD_HA_COMMAND,
    CONFLICT_MESSAGE_41102,
    ConnectionAction,
    classify_auth_code,
    classify_close_code,
    classify_kickout_status,
)
from .const import (
    ACCOUNT_ROUTE_ENV,
    CONF_ACCESS_TOKEN,
    CONF_CHAIN_ISSUED_AT,
    CONF_DEVICE_ID,
    CONF_TOKEN_EXPIRES_AT,
    CONF_USER_ID,
    EVENT_CORE_CONFIG_UPDATE,
    EVENT_HOMEASSISTANT_STOP,
    HA_WS_APP_BUNDLE_ID,
    HA_WS_BIND_MODE,
    HA_WS_ENV_NAME,
    HA_WS_INSTANCE_ID,
    HA_WS_PACKAGE_TYPE,
    REPORT_CODE_UNBOUND,
    STATUS_CONNECTED,
    STATUS_KICKED_OUT,
    STATUS_OFFLINE,
    STATUS_REAUTH_REQUIRED,
    STATUS_STOPPED,
    STATUS_WAITING_GATEWAY,
    TOKEN_REFRESH_MIN_INTERVAL_SECONDS,
    TOKEN_REFRESH_SKEW_SECONDS,
    UNBOUND_MESSAGE,
)
from .ha_command import COMMAND_TOOLS, TYPE_CONTROL

_LOGGER = logging.getLogger(__name__)

REQUIRED_GATEWAY_PARAMS = ("instance_id", "app_bundle_id")


def default_ws_config(url: str, endpoints: Any = None) -> dict[str, Any]:
    route = endpoints.route_env if endpoints is not None else ACCOUNT_ROUTE_ENV
    package = endpoints.package_type if endpoints is not None else HA_WS_PACKAGE_TYPE
    return {
        "url": url,
        "instance_id": HA_WS_INSTANCE_ID,
        "app_bundle_id": HA_WS_APP_BUNDLE_ID,
        "env_name": HA_WS_ENV_NAME or route,
        "bind_mode": HA_WS_BIND_MODE,
        "package_type": package,
    }


def _failure_reason(code: int, reason: str, prefix: str) -> str:
    if reason:
        return reason
    if code == 41102:
        return CONFLICT_MESSAGE_41102
    return f"{prefix} {code}"


def _track_point_in_utc_time(
    hass: Any, action: Callable[[Any], None], refresh_at: int
) -> Callable[[], None]:
    from homeassistant.helpers.event import async_track_point_in_utc_time

    point_in_time = datetime.fromtimestamp(refresh_at, tz=timezone.utc)
    return async_track_point_in_utc_time(hass, action, point_in_time)


class HaBridgeClient:
    """Expose the same status surface as the Demo client to the HA entities."""

    def __init__(
        self,
        hass: Any,
        entry: Any,
        adapter: Any,
        *,
        gateway_url: str,
        protocol_ready: bool,
        token: str,
        user_id: str,
        device_id: str,
        expires_at: int = 0,
        chain_issued_at: int = 0,
        on_auth_failed: Optional[Callable[[], None]] = None,
        transport_config: Optional[dict[str, Any]] = None,
        endpoints: Any = None,
    ) -> None:
        self._hass = hass
        self._entry = entry
        self._adapter = adapter
        self._gateway_url = gateway_url
        self._protocol_ready = protocol_ready
        self._token = token
        self._user_id = user_id
        self._device_id = device_id
        self._expires_at = int(expires_at or 0)
        self._chain_issued_at = int(chain_issued_at or 0)
        self._on_auth_failed = on_auth_failed
        self._endpoints = endpoints
        self._status = STATUS_OFFLINE
        self._last_error: Optional[str] = None
        self._status_listeners: list[Callable[[], None]] = []
        self._background_tasks: set[Any] = set()
        self._refresh_unsub: Optional[Callable[[], None]] = None
        self._refresh_inflight = False
        self._reconnect_after_refresh = False
        self._stopping = False
        self._last_connected_at: Optional[str] = None
        self._last_disconnected_at: Optional[str] = None
        self._last_disconnect_reason: Optional[str] = None
        self._last_token_refresh_at: Optional[str] = None
        self._pending_logout_biz_data: Optional[str] = None
        self._transport_config = transport_config
        self._transport: Any = None
        self._last_command: Optional[dict[str, Any]] = None
        self._core_config_unsub: Optional[Callable[[], None]] = None
        self._stop_unsub: Optional[Callable[[], None]] = None
        self._shutdown_requested = False
        self._stop_lock: Optional[asyncio.Lock] = None

    @property
    def hass(self) -> Any:
        return self._hass

    @property
    def entry(self) -> Any:
        return self._entry

    @property
    def device_id(self) -> str:
        return self._device_id

    @property
    def adapter(self) -> Any:
        return self._adapter

    @property
    def status(self) -> str:
        return self._status

    @property
    def last_error(self) -> Optional[str]:
        return self._last_error

    @property
    def is_connected(self) -> bool:
        return self._status == STATUS_CONNECTED

    @property
    def auth_failed(self) -> bool:
        return self._status in {
            STATUS_REAUTH_REQUIRED,
            STATUS_KICKED_OUT,
            STATUS_STOPPED,
        }

    @property
    def last_connected_at(self) -> Optional[str]:
        return self._last_connected_at

    @property
    def last_disconnected_at(self) -> Optional[str]:
        return self._last_disconnected_at

    @property
    def last_disconnect_reason(self) -> Optional[str]:
        return self._last_disconnect_reason

    @property
    def last_token_refresh_at(self) -> Optional[str]:
        return self._last_token_refresh_at

    @property
    def last_command(self) -> Optional[dict[str, Any]]:
        return self._last_command

    def add_status_listener(self, listener: Callable[[], None]) -> Callable[[], None]:
        self._status_listeners.append(listener)
        return lambda: self._status_listeners.remove(listener)

    def record_command(self, push: Any, result: Any, started: float) -> None:
        code = int(getattr(result, "code", 0) or 0) if result is not None else 1
        tool = COMMAND_TOOLS.get(
            getattr(push, "type", ""), COMMAND_TOOLS[TYPE_CONTROL]
        )
        self._last_command = {
            "method": CMD_HA_COMMAND,
            "tool": tool,
            "success": result is not None and code == 0,
            "error": None if code == 0 else (getattr(result, "message", "") or txt.APP_COMMAND_NOT_EXECUTED),
            "elapsed_ms": round((time.monotonic() - started) * 1000),
            "at": datetime.now().astimezone().isoformat(timespec="seconds"),
        }
        self._notify_status_listeners()

    def _start_transport(self) -> None:
        from .ws_transport import HaWsTransport

        if self._transport is not None:
            return
        config = self._transport_config or default_ws_config(
            self._gateway_url, self._endpoints
        )
        missing = [key for key in REQUIRED_GATEWAY_PARAMS if not config.get(key)]
        if missing:
            self._set_status(
                STATUS_WAITING_GATEWAY,
                txt.HA_REASON_MISSING_GATEWAY_PARAMS.format(missing=", ".join(missing)),
            )
            return
        transport = HaWsTransport(self, config)
        coro = transport.async_run()
        try:
            self._create_task(
                coro,
                background=True,
                name="yuanbao_bridge_ws",
            )
        except Exception:
            coro.close()
            raise
        self._transport = transport

    async def start(self) -> None:
        if self._shutdown_requested:
            return
        self._stopping = False
        if not self._token or not self._user_id or not self._device_id:
            self._set_status(STATUS_REAUTH_REQUIRED, txt.HA_REASON_MISSING_TICKET)
            return
        self._set_status(self._baseline_status(), self._baseline_error())
        self._subscribe_hass_stop()
        self._schedule_refresh()
        if self._protocol_ready:
            try:
                self._start_transport()
            except Exception:
                self._cancel_refresh_timer()
                self._unsubscribe_hass_stop()
                raise
            self._subscribe_core_config()

    def _subscribe_hass_stop(self) -> None:
        """Stop transport and cancel tasks cleanly when Home Assistant shuts down."""
        if self._stop_unsub is not None:
            return
        listen_once = getattr(getattr(self._hass, "bus", None), "async_listen_once", None)
        if not callable(listen_once):
            return
        self._stop_unsub = listen_once(
            EVENT_HOMEASSISTANT_STOP, self._async_handle_hass_stop
        )

    def _unsubscribe_hass_stop(self) -> None:
        unsub = self._stop_unsub
        self._stop_unsub = None
        if unsub is None:
            return
        try:
            unsub()
        except Exception:  # pylint: disable=broad-except
            _LOGGER.exception("Failed to cancel homeassistant_stop listener")

    async def _async_handle_hass_stop(self, _event: Any) -> None:
        self._shutdown_requested = True
        self._stop_unsub = None
        await self.stop()

    def _subscribe_core_config(self) -> None:
        """Protocol 4.6: location_name 变化（用户在 HA 里改或 rename 推送）时上报 update."""
        if self._core_config_unsub is not None:
            return
        listen = getattr(getattr(self._hass, "bus", None), "async_listen", None)
        if not callable(listen):
            return
        self._core_config_unsub = listen(
            EVENT_CORE_CONFIG_UPDATE, self._async_handle_core_config_updated
        )

    def _unsubscribe_core_config(self) -> None:
        unsub = self._core_config_unsub
        self._core_config_unsub = None
        if unsub is None:
            return
        try:
            unsub()
        except Exception:  # pylint: disable=broad-except
            _LOGGER.exception("Failed to cancel core_config_updated listener")

    async def _async_handle_core_config_updated(self, _event: Any) -> None:
        transport = self._transport
        if self._stopping or transport is None:
            return
        if transport.schedule_update_report():
            _LOGGER.info("HA location_name changed, update report scheduled")

    async def stop(self) -> None:
        self._stopping = True
        if self._stop_lock is None:
            self._stop_lock = asyncio.Lock()
        async with self._stop_lock:
            self._cancel_refresh_timer()
            self._unsubscribe_core_config()
            self._unsubscribe_hass_stop()
            transport = self._transport
            self._transport = None
            if transport is not None:
                await transport.async_stop()
            tasks = list(self._background_tasks)
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            self._background_tasks.clear()
            self._set_status(STATUS_OFFLINE)

    async def async_reconnect(self) -> None:
        if self.auth_failed or self._stopping or self._shutdown_requested:
            return
        if self._transport is not None:
            await self._transport.async_force_reconnect()
            return
        await self.start()

    def handle_report_code(self, code: int) -> bool:
        """Return True when a report response requires stopping reconnect."""
        if code != REPORT_CODE_UNBOUND:
            return False
        self._token = ""
        self._user_id = ""
        self._expires_at = 0
        self._chain_issued_at = 0
        self._hass.config_entries.async_update_entry(self._entry, data={})
        self._cancel_refresh_timer()
        self._set_status(STATUS_REAUTH_REQUIRED, UNBOUND_MESSAGE)
        self._notify_auth_failed()
        return True

    def mark_logout(self, biz_data: str) -> None:
        self._pending_logout_biz_data = biz_data

    def clear_logout_credentials(self) -> None:
        self._pending_logout_biz_data = None
        self._token = ""
        self._user_id = ""
        self._expires_at = 0
        self._chain_issued_at = 0
        self._cancel_refresh_timer()
        self._set_status(STATUS_REAUTH_REQUIRED, txt.HA_REASON_INTEGRATION_REMOVED)

    @property
    def pending_logout_biz_data(self) -> Optional[str]:
        return self._pending_logout_biz_data

    def handle_close_code(self, code: int, reason: str = "") -> ConnectionAction:
        action = classify_close_code(code)
        self._apply_connection_action(
            action, _failure_reason(code, reason, "close code")
        )
        return action

    def handle_kickout_status(
        self, status: int, reason: str = ""
    ) -> ConnectionAction:
        action = classify_kickout_status(status)
        self._apply_connection_action(
            action, _failure_reason(status, reason, "kickout status")
        )
        return action

    def handle_auth_code(self, code: int, reason: str = "") -> ConnectionAction:
        action = classify_auth_code(code)
        self._apply_connection_action(action, reason or f"auth code {code}")
        return action

    def _apply_connection_action(
        self, action: ConnectionAction, reason: str
    ) -> None:
        if action == ConnectionAction.CONNECTED:
            self._last_connected_at = datetime.now().astimezone().isoformat(
                timespec="seconds"
            )
            self._set_status(STATUS_CONNECTED)
            return
        if action == ConnectionAction.RECONNECT and self.auth_failed:
            return
        self._last_disconnected_at = datetime.now().astimezone().isoformat(
            timespec="seconds"
        )
        self._last_disconnect_reason = reason
        if action == ConnectionAction.RECONNECT:
            self._set_status(STATUS_OFFLINE, reason)
            return
        if action == ConnectionAction.REFRESH_TOKEN:
            self._set_status(STATUS_OFFLINE, txt.HA_REASON_TICKET_REFRESHING)
            self._schedule_refresh_now(reconnect_after=True)
            return
        if action == ConnectionAction.REAUTH:
            self._set_status(STATUS_REAUTH_REQUIRED, reason)
            self._notify_auth_failed()
            return
        if action == ConnectionAction.CONFLICT:
            self._set_status(STATUS_KICKED_OUT, reason)
            return
        if action == ConnectionAction.UPGRADE:
            self._set_status(STATUS_STOPPED, txt.HA_REASON_PLUGIN_UPGRADE)
            return
        self._set_status(STATUS_STOPPED, reason)

    def _schedule_refresh(self) -> None:
        self._cancel_refresh_timer()
        if self._stopping or not self._expires_at:
            return
        now = int(time.time())
        if self._expires_at <= now:
            self._set_status(STATUS_REAUTH_REQUIRED, txt.HA_REASON_TICKET_EXPIRED)
            self._notify_auth_failed()
            return
        remaining = self._expires_at - now
        if remaining <= TOKEN_REFRESH_SKEW_SECONDS:
            self._schedule_refresh_now()
            return
        refresh_at = self._expires_at - TOKEN_REFRESH_SKEW_SECONDS
        self._refresh_unsub = _track_point_in_utc_time(
            self._hass, self._handle_refresh_timer, refresh_at
        )

    def _handle_refresh_timer(self, _now: Any) -> None:
        self._refresh_unsub = None
        if self._stopping:
            return
        self._schedule_refresh_now()

    def _schedule_refresh_now(self, *, reconnect_after: bool = False) -> None:
        if reconnect_after:
            self._reconnect_after_refresh = True
        if self._stopping or self._refresh_inflight:
            return
        self._create_task(self._async_refresh_ticket_now())

    async def _async_refresh_ticket_now(self) -> None:
        if self._refresh_inflight:
            return
        self._refresh_inflight = True
        self._cancel_refresh_timer()
        try:
            now = int(time.time())
            if self._expires_at and self._expires_at <= now:
                self._set_status(STATUS_REAUTH_REQUIRED, txt.HA_REASON_TICKET_EXPIRED)
                self._notify_auth_failed()
                return
            try:
                bound = (
                    push_endpoints(self._endpoints)
                    if self._endpoints is not None
                    else None
                )
                try:
                    refreshed = await async_refresh_token(
                        self._hass, self._token, self._user_id, self._device_id
                    )
                finally:
                    if bound is not None:
                        reset_endpoints(bound)
            except Exception:  # pylint: disable=broad-except
                _LOGGER.warning("Formal ticket refresh failed", exc_info=True)
                self._set_status(
                    STATUS_REAUTH_REQUIRED, txt.HA_REASON_TICKET_REFRESH_FAILED
                )
                self._notify_auth_failed()
                return
            new_expires_at = self._validated_expires_at(
                refreshed.get("expires_at")
            )
            minimum_expiry = (
                int(time.time())
                + TOKEN_REFRESH_SKEW_SECONDS
                + TOKEN_REFRESH_MIN_INTERVAL_SECONDS
            )
            if new_expires_at is None or new_expires_at <= minimum_expiry:
                self._set_status(
                    STATUS_REAUTH_REQUIRED,
                    txt.HA_REASON_TICKET_TOO_SHORT,
                )
                self._notify_auth_failed()
                return
            self._token = str(refreshed.get("token") or self._token)
            self._expires_at = new_expires_at
            self._last_token_refresh_at = datetime.now().astimezone().isoformat(
                timespec="seconds"
            )
            _LOGGER.info(
                "ticket refreshed: expires_at=%s reconnect=%s",
                self._expires_at,
                self._reconnect_after_refresh,
            )
            self._update_config_entry()
            reconnect_after = self._reconnect_after_refresh
            self._set_status(
                self._baseline_status(),
                txt.HA_REASON_TICKET_REFRESHED_RECONNECT if reconnect_after else txt.HA_REASON_TICKET_REFRESHED,
            )
            self._notify_status_listeners()
            self._schedule_refresh()
            if reconnect_after and self._protocol_ready:
                await self.async_reconnect()
        finally:
            self._refresh_inflight = False
            self._reconnect_after_refresh = False

    @staticmethod
    def _validated_expires_at(value: Any) -> Optional[int]:
        if value in (None, "", 0):
            return None
        try:
            expires_at = int(value)
        except (TypeError, ValueError):
            return None
        if expires_at > 10_000_000_000:
            expires_at //= 1000
        return expires_at if expires_at > 0 else None

    def _baseline_status(self) -> str:
        if not self._gateway_url or not self._protocol_ready:
            return STATUS_WAITING_GATEWAY
        return STATUS_OFFLINE

    def _baseline_error(self) -> str:
        if not self._gateway_url or not self._protocol_ready:
            return txt.HA_REASON_NO_ENDPOINT
        return txt.HA_REASON_CONNECTING

    def _create_task(
        self,
        coroutine: Any,
        *,
        track: bool = True,
        background: bool = False,
        name: Optional[str] = None,
    ) -> Any:
        task: Any = None
        if background:
            task_name = name or "yuanbao_bridge_background"
            entry_create = getattr(self._entry, "async_create_background_task", None)
            if callable(entry_create):
                task = entry_create(self._hass, coroutine, task_name)
            else:
                hass_bg_create = getattr(
                    self._hass, "async_create_background_task", None
                )
                if callable(hass_bg_create):
                    task = hass_bg_create(coroutine, task_name)
        if task is None:
            create = getattr(self._hass, "async_create_task", None)
            task = (
                create(coroutine)
                if callable(create)
                else asyncio.create_task(coroutine)
            )
        if track:
            self._background_tasks.add(task)
            task.add_done_callback(self._background_tasks.discard)
        return task

    def _cancel_refresh_timer(self) -> None:
        unsub = self._refresh_unsub
        self._refresh_unsub = None
        if unsub is None:
            return
        try:
            unsub()
        except Exception:  # pylint: disable=broad-except
            _LOGGER.exception("Failed to cancel ticket refresh timer")

    def _update_config_entry(self) -> None:
        data = dict(self._entry.data)
        data[CONF_ACCESS_TOKEN] = self._token
        data[CONF_USER_ID] = self._user_id
        data[CONF_DEVICE_ID] = self._device_id
        data[CONF_TOKEN_EXPIRES_AT] = self._expires_at
        data[CONF_CHAIN_ISSUED_AT] = self._chain_issued_at
        self._hass.config_entries.async_update_entry(self._entry, data=data)

    def _notify_auth_failed(self) -> None:
        if self._on_auth_failed is None:
            return
        try:
            self._on_auth_failed()
        except Exception:  # pylint: disable=broad-except
            _LOGGER.exception("on_auth_failed callback failed")

    def _set_status(self, status: str, error: Optional[str] = None) -> None:
        changed = status != self._status or error != self._last_error
        self._status = status
        self._last_error = error
        if changed:
            _LOGGER.info("connection status: %s error=%s", status, error or "")
            self._notify_status_listeners()

    def _notify_status_listeners(self) -> None:
        for listener in list(self._status_listeners):
            listener()
