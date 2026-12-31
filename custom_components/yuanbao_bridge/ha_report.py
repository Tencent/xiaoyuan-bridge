"""Local builders for ha_report biz_data (protocol v0.12 sections 4.5-4.7)."""
from __future__ import annotations

import json
from typing import Any

from . import strings as txt
from .const import DOMAIN, MAX_ACCOUNT_VERSION_BYTES

REPORT_TYPE_ONLINE = "online"
REPORT_TYPE_UPDATE = "update"
REPORT_TYPE_LOGOUT = "logout"
REPORT_CODE_INTERNAL_ERROR = 5000
LOGOUT_INTEGRATION_REMOVED = "integration_removed"
LOGOUT_USER_LOGOUT = "user_logout"
MAX_HA_NAME_CHARS = 128
MAX_INTEGRATIONS_BYTES = 512


class ReportDataError(ValueError):
    """The online payload violates the protocol 4.5 field limits (1001)."""


def build_online_biz_data(
    ha_name: str, ha_version: str, plugin_version: str,
    integrations: list[dict[str, Any]] | None = None,
) -> str:
    items = integrations or []
    _validate_online(ha_name, ha_version, plugin_version, items)
    return json.dumps({
        "ha_name": ha_name,
        "ha_version": ha_version,
        "plugin_version": plugin_version,
        "integrations": items,
    }, ensure_ascii=False)


def _validate_online(
    ha_name: str, ha_version: str, plugin_version: str,
    items: list[dict[str, Any]],
) -> None:
    if not ha_name or len(ha_name) > MAX_HA_NAME_CHARS:
        raise ReportDataError(txt.VALIDATION_HA_NAME_LENGTH)
    for name, value in (("ha_version", ha_version), ("plugin_version", plugin_version)):
        if len(value.encode("utf-8")) > MAX_ACCOUNT_VERSION_BYTES:
            raise ReportDataError(txt.VALIDATION_VERSION_TOO_LONG.format(name=name, max=MAX_ACCOUNT_VERSION_BYTES))
    if len(json.dumps(items, ensure_ascii=False).encode("utf-8")) > MAX_INTEGRATIONS_BYTES:
        raise ReportDataError(txt.VALIDATION_INTEGRATIONS_TOO_LONG)


def build_logout_biz_data(reason: str) -> str:
    return json.dumps({"reason": reason}, ensure_ascii=False)


def collect_integrations(hass: Any) -> list[dict[str, str]]:
    """Protocol 4.5: installed integrations and their versions, capped at 512 bytes."""
    getter = getattr(getattr(hass, "config_entries", None), "async_entries", None)
    if getter is None:
        return []
    seen: dict[str, dict[str, str]] = {}
    for entry in getter():
        domain = str(getattr(entry, "domain", "") or "")
        if not domain or domain == DOMAIN:
            continue
        seen[domain] = {
            "domain": domain,
            "version": str(getattr(entry, "version", "") or ""),
        }
    return _trim_integrations([seen[key] for key in sorted(seen)])


def _trim_integrations(items: list[dict[str, str]]) -> list[dict[str, str]]:
    while items and len(json.dumps(items, ensure_ascii=False).encode("utf-8")) > MAX_INTEGRATIONS_BYTES:
        items.pop()
    return items


REPORT_STOP_CODES = {0, 1001, 2001}
REPORT_FIXED_RETRY_DELAYS = {4290: 60.0, 2010: 1800.0}


def report_retry_delay(
    code: int, report_type: str, attempt: int = 0,
) -> float | None:
    """Protocol 5.4: returns the retry delay in seconds, or None to stop."""
    if code in REPORT_STOP_CODES or report_type == "logout":
        return None
    if code in REPORT_FIXED_RETRY_DELAYS:
        return REPORT_FIXED_RETRY_DELAYS[code]
    if code == 5000:
        return _internal_report_retry(report_type, attempt)
    return None


def _internal_report_retry(report_type: str, attempt: int) -> float | None:
    if report_type == "update":
        return 5.0 if attempt == 0 else None
    return min(300.0, 5.0 * (2 ** max(0, attempt)))
