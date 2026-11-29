"""typer 应用封装：统一回执 + 退出码映射（01 §2.1 功能 4、§2.6 L3）。

铁律：
* 每个命令只向 **stdout** 写一行 JSON 回执；诊断/进度一律 **stderr**
* 失败也必须有回执：命令抛错、用法错误、乃至未捕获异常都必须产出恰好一行 JSON
* typer/click 对用法错误的默认退出码是 2 —— 本层必须映射为协议退出码 3
* 命令函数返回 ``(status, result)``（可带第三位 warnings）或带
  ``status``/``result``/``error`` 的结构化结果对象，或抛 :class:`ForgeError`；
  封装层负责组装回执、写 stdout、设退出码
* **唯一例外**：长驻协议进程（``af mcp serve``）的 stdout 归传输层独占，
  走 :func:`stdio_command` —— 不回执、只写 stderr（见该装饰器注释）
"""

from __future__ import annotations

import functools
import sys
import time
import traceback
from contextvars import ContextVar
from typing import Any, Callable, Sequence

import typer

# typer 0.29 起自带 vendored click（`typer._click`，不再依赖外部 click 包）；
# 退出码映射必须捕获 typer 实际使用的同一套异常类型，故优先取 vendored 版本。
try:  # pragma: no cover - 现代 typer 走这一支
    from typer import _click as click
except ImportError:  # pragma: no cover - 旧版 typer 依赖外部 click
    import click  # type: ignore[no-redef]

from . import TOOL_ID
from .protocol import (
    ErrorCode,
    ForgeError,
    Receipt,
    Timing,
    error_payload,
    exit_code_for,
    iso_now,
)

#: 协议用法错误退出码（click/typer 默认是 2，本层刻意改写为 3）
EXIT_USAGE_ERROR = 3

#: 当前进程内回执 envelope 的 ``tool`` 身份。
#: ``run_app(tool_id=...)`` 在调用期间设置；缺省（None）回落 forge 自身 TOOL_ID。
_RECEIPT_TOOL: ContextVar[str | None] = ContextVar("arca_forge_receipt_tool", default=None)


def _receipt_tool() -> str:
    """回执 envelope 的 ``tool`` 字段取值：显式传入者优先，否则回落 forge 身份。"""

    return _RECEIPT_TOOL.get() or TOOL_ID



# ---------------------------------------------------------------------------
# 输出
# ---------------------------------------------------------------------------


def _write_stdout(line: str) -> None:
    """把**已序列化**的一行 JSON 写到 stdout（UTF-8 字节）。

    序列化只有一处来源（``Receipt.to_json()``）；本函数只负责编码与落流，
    因此绝不会出现两份 `json.dumps` 口径漂移。
    """

    buffer = getattr(sys.stdout, "buffer", None)
    if buffer is not None:
        try:
            buffer.write(line.encode("utf-8"))
            buffer.flush()
            sys.stdout.flush()
            return
        except (OSError, ValueError):  # pragma: no cover - 非常见 stdout 包装
            pass
    try:
        sys.stdout.write(line)
    except UnicodeEncodeError:  # pragma: no cover - 无 buffer 的窄编码流
        # JSON 里非 ASCII 只出现在字符串内，backslashreplace 产出 \uXXXX 仍合法
        sys.stdout.write(line.encode("ascii", "backslashreplace").decode("ascii"))
    sys.stdout.flush()


def emit_receipt(receipt: Receipt) -> None:
    """把回执写为 stdout 的单行 JSON。"""

    _write_stdout(receipt.to_json() + "\n")


def emit_diagnostic(message: str) -> None:
    """人类可读诊断 → stderr（绝不出现在 stdout）。"""

    text = "" if message is None else str(message)
    try:
        sys.stderr.write(text + "\n")
    except UnicodeEncodeError:
        sys.stderr.write(text.encode("ascii", "backslashreplace").decode("ascii") + "\n")
    sys.stderr.flush()


# ---------------------------------------------------------------------------
# 命令执行
# ---------------------------------------------------------------------------


def _normalize_outcome(
    outcome: Any,
) -> tuple[str, dict[str, Any], dict[str, Any] | None, list[str]]:
    """把命令函数的返回值归一为 ``(status, result, error, warnings)``。"""

    if isinstance(outcome, tuple):
        if len(outcome) == 2:
            status, result = outcome
            warnings: Sequence[str] = ()
        elif len(outcome) == 3:
            status, result, warnings = outcome
        else:
            raise TypeError(
                f"命令返回值元组长度必须为 2 或 3，实际 {len(outcome)}"
            )
        return str(status), dict(result or {}), None, list(warnings or [])

    status = getattr(outcome, "status", None)
    if status is not None and hasattr(outcome, "result"):
        error = getattr(outcome, "error", None)
        warnings = getattr(outcome, "warnings", None) or ()
        return (
            str(status),
            dict(getattr(outcome, "result", None) or {}),
            dict(error) if error else None,
            list(warnings),
        )

    if isinstance(outcome, dict):
        return "ok", dict(outcome), None, []

    raise TypeError(
        "命令函数必须返回 (status, result)、带 status/result 的结果对象或 dict，"
        f"实际收到 {type(outcome)!r}"
    )


def execute_command(
    command: str,
    fn: Callable[[], Any],
    *,
    operation_id: str | None = None,
) -> tuple[Receipt, int]:
    """执行命令函数，产出 ``(receipt, exit_code)``；不写 stdout（便于单测）。"""

    started_at = iso_now()
    clock = time.perf_counter()
    status: str = "ok"
    result: dict[str, Any] = {}
    error: dict[str, Any] | None = None
    warnings: list[str] = []

    try:
        outcome = fn()
    except ForgeError as exc:
        status = exc.status
        result = dict(exc.result)
        error = exc.to_dict()
        warnings = list(exc.warnings)
    else:
        status, result, error, warnings = _normalize_outcome(outcome)

    duration_ms = int(round((time.perf_counter() - clock) * 1000))
    receipt = Receipt(
        command=command,
        status=status,
        result=result,
        error=error,
        warnings=warnings,
        operation_id=operation_id,
        timing=Timing(started_at=started_at, duration_ms=duration_ms),
        tool=_receipt_tool(),
    )
    return receipt, exit_code_for(status, error.get("code") if error else None)


def receipt_command(name: str, *, operation_id: str | None = None) -> Callable[[Callable[..., Any]], Callable[..., None]]:
    """装饰器：把命令函数包成「产出单 JSON 回执 + 按协议退出码退出」的 typer 命令。"""

    def decorator(fn: Callable[..., Any]) -> Callable[..., None]:
        @functools.wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> None:
            receipt, code = execute_command(
                name, lambda: fn(*args, **kwargs), operation_id=operation_id
            )
            emit_receipt(receipt)
            raise typer.Exit(code)

        return wrapper

    return decorator


def stdio_command(name: str) -> Callable[[Callable[..., Any]], Callable[..., None]]:
    """装饰器：长驻协议命令——**豁免「stdout 单行 JSON 回执」纪律**。

    例外理由（01 §2.1 功能 5，stdio 传输先行）：``af mcp serve`` 的 stdout 是 MCP
    传输的独占通道（JSON-RPC 帧逐行写入），任何回执或诊断混进去都会破坏握手。
    因此本装饰器的契约与 :func:`receipt_command` 相反：

    * 正常返回 → 静默退出（退出码 0），**不写 stdout**
    * 抛 :class:`ForgeError` → 只写 stderr，退出码按协议映射，**不产出回执**
    * 其他异常 → stderr 打 traceback，退出码 4（``EXIT_INTERNAL``）
    * Ctrl-C / ``typer.Abort`` → stderr 一句，退出码 4（与 :func:`run_app` 的 abort 分支同口径）

    例外清单只此一处；新增长驻命令时必须复用本装饰器并在此登记理由。
    """

    def decorator(fn: Callable[..., Any]) -> Callable[..., None]:
        @functools.wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> None:
            try:
                fn(*args, **kwargs)
            except typer.Exit:
                raise
            except ForgeError as exc:
                emit_diagnostic(f"{name}: {exc.message}")
                raise typer.Exit(exit_code_for(exc.status, exc.code)) from exc
            except (KeyboardInterrupt, typer.Abort):
                emit_diagnostic(f"{name}: aborted")
                raise typer.Exit(EXIT_INTERNAL) from None
            except Exception as exc:  # 兜底：不向 stdout 写任何字节
                emit_diagnostic(traceback.format_exc())
                emit_diagnostic(f"{name}: {type(exc).__name__}: {exc}")
                raise typer.Exit(EXIT_INTERNAL) from exc
            raise typer.Exit(0)

        # 标记：run_app 的用法错误分支据此同样豁免回执（见 is_stdio_exempt_command）
        wrapper.__stdio_exempt__ = True  # type: ignore[attr-defined]
        return wrapper

    return decorator


#: 长驻协议命令的标记属性名（装饰器写在函数对象上，click 命令对象经 callback 透出）
STDIO_EXEMPT_ATTR = "__stdio_exempt__"


def is_stdio_exempt_command(command: Any) -> bool:
    """判定 click 命令对象是否为 :func:`stdio_command` 装饰的长驻协议命令。"""

    callback = getattr(command, "callback", None)
    return bool(getattr(callback, STDIO_EXEMPT_ATTR, False))


# ---------------------------------------------------------------------------
# 应用入口（用法错误映射）
# ---------------------------------------------------------------------------


def _usage_receipt(exc: click.exceptions.UsageError, command: str) -> Receipt:
    ctx = getattr(exc, "ctx", None)
    usage = None
    if ctx is not None:
        try:
            usage = ctx.get_usage()
        except Exception:  # pragma: no cover - click 内部异常不应阻断回执
            usage = None
    usage_text = usage.strip() if usage else None
    return Receipt(
        command=command,
        status="rejected",
        error=error_payload(
            ErrorCode.usage_error,
            exc.format_message(),
            {"usage": usage_text},
        ),
        timing=Timing(started_at=iso_now(), duration_ms=0),
        tool=_receipt_tool(),
    )


def run_app(
    app: typer.Typer,
    argv: Sequence[str] | None = None,
    *,
    prog_name: str = "af",
    tool_id: str | None = None,
) -> int:
    """运行 typer 应用并返回协议退出码。

    以 ``standalone_mode=False`` 调用 click，从而捕获 click/typer 的用法错误，
    把默认的 2 重新映射为协议退出码 3（并补一条 usage_error 回执）。

    ``tool_id``：回执 envelope 的 ``tool`` 身份。**回执的 tool 必须标识被调用的工具**，
    因此消费 forge 封装的家族成员（如 arca-wiki）必须传入自己的 TOOL_ID；
    缺省 None 时回落 forge 自身 TOOL_ID（向后兼容）。

    兜底契约：**任何**未捕获异常也必须产出一行回执（else 空 stdout 会骗过消费者）。
    该分支固定 status=``indeterminate`` + ``io_error`` + 退出码 4，traceback 全文进 stderr。
    """

    token = _RECEIPT_TOOL.set(tool_id) if tool_id else None
    try:
        return _run_app(app, argv, prog_name=prog_name)
    finally:
        if token is not None:
            _RECEIPT_TOOL.reset(token)


def _run_app(
    app: typer.Typer,
    argv: Sequence[str] | None,
    *,
    prog_name: str,
) -> int:
    """run_app 的实现体；``tool`` 身份由外层 ContextVar 提供（见 :func:`_receipt_tool`）。"""

    args = list(argv) if argv is not None else None
    command = " ".join(args if args is not None else sys.argv[1:])
    click_command = typer.main.get_command(app)

    try:
        rv = click_command.main(
            args=args,
            prog_name=prog_name,
            standalone_mode=False,
        )
    except click.exceptions.UsageError as exc:
        # 人类可读用法提示 → stderr；机器可读回执 → stdout
        ctx = getattr(exc, "ctx", None)
        if ctx is not None:
            try:
                emit_diagnostic(ctx.get_usage().strip())
            except Exception:  # pragma: no cover
                pass
        message = (exc.format_message() or "").strip()
        if message:
            emit_diagnostic(f"Error: {message}")
        if is_stdio_exempt_command(getattr(ctx, "command", None)):
            # 长驻协议命令的用法错误同样豁免：stdout 一个字节都不写（协议通道纪律），
            # 诊断已全部落到 stderr；进程立即以协议退出码 3 结束。
            return EXIT_USAGE_ERROR
        emit_receipt(_usage_receipt(exc, command))
        return EXIT_USAGE_ERROR
    except typer.Exit as exc:
        return int(getattr(exc, "exit_code", 0) or 0)
    except typer.Abort:  # pragma: no cover - 中断
        emit_diagnostic("Aborted!")
        emit_receipt(
            Receipt(
                command=command,
                status="indeterminate",
                error=error_payload(ErrorCode.io_error, "Aborted", {"aborted": True}),
                timing=Timing(started_at=iso_now(), duration_ms=0),
                tool=_receipt_tool(),
            )
        )
        return 4
    except Exception as exc:  # 兜底：未捕获异常也必须给出一行回执
        emit_diagnostic(traceback.format_exc())
        emit_receipt(
            Receipt(
                command=command,
                status="indeterminate",
                error=error_payload(
                    ErrorCode.io_error,
                    f"未捕获异常：{type(exc).__name__}: {exc}",
                    {"exception": type(exc).__name__},
                ),
                timing=Timing(started_at=iso_now(), duration_ms=0),
                tool=_receipt_tool(),
            )
        )
        return 4

    return int(rv) if isinstance(rv, int) else 0
