"""CLI 行为测试：回执 JSON、退出码映射（用法错误 3 而非 click 默认 2）、inject→verify 闭环。"""

import json

import typer
from typer.testing import CliRunner

from arca_forge.cli import app, run
from arca_forge.skills import SKILL_META_FILENAME

SKILL = "hello-forge"

_runner = CliRunner()


def _receipt(stdout: str) -> dict:
    """stdout 必须只含若干整行 JSON；返回唯一一行并断言单行。"""

    lines = [line for line in stdout.splitlines() if line.strip()]
    assert len(lines) == 1, f"stdout 应只有一行回执，实际 {len(lines)} 行：{lines!r}"
    return json.loads(lines[0])


# ---------------------------------------------------------------------------
# 读路径
# ---------------------------------------------------------------------------


def test_capabilities_via_cli_runner():
    result = _runner.invoke(app, ["capabilities"])

    assert result.exit_code == 0
    receipt = _receipt(result.stdout)

    assert receipt["schema"] == "forge.cli-receipt/1"
    assert receipt["protocol_version"] == "1"
    assert receipt["tool"] == "study-arca-forge"
    assert receipt["command"] == "capabilities"
    assert receipt["status"] == "ok"
    assert receipt["error"] is None

    caps = receipt["result"]
    assert caps["schema"] == "forge.capabilities/1"
    assert caps["version"]
    assert caps["error_codes"]["count"] == 32
    assert SKILL in caps["skills"]["names"]
    assert caps["skills"]["count"] >= 1
    assert {item["name"] for item in caps["skills"]["items"]} >= {SKILL}


def test_version_via_cli_runner():
    result = _runner.invoke(app, ["version"])

    assert result.exit_code == 0
    receipt = _receipt(result.stdout)
    assert receipt["command"] == "version"
    assert receipt["status"] == "ok"
    assert receipt["result"]["tool"] == "study-arca-forge"
    assert receipt["result"]["protocol_version"] == "1"


def test_skill_list_via_cli_runner():
    result = _runner.invoke(app, ["skill", "list"])

    assert result.exit_code == 0
    receipt = _receipt(result.stdout)
    assert receipt["command"] == "skill list"
    assert receipt["status"] == "ok"
    assert receipt["result"]["count"] >= 1
    names = [item["name"] for item in receipt["result"]["skills"]]
    assert SKILL in names


# ---------------------------------------------------------------------------
# 写路径 + 校验闭环
# ---------------------------------------------------------------------------


def test_cli_inject_then_verify(tmp_path):
    inject_result = _runner.invoke(
        app, ["skill", "inject", SKILL, "--target", str(tmp_path)]
    )

    assert inject_result.exit_code == 0
    inject_receipt = _receipt(inject_result.stdout)
    assert inject_receipt["command"] == "skill inject"
    assert inject_receipt["status"] == "committed"
    assert inject_receipt["result"]["files"] >= 1
    assert (tmp_path / SKILL / SKILL_META_FILENAME).is_file()

    verify_result = _runner.invoke(
        app, ["skill", "verify", SKILL, "--target", str(tmp_path)]
    )

    assert verify_result.exit_code == 0
    verify_receipt = _receipt(verify_result.stdout)
    assert verify_receipt["command"] == "skill verify"
    assert verify_receipt["status"] == "ok"
    assert (
        verify_receipt["result"]["content_sha256"]
        == inject_receipt["result"]["content_sha256"]
    )


def test_cli_inject_existing_rejected_exit_1(tmp_path):
    first = _runner.invoke(app, ["skill", "inject", SKILL, "--target", str(tmp_path)])
    assert first.exit_code == 0

    second = _runner.invoke(app, ["skill", "inject", SKILL, "--target", str(tmp_path)])

    assert second.exit_code == 1
    receipt = _receipt(second.stdout)
    assert receipt["status"] == "rejected"
    assert receipt["error"]["code"] == "target_not_empty"


def test_cli_inject_force_succeeds(tmp_path):
    _runner.invoke(app, ["skill", "inject", SKILL, "--target", str(tmp_path)])

    forced = _runner.invoke(
        app, ["skill", "inject", SKILL, "--target", str(tmp_path), "--force"]
    )

    assert forced.exit_code == 0
    receipt = _receipt(forced.stdout)
    assert receipt["status"] == "committed"
    assert receipt["result"]["overwritten"] is True


def test_cli_verify_tampered_exit_4(tmp_path):
    _runner.invoke(app, ["skill", "inject", SKILL, "--target", str(tmp_path)])
    (tmp_path / SKILL / "SKILL.md").write_text("tampered\n", encoding="utf-8", newline="\n")

    result = _runner.invoke(app, ["skill", "verify", SKILL, "--target", str(tmp_path)])

    assert result.exit_code == 4
    receipt = _receipt(result.stdout)
    assert receipt["status"] == "invalid"
    assert receipt["error"]["code"] == "object_corrupt"
    assert receipt["result"]["diff"]["hash_mismatch"] == ["SKILL.md"]


# ---------------------------------------------------------------------------
# 用法错误：click 默认 2 → 协议 3
# ---------------------------------------------------------------------------


def test_cli_usage_error_exit_code_is_3(capsys):
    """缺必需参数：协议层退出码必须为 3（不是 click 默认 2）。"""

    code = run(["skill", "inject"])

    assert code == 3

    captured = capsys.readouterr()
    receipt = _receipt(captured.out)
    assert receipt["status"] == "rejected"
    assert receipt["error"]["code"] == "usage_error"
    assert receipt["command"] == "skill inject"
    # 人类可读用法提示必须走 stderr
    assert "Usage" in captured.err


def test_cli_usage_error_unknown_command_exit_3(capsys):
    code = run(["no-such-command"])

    assert code == 3
    captured = capsys.readouterr()
    receipt = _receipt(captured.out)
    assert receipt["error"]["code"] == "usage_error"


def test_cli_no_args_exit_3(capsys):
    code = run([])

    assert code == 3
    captured = capsys.readouterr()
    receipt = _receipt(captured.out)
    assert receipt["error"]["code"] == "usage_error"


def test_click_runner_standalone_still_reports_2():
    """对照组：不经济封装的 click 默认退出码是 2，证明映射层真的改写了它。"""

    result = _runner.invoke(app, ["skill", "inject"])

    assert result.exit_code == 2


def test_cli_help_exits_zero():
    result = _runner.invoke(app, ["--help"])

    assert result.exit_code == 0
    assert "capabilities" in result.stdout


# ---------------------------------------------------------------------------
# 返修 · 缺陷 A：失败也须恰一行 JSON（不得空 stdout / 不得 traceback 冒充输出）
# ---------------------------------------------------------------------------


def test_cli_inject_target_is_file_exit_4(tmp_path, capsys):
    (tmp_path / SKILL).write_text("occupied\n", encoding="utf-8", newline="\n")

    code = run(["skill", "inject", SKILL, "--target", str(tmp_path)])

    assert code == 4
    captured = capsys.readouterr()
    receipt = _receipt(captured.out)  # _receipt 断言 stdout 恰一行
    assert receipt["status"] != "ok"
    assert receipt["status"] == "rejected"
    assert receipt["error"]["code"] == "io_error"
    assert receipt["error"]["details"]["kind"] == "not_a_directory"


def test_cli_inject_oserror_produces_io_error_receipt(tmp_path, monkeypatch, capsys):
    from arca_forge import skills as skills_mod

    def boom(dest, entries):
        raise OSError("disk full")

    monkeypatch.setattr(skills_mod, "_write_entries", boom)

    code = run(["skill", "inject", SKILL, "--target", str(tmp_path)])

    assert code == 4
    captured = capsys.readouterr()
    receipt = _receipt(captured.out)
    assert receipt["command"] == "skill inject"
    assert receipt["status"] == "rejected"
    assert receipt["error"]["code"] == "io_error"
    assert receipt["error"]["details"]["operation"] == "write_skill"
    assert "Traceback" not in captured.out


def test_run_app_catchall_emits_indeterminate_receipt(capsys):
    """未捕获异常：stdout 仍须恰一行回执，traceback 全文进 stderr。"""

    from arca_forge.typer_ext import run_app

    boom_app = typer.Typer(add_completion=False, no_args_is_help=False)

    @boom_app.command("boom")
    def boom():
        raise RuntimeError("kaboom")

    @boom_app.command("noop")
    def noop():
        return None

    code = run_app(boom_app, ["boom"], prog_name="af")

    assert code == 4
    captured = capsys.readouterr()
    receipt = _receipt(captured.out)
    assert receipt["status"] == "indeterminate"
    assert receipt["error"]["code"] == "io_error"
    assert "RuntimeError" in receipt["error"]["message"]
    assert "kaboom" in receipt["error"]["message"]
    assert receipt["tool"] == "study-arca-forge"
    # traceback 只走 stderr
    assert "Traceback" in captured.err
    assert "Traceback" not in captured.out


def test_cli_case_variant_skill_name_is_usage_error(tmp_path, capsys):
    """大小写变体名 → 回执带 candidates 的 usage_error（退出码 3）。"""

    code = run(["skill", "inject", SKILL.upper(), "--target", str(tmp_path)])

    assert code == 3
    captured = capsys.readouterr()
    receipt = _receipt(captured.out)
    assert receipt["error"]["code"] == "usage_error"
    assert receipt["error"]["details"]["candidates"] == [SKILL]


def test_cli_inject_case_variant_target_dir_rejected_exit_1(tmp_path, capsys):
    """终修 · 安全不变量：变体目录视为既存 → 无 --force 拦截（exit 1，仍恰一行 JSON）。"""

    (tmp_path / SKILL.upper()).mkdir()

    code = run(["skill", "inject", SKILL, "--target", str(tmp_path)])

    assert code == 1
    captured = capsys.readouterr()
    receipt = _receipt(captured.out)
    assert receipt["status"] == "rejected"
    assert receipt["error"]["code"] == "target_not_empty"
    assert receipt["error"]["details"]["case_variant"] is True
    assert receipt["warnings"], "case_variant 警示应出现在回执 envelope"
    assert not (tmp_path / SKILL.upper() / "SKILL.md").exists()
