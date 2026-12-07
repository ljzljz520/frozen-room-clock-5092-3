"""积压事件来源的独立参照。

GUI、引擎和测试都从这里取标识，避免各处硬编码字符串，
也保证“缓存次序不得冒充游戏因果”——来源是事件的固有属性，与它在队列中的位置无关。
"""

from enum import Enum


class BacklogSource(Enum):
    INTERNAL_FREEZE = "冻结内部"
    CROSS_DOMAIN = "跨域来信"
    EXTERNAL_OPERATOR = "外部投递"

    @property
    def label(self) -> str:
        return self.value


# 供画面与文档引用的稳定代号（不随中文文案变化）
SOURCE_CODES = {
    BacklogSource.INTERNAL_FREEZE: "INTERNAL_FREEZE",
    BacklogSource.CROSS_DOMAIN: "CROSS_DOMAIN",
    BacklogSource.EXTERNAL_OPERATOR: "EXTERNAL_OPERATOR",
}


def source_code(source: BacklogSource) -> str:
    return SOURCE_CODES[source]
