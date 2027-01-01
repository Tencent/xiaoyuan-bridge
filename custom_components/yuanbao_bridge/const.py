"""Constants for the XiaoYuan HA bridge."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

DOMAIN = "yuanbao_bridge"
from . import strings as txt

TITLE = txt.HA_INTEGRATION_TITLE
PLATFORMS = ["sensor", "button"]
ENDPOINTS_FILENAME = "endpoints.json"
DEV_OVERRIDE_FILENAME = "dev_override.json"
HA_PROFILES_FILENAME = "xiaoyuan_bridge_env.json"
# 正式地址在 endpoints.json。测试/预发和当前环境只放一份被 git 忽略的 xiaoyuan_bridge_env.json。


def _load_json_config(path: Path) -> dict[str, str]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    return {
        str(k): str(v)
        for k, v in raw.items()
        if isinstance(k, str) and v is not None
    }


def _load_file_settings(
    base_dir: Path | None = None,
) -> dict[str, str]:
    root = base_dir or Path(__file__).parent
    settings = _load_json_config(root / ENDPOINTS_FILENAME)
    settings.update(_load_json_config(root / DEV_OVERRIDE_FILENAME))
    return settings


_FILE_SETTINGS = _load_file_settings()


def _setting(
    key: str, default: str, overrides: dict[str, str] | None = None,
) -> str:
    env_value = os.environ.get(key)
    if env_value is not None:
        return env_value
    source = _FILE_SETTINGS if overrides is None else overrides
    return source.get(key, default)


# Mode A account-login config keys.
CONF_ACCESS_TOKEN = "access_token"
CONF_USER_ID = "user_id"
CONF_USER_TYPE = "user_type"
CONF_TOKEN_EXPIRES_AT = "token_expires_at"
CONF_CHAIN_ISSUED_AT = "chain_issued_at"
CONF_DEVICE_ID = "device_id"
CONF_YB_ENV = "yb_env"
CONF_RELAY_BASE_URL = "relay_base_url"

ENV_RELEASE = "release"
ENV_TEST = "test"
ENV_PRE = "pre"
ENV_LABELS = {
    ENV_RELEASE: txt.HA_ENV_RELEASE,
    ENV_TEST: txt.HA_ENV_TEST,
    ENV_PRE: txt.HA_ENV_PRE,
}
HEADER_TARGET_ENV = "X-YB-Target-Env"

ACCOUNT_BASE_URL = _setting(
    "YB_ACCOUNT_BASE_URL", "https://yuanbao.tencent.com"
).strip().rstrip("/")
ACCOUNT_ROUTE_ENV = _setting("YB_ROUTE_ENV", "").strip()
ACCOUNT_PRODUCT = _setting("YB_ACCOUNT_PRODUCT", "bot").strip()
ACCOUNT_SOURCE = _setting("YB_ACCOUNT_SOURCE", "app").strip()
ACCOUNT_SCENE = "home_assistant"
ACCOUNT_INSTANCE_ID = "24"
ACCOUNT_HTTP_TIMEOUT_SECONDS = 10
ACCOUNT_HEADER_BOT_VERSION = "X-Bot-Version"
ACCOUNT_HEADER_APP_VERSION = "X-AppVersion"
ACCOUNT_HEADER_OPERATION_SYSTEM = "X-OperationSystem"
ACCOUNT_HEADER_OS_VERSION = "X-OS_VERSION"
HA_OPERATION_SYSTEM = "HomeAssistance"


def _read_plugin_version() -> str:
    try:
        manifest = json.loads(
            Path(__file__).with_name("manifest.json").read_text(encoding="utf-8")
        )
        return str(manifest.get("version") or "")
    except (OSError, ValueError):
        return ""


PLUGIN_VERSION = _read_plugin_version()

HA_APP_BUNDLE_ID = "com.tencent.yuanbao.ha"


def get_ha_version() -> str:
    try:
        from homeassistant.const import __version__
        return str(__version__)
    except (ImportError, AttributeError):
        return ""


def get_haos_version(hass) -> str:
    override = _setting("YB_HA_OS_VERSION", "").strip()
    if override:
        return override
    try:
        from homeassistant.components.hassio.coordinator import get_os_info
        version = str(get_os_info(hass).get("version") or "")
        if version:
            return version
    except Exception:  # pylint: disable=broad-except
        pass
    try:
        from homeassistant.components.hassio.coordinator import get_host_info
        host = str(get_host_info(hass).get("operating_system") or "")
        return host.replace("HassOS ", "", 1).strip()
    except Exception:  # pylint: disable=broad-except
        return ""


MAX_ACCOUNT_VERSION_BYTES = 32


def account_version(value: str) -> str:
    """Protocol 3.7: version fields are at most 32 bytes; oversized values register as empty."""
    if len(value.encode("utf-8")) > MAX_ACCOUNT_VERSION_BYTES:
        return ""
    return value


ACCOUNT_PATH_GET_CODE = "/api/v5/accountLogic/scanLogin/getCode"
ACCOUNT_PATH_CHECK_STATUS = "/api/v5/accountLogic/scanLogin/checkStatus"
ACCOUNT_PATH_EXCHANGE = "/api/v5/accountLogic/scanLogin/exchange"
ACCOUNT_PATH_REFRESH = "/api/v5/accountLogic/token/refresh"

# Refresh the formal ticket before it expires. Refresh keeps the same X-Unique-Id.
TOKEN_REFRESH_SKEW_SECONDS = 600
TOKEN_REFRESH_MIN_INTERVAL_SECONDS = 60

# Production long-connection endpoint. A local xiaoyuan_bridge_env.json can
# switch the running integration to test or pre.
HA_WS_GATEWAY_URL = _setting(
    "YB_HA_WS_GATEWAY_URL", "wss://device-wss.yuanbao.tencent.com/wss/connection"
).strip()
HA_WS_PROTOCOL_READY = _setting("YB_HA_WS_PROTOCOL_READY", "1").strip() == "1"

HA_WS_INSTANCE_ID = _setting(
    "YB_HA_WS_INSTANCE_ID", ACCOUNT_INSTANCE_ID
).strip()
HA_WS_APP_BUNDLE_ID = _setting(
    "YB_HA_WS_APP_BUNDLE_ID", HA_APP_BUNDLE_ID
).strip()
HA_WS_ENV_NAME = _setting("YB_HA_WS_ENV_NAME", "").strip()
_WSS_PACKAGE_TYPES = ("dev", "release", "pre")
_package_type = _setting("YB_HA_WS_PACKAGE_TYPE", "release").strip().lower()
HA_WS_PACKAGE_TYPE = (
    _package_type if _package_type in _WSS_PACKAGE_TYPES else "release"
)
_bind_mode = _setting("YB_HA_WS_BIND_MODE", "0").strip()
HA_WS_BIND_MODE = int(_bind_mode) if _bind_mode.isdigit() else 0


@dataclass(frozen=True)
class BridgeEndpoints:
    """Resolved account and long-connection endpoints for one integration entry."""

    env: str
    account_base_url: str
    route_env: str
    gateway_url: str
    package_type: str
    relay_upstream_url: str
    announce_env: bool = False


def _read_profile_file(path: Path) -> dict[str, dict[str, str]]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    profiles: dict[str, dict[str, str]] = {}
    for key in (ENV_RELEASE, ENV_TEST, ENV_PRE):
        item = raw.get(key)
        if not isinstance(item, dict):
            continue
        profiles[key] = {
            str(name): "" if value is None else str(value)
            for name, value in item.items()
            if isinstance(name, str)
        }
    return profiles


def env_file_path(base_dir: Path | None = None) -> Path:
    """One local address file: HA /config, or the repo root in a checkout."""
    if base_dir is not None:
        return base_dir / HA_PROFILES_FILENAME
    component_dir = Path(__file__).parent
    # custom_components/<domain> -> HA /config, or the repo root in a checkout.
    if len(component_dir.parents) > 1:
        return component_dir.parents[1] / HA_PROFILES_FILENAME
    return component_dir / HA_PROFILES_FILENAME


def _read_env_document(base_dir: Path | None = None) -> dict[str, Any]:
    try:
        raw = json.loads(env_file_path(base_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def load_env_profiles(base_dir: Path | None = None) -> dict[str, dict[str, str]]:
    """Read release/test/pre addresses from the single local env file."""
    return _read_profile_file(env_file_path(base_dir))


def local_env_meta(base_dir: Path | None = None) -> tuple[str, str]:
    raw = _read_env_document(base_dir)
    active = str(raw.get("active") or "").strip().lower()
    relay = str(raw.get("relay_base_url") or "").strip().rstrip("/")
    return active, relay


def local_env_file_present(base_dir: Path | None = None) -> bool:
    """True when this machine has the gitignored test/pre address file."""
    return env_file_path(base_dir).is_file()


def local_profile_ready(env: str) -> bool:
    """Release ships in the repo. Test and pre need a local address file."""
    if env == ENV_RELEASE:
        return True
    profile = load_env_profiles().get(env, {})
    return bool(
        str(profile.get("YB_HA_WS_GATEWAY_URL") or "").strip()
        and str(profile.get("YB_RELAY_UPSTREAM_URL") or "").strip()
    )


def normalize_relay_url(raw: str) -> str:
    text = (raw or "").strip().rstrip("/")
    if not text:
        return ""
    if any(mark in text for mark in ("<", ">", " ")):
        raise ValueError("invalid relay url")
    candidate = text if "://" in text else f"http://{text}"
    parsed = urlparse(candidate)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("invalid relay url")
    if parsed.username or parsed.password:
        raise ValueError("invalid relay url")
    return candidate.rstrip("/")


def env_for_package(package_type: str) -> str:
    if package_type == ENV_PRE:
        return ENV_PRE
    if package_type == "dev":
        return ENV_TEST
    return ENV_RELEASE


def _release_choice(
    profile: dict[str, str], production: dict[str, str],
) -> tuple[str, str, str, str]:
    account = str(
        profile.get("YB_ACCOUNT_BASE_URL")
        or production.get("YB_ACCOUNT_BASE_URL")
        or "https://yuanbao.tencent.com"
    ).strip().rstrip("/")
    gateway = str(
        profile.get("YB_HA_WS_GATEWAY_URL")
        or production.get("YB_HA_WS_GATEWAY_URL")
        or ""
    ).strip()
    package = str(
        profile.get("YB_HA_WS_PACKAGE_TYPE")
        or production.get("YB_HA_WS_PACKAGE_TYPE")
        or "release"
    ).strip().lower()
    if "YB_ROUTE_ENV" in profile:
        route = str(profile.get("YB_ROUTE_ENV") or "").strip()
    else:
        route = str(production.get("YB_ROUTE_ENV") or "").strip()
    return account, gateway, package, route


def _staged_choice(
    profile: dict[str, str], relay_url: str,
) -> tuple[str, str, str, str]:
    return (
        (relay_url or "").strip().rstrip("/"),
        str(profile.get("YB_HA_WS_GATEWAY_URL") or "").strip(),
        str(profile.get("YB_HA_WS_PACKAGE_TYPE") or "").strip().lower(),
        str(profile.get("YB_ROUTE_ENV") or "").strip(),
    )


def endpoints_from_choice(
    env: str, relay_url: str, base_dir: Path | None = None,
) -> BridgeEndpoints:
    """Build endpoints for an environment chosen in the HA UI."""
    selected = env if env in ENV_LABELS else ENV_RELEASE
    profile = load_env_profiles(base_dir).get(selected, {})
    production = _load_json_config(Path(__file__).parent / ENDPOINTS_FILENAME)
    if selected == ENV_RELEASE:
        account, gateway, package, route = _release_choice(profile, production)
    else:
        account, gateway, package, route = _staged_choice(profile, relay_url)
    if package not in _WSS_PACKAGE_TYPES:
        package = "release" if selected == ENV_RELEASE else ""
    return BridgeEndpoints(
        env=selected,
        account_base_url=account,
        route_env=route,
        gateway_url=gateway,
        package_type=package,
        relay_upstream_url=str(
            profile.get("YB_RELAY_UPSTREAM_URL") or ""
        ).strip().rstrip("/"),
        announce_env=True,
    )


def file_bridge_endpoints() -> BridgeEndpoints:
    """Endpoints from process env, then endpoints.json."""
    return BridgeEndpoints(
        env=env_for_package(HA_WS_PACKAGE_TYPE),
        account_base_url=ACCOUNT_BASE_URL,
        route_env=ACCOUNT_ROUTE_ENV,
        gateway_url=HA_WS_GATEWAY_URL,
        package_type=HA_WS_PACKAGE_TYPE,
        relay_upstream_url="",
        announce_env=False,
    )


def endpoints_for_entry(
    entry: Any, base_dir: Path | None = None,
) -> BridgeEndpoints:
    """UI selection wins. Otherwise the active field in xiaoyuan_bridge_env.json."""
    options = getattr(entry, "options", None) or {}
    active, file_relay = local_env_meta(base_dir)
    env = str(options.get(CONF_YB_ENV) or active or "").strip().lower()
    if env not in ENV_LABELS:
        return file_bridge_endpoints()
    relay = str(options.get(CONF_RELAY_BASE_URL) or file_relay or "").strip()
    chosen = endpoints_from_choice(env, relay, base_dir)
    if env != ENV_RELEASE and not chosen.gateway_url:
        return file_bridge_endpoints()
    return chosen


def suggested_env(entry: Any = None) -> str:
    options = getattr(entry, "options", None) or {}
    env = str(options.get(CONF_YB_ENV) or "").strip().lower()
    if env in ENV_LABELS:
        return env
    active, _relay = local_env_meta()
    if active in ENV_LABELS:
        return active
    return env_for_package(HA_WS_PACKAGE_TYPE)


def suggested_relay(entry: Any = None) -> str:
    options = getattr(entry, "options", None) or {}
    saved = str(options.get(CONF_RELAY_BASE_URL) or "").strip()
    if saved:
        return saved
    _active, file_relay = local_env_meta()
    if file_relay:
        return file_relay
    if ACCOUNT_BASE_URL.startswith("http://"):
        return ACCOUNT_BASE_URL
    return ""


WS_FIRST_PING_DELAY_SECONDS = 10
WS_AUTH_TIMEOUT_SECONDS = 10
WS_RESPONSE_TIMEOUT_SECONDS = 5
WS_MAX_CONCURRENT_COMMANDS = 4
WS_MAX_MISSED_PINGS = 2

STATUS_CONNECTING = "connecting"
STATUS_CONNECTED = "connected"
STATUS_OFFLINE = "offline"
STATUS_REAUTH_REQUIRED = "reauth_required"
STATUS_WAITING_GATEWAY = "waiting_gateway"
STATUS_KICKED_OUT = "kicked_out"
STATUS_STOPPED = "stopped"

# homeassistant.const.EVENT_CORE_CONFIG_UPDATE; location_name 变化时触发 update 上报（协议 4.6）
EVENT_CORE_CONFIG_UPDATE = "core_config_updated"
# homeassistant.const.EVENT_HOMEASSISTANT_STOP; HA 关机时主动停止长连接，避免阻塞关机阶段
EVENT_HOMEASSISTANT_STOP = "homeassistant_stop"

# HaReportRsp codes (protocol v0.7 section 5.4).
REPORT_CODE_UNBOUND = 2001
UNBOUND_MESSAGE = txt.HA_UNBOUND
