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


# ---------------------------------------------------------------------------
# tool 身份（跨成员协议缺陷修正，P1.1）：回执 tool 必须标识被调用工具
# ---------------------------------------------------------------------------


def _demo_app() -> typer.Typer:
    demo = typer.Typer(add_completion=False, no_args_is_help=False)

    @demo.command("ping")
    @receipt_command("ping")
    def ping():
        return "ok", {"pong": True}

    # 第二个命令：typer 对「单命令应用」会折叠成该命令本身（不再注入子命令名），
    # 故自造 app 至少要两个命令，才能覆盖真实的子命令调用路径。
    @demo.command("pong")
    @receipt_command("pong")
    def pong():
        return "ok", {"ping": True}

    return demo


def test_run_app_tool_id_overrides_envelope_tool(capsys):
    from arca_forge.typer_ext import run_app

    code = run_app(_demo_app(), ["ping"], prog_name="aw", tool_id="study-arca-wiki")

    assert code == 0
    lines = [line for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert len(lines) == 1
    payload = json.loads(lines[0])
    assert payload["command"] == "ping"
    assert payload["tool"] == "study-arca-wiki"


def test_run_app_tool_id_defaults_to_forge_and_does_not_leak(capsys):
    from arca_forge import TOOL_ID
    from arca_forge.typer_ext import run_app

    assert run_app(_demo_app(), ["ping"], prog_name="aw") == 0
    default_payload = json.loads(
        [line for line in capsys.readouterr().out.splitlines() if line.strip()][0]
    )
    assert default_payload["tool"] == TOOL_ID

    # 显式 tool_id 只作用于该次调用，不外溢到下一次
    assert run_app(_demo_app(), ["ping"], tool_id="study-arca-wiki") == 0
    scoped = json.loads(
        [line for line in capsys.readouterr().out.splitlines() if line.strip()][0]
    )
    assert scoped["tool"] == "study-arca-wiki"

    assert run_app(_demo_app(), ["ping"]) == 0
    again = json.loads(
        [line for line in capsys.readouterr().out.splitlines() if line.strip()][0]
    )
    assert again["tool"] == TOOL_ID
