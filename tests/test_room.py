"""房间实体的独立断言：用可收信的冻结房间为冻结房间建立独立断言。"""

import unittest

from frozen_rooms.models import EventKind, MailEnvelope
from frozen_rooms.room import FrozenRoom, InterventionError, MailableFrozenRoom
from frozen_rooms.sources import BacklogSource


def make_env(event_id: str, tick: int = 1,
             source: BacklogSource = BacklogSource.CROSS_DOMAIN) -> MailEnvelope:
    return MailEnvelope(
        event_id=event_id,
        sender="elsewhere",
        recipient="r",
        kind=EventKind.CUSTOM,
        sent_tick=tick,
        execute_tick=tick,
        source=source,
        domain="other-domain",
    )


class FrozenRoomBasicsTest(unittest.TestCase):
    def test_freeze_and_thaw(self):
        room = FrozenRoom("r")
        room.freeze(1)
        self.assertTrue(room.frozen)
        room.thaw(2)
        self.assertFalse(room.frozen)

    def test_clapper_only_removable_before_seal(self):
        room = FrozenRoom("r")
        room.remove_clapper(1)
        self.assertFalse(room.bell_has_clapper)
        self.assertEqual(room.clapper_removed_tick, 1)

    def test_sealed_box_blocks_intervention(self):
        room = FrozenRoom("r")
        room.seal_lid(1)
        with self.assertRaises(InterventionError):
            room.remove_clapper(2)
        with self.assertRaises(InterventionError):
            room.pause(2)


class MailableRoomIndependentTest(unittest.TestCase):
    """可收信的冻结房间独立断言（不经引擎）。"""

    def test_frozen_mail_is_buffered_with_source(self):
        room = MailableFrozenRoom("r")
        room.freeze(1)
        verdict = room.receive(make_env("m1", tick=1), now=1)
        self.assertEqual(verdict, "buffered")
        self.assertEqual(len(room.backlog), 1)
        self.assertEqual(room.backlog[0].source, BacklogSource.CROSS_DOMAIN)

    def test_dead_recipient_is_not_revived(self):
        room = MailableFrozenRoom("r")
        room.freeze(1)
        room.deregister(1)
        verdict = room.receive(make_env("m1", tick=1), now=1)
        self.assertEqual(verdict, "dead")
        self.assertEqual(room.backlog, [])
        # 预期：无效收件者不会被复活——重新注册也不投递死信
        room.register(2)
        room.flush_backlog(2)
        self.assertEqual(room.applied, [])
        self.assertEqual(len(room.dead_letters), 1)
        self.assertIn("无效收件者", room.dead_letters[0].reason)

    def test_ring_without_clapper_is_not_heard(self):
        room = MailableFrozenRoom("r")
        room.remove_clapper(1)
        room.receive(
            MailEnvelope(
                event_id="ring-1", sender="r", recipient="r",
                kind=EventKind.RING, sent_tick=1, execute_tick=1,
                source=BacklogSource.INTERNAL_FREEZE,
            ),
            now=2,
        )
        self.assertEqual(room.heard, [])
        self.assertEqual(len(room.applied), 1)

    def test_backlog_grouped_by_independent_source_reference(self):
        room = MailableFrozenRoom("r")
        room.freeze(1)
        room.receive(make_env("c1", source=BacklogSource.CROSS_DOMAIN), 1)
        room.receive(make_env("i1", source=BacklogSource.INTERNAL_FREEZE), 1)
        grouped = room.backlog_by_source()
        self.assertEqual(len(grouped[BacklogSource.CROSS_DOMAIN]), 1)
        self.assertEqual(len(grouped[BacklogSource.INTERNAL_FREEZE]), 1)
        self.assertEqual(grouped[BacklogSource.EXTERNAL_OPERATOR], [])


if __name__ == "__main__":
    unittest.main()
