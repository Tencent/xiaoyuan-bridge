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

    def test_multi_account_identity_and_reauth_preservation(self):
        config_flow = self._import_config_flow()
        flow = config_flow.XiaoYuanBridgeConfigFlow()
        hass = FakeHass()
        hass.config = types.SimpleNamespace(location_name="My Home")
        flow.hass = hass

        # 1. First entry uses deterministic default device_id (backwards compatible)
        flow._async_current_entries = lambda: []
        first_identity = asyncio.run(flow._async_resolve_identity("user"))

        # 2. Second entry generates a distinct salted device_id
        existing_entry = types.SimpleNamespace(
            entry_id="entry-1",
            title="小元智家",
            data={"device_id": first_identity["device_id"], "user_id": "user-1111"},
        )
        flow._async_current_entries = lambda: [existing_entry]
        second_identity = asyncio.run(flow._async_resolve_identity("user"))
        self.assertNotEqual(first_identity["device_id"], second_identity["device_id"])
        self.assertEqual(len(second_identity["device_id"]), 36)

        # 3. Reauth reuses the existing entry's device_id
        second_entry = types.SimpleNamespace(
            entry_id="entry-2",
            title="小元智家 (2222)",
            data={"device_id": second_identity["device_id"], "user_id": "user-2222"},
        )
        flow._get_reauth_entry = lambda: second_entry
        reauth_identity = asyncio.run(flow._async_resolve_identity("reauth"))
        self.assertEqual(reauth_identity["device_id"], second_identity["device_id"])

    def test_multi_account_prevents_duplicate_user_and_allows_second_user(self):
        config_flow = self._import_config_flow()
        existing_entry = types.SimpleNamespace(
            entry_id="entry-1",
            title="小元智家",
            data={"device_id": "dev-1", "user_id": "user-1111"},
        )

        # Duplicate user_id aborts with already_configured
        dup_flow = config_flow.XiaoYuanBridgeConfigFlow()
        dup_flow._qr_origin = "user"
        dup_flow._async_current_entries = lambda: [existing_entry]
        dup_flow._qr_credential = {
            "token": "tok-1",
            "user_id": "user-1111",
            "user_type": "wx",
            "expires_at": 1000,
            "chain_issued_at": 900,
            "device_id": "dev-2",
        }
        dup_result = asyncio.run(dup_flow.async_step_qrcode_success())
        self.assertEqual(dup_result, {"type": "abort", "reason": "already_configured"})

        # Different user_id succeeds with non-PII sequential title & user_id unique_id
        ok_flow = config_flow.XiaoYuanBridgeConfigFlow()
        ok_flow._qr_origin = "user"
        ok_flow._async_current_entries = lambda: [existing_entry]
        recorded_uid = []
        recorded_notify = []
        async def _set_uid(uid):
            recorded_uid.append(uid)
        ok_flow.async_set_unique_id = _set_uid
        ok_flow._abort_if_unique_id_configured = lambda: None
        ok_flow.async_create_entry = lambda **kwargs: {"type": "create_entry", **kwargs}
        ok_flow._notify_pairing_success = lambda device_id="": recorded_notify.append(device_id)
        ok_flow._qr_credential = {
            "token": "tok-2",
            "user_id": "user-2222",
            "user_type": "wx",
            "expires_at": 1000,
            "chain_issued_at": 900,
            "device_id": "dev-2",
        }
        ok_result = asyncio.run(ok_flow.async_step_qrcode_success())
        self.assertEqual(ok_result["type"], "create_entry")
        self.assertEqual(ok_result["title"], "小元智家 2")
        self.assertEqual(ok_result["data"]["device_id"], "dev-2")
        self.assertEqual(recorded_uid, ["user-2222"])
        self.assertEqual(recorded_notify, ["dev-2"])

    def test_reauth_and_reconfigure_reject_account_mismatch(self):
        config_flow = self._import_config_flow()
        entry_a = types.SimpleNamespace(
            entry_id="entry-a",
            title="小元智家",
            data={"device_id": "dev-a", "user_id": "user-a"},
        )
        entry_b = types.SimpleNamespace(
            entry_id="entry-b",
            title="小元智家 2",
            data={"device_id": "dev-b", "user_id": "user-b"},
        )

        for origin in ("reauth", "reconfigure"):
            with self.subTest(origin=origin):
                # Scanning a different account must abort without updating or notifying
                flow = config_flow.XiaoYuanBridgeConfigFlow()
                flow._qr_origin = origin
                flow._async_current_entries = lambda: [entry_a, entry_b]
                if origin == "reauth":
                    flow._get_reauth_entry = lambda: entry_a
                else:
                    flow._get_reconfigure_entry = lambda: entry_a
                updated = []
                notified = []
                flow.async_update_reload_and_abort = lambda *a, **kw: updated.append((a, kw))
                flow._notify_pairing_success = lambda device_id="": notified.append(device_id)
                flow._qr_credential = {
                    "token": "tok-b",
                    "user_id": "user-b",
                    "user_type": "wx",
                    "expires_at": 1000,
                    "chain_issued_at": 900,
                    "device_id": "dev-a",
                }
                res = asyncio.run(flow.async_step_qrcode_success())
                self.assertEqual(res, {"type": "abort", "reason": "account_mismatch"})
                self.assertEqual(updated, [])
                self.assertEqual(notified, [])

                # Scanning the original bound account succeeds and preserves title
                flow._qr_credential = {
                    "token": "tok-a-new",
                    "user_id": "user-a",
                    "user_type": "wx",
                    "expires_at": 2000,
                    "chain_issued_at": 1900,
                    "device_id": "dev-a",
                }
                flow.async_update_reload_and_abort = lambda entry, **kw: {"type": "updated", "entry": entry, **kw}
                res_ok = asyncio.run(flow.async_step_qrcode_success())
                self.assertEqual(res_ok["type"], "updated")
                self.assertEqual(res_ok["title"], "小元智家")
                self.assertEqual(notified, ["dev-a"])

    def test_request_store_path_isolated_and_migrates_legacy_once(self):
        import os
        import tempfile
        from custom_components.yuanbao_bridge import _request_store_path

        with tempfile.TemporaryDirectory() as tmp:
            hass = types.SimpleNamespace(
                config=types.SimpleNamespace(path=lambda name: os.path.join(tmp, name))
            )
            legacy = os.path.join(tmp, ".yuanbao_bridge_requests.json")
            with open(legacy, "w", encoding="utf-8") as fh:
                fh.write('{"req-1": {"ok": true}}')

            # Legacy single-account entry migrates the file once
            migrated = _request_store_path(hass, "entry-a", migrate_legacy=True)
            self.assertEqual(migrated, os.path.join(tmp, ".yuanbao_bridge_requests_entry-a.json"))
            self.assertTrue(os.path.exists(migrated))
            self.assertFalse(os.path.exists(legacy))

            # Second entry gets its own isolated path and does not touch entry-a
            second = _request_store_path(hass, "entry-b", migrate_legacy=False)
            self.assertEqual(second, os.path.join(tmp, ".yuanbao_bridge_requests_entry-b.json"))
            self.assertFalse(os.path.exists(second))


if __name__ == "__main__":
    unittest.main()
