"""User-facing text for the XiaoYuan bridge, in one place.

Everything a user can read lives here, grouped by where they see it:

* ``APP_*``    — sent to the XiaoYuan app (``ha_command_result.message``)
* ``HA_*``     — shown inside Home Assistant (entities, config flow, Repairs)
* ``LOGIN_*``  — the QR login flow shown during setup

Keep formatting rules in mind when editing:

* ``{name}``-style placeholders are filled with ``str.format``; keep the braces.
* Chinese text must not pad the placeholder with spaces: 家居设备{name}已关闭,
  not 家居设备 {name} 已关闭. ``tests/test_error_kinds.py`` enforces this.
* ``Home Assistant`` is a product name and keeps its internal space.

This module holds no logic, only strings and the lookups that resolve them.
"""
from __future__ import annotations

# ---------------------------------------------------------------------------
# App-visible text: every message the app can show as a toast.
# ---------------------------------------------------------------------------

# Generic per-kind fallbacks. Keyed by error_kinds.ERROR_KIND_*.
APP_VENDOR_ERRORS = {
    "device_off": "家居设备{name}已关闭，请先开启后再操作",
    "mode_not_support_temp": "家居设备{name}当前模式下无法设置温度",
    "value_out_of_range": "家居设备{name}的设置数值超出支持范围",
    "mode_not_supported": "家居设备{name}不支持该操作",
    "device_offline": "家居设备{name}已离线，请检查电源与网络",
    "device_not_responding": "家居设备{name}未响应，请稍后重试",
    "auth_expired": "家居设备{name}所属集成登录态已失效，请在 Home Assistant 中重新登录",
    "command_rejected": "家居设备{name}拒绝了该指令，可能不支持此操作",
    "internal": "家居设备{name}控制失败，请稍后重试",
}

# Pre-flight rejection: 家居设备{name}{reason}, where reason is one of the below.
APP_POWERED_OFF_PREFIX = "家居设备{name}{reason}"
APP_POWERED_OFF_TEMP = "已关闭，请先开启后再设置温度"
APP_POWERED_OFF_FAN = "已关闭，请先开启后再调整风速"
APP_POWERED_OFF_SWING = "已关闭，请先开启后再调整扫风"

# Auth fallback: used when the integration title is known.
APP_AUTH_EXPIRED_WITH_INTEGRATION = (
    "家居设备{name}所属集成（{integration}）登录态已失效，"
    "请在 Home Assistant 中重新登录"
)
APP_AUTH_EXPIRED = (
    "家居设备{name}所属集成登录态已失效，请在 Home Assistant 中重新登录"
)

# Entity / availability problems.
APP_ENTITY_UNSUPPORTED_ACTION = "家居设备{name}不支持{action}"
APP_ENTITY_UNAVAILABLE = "家居设备{name}当前不可用，请检查电源、网络或集成"
APP_ENTITY_NOT_FOUND = "{entity_id}不存在或未开放给 Assist"
APP_ENTITY_ID_INVALID = "entity_id 格式无效"
APP_SENSITIVE_FORBIDDEN = "不允许对敏感家居设备{entity_id}执行{action}"

# Tool argument validation.
APP_UNSUPPORTED_ARGUMENTS = "包含未支持的参数"
APP_PARAMS_NOT_OBJECT = "params 必须是对象"
APP_ACTION_REQUIRED = "action 必须是非空字符串"
APP_ACTION_UNSUPPORTED = "不支持的动作{action}"
APP_ACTION_NOT_SUPPORTED = "家居设备{name}不支持{action}"
APP_ONLY_ONE_PARAM = "一次调用只能设置一个参数"
APP_MISSING_PARAM = "缺少参数{param}"
APP_PARAM_MUST_BE_INT = "{key}必须是整数"
APP_PARAM_MUST_BE_NUMBER = "{key}必须是有效数字"
APP_PARAM_MUST_BE_BOOL = "{key}必须是布尔值"
APP_PARAM_MUST_BE_STRING = "{key}必须是非空字符串"
APP_PARAM_BAD_ENUM = "不支持{key}{value}，可选值：{options}"
APP_PARAM_UNCHECKABLE = "无法校验参数{key}"
APP_PARAM_OUT_OF_BOUNDS = "{key}必须在{min}到{max}之间"
APP_PARAM_BAD_STEP = "{key}必须按{step}的步进调整"
APP_RGB_INVALID = "rgb_color 必须是 3 个 0 到 255 的整数"
APP_NOTIFY_MESSAGE_INVALID = "message 必须是播放文本、文本指令或 Seek"

# Rename HA.
APP_RENAME_MISSING = "缺少参数 ha_name"
APP_RENAME_EMPTY = "ha_name 不能为空"
APP_RENAME_TOO_LONG = "ha_name 不能超过 {max} 个字符"
APP_RENAME_FAILED = "修改 HA 名称失败：{error}"

# Concurrency / protocol level.
APP_MODEL_MISMATCH = "型号与实体不符，实际为 {model}"
APP_BUSY = "HA客户端忙，请稍后再试"
APP_COMMAND_NOT_EXECUTED = "指令未执行"

# ---------------------------------------------------------------------------
# Home Assistant UI text: entity names, states, attributes, Repairs.
# ---------------------------------------------------------------------------

HA_INTEGRATION_TITLE = "小元智家"
HA_RECONNECT_BUTTON = "重新连接"
HA_CONNECTION_SENSOR = "连接状态"

HA_STATUS_CONNECTING = "正在连接小元"
HA_STATUS_CONNECTED = "已连接小元"
HA_STATUS_OFFLINE = "长连接离线"
HA_STATUS_REAUTH_REQUIRED = "需要重新登录"
HA_STATUS_WAITING_GATEWAY = "等待正式长连接配置"
HA_STATUS_KICKED_OUT = "登录已在其他连接使用"
HA_STATUS_STOPPED = "连接已停止"

HA_ATTR_PLUGIN_VERSION = "插件版本"
HA_ATTR_ENV = "当前环境"
HA_ATTR_DEVICE_ID = "设备编号"
HA_ATTR_ACCOUNT = "小元账号"
HA_ATTR_TICKET_ISSUED_AT = "票据链签发时间"
HA_ATTR_TICKET_EXPIRE_AT = "票据到期时间"
HA_ATTR_LAST_REFRESH = "最近票据刷新时间"
HA_ATTR_LAST_CONNECTED = "最近连接成功时间"
HA_ATTR_LAST_DISCONNECTED = "最近断开时间"
HA_ATTR_LAST_DISCONNECT_REASON = "最近断开原因"
HA_ATTR_LAST_COMMAND = "最近指令"
HA_ATTR_LAST_COMMAND_AT = "最近指令时间"
HA_ATTR_LAST_COMMAND_RESULT = "最近指令结果"
HA_ATTR_LAST_COMMAND_ELAPSED = "最近指令耗时"
HA_ATTR_LAST_ERROR = "最近错误"
HA_ATTR_ADVICE = "处理建议"

HA_ADVICE_KICKED_OUT = "登录已在其他连接使用，请检查是否有重复实例"
HA_ADVICE_STOPPED = "连接已停止，请检查最近错误或升级插件"
HA_ADVICE_REAUTH = "重新扫码登录"
HA_ADVICE_WAITING_GATEWAY = "等待后台提供正式长连接地址和协议"
HA_ADVICE_DEFAULT = "检查长连接配置，或点“重新连接”"

HA_COMMAND_SUCCESS = "成功"
HA_COMMAND_FAILED = "失败"

HA_ENV_RELEASE = "正式环境"
HA_ENV_TEST = "测试环境"
HA_ENV_PRE = "预发环境"

HA_UNBOUND = "这台 HA 已解绑，需要重新扫码登录"
HA_CONFLICT_OTHER_CONNECTION = "这台 HA 的登录信息在另一处使用"

HA_SETUP_SUCCESS = (
    "已登录小元账号。正式长连接接入信息就绪后，插件会自动连接。\n\n"
    "如果设备列表为空，请先在 HA 的「设置 → 语音助手 → 公开」中开放设备，"
    "再回到小元 App 刷新。"
)
HA_SETUP_SUCCESS_TITLE = "小元智家已登录"

# Status reasons surfaced by the websocket client.
HA_REASON_MISSING_GATEWAY_PARAMS = "缺少网关分配的公参: {missing}"
HA_REASON_MISSING_TICKET = "缺少正式登录票据"
HA_REASON_INTEGRATION_REMOVED = "已在 HA 中删除集成，需要重新扫码"
HA_REASON_TICKET_REFRESHING = "票据需要刷新，正在刷新"
HA_REASON_PLUGIN_UPGRADE = "插件版本需要升级"
HA_REASON_TICKET_EXPIRED = "登录票据已过期"
HA_REASON_TICKET_REFRESH_FAILED = "票据刷新失败，需要重新扫码"
HA_REASON_TICKET_TOO_SHORT = "票据刷新未返回足够长的新有效期，需要重新登录"
HA_REASON_TICKET_REFRESHED_RECONNECT = "票据已刷新，等待重连"
HA_REASON_TICKET_REFRESHED = "票据已刷新"
HA_REASON_NO_ENDPOINT = "正式长连接地址或协议尚未就绪"
HA_REASON_CONNECTING = "正在建立 HA 长连接"

# ---------------------------------------------------------------------------
# QR login flow.
# ---------------------------------------------------------------------------

LOGIN_REFRESH_QR_HINT = "请刷新二维码重新扫码"

LOGIN_APP_SESSION_EXPIRED = "小元 App 登录态已过期，请在 App 重新登录后扫码"
LOGIN_INVALID_CREDENTIALS = "请求参数或二维码凭证无效"
LOGIN_SERVICE_UNAVAILABLE = "账号服务暂时不可用"
LOGIN_TICKET_ISSUE_FAILED = "账号服务签票失败"
LOGIN_QR_PENDING = "二维码尚未确认"
LOGIN_QR_CANCELLED = "二维码已取消，请刷新二维码"
LOGIN_QR_USED = "二维码已被使用，请刷新二维码"
LOGIN_QR_INVALID = "二维码已失效，请刷新二维码"
LOGIN_CONFIG_UNAVAILABLE = "扫码登录配置不可用，请联系服务提供方"
LOGIN_TOO_FREQUENT = "操作过于频繁，请刷新二维码"
LOGIN_ACCOUNT_REQUIREMENT = "请在小元 App 使用符合条件的已登录账号扫码"
LOGIN_QR_EXPIRED = "二维码已过期或已失效，请刷新二维码"
LOGIN_FAILED = "扫码登录失败"

LOGIN_RELAY_REQUIRED = "测试或预发环境需要填写中继地址"
LOGIN_SERVICE_RETRY = "账号服务暂时不可用，请稍后重试"
LOGIN_EXCHANGE_TIMEOUT = "兑换超时后无法确认结果，{hint}"
LOGIN_TICKET_NOT_RECEIVED = "登录票据已生成但本地未收到，{hint}"
LOGIN_EXCHANGE_UNCERTAIN = "兑换结果不确定，{hint}"
LOGIN_QR_EXPIRED_SHORT = "二维码已过期"
LOGIN_SESSION_FINAL = "扫码会话终态 status={status}"

# ---------------------------------------------------------------------------
# Keyword fragments matched against vendor error text (lowercased).
# Some vendors reply in Chinese, so these fragments are Chinese too.
# ---------------------------------------------------------------------------

KEYWORD_INVALID_BOOL = "无法被转为"
KEYWORD_LOGIN_EXPIRED = "登录过期"
KEYWORD_TOKEN = "令牌"
KEYWORD_AUTH = "鉴权"

# ---------------------------------------------------------------------------
# Internal validation messages (surfaced as 1001/5001 reasons when triggered).
# ---------------------------------------------------------------------------

VALIDATION_HA_NAME_LENGTH = "ha_name 为空或超过 128 字符"
VALIDATION_VERSION_TOO_LONG = "{name}超过{max}字节"
VALIDATION_INTEGRATIONS_TOO_LONG = "integrations 超过 512 字节"
VALIDATION_BIZ_DATA_TYPE = "biz_data 必须是字符串或空值"
VALIDATION_BIZ_DATA_JSON = "biz_data 不是合法 JSON"
VALIDATION_BIZ_DATA_OBJECT = "biz_data 必须是 JSON object"


def vendor_error(kind: str, name: str) -> str:
    """Render the App-visible fallback text for one error kind."""
    template = APP_VENDOR_ERRORS.get(kind, APP_VENDOR_ERRORS["internal"])
    return template.format(name=name)


def auth_expired(name: str, integration: str = "") -> str:
    """Render the App-visible auth-expired text, with the integration if known."""
    if integration:
        return APP_AUTH_EXPIRED_WITH_INTEGRATION.format(
            name=name, integration=integration,
        )
    return APP_AUTH_EXPIRED.format(name=name)
