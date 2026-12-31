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

from . import strings as txt

MODEL_MISMATCH_MESSAGE = txt.APP_MODEL_MISMATCH
BUSY_MESSAGE = txt.APP_BUSY
