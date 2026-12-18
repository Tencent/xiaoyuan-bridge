"""Protobuf codec for ConnMsg/Head and the ha_bridge business messages."""
from __future__ import annotations

from typing import Any

from .conn_protocol import AuthBindIdentity, ConnHead
from .pb import conn_common_pb2 as channel
from .pb import ha_command_pb2 as command
from .pb import ha_command_result_pb2 as result
from .pb import ha_report_pb2 as report


def _fill_head(target: Any, head: ConnHead) -> None:
    target.cmd_type = head.cmd_type
    target.cmd = head.cmd
    target.seq_no = head.seq_no
    target.msg_id = head.msg_id
    target.module = head.module
    target.need_ack = head.need_ack
    target.status = head.status


def encode_conn_msg(head: ConnHead, body: bytes = b"") -> bytes:
    msg = channel.ConnMsg()
    _fill_head(msg.head, head)
    msg.data = body
    return msg.SerializeToString()


def decode_conn_msg(raw: bytes) -> tuple[ConnHead, bytes]:
    msg = channel.ConnMsg.FromString(raw)
    head = ConnHead(
        cmd_type=msg.head.cmd_type,
        cmd=msg.head.cmd,
        seq_no=msg.head.seq_no,
        msg_id=msg.head.msg_id,
        module=msg.head.module,
        need_ack=msg.head.need_ack,
        status=msg.head.status,
    )
    return head, msg.data


def encode_auth_bind(identity: AuthBindIdentity) -> bytes:
    payload = identity.to_payload()
    msg = channel.AuthBindReq()
    msg.biz_id = payload["biz_id"]
    msg.auth_info.uid = payload["auth_info"]["uid"]
    msg.auth_info.source = payload["auth_info"]["source"]
    msg.auth_info.token = payload["auth_info"]["token"]
    msg.auth_info.product = payload["auth_info"]["product"]
    msg.device_info.device_id = payload["device_info"]["device_id"]
    msg.device_info.instance_id = payload["device_info"]["instance_id"]
    msg.device_info.app_bundle_id = payload["device_info"]["app_bundle_id"]
    msg.device_info.app_version = payload["device_info"]["app_version"]
    msg.device_info.app_operation_system = payload["device_info"][
        "app_operation_system"
    ]
    msg.device_info.package_type = payload["device_info"]["package_type"]
    msg.device_info.bot_version = payload["device_info"]["bot_version"]
    msg.device_info.os_version = payload["device_info"]["os_version"]
    msg.bind_mode = payload["bind_mode"]
    if payload.get("env_name"):
        msg.env_name = payload["env_name"]
    return msg.SerializeToString()


def decode_auth_bind_rsp(raw: bytes) -> dict[str, Any]:
    msg = channel.AuthBindRsp.FromString(raw)
    return {
        "code": msg.code,
        "message": msg.message,
        "connect_id": msg.connect_id,
        "timestamp": msg.timestamp,
        "client_ip": msg.client_ip,
    }


def encode_ping() -> bytes:
    return channel.PingReq().SerializeToString()


def decode_ping_rsp(raw: bytes) -> dict[str, Any]:
    msg = channel.PingRsp.FromString(raw)
    return {"heart_interval": msg.heart_interval, "timestamp": msg.timestamp}


def decode_kickout(raw: bytes) -> dict[str, Any]:
    msg = channel.KickoutMsg.FromString(raw)
    return {
        "status": msg.status,
        "reason": msg.reason,
        "other_device_name": msg.other_device_name,
    }


def decode_ha_command_push(raw: bytes) -> dict[str, Any]:
    msg = command.HaCommandPush.FromString(raw)
    return {
        "request_id": msg.request_id,
        "type": msg.type,
        "biz_data": msg.biz_data,
        "timeout_ms": msg.timeout_ms,
    }


def encode_ha_report_req(payload: dict[str, Any]) -> bytes:
    msg = report.HaReportReq()
    msg.type = str(payload.get("type") or "")
    msg.biz_data = str(payload.get("biz_data") or "")
    return msg.SerializeToString()


def decode_ha_report_rsp(raw: bytes) -> dict[str, Any]:
    msg = report.HaReportRsp.FromString(raw)
    return {"code": msg.code, "message": msg.message, "biz_data": msg.biz_data}


def encode_ha_command_result_req(payload: dict[str, Any]) -> bytes:
    msg = result.HaCommandResultReq()
    msg.request_id = str(payload.get("request_id") or "")
    msg.type = str(payload.get("type") or "")
    msg.code = int(payload.get("code") or 0)
    msg.message = str(payload.get("message") or "")
    msg.biz_data = str(payload.get("biz_data") or "")
    msg.exec_ms = int(payload.get("exec_ms") or 0)
    return msg.SerializeToString()


def decode_ha_command_result_rsp(raw: bytes) -> dict[str, Any]:
    msg = result.HaCommandResultRsp.FromString(raw)
    return {"code": msg.code, "message": msg.message}
