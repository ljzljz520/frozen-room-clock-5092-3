"""引擎与场景断言：铃舌因果、缓存次序、防互相唤醒、时间核定、注销、暂停重试。"""

import unittest

from frozen_rooms.engine import WorldEngine
from frozen_rooms.models import EventKind
from frozen_rooms.room import InterventionError, RoomState
from frozen_rooms.scenarios import (
    dependent_events_frozen,
    identity_lost_during_freeze,
    pause_and_external_delivery,
    recipient_deregistered_before_freeze,
    two_round_bells,
)
from frozen_rooms.sources import BacklogSource


class TwoRoundBellsTest(unittest.TestCase):
    def test_same_delivery_clock_different_seal_order(self):
        r1, r2 = two_round_bells()

        # 两局送达时钟完全相同：两封摇铃事件都在 tick=2 发出
        for engine in (r1, r2):
            sent = sorted(
                (e.sent_tick, e.event_id)
                for room in engine.rooms.values()
                for e in room.applied
            )
            self.assertEqual(sent, [(2, "ring-A"), (2, "ring-B")])

        # 第一局甲的铃舌被取走：只有乙摇响，甲付出了铃舌
        a1, b1 = r1.room("甲房"), r1.room("乙房")
        self.assertFalse(a1.bell_has_clapper)
        self.assertTrue(b1.bell_has_clapper)
        self.assertEqual(a1.heard, [])
        self.assertEqual([h.event_id for h in b1.heard], ["ring-B"])
        self.assertEqual(a1.clapper_removed_by, "postman")

        # 第二局反过来：乙付出铃舌，第一声来自甲
        a2, b2 = r2.room("甲房"), r2.room("乙房")
        self.assertTrue(a2.bell_has_clapper)
        self.assertFalse(b2.bell_has_clapper)
        self.assertEqual([h.event_id for h in a2.heard], ["ring-A"])
        self.assertEqual(b2.heard, [])

    def test_cache_order_does_not_impersonate_causality(self):
        # 人为把缓存次序打乱（B 排到 A 前面），结果仍由实体状态决定
        engine, _ = two_round_bells()
        a = engine.room("甲房")
        # 重新构造一局并在解冻前逆序重排积压
        from frozen_rooms.scenarios import _one_round

        e = _one_round(take_from="甲房", order=("甲房", "乙房"))
        room_a = e.room("甲房")
        room_a.backlog.reverse()
        room_b = e.room("乙房")
        room_b.backlog.reverse()
        e.resume_room("甲房")
        e.resume_room("乙房")
        # 甲无铃舌依旧无声，与缓存排列无关
        self.assertEqual(room_a.heard, [])
        self.assertEqual([h.event_id for h in room_b.heard], ["ring-B"])

    def test_sealed_room_rejects_post_seal_intervention(self):
        engine, _ = two_round_bells()
        with self.assertRaises(InterventionError):
            engine.remove_clapper("甲房")
        with self.assertRaises(InterventionError):
            engine.seal_lid("乙房")


class NoMutualWakeTest(unittest.TestCase):
    def test_bell_wakes_other_once_and_no_cascade(self):
        engine = WorldEngine()
        a, b = engine.room_ids
        engine.tick()
        engine.freeze(a)
        engine.freeze(b)
        engine.tick()
        # 甲的铃响，应当唤醒乙且只登记一次
        engine.enqueue_internal(a, "ring-A", kind=EventKind.RING)
        engine.tick()
        applied = engine.resume_room(a)
        self.assertTrue(applied)
        b_room = engine.room(b)
        self.assertEqual(b_room.state, RoomState.RUNNING)
        self.assertEqual(b_room.woken_by, {"ring-A": engine.now})
        # 再次刷新/重试不会重复唤醒
        engine.retry_backlog(a)
        self.assertEqual(len(b_room.woken_by), 1)


class DependentEventsTest(unittest.TestCase):
    def test_adopted_times_taken_from_entity_state(self):
        engine = dependent_events_frozen()
        room = engine.room(engine.room_ids[0])
        adopted = {a.event_id: a for a in room.applied}
        # 发送时分别是 tick=2、3，但实际采用时刻都是解冻 tick=5
        self.assertEqual(adopted["evt-1"].sent_tick, 2)
        self.assertEqual(adopted["evt-1"].adopted_tick, 5)
        self.assertEqual(adopted["evt-2"].sent_tick, 3)
        self.assertEqual(adopted["evt-2"].adopted_tick, 5)
        # 实体状态核对：依赖事件在前置事件之后采用
        order = [a.event_id for a in room.applied]
        self.assertLess(order.index("evt-1"), order.index("evt-2"))

    def test_dependency_holds_letter_until_retry(self):
        engine = WorldEngine()
        room_id = engine.room_ids[0]
        engine.freeze(room_id)
        engine.tick()
        # 只投依赖事件：前置事件尚不存在，恢复时只能留在积压里
        engine.inject_external(
            room_id, "late-dep", kind=EventKind.DEPENDS,
            payload={"depends_on": "late-base"},
        )
        engine.tick()
        engine.resume_room(room_id)
        room = engine.room(room_id)
        self.assertEqual([e.event_id for e in room.backlog], ["late-dep"])

        # 前置事件在重试前补齐，再次重试后依赖事件才被采用
        engine.inject_external(room_id, "late-base")
        engine.tick()
        engine.retry_backlog(room_id)
        self.assertEqual(room.backlog, [])
        adopted_ids = [a.event_id for a in room.applied]
        self.assertIn("late-base", adopted_ids)
        self.assertIn("late-dep", adopted_ids)
        self.assertLess(adopted_ids.index("late-base"), adopted_ids.index("late-dep"))


class DeregistrationTest(unittest.TestCase):
    def test_dead_recipient_before_freeze_never_revived(self):
        engine = recipient_deregistered_before_freeze()
        b = engine.room("乙房")
        self.assertTrue(b.registered)  # 后来恢复了身份
        self.assertEqual(b.applied, [])  # 但作废的信没有被复活
        self.assertEqual(len(b.dead_letters), 1)
        self.assertIn("无效收件者", b.dead_letters[0].reason)

    def test_identity_lost_during_freeze_records_reason(self):
        engine = identity_lost_during_freeze()
        b = engine.room("乙房")
        self.assertEqual(b.applied, [])
        self.assertEqual(len(b.dead_letters), 1)
        dead = b.dead_letters[0]
        self.assertEqual(dead.envelope.event_id, "mail-pending")
        self.assertIn("失去有效身份", dead.reason)
        # 源时间保留在死信里
        self.assertEqual(dead.envelope.sent_tick, 2)
        self.assertEqual(dead.discarded_tick, 4)


class PauseDeliveryTest(unittest.TestCase):
    def test_paused_room_collects_sources_and_resumes(self):
        engine = pause_and_external_delivery()
        a = engine.room("甲房")
        self.assertEqual(a.state, RoomState.RUNNING)
        # 恢复后两封都被采用，来源参照各自独立保留在投递日志中
        records = {r.envelope.event_id: r.envelope.source for r in engine.log}
        self.assertEqual(records["ext-1"], BacklogSource.EXTERNAL_OPERATOR)
        self.assertEqual(records["cross-1"], BacklogSource.CROSS_DOMAIN)
        # 源时间与采用时间都保留
        adopted = {x.event_id: x for x in a.applied}
        self.assertEqual(adopted["ext-1"].sent_tick, 2)
        self.assertEqual(adopted["ext-1"].adopted_tick, 4)
        self.assertEqual(adopted["cross-1"].sent_tick, 3)
        self.assertEqual(adopted["cross-1"].adopted_tick, 4)

    def test_internal_vs_cross_domain_kept_distinct(self):
        engine = WorldEngine()
        a, b = engine.room_ids
        engine.freeze(a)
        engine.tick()
        engine.enqueue_internal(a, "inside")
        engine.send_cross_domain(b, "outside")
        grouped = engine.room(a).backlog_by_source()
        self.assertEqual([e.event_id for e in grouped[BacklogSource.INTERNAL_FREEZE]],
                         ["inside"])
        self.assertEqual([e.event_id for e in grouped[BacklogSource.CROSS_DOMAIN]],
                         ["outside"])


if __name__ == "__main__":
    unittest.main()
