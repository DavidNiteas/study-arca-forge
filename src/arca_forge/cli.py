"""forge CLI 面（typer）：capabilities / skill inject|verify|list / mcp serve / version。

全部命令经 :mod:`arca_forge.typer_ext` 封装：单行 JSON 回执到 stdout，
诊断到 stderr，退出码走协议映射（用法错误 2 → 3）。
**唯一例外**：``mcp serve`` 是长驻协议进程，stdout 归 MCP 传输独占，
故它走 :func:`arca_forge.typer_ext.stdio_command`（不回执、只写 stderr）。

注意：本模块**不使用** ``from __future__ import annotations`` ——
typer 依赖真实注解对象解析参数，字符串化注解会让封装装饰器失去类型信息
（MCP 派生同样读这些注解对象，字符串化会让 ``type_descriptor.annotation`` 退化）。
"""

import sys
from pathlib import Path
from typing import Optional, Sequence

import typer

from . import PROTOCOL_VERSION, TOOL_ID, __version__
from .protocol import build_capabilities
from .skills import inject, list_skills, verify
from .typer_ext import receipt_command, run_app, stdio_command

app = typer.Typer(
    add_completion=False,
    no_args_is_help=False,
    help="study-arca-forge：协议握手 + skill 打包/注入/校验 + MCP 桥。",
)

skill_app = typer.Typer(
    add_completion=False,
    no_args_is_help=False,
    help="skill 打包与注入原语（包内 resources/skills）。",
)
app.add_typer(skill_app, name="skill")

mcp_app = typer.Typer(
    add_completion=False,
    no_args_is_help=False,
    help="MCP 桥：自本命令面派生工具，stdio 传输先行。",
)
app.add_typer(mcp_app, name="mcp")

#: CLI 命令面（capabilities 握手返回，单一事实源的机器可读投影）
COMMAND_INDEX = [
    {"name": "capabilities", "summary": "协议握手：工具身份/版本/能力摘要与 skill 清单"},
    {"name": "skill list", "summary": "列举包内 skill（--from 指定源包；缺省 forge 自己）"},
    {"name": "skill inject", "summary": "把包内 skill 注入目标目录（--from 指定源包；默认拒绝覆盖，--force 覆盖）"},
    {"name": "skill verify", "summary": "重算目标目录 content_sha256 并与注入元数据比对（--from 指定参照包）"},
    {"name": "mcp serve", "summary": "以 MCP stdio 传输启动桥服务器（长驻；stdout 归协议独占）"},
    {"name": "version", "summary": "工具与协议版本"},
]


def _capabilities_payload() -> dict:
    skills = list_skills()
    return build_capabilities(
        TOOL_ID,
        __version__,
        PROTOCOL_VERSION,
        {
            "skills": {
                "count": len(skills),
                "names": [item["name"] for item in skills],
                "items": skills,
            },
            "commands": COMMAND_INDEX,
        },
    )


@app.command("capabilities")
@receipt_command("capabilities")
def capabilities() -> tuple[str, dict]:
    """握手：返回工具身份、协议版本、状态/错误码词表与 skill 清单摘要。"""

    return "ok", _capabilities_payload()


@app.command("version")
@receipt_command("version")
def version() -> tuple[str, dict]:
    """返回工具版本与协议版本。"""

    return "ok", {
        "tool": TOOL_ID,
        "version": __version__,
        "protocol_version": PROTOCOL_VERSION,
    }


@skill_app.command("list")
@receipt_command("skill list")
def skill_list(
    from_package: Optional[str] = typer.Option(
        None,
        "--from",
        help="源包名（读该包 resources/skills/；缺省 = forge 自己）",
    ),
) -> tuple[str, dict]:
    """列举包内 skill 清单（`--from <package>` 读别的包）。"""

    items = list_skills(from_package)
    return "ok", {"count": len(items), "package": from_package or "arca_forge", "skills": items}


@skill_app.command("inject")
@receipt_command("skill inject")
def skill_inject(
    name: str = typer.Argument(..., help="skill 名（包内 resources/skills/<name>）"),
    target: Path = typer.Option(..., "--target", "-t", help="注入目标根目录"),
    force: bool = typer.Option(False, "--force", help="目标已存在时覆盖（默认拒绝）"),
    from_package: Optional[str] = typer.Option(
        None,
        "--from",
        help="源包名（读该包 resources/skills/；缺省 = forge 自己，向后兼容）",
    ),
):
    """把包内 skill 注入 ``<target>/<name>/`` 并写注入元数据。

    `--from study_arca` 从业务包读源（P3.3 W2：业务 skill 经 forge 原语交付，
    forge 不复制业务内容）。
    """

    # 返回 SkillResult（status/result/error），封装层直接组装回执
    return inject(name, target, force=force, package=from_package)


@skill_app.command("verify")
@receipt_command("skill verify")
def skill_verify(
    name: str = typer.Argument(..., help="skill 名"),
    target: Path = typer.Option(..., "--target", "-t", help="注入目标根目录"),
    from_package: Optional[str] = typer.Option(
        None,
        "--from",
        help="参照的源包名（读该包 resources/skills/；缺省 = forge 自己）",
    ),
):
    """重算目标目录 content_sha256 并与注入元数据比对。"""

    return verify(name, target, package=from_package)


@mcp_app.command("serve")
@stdio_command("mcp serve")
def mcp_serve(
    transport: str = typer.Option(
        "stdio", "--transport", help="MCP 传输（本批仅 stdio）"
    ),
):
    """以 MCP stdio 传输启动桥服务器（长驻进程；stdout 归协议独占，不产出 CLI 回执）。"""

    # 延迟导入：mcp SDK 较重，普通 CLI 命令不该付这份 import 成本。
    from .mcp_server import serve_stdio

    serve_stdio(transport=transport)


def build_app() -> typer.Typer:
    """返回已装配的 typer 应用（供测试与 MCP 派生复用）。"""

    return app


def run(argv: Optional[Sequence[str]] = None) -> int:
    """执行 CLI 并返回协议退出码（不直接退进程，便于测试）。"""

    # forge 自身工具身份 = TOOL_ID；显式传 None 走回落语义（行为不变）
    return run_app(app, argv, prog_name="af", tool_id=None)


def main(argv: Optional[Sequence[str]] = None) -> None:
    """console_scripts 入口（af / arca-forge）。"""

    raise SystemExit(run(argv))


if __name__ == "__main__":  # pragma: no cover
    main(sys.argv[1:])
