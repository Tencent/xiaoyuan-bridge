# XiaoYuan Home Assistant Integration

Current version: `1.0.0`.

This repository contains the XiaoYuan Home custom integration for Home Assistant. It provides QR-code login and a long-lived connection. The integration does not talk to brand-specific devices such as plugs or air conditioners directly. It calls the standard entities and services that Home Assistant has already exposed to Assist.

## 1. Architecture

```text
HA config page
  → account service (QR login / credential exchange / credential refresh)
  → XiaoYuan app confirms the scan
  → the integration stores the login credential and a stable device_id
  → HA WSS gateway
  → ha_report / ha_command / ha_command_result
  → HA Core / the brand integration
  → device
```

| Module | Responsibility |
|---|---|
| `yb_tools.py` | Entity lookup, capability checks, HA service calls, state read-back, and business result codes |
| `yb_actions.py` | Entity action catalog, parameter validation, and target-state confirmation |
| `ha_adapter.py` | `yb_*` tools, structured result codes, concurrency limits, and `request_id` deduplication |
| `identity.py` | Builds a stable, redacted HA client `device_id` |
| `request_store.py` | Persists request results for deduplication |
| `result_codes.py` | Business result codes and their server mapping |
| `ha_command.py` | Command encode/decode, dispatch by type (`list_devices` / `control` / `rename`), reply assembly, and retry |
| `ha_report.py` | `online` / `update` / `logout` reports and their retry policy |
| `pb/` | Protobuf bindings for the long-connection protocol |
| `pb_codec.py` | Protobuf encode/decode for channel messages and business payloads |
| `ws_transport.py` | WSS send/receive, `auth-bind`, heartbeat, push ACK, command dispatch, and report scheduling |
| `account_errors.py` | Account business-error policy and error mapping |
| `account_login.py` | QR-login HTTP flow and credential refresh |
| `config_flow.py` | Renders the login QR code locally, then polls, exchanges, and stores the config |
| `conn_protocol.py` | Channel constants, ACK, error-code policy, and reconnect backoff |
| `ha_ws_client.py` | Scheduled credential refresh, connection state machine, reconnect, and unbind cleanup |

## 2. Install the integration

### Manual install

Copy the `custom_components/yuanbao_bridge` directory into Home Assistant's `config/custom_components/` directory, then restart Home Assistant.

### HACS

The repository includes `hacs.json` and `manifest.json`, so it can be installed as a HACS custom repository.

## 3. QR login

1. In Home Assistant, open **Settings → Devices & services → Add integration** and search for **XiaoYuan Home**.
2. The integration asks the account service for a login link and renders the QR code locally.
3. Scan the QR code in the XiaoYuan app and confirm.
4. After authorization, the integration stores the login credential and opens the long connection.

The QR code contains only the public login link. Sensitive credentials stay in the local process and in protected config. They are not written to logs or to the QR code. The credential is refreshed before it expires. If the integration receives an unbind or expiry notice, it asks for a new scan.

## 4. Device tools

| Tool | What it does |
|---|---|
| `yb_list_devices` | Lists entities exposed to Assist, their state, and the `actions` they can run now |
| `yb_get_state` | Reads an entity's state by `entity_id` |
| `yb_rename_ha` | Changes the HA instance name (`location_name`) |
| `yb_call_action` | Runs one HA action from an entity's `actions` |

Available actions depend on the entity's current attributes and `supported_features`:

| Domain | Supported actions |
|---|---|
| `switch` / `light` | On and off. Lights also support `brightness` (0–255), `color_temp_kelvin`, `rgb_color`, and `effect` |
| `climate` | On and off, target temperature, HVAC mode, fan speed, swing, and target humidity |
| `cover` | Open, close, stop, and position 0–100. Doors, garage doors, and gates are blocked by default |
| `fan` | On and off, speed, preset mode, oscillation, and direction |
| `humidifier` | On and off, target humidity, and mode |
| `media_player` | Volume, mute, volume up and down, play, pause, stop, next, previous, and sound mode |
| `number` / `button` / `notify` | Set a value, press a button, and `send_message` |

## 5. Local development and tests

Local development and unit tests need Python 3.11+:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m unittest discover -s tests -v
```

To troubleshoot inside Home Assistant, temporarily enable logs in `configuration.yaml`:

```yaml
logger:
  logs:
    custom_components.yuanbao_bridge: info
```

Do not log tokens, cookies, or other account secrets.

## 6. Safety boundaries

- Assist exposure check: only entities the user has exposed to Assist are accessed
- Action allow-list and parameter checks driven by each entity's `actions`
- Sensitive entities such as locks and garage doors are blocked, as are unavailable devices
- Concurrency limit of 4 commands, identical `request_id` values are merged, and results are deduplicated for 24 hours
- Action timeouts, request rate limits, and per-device throttling. Local persistence files are mode `0600`
