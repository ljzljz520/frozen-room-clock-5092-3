"""世界引擎：驱动时钟、跨域来信、两房铃响与解冻核定。"""

from dataclasses import dataclass

from .clock import WorldClock
from .models import EventKind, MailEnvelope
from .room import MailableFrozenRoom, RoomState
from .sources import BacklogSource, source_code


@dataclass
class DeliveryRecord:
    envelope: MailEnvelope
    verdict: str          # applied / buffered / dead / blocked
    note: str = ""


class WorldEngine:
    def __init__(self, room_a_id: str = "甲房", room_b_id: str = "乙房"):
        self.clock = WorldClock()
        self.rooms: dict[str, MailableFrozenRoom] = {
            room_a_id: MailableFrozenRoom(room_a_id, domain="domain-A"),
            room_b_id: MailableFrozenRoom(room_b_id, domain="domain-B"),
        }
        self.room_ids = (room_a_id, room_b_id)
        self.log: list[DeliveryRecord] = []

    @property
    def now(self) -> int:
        return self.clock.now

    def room(self, room_id: str) -> MailableFrozenRoom:
        return self.rooms[room_id]

    def other(self, room_id: str) -> MailableFrozenRoom:
        a, b = self.room_ids
        return self.rooms[b] if room_id == a else self.rooms[a]

    def tick(self, steps: int = 1) -> int:
        return self.clock.tick(steps)

    # ---- 操作者/外部动作 -------------------------------------------------

    def freeze(self, room_id: str) -> None:
        self.rooms[room_id].freeze(self.now)

    def pause(self, room_id: str) -> None:
        self.rooms[room_id].pause(self.now)

    def seal_lid(self, room_id: str) -> None:
        self.rooms[room_id].seal_lid(self.now)

    def remove_clapper(self, room_id: str, by: str = "postman") -> None:
        self.rooms[room_id].remove_clapper(self.now, by)

    def deregister(self, room_id: str) -> None:
        self.rooms[room_id].deregister(self.now)

    def register(self, room_id: str) -> None:
        self.rooms[room_id].register(self.now)

    # ---- 来信 ------------------------------------------------------------

    def inject_external(self, room_id: str, event_id: str,
                        kind: EventKind = EventKind.CUSTOM,
                        payload: dict | None = None) -> DeliveryRecord:
        """操作者从外部向暂停/冻结中的房间投递事件。"""
        envelope = MailEnvelope(
            event_id=event_id,
            sender="operator",
            recipient=room_id,
            kind=kind,
            sent_tick=self.now,
            execute_tick=self.now,
            source=BacklogSource.EXTERNAL_OPERATOR,
            domain="operator-console",
            payload=payload or {},
        )
        return self._deliver(envelope)

    def send_cross_domain(self, sender_id: str, event_id: str,
                          kind: EventKind = EventKind.CUSTOM,
                          payload: dict | None = None,
                          send_tick: int | None = None) -> DeliveryRecord:
        """从一间房向另一间房发跨域事件。发送时收件状态决定暂存或作废。"""
        sender = self.rooms[sender_id]
        target = self.other(sender_id)
        tick = self.now if send_tick is None else send_tick
        envelope = MailEnvelope(
            event_id=event_id,
            sender=sender_id,
            recipient=target.id,
            kind=kind,
            sent_tick=tick,
            execute_tick=tick,
            source=BacklogSource.CROSS_DOMAIN,
            domain=sender.domain,
            payload=payload or {},
        )
        return self._deliver(envelope)

    def enqueue_internal(self, room_id: str, event_id: str,
                         kind: EventKind = EventKind.CUSTOM,
                         payload: dict | None = None) -> DeliveryRecord:
        """房间冻结期间其内部产生的事件：标记为冻结内部来源。"""
        envelope = MailEnvelope(
            event_id=event_id,
            sender=room_id,
            recipient=room_id,
            kind=kind,
            sent_tick=self.now,
            execute_tick=self.now,
            source=BacklogSource.INTERNAL_FREEZE,
            domain=self.rooms[room_id].domain,
            payload=payload or {},
        )
        return self._deliver(envelope)

    def _deliver(self, envelope: MailEnvelope) -> DeliveryRecord:
        target = self.rooms[envelope.recipient]
        verdict = target.receive(envelope, self.now)
        note = {
            "applied": "即时执行",
            "buffered": f"暂存（来源 {source_code(envelope.source)}）",
            "dead": "作废入死信",
        }[verdict]
        record = DeliveryRecord(envelope, verdict, note)
        self.log.append(record)
        return record

    # ---- 解冻/恢复/重试 ---------------------------------------------------

    def resume_room(self, room_id: str) -> list:
        """恢复房间并处理积压；铃响事件按铃舌实体状态决定是否唤醒对方。

        WAKE/RING 不会连锁再触发对方内部事件，避免两房互相唤醒。
        """
        room = self.rooms[room_id]
        if room.state is RoomState.FROZEN:
            room.thaw(self.now)
        elif room.state is RoomState.PAUSED:
            room.resume(self.now)
        applied = room.flush_backlog(self.now)
        self._process_bell_effects(room, applied)
        return applied

    def retry_backlog(self, room_id: str) -> list:
        """重试：再次尝试积压（例如依赖未就绪、或身份恢复后的再投递）。"""
        room = self.rooms[room_id]
        applied = room.flush_backlog(self.now)
        self._process_bell_effects(room, applied)
        return applied

    def _process_bell_effects(self, room: MailableFrozenRoom, applied: list) -> None:
        for event in applied:
            if event.kind is not EventKind.RING:
                continue
            # 铃舌已被取走：这一声不存在，谁也唤不醒
            if not room.bell_has_clapper:
                continue
            other = self.other(room.id)
            # 仅登记一次：重复 flush/重试不会重复唤醒，杜绝互相唤醒
            first = other.mark_woken(event.event_id, self.now)
            if first and other.state is RoomState.FROZEN:
                other.thaw(self.now)
                other.flush_backlog(self.now)

    # ---- 画面用快照 -------------------------------------------------------

    def snapshot(self) -> dict:
        result = {"now": self.now, "rooms": {}}
        for room_id, room in self.rooms.items():
            result["rooms"][room_id] = {
                "state": room.state.value,
                "sealed": room.sealed,
                "registered": room.registered,
                "has_clapper": room.bell_has_clapper,
                "backlog": [
                    {
                        "event_id": e.event_id,
                        "source": source_code(e.source),
                        "source_label": e.source.label,
                        "sent_tick": e.sent_tick,
                        "execute_tick": e.execute_tick,
                        "kind": e.kind.value,
                    }
                    for e in room.backlog
                ],
                "dead_letters": [
                    {
                        "event_id": d.envelope.event_id,
                        "reason": d.reason,
                        "discarded_tick": d.discarded_tick,
                    }
                    for d in room.dead_letters
                ],
                "applied": [
                    {
                        "event_id": a.event_id,
                        "kind": a.kind.value,
                        "sent_tick": a.sent_tick,
                        "adopted_tick": a.adopted_tick,
                    }
                    for a in room.applied
                ],
                "heard": [a.event_id for a in room.heard],
                "woken_by": dict(room.woken_by),
            }
        return result
