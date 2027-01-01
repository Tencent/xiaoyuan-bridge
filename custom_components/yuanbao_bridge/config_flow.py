"""Mode A account QR login for the XiaoYuan HA bridge.

The config flow renders the backend scanUrl locally. accessCode is kept only on
the flow instance and is never written to a config entry, QR code, or log.
"""
from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import dataclass
from html import escape
from typing import Any, Optional

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback

from .account_errors import (
    ACCOUNT_ABORT_REASONS,
    ACCOUNT_REASON_ACCOUNT_CONFIG_ERROR,
    ACCOUNT_REASON_ACCOUNT_LOGIN_REQUIRED,
    ACCOUNT_REASON_CANNOT_CONNECT,
    ACCOUNT_REASON_INVALID_CODE,
    ACCOUNT_REASON_QRCODE_FAILED,
    ACCOUNT_REASON_RETRY_LATER,
    PairingError,
)
from . import strings as txt
from .account_login import async_begin_qr, async_wait_qr, push_endpoints, reset_endpoints
from .const import (
    CONF_ACCESS_TOKEN,
    CONF_CHAIN_ISSUED_AT,
    CONF_DEVICE_ID,
    CONF_RELAY_BASE_URL,
    CONF_TOKEN_EXPIRES_AT,
    CONF_USER_ID,
    CONF_USER_TYPE,
    CONF_YB_ENV,
    DOMAIN,
    ENV_LABELS,
    ENV_PRE,
    ENV_RELEASE,
    ENV_TEST,
    TITLE,
    endpoints_for_entry,
    endpoints_from_choice,
    local_env_file_present,
    local_profile_ready,
    normalize_relay_url,
    suggested_env,
    suggested_relay,
)
from .identity import async_get_ha_identity

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class FailurePolicy:
    next_step: str
    keep_session: bool = False
    abort_reason: Optional[str] = None


FAILURE_POLICIES = {
    ACCOUNT_REASON_INVALID_CODE: FailurePolicy("qrcode_refresh"),
    ACCOUNT_REASON_RETRY_LATER: FailurePolicy(
        "qrcode_retry", keep_session=True
    ),
    ACCOUNT_REASON_CANNOT_CONNECT: FailurePolicy(
        "qrcode_failed", abort_reason=ACCOUNT_REASON_CANNOT_CONNECT
    ),
    ACCOUNT_REASON_QRCODE_FAILED: FailurePolicy(
        "qrcode_failed", abort_reason=ACCOUNT_REASON_QRCODE_FAILED
    ),
    ACCOUNT_REASON_ACCOUNT_CONFIG_ERROR: FailurePolicy(
        "qrcode_failed", abort_reason=ACCOUNT_REASON_ACCOUNT_CONFIG_ERROR
    ),
    ACCOUNT_REASON_ACCOUNT_LOGIN_REQUIRED: FailurePolicy(
        "qrcode_failed", abort_reason=ACCOUNT_REASON_ACCOUNT_LOGIN_REQUIRED
    ),
}
DEFAULT_FAILURE_POLICY = FailurePolicy(
    "qrcode_failed", abort_reason=ACCOUNT_REASON_QRCODE_FAILED
)


def _environment_schema(env: str, relay: str) -> Any:
    import voluptuous as vol

    try:
        from homeassistant.helpers.selector import (
            SelectSelector,
            SelectSelectorConfig,
            SelectSelectorMode,
        )

        env_field: Any = SelectSelector(
            SelectSelectorConfig(
                options=[
                    {"value": key, "label": label}
                    for key, label in ENV_LABELS.items()
                ],
                mode=SelectSelectorMode.DROPDOWN,
            )
        )
    except ImportError:
        env_field = vol.In(ENV_LABELS)
    return vol.Schema(
        {
            vol.Required(CONF_YB_ENV, default=env or ENV_RELEASE): env_field,
            vol.Optional(CONF_RELAY_BASE_URL, default=relay): str,
        }
    )


def _parse_environment_input(
    user_input: dict[str, Any],
) -> tuple[str, str, dict[str, str]]:
    env = str(user_input.get(CONF_YB_ENV) or ENV_RELEASE)
    try:
        relay = normalize_relay_url(str(user_input.get(CONF_RELAY_BASE_URL) or ""))
    except ValueError:
        return env, "", {"relay_base_url": "relay_invalid"}
    if env in {ENV_TEST, ENV_PRE} and not local_profile_ready(env):
        return env, relay, {"base": "profile_missing"}
    if env in {ENV_TEST, ENV_PRE} and not relay:
        return env, "", {"relay_base_url": "relay_required"}
    return env, relay, {}


def _abort_reason_for_error(reason: str) -> str:
    if reason in ACCOUNT_ABORT_REASONS:
        return reason
    if reason == ACCOUNT_REASON_INVALID_CODE:
        return ACCOUNT_REASON_QRCODE_FAILED
    return ACCOUNT_REASON_CANNOT_CONNECT


class XiaoYuanBridgeConfigFlow(ConfigFlow, domain=DOMAIN):
    """Log this HA in as a XiaoYuan account through the official QR login."""

    VERSION = 1

    def __init__(self) -> None:
        self._qr_session: Optional[dict[str, Any]] = None
        self._qr_task: Optional[Any] = None
        self._qr_credential: Optional[dict[str, Any]] = None
        self._qr_failure_reason: Optional[str] = None
        self._qr_origin = "user"
        self._chosen_env = ""
        self._chosen_relay = ""

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: Any) -> OptionsFlow:
        del config_entry
        return XiaoYuanBridgeOptionsFlow()

    async def async_step_user(
        self, user_input: Optional[dict[str, Any]] = None
    ) -> ConfigFlowResult:
        if not local_env_file_present():
            self._chosen_env = ENV_RELEASE
            self._chosen_relay = ""
            return await self._async_begin_qr("user")
        return await self.async_step_environment(user_input)

    async def async_step_environment(
        self, user_input: Optional[dict[str, Any]] = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            env, relay, errors = _parse_environment_input(user_input)
            if not errors:
                self._chosen_env = env
                self._chosen_relay = relay
                return await self._async_begin_qr("user")
        return self.async_show_form(
            step_id="environment",
            data_schema=_environment_schema(
                self._chosen_env or suggested_env(None),
                self._chosen_relay or suggested_relay(None),
            ),
            errors=errors,
        )

    async def async_step_reconfigure(
        self, _user_input: Optional[dict[str, Any]] = None
    ) -> ConfigFlowResult:
        return await self._async_begin_qr("reconfigure")

    async def async_step_reauth(
        self, _entry_data: dict[str, Any]
    ) -> ConfigFlowResult:
        return await self._async_begin_qr("reauth")

    async def async_step_reauth_confirm(
        self, _user_input: Optional[dict[str, Any]] = None
    ) -> ConfigFlowResult:
        return await self._async_begin_qr("reauth")

    def _existing_entries(self) -> list[Any]:
        getter = getattr(self, "_async_current_entries", None)
        if callable(getter):
            return list(getter())
        return []

    async def _async_resolve_identity(self, origin: str) -> dict[str, str]:
        entry = None
        if origin == "reauth":
            entry = self._get_reauth_entry()
        elif origin == "reconfigure":
            entry = self._get_reconfigure_entry()
        if entry is not None:
            identity = await async_get_ha_identity(self.hass)
            existing_device_id = str((getattr(entry, "data", None) or {}).get(CONF_DEVICE_ID) or "")
            if existing_device_id:
                return {**identity, "device_id": existing_device_id}
            return identity
        if self._existing_entries():
            return await async_get_ha_identity(self.hass, salt=uuid.uuid4().hex)
        return await async_get_ha_identity(self.hass)

    async def _async_begin_qr(self, origin: str) -> ConfigFlowResult:
        self._cancel_qr_task()
        self._qr_session = None
        self._qr_credential = None
        self._qr_failure_reason = None
        self._qr_origin = origin
        identity = await self._async_resolve_identity(origin)
        endpoints = self._flow_endpoints()
        _LOGGER.info(
            "QR login started: origin=%s env=%s",
            origin,
            ENV_LABELS.get(endpoints.env, endpoints.env),
        )
        bound = push_endpoints(endpoints)
        try:
            session = await async_begin_qr(
                self.hass,
                identity["device_id"],
                identity["ha_name"],
            )
            self._qr_session = session
            self._qr_task = self.hass.async_create_task(
                async_wait_qr(self.hass, dict(session))
            )
        except PairingError as err:
            reason = getattr(err, "reason", ACCOUNT_REASON_CANNOT_CONNECT)
            _LOGGER.info("QR login failed: origin=%s reason=%s", origin, reason)
            return self.async_abort(reason=_abort_reason_for_error(reason))
        finally:
            reset_endpoints(bound)
        _LOGGER.info(
            "QR ready: origin=%s expires_in=%s", origin, session.get("expiresIn")
        )
        return self._show_qr()

    def _flow_endpoints(self) -> Any:
        entry = None
        if self._qr_origin == "reauth":
            entry = self._get_reauth_entry()
        elif self._qr_origin == "reconfigure":
            entry = self._get_reconfigure_entry()
        if entry is not None and str((getattr(entry, "options", None) or {}).get(CONF_YB_ENV) or ""):
            return endpoints_for_entry(entry)
        if self._chosen_env:
            return endpoints_from_choice(self._chosen_env, self._chosen_relay)
        if entry is not None:
            return endpoints_for_entry(entry)
        return endpoints_from_choice(
            self._chosen_env or suggested_env(None),
            self._chosen_relay or suggested_relay(None),
        )

    def _show_qr(self) -> ConfigFlowResult:
        session = self._qr_session or {}
        scan_url = escape(str(session.get("scanUrl") or ""), quote=True)
        qr_html = f'<ha-qr-code data="{scan_url}"></ha-qr-code>'
        return self.async_show_progress(
            step_id="qrcode",
            progress_action="qrcode",
            progress_task=self._qr_task,
            description_placeholders={"qr_code": qr_html},
        )

    async def async_step_qrcode(
        self, _user_input: Optional[dict[str, Any]] = None
    ) -> ConfigFlowResult:
        if self._qr_task is None:
            return self.async_abort(
                reason=self._qr_failure_reason or ACCOUNT_REASON_QRCODE_FAILED
            )
        if not self._qr_task.done():
            return self._show_qr()
        try:
            self._qr_credential = self._qr_task.result()
        except asyncio.CancelledError:
            self._qr_task = None
            self._qr_session = None
            self._qr_credential = None
            self._qr_failure_reason = None
            return self.async_show_progress_done(next_step_id="qrcode_refresh")
        except PairingError as err:
            self._qr_task = None
            self._qr_credential = None
            reason = getattr(err, "reason", ACCOUNT_REASON_QRCODE_FAILED)
            policy = FAILURE_POLICIES.get(reason, DEFAULT_FAILURE_POLICY)
            if not policy.keep_session:
                self._qr_session = None
            self._qr_failure_reason = policy.abort_reason
            return self.async_show_progress_done(next_step_id=policy.next_step)
        except Exception:  # pylint: disable=broad-except
            self._qr_task = None
            self._qr_session = None
            self._qr_credential = None
            self._qr_failure_reason = ACCOUNT_REASON_QRCODE_FAILED
            return self.async_show_progress_done(next_step_id="qrcode_failed")
        self._qr_task = None
        self._qr_session = None
        self._qr_failure_reason = None
        return self.async_show_progress_done(next_step_id="qrcode_success")

    async def async_step_qrcode_refresh(
        self, user_input: Optional[dict[str, Any]] = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            self._cancel_qr_task()
            self._qr_session = None
            self._qr_failure_reason = None
            return await self._async_begin_qr(self._qr_origin)
        return self.async_show_form(
            step_id="qrcode_refresh",
            data_schema=None,
            description_placeholders={},
            errors={},
        )

    async def async_step_qrcode_retry(
        self, user_input: Optional[dict[str, Any]] = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            self._cancel_qr_task()
            self._qr_failure_reason = None
            if self._qr_session:
                self._qr_task = self.hass.async_create_task(
                    async_wait_qr(self.hass, dict(self._qr_session))
                )
                return self._show_qr()
            return await self._async_begin_qr(self._qr_origin)
        return self.async_show_form(
            step_id="qrcode_retry",
            data_schema=None,
            description_placeholders={},
            errors={},
        )

    def _next_entry_title(self, existing: list[Any]) -> str:
        if not existing:
            return TITLE
        used_titles = {str(getattr(item, "title", "") or "") for item in existing}
        if TITLE not in used_titles:
            return TITLE
        index = 2
        while f"{TITLE} {index}" in used_titles:
            index += 1
        return f"{TITLE} {index}"

    async def async_step_qrcode_success(
        self, _user_input: Optional[dict[str, Any]] = None
    ) -> ConfigFlowResult:
        credential = self._qr_credential or {}
        data = {
            CONF_ACCESS_TOKEN: str(credential.get("token") or ""),
            CONF_USER_ID: str(credential.get("user_id") or ""),
            CONF_USER_TYPE: str(credential.get("user_type") or ""),
            CONF_TOKEN_EXPIRES_AT: int(credential.get("expires_at") or 0),
            CONF_CHAIN_ISSUED_AT: int(credential.get("chain_issued_at") or 0),
            CONF_DEVICE_ID: str(credential.get("device_id") or ""),
        }
        if (
            not data[CONF_ACCESS_TOKEN]
            or not data[CONF_USER_ID]
            or not data[CONF_DEVICE_ID]
            or not data[CONF_CHAIN_ISSUED_AT]
        ):
            _LOGGER.info("QR login failed: credential incomplete")
            return self.async_abort(reason=ACCOUNT_REASON_QRCODE_FAILED)
        _LOGGER.info(
            "QR login succeeded: origin=%s user_id=%s",
            self._qr_origin,
            data[CONF_USER_ID],
        )
        existing = self._existing_entries()
        if self._qr_origin == "user":
            if any(
                str((getattr(item, "data", None) or {}).get(CONF_USER_ID) or "")
                == data[CONF_USER_ID]
                for item in existing
            ):
                self._qr_credential = None
                return self.async_abort(reason="already_configured")
            await self.async_set_unique_id(data[CONF_USER_ID])
            self._abort_if_unique_id_configured()
            result = self.async_create_entry(
                title=self._next_entry_title(existing),
                data=data,
                options={
                    CONF_YB_ENV: self._chosen_env or suggested_env(None),
                    CONF_RELAY_BASE_URL: self._chosen_relay,
                },
            )
        else:
            entry = (
                self._get_reconfigure_entry()
                if self._qr_origin == "reconfigure"
                else self._get_reauth_entry()
            )
            entry_id = getattr(entry, "entry_id", None)
            expected_user_id = str(
                (getattr(entry, "data", None) or {}).get(CONF_USER_ID) or ""
            )
            if expected_user_id and expected_user_id != data[CONF_USER_ID]:
                self._qr_credential = None
                return self.async_abort(reason="account_mismatch")
            if not expected_user_id and any(
                getattr(item, "entry_id", None) != entry_id
                and str((getattr(item, "data", None) or {}).get(CONF_USER_ID) or "")
                == data[CONF_USER_ID]
                for item in existing
            ):
                self._qr_credential = None
                return self.async_abort(reason="already_configured")
            result = self.async_update_reload_and_abort(
                entry, title=getattr(entry, "title", None) or TITLE, data=data
            )
        self._notify_pairing_success(data[CONF_DEVICE_ID])
        self._qr_credential = None
        return result

    async def async_step_qrcode_failed(
        self, _user_input: Optional[dict[str, Any]] = None
    ) -> ConfigFlowResult:
        reason = self._qr_failure_reason or ACCOUNT_REASON_QRCODE_FAILED
        self._qr_failure_reason = None
        _LOGGER.info("QR login failed: reason=%s", reason)
        return self.async_abort(reason=reason)

    @callback
    def async_remove(self) -> None:
        self._cancel_qr_task()
        self._qr_session = None
        self._qr_credential = None
        self._qr_failure_reason = None

    def _cancel_qr_task(self) -> None:
        task = self._qr_task
        self._qr_task = None
        if task is not None and not task.done():
            task.cancel()

    def _notify_pairing_success(self, device_id: str = "") -> None:
        from homeassistant.components.persistent_notification import async_create

        notification_id = (
            f"{DOMAIN}_pairing_success_{device_id}"
            if device_id
            else f"{DOMAIN}_pairing_success"
        )
        async_create(
            self.hass,
            message=txt.HA_SETUP_SUCCESS,
            title=txt.HA_SETUP_SUCCESS_TITLE,
            notification_id=notification_id,
        )


class XiaoYuanBridgeOptionsFlow(OptionsFlow):
    """Switch environment from the integration options page. No reinstall."""

    async def async_step_init(
        self, user_input: Optional[dict[str, Any]] = None
    ) -> ConfigFlowResult:
        entry = self.config_entry
        if not local_env_file_present():
            return self.async_abort(reason="production_only")
        errors: dict[str, str] = {}
        if user_input is not None:
            env, relay, errors = _parse_environment_input(user_input)
            if not errors:
                current = str((entry.options or {}).get(CONF_YB_ENV) or "")
                if not current:
                    current = suggested_env(entry)
                env_changed = env != current
                data = dict(entry.data)
                if env_changed:
                    data[CONF_ACCESS_TOKEN] = ""
                    data[CONF_USER_ID] = ""
                    data[CONF_TOKEN_EXPIRES_AT] = 0
                    data[CONF_CHAIN_ISSUED_AT] = 0
                self.hass.config_entries.async_update_entry(
                    entry,
                    data=data,
                    options={
                        CONF_YB_ENV: env,
                        CONF_RELAY_BASE_URL: relay,
                    },
                )
                if env_changed:
                    entry.async_start_reauth(self.hass)
                self.hass.async_create_task(
                    self.hass.config_entries.async_reload(entry.entry_id)
                )
                return self.async_abort(
                    reason=(
                        "environment_changed"
                        if env_changed
                        else "environment_updated"
                    )
                )
        return self.async_show_form(
            step_id="init",
            data_schema=_environment_schema(
                suggested_env(entry), suggested_relay(entry)
            ),
            errors=errors,
        )
