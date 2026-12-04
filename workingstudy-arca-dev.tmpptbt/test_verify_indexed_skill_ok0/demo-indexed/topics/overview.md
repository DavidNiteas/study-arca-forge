# 概览 · skill 目录结构与索引清单

## 目录结构（v1）

```text
<skill-name>/
├── SKILL.md            # 入口（必需）：人类与代理共用，回答「先读哪个 topic」
├── topics/             # 可选：topic 树，一 topic 一文件
│   └── overview.md
└── skill-index.json    # 可选：索引清单（forge.skill-index/1）
```

## 索引清单最小合法形态

```json
{
  "schema": "forge.skill-index/1",
  "skill_name": "demo-indexed",
  "generated": false,
  "topics": [
    {"id": "overview", "title": "概览", "path": "topics/overview.md"}
  ]
}
```

## 三条硬规则

1. `path` 一律是 **POSIX 相对路径**（`/` 分隔），相对 skill 根目录，且必须指向真实存在的文件。
2. `id` 全树唯一，供代理稳定引用（比 path 更短的句柄）。
3. 文件名一律 **NFC 归一化**（Windows NTFS 不做归一化、macOS APFS 会归一化；
   NFC/NFD 并存会跨平台撞名——见 `_dev/ark-refoundation/research/tech-deep-dive.md` §3.2.6）。

## 与哈希的关系

`content_sha256` 覆盖 skill 目录下**全部文件**（按 POSIX relpath 排序后拼接）。
索引清单与 `topics/` 都是普通文件，因此**天然被覆盖**，不需要也不允许另立第二套哈希。
