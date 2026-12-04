"""arca_forge · Study Arca 家族 agent 集成运行时。

职责（01 §2.1）：协议词表（forge.cli-receipt/1）、skill 打包/注入/校验原语、
typer 封装（退出码映射）、MCP 桥（后续批次）。不承载任何业务语义。
"""

__version__ = "1.0.1"

#: 家族 CLI 回执协议主版本（forge.cli-receipt/1）
PROTOCOL_VERSION = "1"

#: 本工具在回执 envelope 中的身份
TOOL_ID = "study-arca-forge"
