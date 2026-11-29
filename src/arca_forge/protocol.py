"""协议词表（L3 会话层，01 §2.6）：回执 envelope、状态词表、错误码枚举、退出码映射。

本模块只承载词表与结构，不含任何业务语义：

* 回执 schema = ``forge.cli-receipt/1``（家族统一；域内 ``result``/``error`` 结构归各库）
* 状态词表沿用 Adapter 契约，不发明第三套：写路径 committed/rejected/indeterminate/partial，
  读路径 ok/unavailable/invalid
* 错误码本批只登记全集骨架（分组），语义实现属后续批次。
  **canonical 总数 = 32**：call 8 / semantic 9 / store 6 / transfer 5 / evidence 2 / migration 2；
  ``io_error`` 属调用组第 8 项，但退出码映射归 4（经理裁定 2026-11-29，见 ``INTERNAL_ERROR_CODES``）
* 退出码四档 + typer 映射层（由 ``arca_forge.typer_ext`` 集成）
* **error 分支不保证 result 形状**（裁定 H，2026-11-29）：出现 ``error`` 时 ``result`` 仅供诊断，
  消费方不得依赖其字段完整性；只有成功路径（committed/ok）的 result 形状由各命令契约负责
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Iterable, Mapping

from . import PROTOCOL_VERSION, TOOL_ID

#: 家族统一回执 schema
RECEIPT_SCHEMA = "forge.cli-receipt/1"

#: capabilities 握手 envelope schema
CAPABILITIES_SCHEMA = "forge.capabilities/1"

# ---------------------------------------------------------------------------
# 状态词表（常量集合，不做类继承）
# ---------------------------------------------------------------------------

#: 写路径状态
WRITE_STATUSES = frozenset({"committed", "rejected", "indeterminate", "partial"})

#: 读路径状态
READ_STATUSES = frozenset({"ok", "unavailable", "invalid"})

#: 全部合法状态
ALL_STATUSES = WRITE_STATUSES | READ_STATUSES


def is_write_status(status: Any) -> bool:
    """判定状态是否属写路径词表。"""

    return isinstance(status, str) and status in WRITE_STATUSES


def is_read_status(status: Any) -> bool:
    """判定状态是否属读路径词表。"""

    return isinstance(status, str) and status in READ_STATUSES


def is_known_status(status: Any) -> bool:
    """判定状态是否属任一词表。"""

    return is_write_status(status) or is_read_status(status)


# ---------------------------------------------------------------------------
# 错误码枚举（本批登记全集骨架，语义实现属后续批次）
# ---------------------------------------------------------------------------


class ErrorCode(str, Enum):
    """家族回执错误码。

    分组与 01 §2.6 / 02 P1.0 一致；本批只登记词表，具体语义在各库实现批次落地。
    """

    # --- 调用组（协议/能力/参数层；退出码 3，io_error 除外 → 4）---
    # canonical 总数 32；io_error 属 call 组第 8 项，但映射退出码 4（经理裁定 2026-11-29）
    usage_error = "usage_error"
    protocol_unsupported = "protocol_unsupported"
    capability_unsupported = "capability_unsupported"
    schema_unsupported = "schema_unsupported"
    io_error = "io_error"
    plan_expired = "plan_expired"
    plan_mismatch = "plan_mismatch"
    operation_conflict = "operation_conflict"

    # --- 语义组（业务不变量；通常进写路径 rejected，退出码 1）---
    revision_conflict = "revision_conflict"
    invalid_tree = "invalid_tree"
    page_not_found = "page_not_found"
    file_not_found = "file_not_found"
    duplicate_id = "duplicate_id"
    alias_conflict = "alias_conflict"
    order_exhausted = "order_exhausted"
    owner_required = "owner_required"
    unresolved_reference = "unresolved_reference"

    # --- 快照存储组（CAS / 账本 / pin）---
    snapshot_conflict = "snapshot_conflict"
    snapshot_not_found = "snapshot_not_found"
    snapshot_pruned = "snapshot_pruned"
    object_missing = "object_missing"
    object_corrupt = "object_corrupt"
    store_locked = "store_locked"

    # --- 导入导出组 ---
    package_invalid = "package_invalid"
    target_not_empty = "target_not_empty"
    id_conflict = "id_conflict"
    bytes_unavailable = "bytes_unavailable"
    import_incomplete = "import_incomplete"

    # --- 证据组 ---
    evidence_object_missing = "evidence_object_missing"
    pin_conflict = "pin_conflict"

    # --- 迁移组 ---
    unsupported_source_schema = "unsupported_source_schema"
    migration_incomplete = "migration_incomplete"


#: 错误码分组（顺序即登记顺序；数量之和 == len(ErrorCode)）
ERROR_CODE_GROUPS: dict[str, tuple[ErrorCode, ...]] = {
    "call": (
        ErrorCode.usage_error,
        ErrorCode.protocol_unsupported,
        ErrorCode.capability_unsupported,
        ErrorCode.schema_unsupported,
        ErrorCode.io_error,
        ErrorCode.plan_expired,
        ErrorCode.plan_mismatch,
        ErrorCode.operation_conflict,
    ),
    "semantic": (
        ErrorCode.revision_conflict,
        ErrorCode.invalid_tree,
        ErrorCode.page_not_found,
        ErrorCode.file_not_found,
        ErrorCode.duplicate_id,
        ErrorCode.alias_conflict,
        ErrorCode.order_exhausted,
        ErrorCode.owner_required,
        ErrorCode.unresolved_reference,
    ),
    "store": (
        ErrorCode.snapshot_conflict,
        ErrorCode.snapshot_not_found,
        ErrorCode.snapshot_pruned,
        ErrorCode.object_missing,
        ErrorCode.object_corrupt,
        ErrorCode.store_locked,
    ),
    "transfer": (
        ErrorCode.package_invalid,
        ErrorCode.target_not_empty,
        ErrorCode.id_conflict,
        ErrorCode.bytes_unavailable,
        ErrorCode.import_incomplete,
    ),
    "evidence": (
        ErrorCode.evidence_object_missing,
        ErrorCode.pin_conflict,
    ),
    "migration": (
        ErrorCode.unsupported_source_schema,
        ErrorCode.migration_incomplete,
    ),
}

_ALL_CODE_VALUES = frozenset(code.value for code in ErrorCode)

# ---------------------------------------------------------------------------
# 退出码映射
# ---------------------------------------------------------------------------

EXIT_OK = 0
EXIT_REJECTED = 1
EXIT_PARTIAL = 2
EXIT_CALL_ERROR = 3
EXIT_INTERNAL = 4

#: 四档退出码语义表
EXIT_CODES: dict[int, str] = {
    EXIT_OK: "success",
    EXIT_REJECTED: "rejected",
    EXIT_PARTIAL: "partial_or_indeterminate",
    EXIT_CALL_ERROR: "call_error",
    EXIT_INTERNAL: "internal_or_corrupt",
}

#: 调用组中映射退出码 3 的错误码（io_error 归 4）
CALL_ERROR_CODES = frozenset(
    {
        ErrorCode.usage_error.value,
        ErrorCode.protocol_unsupported.value,
        ErrorCode.capability_unsupported.value,
        ErrorCode.schema_unsupported.value,
        ErrorCode.plan_expired.value,
        ErrorCode.plan_mismatch.value,
        ErrorCode.operation_conflict.value,
    }
)

#: 内部/损坏类错误码（映射退出码 4）
INTERNAL_ERROR_CODES = frozenset(
    {
        ErrorCode.io_error.value,
        ErrorCode.object_corrupt.value,
        ErrorCode.object_missing.value,
        ErrorCode.store_locked.value,
    }
)


def _code_value(error_code: Any) -> str | None:
    """把 ErrorCode / str / None 归一为字符串或 None。"""

    if error_code is None:
        return None
    if isinstance(error_code, ErrorCode):
        return error_code.value
    return str(error_code)


def exit_code_for(status: Any, error_code: Any = None) -> int:
    """按状态 + 错误码给出协议退出码。

    优先级：未知错误码 → 4（保守）；调用组 → 3；内部/损坏类 → 4；其余按状态词表
    0=committed/ok、1=rejected、2=partial/indeterminate；状态本身不可识别 → 4。
    """

    code = _code_value(error_code)
    if code is not None:
        if code not in _ALL_CODE_VALUES:
            return EXIT_INTERNAL
        if code in CALL_ERROR_CODES:
            return EXIT_CALL_ERROR
        if code in INTERNAL_ERROR_CODES:
            return EXIT_INTERNAL
    if status in ("committed", "ok"):
        return EXIT_OK
    if status == "rejected":
        return EXIT_REJECTED
    if status in ("partial", "indeterminate"):
        return EXIT_PARTIAL
    return EXIT_INTERNAL


# ---------------------------------------------------------------------------
# 时间与错误结构
# ---------------------------------------------------------------------------


def iso_now() -> str:
    """当前本地时区 ISO8601 时间戳（含偏移）。"""

    return datetime.now().astimezone().isoformat(timespec="seconds")


def error_payload(
    code: Any,
    message: str,
    details: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """构造回执 error 结构：{"code","message","details"}。"""

    return {
        "code": _code_value(code),
        "message": str(message),
        "details": dict(details or {}),
    }


class ForgeError(Exception):
    """原语抛出的结构化错误；封装层据此组装回执与退出码。"""

    def __init__(
        self,
        code: Any,
        message: str,
        details: Mapping[str, Any] | None = None,
        *,
        status: str = "rejected",
        result: Mapping[str, Any] | None = None,
        warnings: Iterable[str] | None = None,
    ) -> None:
        super().__init__(str(message))
        self.code = _code_value(code)
        self.message = str(message)
        self.details = dict(details or {})
        self.status = status
        self.result = dict(result or {})
        self.warnings = list(warnings or [])

    def to_dict(self) -> dict[str, Any]:
        """error 结构。"""

        return {"code": self.code, "message": self.message, "details": self.details}


# ---------------------------------------------------------------------------
# 回执 envelope
# ---------------------------------------------------------------------------


@dataclass
class Timing:
    """回执 timing 段。"""

    started_at: str = field(default_factory=iso_now)
    duration_ms: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {"started_at": self.started_at, "duration_ms": int(self.duration_ms)}


@dataclass
class Receipt:
    """forge.cli-receipt/1 回执 envelope。"""

    command: str
    status: str
    result: dict[str, Any] = field(default_factory=dict)
    error: dict[str, Any] | None = None
    warnings: list[str] = field(default_factory=list)
    operation_id: str | None = None
    timing: Timing | None = None
    schema: str = RECEIPT_SCHEMA
    protocol_version: str = PROTOCOL_VERSION
    tool: str = TOOL_ID

    def to_dict(self) -> dict[str, Any]:
        """序列化为 envelope 字典（键序 = 协议规定顺序）。"""

        timing = self.timing or Timing()
        return {
            "schema": self.schema,
            "protocol_version": self.protocol_version,
            "tool": self.tool,
            "command": self.command,
            "status": self.status,
            "operation_id": self.operation_id,
            "result": self.result,
            "error": self.error,
            "warnings": list(self.warnings),
            "timing": timing.to_dict(),
        }

    def to_json(self) -> str:
        """单行 JSON（不含换行）。"""

        return json.dumps(self.to_dict(), ensure_ascii=False, separators=(",", ":"))


# ---------------------------------------------------------------------------
# capabilities envelope
# ---------------------------------------------------------------------------


def build_capabilities(
    tool_id: str,
    version: str,
    protocol_version: str,
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """构建统一 capabilities envelope。

    ``extra`` 合并进顶层（如 skill 清单摘要）；核心字段不被覆盖。
    """

    core: dict[str, Any] = {
        "schema": CAPABILITIES_SCHEMA,
        "tool": tool_id,
        "version": version,
        "protocol_version": protocol_version,
        "receipt_schema": RECEIPT_SCHEMA,
        "statuses": {
            "write": sorted(WRITE_STATUSES),
            "read": sorted(READ_STATUSES),
        },
        "error_codes": {
            "count": len(ErrorCode),
            "groups": {
                group: [code.value for code in codes]
                for group, codes in ERROR_CODE_GROUPS.items()
            },
        },
        "exit_codes": EXIT_CODES,
    }
    if extra:
        for key, value in extra.items():
            if key in core:
                raise ForgeError(
                    ErrorCode.usage_error,
                    f"capabilities 扩展字段不得覆盖核心字段：{key}",
                    {"key": key},
                )
            core[key] = value
    return core
