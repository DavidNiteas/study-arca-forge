"""skill 打包 / 注入 / 校验原语（01 §2.1 功能 1–2）。

读取纪律（tech-deep-dive §2）：
* 只用 ``importlib.resources.files()``；禁止 ``Path(__file__).parent`` 拼路径
* 3.11 的 ``as_file()`` 不支持目录（zipimport 下必挂），目录遍历一律手写递归
* 文本读取显式 UTF-8（Windows locale 是 GBK）；写出不做换行翻译

content_sha256 定义（确定性）：
    收集 skill 目录下全部文件（跳过 ``__pycache__`` 与顶层 metadata 文件），
    按 POSIX 风格相对路径排序（区分大小写、``/`` 分隔），
    哈希输入 = 依次拼接每个文件的 ``relpath + "\\n" + 字节数 + "\\n" + 文件字节``，
    取 SHA-256，输出裸 64 位小写 hex。
"""

from __future__ import annotations

import hashlib
import json
import shutil
from dataclasses import dataclass, field
from importlib.resources import files
from importlib.resources.abc import Traversable
from pathlib import Path
from typing import Any, Iterable, Sequence

from . import PROTOCOL_VERSION, TOOL_ID, __version__
from .protocol import ErrorCode, ForgeError, error_payload, iso_now

#: 包名（importlib.resources 入口）
PACKAGE = "arca_forge"

#: skill 源位于 <pkg>/resources/skills/<skill-name>/
RESOURCES_DIR = "resources"
SKILLS_DIR = "skills"

#: 注入元数据文件名（不参与 content_sha256）
SKILL_META_FILENAME = ".forge-skill.json"

#: 注入元数据 schema
SKILL_META_SCHEMA = "forge.skill-meta/1"

#: 手写递归时固定跳过的目录名
_SKIP_DIRS = frozenset({"__pycache__"})


# ---------------------------------------------------------------------------
# 结构化结果
# ---------------------------------------------------------------------------


@dataclass
class SkillResult:
    """原语返回的结构化结果（可直接喂给回执封装）。"""

    status: str
    result: dict[str, Any] = field(default_factory=dict)
    error: dict[str, Any] | None = None
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "result": self.result,
            "error": self.error,
            "warnings": list(self.warnings),
        }


# ---------------------------------------------------------------------------
# 资源访问
# ---------------------------------------------------------------------------


def resources_root() -> Traversable:
    """包内 ``resources/`` 节点。"""

    return files(PACKAGE).joinpath(RESOURCES_DIR)


def skills_root() -> Traversable:
    """包内 ``resources/skills/`` 节点。"""

    return resources_root().joinpath(SKILLS_DIR)


def skill_source(skill_name: str) -> Traversable:
    """包内 skill 源目录节点；不存在时抛 ``file_not_found``。"""

    name = validate_skill_name(skill_name)
    node = skills_root().joinpath(name)
    if not node.is_dir():
        raise ForgeError(
            ErrorCode.file_not_found,
            f"包内不存在 skill：{name}",
            {"skill_name": name, "searched": f"{RESOURCES_DIR}/{SKILLS_DIR}/{name}"},
        )
    return node


def validate_skill_name(skill_name: Any) -> str:
    """校验 skill 名：非空、不含路径分隔符与穿越片段。"""

    if not isinstance(skill_name, str):
        raise ForgeError(ErrorCode.usage_error, f"skill 名必须是字符串：{skill_name!r}")
    text = skill_name.strip()
    if not text:
        raise ForgeError(ErrorCode.usage_error, "skill 名不得为空")
    if text in {".", ".."} or "/" in text or "\\" in text or ":" in text:
        raise ForgeError(
            ErrorCode.usage_error,
            f"非法 skill 名：{skill_name!r}",
            {"skill_name": skill_name},
        )
    return text


# ---------------------------------------------------------------------------
# 目录收集与哈希
# ---------------------------------------------------------------------------


def _iter_entries(node: Traversable) -> list[tuple[str, bytes]]:
    """手写递归收集 ``(posix_relpath, bytes)``；3.11 不用 ``as_file(目录)``。"""

    out: list[tuple[str, bytes]] = []

    def walk(current: Traversable, prefix: str) -> None:
        for child in sorted(current.iterdir(), key=lambda item: item.name):
            if child.name in _SKIP_DIRS:
                continue
            rel = f"{prefix}/{child.name}" if prefix else child.name
            if child.is_dir():
                walk(child, rel)
            elif not (not prefix and child.name == SKILL_META_FILENAME):
                out.append((rel, child.read_bytes()))

    walk(node, "")
    return out


def collect_source_entries(skill_name: str) -> list[tuple[str, bytes]]:
    """收集包内 skill 源文件（已排除 metadata 与 ``__pycache__``）。"""

    return _iter_entries(skill_source(skill_name))


def collect_target_entries(target_dir: Path, skill_name: str) -> list[tuple[str, bytes]]:
    """收集注入目标内的文件（排除顶层 metadata）。"""

    root = Path(target_dir) / validate_skill_name(skill_name)
    if not root.is_dir():
        raise ForgeError(
            ErrorCode.file_not_found,
            f"目标目录不存在：{root}",
            {"target": str(root)},
        )
    return _iter_entries(root)


def content_sha256_of(entries: Iterable[tuple[str, bytes]]) -> str:
    """按协议定义计算 content_sha256（裸 64 位小写 hex）。"""

    digest = hashlib.sha256()
    for relpath, data in sorted(entries, key=lambda item: item[0]):
        digest.update(relpath.encode("utf-8"))
        digest.update(b"\n")
        digest.update(str(len(data)).encode("ascii"))
        digest.update(b"\n")
        digest.update(data)
    return digest.hexdigest()


def compute_content_sha256(skill_name: str) -> str:
    """包内 skill 源的 content_sha256。"""

    return content_sha256_of(collect_source_entries(skill_name))


# ---------------------------------------------------------------------------
# 列举
# ---------------------------------------------------------------------------


def list_skills() -> list[dict[str, Any]]:
    """列举包内全部 skill：name + 文件数 + content_sha256。"""

    root = skills_root()
    if not root.is_dir():
        return []
    items: list[dict[str, Any]] = []
    for child in sorted(root.iterdir(), key=lambda item: item.name):
        if not child.is_dir() or child.name in _SKIP_DIRS:
            continue
        entries = _iter_entries(child)
        items.append(
            {
                "name": child.name,
                "files": len(entries),
                "content_sha256": content_sha256_of(entries),
            }
        )
    return items


# ---------------------------------------------------------------------------
# 注入
# ---------------------------------------------------------------------------


def _remove_path(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink()


def _write_entries(dest: Path, entries: Sequence[tuple[str, bytes]]) -> int:
    """按字节原样落盘（不做任何换行翻译，等价于最严格的 newline="\\n"）。"""

    for relpath, data in entries:
        target = dest.joinpath(*relpath.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return len(entries)


def _write_metadata(path: Path, payload: dict[str, Any]) -> None:
    """写 metadata：UTF-8 + 显式 ``newline="\\n"``（Windows 默认 CRLF 会漂移）。"""

    text = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
    path.write_text(text, encoding="utf-8", newline="\n")


def inject(
    skill_name: str,
    target_dir: str | Path,
    force: bool = False,
) -> SkillResult:
    """把包内 skill 注入 ``<target_dir>/<skill-name>/``。

    目标已存在且未 ``force`` → ``rejected``/``target_not_empty``；
    ``force`` 覆盖（先删除旧目录，避免残留文件污染哈希）。
    """

    name = validate_skill_name(skill_name)
    entries = collect_source_entries(name)
    digest = content_sha256_of(entries)
    dest = Path(target_dir).expanduser() / name
    existed = dest.exists()

    if existed and not force:
        return SkillResult(
            status="rejected",
            result={
                "skill_name": name,
                "target": str(dest),
                "content_sha256": digest,
                "files": len(entries),
            },
            error=error_payload(
                ErrorCode.target_not_empty,
                f"目标已存在：{dest}（升级/覆盖请显式使用 --force）",
                {"target": str(dest)},
            ),
        )

    if existed:
        _remove_path(dest)

    dest.mkdir(parents=True, exist_ok=True)
    file_count = _write_entries(dest, entries)
    metadata = {
        "schema": SKILL_META_SCHEMA,
        "tool": TOOL_ID,
        "tool_version": __version__,
        "skill_name": name,
        "protocol_version": PROTOCOL_VERSION,
        "content_sha256": digest,
        "injected_at": iso_now(),
        "files": file_count,
    }
    _write_metadata(dest / SKILL_META_FILENAME, metadata)

    return SkillResult(
        status="committed",
        result={
            "skill_name": name,
            "target": str(dest),
            "files": file_count,
            "content_sha256": digest,
            "overwritten": existed,
            "metadata": metadata,
        },
    )


# ---------------------------------------------------------------------------
# 校验
# ---------------------------------------------------------------------------


def _diff_entries(
    reference: Sequence[tuple[str, bytes]],
    actual: Sequence[tuple[str, bytes]],
) -> dict[str, list[str]]:
    """以包内源为参照，给出目标侧差异（缺失/多出/哈希不符）。"""

    ref = dict(reference)
    act = dict(actual)
    return {
        "missing": sorted(rel for rel in ref if rel not in act),
        "extra": sorted(rel for rel in act if rel not in ref),
        "hash_mismatch": sorted(
            rel for rel, data in ref.items() if rel in act and act[rel] != data
        ),
    }


def verify(skill_name: str, target_dir: str | Path) -> SkillResult:
    """重算目标目录 content_sha256 并与 metadata 记录比对。

    读路径状态：``ok`` / ``invalid``（含差异详情）/ ``unavailable``。
    """

    name = validate_skill_name(skill_name)
    dest = Path(target_dir).expanduser() / name
    meta_path = dest / SKILL_META_FILENAME

    if not dest.is_dir():
        return SkillResult(
            status="invalid",
            result={"skill_name": name, "target": str(dest)},
            error=error_payload(
                ErrorCode.file_not_found,
                f"目标目录不存在：{dest}",
                {"target": str(dest)},
            ),
        )
    if not meta_path.is_file():
        return SkillResult(
            status="invalid",
            result={"skill_name": name, "target": str(dest)},
            error=error_payload(
                ErrorCode.file_not_found,
                f"缺少注入元数据：{meta_path}",
                {"target": str(dest), "metadata": SKILL_META_FILENAME},
            ),
        )

    try:
        metadata = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return SkillResult(
            status="invalid",
            result={"skill_name": name, "target": str(dest)},
            error=error_payload(
                ErrorCode.object_corrupt,
                f"注入元数据不可读：{exc}",
                {"metadata": str(meta_path)},
            ),
        )

    if not isinstance(metadata, dict) or metadata.get("schema") != SKILL_META_SCHEMA:
        return SkillResult(
            status="invalid",
            result={"skill_name": name, "target": str(dest)},
            error=error_payload(
                ErrorCode.schema_unsupported,
                f"注入元数据 schema 不受支持：{metadata.get('schema') if isinstance(metadata, dict) else metadata!r}",
                {"expected": SKILL_META_SCHEMA},
            ),
        )

    recorded = metadata.get("content_sha256")
    actual_entries = collect_target_entries(target_dir, name)
    actual = content_sha256_of(actual_entries)

    if actual == recorded:
        return SkillResult(
            status="ok",
            result={
                "skill_name": name,
                "target": str(dest),
                "content_sha256": actual,
                "recorded_sha256": recorded,
                "files": len(actual_entries),
                "injected_at": metadata.get("injected_at"),
                "verified_at": iso_now(),
            },
        )

    # 不一致：以包内源为参照给出差异详情（同时暴露源侧漂移）
    diff: dict[str, Any] = {"missing": [], "extra": [], "hash_mismatch": []}
    source_digest: str | None = None
    try:
        source_entries = collect_source_entries(name)
        source_digest = content_sha256_of(source_entries)
        diff = _diff_entries(source_entries, actual_entries)
    except ForgeError as exc:
        diff["source_error"] = exc.to_dict()

    return SkillResult(
        status="invalid",
        result={
            "skill_name": name,
            "target": str(dest),
            "recorded_sha256": recorded,
            "actual_sha256": actual,
            "source_sha256": source_digest,
            "files": len(actual_entries),
            "diff": diff,
            "verified_at": iso_now(),
        },
        error=error_payload(
            ErrorCode.object_corrupt,
            f"content_sha256 不一致：记录 {recorded} / 实际 {actual}",
            {"target": str(dest), "diff": diff},
        ),
    )
