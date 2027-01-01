"""XiaoYuan HA bridge integration setup."""
from __future__ import annotations

import logging
import os
from typing import Any

from .const import (
    CONF_ACCESS_TOKEN,
    CONF_CHAIN_ISSUED_AT,
    CONF_DEVICE_ID,
    CONF_TOKEN_EXPIRES_AT,
    CONF_USER_ID,
    DOMAIN,
    ENV_LABELS,
    HA_WS_PROTOCOL_READY,
    PLATFORMS,
    TITLE,
    endpoints_for_entry,
)

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(hass: Any, entry: Any) -> bool:
    """Start the formal credential lifecycle and connection shell."""
    from .ha_adapter import HAAssistAdapter
    from .ha_ws_client import HaBridgeClient
    from .identity import async_get_ha_identity
    from .request_store import RequestDeduplicator

    identity = await async_get_ha_identity(hass)
    _LOGGER.info(
        "HA identity ready: device_id=%s, ha_name=%s",
        identity["device_id"],
        identity["ha_name"],
    )

    if not entry.title:
        hass.config_entries.async_update_entry(entry, title=TITLE)

    device_id = str(entry.data.get(CONF_DEVICE_ID) or identity["device_id"])
    token = str(entry.data.get(CONF_ACCESS_TOKEN) or "")
    user_id = str(entry.data.get(CONF_USER_ID) or "")
    expires_at = int(entry.data.get(CONF_TOKEN_EXPIRES_AT) or 0)
    chain_issued_at = int(entry.data.get(CONF_CHAIN_ISSUED_AT) or 0)
    endpoints = endpoints_for_entry(entry)

    _LOGGER.info(
        "bridge starting: env=%s gateway=%s account=%s package_type=%s "
        "protocol_ready=%s has_token=%s user_id=%s",
        ENV_LABELS.get(endpoints.env, endpoints.env),
        endpoints.gateway_url,
        endpoints.account_base_url,
        endpoints.package_type,
        HA_WS_PROTOCOL_READY,
        bool(token),
        user_id,
    )
    deduplicator = RequestDeduplicator(
        _request_store_path(
            hass,
            entry.entry_id,
            migrate_legacy=(device_id == identity["device_id"]),
        )
    )
    await deduplicator.load()
    client = HaBridgeClient(
        hass,
        entry,
        HAAssistAdapter(hass, deduplicator=deduplicator),
        gateway_url=endpoints.gateway_url,
        endpoints=endpoints,
        protocol_ready=HA_WS_PROTOCOL_READY,
        token=token,
        user_id=user_id,
        device_id=device_id,
        expires_at=expires_at,
        chain_issued_at=chain_issued_at,
        on_auth_failed=lambda: entry.async_start_reauth(hass),
    )
    bucket = hass.data.setdefault(DOMAIN, {})
    logout_by_device = bucket.get("logout_biz_data_by_device")
    logout_biz_data = (
        logout_by_device.pop(device_id, None)
        if isinstance(logout_by_device, dict)
        else None
    )
    if logout_biz_data:
        client.mark_logout(logout_biz_data)
    bucket[entry.entry_id] = client
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    await client.start()
    return True


def _request_store_path(
    hass: Any,
    entry_id: str | None = None,
    *,
    migrate_legacy: bool = False,
) -> str | None:
    path = getattr(getattr(hass, "config", None), "path", None)
    if not callable(path):
        return None
    legacy_path = path(".yuanbao_bridge_requests.json")
    if not entry_id:
        return legacy_path
    scoped_path = path(f".yuanbao_bridge_requests_{entry_id}.json")
    if migrate_legacy and not os.path.exists(scoped_path) and os.path.exists(legacy_path):
        try:
            os.replace(legacy_path, scoped_path)
        except OSError as err:
            _LOGGER.warning("Failed to migrate legacy request store: %s", err)
    return scoped_path


async def async_unload_entry(hass: Any, entry: Any) -> bool:
    """Unload status entities, then stop the formal connection shell."""
    await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    client = hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
    if client:
        await client.stop()
    return True


async def async_remove_entry(hass: Any, entry: Any) -> None:
    """Queue the logout report for the long-connection layer to send."""
    from .ha_report import LOGOUT_INTEGRATION_REMOVED, build_logout_biz_data

    store = getattr(hass, "data", None)
    if store is None:
        return
    biz_data = build_logout_biz_data(LOGOUT_INTEGRATION_REMOVED)
    bucket = store.setdefault(DOMAIN, {})
    bucket["logout_biz_data"] = biz_data
    device_id = str((getattr(entry, "data", None) or {}).get(CONF_DEVICE_ID) or "")
    if device_id:
        bucket.setdefault("logout_biz_data_by_device", {})[device_id] = biz_data
    client = bucket.get(entry.entry_id)
    if client is not None:
        client.mark_logout(biz_data)
