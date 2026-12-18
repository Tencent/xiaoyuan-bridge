"""Business result codes for ha_command_result (protocol v0.7 section 5.1).

These are a separate namespace from the connection-layer close/kickout codes in
conn_protocol.py, even where the numeric values overlap.
"""
from __future__ import annotations

RESULT_OK = 0
RESULT_INVALID_PARAMS = 4001
RESULT_FORBIDDEN = 4003
RESULT_ENTITY_NOT_FOUND = 4004
RESULT_UNAVAILABLE = 4005
RESULT_MODEL_MISMATCH = 4009
RESULT_BUSY = 4029
RESULT_INTERNAL_ERROR = 5001

RESULT_SERVICE_CODES = {
    RESULT_OK: 0,
    RESULT_INVALID_PARAMS: 1001,
    RESULT_FORBIDDEN: 2005,
    RESULT_ENTITY_NOT_FOUND: 2005,
    RESULT_UNAVAILABLE: 2009,
    RESULT_MODEL_MISMATCH: 2008,
    RESULT_BUSY: 4290,
    RESULT_INTERNAL_ERROR: 2006,
}

MODEL_MISMATCH_MESSAGE = "型号与实体不符，实际为 {model}"
BUSY_MESSAGE = "HA客户端忙，请稍后再试"
