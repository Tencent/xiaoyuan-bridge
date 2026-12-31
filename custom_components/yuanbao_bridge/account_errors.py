"""Policy and response structures for account QR login.

This module keeps the account backend's business-code table, response parsing
helpers and error mapping in one place. It does not perform network I/O.
"""
from __future__ import annotations

from dataclasses import dataclass, replace

from . import strings as txt
from typing import Any


class PairingError(Exception):
    """Account flow error. ``reason`` matches a config flow error key."""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(detail or reason)
        self.reason = reason


ACCOUNT_REASON_CANNOT_CONNECT = "cannot_connect"
ACCOUNT_REASON_INVALID_CODE = "invalid_code"
ACCOUNT_REASON_RETRY_LATER = "retry_later"
ACCOUNT_REASON_QRCODE_FAILED = "qrcode_failed"
ACCOUNT_REASON_ACCOUNT_CONFIG_ERROR = "account_config_error"
ACCOUNT_REASON_ACCOUNT_LOGIN_REQUIRED = "account_login_required"

ACCOUNT_ACTION_CONTINUE_POLL = "continue_poll"
ACCOUNT_ACTION_RETRY = "retry"
ACCOUNT_ACTION_RETRY_EXCHANGE = "retry_exchange"
ACCOUNT_ACTION_REFRESH_QR = "refresh_qr"
ACCOUNT_ACTION_CONFIG_ERROR = "config_error"
ACCOUNT_ACTION_LOGIN_REQUIRED = "login_required"
ACCOUNT_ACTION_QRCODE_FAILED = "qrcode_failed"

ACCOUNT_CODE_SUCCESS = 0
ACCOUNT_CODE_CONTINUE_POLL = 20060
ACCOUNT_EXCHANGE_RETRY_CODE = 20017
ACCOUNT_RETRY_DELAYS = (1, 2, 4)
ACCOUNT_EXCHANGE_MAX_RETRIES = 2

ACCOUNT_ABORT_REASONS = {
    ACCOUNT_REASON_CANNOT_CONNECT,
    ACCOUNT_REASON_QRCODE_FAILED,
    ACCOUNT_REASON_RETRY_LATER,
    ACCOUNT_REASON_ACCOUNT_CONFIG_ERROR,
    ACCOUNT_REASON_ACCOUNT_LOGIN_REQUIRED,
}


class AccountLoginError(PairingError):
    """Structured account login error used by the login flow and config flow."""

    def __init__(
        self,
        reason: str,
        detail: str = "",
        *,
        backend_code: int | None = None,
        timed_out: bool = False,
        retryable: bool = False,
    ) -> None:
        super().__init__(reason, detail)
        self.backend_code = backend_code
        self.timed_out = timed_out
        self.retryable = retryable


@dataclass(frozen=True)
class AccountResponse:
    code: int
    message: str
    data: dict[str, Any]


@dataclass(frozen=True)
class AccountCodePolicy:
    action: str
    reason: str
    detail: str
    retryable: bool = False


ACCOUNT_CODE_POLICY: dict[int, AccountCodePolicy] = {
    20002: AccountCodePolicy(
        ACCOUNT_ACTION_LOGIN_REQUIRED,
        ACCOUNT_REASON_ACCOUNT_LOGIN_REQUIRED,
        txt.LOGIN_APP_SESSION_EXPIRED,
    ),
    20005: AccountCodePolicy(
        ACCOUNT_ACTION_REFRESH_QR,
        ACCOUNT_REASON_INVALID_CODE,
        txt.LOGIN_INVALID_CREDENTIALS,
    ),
    20008: AccountCodePolicy(
        ACCOUNT_ACTION_RETRY,
        ACCOUNT_REASON_RETRY_LATER,
        txt.LOGIN_SERVICE_UNAVAILABLE,
        retryable=True,
    ),
    20017: AccountCodePolicy(
        ACCOUNT_ACTION_RETRY_EXCHANGE,
        ACCOUNT_REASON_RETRY_LATER,
        txt.LOGIN_TICKET_ISSUE_FAILED,
        retryable=True,
    ),
    20060: AccountCodePolicy(
        ACCOUNT_ACTION_CONTINUE_POLL,
        ACCOUNT_REASON_RETRY_LATER,
        txt.LOGIN_QR_PENDING,
    ),
    20061: AccountCodePolicy(
        ACCOUNT_ACTION_REFRESH_QR,
        ACCOUNT_REASON_INVALID_CODE,
        txt.LOGIN_QR_CANCELLED,
    ),
    20062: AccountCodePolicy(
        ACCOUNT_ACTION_REFRESH_QR,
        ACCOUNT_REASON_INVALID_CODE,
        txt.LOGIN_QR_USED,
    ),
    20063: AccountCodePolicy(
        ACCOUNT_ACTION_REFRESH_QR,
        ACCOUNT_REASON_INVALID_CODE,
        txt.LOGIN_QR_INVALID,
    ),
    20064: AccountCodePolicy(
        ACCOUNT_ACTION_CONFIG_ERROR,
        ACCOUNT_REASON_ACCOUNT_CONFIG_ERROR,
        txt.LOGIN_CONFIG_UNAVAILABLE,
    ),
    20065: AccountCodePolicy(
        ACCOUNT_ACTION_REFRESH_QR,
        ACCOUNT_REASON_INVALID_CODE,
        txt.LOGIN_TOO_FREQUENT,
    ),
    20066: AccountCodePolicy(
        ACCOUNT_ACTION_LOGIN_REQUIRED,
        ACCOUNT_REASON_ACCOUNT_LOGIN_REQUIRED,
        txt.LOGIN_ACCOUNT_REQUIREMENT,
    ),
    20067: AccountCodePolicy(
        ACCOUNT_ACTION_REFRESH_QR,
        ACCOUNT_REASON_INVALID_CODE,
        txt.LOGIN_QR_EXPIRED,
    ),
}

DEFAULT_ACCOUNT_CODE_POLICY = AccountCodePolicy(
    ACCOUNT_ACTION_QRCODE_FAILED,
    ACCOUNT_REASON_QRCODE_FAILED,
    txt.LOGIN_FAILED,
)

ACCOUNT_CODE_RETRYABLE = {
    code for code, policy in ACCOUNT_CODE_POLICY.items() if policy.retryable
}
ACCOUNT_CODE_REFRESH_QR = {
    code
    for code, policy in ACCOUNT_CODE_POLICY.items()
    if policy.action == ACCOUNT_ACTION_REFRESH_QR
}
ACCOUNT_CODE_CONFIG_ERROR = {
    code
    for code, policy in ACCOUNT_CODE_POLICY.items()
    if policy.action == ACCOUNT_ACTION_CONFIG_ERROR
}
ACCOUNT_CODE_LOGIN_REQUIRED = {
    code
    for code, policy in ACCOUNT_CODE_POLICY.items()
    if policy.action == ACCOUNT_ACTION_LOGIN_REQUIRED
}


def safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def coerce_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "y"}
    return bool(value)


def coerce_code(value: Any) -> int:
    if value in (None, "", 0, "0"):
        return ACCOUNT_CODE_SUCCESS
    try:
        return int(value)
    except (TypeError, ValueError):
        return -1


def parse_account_response(payload: Any) -> AccountResponse:
    if not isinstance(payload, dict):
        raise AccountLoginError(
            ACCOUNT_REASON_CANNOT_CONNECT,
            "account service returned an invalid response",
        )
    data = payload.get("data")
    if not isinstance(data, dict):
        data = {}
    error = payload.get("error")
    if isinstance(error, dict):
        return AccountResponse(
            code=coerce_code(error.get("code")),
            message=str(error.get("message") or payload.get("message") or ""),
            data=data,
        )
    return AccountResponse(
        code=coerce_code(payload.get("code")),
        message=str(payload.get("message") or ""),
        data=data,
    )


def classify_business_code(code: int, stage: str) -> AccountCodePolicy:
    policy = ACCOUNT_CODE_POLICY.get(code, DEFAULT_ACCOUNT_CODE_POLICY)
    if code == 20005 and stage == "getCode":
        return replace(
            policy,
            action=ACCOUNT_ACTION_CONFIG_ERROR,
            reason=ACCOUNT_REASON_ACCOUNT_CONFIG_ERROR,
        )
    return policy


def business_detail(code: int) -> str:
    return ACCOUNT_CODE_POLICY.get(code, DEFAULT_ACCOUNT_CODE_POLICY).detail


def raise_business_error(code: int, stage: str) -> None:
    policy = classify_business_code(code, stage)
    raise AccountLoginError(
        policy.reason,
        policy.detail,
        backend_code=code,
        retryable=policy.retryable,
    )


def normalise_expire_at(value: Any) -> int | None:
    if value in (None, "", 0):
        return None
    expire_at = safe_int(value, 0)
    if expire_at <= 0:
        return None
    if expire_at > 10_000_000_000:
        expire_at //= 1000
    return expire_at
