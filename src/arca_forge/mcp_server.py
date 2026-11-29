"""MCP 服务器装配（官方 mcp SDK；stdio 传输先行，01 §2.1 功能 5）。

装配方式只有一个方向：**读 typer 命令面**（:func:`arca_forge.mcp_bridge.derive_surface`），
把每个白名单命令注册成一个 MCP 工具。本模块不定义任何工具语义——
工具参数来自 typer 参数注解，工具描述来自命令 docstring，执行走 CLI 子进程并原样透传回执。

SDK 版本说明（实测，2026-11-29）：官方 ``mcp`` 2.x 把 ``FastMCP`` 更名为 ``MCPServer``
（``mcp.server.fastmcp`` 在 2.x 里只剩一条指路异常）。本模块按 2.x 的真实 API 装配：
``from mcp.server.mcpserver import MCPServer``；参数 schema 由 SDK 内部用 Pydantic 从
函数签名派生（``mcp.server.mcpserver.utilities.func_metadata``），我们只负责给出签名。
"""

from __future__ import annotations

import inspect
from typing import Any, Callable, Optional

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from . import PROTOCOL_VERSION, TOOL_ID, __version__
from .mcp_bridge import (
    DEFAULT_TIMEOUT_SECONDS,
    TOOL_PREFIX,
    ToolSpec,
    derive_surface,
    invoke_tool,
)

#: MCP 服务器名（宿主侧展示用）
SERVER_NAME = TOOL_ID

#: 传输名白名单（stdio 先行；Streamable HTTP 属后续批次，且须 loopback+token）
SUPPORTED_TRANSPORTS = ("stdio",)

INSTRUCTIONS = (
    "study-arca-forge 能力面。工具一律调用 CLI 并原样返回 forge.cli-receipt/1 回执 JSON："
    "先读 status（读路径 ok/unavailable/invalid，写路径 committed/rejected/indeterminate/partial）"
    "与 error.code，不要依赖失败时的 result 字段。"
    "写类工具（名字含 skill_inject）默认 confirmed=false，只返回预演回执；"
    "确认计划后再以 confirmed=true 重试；预演细节可用 skill_list / capabilities 查询。"
    "路径参数（如 target）必须传**绝对路径**：相对路径会相对服务器进程的工作目录解析，"
    "而宿主的「当前目录」与服务器进程 cwd 不是同一个概念。"
    f"协议版本 {PROTOCOL_VERSION}；工具命名 {TOOL_PREFIX}<command>。"
)


def _tool_annotations(spec: ToolSpec) -> ToolAnnotations:
    """把白名单标记映射为 MCP 工具注解（宿主据此提示只读/破坏性）。"""

    return ToolAnnotations(
        read_only_hint=not spec.write,
        destructive_hint=spec.write,
        open_world_hint=False,
    )


def _make_tool_callable(
    spec: ToolSpec, *, timeout: float = DEFAULT_TIMEOUT_SECONDS
) -> Callable[..., str]:
    """构造工具的调用函数。

    SDK 用 ``inspect.signature`` 读参数并生成 Pydantic 模型 / JSON Schema，
    因此这里**显式挂上 ``__signature__``**：函数体保持 ``**kwargs`` 转发，
    签名完全来自 typer 派生结果（单一事实源），不手写参数列表。
    """

    def tool_call(**kwargs: Any) -> str:
        return invoke_tool(spec, kwargs, timeout=timeout)

    parameters = []
    for param in spec.tool_params:
        parameters.append(
            inspect.Parameter(
                param.name,
                inspect.Parameter.KEYWORD_ONLY,
                default=inspect.Parameter.empty if param.required else param.default,
                annotation=param.annotation,
            )
        )
    tool_call.__signature__ = inspect.Signature(  # type: ignore[attr-defined]
        parameters, return_annotation=str
    )
    tool_call.__name__ = spec.tool_name
    tool_call.__qualname__ = spec.tool_name
    tool_call.__doc__ = spec.description
    return tool_call


def build_server(app: Optional[Any] = None, *, timeout: float = DEFAULT_TIMEOUT_SECONDS) -> MCPServer:
    """装配 MCP 服务器：工具集合 100% 来自 typer 命令面派生。"""

    if app is None:
        # 延迟导入：本模块才有 mcp 依赖，cli 模块不该在 import 期把 SDK 拉进来。
        from .cli import app as cli_app

        app = cli_app

    server = MCPServer(
        name=SERVER_NAME,
        version=__version__,
        instructions=INSTRUCTIONS,
    )
    for spec in derive_surface(app).tools:
        server.add_tool(
            _make_tool_callable(spec, timeout=timeout),
            name=spec.tool_name,
            description=spec.description,
            annotations=_tool_annotations(spec),
            structured_output=False,
        )
    return server


def serve_stdio(*, transport: str = "stdio", app: Optional[Any] = None) -> None:
    """以指定传输启动服务器（长驻进程；stdio 下 stdout 归协议独占）。

    传输名不受支持时抛 ``ForgeError``（``capability_unsupported``，退出码 3），
    由 ``af mcp serve`` 的 stdio 豁免装饰器落到 stderr。
    """

    from .protocol import ErrorCode, ForgeError

    if transport not in SUPPORTED_TRANSPORTS:
        raise ForgeError(
            ErrorCode.capability_unsupported,
            f"暂不支持的 MCP 传输：{transport}（本批仅 {', '.join(SUPPORTED_TRANSPORTS)}）",
            {"transport": transport, "supported": list(SUPPORTED_TRANSPORTS)},
        )
    build_server(app).run("stdio")
