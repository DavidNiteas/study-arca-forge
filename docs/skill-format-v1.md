# skill 内容格式规范 v1

> 状态：**v1 定稿**（P1.0b，2026-11-29）。适用对象：`study-arca-forge` 包内
> `src/arca_forge/resources/skills/<skill-name>/` 的每一个 skill，以及被注入到目标目录的同名副本。
> 设计权威：`_dev/ark-refoundation/01-目标与设计.md` §2.1 功能 1/3（联合打包 + 渐进式 skill 提示）
> 与 §2.6 L3（回执协议）。实现落点：`arca_forge/skills.py`（`content_sha256` / `inject` / `verify`）。

本规范只管**内容形态**：一个 skill 目录里放什么、怎么命名、怎么被校验。
它不定义命令语义（那是 CLI 面的事），也不定义注入布局（多目标布局属 P1.8）。

## 1. 目录结构

```text
<skill-name>/                     # 目录名 = skill 名（精确大小写，见 §5）
├── SKILL.md                      # 必需：入口文件
├── topics/                       # 可选：topic 树，一 topic 一文件
│   ├── overview.md
│   └── checklist.md
└── skill-index.json              # 可选：索引清单（forge.skill-index/1）
```

| 成分 | 必需 | 作用 |
|---|---|---|
| `SKILL.md` | 是 | 唯一入口。**人类与代理共读**：回答「这套 skill 干什么、先读哪个 topic」 |
| `topics/` | 否 | topic 树。文件即 topic，供代理按需（渐进披露）打开，不做全量预载 |
| `skill-index.json` | 否 | 机器可读索引清单：代理不必遍历目录就能知道有哪些 topic、各自路径 |

设计取向与 `docs/` 体系同构：**入口页写「先选你的入口」**，正文分 topic；
索引只是导航，不是第二份正文。

### 1.1 `SKILL.md`

- 第一行建议 `# <skill-name>`，随后一到三句说明适用范围（给代理判断「要不要用」）。
- 必须含「先读哪个 topic」的指路表：没有索引清单时它是唯一的导航权威。
- 正文使用 UTF-8、LF 换行（跨平台一致；Windows 上禁止写成 CRLF）。

> **规范与实现的差（诚实声明）**：`SKILL.md` 的**存在性校验当前不强制**——
> `af skill verify` 目前只校验注入元数据 + `content_sha256` + （有则）`skill-index.json` 结构，
> 不检查「目录里是否有 SKILL.md」。该校验属刀三的实现跟随批次（与索引生成器同批），
> 在此之前「SKILL.md 必需」是本规范的**约定**，不是自动拦截项。
> 缺 `SKILL.md` 的可见性**分两种**：注入后删除入口文件 → `content_sha256` 与注入记录不符，判 `invalid`（漂移可见）；**但从源头就缺入口文件的技能目前无拦截**（inject/verify 均全绿——复审实测）。彻底拦截等刀三的入口校验。

### 1.2 `topics/`

- 一层目录即可满足 v1；更深层级用 `topics/<子目录>/…` 表达，路径同样是 POSIX 相对路径。
- 一个 topic 一个文件；不做「一个文件多个 topic」的切分。
- 内容颗粒度建议：能被一句「你的问题是什么」选中。

### 1.3 `skill-index.json`

```json
{
  "schema": "forge.skill-index/1",
  "skill_name": "demo-indexed",
  "generated": false,
  "topics": [
    {
      "id": "overview",
      "title": "目录结构与索引清单",
      "path": "topics/overview.md"
    },
    {
      "id": "checklist",
      "title": "校验对照清单",
      "path": "topics/checklist.md"
    }
  ]
}
```

（与参照实现 `demo-indexed` 逐字一致。要表达子主题时，在节点上加 `"children": [ … ]`，
元素形状与顶层 `topics` 的元素相同，递归适用本表全部规则。）

| 字段 | 必需 | 规则 |
|---|---|---|
| `schema` | 是 | 固定 `forge.skill-index/1`；其它值即 `schema_unsupported` |
| `skill_name` | 是 | 非空字符串，且必须等于 skill 目录名（跨名即结构不符） |
| `topics` | 是 | 非空数组，元素为 topic 节点 |
| `generated` | 否 | 布尔。`false` = 人工维护；`true` = 由工具生成（生成器属后续批次） |

topic 节点：

| 字段 | 必需 | 规则 |
|---|---|---|
| `id` | 是 | 非空字符串，**全树唯一**；代理引用 topic 的稳定句柄 |
| `title` | 是 | 非空字符串，给人看的短标题 |
| `path` | 是 | 非空字符串，**POSIX 相对路径**（`/` 分隔），相对 skill 根目录，必须指向真实存在的文件 |
| `children` | 否 | 数组，元素同为 topic 节点（递归同规则） |

约定：`path` 不得越出 skill 根目录（禁用 `..`、盘符、UNC）；
`id` 建议小写短横线风格（与 slug 习惯一致），但不做强制（唯一性由校验保证）。

## 2. NFC 归一化规则（**硬性**）

**skill 目录内所有文件名一律 NFC 归一化**：`skill-index.json` 里出现的每个 `path`
在下发前必须做 `unicodedata.normalize("NFC", path)`，且规范化后不得改变字面量。

理由（实测依据，见 `_dev/ark-refoundation/research/tech-deep-dive.md` §3.2.6）：

- Windows NTFS **不做** Unicode 归一化：`café.txt` 的 NFC 版与 NFD 版在 `iterdir()` 里是**两个不同文件**；
- macOS APFS **会**归一化（NFC/NFD 视为同一名字）。

于是同一个逻辑名在「Windows 上并存、Mac 上撞名」，跨平台必然漂移——而这套 skill 的
宿命就是跨平台分发。因此 v1 直接把归一化钉成规范条款：**写盘前先 NFC，写盘后只认 NFC**。

校验落点：`path` 若非 NFC（`normalize("NFC", path) != path`），`verify` 报
`diff.skill_index_mismatch` 的 `kind="not_nfc"`。分发侧（wheel / 注入）沿用同一约定，
不另设「先 NFD 再转 NFC」的兼容路径——那只会制造一个只在特定平台成立的假兼容。

覆盖范围（诚实声明）：本批 NFC 校验的**强制点**是索引清单里声明的 `path`；
未被清单列出的文件不做逐名 NFC 扫描（它们仍被 `content_sha256` 的字节与路径覆盖，
漂移可见）。把 NFC 强制扩到「目录内全部文件名」属索引生成器批次（第三刀实现跟随）。

## 3. 哈希覆盖：索引树天然进 `content_sha256`

`content_sha256` 的既有定义（`arca_forge/skills.py` 模块文档，P1.0a 定稿，本规范**不改动**）：

1. 收集 skill 目录下**全部文件**（跳过 `__pycache__` 与顶层注入元数据 `.forge-skill.json`）；
2. 按 **POSIX 风格相对路径**排序（区分大小写、`/` 分隔）；
3. 哈希输入 = 依次拼接 `relpath + "\n" + 字节数 + "\n" + 文件字节`，取 SHA-256 裸 64 位小写 hex。

由此可得本规范要明写的一条结论：

> **索引树不需要、也不允许第二套哈希。**
> `skill-index.json` 与 `topics/` 下的每个文件都是 skill 目录里的普通文件，
> 它们的**字节与路径**已经被 `content_sha256` 覆盖，包括节点顺序、`id` 改名、`title` 改写、
> topic 文件增删。任何一项漂移都会让 `content_sha256` 变化，从而被 `af skill verify` 判为 `invalid`。

因此 v1 **不引入**「索引树哈希」「topic 指纹」之类的派生字段——那会在同一个事实
（skill 目录内容）上长出第二个真相，正是 01 §2.1「单一事实源、禁止第二份定义」要防的病。

推论（写给后续批次的实现者）：渐进索引的**生成器**（`skill index` / `skill get` 或
`generated: true` 的自动产出，属第三刀实现跟随）只能写 `skill-index.json` 一个文件；
不得把索引状态另存到别处，也不得在哈希里加入「索引之外的元数据」。

## 4. 向后兼容：无 `skill-index.json` 合法

- **没有 `skill-index.json` 的 skill 是合法的 v1 skill**（P1.0a 的 `hello-forge` 即此类）：
  入口 `SKILL.md` 自带指路表，代理照样能用；`verify` 直接跳过索引校验，状态 `ok`。
- 有清单但结构不符 → `status=invalid`，问题逐条进 `result.diff.skill_index_mismatch`（见 §5）。
- 将来若引入 v2 清单，靠 `schema` 版本号分派（`forge.skill-index/1` 之外的值当下即
  `schema_unsupported`，属**显式拒绝**而非静默降级）。

## 5. 校验契约（`af skill verify`，本批实现）

`verify(skill_name, target_dir)` 在既有校验（重算 `content_sha256` 比对注入元数据、
交叉校验 `skill_name` / `files`）之外，对**含清单的目标目录**追加结构校验。

| 检查项 | 不符时 `kind` |
|---|---|
| 清单可解析（UTF-8，容忍 BOM） | `unparsable` |
| 根是 JSON 对象 | `not_object` |
| `schema == "forge.skill-index/1"` | `schema` |
| `skill_name` 非空且等于被校验的 skill 名 | `skill_name` |
| `topics` 是非空数组 | `topics` |
| 节点有非空 `id` / `title` / `path` | `missing_id` / `missing_title` / `missing_path` |
| `id` 全树唯一 | `duplicate_id` |
| `path` 存在于 skill 目录 | `dangling_path` |
| `path` 为 NFC | `not_nfc` |
| 可选字段形状（`generated` 布尔、`children` 数组） | `generated` / `children` |

回执口径：

- 全部通过 → `status=ok`，`result.skill_index = {"present": true, "topic_count": n}`；
  无清单时 `{"present": false, "topic_count": 0}`。
- 有不符 → `status=invalid`；`result.diff.skill_index_mismatch` = 问题数组（每条含 `kind` / `detail`）；
  `error.code`：schema 级问题（`unparsable` / `not_object` / `schema`）→ `schema_unsupported`，
  其余 → `object_corrupt`；`error.message` 汇总问题数与首项。
- **退出码后果**：`schema_unsupported` 属调用组 → `af` 退出码 **3**；`object_corrupt` 属存储/损坏组
  → 退出码 **4**。两者都意味着 `status=invalid`，`invalid` 本身不带这一区别，宿主/脚本除退出码外
  应同时看 `error.code`。
- 索引问题与会话哈希差异同时存在时，**索引问题优先决定 `error.code` 与消息**
  （它更具可操作性）；哈希两侧数值仍完整保留在 `result.recorded_sha256` / `actual_sha256` 里。

skill 名本身仍按 P1.0a 规则**精确大小写**匹配（Windows 大小写不敏感 FS 下不许静默命中变体）；
该规则同样适用于清单内的 `skill_name`。

`SKILL.md` 存在性校验**当前不强制**（见 §1.1 的差声明）；本表是 `verify` 对 `skill-index.json` 执行的全部结构校验项——`verify` 另对**注入元数据**做结构/自洽校验（schema、`skill_name`、`files` 计数，见 §5 之外），不在本表。

## 6. 参照实现与测试

- 参照 skill：`src/arca_forge/resources/skills/demo-indexed/`（`SKILL.md` + `topics/` × 2 + `skill-index.json`）；
  可 `af skill inject demo-indexed --target <dir>` 后 `af skill verify demo-indexed --target <dir>` 自验。
- 最小 skill（无清单）：`src/arca_forge/resources/skills/hello-forge/`。
- 回归用例见 `tests/test_skills.py`（索引节）与 `tests/test_cli.py`。

## 7. 包外来源（`--from <package>`，P3.3 W2）

规范适用于**任何包**的 `resources/skills/`，不只 forge 自己：`af skill list|inject|verify`
都有 `--from <package>`（Python 包名），forge 用 `importlib.resources` 读该包的
`resources/skills/<skill-name>/`。

- 缺省（不给 `--from`）= 读 forge 自己的 `resources/skills/`（行为不变，向后兼容）。
- 注入元数据 `.forge-skill.json` 新增 `package` 字段，记录这批字节的来源包。
- 分层口径：forge 只做原语（读/写/校验），**不复制**业务包内容；业务 skill 仍住在
  业务包里（如 `study_arca/src/study_arca/resources/skills/`）。
