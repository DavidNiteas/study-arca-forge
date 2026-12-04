# 对照清单 · 校验索引与文件是否一致

`af skill verify <name> --target <dir>` 会做下列检查；任一不符即 `status=invalid`，
问题逐条落在 `result.diff.skill_index_mismatch`。

| 检查 | 不符时的 `kind` |
|---|---|
| `skill-index.json` 可解析、根是对象、`schema` 正确 | `unparsable` / `not_object` / `schema` |
| `skill_name` 非空且等于被校验的 skill 名 | `skill_name` |
| `topics` 非空数组 | `topics` |
| 每个节点有非空 `id` / `title` / `path` | `missing_id` / `missing_title` / `missing_path` |
| `id` 全树唯一 | `duplicate_id` |
| `path` 指向 skill 目录内真实文件 | `dangling_path` |
| `path` 为 NFC 归一化 | `not_nfc` |
| 可选 `generated` 是布尔、`children` 是数组 | `generated` / `children` |

没有 `skill-index.json` 的 skill 是**合法**的（v1 向后兼容），校验直接跳过本节。
