"""Stable, non-sensitive HA identity used by the production-facing client."""
from __future__ import annotations

import hashlib
from typing import Any

from homeassistant.helpers import instance_id

DEVICE_ID_PREFIX = "yb-ha:v1:"


async def async_get_ha_identity(hass: Any, *, salt: str = "") -> dict[str, str]:
    """Return the stable HA client id and display name without exposing core.uuid."""
    installation_id = await instance_id.async_get(hass)
    if not isinstance(installation_id, str) or not installation_id:
        raise ValueError("HA installation id is unavailable")
    seed = f"{DEVICE_ID_PREFIX}{installation_id}"
    if salt:
        seed = f"{seed}:{salt}"
    device_id = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:36]
    return {
        "device_id": device_id,
        "ha_name": hass.config.location_name or "Home Assistant",
    }
