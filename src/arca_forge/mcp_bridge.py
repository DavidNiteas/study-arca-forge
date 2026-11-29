"""MCP 桥：**纯派生**自 typer 命令面（01 §2.1 功能 5、§2.6 MCP 面细节）。

架构铁律（不可违背）：

1. **单一事实源**：工具定义只能从 ``cli.py`` 的 typer app 派生——
   派生链 typer/click 参数 → Pydantic 模型 → JSON Schema。本模块**绝不手写**第二份工具定义。
2. **纯派生桥**：工具调用 = 子进程执行 ``python -m arca_forge.cli <command …>``，
   把 CLI 写出的 ``forge.cli-receipt/1`` 一行 JSON **原样透传**为工具结果文本。
   桥内零业务逻辑：不解释 result、不改写 status、不重算哈希。
3. **白名单制**：只有 :data:`COMMAND_POLICY` 里登记且未标 ``irreversible`` 的命令才成为工具；
   写类工具额外带 ``confirmed: bool = False``，``confirmed=false`` 时**不执行**，
   直接回 ``rejected`` + ``operation_conflict`` 回执，``result`` 里给出预演说明。
   ``confirmed`` 是 **fail-closed** 闸：只认真正的 ``bool``，字符串 ``"false"``/``"0"``
   一律拒绝（否则 ``bool("false") is True`` 一个字符串就能放行写操作）。
   注：MCP 传输层的 Pydantic 校验会先把 JSON 的 ``true``/``false``（以及少数可强转的
   ``"true"``/``"0"`` 之类）归一成 ``bool`` 再进来，此时放行是调用方显式意图；
   本闸守的是**直接调用**（脚本/测试/未来 HTTP 承载）与不可强转值这两条路径。
4. **命名**：``arca__forge__<command_underscore>``（宿主内防撞命名空间，见 §2.6）。
5. **路径语义**：CLI 的 ``--target`` 等路径参数按 **绝对路径** 传给子进程——相对路径会相对
   *服务器进程的 cwd* 解析，而宿主对 MCP 服务器的启动目录没有任何约定，宿主与用户
   看到的「当前目录」不是同一个。工具描述里对此有明示。

回执来源与例外（诚实口径）：

* **主路径**：CLI 子进程写出的 ``forge.cli-receipt/1`` 行，逐字符原样返回。
* **例外一**：``confirmed=false`` 的预演回执（本桥按 L3 纪律自造，走 ``execute_command``）。
* **例外二**：子进程没跑到协议层（超时 / 启动失败 / stdout 非 UTF-8 / 无回执行）时，
  本桥自造 ``indeterminate`` + ``io_error`` 回执，``result.bridge="transport_failure"``。
* **例外三**：参数无法翻译成 argv（缺必需参数、位置参数空洞、``confirmed`` 非 bool）时，
  自造 ``rejected`` + ``usage_error`` 回执——这些是**桥的参数面**错误，CLI 根本没被调用，
  没有 CLI 回执可透传；details 里一定带 ``parameter``，且 ``result`` 里**不含业务字段**。
* 除上述三例外，桥不改写任何字段：不改 status、不重算哈希、不解释 result。

本模块**不 import ``mcp``**：派生与调用是纯 SDK 无关逻辑，服务器装配在 :mod:`arca_forge.mcp_server`。
"""

from __future__ import annotations

import inspect
import json
import subprocess
import sys
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Iterable, Mapping, Sequence

import typer

# typer 0.29 起自带 vendored click（`typer._click`）；命令树遍历必须与 typer_ext
# 的退出码映射用同一套结构，故同样优先取 vendored 版本。
try:  # pragma: no cover - 现代 typer 走这一支
    from typer import _click as click
except ImportError:  # pragma: no cover - 旧版 typer 依赖外部 click
    import click  # type: ignore[no-redef]

from .protocol import (
    RECEIPT_SCHEMA,
    ErrorCode,
    ForgeError,
    Receipt,
    Timing,
    error_payload,
    iso_now,
)
from .typer_ext import execute_command

#: 工具名前缀（01 §2.6：``arca__<member>__<command>``）
TOOL_PREFIX = "arca__forge__"

#: 写类工具的确认参数名
CONFIRM_PARAM = "confirmed"

#: CLI 子进程调用的默认超时（秒）；长命令在批尾按需放长，默认防止桥内挂死
DEFAULT_TIMEOUT_SECONDS = 30.0

#: CLI 入口（子进程调用形态：``sys.executable -m arca_forge.cli``）
CLI_MODULE = "arca_forge.cli"


# ---------------------------------------------------------------------------
# 白名单：命令标记表
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CommandPolicy:
    """命令标记表条目。

    * ``write`` —— 写类动作：MCP 工具必须带 ``confirmed`` 参数，未确认即拒绝。
    * ``irreversible`` —— 不可逆 / 需人工确认 / 非能力面（长驻服务进程）：
      **不注册**为 MCP 工具（白名单排除，01 §2.6）。
    * ``reason`` —— 排除理由，只用于诊断输出（``Surface.excluded``）。
    """

    write: bool = False
    irreversible: bool = False
    reason: str = ""


#: 白名单：命令路径（typer 命令树中空格分隔的路径）→ 标记。
#: **默认拒绝**：未登记的命令一律不注册，理由见 ``Surface.excluded``。
COMMAND_POLICY: dict[str, CommandPolicy] = {
    "capabilities": CommandPolicy(reason="只读直通"),
    "version": CommandPolicy(reason="只读直通"),
    "skill list": CommandPolicy(reason="只读直通"),
    "skill verify": CommandPolicy(reason="只读直通"),
    "skill inject": CommandPolicy(write=True, reason="写类：需 confirmed 显式确认"),
    "mcp serve": CommandPolicy(
        irreversible=True,
        reason="长驻 stdio 服务进程，非能力面；且 stdout 被协议独占",
    ),
}


# ---------------------------------------------------------------------------
# 参数与工具规格
# ---------------------------------------------------------------------------


def _unwrap_optional(annotation: Any) -> Any:
    """``Optional[X]`` / ``X | None`` → ``X``；其余原样返回。"""

    origin = getattr(annotation, "__origin__", None)
    args = getattr(annotation, "__args__", ())
    if origin is None and type(annotation).__name__ == "UnionType":  # X | None
        args = annotation.__args__
        origin = "union"
    if str(origin) in {"typing.Union", "types.UnionType", "union"} and args:
        rest = [arg for arg in args if arg is not type(None)]
        if len(rest) == 1:
            return rest[0]
    return annotation


def json_kind_of(annotation: Any) -> tuple[str, dict[str, Any]]:
    """Python 注解 → (JSON Schema 类型名, 附加约束)。

    只覆盖 typer/click 命令面实际会出现的类型；未知类型退化为 ``string``
    （与原 CLI 的参数文本语义一致：MCP 侧传入的最终都是命令行文本）。
    """

    annotation = _unwrap_optional(annotation)
    if isinstance(annotation, type) and issubclass(annotation, Enum):
        return "string", {"enum": [member.value for member in annotation]}
    origin = getattr(annotation, "__origin__", None)
    if origin in (list, tuple, set, frozenset):
        args = getattr(annotation, "__args__", ())
        inner = json_kind_of(args[0])[0] if args else "string"
        return "array", {"items": {"type": inner}}
    if annotation is bool:  # bool 必须排在 int 之前（bool 是 int 子类）
        return "boolean", {}
    if annotation is int:
        return "integer", {}
    if annotation is float:
        return "number", {}
    return "string", {}


@dataclass(frozen=True)
class ToolParam:
    """从 typer 参数派生的单个工具参数。"""

    name: str
    kind: str  # "argument" | "option"
    annotation: Any
    required: bool
    default: Any
    help: str
    flags: tuple[str, ...] = ()
    multiple: bool = False
    is_flag: bool = False

    @property
    def json_schema(self) -> dict[str, Any]:
        """单参数的 JSON Schema 片段（不含 title/description）。"""

        kind, extra = json_kind_of(self.annotation)
        schema: dict[str, Any] = {"type": kind}
        schema.update(extra)
        return schema


@dataclass(frozen=True)
class ToolSpec:
    """一个 MCP 工具的完整派生结果（名称/描述/参数/白名单标记/调用方式）。"""

    command_path: tuple[str, ...]
    description: str
    params: tuple[ToolParam, ...]
    policy: CommandPolicy

    @property
    def command_name(self) -> str:
        """回执里的 ``command`` 字段口径（与 CLI 一致：空格分隔路径）。"""

        return " ".join(self.command_path)

    @property
    def tool_name(self) -> str:
        return tool_name_for(self.command_path)

    @property
    def write(self) -> bool:
        return self.policy.write

    @property
    def tool_params(self) -> tuple[ToolParam, ...]:
        """实际暴露的参数：写类工具追加 ``confirmed``。"""

        if not self.write:
            return self.params
        return (*self.params, _confirm_param())

    @property
    def input_schema(self) -> dict[str, Any]:
        """派生侧 JSON Schema（用于自检与文档；服务器侧由 pydantic 生成）。"""

        properties: dict[str, Any] = {}
        required: list[str] = []
        for param in self.tool_params:
            entry = param.json_schema
            if param.help:
                entry["description"] = param.help
            properties[param.name] = entry
            if param.required:
                required.append(param.name)
        schema: dict[str, Any] = {"type": "object", "properties": properties}
        if required:
            schema["required"] = required
        return schema


def _confirm_param() -> ToolParam:
    return ToolParam(
        name=CONFIRM_PARAM,
        kind="confirm",
        annotation=bool,
        required=False,
        default=False,
        help="写操作显式确认；false 时只返回预演回执（status=rejected / operation_conflict）",
    )


@dataclass(frozen=True)
class Surface:
    """命令面的派生结果：可注册工具 + 被排除命令（含理由）。"""

    tools: tuple[ToolSpec, ...] = ()
    excluded: tuple[dict[str, str], ...] = ()

    def tool_names(self) -> list[str]:
        return [spec.tool_name for spec in self.tools]

    def by_name(self) -> dict[str, ToolSpec]:
        return {spec.tool_name: spec for spec in self.tools}


@dataclass
class _WalkState:
    tools: list[ToolSpec] = field(default_factory=list)
    excluded: list[dict[str, str]] = field(default_factory=list)


def tool_name_for(command_path: Sequence[str]) -> str:
    """``("skill", "inject")`` → ``"arca__forge__skill_inject"``。"""

    parts = [segment.replace("-", "_") for segment in command_path]
    return TOOL_PREFIX + "_".join(parts)


# ---------------------------------------------------------------------------
# 从 typer 命令树派生
# ---------------------------------------------------------------------------


def _describe(command: click.Command) -> str:
    text = (command.help or "").strip()
    if not text:
        text = (inspect.getdoc(command.callback) or "").strip() if command.callback else ""
    return " ".join(text.split())


def _derive_param(param: Any) -> ToolParam:
    descriptor = getattr(param, "type_descriptor", None)
    annotation = getattr(descriptor, "annotation", None) if descriptor else None
    if annotation is None or annotation is inspect.Parameter.empty:
        # typer 未给出注解时，命令面按文本传递（与 click 的 str 行为一致）
        annotation = str
    opts = tuple(getattr(param, "opts", ()) or ())
    return ToolParam(
        name=str(param.name),
        kind=str(getattr(param, "param_type_name", "option")),
        annotation=annotation,
        required=bool(param.required),
        default=param.default,
        help=(param.help or "").strip(),
        flags=opts,
        multiple=bool(getattr(param, "multiple", False)),
        is_flag=bool(getattr(param, "is_flag", False)),
    )


def derive_surface(
    app: typer.Typer,
    *,
    policy: Mapping[str, CommandPolicy] | None = None,
) -> Surface:
    """遍历 typer 命令树，产出白名单内的工具规格与被排除清单。

    ``policy`` 默认取全局 :data:`COMMAND_POLICY`（描述 ``cli.py`` 的命令面）；
    只有测试会用自定义表——白名单与命令面必须**成对**出现，否则下面第二条自检会报错。

    两处**派生自检**（都抛 ``ForgeError``，绝不静默返回空表面）：

    * 根不是命令组（单命令 ``TyperCommand``）→ ``capability_unsupported``：
      本桥的工具面按「命令组 → 多工具」建模，单命令根会让派生结果为空而无人察觉。
    * 白名单里有命令路径没在命令树里出现（拼错的策略键）→ ``capability_unsupported``：
      策略表与命令面不一致属于配置错误，静默丢弃等于悄悄少注册工具。
    """

    table: Mapping[str, CommandPolicy] = COMMAND_POLICY if policy is None else policy
    root = typer.main.get_command(app)
    if getattr(root, "commands", None) is None:
        raise ForgeError(
            ErrorCode.capability_unsupported,
            "MCP 派生要求命令面根为命令组（多命令），实际是单命令应用",
            {"root_command": getattr(root, "name", None)},
        )

    state = _WalkState()

    def walk(group: click.Command, path: tuple[str, ...]) -> None:
        for name, command in (getattr(group, "commands", {}) or {}).items():
            current = (*path, name)
            if getattr(command, "hidden", False):
                state.excluded.append(
                    {"command": " ".join(current), "reason": "hidden 命令，不进 MCP 面"}
                )
                continue
            if getattr(command, "commands", None) is not None:
                # 命令组判定走**鸭子类型**：typer 0.29 的 vendored click 只在
                # `typer._click.core` 里定义 Group，包级 `_click` 只导出 Command；
                # 依赖内部类名会随 typer 升级漂移，而「有 commands 字典即组」是 click 的稳定形状。
                walk(command, current)
                continue
            command_name = " ".join(current)
            policy_entry = table.get(command_name)
            if policy_entry is None:
                state.excluded.append(
                    {"command": command_name, "reason": "白名单未登记（默认拒绝）"}
                )
                continue
            if policy_entry.irreversible:
                state.excluded.append(
                    {
                        "command": command_name,
                        "reason": policy_entry.reason or "不可逆/需人工确认，不进 MCP 面",
                    }
                )
                continue
            state.tools.append(
                ToolSpec(
                    command_path=current,
                    description=_describe(command),
                    params=tuple(_derive_param(param) for param in command.params),
                    policy=policy_entry,
                )
            )

    walk(root, ())

    covered = {spec.command_name for spec in state.tools} | {
        item["command"] for item in state.excluded
    }
    orphans = sorted(set(table) - covered)
    if orphans:
        raise ForgeError(
            ErrorCode.capability_unsupported,
            f"白名单登记的命令不在命令面内（疑似拼写错误）：{', '.join(orphans)}",
            {"orphans": orphans, "commands": sorted(covered)},
        )

    state.tools.sort(key=lambda spec: spec.command_path)
    state.excluded.sort(key=lambda item: item["command"])
    return Surface(tools=tuple(state.tools), excluded=tuple(state.excluded))


# ---------------------------------------------------------------------------
# 参数 → 命令行
# ---------------------------------------------------------------------------


def _stringify(value: Any) -> str:
    if isinstance(value, Enum):
        return str(value.value)
    return str(value)


def build_argv(spec: ToolSpec, arguments: Mapping[str, Any]) -> list[str]:
    """把工具参数翻译成 CLI(argv) 片段（不含解释器前缀）。"""

    positionals = [param for param in spec.params if param.kind == "argument"]
    last_provided = -1
    for index, param in enumerate(positionals):
        if arguments.get(param.name) is not None:
            last_provided = index

    argv: list[str] = list(spec.command_path)
    for param in positionals[: last_provided + 1]:
        value = arguments.get(param.name)
        if value is None:
            # 位置参数出现「空洞」：MCP 参数面无法表达跳过中间位置参数，
            # 与其静默错位（把 target 喂给 name 这类），不如显式报用法错误。
            raise ForgeError(
                ErrorCode.usage_error,
                f"位置参数 {param.name} 缺失且其后仍有值：MCP 参数面无法表达位置空洞",
                {"command": spec.command_name, "parameter": param.name},
            )
        argv.append(_stringify(value))

    for param in spec.params:
        if param.kind != "option":
            continue
        if param.name not in arguments:
            continue
        value = arguments[param.name]
        if value is None:
            continue
        flag = param.flags[0] if param.flags else f"--{param.name.replace('_', '-')}"
        if param.is_flag:
            if bool(value):
                argv.append(flag)
            continue
        if isinstance(value, (list, tuple)):
            for item in value:
                argv.extend([flag, _stringify(item)])
            continue
        argv.extend([flag, _stringify(value)])

    for param in spec.params:
        if param.required and arguments.get(param.name) is None:
            raise ForgeError(
                ErrorCode.usage_error,
                f"缺少必需参数：{param.name}",
                {"command": spec.command_name, "parameter": param.name},
            )

    return argv


# ---------------------------------------------------------------------------
# 子进程执行与回执透传
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CliRun:
    """一次 CLI 子进程调用的原始结果。"""

    argv: list[str]
    returncode: int
    stdout: str
    stderr: str


def cli_command(argv: Sequence[str]) -> list[str]:
    """``[sys.executable, "-m", "arca_forge.cli", *argv]``。

    用 ``-m`` 而非 console script：可编辑安装下 ``Scripts/af.exe`` 路径不稳，
    而解释器 + 模块入口在 venv/pipx 两种宿主里都成立。
    """

    return [sys.executable, "-m", CLI_MODULE, *argv]


def run_cli(argv: Sequence[str], *, timeout: float = DEFAULT_TIMEOUT_SECONDS) -> CliRun:
    """执行 CLI 子进程（stdout/stderr 分离捕获）。

    **stdin 一律 ``DEVNULL``**（经理裁定 D4）：stdio 传输下本进程的 stdin 是 MCP 帧通道，
    子 CLI 若继承它就会把协议帧当自己的输入读走（一次 read 就能静默吞掉宿主请求）。

    **stdout 严格按 UTF-8 解码**：回执要「原样透传」，替换式解码等于篡改内容，
    因此非 UTF-8 字节直接抛 :class:`UnicodeDecodeError`（由调用方收敛为传输故障）。
    stderr 只作诊断，宽容解码（``replace``）。

    超时/启动失败抛 :class:`subprocess.TimeoutExpired` / :class:`OSError`，由调用方收敛。
    """

    command = cli_command(argv)
    completed = subprocess.run(
        command,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=timeout,
        check=False,
    )
    stdout = (completed.stdout or b"").decode("utf-8")
    stderr = (completed.stderr or b"").decode("utf-8", "replace")
    return CliRun(
        argv=list(argv),
        returncode=int(completed.returncode),
        stdout=stdout,
        stderr=stderr,
    )


def extract_receipt_text(stdout: str) -> str | None:
    """从 stdout 里取回回执文本（**原样字符**，不重新序列化）。

    CLI 契约是「恰好一行 JSON + ``\\n``」；切分只用 ``split("\\n")``（经理裁定 D6）：
    ``str.splitlines()`` 还会在 U+2028/U+2029 等字符处切断，而这些字符**可以合法**出现在
    JSON 字符串内部——用它切分会把一条完整回执劈成两半。这里仍从后往前找，
    容忍上游意外多打的日志行，只认 schema 为 ``forge.cli-receipt/1`` 的对象。
    """

    for line in reversed(stdout.split("\n")):
        text = line.strip()
        if not text:
            continue
        try:
            payload = json.loads(text)
        except ValueError:
            continue
        if isinstance(payload, dict) and payload.get("schema") == RECEIPT_SCHEMA:
            return text
    return None


def _transport_receipt(
    spec: ToolSpec, message: str, details: Mapping[str, Any], argv: Sequence[str] = ()
) -> str:
    """桥内传输故障回执（**不是**业务结果）。

    L3 契约要求「失败也必须有回执」；CLI 没吐出回执说明子进程没跑到协议层
    （超时/崩溃/启动失败），此处据实登记为 ``indeterminate`` + ``io_error``，
    并在 details 注明这是桥侧传输事实，不可当作业务判定。
    """

    receipt = Receipt(
        command=spec.command_name,
        status="indeterminate",
        result={
            "bridge": "transport_failure",
            "planned_cli": list(spec.command_path),
            "argv": list(argv),
        },
        error=error_payload(ErrorCode.io_error, message, dict(details)),
        timing=Timing(started_at=iso_now(), duration_ms=0),
    )
    return receipt.to_json()


def _argument_receipt(spec: ToolSpec, message: str, details: Mapping[str, Any]) -> str:
    """桥参数面错误回执（例外三）：CLI **未被调用**，因此没有 CLI 回执可透传。

    只出现于「参数无法翻译成 argv」这一类（缺必需参数 / 位置参数空洞 / ``confirmed``
    非布尔），details 必带 ``parameter``；``result`` 里不含任何业务字段。
    """

    def _fail() -> tuple[str, dict[str, Any]]:
        raise ForgeError(
            ErrorCode.usage_error,
            message,
            {"command": spec.command_name, **dict(details)},
        )

    receipt, _ = execute_command(spec.command_name, _fail)
    return receipt.to_json()


def _confirmation_receipt(spec: ToolSpec, argv: Sequence[str]) -> str:
    """写类工具的预演回执（``confirmed=false``）：不执行，只给计划。"""

    preview = (
        f"写操作需显式确认：{spec.command_name} 未执行。"
        f"请复核计划后以 {CONFIRM_PARAM}=true 重试。"
    )

    def _refuse() -> tuple[str, dict[str, Any]]:
        raise ForgeError(
            ErrorCode.operation_conflict,
            preview,
            {
                "command": spec.command_name,
                "planned_cli": list(argv),
                "requires_confirmation": True,
            },
            status="rejected",
            result={
                "preview": preview,
                "requires_confirmation": True,
                "write": True,
                "planned_cli": list(argv),
            },
        )

    receipt, _ = execute_command(spec.command_name, _refuse)
    return receipt.to_json()


def invoke_tool(
    spec: ToolSpec,
    arguments: Mapping[str, Any] | None = None,
    *,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> str:
    """执行工具并返回**工具结果文本**（CLI 回执原文）。

    * 写类工具 ``confirmed=False`` → 预演回执（rejected / operation_conflict）
    * ``confirmed`` 不是布尔（如 ``"false"`` / ``0``）→ rejected / usage_error（fail-closed，不执行）
    * 参数无法翻译成 argv → rejected / usage_error
    * 子进程超时/启动失败/非 UTF-8 → indeterminate / io_error（桥侧传输事实）
    * 其余 → CLI 的 ``forge.cli-receipt/1`` 原文
    """

    raw = dict(arguments or {})
    flag = raw.pop(CONFIRM_PARAM, False)

    # fail-closed（经理裁定 D1）：只认真正的 bool。绝不 bool() 强转——
    # bool("false") is True，一个字符串就能把写操作放行。
    if not isinstance(flag, bool):
        return _argument_receipt(
            spec,
            f"{CONFIRM_PARAM} 必须是布尔值，收到 {type(flag).__name__}：{flag!r}",
            {"parameter": CONFIRM_PARAM, "received_type": type(flag).__name__},
        )
    confirmed = flag is True

    try:
        argv = build_argv(spec, raw)
    except ForgeError as exc:
        def _fail() -> tuple[str, dict[str, Any]]:
            raise exc

        receipt, _ = execute_command(spec.command_name, _fail)
        return receipt.to_json()

    if spec.write and not confirmed:
        return _confirmation_receipt(spec, argv)

    try:
        run = run_cli(argv, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        return _transport_receipt(
            spec,
            f"CLI 子进程超时（>{timeout:g}s）：{spec.command_name}",
            {
                "argv": list(argv),
                "timeout_seconds": timeout,
                "os_error": type(exc).__name__,
            },
            argv,
        )
    except UnicodeDecodeError as exc:
        # 不做替换式解码：宁可报传输故障，也不把「可能被篡改的回执」当结果透传
        return _transport_receipt(
            spec,
            "CLI 回执字节不是合法 UTF-8（桥拒绝替换式解码）",
            {"argv": list(argv), "decode_error": type(exc).__name__},
            argv,
        )
    except OSError as exc:
        return _transport_receipt(
            spec,
            f"CLI 子进程启动失败：{exc}",
            {"argv": list(argv), "os_error": type(exc).__name__},
            argv,
        )

    text = extract_receipt_text(run.stdout)
    if text is not None:
        return text

    stderr_lines = [line for line in run.stderr.split("\n") if line.strip()]
    return _transport_receipt(
        spec,
        f"CLI 子进程未产出 forge.cli-receipt/1 回执（exit={run.returncode}）",
        {
            "argv": list(argv),
            "exit_code": run.returncode,
            "stdout_bytes": len(run.stdout),
            "stderr_tail": stderr_lines[-1] if stderr_lines else "",
        },
        argv,
    )


def iter_policies() -> Iterable[tuple[str, CommandPolicy]]:
    """白名单表条目（诊断/文档用）。"""

    return tuple(sorted(COMMAND_POLICY.items()))
