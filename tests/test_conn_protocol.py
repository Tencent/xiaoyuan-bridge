import unittest
from types import SimpleNamespace

from custom_components.yuanbao_bridge.const import (
    ACCOUNT_PRODUCT,
    ACCOUNT_SOURCE,
    CONF_ACCESS_TOKEN,
    CONF_USER_ID,
    PLUGIN_VERSION,
)
from custom_components.yuanbao_bridge.conn_protocol import (
    CMD_TYPE_PUSH,
    CMD_TYPE_PUSH_ACK,
    AuthBindIdentity,
    ConnectionAction,
    SeqNoGenerator,
    build_head,
    build_push_ack,
    classify_auth_code,
    classify_close_code,
    classify_kickout_status,
    generate_msg_id,
)


class ConnProtocolTest(unittest.TestCase):
    def test_auth_code_categories(self):
        self.assertEqual(classify_auth_code(0), ConnectionAction.CONNECTED)
        self.assertEqual(classify_auth_code(41101), ConnectionAction.CONNECTED)
        self.assertEqual(classify_auth_code(41104), ConnectionAction.REFRESH_TOKEN)
        self.assertEqual(classify_auth_code(50400), ConnectionAction.RECONNECT)
        self.assertEqual(classify_auth_code(41102), ConnectionAction.CONFLICT)
        self.assertEqual(classify_auth_code(41109), ConnectionAction.UPGRADE)
        self.assertEqual(classify_auth_code(41106), ConnectionAction.REAUTH)
        self.assertEqual(classify_auth_code(99999), ConnectionAction.STOP)

    def test_close_and_kickout_categories(self):
        self.assertEqual(classify_close_code(1000), ConnectionAction.RECONNECT)
        self.assertEqual(classify_close_code(4002), ConnectionAction.REFRESH_TOKEN)
        self.assertEqual(classify_close_code(41104), ConnectionAction.REFRESH_TOKEN)
        self.assertEqual(classify_close_code(4014), ConnectionAction.CONFLICT)
        self.assertEqual(classify_close_code(4021), ConnectionAction.REAUTH)
        self.assertEqual(classify_close_code(4013), ConnectionAction.STOP)
        self.assertEqual(classify_close_code(41109), ConnectionAction.UPGRADE)
        self.assertEqual(classify_close_code(49999), ConnectionAction.RECONNECT)
        self.assertEqual(
            classify_kickout_status(4002), ConnectionAction.REFRESH_TOKEN
        )
        self.assertEqual(
            classify_kickout_status(41104), ConnectionAction.REFRESH_TOKEN
        )
        self.assertEqual(
            classify_kickout_status(4014), ConnectionAction.CONFLICT
        )
        self.assertEqual(
            classify_kickout_status(4021), ConnectionAction.REAUTH
        )
        self.assertEqual(
            classify_kickout_status(99999), ConnectionAction.STOP
        )

    def test_push_ack_preserves_msg_id_and_module(self):
        seq = SeqNoGenerator()
        head = build_head(
            "ha_command",
            "ha_bridge",
            seq.next(),
            cmd_type=CMD_TYPE_PUSH,
            need_ack=True,
        )
        ack = build_push_ack(head, seq.next())
        self.assertEqual(ack.cmd_type, CMD_TYPE_PUSH_ACK)
        self.assertEqual(ack.cmd, head.cmd)
        self.assertEqual(ack.module, head.module)
        self.assertEqual(ack.msg_id, head.msg_id)
        self.assertFalse(ack.need_ack)
        self.assertNotIn("-", generate_msg_id())

    def test_auth_bind_identity_payload(self):
        identity = AuthBindIdentity(
            biz_id="homeAssistant",
            uid="user-1234",
            source="app",
            product="bot",
            token="token",
            device_id="device-1234",
            instance_id="24",
            app_bundle_id="ha-plugin",
            env_name="test-env",
        )
        payload = identity.to_payload()
        self.assertEqual(payload["biz_id"], "homeAssistant")
        self.assertEqual(payload["auth_info"]["uid"], "user-1234")
        self.assertEqual(payload["device_info"]["device_id"], "device-1234")
        self.assertEqual(payload["device_info"]["instance_id"], "24")
        self.assertEqual(payload["device_info"]["app_version"], PLUGIN_VERSION)
        self.assertEqual(payload["env_name"], "test-env")
        self.assertEqual(payload["bind_mode"], 0)
        self.assertNotIn("session_id", payload)

    def test_auth_bind_identity_from_config_entry(self):
        entry = SimpleNamespace(data={
            CONF_ACCESS_TOKEN: "formal-token",
            CONF_USER_ID: "user-1234",
        })
        identity = AuthBindIdentity.from_config_entry(
            entry,
            device_id="device-1234",
            instance_id="24",
            app_bundle_id="ha-plugin",
            env_name="test-env",
        )
        payload = identity.to_payload()
        self.assertEqual(payload["biz_id"], "homeAssistant")
        self.assertEqual(payload["auth_info"], {
            "uid": "user-1234",
            "source": ACCOUNT_SOURCE,
            "token": "formal-token",
            "product": ACCOUNT_PRODUCT,
        })
        self.assertEqual(payload["device_info"], {
            "device_id": "device-1234",
            "instance_id": "24",
            "app_bundle_id": "ha-plugin",
            "app_version": PLUGIN_VERSION,
            "app_operation_system": "HomeAssistance",
            "package_type": "release",
            "bot_version": "",
            "os_version": "",
        })
        self.assertEqual(payload["env_name"], "test-env")
        self.assertEqual(payload["bind_mode"], 0)

    def test_auth_bind_identity_accepts_package_type(self):
        identity = AuthBindIdentity.from_config_entry(
            SimpleNamespace(data={}),
            device_id="device-1234",
            instance_id="24",
            app_bundle_id="ha-plugin",
            package_type="release",
            bot_version="2026.11.0",
        )
        info = identity.to_payload()["device_info"]
        self.assertEqual(info["package_type"], "release")
        self.assertEqual(info["bot_version"], "2026.11.0")
        self.assertNotEqual(info["bot_version"], PLUGIN_VERSION)

    def test_auth_bind_identity_with_empty_entry(self):
        identity = AuthBindIdentity.from_config_entry(
            SimpleNamespace(data={}),
            device_id="device-1234",
            instance_id="24",
            app_bundle_id="ha-plugin",
        )
        payload = identity.to_payload()
        self.assertEqual(payload["auth_info"]["uid"], "")
        self.assertEqual(payload["auth_info"]["token"], "")
        self.assertNotIn("env_name", payload)


if __name__ == "__main__":
    unittest.main()
