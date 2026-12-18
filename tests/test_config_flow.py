import asyncio
import importlib
import sys
import types
import unittest
from unittest.mock import patch

from custom_components.yuanbao_bridge.account_errors import PairingError


class CancelledTask:
    def done(self):
        return True

    def result(self):
        raise asyncio.CancelledError()

    def cancel(self):
        return None


class PendingTask:
    def __init__(self):
        self.cancelled = False

    def done(self):
        return False

    def result(self):
        raise RuntimeError("pending task has no result")

    def cancel(self):
        self.cancelled = True
        return True


class ErrorTask:
    def __init__(self, error):
        self.error = error

    def done(self):
        return True

    def result(self):
        raise self.error

    def cancel(self):
        return None


class FakeHass:
    def __init__(self):
        self.created = 0

    def async_create_task(self, coroutine):
        coroutine.close()
        self.created += 1
        return PendingTask()


def _ha_stubs():
    homeassistant = types.ModuleType("homeassistant")
    homeassistant.__path__ = []

    config_entries = types.ModuleType("homeassistant.config_entries")

    class OptionsFlow:
        def __init_subclass__(cls, **kwargs):
            super().__init_subclass__()

    class ConfigFlow:
        def __init_subclass__(cls, **kwargs):
            super().__init_subclass__()

        def async_abort(self, reason):
            return {"type": "abort", "reason": reason}

        def async_show_progress(self, **kwargs):
            return {"type": "progress", **kwargs}

        def async_show_progress_done(self, next_step_id):
            return {"type": "progress_done", "next_step_id": next_step_id}

        def async_show_form(self, **kwargs):
            return {"type": "form", **kwargs}

    config_entries.OptionsFlow = OptionsFlow
    config_entries.ConfigFlow = ConfigFlow
    config_entries.ConfigFlowResult = dict

    const = types.ModuleType("homeassistant.const")
    const.__version__ = "2026.11.0"

    core = types.ModuleType("homeassistant.core")
    core.callback = lambda func: func

    helpers = types.ModuleType("homeassistant.helpers")
    helpers.__path__ = []
    instance_id = types.ModuleType("homeassistant.helpers.instance_id")

    async def async_get(_hass):
        return "stable-installation-id"

    instance_id.async_get = async_get
    helpers.instance_id = instance_id

    homeassistant.config_entries = config_entries
    homeassistant.const = const
    homeassistant.core = core
    homeassistant.helpers = helpers

    return {
        "homeassistant": homeassistant,
        "homeassistant.config_entries": config_entries,
        "homeassistant.const": const,
        "homeassistant.core": core,
        "homeassistant.helpers": helpers,
        "homeassistant.helpers.instance_id": instance_id,
    }


class ConfigFlowCancellationTest(unittest.TestCase):
    def _import_config_flow(self):
        for name in (
            "custom_components.yuanbao_bridge.config_flow",
            "custom_components.yuanbao_bridge.identity",
        ):
            sys.modules.pop(name, None)
        with patch.dict(sys.modules, _ha_stubs(), clear=False):
            module = importlib.import_module(
                "custom_components.yuanbao_bridge.config_flow"
            )
        return module

    def setUp(self):
        self.addCleanup(
            lambda: sys.modules.pop("custom_components.yuanbao_bridge.config_flow", None)
        )
        self.addCleanup(
            lambda: sys.modules.pop("custom_components.yuanbao_bridge.identity", None)
        )

    def test_cancelled_qr_task_shows_refresh_step(self):
        config_flow = self._import_config_flow()
        flow = config_flow.XiaoYuanBridgeConfigFlow()
        flow._qr_task = CancelledTask()
        flow._qr_session = {"accessCode": "memory-only"}
        flow._qr_credential = {"token": "stale"}

        result = asyncio.run(flow.async_step_qrcode())

        self.assertEqual(result["type"], "progress_done")
        self.assertEqual(result["next_step_id"], "qrcode_refresh")
        self.assertIsNone(flow._qr_task)
        self.assertIsNone(flow._qr_session)
        self.assertIsNone(flow._qr_credential)

    def test_async_remove_is_synchronous(self):
        config_flow = self._import_config_flow()
        flow = config_flow.XiaoYuanBridgeConfigFlow()

        self.assertFalse(asyncio.iscoroutinefunction(flow.async_remove))

    def test_async_remove_cancels_qr_task(self):
        config_flow = self._import_config_flow()
        flow = config_flow.XiaoYuanBridgeConfigFlow()
        task = PendingTask()
        flow._qr_task = task
        flow._qr_session = {"accessCode": "memory-only"}
        flow._qr_credential = {"token": "stale"}
        flow._qr_failure_reason = "qrcode_failed"

        flow.async_remove()

        self.assertTrue(task.cancelled)
        self.assertIsNone(flow._qr_task)
        self.assertIsNone(flow._qr_session)
        self.assertIsNone(flow._qr_credential)
        self.assertIsNone(flow._qr_failure_reason)

    def test_pairing_error_policies(self):
        config_flow = self._import_config_flow()
        cases = [
            ("retry_later", "qrcode_retry", True, None),
            ("invalid_code", "qrcode_refresh", False, None),
            ("account_config_error", "qrcode_failed", False, "account_config_error"),
            ("account_login_required", "qrcode_failed", False, "account_login_required"),
            ("cannot_connect", "qrcode_failed", False, "cannot_connect"),
            ("qrcode_failed", "qrcode_failed", False, "qrcode_failed"),
            ("unknown_reason", "qrcode_failed", False, "qrcode_failed"),
        ]
        for reason, next_step, keep_session, failure_reason in cases:
            with self.subTest(reason=reason):
                flow = config_flow.XiaoYuanBridgeConfigFlow()
                flow._qr_task = ErrorTask(PairingError(reason, "test error"))
                flow._qr_session = {
                    "accessCode": "memory-only",
                    "scanUrl": "https://example.invalid/qr",
                }
                flow._qr_credential = {"token": "stale"}

                result = asyncio.run(flow.async_step_qrcode())

                self.assertEqual(result["type"], "progress_done")
                self.assertEqual(result["next_step_id"], next_step)
                self.assertIsNone(flow._qr_task)
                self.assertIsNone(flow._qr_credential)
                self.assertEqual(flow._qr_failure_reason, failure_reason)
                if keep_session:
                    self.assertIsNotNone(flow._qr_session)
                else:
                    self.assertIsNone(flow._qr_session)

    def test_qrcode_failed_uses_stored_reason(self):
        config_flow = self._import_config_flow()
        for reason in (
            "account_config_error",
            "account_login_required",
            "cannot_connect",
            "qrcode_failed",
        ):
            with self.subTest(reason=reason):
                flow = config_flow.XiaoYuanBridgeConfigFlow()
                flow._qr_failure_reason = reason

                result = asyncio.run(flow.async_step_qrcode_failed())

                self.assertEqual(result["type"], "abort")
                self.assertEqual(result["reason"], reason)
                self.assertIsNone(flow._qr_failure_reason)

    def test_qrcode_retry_reuses_existing_session(self):
        config_flow = self._import_config_flow()
        flow = config_flow.XiaoYuanBridgeConfigFlow()
        flow.hass = FakeHass()
        flow._qr_session = {
            "accessCode": "memory-only",
            "scanUrl": "https://example.invalid/qr",
        }

        result = asyncio.run(flow.async_step_qrcode_retry({}))

        self.assertEqual(result["type"], "progress")
        self.assertEqual(flow.hass.created, 1)
        self.assertIsNotNone(flow._qr_session)
        self.assertIsNotNone(flow._qr_task)


if __name__ == "__main__":
    unittest.main()
