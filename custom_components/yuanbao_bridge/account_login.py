"""Mode A QR login against the XiaoYuan account backend.

The HA plugin is the login side. It calls only getCode, checkStatus, exchange and
the existing token/refresh endpoint. App-side getInfo/confirm are not called here.
"""
from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import time
from typing import Any
from urllib.parse import quote, urlparse

import aiohttp

from . import strings as txt
from .account_errors import (
    ACCOUNT_ACTION_CONTINUE_POLL,
    ACCOUNT_ACTION_RETRY_EXCHANGE,
    ACCOUNT_CODE_SUCCESS,
    ACCOUNT_EXCHANGE_MAX_RETRIES,
    ACCOUNT_REASON_ACCOUNT_CONFIG_ERROR,
    ACCOUNT_REASON_CANNOT_CONNECT,
    ACCOUNT_REASON_INVALID_CODE,
    ACCOUNT_REASON_QRCODE_FAILED,
    ACCOUNT_REASON_RETRY_LATER,
    ACCOUNT_RETRY_DELAYS,
    AccountLoginError,
    AccountResponse,
    business_detail,
    classify_business_code,
    coerce_bool,
    normalise_expire_at,
    parse_account_response,
    raise_business_error,
    safe_int,
)
from .const import (
    ACCOUNT_BASE_URL,
    ACCOUNT_HEADER_APP_VERSION,
    ACCOUNT_HEADER_BOT_VERSION,
    ACCOUNT_HEADER_OPERATION_SYSTEM,
    ACCOUNT_HEADER_OS_VERSION,
    ACCOUNT_HTTP_TIMEOUT_SECONDS,
    ACCOUNT_INSTANCE_ID,
    HA_OPERATION_SYSTEM,
    ACCOUNT_PATH_CHECK_STATUS,
    ACCOUNT_PATH_EXCHANGE,
    ACCOUNT_PATH_GET_CODE,
    ACCOUNT_PATH_REFRESH,
    ACCOUNT_PRODUCT,
    ACCOUNT_ROUTE_ENV,
    ACCOUNT_SCENE,
    ACCOUNT_SOURCE,
    ENV_PRE,
    ENV_TEST,
    HEADER_TARGET_ENV,
    PLUGIN_VERSION,
    BridgeEndpoints,
    account_version,
    get_ha_version,
    get_haos_version,
)

_BOUND_ENDPOINTS: contextvars.ContextVar[BridgeEndpoints | None] = contextvars.ContextVar(
    "yuanbao_bridge_endpoints", default=None
)


def push_endpoints(endpoints: BridgeEndpoints) -> contextvars.Token[BridgeEndpoints | None]:
    """Bind endpoints for this task and tasks created while it is bound."""
    return _BOUND_ENDPOINTS.set(endpoints)


def reset_endpoints(token: contextvars.Token[BridgeEndpoints | None]) -> None:
    _BOUND_ENDPOINTS.reset(token)


def _active_endpoints() -> BridgeEndpoints:
    bound = _BOUND_ENDPOINTS.get()
    if bound is not None:
        return bound
    return BridgeEndpoints(
        env="",
        account_base_url=ACCOUNT_BASE_URL,
        route_env=ACCOUNT_ROUTE_ENV,
        gateway_url="",
        package_type="",
        relay_upstream_url="",
        announce_env=False,
    )

REFRESH_QR_HINT = txt.LOGIN_REFRESH_QR_HINT

_TIMEOUT_ERRORS: tuple[type[BaseException], ...] = (asyncio.TimeoutError,)
if hasattr(aiohttp, "ServerTimeoutError"):
    _TIMEOUT_ERRORS += (aiohttp.ServerTimeoutError,)


def _get_session(hass: Any) -> Any:
    from homeassistant.helpers.aiohttp_client import async_get_clientsession

    return async_get_clientsession(hass)


def _headers(
    device_id: str,
    *,
    ha_name: str | None = None,
    token: str | None = None,
    user_id: str | None = None,
    os_version: str = "",
) -> dict[str, str]:
    headers = {
        "Content-Type": "application/json",
        "X-Product": ACCOUNT_PRODUCT,
        "X-Instance-Id": ACCOUNT_INSTANCE_ID,
        "X-Unique-Id": device_id,
        "X-Source": ACCOUNT_SOURCE,
        ACCOUNT_HEADER_BOT_VERSION: account_version(get_ha_version()),
        ACCOUNT_HEADER_APP_VERSION: account_version(PLUGIN_VERSION),
        ACCOUNT_HEADER_OPERATION_SYSTEM: HA_OPERATION_SYSTEM,
        ACCOUNT_HEADER_OS_VERSION: account_version(os_version),
    }
    endpoints = _active_endpoints()
    if endpoints.route_env:
        headers["x-route-env"] = endpoints.route_env
    if endpoints.announce_env and endpoints.env in {ENV_TEST, ENV_PRE}:
        headers[HEADER_TARGET_ENV] = endpoints.env
    if ha_name:
        headers["X-Device-Name"] = quote(ha_name, safe="")
    if token:
        headers["X-Token"] = token
        headers["X-ID"] = user_id or ""
    return headers


_LOGGER = logging.getLogger(__name__)


async def _http_error_detail(response: Any) -> str:
    text = await response.text()
    try:
        payload = json.loads(text)
    except ValueError:
        return text[:200]
    if not isinstance(payload, dict):
        return text[:200]
    error = payload.get("error")
    source = error if isinstance(error, dict) else payload
    return f"code={source.get('code')} message={source.get('message')}"


async def _post(
    hass: Any,
    path: str,
    body: dict[str, Any],
    *,
    device_id: str,
    ha_name: str | None = None,
    token: str | None = None,
    user_id: str | None = None,
) -> AccountResponse:
    endpoints = _active_endpoints()
    if not endpoints.account_base_url:
        raise AccountLoginError(
            ACCOUNT_REASON_ACCOUNT_CONFIG_ERROR,
            txt.LOGIN_RELAY_REQUIRED,
        )
    url = f"{endpoints.account_base_url}{path}"
    session = _get_session(hass)
    try:
        async with session.post(
            url,
            json=body,
            headers=_headers(
                device_id,
                ha_name=ha_name,
                token=token,
                user_id=user_id,
                os_version=get_haos_version(hass),
            ),
            timeout=aiohttp.ClientTimeout(total=ACCOUNT_HTTP_TIMEOUT_SECONDS),
        ) as response:
            if not 200 <= response.status < 300:
                detail = await _http_error_detail(response)
                _LOGGER.warning(
                    "Account request %s returned HTTP %s: %s",
                    path,
                    response.status,
                    detail,
                )
                raise AccountLoginError(
                    ACCOUNT_REASON_CANNOT_CONNECT,
                    f"account service HTTP {response.status}: {detail}",
                    timed_out=response.status in {408, 504},
                )
            payload = await response.json(content_type=None)
            code = payload.get("code") if isinstance(payload, dict) else None
            _LOGGER.info(
                "Account request %s completed: HTTP %s code=%s",
                path,
                response.status,
                code,
            )
    except AccountLoginError:
        raise
    except _TIMEOUT_ERRORS as err:
        _LOGGER.warning("Account request %s timed out", path)
        raise AccountLoginError(
            ACCOUNT_REASON_CANNOT_CONNECT,
            "account service request timed out",
            timed_out=True,
        ) from err
    except Exception as err:
        _LOGGER.warning(
            "Account request %s failed: %s: %s", path, type(err).__name__, err
        )
        raise AccountLoginError(
            ACCOUNT_REASON_CANNOT_CONNECT,
            "account service request failed",
        ) from err
    return parse_account_response(payload)


async def _post_get_code_with_retry(
    hass: Any,
    device_id: str,
    ha_name: str,
) -> dict[str, Any]:
    last_error: AccountLoginError | None = None
    for attempt in range(len(ACCOUNT_RETRY_DELAYS) + 1):
        try:
            response = await _post(
                hass,
                ACCOUNT_PATH_GET_CODE,
                {"scene": ACCOUNT_SCENE},
                device_id=device_id,
                ha_name=ha_name,
            )
        except AccountLoginError as err:
            last_error = err
            if err.timed_out and attempt < len(ACCOUNT_RETRY_DELAYS):
                await asyncio.sleep(ACCOUNT_RETRY_DELAYS[attempt])
                continue
            raise
        if response.code == ACCOUNT_CODE_SUCCESS:
            return response.data
        policy = classify_business_code(response.code, "getCode")
        if policy.retryable and attempt < len(ACCOUNT_RETRY_DELAYS):
            last_error = AccountLoginError(
                ACCOUNT_REASON_RETRY_LATER,
                policy.detail,
                backend_code=response.code,
                retryable=True,
            )
            await asyncio.sleep(ACCOUNT_RETRY_DELAYS[attempt])
            continue
        raise_business_error(response.code, "getCode")
    if last_error is not None:
        raise last_error
    raise AccountLoginError(
        ACCOUNT_REASON_RETRY_LATER,
        txt.LOGIN_SERVICE_RETRY,
        retryable=True,
    )


async def async_begin_qr(
    hass: Any, device_id: str, ha_name: str
) -> dict[str, Any]:
    """Create one QR login session. accessCode stays in the config-flow memory."""
    data = await _post_get_code_with_retry(hass, device_id, ha_name)
    required = ("scanCode", "accessCode", "scanUrl", "expiresIn", "pollInterval")
    if any(not data.get(key) for key in required):
        raise AccountLoginError(
            ACCOUNT_REASON_CANNOT_CONNECT, "getCode response is incomplete"
        )
    scan_url = str(data["scanUrl"])
    parsed = urlparse(scan_url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise AccountLoginError(
            ACCOUNT_REASON_CANNOT_CONNECT, "scanUrl is not an absolute HTTP URL"
        )
    return {
        "scanCode": str(data["scanCode"]),
        "accessCode": str(data["accessCode"]),
        "scanUrl": scan_url,
        "expiresIn": max(1, safe_int(data["expiresIn"], 1)),
        "pollInterval": max(1, safe_int(data["pollInterval"], 2)),
        "device_id": device_id,
    }


async def _confirm_exchange_timeout(
    hass: Any, scan_code: str, access_code: str, device_id: str
) -> None:
    try:
        response = await _post(
            hass,
            ACCOUNT_PATH_CHECK_STATUS,
            {"scanCode": scan_code, "accessCode": access_code},
            device_id=device_id,
        )
    except AccountLoginError as err:
        raise AccountLoginError(
            ACCOUNT_REASON_INVALID_CODE,
            txt.LOGIN_EXCHANGE_TIMEOUT.format(hint=REFRESH_QR_HINT),
            timed_out=err.timed_out,
        ) from err
    if response.code != ACCOUNT_CODE_SUCCESS:
        raise AccountLoginError(
            ACCOUNT_REASON_INVALID_CODE,
            business_detail(response.code),
            backend_code=response.code,
        )
    status = safe_int(response.data.get("status"), -1)
    if status == 5:
        raise AccountLoginError(
            ACCOUNT_REASON_INVALID_CODE,
            txt.LOGIN_TICKET_NOT_RECEIVED.format(hint=REFRESH_QR_HINT),
            backend_code=20062,
        )
    raise AccountLoginError(
        ACCOUNT_REASON_INVALID_CODE,
        txt.LOGIN_EXCHANGE_UNCERTAIN.format(hint=REFRESH_QR_HINT),
        backend_code=20062,
    )


async def _exchange_credential(
    hass: Any, scan_code: str, access_code: str, device_id: str
) -> dict[str, Any]:
    attempts = 0
    while True:
        try:
            response = await _post(
                hass,
                ACCOUNT_PATH_EXCHANGE,
                {"scanCode": scan_code, "accessCode": access_code},
                device_id=device_id,
            )
        except AccountLoginError as err:
            if err.timed_out:
                await _confirm_exchange_timeout(
                    hass, scan_code, access_code, device_id
                )
            raise
        if response.code == ACCOUNT_CODE_SUCCESS:
            data = response.data
            token = str(data.get("token") or "")
            user_id = str(data.get("userId") or "")
            expires_in = safe_int(data.get("expiresIn"), 0)
            if not token or not user_id or expires_in <= 0:
                raise AccountLoginError(
                    ACCOUNT_REASON_CANNOT_CONNECT,
                    "exchange response is incomplete",
                )
            issued_at = int(time.time())
            return {
                "token": token,
                "user_id": user_id,
                "user_type": str(data.get("userType") or ""),
                "expires_in": expires_in,
                "expires_at": issued_at + expires_in,
                "chain_issued_at": issued_at,
                "device_id": device_id,
            }
        policy = classify_business_code(response.code, "exchange")
        if (
            policy.action == ACCOUNT_ACTION_RETRY_EXCHANGE
            and attempts < ACCOUNT_EXCHANGE_MAX_RETRIES
        ):
            attempts += 1
            await asyncio.sleep(ACCOUNT_RETRY_DELAYS[attempts - 1])
            continue
        raise_business_error(response.code, "exchange")


async def async_wait_qr(hass: Any, session: dict[str, Any]) -> dict[str, Any]:
    """Poll checkStatus and exchange exactly once after status=2."""
    scan_code = str(session["scanCode"])
    access_code = str(session["accessCode"])
    device_id = str(session["device_id"])
    poll_interval = max(1, safe_int(session.get("pollInterval"), 2))
    expires_in = max(1, safe_int(session.get("expiresIn"), 120))
    deadline = time.monotonic() + expires_in
    transient_retries = 0

    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise AccountLoginError(
                ACCOUNT_REASON_INVALID_CODE, txt.LOGIN_QR_EXPIRED_SHORT
            )
        try:
            response = await _post(
                hass,
                ACCOUNT_PATH_CHECK_STATUS,
                {"scanCode": scan_code, "accessCode": access_code},
                device_id=device_id,
            )
        except AccountLoginError as err:
            if err.timed_out and transient_retries < len(ACCOUNT_RETRY_DELAYS):
                delay = max(poll_interval, ACCOUNT_RETRY_DELAYS[transient_retries])
                transient_retries += 1
                await asyncio.sleep(min(delay, max(1, int(remaining))))
                continue
            raise

        if response.code != ACCOUNT_CODE_SUCCESS:
            policy = classify_business_code(response.code, "checkStatus")
            if policy.action == ACCOUNT_ACTION_CONTINUE_POLL:
                await asyncio.sleep(min(poll_interval, max(1, int(remaining))))
                continue
            if policy.retryable:
                if transient_retries < len(ACCOUNT_RETRY_DELAYS):
                    delay = max(
                        poll_interval,
                        ACCOUNT_RETRY_DELAYS[transient_retries],
                    )
                    transient_retries += 1
                    await asyncio.sleep(min(delay, max(1, int(remaining))))
                    continue
                raise_business_error(response.code, "checkStatus")
            raise_business_error(response.code, "checkStatus")

        transient_retries = 0
        data = response.data
        if not data:
            raise AccountLoginError(
                ACCOUNT_REASON_CANNOT_CONNECT,
                "checkStatus response is empty",
            )
        status = safe_int(data.get("status"), -1)
        server_expires_in = safe_int(data.get("expiresIn"), 0)
        if server_expires_in <= 0:
            raise AccountLoginError(
                ACCOUNT_REASON_INVALID_CODE, txt.LOGIN_QR_EXPIRED_SHORT
            )
        if status == 2:
            return await _exchange_credential(
                hass, scan_code, access_code, device_id
            )
        if status in (0, 1):
            await asyncio.sleep(
                min(poll_interval, server_expires_in, max(1, int(remaining)))
            )
            continue
        if status in (3, 4, 5):
            raise AccountLoginError(
                ACCOUNT_REASON_INVALID_CODE,
                txt.LOGIN_SESSION_FINAL.format(status=status),
            )
        raise AccountLoginError(
            ACCOUNT_REASON_QRCODE_FAILED,
            f"unexpected scan status={status}",
        )


async def async_refresh_token(
    hass: Any, token: str, user_id: str, device_id: str
) -> dict[str, Any]:
    """Refresh the formal Mode A ticket using the same stable X-Unique-Id."""
    response = await _post(
        hass,
        ACCOUNT_PATH_REFRESH,
        {"tokenType": "login"},
        device_id=device_id,
        token=token,
        user_id=user_id,
    )
    if response.code != ACCOUNT_CODE_SUCCESS:
        raise AccountLoginError(
            ACCOUNT_REASON_CANNOT_CONNECT,
            "ticket refresh was rejected by the account service",
            backend_code=response.code,
        )
    data = response.data
    need_update = coerce_bool(data.get("needUpdate"))
    token_info = data.get("tokenInfo") or {}
    if not isinstance(token_info, dict):
        token_info = {}
    new_token = str(token_info.get("token") or "")
    expire_at = normalise_expire_at(token_info.get("expireAt"))
    if need_update and not new_token:
        raise AccountLoginError(
            ACCOUNT_REASON_CANNOT_CONNECT, "refresh response missing token"
        )
    return {
        "token": new_token if need_update else token,
        "expires_at": expire_at,
        "need_update": need_update,
    }
