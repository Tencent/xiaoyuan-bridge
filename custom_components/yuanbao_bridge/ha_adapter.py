"""Home Assistant adapter for the XiaoYuan entity tools.

Connectors call the yb_* tools. Assist tools are not advertised: their empty
schema would let a caller bypass the entity action whitelist.
"""
from __future__ import annotations

import asyncio
from typing import Any

from .request_store import RequestDeduplicator
from .error_kinds import ERROR_KIND_INTERNAL
from .result_codes import (
    BUSY_MESSAGE,
    RESULT_BUSY,
    RESULT_INTERNAL_ERROR,
    RESULT_OK,
)
from .yb_tools import YB_TOOL_NAMES, YB_TOOL_SPECS, YBToolError, async_call_yb_tool

MAX_CONCURRENT_COMMANDS = 4


class HAAssistAdapter:
    """Expose XiaoYuan entity tools through the bridge."""

    def __init__(
        self, hass: Any, deduplicator: RequestDeduplicator | None = None,
        max_concurrent_commands: int = MAX_CONCURRENT_COMMANDS,
    ) -> None:
        self._hass = hass
        self._deduplicator = deduplicator
        self._max_concurrent_commands = max_concurrent_commands
        self._active = 0
        self._guard = asyncio.Lock()
        self._inflight: dict[str, asyncio.Task[dict[str, Any]]] = {}

    async def async_list_tools(self) -> list[dict[str, Any]]:
        return list(YB_TOOL_SPECS)

    async def async_call_tool(
        self, name: str, arguments: dict[str, Any], *, request_id: str | None = None,
    ) -> dict[str, Any]:
        cached = await self._cached_result(request_id)
        if cached is not None:
            return cached
        if request_id is None:
            return await self._execute_and_cache(request_id, name, arguments)
        task = await self._inflight_task(request_id, name, arguments)
        return await asyncio.shield(task)

    async def _inflight_task(
        self, request_id: str, name: str, arguments: dict[str, Any],
    ) -> asyncio.Task[dict[str, Any]]:
        async with self._guard:
            task = self._inflight.get(request_id)
            if task is None:
                task = asyncio.create_task(
                    self._execute_and_cache(request_id, name, arguments)
                )
                self._inflight[request_id] = task
                task.add_done_callback(
                    lambda done, rid=request_id: self._drop_inflight(rid, done)
                )
            return task

    def _drop_inflight(self, request_id: str, task: asyncio.Task) -> None:
        if self._inflight.get(request_id) is task:
            self._inflight.pop(request_id, None)

    async def _execute_and_cache(
        self, request_id: str | None, name: str, arguments: dict[str, Any],
    ) -> dict[str, Any]:
        if not await self._acquire_slot():
            return self._result({}, RESULT_BUSY, BUSY_MESSAGE)
        try:
            result = await self._dispatch(name, arguments)
        finally:
            await self._release_slot()
        await self._store_result(request_id, result)
        return result

    async def _cached_result(self, request_id: str | None) -> dict[str, Any] | None:
        if request_id is None or self._deduplicator is None:
            return None
        return await self._deduplicator.get(request_id)

    async def _store_result(
        self, request_id: str | None, result: dict[str, Any],
    ) -> None:
        if request_id is None or self._deduplicator is None:
            return
        await self._deduplicator.put(request_id, result)

    async def _acquire_slot(self) -> bool:
        async with self._guard:
            if self._active >= self._max_concurrent_commands:
                return False
            self._active += 1
            return True

    async def _release_slot(self) -> None:
        async with self._guard:
            self._active -= 1

    def _result(
        self, data: dict[str, Any], code: int = RESULT_OK, message: str = "",
        error_kind: str = "",
    ) -> dict[str, Any]:
        return {
            "data": data,
            "error": code != RESULT_OK,
            "code": code,
            "message": message,
            "error_kind": error_kind,
        }

    async def _dispatch(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if name not in YB_TOOL_NAMES:
            message = f"Unknown tool: {name}"
            return self._result(
                {"error": message}, RESULT_INTERNAL_ERROR, message,
                ERROR_KIND_INTERNAL,
            )
        try:
            data = await async_call_yb_tool(self._hass, name, arguments)
        except YBToolError as err:
            return self._result(
                {"error": str(err)}, err.code, str(err), err.error_kind,
            )
        except Exception as err:  # pylint: disable=broad-except
            message = str(err)
            return self._result(
                {"error": message}, RESULT_INTERNAL_ERROR, message,
                ERROR_KIND_INTERNAL,
            )
        return self._result(data)
