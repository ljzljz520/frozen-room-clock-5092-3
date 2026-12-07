"""冻室寄售柜的鲜花交付断言。

覆盖题面全部规则与交接仪式：
- 花龄随箱内时间、取货券随买家世界（双钟独立、边界语义）；
- 开箱时两种券面完全相同；
- 交换封箱证据改变定位到的花与该退的押金，第一次分歧定位在 n15_swap_evidence；
- 只按新鲜放行让逾期券得利、只按券到期清柜错退未过龄押金；
- 地图引导恢复封箱 manifest 后，交付时柜台能取的花只有 B-02；
- 「票据已到期」留出检验从世界时钟场景重走并带旧材料继续办理；
- 「花束已过龄」可由场景同一组操作再现；
- docs/flower-delivery-map.json 成件可重新打开、按地图回走核对、CLI 退出码为 0。
"""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from frozen_rooms.flower_delivery import (
    AUDIT_BOX_TICK,
    AUDIT_WORLD_TICK,
    BOUQUET_A,
    BOUQUET_B,
    DEPOSIT_A,
    DEPOSIT_B,
    DOCS_MAP_PATH,
    FACE_VOUCHER,
    FLOWER_FRESH,
    FLOWER_OVER_AGE,
    SEAL_A,
    SEAL_B,
    TICKET_EXPIRED,
    TICKET_VALID,
    VOUCHER_A,
    VOUCHER_B,
    FlowerDeliveryCommission,
    PickupVoucher,
    build_canonical_commission,
    build_artifact,
    build_world_scene_mail_order,
    canonical_script,
    locate_first_divergence,
    replay_package,
    reproduce_bouquet_over_age,
    run_script,
    run_ticket_expired_holdout,
    verify_artifact,
    write_map_artifact,
)
from frozen_rooms.sources import BacklogSource
from frozen_rooms.scenarios import (
    flower_bouquet_over_age_reproduction,
    flower_consignment_delivery,
    flower_ticket_expired_holdout,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


def commission_through(step_count: int) -> FlowerDeliveryCommission:
    """只跑规范脚本前 step_count 个动作（用于停在交换/核定等中间检查点）。"""
    return run_script(canonical_script()[:step_count])


class DualClockAndBoundaryTest(unittest.TestCase):
    def test_box_clock_is_monotonic_like_world_clock(self):
        c = FlowerDeliveryCommission()
        self.assertEqual(c.box.now, 0)
        c.box.tick(3)
        self.assertEqual(c.box.now, 3)
        with self.assertRaises(ValueError):
            c.box.tick(-1)

    def test_voucher_expiry_follows_buyer_world_boundary(self):
        voucher = PickupVoucher(VOUCHER_A, "FL-01", FACE_VOUCHER, 1, 6)
        # 到期 tick 当天仍有效，下一 tick 起为「票据已到期」
        self.assertEqual(voucher.ticket_status(6), TICKET_VALID)
        self.assertEqual(voucher.ticket_status(7), TICKET_EXPIRED)
        self.assertTrue(voucher.is_expired(AUDIT_WORLD_TICK))

    def test_flower_age_follows_box_time_with_limit_boundary(self):
        c = commission_through(13)  # 走到 open 之前；B-01 已在 B=0 入箱、上限 4
        bouquet_a = c.parcels[SEAL_A].bouquet
        self.assertEqual(bouquet_a.age(0), 0)
        self.assertEqual(bouquet_a.flower_status(4), FLOWER_FRESH)   # age == limit 未过龄
        self.assertEqual(bouquet_a.flower_status(5), FLOWER_OVER_AGE)


class IdenticalFacesAndMaterialsTest(unittest.TestCase):
    def test_two_voucher_faces_are_exactly_identical(self):
        c = build_canonical_commission()
        self.assertEqual(len(c.vouchers), 2)
        self.assertEqual({v.face for v in c.vouchers.values()}, {FACE_VOUCHER})
        self.assertEqual(c.vouchers[VOUCHER_A].face, c.vouchers[VOUCHER_B].face)
        self.assertTrue(c.snapshot()["faces_identical"])
        face_node = c.map.find("observe_faces")
        self.assertTrue(face_node.decision["identical"])

    def test_old_materials_travel_through_original_mail_pipeline(self):
        c = build_canonical_commission()
        room = c.engine.room("冻室寄售柜")
        # 开箱恢复后六份旧材料全部按 (execute_tick, event_id) 采用
        self.assertEqual(
            [a.event_id for a in room.applied],
            ["mat-flower-B-01", "mat-seal-SEAL-A", "mat-voucher-V-01",
             "mat-flower-B-02", "mat-seal-SEAL-B", "mat-voucher-V-02"],
        )
        self.assertEqual(room.backlog, [])
        sources = {r.envelope.source for r in c.engine.log}
        self.assertIn(BacklogSource.EXTERNAL_OPERATOR, sources)  # 花材
        self.assertIn(BacklogSource.CROSS_DOMAIN, sources)       # 买家世界券
        self.assertIn(BacklogSource.INTERNAL_FREEZE, sources)    # 封箱证据
        # 材料编号在成件里原样保留
        ids = {m["event_id"] for m in c.materials_package()["envelopes"]}
        self.assertEqual(len(ids), 6)


class AuditStateAndSwapDivergenceTest(unittest.TestCase):
    def test_crosswise_audit_labels_at_tick_8_8(self):
        c = commission_through(13)  # 时间已到 W=8/B=8（步骤 11、12），尚未开箱
        self.assertEqual(c.world.now, AUDIT_WORLD_TICK)
        self.assertEqual(c.box.now, AUDIT_BOX_TICK)
        self.assertEqual(c.vouchers[VOUCHER_A].ticket_status(8), TICKET_EXPIRED)
        self.assertEqual(c.vouchers[VOUCHER_B].ticket_status(8), TICKET_VALID)
        self.assertEqual(c.parcels[SEAL_A].bouquet.flower_status(8), FLOWER_OVER_AGE)
        self.assertEqual(c.parcels[SEAL_B].bouquet.flower_status(8), FLOWER_FRESH)

    def test_first_divergence_is_swap_evidence_node(self):
        c = build_canonical_commission()
        loc = c.localization_divergence()
        self.assertIsNotNone(loc)
        self.assertEqual(loc.node_id, "n15_swap_evidence")
        self.assertEqual(loc.index, 15)
        swap = c.map.find("swap_evidence")
        self.assertEqual(swap.node_id, "n15_swap_evidence")
        self.assertEqual(swap.decision["first_divergence"]["node_id"],
                         "n15_swap_evidence")

    def test_swap_changes_routed_flower_and_refund_deposit(self):
        # 停在交换刚完成（前 16 个动作，索引 0..15）
        c = commission_through(16)
        before = c.route_voucher(VOUCHER_A, use_manifest=True)
        after = c.route_voucher(VOUCHER_A, use_manifest=False)
        self.assertEqual((before["seal_id"], before["bouquet_id"],
                          before["deposit_id"], before["deposit_amount"],
                          before["flower_status"]),
                         (SEAL_A, BOUQUET_A, DEPOSIT_A, 120, FLOWER_OVER_AGE))
        self.assertEqual((after["seal_id"], after["bouquet_id"],
                          after["deposit_id"], after["deposit_amount"],
                          after["flower_status"]),
                         (SEAL_B, BOUQUET_B, DEPOSIT_B, 200, FLOWER_FRESH))
        # 登记映射确实被交换
        self.assertEqual(c.evidence_register,
                         {SEAL_A: "FL-02", SEAL_B: "FL-01"})

    def test_locate_first_divergence_helper(self):
        trace_a = [("n00", {"register": {"x": 1}}),
                   ("n01", {"register": {"x": 1}}),
                   ("n02", {"register": {"x": 2}})]
        trace_b = [("n00", {"register": {"x": 1}}),
                   ("n01", {"register": {"x": 9}}),
                   ("n02", {"register": {"x": 2}})]
        loc = locate_first_divergence(trace_a, trace_b)
        self.assertEqual(loc.node_id, "n01")
        self.assertEqual(loc.index, 1)
        self.assertEqual(loc.trace_b_value, {"x": 9})
        self.assertIsNone(locate_first_divergence(trace_a, trace_a))


class NaivePoliciesAreWrongTest(unittest.TestCase):
    def test_freshness_only_release_benefits_expired_ticket(self):
        c = commission_through(16)  # 交换后的审计态
        trap = c.naive_freshness_release(VOUCHER_A)
        self.assertTrue(trap["would_release"])
        self.assertEqual(trap["injustice"], "逾期券得利")
        self.assertEqual(trap["routed"]["voucher_id"], VOUCHER_A)
        self.assertEqual(trap["routed"]["bouquet_id"], BOUQUET_B)
        self.assertEqual(trap["routed"]["ticket_status"], TICKET_EXPIRED)
        self.assertEqual(trap["routed"]["flower_status"], FLOWER_FRESH)

    def test_expiry_only_clear_misrefunds_other_unaged_deposit(self):
        c = commission_through(16)
        trap = c.naive_expiry_clear(VOUCHER_A)
        self.assertTrue(trap["ticket_expired"])
        self.assertTrue(trap["wrongful_refund_of_unaged_deposit"])
        self.assertEqual(trap["would_refund_deposit_id"], DEPOSIT_B)
        self.assertEqual(trap["would_refund_amount"], 200)
        self.assertEqual(trap["target_flower_status"], FLOWER_FRESH)


class CorrectAdjudicationAndDeliveryTest(unittest.TestCase):
    def test_counter_available_flowers_at_delivery(self):
        # 交换后、恢复前：严格双闸门下柜台无花可取（错误定位互相阻断）
        swapped = commission_through(16)
        self.assertEqual([r.bouquet_id for r in swapped.counter_available_flowers()], [])
        # 用封箱 manifest 核对：只有 FL-02 的 B-02 通过双闸门
        self.assertEqual(
            [r.bouquet_id for r in swapped.counter_available_flowers(use_manifest=True)],
            [BOUQUET_B])

        # 走完恢复 + 柜台查询节点（前 20 个动作，索引 0..19）
        at_query = commission_through(20)
        query_node = at_query.map.find("query_counter")
        self.assertEqual(query_node.decision["counter_available"], [BOUQUET_B])
        rows = at_query.counter_available_flowers()
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual((row.bouquet_id, row.order_id, row.voucher_id,
                          row.deposit_id, row.deposit_amount),
                         (BOUQUET_B, "FL-02", VOUCHER_B, DEPOSIT_B, 200))
        self.assertEqual(row.ticket_status, TICKET_VALID)
        self.assertEqual(row.flower_status, FLOWER_FRESH)

    def test_map_guided_delivery_refunds_correct_deposit(self):
        c = build_canonical_commission()
        self.assertEqual(len(c.deliveries), 1)
        d = c.deliveries[0]
        self.assertEqual((d.voucher_id, d.bouquet_id, d.seal_id, d.deposit_id,
                          d.refund_amount),
                         (VOUCHER_B, BOUQUET_B, SEAL_B, DEPOSIT_B, 200))
        self.assertTrue(c.vouchers[VOUCHER_B].redeemed)
        self.assertTrue(c.parcels[SEAL_B].bouquet.picked)
        self.assertEqual(c.parcels[SEAL_B].deposit.status, "refunded")
        # 过期分支的押金未被错退
        self.assertEqual(c.parcels[SEAL_A].deposit.status, "held")
        self.assertEqual(c.parcels[SEAL_A].deposit.amount, 120)
        self.assertFalse(c.vouchers[VOUCHER_A].redeemed)
        self.assertEqual([x.voucher_id for x in c.deliveries], [VOUCHER_B])

    def test_expired_branch_disposition_carries_old_materials(self):
        c = build_canonical_commission()
        disp = c.dispositions["FL-01"]
        self.assertEqual(disp["labels"], [TICKET_EXPIRED, FLOWER_OVER_AGE])
        self.assertEqual(disp["deposit_id"], DEPOSIT_A)
        self.assertEqual(disp["deposit_status"], "held")
        self.assertEqual(disp["released_flowers"], [])
        self.assertEqual(disp["refunded_deposit_ids"], [])
        # 旧材料编号仍在台账与信封中
        self.assertIn(VOUCHER_A, c.vouchers)
        self.assertIn(SEAL_A, c.manifest)

    def test_expired_voucher_cannot_deliver_even_with_fresh_misroute(self):
        c = commission_through(16)  # 交换态
        with self.assertRaises(Exception):
            c.deliver(VOUCHER_A, use_manifest=False)


class WalkBackMapAndArtifactTest(unittest.TestCase):
    def test_script_and_nodes_are_one_to_one_walkable(self):
        c = build_canonical_commission()
        self.assertEqual(len(c.script), len(c.map.nodes), 23)
        for node, step in zip(c.map.nodes, c.script):
            self.assertEqual(node.action, step["action"])
            self.assertEqual(node.args, step["args"])
            self.assertIn("snapshot", node.to_dict())

    def test_replay_package_reproduces_every_snapshot(self):
        pkg = build_canonical_commission().to_package()
        report = replay_package(pkg)
        self.assertTrue(report["ok"], report["mismatches"])
        self.assertEqual(report["nodes_checked"], 23)

    def test_committed_artifact_reopens_and_verifies(self):
        self.assertTrue(DOCS_MAP_PATH.exists(),
                        "docs/flower-delivery-map.json 是留给接手人的可回走地图成件")
        report = verify_artifact(DOCS_MAP_PATH)
        self.assertTrue(report["ok"], report)
        self.assertTrue(report["digest_ok"])
        self.assertTrue(report["map_replay"]["ok"])
        self.assertTrue(report["holdout"]["passed"])
        self.assertEqual(report["holdout"]["first_divergence_node"],
                         "n15_swap_evidence")
        for name, ok in report["holdout"]["checks"].items():
            if isinstance(ok, bool):
                self.assertTrue(ok, f"留出检验项失败：{name}")

    def test_artifact_json_carries_required_handover_sections(self):
        pkg = json.loads(DOCS_MAP_PATH.read_text(encoding="utf-8"))
        self.assertEqual(pkg["schema"], "frozen-rooms.flower-delivery-map/v1")
        self.assertEqual(pkg["divergence"]["first_node_id"], "n15_swap_evidence")
        self.assertTrue(pkg["holdout"]["passed"])
        self.assertTrue(pkg["replay"]["ok"])
        self.assertEqual(pkg["reproduction"]["result"], FLOWER_OVER_AGE)
        self.assertEqual(pkg["reproduction"]["node_id"], "n12_advance_box")
        self.assertEqual(pkg["reproduction"]["bouquet_id"], BOUQUET_A)
        trap_kinds = {t["policy"] for t in pkg["policy_traps"]}
        self.assertEqual(
            trap_kinds, {"freshness_only_release", "expiry_only_clear_and_refund"})
        # 成件里同时保留两种券面文案与全部旧材料信封
        self.assertEqual(pkg["face"], FACE_VOUCHER)
        self.assertEqual(len(pkg["materials"]["envelopes"]), 6)

    def test_build_artifact_and_temp_roundtrip(self):
        pkg = build_artifact()
        self.assertTrue(pkg["verification"]["artifact_ready"])
        with tempfile.TemporaryDirectory() as tmp:
            out = write_map_artifact(Path(tmp) / "map.json")
            report = verify_artifact(out)
            self.assertTrue(report["ok"], report)

    def test_cli_verify_command_exits_zero(self):
        proc = subprocess.run(
            [sys.executable, "-m", "frozen_rooms.flower_delivery",
             "verify", "--map", str(DOCS_MAP_PATH)],
            cwd=REPO_ROOT, capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("全部通过", proc.stdout)

    def test_root_runner_verify(self):
        proc = subprocess.run(
            [sys.executable, "run_flower_delivery.py", "verify"],
            cwd=REPO_ROOT, capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("核验结论： 全部通过", proc.stdout)


class WorldClockHoldoutAndReproductionTest(unittest.TestCase):
    def test_ticket_expired_holdout_report_passes(self):
        pkg = build_canonical_commission().to_package()
        report = run_ticket_expired_holdout(pkg)
        self.assertTrue(report["passed"], report["checks"])
        self.assertEqual(report["first_divergence_node"], "n15_swap_evidence")
        for name in (
            "map_replay_matches", "mail_order_invariant", "face_identical",
            "ticket_expired_V01", "ticket_valid_V02", "bouquet_over_age_B01",
            "bouquet_fresh_B02", "first_divergence_located",
            "freshness_shortcut_benefits_expired_ticket",
            "expiry_clear_misrefunds_unaged_deposit",
            "map_guided_counter_only_B02", "correct_delivery_refunds_DEP02",
            "expired_branch_continues_with_old_materials",
            "old_materials_ids_preserved",
        ):
            self.assertTrue(report["checks"][name], name)

    def test_mail_order_reversal_does_not_change_adoption(self):
        envelopes = build_canonical_commission().materials_package()["envelopes"]
        normal = build_world_scene_mail_order(envelopes, reverse_backlog=False)
        reversed_order = build_world_scene_mail_order(envelopes, reverse_backlog=True)
        expected = [eid for _, eid in sorted(
            (d["execute_tick"], d["event_id"]) for d in envelopes)]
        self.assertEqual(normal, expected)
        self.assertEqual(reversed_order, expected)

    def test_over_age_reproduced_from_world_clock_scenario(self):
        info = flower_bouquet_over_age_reproduction()
        self.assertEqual(info["result"], FLOWER_OVER_AGE)
        self.assertEqual(info["node_id"], "n12_advance_box")
        self.assertEqual(info["box_tick"], 8)
        self.assertEqual(info["age"], 8)
        self.assertEqual(info["age_limit"], 4)
        actions = {(a["action"], tuple(sorted(a["args"]))) for a in info["operations"]}
        self.assertIn(("place_flowers", ("age_limit", "bouquet_id", "placed_box_tick")),
                      actions)
        self.assertIn(("advance_box", ("steps",)), actions)

    def test_scenario_registry_shares_same_source(self):
        commission = flower_consignment_delivery()
        self.assertIsInstance(commission, FlowerDeliveryCommission)
        self.assertEqual(len(commission.map.nodes), 23)
        holdout = flower_ticket_expired_holdout()
        self.assertTrue(holdout["passed"])
        self.assertEqual(flower_bouquet_over_age_reproduction()["result"],
                         FLOWER_OVER_AGE)

    def test_gui_module_imports_headless(self):
        import frozen_rooms.gui as gui
        self.assertTrue(callable(gui.launch))
        if gui.tk is not None:  # 带 tkinter 的环境里界面类应已接线
            self.assertTrue(hasattr(gui.FrozenRoomApp, "_load_flower_delivery"))
            self.assertTrue(hasattr(gui.FrozenRoomApp, "_flower_holdout"))
            self.assertTrue(hasattr(gui.FrozenRoomApp, "_flower_verify_artifact"))


if __name__ == "__main__":
    unittest.main()
