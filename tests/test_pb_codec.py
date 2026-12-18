import unittest
from types import SimpleNamespace

from custom_components.yuanbao_bridge import pb_codec
from custom_components.yuanbao_bridge.conn_protocol import (
    AuthBindIdentity,
    ConnHead,
)
from custom_components.yuanbao_bridge.const import (
    CONF_ACCESS_TOKEN,
    CONF_USER_ID,
    PLUGIN_VERSION,
)
from custom_components.yuanbao_bridge.pb import (
    conn_common_pb2,
    ha_command_pb2,
    ha_command_result_pb2,
    ha_report_pb2,
)


def make_identity(**kwargs):
    entry = SimpleNamespace(
        data={CONF_ACCESS_TOKEN: "formal-token", CONF_USER_ID: "user-1234"}
    )
    return AuthBindIdentity.from_config_entry(
        entry,
        device_id="d" * 36,
        instance_id="24",
        app_bundle_id="ha-plugin",
        env_name="test-env",
        **kwargs,
    )


class PbCodecTest(unittest.TestCase):
    def test_conn_msg_roundtrip(self):
        head = ConnHead(
            cmd_type=2, cmd="ha_command", seq_no=7, msg_id="m-7",
            module="ha_bridge", need_ack=True, status=0,
        )
        raw = pb_codec.encode_conn_msg(head, b"payload")
        decoded, body = pb_codec.decode_conn_msg(raw)
        self.assertEqual(decoded, head)
        self.assertEqual(body, b"payload")

    def test_auth_bind_fields(self):
        msg = conn_common_pb2.AuthBindReq.FromString(
            pb_codec.encode_auth_bind(make_identity())
        )
        self.assertEqual(msg.biz_id, "homeAssistant")
        self.assertEqual(msg.auth_info.uid, "user-1234")
        self.assertEqual(msg.auth_info.source, "app")
        self.assertEqual(msg.auth_info.token, "formal-token")
        self.assertEqual(msg.auth_info.product, "bot")
        self.assertEqual(msg.device_info.device_id, "d" * 36)
        self.assertEqual(msg.device_info.instance_id, "24")
        self.assertEqual(msg.device_info.app_bundle_id, "ha-plugin")
        self.assertEqual(msg.device_info.app_version, PLUGIN_VERSION)
        self.assertEqual(msg.device_info.app_operation_system, "HomeAssistance")
        self.assertEqual(
            msg.device_info.DESCRIPTOR.fields_by_name[
                "app_operation_system"
            ].number,
            2,
        )
        self.assertEqual(msg.device_info.package_type, "release")
        self.assertEqual(msg.device_info.bot_version, "")
        self.assertEqual(
            msg.device_info.DESCRIPTOR.fields_by_name["package_type"].number, 14
        )
        self.assertEqual(
            msg.device_info.DESCRIPTOR.fields_by_name["bot_version"].number, 24
        )
        self.assertEqual(msg.device_info.os_version, "")
        self.assertEqual(
            msg.device_info.DESCRIPTOR.fields_by_name["os_version"].number, 25
        )
        self.assertEqual(msg.bind_mode, 0)
        self.assertEqual(msg.env_name, "test-env")

    def test_auth_bind_bot_version_is_ha_core_version(self):
        msg = conn_common_pb2.AuthBindReq.FromString(
            pb_codec.encode_auth_bind(make_identity(bot_version="2026.11.0"))
        )
        self.assertEqual(msg.device_info.bot_version, "2026.11.0")
        self.assertNotEqual(msg.device_info.bot_version, PLUGIN_VERSION)
        self.assertEqual(msg.device_info.app_version, PLUGIN_VERSION)

    def test_auth_bind_os_version_is_haos_version(self):
        msg = conn_common_pb2.AuthBindReq.FromString(
            pb_codec.encode_auth_bind(make_identity(os_version="13.1"))
        )
        self.assertEqual(msg.device_info.os_version, "13.1")
        self.assertNotEqual(msg.device_info.bot_version, "13.1")

    def test_business_field_numbers(self):
        expected = {
            "HaCommandPush": [("request_id", 1), ("type", 2),
                              ("biz_data", 3), ("timeout_ms", 4)],
            "HaReportReq": [("type", 1), ("biz_data", 2)],
            "HaReportRsp": [("code", 1), ("message", 2), ("biz_data", 3)],
            "HaCommandResultReq": [("request_id", 1), ("type", 2),
                                   ("code", 3), ("message", 4),
                                   ("biz_data", 5), ("exec_ms", 6)],
            "HaCommandResultRsp": [("code", 1), ("message", 2)],
        }
        modules = (ha_command_pb2, ha_report_pb2, ha_command_result_pb2)
        for name, fields in expected.items():
            descriptor = next(
                getattr(module, name).DESCRIPTOR
                for module in modules
                if hasattr(module, name)
            )
            actual = [(f.name, f.number) for f in descriptor.fields]
            with self.subTest(message=name):
                self.assertEqual(actual, fields)

    def test_business_payload_roundtrip(self):
        push = ha_command_pb2.HaCommandPush(
            request_id="r1", type="list_devices", biz_data="{}",
            timeout_ms=5000,
        )
        self.assertEqual(
            pb_codec.decode_ha_command_push(push.SerializeToString()),
            {"request_id": "r1", "type": "list_devices",
             "biz_data": "{}", "timeout_ms": 5000},
        )
        result = {"request_id": "r1", "type": "list_devices", "code": 0,
                  "message": "", "biz_data": "{}", "exec_ms": 12}
        parsed = ha_command_result_pb2.HaCommandResultReq.FromString(
            pb_codec.encode_ha_command_result_req(result)
        )
        self.assertEqual(parsed.request_id, "r1")
        self.assertEqual(parsed.exec_ms, 12)

    def test_ping_kickout_and_report(self):
        self.assertEqual(
            pb_codec.decode_ping_rsp(
                conn_common_pb2.PingRsp(
                    heart_interval=30, timestamp=123
                ).SerializeToString()
            ),
            {"heart_interval": 30, "timestamp": 123},
        )
        self.assertEqual(
            pb_codec.decode_kickout(
                conn_common_pb2.KickoutMsg(
                    status=4014, reason="other device"
                ).SerializeToString()
            )["status"],
            4014,
        )
        report = pb_codec.decode_ha_report_rsp(
            ha_report_pb2.HaReportRsp(
                code=2001, message="unbound", biz_data=""
            ).SerializeToString()
        )
        self.assertEqual(report["code"], 2001)


if __name__ == "__main__":
    unittest.main()
