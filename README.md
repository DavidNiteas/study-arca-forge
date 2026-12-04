# study-arca-forge

Study Arca 家族 agent 集成运行时（形态层）。

- `forge.cli-receipt/1`：家族统一 CLI 回执协议（envelope/状态词表/错误码/退出码映射）
- skill 打包 / 注入 / 校验原语（单一事实源三投影的承载机制）
- MCP 桥（自 typer 命令面派生，stdio 先行；`af mcp serve`）
- skill 内容格式规范 v1：`docs/skill-format-v1.md`（入口 + topic 树 + 可选索引清单）

安装与使用：

```powershell
pip install study-arca-forge
af --help
```

本库不认识调研/复盘/报告等业务语义——那是 `study-arca` 的事（`pip install study-arca`
一并获得三件套）。设计契约与实现细节见 `docs/`；开发仓中的工单与设计路线不随本包发布。
