"""forge CLI 面（typer）：capabilities / skill inject|verify|list / version。

全部命令经 :mod:`arca_forge.typer_ext` 封装：单行 JSON 回执到 stdout，
诊断到 stderr，退出码走协议映射（用法错误 2 → 3）。

注意：本模块**不使用** ``from __future__ import annotations`` ——
typer 依赖真实注解对象解析参数，字符串化注解会让封装装饰器失去类型信息。
"""

import sys
from pathlib import Path
from typing import Optional, Sequence

import typer

from . import PROTOCOL_VERSION, TOOL_ID, __version__
from .protocol import build_capabilities
from .skills import inject, list_skills, verify
from .typer_ext import receipt_command, run_app

app = typer.Typer(
    add_completion=False,
    no_args_is_help=False,
    help="study-arca-forge：协议握手 + skill 打包/注入/校验。",
)

skill_app = typer.Typer(
    add_completion=False,
    no_args_is_help=False,
    help="skill 打包与注入原语（包内 resources/skills）。",
)
app.add_typer(skill_app, name="skill")

#: CLI 命令面（capabilities 握手返回，单一事实源的机器可读投影）
COMMAND_INDEX = [
    {"name": "capabilities", "summary": "协议握手：工具身份/版本/能力摘要与 skill 清单"},
    {"name": "skill list", "summary": "列举包内 skill（name/files/content_sha256）"},
    {"name": "skill inject", "summary": "把包内 skill 注入目标目录（默认拒绝覆盖，--force 覆盖）"},
    {"name": "skill verify", "summary": "重算目标目录 content_sha256 并与注入元数据比对"},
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
def skill_list() -> tuple[str, dict]:
    """列举包内 skill 清单。"""

    items = list_skills()
    return "ok", {"count": len(items), "skills": items}


@skill_app.command("inject")
@receipt_command("skill inject")
def skill_inject(
    name: str = typer.Argument(..., help="skill 名（包内 resources/skills/<name>）"),
    target: Path = typer.Option(..., "--target", "-t", help="注入目标根目录"),
    force: bool = typer.Option(False, "--force", help="目标已存在时覆盖（默认拒绝）"),
):
    """把包内 skill 注入 ``<target>/<name>/`` 并写注入元数据。"""

    # 返回 SkillResult（status/result/error），封装层直接组装回执
    return inject(name, target, force=force)


@skill_app.command("verify")
@receipt_command("skill verify")
def skill_verify(
    name: str = typer.Argument(..., help="skill 名"),
    target: Path = typer.Option(..., "--target", "-t", help="注入目标根目录"),
):
    """重算目标目录 content_sha256 并与注入元数据比对。"""

    return verify(name, target)


def build_app() -> typer.Typer:
    """返回已装配的 typer 应用（供测试与 MCP 派生复用）。"""

    return app


def run(argv: Optional[Sequence[str]] = None) -> int:
    """执行 CLI 并返回协议退出码（不直接退进程，便于测试）。"""

    return run_app(app, argv, prog_name="af")


def main(argv: Optional[Sequence[str]] = None) -> None:
    """console_scripts 入口（af / arca-forge）。"""

    raise SystemExit(run(argv))


if __name__ == "__main__":  # pragma: no cover
    main(sys.argv[1:])
