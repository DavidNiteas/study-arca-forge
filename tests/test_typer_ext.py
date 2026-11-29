"""typer 封装层测试：命令执行、回执组装、退出码映射、stdout/stderr 分流。"""

import json

import pytest
import typer

from arca_forge.protocol import ErrorCode, ForgeError, Receipt
from arca_forge.typer_ext import (
    EXIT_USAGE_ERROR,
    emit_diagnostic,
    emit_receipt,
    execute_command,
    receipt_command,
)


def test_execute_command_success_tuple():
    receipt, code = execute_command("version", lambda: ("ok", {"v": 1}))

    assert isinstance(receipt, Receipt)
    assert code == 0
    assert receipt.status == "ok"
    assert receipt.result == {"v": 1}
    assert receipt.error is None
    assert receipt.command == "version"
    assert receipt.timing is not None


def test_execute_command_warnings_tuple():
    receipt, code = execute_command("x", lambda: ("committed", {"a": 1}, ["slow"]))

    assert code == 0
    assert receipt.status == "committed"
    assert receipt.warnings == ["slow"]


def test_execute_command_forge_error_maps_exit_code():
    def boom():
        raise ForgeError(ErrorCode.usage_error, "bad", {"arg": "name"})

    receipt, code = execute_command("x", boom)

    assert code == EXIT_USAGE_ERROR == 3
    assert receipt.status == "rejected"
    assert receipt.error["code"] == "usage_error"
    assert receipt.error["details"] == {"arg": "name"}


def test_execute_command_forge_error_keeps_result_and_status():
    def boom():
        raise ForgeError(
            ErrorCode.target_not_empty,
            "exists",
            status="partial",
            result={"files": 2},
        )

    receipt, code = execute_command("x", boom)

    assert receipt.status == "partial"
    assert receipt.result == {"files": 2}
    assert code == 2


def test_execute_command_structured_object():
    class Outcome:
        status = "invalid"
        result = {"diff": {"missing": ["a.md"]}}
        error = {"code": "object_corrupt", "message": "mismatch", "details": {}}
        warnings = []

    receipt, code = execute_command("x", lambda: Outcome())

    assert receipt.status == "invalid"
    assert receipt.result == {"diff": {"missing": ["a.md"]}}
    assert receipt.error["code"] == "object_corrupt"
    assert code == 4


def test_execute_command_rejects_bad_return():
    with pytest.raises(TypeError):
        execute_command("x", lambda: 42)


def test_receipt_command_writes_single_json_line(capsys):
    @receipt_command("demo")
    def demo():
        return "ok", {"hello": "world"}

    with pytest.raises(typer.Exit) as info:
        demo()

    assert info.value.exit_code == 0

    captured = capsys.readouterr()
    lines = [line for line in captured.out.splitlines() if line.strip()]
    assert len(lines) == 1
    payload = json.loads(lines[0])
    assert payload["command"] == "demo"
    assert payload["status"] == "ok"
    assert payload["result"] == {"hello": "world"}


def test_emit_receipt_and_diagnostic_streams(capsys):
    emit_receipt(Receipt(command="c", status="ok", result={"k": "中文"}))
    emit_diagnostic("进度：50%")

    captured = capsys.readouterr()
    assert '"schema"' in captured.out
    assert "中文" in captured.out
    assert "进度" in captured.err
    assert "进度" not in captured.out
