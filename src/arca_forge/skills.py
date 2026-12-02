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

skill 内容格式 v1（``docs/skill-format-v1.md``）：``SKILL.md`` 为入口，``topics/`` 为可选
topic 树，``skill-index.json`` 为**可选**索引清单。索引清单是普通文件，因此其字节天然
进入上面的 content_sha256（不引入第二套哈希）；本模块额外做**结构校验**
（:func:`validate_skill_index`），供 ``verify`` 报 ``diff.skill_index_mismatch``。
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import unicodedata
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

#: skill 索引清单文件名（可选件；规范见 docs/skill-format-v1.md）
SKILL_INDEX_FILENAME = "skill-index.json"

#: skill 索引清单 schema
SKILL_INDEX_SCHEMA = "forge.skill-index/1"

#: 索引问题的两个层级：schema 级（清单本身不合规）判 schema_unsupported，其余判 object_corrupt
_INDEX_SCHEMA_LEVEL_KINDS = frozenset({"unparsable", "schema", "not_object"})

#: 手写递归时固定跳过的目录名
_SKIP_DIRS = frozenset({"__pycache__"})


# ---------------------------------------------------------------------------
# I/O 错误收敛
# ---------------------------------------------------------------------------


def _as_io_error(
    exc: OSError,
    *,
    operation: str,
    path: Any = None,
    status: str = "rejected",
) -> ForgeError:
    """把 OSError 收敛为协议 ``io_error``（退出码 4），并保留操作/路径上下文。

    ``status`` 按路径语义选：写侧 ``rejected``；读侧 ``invalid``/``unavailable``。
    """

    return ForgeError(
        ErrorCode.io_error,
        f"I/O 失败（{operation}）：{exc}",
        {
            "operation": operation,
            "path": None if path is None else str(path),
            "os_error": type(exc).__name__,
        },
        status=status,
    )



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


def resources_root(package: str | None = None) -> Traversable:
    """某个包的 ``resources/`` 节点（`package=None` = forge 自己）。

    P3.3 W2：`--from` 机制——skill 源不再硬编码在 forge 包内；业务包（如 `study_arca`）
    的 `resources/skills/` 可以由 forge 的注入/校验原语直接读（分层不污染：forge 仍然
    只是原语，不复制业务内容）。
    """

    name = _package_name(package)
    try:
        return files(name).joinpath(RESOURCES_DIR)
    except (ModuleNotFoundError, TypeError) as exc:
        raise ForgeError(
            ErrorCode.usage_error,
            f"包不可导入：{name!r}（--from 需要一个已安装/可导入的包名）",
            {"package": name},
        ) from exc


def _package_name(package: str | None) -> str:
    if package is None:
        return PACKAGE
    if not isinstance(package, str) or not package.strip():
        raise ForgeError(
            ErrorCode.usage_error, f"包名必须是非空字符串：{package!r}", {"package": package}
        )
    return package.strip()


def skills_root(package: str | None = None) -> Traversable:
    """某个包内 ``resources/skills/`` 节点（`package=None` = forge 自己，向后兼容）。"""

    return resources_root(package).joinpath(SKILLS_DIR)


def skill_source(skill_name: str, *, package: str | None = None) -> Traversable:
    """包内 skill 源目录节点；名字按**精确大小写**匹配。

    Windows 宿主 FS 大小写不敏感，若直接 ``joinpath(name).is_dir()`` 会让
    ``HELLO-FORGE`` 静默命中 ``hello-forge``（跨平台语义不一致）。这里改为遍历
    目录条目做 ``==`` 比较；仅有大小写变体命中时抛 ``usage_error`` 并给出 candidates。
    """

    name = validate_skill_name(skill_name)
    root = skills_root(package)
    try:
        children = (
            sorted(root.iterdir(), key=lambda item: item.name) if root.is_dir() else []
        )
    except OSError as exc:  # pragma: no cover - 包内数据不可读
        raise _as_io_error(
            exc, operation="list_skill_sources", path=root, status="unavailable"
        ) from exc

    for child in children:
        if child.name == name:
            if not child.is_dir():
                raise ForgeError(
                    ErrorCode.file_not_found,
                    f"包内 skill 条目不是目录：{name}",
                    {"skill_name": name, "path": f"{RESOURCES_DIR}/{SKILLS_DIR}/{name}"},
                )
            return child

    candidates = [
        child.name
        for child in children
        if child.is_dir() and child.name.casefold() == name.casefold()
    ]
    if candidates:
        raise ForgeError(
            ErrorCode.usage_error,
            f"skill 名大小写不匹配：{name!r}（候选：{', '.join(candidates)}）",
            {"skill_name": name, "candidates": candidates},
        )

    raise ForgeError(
        ErrorCode.file_not_found,
        f"包内不存在 skill：{name}",
        {
            "skill_name": name,
            "package": _package_name(package),
            "searched": f"{RESOURCES_DIR}/{SKILLS_DIR}/{name}",
        },
    )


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


def _iter_entries(
    node: Traversable, *, status: str = "rejected"
) -> list[tuple[str, bytes]]:
    """手写递归收集 ``(posix_relpath, bytes)``；3.11 不用 ``as_file(目录)``。

    遍历/读取期间的 OSError 一律收敛为 ``io_error``（``status`` 由调用方按读写侧指定）。
    """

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

    try:
        walk(node, "")
    except OSError as exc:
        raise _as_io_error(exc, operation="read_tree", path=node, status=status) from exc
    return out


def collect_source_entries(
    skill_name: str, *, status: str = "rejected", package: str | None = None
) -> list[tuple[str, bytes]]:
    """收集包内 skill 源文件（已排除 metadata 与 ``__pycache__``）。

    `package`（P3.3 W2）：从指定包的 ``resources/skills/<name>`` 读；缺省 = forge 自己。
    """

    return _iter_entries(skill_source(skill_name, package=package), status=status)


def collect_target_entries(
    target_dir: Path, skill_name: str, *, status: str = "invalid"
) -> list[tuple[str, bytes]]:
    """收集注入目标内的文件（排除顶层 metadata）。"""

    root = Path(target_dir) / validate_skill_name(skill_name)
    try:
        is_dir = root.is_dir()
    except OSError as exc:
        raise _as_io_error(exc, operation="stat_target", path=root, status=status) from exc
    if not is_dir:
        raise ForgeError(
            ErrorCode.file_not_found,
            f"目标目录不存在：{root}",
            {"target": str(root)},
            status=status,
        )
    return _iter_entries(root, status=status)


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


def compute_content_sha256(skill_name: str, *, package: str | None = None) -> str:
    """包内 skill 源的 content_sha256（`package=None` = forge 自己）。"""

    return content_sha256_of(collect_source_entries(skill_name, package=package))


# ---------------------------------------------------------------------------
# 列举
# ---------------------------------------------------------------------------


def list_skills(package: str | None = None) -> list[dict[str, Any]]:
    """列举包内全部 skill：name + 文件数 + content_sha256（`package=None` = forge 自己）。"""

    root = skills_root(package)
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
    try:
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        else:
            path.unlink()
    except OSError as exc:
        raise _as_io_error(exc, operation="remove_existing", path=path) from exc


def _write_entries(dest: Path, entries: Sequence[tuple[str, bytes]]) -> int:
    """按字节原样落盘（不做任何换行翻译，等价于最严格的 newline="\\n"）。"""

    for relpath, data in entries:
        target = dest.joinpath(*relpath.split("/"))
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        except OSError as exc:
            raise _as_io_error(exc, operation="write_file", path=target) from exc
    return len(entries)


def _write_metadata(path: Path, payload: dict[str, Any]) -> None:
    """写 metadata：UTF-8 + 显式 ``newline="\\n"``（Windows 默认 CRLF 会漂移）。"""

    text = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
    try:
        path.write_text(text, encoding="utf-8", newline="\n")
    except OSError as exc:
        raise _as_io_error(exc, operation="write_metadata", path=path) from exc


def _existing_names(parent: Path) -> set[str]:
    """父目录内的条目名集合（字面名；大小写比较由调用方按需做 casefold）。"""

    try:
        if not parent.is_dir():
            return set()
        return {child.name for child in parent.iterdir()}
    except OSError as exc:
        raise _as_io_error(exc, operation="list_target", path=parent) from exc


def _case_key(path: Path) -> str:
    """物理同一性去重键：Windows 大小写不敏感（normcase 小写），POSIX 恒等。"""

    return os.path.normcase(str(path))


def _existing_victims(
    parent: Path,
    dest: Path,
    dest_exists: bool,
    variant_hits: Sequence[str],
) -> list[Path]:
    """既存目标的物理路径清单（按物理同一性去重：Windows 变体与精确名同一条目）。

    变体名优先入表：Windows 上 ``dest`` 与变体指向同一物理目录，入表保留**磁盘上的
    真实大小写**，回执里的 ``existing`` 才反映物理事实。
    """

    paths: dict[str, Path] = {}
    for rel in variant_hits:
        candidate = parent / rel
        paths.setdefault(_case_key(candidate), candidate)
    if dest_exists:
        paths.setdefault(_case_key(dest), dest)
    return list(paths.values())


def inject(
    skill_name: str,
    target_dir: str | Path,
    force: bool = False,
    package: str | None = None,
) -> SkillResult:
    """把包内 skill 注入 ``<target_dir>/<skill-name>/``。

    `package`（P3.3 W2）：从 `--from <package>` 指定的包读源（``resources/skills/<name>``）；
    缺省 = forge 自己（向后兼容，行为不变）。

    目标已存在且未 ``force`` → ``rejected``/``target_not_empty``；
    ``force`` 覆盖（先删除旧目录，避免残留文件污染哈希）。

    既存判定（经理裁定 2026-11-29）：**精确名命中 或 大小写变体命中 或 dest.exists()**
    任一成立即视为既存。理由：Windows 大小写不敏感 FS 下，``Hello-Forge/`` 与
    ``hello-forge/`` 是**同一物理目录**——若把变体目录当作「不存在」，无 ``--force``
    的重复注入会绕过 F2「升级默认拒绝」不变量、静默覆盖用户手改内容，且该目录
    从此 ``verify`` 恒 invalid。安全不变量 > 便利语义。

    既存路径不是目录 → ``io_error``；任何写盘/读盘的 OSError 都收敛为 ``io_error``
    （``status="rejected"``），不抛裸 OSError。
    """

    name = validate_skill_name(skill_name)
    entries = collect_source_entries(name, package=package)
    digest = content_sha256_of(entries)

    parent = Path(target_dir).expanduser()
    dest = parent / name

    existing_names = _existing_names(parent)
    exact_hit = name in existing_names
    variant_hits = sorted(
        other
        for other in existing_names
        if other != name and other.casefold() == name.casefold()
    )
    try:
        dest_exists = dest.exists()
    except OSError as exc:
        raise _as_io_error(exc, operation="stat_target", path=dest) from exc

    # 精确名命中 / 大小写变体命中 / dest.exists() 任一 → 既存
    existed = exact_hit or bool(variant_hits) or dest_exists
    # case_variant：物理目录名与目标名不完全一致（Windows 上即同一目录）
    case_variant = not exact_hit and (bool(variant_hits) or dest_exists)

    warnings: list[str] = []
    if case_variant:
        warnings.append(
            "目标为大小写变体目录，物理上为同一目录（大小写不敏感 FS，如 Windows）"
        )

    if existed:
        victims = _existing_victims(parent, dest, dest_exists, variant_hits)
        for victim in victims:
            try:
                victim_is_dir = victim.is_dir()
            except OSError as exc:
                raise _as_io_error(exc, operation="stat_target", path=victim) from exc
            if not victim_is_dir:
                raise ForgeError(
                    ErrorCode.io_error,
                    f"目标路径已存在且不是目录：{victim}",
                    {"target": str(victim), "kind": "not_a_directory"},
                    status="rejected",
                )
        if not force:
            return SkillResult(
                status="rejected",
                result={
                    "skill_name": name,
                    "target": str(dest),
                    "content_sha256": digest,
                    "files": len(entries),
                    "case_variant": case_variant,
                    "existing": [victim.name for victim in victims],
                },
                error=error_payload(
                    ErrorCode.target_not_empty,
                    f"目标已存在：{dest}（升级/覆盖请显式使用 --force）",
                    {
                        "target": str(dest),
                        "case_variant": case_variant,
                        "existing": [victim.name for victim in victims],
                    },
                ),
                warnings=warnings,
            )
        for victim in victims:
            _remove_path(victim)

    try:
        dest.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise _as_io_error(exc, operation="create_target", path=dest) from exc

    try:
        file_count = _write_entries(dest, entries)
    except OSError as exc:
        raise _as_io_error(exc, operation="write_skill", path=dest) from exc

    metadata = {
        "schema": SKILL_META_SCHEMA,
        "tool": TOOL_ID,
        "tool_version": __version__,
        "skill_name": name,
        "package": _package_name(package),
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
            "package": _package_name(package),
            "target": str(dest),
            "files": file_count,
            "content_sha256": digest,
            "overwritten": existed,
            "case_variant": case_variant,
            "metadata": metadata,
        },
        warnings=warnings,
    )


# ---------------------------------------------------------------------------
# 校验
# ---------------------------------------------------------------------------


def _diff_entries(
    reference: Sequence[tuple[str, bytes]],
    actual: Sequence[tuple[str, bytes]],
) -> dict[str, Any]:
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


def _result_from_error(exc: ForgeError, skill_name: str, target: Path) -> SkillResult:
    """把原语抛出的 ForgeError 转成读侧结构化结果（保留其 status/error）。"""

    result: dict[str, Any] = {"skill_name": skill_name, "target": str(target)}
    result.update(exc.result)
    return SkillResult(
        status=exc.status,
        result=result,
        error=exc.to_dict(),
        warnings=list(exc.warnings),
    )


# ---------------------------------------------------------------------------
# skill 索引清单（skill-index.json）结构校验 —— 格式规范 v1
# ---------------------------------------------------------------------------


def _problem(kind: str, detail: str, **fields: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {"kind": kind, "detail": detail}
    payload.update({key: value for key, value in fields.items() if value is not None})
    return payload


@dataclass(frozen=True)
class SkillIndexReport:
    """索引清单校验报告（无清单的 skill 是合法的：``present=False`` 且无问题）。"""

    present: bool
    problems: tuple[dict[str, Any], ...] = ()
    topic_count: int = 0
    skill_name: Any = None

    @property
    def ok(self) -> bool:
        return not self.problems

    def to_dict(self) -> dict[str, Any]:
        return {
            "present": self.present,
            "topic_count": self.topic_count,
            "skill_name": self.skill_name,
            "problems": list(self.problems),
        }


def _is_nfc(text: str) -> bool:
    return unicodedata.normalize("NFC", text) == text


def _check_topic(
    topic: Any,
    *,
    where: str,
    file_paths: frozenset[str],
    seen_ids: dict[str, str],
    problems: list[dict[str, Any]],
) -> int:
    """递归校验单个 topic 节点，返回其子树节点数。"""

    if not isinstance(topic, dict):
        problems.append(_problem("not_object", f"{where} 不是对象", where=where))
        return 0

    topic_id = topic.get("id")
    if not isinstance(topic_id, str) or not topic_id.strip():
        problems.append(_problem("missing_id", f"{where} 缺少非空 id", where=where))
    else:
        if topic_id in seen_ids:
            problems.append(
                _problem(
                    "duplicate_id",
                    f"topic id 重复：{topic_id}（另见 {seen_ids[topic_id]}）",
                    id=topic_id,
                    where=where,
                )
            )
        else:
            seen_ids[topic_id] = where

    title = topic.get("title")
    if not isinstance(title, str) or not title.strip():
        problems.append(_problem("missing_title", f"{where} 缺少非空 title", where=where))

    path = topic.get("path")
    count = 1
    if not isinstance(path, str) or not path.strip():
        problems.append(_problem("missing_path", f"{where} 缺少非空 path", where=where))
    else:
        if not _is_nfc(path):
            problems.append(
                _problem("not_nfc", f"{where} 的 path 未做 NFC 归一化", path=path)
            )
        if path not in file_paths:
            problems.append(
                _problem(
                    "dangling_path",
                    f"{where} 的 path 指向不存在的文件：{path}",
                    path=path,
                    where=where,
                )
            )

    children = topic.get("children")
    if children is not None:
        if not isinstance(children, list):
            problems.append(
                _problem("children", f"{where} 的 children 不是数组", where=where)
            )
        else:
            for index, child in enumerate(children):
                count += _check_topic(
                    child,
                    where=f"{where}.children[{index}]",
                    file_paths=file_paths,
                    seen_ids=seen_ids,
                    problems=problems,
                )
    return count


def validate_skill_index(
    entries: Sequence[tuple[str, bytes]],
    *,
    expected_name: str | None = None,
) -> SkillIndexReport:
    """校验 skill 目录内的 ``skill-index.json`` 结构（格式规范 v1）。

    输入是 skill 目录的文件条目（``(posix_relpath, bytes)``），因此同一份实现既能校验
    包内源、也能校验注入目标。**没有索引清单即合法**（向后兼容，P1.0a 的 hello-forge）。

    校验项（不符项进 ``problems``，由 ``verify`` 汇总为 ``diff.skill_index_mismatch``）：

    * ``schema`` 必须是 ``forge.skill-index/1``，根必须是对象，JSON 必须可解析
    * ``skill_name`` 必须是非空字符串，且等于查询的 skill 名（``expected_name`` 给出时）
    * ``topics`` 必须是非空数组；每个节点必有非空 ``id`` / ``title`` / ``path``，
      ``id`` 全树唯一，``path`` 必须是 skill 目录内真实存在的文件（POSIX relpath）且为 NFC
    * 可选 ``generated`` 必须是布尔；可选 ``children`` 必须是数组
    """

    root_entry = next(
        (data for rel, data in entries if rel == SKILL_INDEX_FILENAME), None
    )
    if root_entry is None:
        return SkillIndexReport(present=False)

    problems: list[dict[str, Any]] = []
    try:
        payload = json.loads(root_entry.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError) as exc:
        return SkillIndexReport(
            present=True,
            problems=(
                _problem(
                    "unparsable",
                    f"{SKILL_INDEX_FILENAME} 不可解析：{type(exc).__name__}: {exc}",
                    path=SKILL_INDEX_FILENAME,
                ),
            ),
        )

    if not isinstance(payload, dict):
        return SkillIndexReport(
            present=True,
            problems=(
                _problem(
                    "not_object",
                    f"{SKILL_INDEX_FILENAME} 根必须是对象",
                    path=SKILL_INDEX_FILENAME,
                ),
            ),
        )

    if payload.get("schema") != SKILL_INDEX_SCHEMA:
        problems.append(
            _problem(
                "schema",
                f"{SKILL_INDEX_FILENAME} schema 不受支持：{payload.get('schema')!r}"
                f"（期望 {SKILL_INDEX_SCHEMA}）",
                path=SKILL_INDEX_FILENAME,
                expected=SKILL_INDEX_SCHEMA,
            )
        )

    recorded_name = payload.get("skill_name")
    if not isinstance(recorded_name, str) or not recorded_name.strip():
        problems.append(
            _problem(
                "skill_name",
                f"{SKILL_INDEX_FILENAME} 的 skill_name 必须是非空字符串",
                path=SKILL_INDEX_FILENAME,
            )
        )
    elif expected_name is not None and recorded_name != expected_name:
        problems.append(
            _problem(
                "skill_name",
                f"{SKILL_INDEX_FILENAME} 的 skill_name 不匹配："
                f"记录 {recorded_name!r} / 查询 {expected_name!r}",
                path=SKILL_INDEX_FILENAME,
                recorded=recorded_name,
            )
        )

    if "generated" in payload and not isinstance(payload["generated"], bool):
        problems.append(
            _problem(
                "generated",
                f"{SKILL_INDEX_FILENAME} 的 generated 必须是布尔",
                path=SKILL_INDEX_FILENAME,
            )
        )

    file_paths = frozenset(rel for rel, _data in entries)
    seen_ids: dict[str, str] = {}
    topics = payload.get("topics")
    topic_count = 0
    if not isinstance(topics, list) or not topics:
        problems.append(
            _problem(
                "topics",
                f"{SKILL_INDEX_FILENAME} 的 topics 必须是非空数组",
                path=SKILL_INDEX_FILENAME,
            )
        )
    else:
        for index, topic in enumerate(topics):
            topic_count += _check_topic(
                topic,
                where=f"topics[{index}]",
                file_paths=file_paths,
                seen_ids=seen_ids,
                problems=problems,
            )

    return SkillIndexReport(
        present=True,
        problems=tuple(problems),
        topic_count=topic_count,
        skill_name=recorded_name,
    )


def _index_error_code(report: SkillIndexReport) -> ErrorCode:
    """索引问题 → 回执错误码（schema 级 → schema_unsupported，其余 → object_corrupt）。"""

    if any(problem["kind"] in _INDEX_SCHEMA_LEVEL_KINDS for problem in report.problems):
        return ErrorCode.schema_unsupported
    return ErrorCode.object_corrupt


def _index_message(report: SkillIndexReport) -> str:
    kinds = sorted({problem["kind"] for problem in report.problems})
    first = report.problems[0]["detail"] if report.problems else ""
    return (
        f"{SKILL_INDEX_FILENAME} 结构不符（{len(report.problems)} 项：{', '.join(kinds)}）；"
        f"首项：{first}"
    )


def verify(
    skill_name: str, target_dir: str | Path, package: str | None = None
) -> SkillResult:
    """重算目标目录 content_sha256 并与 metadata 记录比对。

    `package`（P3.3 W2）：以哪个包的 ``resources/skills/<name>`` 为参照（缺省 = forge 自己）。

    读路径状态：``ok`` / ``invalid``（含差异详情）/ ``unavailable``（读故障）。
    同时交叉校验 metadata 自洽性（``skill_name`` 一致、``files`` 与实际源文件数一致）。
    目标内含 ``skill-index.json`` 时另做**结构校验**（格式规范 v1）：
    不符 → ``invalid`` + ``diff.skill_index_mismatch``。
    """

    name = validate_skill_name(skill_name)
    dest = Path(target_dir).expanduser() / name
    meta_path = dest / SKILL_META_FILENAME

    try:
        dest_is_dir = dest.is_dir()
        meta_is_file = meta_path.is_file()
    except OSError as exc:
        return _result_from_error(
            _as_io_error(exc, operation="stat_target", path=dest, status="unavailable"),
            name,
            dest,
        )

    if not dest_is_dir:
        return SkillResult(
            status="invalid",
            result={"skill_name": name, "target": str(dest)},
            error=error_payload(
                ErrorCode.file_not_found,
                f"目标目录不存在：{dest}",
                {"target": str(dest)},
            ),
        )
    if not meta_is_file:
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
        # utf-8-sig：容忍被外部工具加 BOM 的 metadata（Windows 编辑器常见）
        metadata = json.loads(meta_path.read_text(encoding="utf-8-sig"))
    except OSError as exc:
        return _result_from_error(
            _as_io_error(
                exc, operation="read_metadata", path=meta_path, status="unavailable"
            ),
            name,
            dest,
        )
    except ValueError as exc:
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

    # 交叉校验 1：metadata 记录的 skill_name 必须精确等于查询名
    recorded_name = metadata.get("skill_name")
    if recorded_name != name:
        return SkillResult(
            status="invalid",
            result={
                "skill_name": name,
                "target": str(dest),
                "recorded_skill_name": recorded_name,
            },
            error=error_payload(
                ErrorCode.id_conflict,
                f"注入元数据 skill_name 不匹配：记录 {recorded_name!r} / 查询 {name!r}",
                {
                    "field": "skill_name",
                    "expected": name,
                    "recorded": recorded_name,
                },
            ),
        )

    recorded = metadata.get("content_sha256")
    recorded_files = metadata.get("files")

    source_entries: list[tuple[str, bytes]] | None = None
    source_digest: str | None = None
    source_error: dict[str, Any] | None = None
    try:
        source_entries = collect_source_entries(name, status="unavailable", package=package)
        source_digest = content_sha256_of(source_entries)
    except ForgeError as exc:
        source_error = exc.to_dict()

    try:
        actual_entries = collect_target_entries(target_dir, name, status="unavailable")
    except ForgeError as exc:
        return _result_from_error(exc, name, dest)

    actual = content_sha256_of(actual_entries)

    # 格式规范 v1：索引清单结构校验（无清单即合法；清单字节已含在 content_sha256 内）
    index_report = validate_skill_index(actual_entries, expected_name=name)

    # 交叉校验 2：metadata.files 必须等于实际源文件数（源不可读时退回记录值）
    expected_files = len(source_entries) if source_entries is not None else recorded_files
    metadata_mismatch: dict[str, Any] = {}
    if (
        recorded_files is not None
        and expected_files is not None
        and recorded_files != expected_files
    ):
        metadata_mismatch["files"] = {
            "recorded": recorded_files,
            "expected": expected_files,
        }

    if actual == recorded and not metadata_mismatch and index_report.ok:
        return SkillResult(
            status="ok",
            result={
                "skill_name": name,
                "target": str(dest),
                "content_sha256": actual,
                "recorded_sha256": recorded,
                "files": len(actual_entries),
                "source_sha256": source_digest,
                "injected_at": metadata.get("injected_at"),
                "verified_at": iso_now(),
                "skill_index": {
                    "present": index_report.present,
                    "topic_count": index_report.topic_count,
                },
            },
        )

    # 不一致：以包内源为参照给出差异详情（同时暴露源侧漂移）
    diff: dict[str, Any]
    if source_entries is not None:
        diff = _diff_entries(source_entries, actual_entries)
    else:
        diff = {
            "missing": [],
            "extra": [],
            "hash_mismatch": [],
            "source_error": source_error,
        }
    if metadata_mismatch:
        diff["metadata_mismatch"] = metadata_mismatch
    if index_report.problems:
        diff["skill_index_mismatch"] = list(index_report.problems)

    # 错误码与消息：索引结构问题最具可操作性，优先诊断（哈希差异仍在 result 里可见）
    error_code = ErrorCode.object_corrupt
    if index_report.problems:
        error_code = _index_error_code(index_report)
        message = _index_message(index_report)
    elif actual != recorded:
        message = f"content_sha256 不一致：记录 {recorded} / 实际 {actual}"
    else:
        message = (
            "注入元数据自相矛盾：files 记录 "
            f"{metadata_mismatch['files']['recorded']} / 实际 "
            f"{metadata_mismatch['files']['expected']}"
        )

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
            "skill_index": index_report.to_dict(),
            "verified_at": iso_now(),
        },
        error=error_payload(
            error_code,
            message,
            {"target": str(dest), "diff": diff},
        ),
    )
