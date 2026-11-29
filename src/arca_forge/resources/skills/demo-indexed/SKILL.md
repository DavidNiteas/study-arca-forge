# demo-indexed

带 topic 树与索引清单的示例 skill（skill 内容格式 v1 的**参照实现**，规范见
`docs/skill-format-v1.md`）。

- 入口：本文件（人类 + 代理都可读的导航页，回答「先读哪个 topic」）
- topic 树：`topics/`
- 索引清单：`skill-index.json`（`forge.skill-index/1`；可选件，本示例带它）
- 哈希：与其它 skill 同一套 `content_sha256`（索引清单是普通文件，字节已计入；
  不设第二套哈希）

## 先选你的入口

| 你的问题 | 读哪个 |
|---|---|
| 这套 skill 的文件怎么摆、索引清单长什么样 | `topics/overview.md` |
| 只想确认索引与文件是否对得上 | `topics/checklist.md` |

代理取用纪律：先看本页 → 只按 `skill-index.json` 的 `path` 打开需要的 topic，
不要遍历整棵树（渐进披露）。
