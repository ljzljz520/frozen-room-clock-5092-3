"""领域模型：信件（跨域事件）、死信与事件类型。"""

from dataclasses import dataclass, field
from enum import Enum

from .sources import BacklogSource


class EventKind(Enum):
    RING = "ring"              # 摇铃：尝试唤醒另一间房
    WAKE = "wake"              # 唤醒本房
    CUSTOM = "custom"          # 普通自定义事件
    DEPENDS = "depends"        # 依赖前一事件的事件


@dataclass(frozen=True)
class MailEnvelope:
    """一封可投递的信 / 一个跨域事件。

    sent_tick      发送时（世界时钟读数），恢复后原样保留
    execute_tick   可执行时刻（解冻/恢复时实际采用的时间，由引擎按实体状态核定）
    recipient      收件房间 id
    sender         来源房间 id 或操作者标记
    kind           事件类型
    source         积压来源（独立参照，见 sources.py）
    payload        事件负载；依赖事件用 payload['depends_on'] 指向前置事件 id
    event_id       稳定标识
    domain         发件域；与收件房不同域即为跨域来信
    """

    event_id: str
    sender: str
    recipient: str
    kind: EventKind
    sent_tick: int
    execute_tick: int
    source: BacklogSource
    domain: str = "default"
    payload: dict = field(default_factory=dict)

    def with_execute_tick(self, tick: int) -> "MailEnvelope":
        # 信件不可变：核定可执行时刻时返回副本，源时间 sent_tick 保持不变
        return MailEnvelope(
            event_id=self.event_id,
            sender=self.sender,
            recipient=self.recipient,
            kind=self.kind,
            sent_tick=self.sent_tick,
            execute_tick=tick,
            source=self.source,
            domain=self.domain,
            payload=dict(self.payload),
        )


@dataclass(frozen=True)
class DeadLetter:
    """被丢弃的来信及丢弃原因。恢复后可查询。"""

    envelope: MailEnvelope
    reason: str
    discarded_tick: int
