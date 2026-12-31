"""Stable error kinds for ha_command_result (protocol v0.13 extension).

The bridge classifies every user-visible failure into one of these semantic
kinds so the App/backend can render localized text without parsing vendor
messages. Vendor integrations raise English ``HomeAssistantError`` strings
(HA never localizes ``__str__``), so classification must happen here where the
exception, ``translation_key``, vendor domain and live entity state are all
available.

Wire contract (agreed with backend):

* ``code != 0`` normally means ``biz_data`` is an empty string (protocol 4.9).
* The single exception is ``code = 5001``: it carries no sub-semantics of its
  own, so ``biz_data`` becomes ``{"error_kind": "<kind>"}``.
* Codes 4001/4003/4004/4005/4009/4029 keep an empty ``biz_data``; the backend
  maps them from ``code`` alone, exactly as before.

``ERROR_KIND_*`` values are part of the wire protocol: never rename them.
"""
from __future__ import annotations

# --- Kinds that add information beyond the result code (sent over the wire) ---
# These are the only kinds the backend cannot derive from ``code``.
ERROR_KIND_DEVICE_OFF = "device_off"
ERROR_KIND_MODE_NOT_SUPPORT_TEMP = "mode_not_support_temp"
ERROR_KIND_VALUE_OUT_OF_RANGE = "value_out_of_range"
ERROR_KIND_MODE_NOT_SUPPORTED = "mode_not_supported"
ERROR_KIND_DEVICE_NOT_RESPONDING = "device_not_responding"
ERROR_KIND_AUTH_EXPIRED = "auth_expired"
ERROR_KIND_COMMAND_REJECTED = "command_rejected"

# --- Kinds that mirror an existing result code ------------------------------
# Kept so internal raise sites can name their intent, but they are never sent:
# the backend already distinguishes them by ``code``. Do not add these to a
# 5001 payload.
ERROR_KIND_INVALID_PARAMS = "invalid_params"
ERROR_KIND_FORBIDDEN = "forbidden"
ERROR_KIND_ENTITY_NOT_FOUND = "entity_not_found"
ERROR_KIND_DEVICE_OFFLINE = "device_offline"
ERROR_KIND_MODEL_MISMATCH = "model_mismatch"
ERROR_KIND_DEVICE_BUSY = "device_busy"
ERROR_KIND_COMMAND_TIMEOUT = "command_timeout"
ERROR_KIND_INTERNAL = "internal"

# Kinds that carry information the result code cannot express.
WIRE_ERROR_KINDS = frozenset({
    ERROR_KIND_DEVICE_OFF,
    ERROR_KIND_MODE_NOT_SUPPORT_TEMP,
    ERROR_KIND_VALUE_OUT_OF_RANGE,
    ERROR_KIND_MODE_NOT_SUPPORTED,
    ERROR_KIND_DEVICE_NOT_RESPONDING,
    ERROR_KIND_AUTH_EXPIRED,
    ERROR_KIND_COMMAND_REJECTED,
})

# Kinds that only restate a result code.
CODE_MIRROR_KINDS = frozenset({
    ERROR_KIND_INVALID_PARAMS,
    ERROR_KIND_FORBIDDEN,
    ERROR_KIND_ENTITY_NOT_FOUND,
    ERROR_KIND_DEVICE_OFFLINE,
    ERROR_KIND_MODEL_MISMATCH,
    ERROR_KIND_DEVICE_BUSY,
    ERROR_KIND_COMMAND_TIMEOUT,
    ERROR_KIND_INTERNAL,
})

ERROR_KINDS = WIRE_ERROR_KINDS | CODE_MIRROR_KINDS

# Default kind for each result code, used when a raise site has no finer kind.
RESULT_CODE_KINDS = {
    4001: ERROR_KIND_INVALID_PARAMS,
    4003: ERROR_KIND_FORBIDDEN,
    4004: ERROR_KIND_ENTITY_NOT_FOUND,
    4005: ERROR_KIND_DEVICE_OFFLINE,
    4009: ERROR_KIND_MODEL_MISMATCH,
    4029: ERROR_KIND_DEVICE_BUSY,
    5001: ERROR_KIND_INTERNAL,
}
