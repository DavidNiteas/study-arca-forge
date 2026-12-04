"""协议词表测试：回执 envelope / 状态词表 / 错误码全集 / 退出码映射 / capabilities。"""

import json

import pytest

from arca_forge import PROTOCOL_VERSION, TOOL_ID, __version__
from arca_forge.protocol import (
    ALL_STATUSES,
    CALL_ERROR_CODES,
    CAPABILITIES_SCHEMA,
    ERROR_CODE_GROUPS,
    EXIT_CODES,
    INTERNAL_ERROR_CODES,
    READ_STATUSES,
    RECEIPT_SCHEMA,
    WRITE_STATUSES,
    ErrorCode,
    ForgeError,
    Receipt,
    Timing,
    build_capabilities,
    error_payload,
    exit_code_for,
    is_known_status,
    is_read_status,
    is_write_status,
)

RECEIPT_KEYS = [
    "schema",
    "protocol_version",
    "tool",
    "command",
    "status",
    "operation_id",
    "result",
    "error",
    "warnings",
    "timing",
]


# ---------------------------------------------------------------------------
# 包身份与回执 envelope
# ---------------------------------------------------------------------------


def test_package_identity():
    assert __version__ == "1.0.1"
    assert PROTOCOL_VERSION == "1"
    assert TOOL_ID == "study-arca-forge"


def test_receipt_envelope_fields():
    receipt = Receipt(command="version", status="ok", result={"a": 1})
    data = receipt.to_dict()

    assert list(data) == RECEIPT_KEYS
    assert data["schema"] == RECEIPT_SCHEMA == "forge.cli-receipt/1"
    assert data["protocol_version"] == PROTOCOL_VERSION
    assert data["tool"] == TOOL_ID
    assert data["command"] == "version"
    assert data["status"] == "ok"
    assert data["operation_id"] is None
    assert data["result"] == {"a": 1}
    assert data["error"] is None
    assert data["warnings"] == []
    assert set(data["timing"]) == {"started_at", "duration_ms"}
    assert isinstance(data["timing"]["duration_ms"], int)


def test_receipt_json_roundtrip():
    receipt = Receipt(
        command="skill inject",
        status="committed",
        result={"files": 1, "skill_name": "hello-forge"},
        warnings=["w1"],
        operation_id="op-1",
        timing=Timing(started_at="2026-11-29T10:00:00+08:00", duration_ms=12),
    )
    text = receipt.to_json()

    assert "\n" not in text
    payload = json.loads(text)
    assert payload == receipt.to_dict()
    assert payload["warnings"] == ["w1"]
    assert payload["timing"] == {"started_at": "2026-11-29T10:00:00+08:00", "duration_ms": 12}


def test_receipt_error_shape():
    err = error_payload(ErrorCode.usage_error, "bad usage", {"arg": "name"})
    assert err == {
        "code": "usage_error",
        "message": "bad usage",
        "details": {"arg": "name"},
    }
    assert error_payload("anything", "m")["details"] == {}

    receipt = Receipt(command="x", status="rejected", error=err)
    assert receipt.to_dict()["error"] == err


def test_forge_error_payload():
    exc = ForgeError(ErrorCode.target_not_empty, "目标已存在", {"target": "d"})

    assert exc.code == "target_not_empty"
    assert exc.status == "rejected"
    assert str(exc) == "目标已存在"
    assert exc.to_dict() == {
        "code": "target_not_empty",
        "message": "目标已存在",
        "details": {"target": "d"},
    }
    assert exc.result == {}
    assert exc.warnings == []


# ---------------------------------------------------------------------------
# 状态词表
# ---------------------------------------------------------------------------


def test_write_statuses_vocabulary():
    assert WRITE_STATUSES == {"committed", "rejected", "indeterminate", "partial"}


def test_read_statuses_vocabulary():
    assert READ_STATUSES == {"ok", "unavailable", "invalid"}


def test_status_predicates():
    assert is_write_status("committed")
    assert is_write_status("partial")
    assert not is_write_status("ok")

    assert is_read_status("unavailable")
    assert is_read_status("invalid")
    assert not is_read_status("committed")

    assert is_known_status("partial")
    assert is_known_status("ok")
    assert not is_known_status("done")
    assert ALL_STATUSES == WRITE_STATUSES | READ_STATUSES


# ---------------------------------------------------------------------------
# 错误码枚举
# ---------------------------------------------------------------------------


def test_error_code_groups_complete():
    sizes = {group: len(codes) for group, codes in ERROR_CODE_GROUPS.items()}

    assert sizes == {
        "call": 8,
        "semantic": 9,
        "store": 6,
        "transfer": 5,
        "evidence": 2,
        "migration": 2,
    }
    assert sum(sizes.values()) == len(ErrorCode) == 32

    flat = {code for codes in ERROR_CODE_GROUPS.values() for code in codes}
    assert flat == set(ErrorCode)


def test_error_code_enum_is_str():
    assert isinstance(ErrorCode.usage_error, str)
    assert ErrorCode.usage_error == "usage_error"
    assert ErrorCode("target_not_empty") is ErrorCode.target_not_empty
    # io_error 登记在调用组，但退出码映射归 4（见 exit_code_for）
    assert ErrorCode.io_error in ERROR_CODE_GROUPS["call"]
    assert "io_error" not in CALL_ERROR_CODES
    assert ErrorCode.object_corrupt in INTERNAL_ERROR_CODES


# ---------------------------------------------------------------------------
# 退出码映射
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("status", ["committed", "ok"])
def test_exit_code_zero(status):
    assert exit_code_for(status) == 0


def test_exit_code_rejected():
    assert exit_code_for("rejected") == 1
    # 语义组错误码进写路径 rejected → 仍是 1
    assert exit_code_for("rejected", ErrorCode.revision_conflict) == 1
    assert exit_code_for("rejected", "unresolved_reference") == 1


@pytest.mark.parametrize("status", ["partial", "indeterminate"])
def test_exit_code_two(status):
    assert exit_code_for(status) == 2


@pytest.mark.parametrize("code", sorted(CALL_ERROR_CODES))
def test_exit_code_call_group_is_three(code):
    assert exit_code_for("rejected", code) == 3


@pytest.mark.parametrize(
    "code",
    [ErrorCode.io_error, ErrorCode.object_corrupt, ErrorCode.object_missing, ErrorCode.store_locked],
)
def test_exit_code_internal_is_four(code):
    assert exit_code_for("rejected", code) == 4


def test_exit_code_unknown_error_code_is_four():
    assert exit_code_for("committed", "not_a_real_code") == 4
    assert exit_code_for("ok", "MADE_UP") == 4


def test_exit_code_unknown_status_is_four():
    assert exit_code_for("weird_status") == 4
    assert exit_code_for(None) == 4


def test_exit_codes_table():
    assert EXIT_CODES == {
        0: "success",
        1: "rejected",
        2: "partial_or_indeterminate",
        3: "call_error",
        4: "internal_or_corrupt",
    }


# ---------------------------------------------------------------------------
# capabilities
# ---------------------------------------------------------------------------


def test_capabilities_shape():
    caps = build_capabilities(
        "study-arca-forge",
        __version__,
        "1",
        {"skills": {"count": 0, "names": []}},
    )

    assert caps["schema"] == CAPABILITIES_SCHEMA == "forge.capabilities/1"
    assert caps["tool"] == "study-arca-forge"
    assert caps["version"] == __version__
    assert caps["protocol_version"] == "1"
    assert caps["receipt_schema"] == RECEIPT_SCHEMA
    assert caps["statuses"] == {
        "write": sorted(WRITE_STATUSES),
        "read": sorted(READ_STATUSES),
    }
    assert caps["error_codes"]["count"] == len(ErrorCode) == 32
    assert caps["error_codes"]["groups"]["call"][0] == "usage_error"
    assert caps["exit_codes"] == EXIT_CODES
    assert caps["skills"] == {"count": 0, "names": []}
    json.dumps(caps)  # 必须可序列化


def test_capabilities_extra_cannot_override_core():
    with pytest.raises(ForgeError) as info:
        build_capabilities("t", "1", "1", {"tool": "other"})

    assert info.value.code == "usage_error"
