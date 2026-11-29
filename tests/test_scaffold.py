"""骨架占位测试；P1.0a 施工替换为正式测试套（≥20 项）。"""


def test_scaffold():
    import arca_forge

    assert arca_forge.__version__ == "0.1.0"
    assert arca_forge.PROTOCOL_VERSION == "1"
