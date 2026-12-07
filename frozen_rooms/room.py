"""冻结房间实体。

FrozenRoom 只描述物理状态（冻结/暂停、盒盖、铃与铃舌、身份）；
MailableFrozenRoom 在此之上增加收信能力：积压、死信、实体采用时间记录。
"""

from dataclasses import dataclass, field
from enum import Enum

from .models import DeadLetter, EventKind, MailEnvelope
from .sources import BacklogSource


class RoomState(Enum):
    RUNNING = "运行中"
    FROZEN = "已冻结"
    PAUSED = "已暂停"


class InterventionError(RuntimeError):
    """盒盖封住后仍试图干预房间。"""


@dataclass
class AppliedEvent:
    event_id: str
    kind: EventKind
    sent_tick: int
    adopted_tick: int
    payload: dict = field(default_factory=dict)


class FrozenRoom:
    """不可收信的纯物理房间，供独立断言使用。"""

    def __init__(self, room_id: str, domain: str = "room-domain"):
        self.id = room_id
        self.domain = domain
        self.state = RoomState.RUNNING
        self.sealed = False
        self.sealed_tick = None
        self.registered = True
        self.deregistered_tick = None
        # 铃与铃舌：铃舌被取走后铃仍在，但摇不响
        self.bell_has_clapper = True
        self.clapper_removed_tick = None
        self.clapper_removed_by = None

    @property
    def frozen(self) -> bool:
        return self.state is RoomState.FROZEN

    def freeze(self, tick: int) -> None:
        self.state = RoomState.FROZEN

    def thaw(self, tick: int) -> None:
        if self.state is RoomState.FROZEN:
            self.state = RoomState.RUNNING

    def pause(self, tick: int) -> None:
        # 暂停是操作者动作：封住的盒子无法干预
        if self.sealed:
            raise InterventionError(f"{self.id} 盒盖已封，无法暂停")
        self.state = RoomState.PAUSED

    def resume(self, tick: int) -> None:
        if self.state is RoomState.PAUSED:
            self.state = RoomState.RUNNING

    def seal_lid(self, tick: int) -> None:
        if self.sealed:
            raise InterventionError(f"{self.id} 盒盖早已封住")
        self.sealed = True
        self.sealed_tick = tick

    def remove_clapper(self, tick: int, by: str = "postman") -> None:
        if self.sealed:
            raise InterventionError(f"{self.id} 盒盖已封，无法取回铃舌")
        if not self.bell_has_clapper:
            raise InterventionError(f"{self.id} 的铃舌已被取走")
        self.bell_has_clapper = False
        self.clapper_removed_tick = tick
        self.clapper_removed_by = by

    def deregister(self, tick: int) -> None:
        self.registered = False
        self.deregistered_tick = tick

    def register(self, tick: int) -> None:
        self.registered = True
        self.deregistered_tick = None


class MailableFrozenRoom(FrozenRoom):
    """可收信的冻结房间：冻结/暂停期间来信进入积压，恢复时按实体状态核定。"""

    def __init__(self, room_id: str, domain: str = "room-domain"):
        super().__init__(room_id, domain)
        self.backlog: list[MailEnvelope] = []
        self.dead_letters: list[DeadLetter] = []
        self.applied: list[AppliedEvent] = []
        # 实际听到的铃声（铃舌在场才会记入）
        self.heard: list[AppliedEvent] = []
        # 被哪枚铃唤醒，以及首次唤醒的时刻；同一事件只生效一次，杜绝互相唤醒
        self.woken_by: dict[str, int] = {}

    def receive(self, envelope: MailEnvelope, now: int) -> str:
        """收件入口，返回处置结果：applied / buffered / dead。

        发送时即按当时的收件状态决定暂存或作废；无效收件者直接进死信，
        不进积压，因此之后身份恢复也不会把它复活。
        """
        if not self.registered:
            self.dead_letters.append(
                DeadLetter(envelope, "无效收件者：对象在冻结前已注销，来信作废", now)
            )
            return "dead"
        if self.state is RoomState.RUNNING:
            self._apply(envelope, now)
            return "applied"
        self.backlog.append(envelope)
        return "buffered"

    def flush_backlog(self, now: int) -> list[AppliedEvent]:
        """解冻/恢复/重试时清空积压。

        排序键是 (可执行时刻, 事件 id)，与信件进入缓存的先后无关——
        缓存次序不得冒充游戏因果。恢复时再次核对身份，失效者转入死信。
        """
        pending = sorted(self.backlog, key=lambda e: (e.execute_tick, e.event_id))
        done: list[AppliedEvent] = []
        survivors: list[MailEnvelope] = []
        applied_ids = {a.event_id for a in self.applied}

        for envelope in pending:
            if envelope.event_id in applied_ids:
                continue
            if not self._dependencies_met(envelope, applied_ids):
                # 前置事件尚未采用：留待下次重试，不丢失也不抢先执行
                survivors.append(envelope)
                continue
            if not self.registered:
                self.dead_letters.append(
                    DeadLetter(
                        envelope,
                        "收件者在冻结期间失去有效身份，恢复时来信作废",
                        now,
                    )
                )
                continue
            self._apply(envelope, now)
            done.append(self.applied[-1])
            applied_ids.add(envelope.event_id)

        # 保留未满足依赖的信件（重试场景），其余已处置
        self.backlog = survivors
        return done

    def _dependencies_met(self, envelope: MailEnvelope, applied_ids: set[str]) -> bool:
        dep = envelope.payload.get("depends_on")
        return dep is None or dep in applied_ids

    def _apply(self, envelope: MailEnvelope, now: int) -> None:
        # 实际采用的时间始终取自当前世界时钟，源时间 sent_tick 原样保留
        adopted = AppliedEvent(
            event_id=envelope.event_id,
            kind=envelope.kind,
            sent_tick=envelope.sent_tick,
            adopted_tick=now,
            payload=dict(envelope.payload),
        )
        self.applied.append(adopted)
        if envelope.kind is EventKind.RING and self.bell_has_clapper:
            self.heard.append(adopted)

    def mark_woken(self, bell_event_id: str, tick: int) -> bool:
        """被另一间房的铃唤醒。同一枚铃只生效一次，返回是否为首次唤醒。"""
        if bell_event_id in self.woken_by:
            return False
        self.woken_by[bell_event_id] = tick
        return True

    def backlog_by_source(self) -> dict[BacklogSource, list[MailEnvelope]]:
        grouped: dict[BacklogSource, list[MailEnvelope]] = {
            source: [] for source in BacklogSource
        }
        for envelope in self.backlog:
            grouped[envelope.source].append(envelope)
        return grouped
