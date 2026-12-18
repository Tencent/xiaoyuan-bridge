import asyncio
import os
import sys
import time
import types
import unittest
from contextlib import ExitStack
from unittest.mock import AsyncMock, patch

from custom_components.yuanbao_bridge import account_login, const
from custom_components.yuanbao_bridge.account_errors import (
    ACCOUNT_ACTION_CONFIG_ERROR,
    ACCOUNT_ACTION_CONTINUE_POLL,
    ACCOUNT_ACTION_LOGIN_REQUIRED,
    ACCOUNT_ACTION_QRCODE_FAILED,
    ACCOUNT_ACTION_REFRESH_QR,
    ACCOUNT_ACTION_RETRY,
    ACCOUNT_ACTION_RETRY_EXCHANGE,
    AccountLoginError,
    classify_business_code,
)


class FakeResponse:
    def __init__(self, payload, status=200):
        self.payload = payload
        self.status = status

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def json(self, content_type=None):
        return self.payload


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return FakeResponse(response)


def ok(data):
    return {"code": 0, "message": "success", "data": data}


def biz(code, data=None, message="backend error"):
    return {
        "code": code,
        "message": message,
        "error": {"code": str(code), "message": message},
        "data": data or {},
    }


def qr_session():
    return {
        "scanCode": "scan-code",
        "accessCode": "access-code",
        "scanUrl": "https://yuanbao.tencent.com/scan/login?scan_code=scan-code",
        "expiresIn": 120,
        "pollInterval": 2,
        "device_id": "stable-ha-device-id",
    }


def exchange_success():
    return ok(
        {
            "token": "formal-token",
            "expiresIn": 604800,
            "userId": "user-1234",
            "userType": "internal",
        }
    )


class AccountLoginTest(unittest.TestCase):
    def setUp(self):
        self.device_id = "stable-ha-device-id"
        self.hass = object()
        self.base_patch = patch.multiple(
            account_login,
            ACCOUNT_BASE_URL="https://account.test",
            ACCOUNT_ROUTE_ENV="test-env",
        )
        self.base_patch.start()
        self.addCleanup(self.base_patch.stop)
        self.version_patch = patch.object(
            account_login, "get_ha_version", return_value="2026.11.0"
        )
        self.version_patch.start()
        self.addCleanup(self.version_patch.stop)

    def _run_begin_qr(self, responses):
        session = FakeSession(responses)
        sleep_mock = AsyncMock()
        with ExitStack() as stack:
            stack.enter_context(
                patch.object(account_login, "_get_session", return_value=session)
            )
            stack.enter_context(
                patch.object(account_login.asyncio, "sleep", new=sleep_mock)
            )
            result = asyncio.run(
                account_login.async_begin_qr(
                    self.hass, self.device_id, "我的家"
                )
            )
        return result, session, sleep_mock

    def _run_wait_qr(self, responses):
        session = FakeSession(responses)
        sleep_mock = AsyncMock()
        with ExitStack() as stack:
            stack.enter_context(
                patch.object(account_login, "_get_session", return_value=session)
            )
            stack.enter_context(
                patch.object(account_login.asyncio, "sleep", new=sleep_mock)
            )
            result = asyncio.run(
                account_login.async_wait_qr(self.hass, qr_session())
            )
        return result, session, sleep_mock

    def _run_wait_qr_raises(self, responses):
        session = FakeSession(responses)
        sleep_mock = AsyncMock()
        with ExitStack() as stack:
            stack.enter_context(
                patch.object(account_login, "_get_session", return_value=session)
            )
            stack.enter_context(
                patch.object(account_login.asyncio, "sleep", new=sleep_mock)
            )
            with self.assertRaises(AccountLoginError) as ctx:
                asyncio.run(account_login.async_wait_qr(self.hass, qr_session()))
        return ctx.exception, session, sleep_mock

    def _run_refresh(self, response):
        session = FakeSession([response])
        with patch.object(account_login, "_get_session", return_value=session):
            result = asyncio.run(
                account_login.async_refresh_token(
                    self.hass, "old-token", "user-1234", self.device_id
                )
            )
        return result, session

    def test_business_code_policy_table(self):
        cases = [
            (20002, "getCode", ACCOUNT_ACTION_LOGIN_REQUIRED, "account_login_required", False),
            (20005, "getCode", ACCOUNT_ACTION_CONFIG_ERROR, "account_config_error", False),
            (20005, "checkStatus", ACCOUNT_ACTION_REFRESH_QR, "invalid_code", False),
            (20008, "checkStatus", ACCOUNT_ACTION_RETRY, "retry_later", True),
            (20017, "exchange", ACCOUNT_ACTION_RETRY_EXCHANGE, "retry_later", True),
            (20060, "checkStatus", ACCOUNT_ACTION_CONTINUE_POLL, "retry_later", False),
            (20061, "checkStatus", ACCOUNT_ACTION_REFRESH_QR, "invalid_code", False),
            (20062, "exchange", ACCOUNT_ACTION_REFRESH_QR, "invalid_code", False),
            (20063, "checkStatus", ACCOUNT_ACTION_REFRESH_QR, "invalid_code", False),
            (20064, "getCode", ACCOUNT_ACTION_CONFIG_ERROR, "account_config_error", False),
            (20065, "exchange", ACCOUNT_ACTION_REFRESH_QR, "invalid_code", False),
            (20066, "checkStatus", ACCOUNT_ACTION_LOGIN_REQUIRED, "account_login_required", False),
            (20067, "checkStatus", ACCOUNT_ACTION_REFRESH_QR, "invalid_code", False),
            (99999, "checkStatus", ACCOUNT_ACTION_QRCODE_FAILED, "qrcode_failed", False),
        ]
        for code, stage, action, reason, retryable in cases:
            with self.subTest(code=code, stage=stage):
                policy = classify_business_code(code, stage)
                self.assertEqual(policy.action, action)
                self.assertEqual(policy.reason, reason)
                self.assertEqual(policy.retryable, retryable)

    def test_begin_qr_uses_stable_device_id_and_mode_a_headers(self):
        result, session, _sleep_mock = self._run_begin_qr(
            [
                ok(
                    {
                        "scanCode": "scan-code",
                        "accessCode": "access-code",
                        "scanUrl": "https://yuanbao.tencent.com/scan/login?scan_code=scan-code&scene=home_assistant",
                        "expiresIn": 120,
                        "pollInterval": 2,
                    }
                )
            ]
        )
        self.assertEqual(result["scanCode"], "scan-code")
        self.assertEqual(result["accessCode"], "access-code")
        self.assertEqual(result["device_id"], self.device_id)
        url, kwargs = session.calls[0]
        self.assertEqual(
            url,
            "https://account.test/api/v5/accountLogic/scanLogin/getCode",
        )
        self.assertEqual(kwargs["json"], {"scene": "home_assistant"})
        headers = kwargs["headers"]
        self.assertEqual(headers["X-Unique-Id"], self.device_id)
        self.assertEqual(headers["X-Instance-Id"], "24")
        self.assertEqual(headers["x-route-env"], "test-env")
        self.assertEqual(headers["X-Product"], "bot")
        self.assertEqual(headers["X-Bot-Version"], "2026.11.0")
        self.assertEqual(headers["X-AppVersion"], const.PLUGIN_VERSION)
        self.assertEqual(headers["X-OperationSystem"], "HomeAssistance")
        self.assertIn("X-OS_VERSION", headers)
        self.assertNotIn("access-code", str(kwargs["json"]))

    def test_wait_qr_polls_then_exchanges_once(self):
        credential, session, _sleep_mock = self._run_wait_qr(
            [
                ok({"status": 0, "expiresIn": 100}),
                ok({"status": 2, "expiresIn": 90}),
                exchange_success(),
            ]
        )
        self.assertEqual(len(session.calls), 3)
        self.assertTrue(session.calls[0][0].endswith("/scanLogin/checkStatus"))
        self.assertTrue(session.calls[1][0].endswith("/scanLogin/checkStatus"))
        self.assertTrue(session.calls[2][0].endswith("/scanLogin/exchange"))
        self.assertEqual(credential["token"], "formal-token")
        self.assertEqual(credential["user_id"], "user-1234")
        self.assertEqual(credential["device_id"], self.device_id)
        self.assertGreater(credential["chain_issued_at"], 0)
        self.assertEqual(
            credential["expires_at"],
            credential["chain_issued_at"] + credential["expires_in"],
        )
        self.assertGreater(credential["expires_at"], int(time.time()))
        self.assertNotIn("scope", credential)

    def test_terminal_scan_status_requires_refresh(self):
        error, session, _sleep_mock = self._run_wait_qr_raises(
            [ok({"status": 3, "expiresIn": 20})]
        )
        self.assertEqual(error.reason, "invalid_code")
        self.assertEqual(len(session.calls), 1)

    def test_refresh_uses_same_unique_id(self):
        result, session = self._run_refresh(
            ok(
                {
                    "needUpdate": True,
                    "tokenInfo": {
                        "token": "new-token",
                        "expireAt": int(time.time()) + 604800,
                    },
                }
            )
        )
        self.assertTrue(result["need_update"])
        self.assertEqual(result["token"], "new-token")
        url, kwargs = session.calls[0]
        self.assertTrue(url.endswith("/token/refresh"))
        self.assertEqual(kwargs["json"], {"tokenType": "login"})
        headers = kwargs["headers"]
        self.assertEqual(headers["X-Unique-Id"], self.device_id)
        self.assertEqual(headers["X-Token"], "old-token")
        self.assertEqual(headers["X-ID"], "user-1234")
        self.assertEqual(headers["X-Bot-Version"], "2026.11.0")
        self.assertEqual(headers["X-AppVersion"], const.PLUGIN_VERSION)

    def test_version_headers_on_every_account_request(self):
        _, begin_session, _ = self._run_begin_qr([
            ok({
                "scanCode": "scan-code",
                "accessCode": "access-code",
                "scanUrl": "https://yuanbao.tencent.com/scan/login?scan_code=scan-code",
                "expiresIn": 120,
                "pollInterval": 2,
            })
        ])
        _, wait_session, _ = self._run_wait_qr([
            ok({"status": 2, "expiresIn": 100}),
            exchange_success(),
        ])
        _, refresh_session = self._run_refresh(
            ok({"needUpdate": "false", "tokenInfo": {}})
        )
        calls = [
            call
            for session in (begin_session, wait_session, refresh_session)
            for call in session.calls
        ]
        self.assertGreaterEqual(len(calls), 4)
        for url, kwargs in calls:
            with self.subTest(url=url):
                self.assertEqual(kwargs["headers"]["X-Bot-Version"], "2026.11.0")
                self.assertEqual(
                    kwargs["headers"]["X-AppVersion"], const.PLUGIN_VERSION,
                )

    def test_getcode_terminal_codes(self):
        cases = [
            (20005, "account_config_error"),
            (20064, "account_config_error"),
            (20067, "invalid_code"),
        ]
        for code, reason in cases:
            with self.subTest(code=code):
                with self.assertRaises(AccountLoginError) as ctx:
                    self._run_begin_qr([biz(code)])
                self.assertEqual(ctx.exception.reason, reason)
                self.assertEqual(ctx.exception.backend_code, code)

    def test_checkstatus_terminal_codes(self):
        cases = [
            (20002, "account_login_required"),
            (20005, "invalid_code"),
            (20061, "invalid_code"),
            (20062, "invalid_code"),
            (20063, "invalid_code"),
            (20064, "account_config_error"),
            (20065, "invalid_code"),
            (20066, "account_login_required"),
            (20067, "invalid_code"),
        ]
        for code, reason in cases:
            with self.subTest(code=code):
                error, session, _sleep_mock = self._run_wait_qr_raises([biz(code)])
                self.assertEqual(error.reason, reason)
                self.assertEqual(error.backend_code, code)
                self.assertEqual(len(session.calls), 1)

    def test_checkstatus_continue_poll_and_retryable_codes_recover(self):
        for code in (20060, 20008, 20017):
            with self.subTest(code=code):
                credential, session, sleep_mock = self._run_wait_qr(
                    [
                        biz(code),
                        ok({"status": 2, "expiresIn": 90}),
                        exchange_success(),
                    ]
                )
                self.assertEqual(credential["token"], "formal-token")
                self.assertEqual(len(session.calls), 3)
                self.assertTrue(
                    session.calls[2][0].endswith("/scanLogin/exchange")
                )
                self.assertGreaterEqual(sleep_mock.await_count, 1)

    def test_checkstatus_retry_exhausted_returns_retry_later(self):
        error, session, sleep_mock = self._run_wait_qr_raises(
            [biz(20008) for _ in range(4)]
        )
        self.assertEqual(error.reason, "retry_later")
        self.assertEqual(error.backend_code, 20008)
        self.assertTrue(error.retryable)
        self.assertEqual(len(session.calls), 4)
        self.assertEqual(sleep_mock.await_count, 3)

    def test_exchange_20017_retries_twice_then_succeeds(self):
        credential, session, sleep_mock = self._run_wait_qr(
            [
                ok({"status": 2, "expiresIn": 90}),
                biz(20017),
                biz(20017),
                exchange_success(),
            ]
        )
        self.assertEqual(credential["token"], "formal-token")
        self.assertEqual(len(session.calls), 4)
        self.assertTrue(
            all(call[0].endswith("/scanLogin/exchange") for call in session.calls[1:])
        )
        self.assertEqual(sleep_mock.await_count, 2)

    def test_exchange_terminal_codes_no_retry(self):
        cases = [
            (20062, "invalid_code"),
            (20064, "account_config_error"),
            (20067, "invalid_code"),
        ]
        for code, reason in cases:
            with self.subTest(code=code):
                error, session, _sleep_mock = self._run_wait_qr_raises(
                    [
                        ok({"status": 2, "expiresIn": 90}),
                        biz(code),
                    ]
                )
                self.assertEqual(error.reason, reason)
                self.assertEqual(error.backend_code, code)
                self.assertEqual(len(session.calls), 2)

    def test_exchange_timeout_checks_status_once_and_requires_refresh(self):
        error, session, _sleep_mock = self._run_wait_qr_raises(
            [
                ok({"status": 2, "expiresIn": 90}),
                asyncio.TimeoutError(),
                ok({"status": 5, "expiresIn": 10}),
            ]
        )
        self.assertEqual(error.reason, "invalid_code")
        self.assertEqual(error.backend_code, 20062)
        self.assertEqual(len(session.calls), 3)
        self.assertTrue(session.calls[1][0].endswith("/scanLogin/exchange"))
        self.assertTrue(session.calls[2][0].endswith("/scanLogin/checkStatus"))


class AccountSceneContractTest(unittest.TestCase):
    def test_scene_matches_account_service_document(self):
        self.assertEqual(const.ACCOUNT_SCENE, "home_assistant")


class HaosVersionTest(unittest.TestCase):
    def _hassio_stub(self, os_info, host_info):
        ha = types.ModuleType("homeassistant")
        ha.__path__ = []
        comps = types.ModuleType("homeassistant.components")
        comps.__path__ = []
        hassio = types.ModuleType("homeassistant.components.hassio")
        hassio.__path__ = []
        coord = types.ModuleType("homeassistant.components.hassio.coordinator")
        coord.get_os_info = lambda hass: os_info
        coord.get_host_info = lambda hass: host_info
        hassio.coordinator = coord
        comps.hassio = hassio
        ha.components = comps
        return {
            "homeassistant": ha,
            "homeassistant.components": comps,
            "homeassistant.components.hassio": hassio,
            "homeassistant.components.hassio.coordinator": coord,
        }

    def test_haos_version_from_supervisor(self):
        cases = (
            ({"version": "13.1"}, {}, "13.1"),
            ({}, {"operating_system": "HassOS 12.4"}, "12.4"),
            ({}, {}, ""),
        )
        for os_info, host_info, expected in cases:
            with self.subTest(os_info=os_info, host_info=host_info):
                with patch.dict(os.environ, {"YB_HA_OS_VERSION": ""}), \
                        patch.dict(sys.modules, self._hassio_stub(os_info, host_info)):
                    self.assertEqual(const.get_haos_version(object()), expected)

    def test_haos_version_override(self):
        with patch.dict(os.environ, {"YB_HA_OS_VERSION": "16.0"}):
            self.assertEqual(const.get_haos_version(object()), "16.0")


if __name__ == "__main__":
    unittest.main()
