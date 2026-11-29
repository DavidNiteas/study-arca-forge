"""MCP 桥测试：派生正确性 / 白名单 / confirmed 链 / 回执透传 / stdio 握手。

测试策略：
* 派生与白名单：直接读 typer 命令面，与 CLI 参数逐项对账（防「手写第二份工具定义」）
* 调用链：既测 ``invoke_tool`` 原语（含失败收敛），也测服务器侧（in-process 客户端 + 真 stdio 子进程）
* 透传保真：用固定回执行文本比对**字符级恒等**，证明桥不重排、不改写
"""

import asyncio
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest
import typer

from arca_forge import mcp_bridge
from arca_forge.cli import COMMAND_INDEX, app, run
from arca_forge.mcp_bridge import (
    COMMAND_POLICY,
    CONFIRM_PARAM,
    TOOL_PREFIX,
    CliRun,
    CommandPolicy,
    build_argv,
    derive_surface,
    extract_receipt_text,
    invoke_tool,
)
from arca_forge.mcp_server import build_server
from arca_forge.protocol import ForgeError

SKILL = "hello-forge"
ROOT = Path(__file__).resolve().parents[1]


def _surface():
    return derive_surface(app)


def _spec(command: str):
    specs = {spec.command_name: spec for spec in _surface().tools}
    assert command in specs, f"命令未进入 MCP 面：{command}（现有 {sorted(specs)}）"
    return specs[command]


def _receipt(text: str) -> dict:
    payload = json.loads(text)
    assert payload["schema"] == "forge.cli-receipt/1"
    return payload


# ---------------------------------------------------------------------------
# 派生正确性
# ---------------------------------------------------------------------------


def test_derived_tool_names_cover_whitelist():
    surface = _surface()

    assert surface.tool_names() == [
        "arca__forge__capabilities",
        "arca__forge__skill_inject",
        "arca__forge__skill_list",
        "arca__forge__skill_verify",
        "arca__forge__version",
    ]
    registrable = [
        command for command, policy in COMMAND_POLICY.items() if not policy.irreversible
    ]
    assert len(surface.tools) == len(registrable)


def test_tool_names_follow_namespace_convention():
    pattern = re.compile(r"^arca__forge__[a-z][a-z0-9_]*$")

    for spec in _surface().tools:
        assert spec.tool_name.startswith(TOOL_PREFIX)
        assert pattern.match(spec.tool_name), spec.tool_name
        # 命名 = 命令路径下划线拼接（skill inject → skill_inject）
        assert spec.tool_name == TOOL_PREFIX + "_".join(spec.command_path)


def test_irreversible_command_is_excluded_from_tools():
    surface = _surface()
    excluded = {item["command"]: item["reason"] for item in surface.excluded}

    assert "mcp serve" in excluded, "长驻服务进程不得注册成 MCP 工具"
    assert COMMAND_POLICY["mcp serve"].irreversible is True
    assert "arca__forge__mcp_serve" not in surface.tool_names()
    assert excluded["mcp serve"]


def test_derived_schema_matches_cli_params():
    """工具参数必须与 typer 命令参数一一对应（无手写第二份定义）。"""

    command = typer.main.get_command(app).commands["skill"].commands["inject"]
    cli_params = {param.name: param for param in command.params}
    spec = _spec("skill inject")

    assert {param.name for param in spec.params} == set(cli_params)
    for param in spec.params:
        source = cli_params[param.name]
        assert param.required is bool(source.required)
        assert param.kind == source.param_type_name
        assert param.help == (source.help or "").strip()
        if param.kind == "argument":
            assert param.flags == tuple(source.opts)
        else:
            assert param.flags == tuple(source.opts)

    schema = spec.input_schema
    assert set(schema["properties"]) == set(cli_params) | {CONFIRM_PARAM}
    assert schema["required"] == ["name", "target"]
    assert schema["properties"]["name"]["type"] == "string"
    # Path 注解在 JSON Schema 里仍是 string（命令行文本语义）
    assert schema["properties"]["target"]["type"] == "string"
    assert schema["properties"]["force"]["type"] == "boolean"
    assert schema["properties"][CONFIRM_PARAM]["type"] == "boolean"

    read_schema = _spec("version").input_schema
    assert read_schema["properties"] == {}, "只读命令不得凭空多出 confirmed 参数"


def test_unregistered_command_is_excluded_by_default():
    extra = typer.Typer(add_completion=False, no_args_is_help=False)

    @extra.command("secret")
    def secret() -> None:  # pragma: no cover - 只用于派生
        """未登记白名单的命令。"""

    @extra.command("version")
    def version_alias() -> None:  # pragma: no cover - 只用于派生
        """已登记白名单的命令。"""

    # 白名单与命令面成对给：全局 COMMAND_POLICY 描述的是 cli.py 的命令面，
    # 套到自定义应用上会触发「白名单登记的命令不在命令面内」自检（见下一条测试）。
    surface = derive_surface(extra, policy={"version": CommandPolicy(reason="只读直通")})

    assert surface.tool_names() == [TOOL_PREFIX + "version"]
    reasons = {item["command"]: item["reason"] for item in surface.excluded}
    assert "secret" in reasons
    assert "白名单未登记" in reasons["secret"]


def test_single_command_root_is_rejected():
    """D2：根是单命令（TyperCommand）→ 显式报错，不静默返回空表面。"""

    single = typer.Typer(add_completion=False, no_args_is_help=False)

    @single.command("only")
    def only() -> None:  # pragma: no cover - 只用于派生
        """唯一命令。"""

    with pytest.raises(ForgeError) as info:
        derive_surface(single, policy={})

    assert info.value.code == "capability_unsupported"
    assert "单命令" in info.value.message


def test_orphan_policy_key_is_rejected():
    """D2：白名单里拼错的命令路径不再静默消失。"""

    app2 = typer.Typer(add_completion=False, no_args_is_help=False)

    @app2.command("version")
    def version_cmd() -> None:  # pragma: no cover - 只用于派生
        """版本。"""

    @app2.command("extra")
    def extra_cmd() -> None:  # pragma: no cover - 只用于派生
        """额外命令。"""

    policy = {
        "version": CommandPolicy(reason="只读直通"),
        "skill injectt": CommandPolicy(write=True),  # 故意拼错
    }

    with pytest.raises(ForgeError) as info:
        derive_surface(app2, policy=policy)

    assert info.value.code == "capability_unsupported"
    assert info.value.details["orphans"] == ["skill injectt"]


def test_command_index_matches_cli_face():
    """D9：capabilities 的 COMMAND_INDEX 必须与 typer 命令面逐条一致（防漂移）。"""

    surface = _surface()
    walked = {spec.command_name for spec in surface.tools} | {
        item["command"] for item in surface.excluded
    }
    indexed = {item["name"] for item in COMMAND_INDEX}

    assert indexed == walked
    assert len(COMMAND_INDEX) == len(indexed), "COMMAND_INDEX 不得有重复条目"


# ---------------------------------------------------------------------------
# 参数 → argv
# ---------------------------------------------------------------------------


def test_build_argv_positionals_before_options(tmp_path):
    spec = _spec("skill inject")

    argv = build_argv(spec, {"name": SKILL, "target": tmp_path, "force": True})

    assert argv == ["skill", "inject", SKILL, "--target", str(tmp_path), "--force"]


def test_build_argv_omits_false_flags(tmp_path):
    spec = _spec("skill inject")

    argv = build_argv(spec, {"name": SKILL, "target": str(tmp_path), "force": False})

    assert "--force" not in argv
    assert argv == ["skill", "inject", SKILL, "--target", str(tmp_path)]


# ---------------------------------------------------------------------------
# 白名单拦截：写类 confirmed 链
# ---------------------------------------------------------------------------


def test_write_tool_unconfirmed_returns_preview(tmp_path):
    spec = _spec("skill inject")
    assert spec.write is True

    payload = _receipt(
        invoke_tool(spec, {"name": SKILL, "target": tmp_path, CONFIRM_PARAM: False})
    )

    assert payload["status"] == "rejected"
    assert payload["error"]["code"] == "operation_conflict"
    assert "写操作需显式确认" in payload["result"]["preview"]
    assert payload["result"]["requires_confirmation"] is True
    assert payload["result"]["planned_cli"] == [
        "skill",
        "inject",
        SKILL,
        "--target",
        str(tmp_path),
    ]
    assert not (tmp_path / SKILL).exists(), "未确认的写操作不得落盘"


def test_write_tool_confirmed_executes(tmp_path):
    spec = _spec("skill inject")

    payload = _receipt(
        invoke_tool(spec, {"name": SKILL, "target": tmp_path, "confirmed": True})
    )

    assert payload["status"] == "committed"
    assert payload["error"] is None
    assert payload["result"]["files"] >= 1
    assert (tmp_path / SKILL / "SKILL.md").is_file()


def test_write_tool_confirmed_is_not_forwarded_to_cli(tmp_path):
    """confirmed 是桥层的确认闸，绝不能泄漏成 CLI 参数（否则 CLI 会报 usage_error）。"""

    spec = _spec("skill inject")
    argv = build_argv(spec, {"name": SKILL, "target": tmp_path})

    assert CONFIRM_PARAM not in argv
    payload = _receipt(invoke_tool(spec, {"name": SKILL, "target": tmp_path}))
    assert payload["status"] == "rejected"
    assert payload["error"]["code"] == "operation_conflict"


@pytest.mark.parametrize("bogus", ["false", "true", "0", "1", 0, 1, None])
def test_write_tool_confirmed_must_be_bool(tmp_path, bogus):
    """D1 fail-closed：非布尔 confirmed 一律拒绝（``bool("false") is True`` 不得放行）。

    语义取 ``usage_error``（调用组）：这是**调用方参数形状错误**，不是操作冲突；
    它与 ``operation_conflict`` 的区别是：前者「你给的确认值不合法」，后者「你还没确认」。
    """

    spec = _spec("skill inject")

    payload = _receipt(
        invoke_tool(spec, {"name": SKILL, "target": tmp_path, CONFIRM_PARAM: bogus})
    )

    assert payload["status"] == "rejected"
    assert payload["error"]["code"] == "usage_error"
    assert payload["error"]["details"]["parameter"] == CONFIRM_PARAM
    assert payload["error"]["details"]["received_type"] == type(bogus).__name__
    assert not (tmp_path / SKILL).exists(), "确认值不合法时绝不能落盘"


# ---------------------------------------------------------------------------
# 回执透传保真
# ---------------------------------------------------------------------------


def test_read_tool_passes_receipt_through():
    payload = _receipt(invoke_tool(_spec("version"), {}))

    assert payload["status"] == "ok"
    assert payload["command"] == "version"
    assert payload["tool"] == "study-arca-forge"
    assert payload["result"]["protocol_version"] == "1"


def test_receipt_passthrough_is_verbatim(monkeypatch):
    """桥只取 CLI 写出的那行文本，不做重新序列化（字符级恒等）。"""

    fixed = (
        '{"schema":"forge.cli-receipt/1","protocol_version":"1","tool":"study-arca-forge",'
        '"command":"skill verify","status":"rejected","error":{"code":"plan_expired",'
        '"message":"陈旧计划","details":{}},"result":{},"warnings":[],"timing":'
        '{"started_at":"2026-11-29T00:00:00+08:00","duration_ms":1}}'
    )

    def fake_run_cli(argv, *, timeout=mcp_bridge.DEFAULT_TIMEOUT_SECONDS):
        return CliRun(argv=list(argv), returncode=1, stdout="stray log line\n" + fixed + "\n\n", stderr="")

    monkeypatch.setattr(mcp_bridge, "run_cli", fake_run_cli)

    text = invoke_tool(_spec("skill verify"), {"name": SKILL, "target": "C:/nowhere"})

    assert text == fixed, "回执必须原样透传（含键序与空白）"


def test_error_code_passthrough_from_real_cli(tmp_path):
    """CLI 侧业务失败 → MCP 结果里是**同一个** error.code（不翻译、不包装）。"""

    payload = _receipt(invoke_tool(_spec("skill verify"), {"name": SKILL, "target": tmp_path}))

    assert payload["status"] == "invalid"
    assert payload["error"]["code"] == "file_not_found"
    assert payload["command"] == "skill verify"


def test_missing_required_param_is_usage_error(tmp_path):
    payload = _receipt(invoke_tool(_spec("skill inject"), {"target": tmp_path, "confirmed": True}))

    assert payload["status"] == "rejected"
    assert payload["error"]["code"] == "usage_error"
    assert payload["error"]["details"]["parameter"] == "name"
    assert not (tmp_path / SKILL).exists()


def test_subprocess_timeout_is_transport_failure(monkeypatch):
    def boom(argv, *, timeout=mcp_bridge.DEFAULT_TIMEOUT_SECONDS):
        raise subprocess.TimeoutExpired(cmd=list(argv), timeout=timeout)

    monkeypatch.setattr(mcp_bridge, "run_cli", boom)

    payload = _receipt(invoke_tool(_spec("capabilities"), {}))

    assert payload["status"] == "indeterminate"
    assert payload["error"]["code"] == "io_error"
    assert payload["result"]["bridge"] == "transport_failure"


def test_extract_receipt_text_ignores_non_receipt_lines():
    assert extract_receipt_text("hello\n") is None
    assert extract_receipt_text('{"schema":"other/1"}') is None
    assert extract_receipt_text('log\n{"schema":"forge.cli-receipt/1","status":"ok"}\n') == (
        '{"schema":"forge.cli-receipt/1","status":"ok"}'
    )


def test_non_utf8_stdout_is_transport_failure(monkeypatch):
    """回执字节不合法 UTF-8 → 拒绝替换式解码（宁可报传输故障，不透传可疑文本）。"""

    def boom(argv, *, timeout=mcp_bridge.DEFAULT_TIMEOUT_SECONDS):
        raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")

    monkeypatch.setattr(mcp_bridge, "run_cli", boom)

    payload = _receipt(invoke_tool(_spec("capabilities"), {}))

    assert payload["status"] == "indeterminate"
    assert payload["error"]["code"] == "io_error"
    assert payload["error"]["details"]["decode_error"] == "UnicodeDecodeError"


def test_run_cli_decodes_utf8_stdout_strictly():
    run_result = mcp_bridge.run_cli(["version"])

    assert run_result.returncode == 0
    payload = json.loads(run_result.stdout)
    assert payload["schema"] == "forge.cli-receipt/1"
    assert "\\u" not in run_result.stdout, "回执应是真实 UTF-8 文本（非转义 ascii）"


def test_run_cli_detaches_child_stdin(monkeypatch):
    """D4：子 CLI 的 stdin 必须是 DEVNULL，绝不继承 MCP 传输的 stdin（否则会吞协议帧）。"""

    captured: dict[str, object] = {}

    class _Completed:
        returncode = 0
        stdout = b'{"schema":"forge.cli-receipt/1","status":"ok"}\n'
        stderr = b""

    def fake_run(command, **kwargs):
        captured["command"] = command
        captured.update(kwargs)
        return _Completed()

    monkeypatch.setattr(mcp_bridge.subprocess, "run", fake_run)

    run_result = mcp_bridge.run_cli(["version"])

    assert captured["stdin"] is subprocess.DEVNULL
    assert captured["capture_output"] is True
    assert captured["timeout"] == mcp_bridge.DEFAULT_TIMEOUT_SECONDS
    assert run_result.stdout == '{"schema":"forge.cli-receipt/1","status":"ok"}\n'


def test_extract_receipt_text_survives_unicode_line_separators():
    """D6：切分只认 ``\\n``——U+2028 在 JSON 字符串里合法，用 splitlines() 会劈开回执。"""

    text = '{"schema":"forge.cli-receipt/1","status":"ok","result":{"note":"a\u2028b\u2029c"}}'
    stdout = text + "\n"

    assert extract_receipt_text(stdout) == text
    # 对照：splitlines() 会把同一条回执切成 3 段（这正是修掉的行为）
    assert len(stdout.splitlines()) == 3


# ---------------------------------------------------------------------------
# 服务器侧：in-process 客户端（SDK 断言面）
# ---------------------------------------------------------------------------


def test_server_registers_derived_tools_in_process():
    surface = _surface()
    server = build_server()

    async def scenario():
        from mcp import Client

        async with Client(server) as client:
            listing = await client.list_tools()
            result = await client.call_tool("arca__forge__version", {})
            return listing, result

    listing, result = asyncio.run(scenario())

    assert [tool.name for tool in listing.tools] == surface.tool_names()
    by_name = {tool.name: tool for tool in listing.tools}

    for spec in surface.tools:
        listed = by_name[spec.tool_name]
        assert set(listed.input_schema["properties"]) == set(spec.input_schema["properties"])
        assert listed.input_schema.get("required", []) == spec.input_schema.get("required", [])
        assert listed.description == spec.description

    assert by_name["arca__forge__capabilities"].annotations.read_only_hint is True
    assert by_name["arca__forge__skill_inject"].annotations.read_only_hint is False
    assert by_name["arca__forge__skill_inject"].annotations.destructive_hint is True

    payload = _receipt(result.content[0].text)
    assert payload["status"] == "ok"
    assert payload["command"] == "version"


def test_server_write_tool_requires_confirmation_via_client(tmp_path):
    server = build_server()

    async def scenario():
        from mcp import Client

        async with Client(server) as client:
            blocked = await client.call_tool(
                "arca__forge__skill_inject", {"name": SKILL, "target": str(tmp_path)}
            )
            allowed = await client.call_tool(
                "arca__forge__skill_inject",
                {"name": SKILL, "target": str(tmp_path), "confirmed": True},
            )
            return blocked, allowed

    blocked, allowed = asyncio.run(scenario())

    blocked_payload = _receipt(blocked.content[0].text)
    allowed_payload = _receipt(allowed.content[0].text)

    assert blocked_payload["status"] == "rejected"
    assert blocked_payload["error"]["code"] == "operation_conflict"
    assert allowed_payload["status"] == "committed"
    assert (tmp_path / SKILL / "SKILL.md").is_file()


# ---------------------------------------------------------------------------
# 服务器侧：真 stdio 子进程握手
# ---------------------------------------------------------------------------


def test_stdio_transport_handshake_with_subprocess_client():
    """真 stdio：客户端拉起 `python -m arca_forge.cli mcp serve`，走 tools/list + tools/call。"""

    from mcp import Client, StdioServerParameters

    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "arca_forge.cli", "mcp", "serve"],
        cwd=str(ROOT),
        env={"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"},
    )

    async def scenario():
        async with Client(params, read_timeout_seconds=30) as client:
            listing = await client.list_tools()
            result = await client.call_tool("arca__forge__capabilities", {})
            return listing, result

    listing, result = asyncio.run(scenario())

    assert [tool.name for tool in listing.tools] == _surface().tool_names()
    payload = _receipt(result.content[0].text)
    assert payload["status"] == "ok"
    assert payload["result"]["schema"] == "forge.capabilities/1"
    assert SKILL in payload["result"]["skills"]["names"]


# ---------------------------------------------------------------------------
# CLI 豁免：afx mcp serve 的 stdout 不被回执污染
# ---------------------------------------------------------------------------


def test_cli_mcp_serve_exempts_stdout_discipline(capsys):
    """不支持的传输名：stdout 必须**一个字节都不写**（协议通道），诊断只在 stderr。"""

    code = run(["mcp", "serve", "--transport", "http"])

    captured = capsys.readouterr()
    assert code == 3
    assert captured.out == "", "长驻协议命令不得向 stdout 写回执"
    assert "暂不支持的 MCP 传输" in captured.err


def test_cli_mcp_serve_exempts_stdout_on_usage_error(capsys):
    """用法错误同样豁免：``af mcp serve --bogus`` 不得在 stdout 补回执。"""

    code = run(["mcp", "serve", "--bogus"])

    captured = capsys.readouterr()
    assert code == 3
    assert captured.out == ""
    assert "No such option" in captured.err


def test_other_commands_still_emit_usage_receipt(capsys):
    """对照组：非长驻命令的用法错误仍走回执纪律（豁免不外溢）。"""

    code = run(["skill", "verify"])

    captured = capsys.readouterr()
    assert code == 3
    assert json.loads(captured.out.strip())["error"]["code"] == "usage_error"
