"""skill 原语测试：资源读取 / content_sha256 / inject / verify / list。

测试通过 ``importlib.resources`` 访问真实包内 hello-forge skill（不触碰源码树路径拼接）。
"""

import hashlib
import json

import pytest

from arca_forge.protocol import ForgeError
from arca_forge.skills import (
    SKILL_INDEX_FILENAME,
    SKILL_META_FILENAME,
    SKILL_META_SCHEMA,
    collect_source_entries,
    compute_content_sha256,
    content_sha256_of,
    inject,
    list_skills,
    skill_source,
    validate_skill_index,
    validate_skill_name,
    verify,
)

SKILL = "hello-forge"
INDEXED = "demo-indexed"


def _manual_content_sha256(name: str) -> str:
    """独立实现的参照算法（手写递归 + 排序 + 拼接），用于交叉验证。"""

    collected: list[tuple[str, bytes]] = []

    def walk(node, prefix: str) -> None:
        for child in node.iterdir():
            rel = f"{prefix}/{child.name}" if prefix else child.name
            if child.is_dir():
                walk(child, rel)
            elif child.name != SKILL_META_FILENAME:
                collected.append((rel, child.read_bytes()))

    walk(skill_source(name), "")
    collected.sort(key=lambda pair: pair[0])

    digest = hashlib.sha256()
    for rel, data in collected:
        digest.update(rel.encode("utf-8"))
        digest.update(b"\n")
        digest.update(str(len(data)).encode("ascii"))
        digest.update(b"\n")
        digest.update(data)
    return digest.hexdigest()


# ---------------------------------------------------------------------------
# 列举与哈希
# ---------------------------------------------------------------------------


def test_list_skills_includes_hello_forge():
    items = list_skills()
    names = [item["name"] for item in items]

    assert SKILL in names
    entry = next(item for item in items if item["name"] == SKILL)
    assert entry["files"] >= 1
    assert len(entry["content_sha256"]) == 64
    assert entry["content_sha256"] == compute_content_sha256(SKILL)


def test_content_sha256_deterministic():
    first = compute_content_sha256(SKILL)
    second = compute_content_sha256(SKILL)

    assert first == second
    assert len(first) == 64
    assert first == first.lower()
    assert set(first) <= set("0123456789abcdef")


def test_content_sha256_matches_manual_recomputation():
    # 双实现交叉（X5）：本模块算法 vs 测试内独立手写递归
    assert compute_content_sha256(SKILL) == _manual_content_sha256(SKILL)


def test_content_sha256_sensitive_to_bytes_and_path():
    entries = [("a.md", b"x\n")]
    assert content_sha256_of(entries) != content_sha256_of([("a.md", b"x\r\n")])
    assert content_sha256_of(entries) != content_sha256_of([("b.md", b"x\n")])
    # 顺序无关（按 relpath 排序）
    two = [("a.md", b"1"), ("b.md", b"2")]
    assert content_sha256_of(two) == content_sha256_of(list(reversed(two)))


# ---------------------------------------------------------------------------
# 注入
# ---------------------------------------------------------------------------


def test_inject_fresh(tmp_path):
    result = inject(SKILL, tmp_path)

    assert result.status == "committed"
    assert result.error is None

    dest = tmp_path / SKILL
    assert (dest / "SKILL.md").is_file()

    metadata_file = dest / SKILL_META_FILENAME
    assert metadata_file.is_file()
    metadata = json.loads(metadata_file.read_text(encoding="utf-8"))

    assert metadata["schema"] == SKILL_META_SCHEMA == "forge.skill-meta/1"
    assert metadata["tool"] == "study-arca-forge"
    assert metadata["skill_name"] == SKILL
    assert metadata["package"] == "arca_forge"
    assert metadata["protocol_version"] == "1"
    assert metadata["content_sha256"] == compute_content_sha256(SKILL)
    assert metadata["content_sha256"] == result.result["content_sha256"]
    assert metadata["files"] == result.result["files"] >= 1
    assert metadata["injected_at"]
    assert result.result["overwritten"] is False


# ---------------------------------------------------------------------------
# --from <package>（P3.3 W2：forge 原语读业务包 resources/skills）
# ---------------------------------------------------------------------------


def _make_fake_package(root, package: str, skill: str, text: str):
    pkg = root / package
    (pkg / "resources" / "skills" / skill).mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "resources" / "skills" / skill / "SKILL.md").write_text(
        text, encoding="utf-8", newline="\n"
    )
    return pkg


def test_from_package_reads_other_package(tmp_path, monkeypatch):
    source_root = tmp_path / "src"
    _make_fake_package(source_root, "fakebusiness", "demo-skill", "# demo-skill\n")
    monkeypatch.syspath_prepend(str(source_root))

    result = inject("demo-skill", tmp_path / "target", package="fakebusiness")

    assert result.status == "committed", result.to_dict()
    assert result.result["package"] == "fakebusiness"
    assert (tmp_path / "target" / "demo-skill" / "SKILL.md").is_file()
    checked = verify("demo-skill", tmp_path / "target", package="fakebusiness")
    assert checked.status == "ok", checked.to_dict()


def test_from_package_default_stays_forge(tmp_path):
    # 无 --from 时行为不变：仍读 forge 自己的 hello-forge
    result = inject(SKILL, tmp_path)
    assert result.status == "committed"
    assert result.result["package"] == "arca_forge"


def test_from_unknown_package_is_usage_error(tmp_path):
    with pytest.raises(ForgeError) as caught:
        inject(SKILL, tmp_path, package="no-such-package-xyz")
    assert caught.value.code == "usage_error"


def test_from_package_missing_skill_reports_package(tmp_path, monkeypatch):
    source_root = tmp_path / "src"
    _make_fake_package(source_root, "fakebusiness2", "only-skill", "# only\n")
    monkeypatch.syspath_prepend(str(source_root))
    with pytest.raises(ForgeError) as caught:
        inject("not-there", tmp_path / "target", package="fakebusiness2")
    assert caught.value.code == "file_not_found"
    assert caught.value.details.get("package") == "fakebusiness2"


def test_list_skills_from_package(tmp_path, monkeypatch):
    source_root = tmp_path / "src"
    _make_fake_package(source_root, "fakebusiness3", "one-skill", "# one\n")
    monkeypatch.syspath_prepend(str(source_root))
    items = list_skills("fakebusiness3")
    assert [item["name"] for item in items] == ["one-skill"]


def test_inject_existing_without_force_rejected(tmp_path):
    assert inject(SKILL, tmp_path).status == "committed"

    result = inject(SKILL, tmp_path)

    assert result.status == "rejected"
    assert result.error is not None
    assert result.error["code"] == "target_not_empty"
    assert result.error["details"]["target"].endswith(SKILL)


def test_inject_force_overwrites(tmp_path):
    inject(SKILL, tmp_path)
    dest = tmp_path / SKILL
    (dest / "SKILL.md").write_text("tampered\n", encoding="utf-8", newline="\n")
    stray = dest / "stray.txt"
    stray.write_text("leftover\n", encoding="utf-8", newline="\n")

    result = inject(SKILL, tmp_path, force=True)

    assert result.status == "committed"
    assert result.result["overwritten"] is True
    assert not stray.exists(), "force 覆盖必须清掉残留文件"
    assert verify(SKILL, tmp_path).status == "ok"


def test_inject_writes_bytes_verbatim_no_crlf(tmp_path):
    inject(SKILL, tmp_path)
    dest = tmp_path / SKILL

    metadata_bytes = (dest / SKILL_META_FILENAME).read_bytes()
    assert b"\r" not in metadata_bytes, "metadata 必须 LF（Windows 默认 CRLF 会漂移）"

    for relpath, data in collect_source_entries(SKILL):
        assert (dest / relpath).read_bytes() == data


def test_inject_unknown_skill_raises(tmp_path):
    with pytest.raises(ForgeError) as info:
        inject("no-such-skill", tmp_path)

    assert info.value.code == "file_not_found"


# ---------------------------------------------------------------------------
# 校验
# ---------------------------------------------------------------------------


def test_verify_ok(tmp_path):
    inject(SKILL, tmp_path)

    result = verify(SKILL, tmp_path)

    assert result.status == "ok"
    assert result.error is None
    assert result.result["content_sha256"] == result.result["recorded_sha256"]
    assert result.result["files"] >= 1


def test_verify_tampered_file(tmp_path):
    inject(SKILL, tmp_path)
    (tmp_path / SKILL / "SKILL.md").write_text("hacked\n", encoding="utf-8", newline="\n")

    result = verify(SKILL, tmp_path)

    assert result.status == "invalid"
    assert result.error is not None
    assert result.error["code"] == "object_corrupt"
    assert result.result["recorded_sha256"] != result.result["actual_sha256"]
    assert result.result["diff"]["hash_mismatch"] == ["SKILL.md"]


def test_verify_missing_file(tmp_path):
    inject(SKILL, tmp_path)
    (tmp_path / SKILL / "SKILL.md").unlink()

    result = verify(SKILL, tmp_path)

    assert result.status == "invalid"
    assert result.result["diff"]["missing"] == ["SKILL.md"]
    assert result.result["diff"]["extra"] == []


def test_verify_extra_file(tmp_path):
    inject(SKILL, tmp_path)
    (tmp_path / SKILL / "added.md").write_text("extra\n", encoding="utf-8", newline="\n")

    result = verify(SKILL, tmp_path)

    assert result.status == "invalid"
    assert result.result["diff"]["extra"] == ["added.md"]


def test_verify_missing_metadata(tmp_path):
    inject(SKILL, tmp_path)
    (tmp_path / SKILL / SKILL_META_FILENAME).unlink()

    result = verify(SKILL, tmp_path)

    assert result.status == "invalid"
    assert result.error["code"] == "file_not_found"


def test_verify_missing_target(tmp_path):
    result = verify(SKILL, tmp_path)

    assert result.status == "invalid"
    assert result.error["code"] == "file_not_found"


def test_verify_unsupported_metadata_schema(tmp_path):
    inject(SKILL, tmp_path)
    metadata_file = tmp_path / SKILL / SKILL_META_FILENAME
    metadata = json.loads(metadata_file.read_text(encoding="utf-8"))
    metadata["schema"] = "forge.skill-meta/999"
    metadata_file.write_text(json.dumps(metadata), encoding="utf-8", newline="\n")

    result = verify(SKILL, tmp_path)

    assert result.status == "invalid"
    assert result.error["code"] == "schema_unsupported"


# ---------------------------------------------------------------------------
# 名字校验
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad", ["", "   ", ".", "..", "../x", "a/b", "a\\b", "c:name"])
def test_skill_name_validation_rejects_bad(bad):
    with pytest.raises(ForgeError) as info:
        validate_skill_name(bad)
    assert info.value.code == "usage_error"


def test_skill_name_validation_strips():
    assert validate_skill_name("  hello-forge  ") == "hello-forge"


# ---------------------------------------------------------------------------
# 返修 · 缺陷 B：skill 名必须精确大小写匹配
# ---------------------------------------------------------------------------


def test_skill_source_case_mismatch_reports_candidates():
    with pytest.raises(ForgeError) as info:
        skill_source(SKILL.upper())

    assert info.value.code == "usage_error"
    assert info.value.details["candidates"] == [SKILL]
    assert SKILL.upper() in info.value.message


def test_inject_case_variant_name_rejected_by_source_lookup(tmp_path):
    """大小写变体**名字**在源侧即被拒绝（usage_error + candidates），不会走到目标既存判定。"""

    assert inject(SKILL, tmp_path).status == "committed"

    with pytest.raises(ForgeError) as info:
        inject(SKILL.upper(), tmp_path)

    assert info.value.code == "usage_error"
    assert info.value.details["candidates"] == [SKILL]


def test_inject_case_variant_target_dir_is_treated_as_existing(tmp_path):
    """目标里存在大小写变体目录 → 视为既存并拦截（安全不变量，经理裁定 2026-11-29）。

    Windows 大小写不敏感 FS 下 ``HELLO-FORGE/`` 与 ``hello-forge/`` 是同一物理目录：
    若不拦截，无 --force 的重复注入会绕过 F2 不变量、静默覆盖用户手改内容。
    """

    (tmp_path / SKILL.upper()).mkdir()

    result = inject(SKILL, tmp_path)

    assert result.status == "rejected"
    assert result.error is not None
    assert result.error["code"] == "target_not_empty"
    assert result.error["details"]["case_variant"] is True
    assert result.result["case_variant"] is True
    assert result.warnings, "case_variant 命中应给出警示"
    # 未 force：目标内容不得被改动
    assert not (tmp_path / SKILL.upper() / "SKILL.md").exists()


def test_inject_force_overwrites_case_variant_target_dir(tmp_path):
    """变体目录 + --force：覆盖成功，overwritten 反映物理事实（true）+ case_variant 提示。"""

    variant_dir = tmp_path / SKILL.upper()
    variant_dir.mkdir()
    (variant_dir / "SKILL.md").write_text("user edit\n", encoding="utf-8", newline="\n")

    result = inject(SKILL, tmp_path, force=True)

    assert result.status == "committed"
    assert result.result["overwritten"] is True
    assert result.result["case_variant"] is True
    assert result.warnings, "case_variant 命中应给出警示"
    # 物理上仍是一个目录：精确名可解析、内容已按包内源重写、verify 通过
    assert verify(SKILL, tmp_path).status == "ok"
    assert (tmp_path / SKILL / "SKILL.md").read_bytes() == (
        skill_source(SKILL).joinpath("SKILL.md").read_bytes()
    )


# ---------------------------------------------------------------------------
# 返修 · 缺陷 A：I/O 故障必须收敛为协议 io_error（不抛裸 OSError）
# ---------------------------------------------------------------------------


def test_inject_target_is_existing_file_raises_io_error(tmp_path):
    (tmp_path / SKILL).write_text("occupied\n", encoding="utf-8", newline="\n")

    with pytest.raises(ForgeError) as info:
        inject(SKILL, tmp_path)

    assert info.value.code == "io_error"
    assert info.value.status == "rejected"
    assert info.value.details["kind"] == "not_a_directory"


def test_inject_write_oserror_becomes_io_error(tmp_path, monkeypatch):
    from arca_forge import skills as skills_mod

    def boom(dest, entries):
        raise OSError("disk full")

    monkeypatch.setattr(skills_mod, "_write_entries", boom)

    with pytest.raises(ForgeError) as info:
        inject(SKILL, tmp_path)

    assert info.value.code == "io_error"
    assert info.value.status == "rejected"
    assert info.value.details["operation"] == "write_skill"
    assert info.value.details["os_error"] == "OSError"


def test_verify_read_oserror_becomes_io_error_result(tmp_path, monkeypatch):
    import pathlib

    inject(SKILL, tmp_path)

    def boom(self):
        raise OSError("permission denied")

    monkeypatch.setattr(pathlib.Path, "read_bytes", boom)

    result = verify(SKILL, tmp_path)

    assert result.status in {"invalid", "unavailable"}
    assert result.error is not None
    assert result.error["code"] == "io_error"


# ---------------------------------------------------------------------------
# 返修 · P3-D：metadata 交叉校验（skill_name / files）
# ---------------------------------------------------------------------------


def _rewrite_metadata(tmp_path, **overrides):
    meta_path = tmp_path / SKILL / SKILL_META_FILENAME
    metadata = json.loads(meta_path.read_text(encoding="utf-8"))
    metadata.update(overrides)
    meta_path.write_text(json.dumps(metadata), encoding="utf-8", newline="\n")
    return meta_path


def test_verify_metadata_skill_name_mismatch(tmp_path):
    inject(SKILL, tmp_path)
    _rewrite_metadata(tmp_path, skill_name="other-skill")

    result = verify(SKILL, tmp_path)

    assert result.status == "invalid"
    assert result.error["code"] == "id_conflict"
    assert result.error["details"]["field"] == "skill_name"
    assert result.error["details"]["recorded"] == "other-skill"
    assert result.result["recorded_skill_name"] == "other-skill"


def test_verify_metadata_files_count_mismatch(tmp_path):
    inject(SKILL, tmp_path)
    expected = len(collect_source_entries(SKILL))
    _rewrite_metadata(tmp_path, files=expected + 5)

    result = verify(SKILL, tmp_path)

    assert result.status == "invalid"
    assert result.result["diff"]["metadata_mismatch"]["files"] == {
        "recorded": expected + 5,
        "expected": expected,
    }
    assert result.result["diff"]["missing"] == []
    assert result.result["diff"]["extra"] == []
    assert result.result["diff"]["hash_mismatch"] == []


# ---------------------------------------------------------------------------
# 返修 · P3-F：metadata 带 BOM 仍可解析
# ---------------------------------------------------------------------------


def test_verify_metadata_with_bom_parses(tmp_path):
    inject(SKILL, tmp_path)
    meta_path = tmp_path / SKILL / SKILL_META_FILENAME
    meta_path.write_bytes(b"\xef\xbb\xbf" + meta_path.read_bytes())

    result = verify(SKILL, tmp_path)

    assert result.status == "ok"
    assert result.error is None


# ---------------------------------------------------------------------------
# 格式规范 v1：skill-index.json 结构校验（docs/skill-format-v1.md）
# ---------------------------------------------------------------------------


def _rewrite_index(tmp_path, payload) -> None:
    path = tmp_path / INDEXED / SKILL_INDEX_FILENAME
    path.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
        newline="\n",
    )


def _load_index(tmp_path) -> dict:
    path = tmp_path / INDEXED / SKILL_INDEX_FILENAME
    return json.loads(path.read_text(encoding="utf-8"))


def test_verify_indexed_skill_ok(tmp_path):
    assert inject(INDEXED, tmp_path).status == "committed"

    result = verify(INDEXED, tmp_path)

    assert result.status == "ok"
    assert result.error is None
    assert result.result["skill_index"] == {"present": True, "topic_count": 2}
    assert (tmp_path / INDEXED / "topics" / "overview.md").is_file()


def test_skill_without_index_is_valid(tmp_path):
    """向后兼容：无 skill-index.json 的 skill 合法（hello-forge 即此类）。"""

    assert inject(SKILL, tmp_path).status == "committed"

    result = verify(SKILL, tmp_path)

    assert result.status == "ok"
    assert result.result["skill_index"] == {"present": False, "topic_count": 0}
    assert not (tmp_path / SKILL / SKILL_INDEX_FILENAME).exists()


def test_verify_index_bad_schema(tmp_path):
    inject(INDEXED, tmp_path)
    payload = _load_index(tmp_path)
    payload["schema"] = "forge.skill-index/999"
    _rewrite_index(tmp_path, payload)

    result = verify(INDEXED, tmp_path)

    assert result.status == "invalid"
    assert result.error["code"] == "schema_unsupported"
    problems = result.result["diff"]["skill_index_mismatch"]
    assert [item["kind"] for item in problems] == ["schema"]


def test_verify_index_dangling_path(tmp_path):
    inject(INDEXED, tmp_path)
    payload = _load_index(tmp_path)
    payload["topics"][1]["path"] = "topics/missing.md"
    _rewrite_index(tmp_path, payload)

    result = verify(INDEXED, tmp_path)

    assert result.status == "invalid"
    assert result.error["code"] == "object_corrupt"
    problems = result.result["diff"]["skill_index_mismatch"]
    assert [item["kind"] for item in problems] == ["dangling_path"]
    assert problems[0]["path"] == "topics/missing.md"


def test_verify_index_missing_id(tmp_path):
    inject(INDEXED, tmp_path)
    payload = _load_index(tmp_path)
    del payload["topics"][0]["id"]
    _rewrite_index(tmp_path, payload)

    result = verify(INDEXED, tmp_path)

    assert result.status == "invalid"
    assert result.error["code"] == "object_corrupt"
    problems = result.result["diff"]["skill_index_mismatch"]
    assert [item["kind"] for item in problems] == ["missing_id"]
    assert problems[0]["where"] == "topics[0]"


def test_index_file_bytes_are_covered_by_content_sha256(tmp_path):
    """索引清单是普通文件：字节漂移即哈希漂移（证明不需要第二套哈希）。"""

    inject(INDEXED, tmp_path)
    path = tmp_path / INDEXED / SKILL_INDEX_FILENAME
    original = path.read_bytes()
    # 只在 JSON 里加一个空白：结构完全等价，仅字节变化
    path.write_bytes(original.replace(b'"generated": false', b'"generated": false '))

    result = verify(INDEXED, tmp_path)

    assert result.status == "invalid"
    assert result.result["diff"]["hash_mismatch"] == [SKILL_INDEX_FILENAME]


def test_validate_skill_index_nfc_rule():
    """path 未做 NFC 归一化 → not_nfc（tech-deep-dive §3.2.6 的规范落点）。"""

    nfd_path = "topics/cafe\u0301.md"
    nfc_path = "topics/caf\u00e9.md"

    def entries_for(path_text: str):
        payload = {
            "schema": "forge.skill-index/1",
            "skill_name": INDEXED,
            "topics": [{"id": "a", "title": "A", "path": path_text}],
        }
        return [
            (SKILL_INDEX_FILENAME, json.dumps(payload).encode("utf-8")),
            (path_text, b"# a\n"),
        ]

    nfd_report = validate_skill_index(entries_for(nfd_path), expected_name=INDEXED)
    nfc_report = validate_skill_index(entries_for(nfc_path), expected_name=INDEXED)

    assert nfd_report.present is True
    assert [item["kind"] for item in nfd_report.problems] == ["not_nfc"]
    assert nfc_report.ok is True
    assert nfc_report.problems == ()
