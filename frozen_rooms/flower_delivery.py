"""冻室寄售柜的鲜花交付：双时钟委托、封箱证据与可回走地图。

本模块把「冻室寄售柜的鲜花交付」做成世界时钟场景的一项可复现委托，
全部时间裁定沿用原工程素材：

- 买家世界时间用 ``frozen_rooms.clock.WorldClock``（经 ``WorldEngine`` 驱动），
  取货券是否到期只看买家世界 tick；
- 箱内时间用 :class:`BoxClock`（与 ``WorldClock`` 同语义的单调整数钟），
  花龄只看箱内 tick；
- 券面在开箱时完全相同（:data:`FACE_VOUCHER`），券面本身不能定位委托；
- 封箱证据（:class:`SealEvidence`）是 ``封箱位 -> 委托`` 的唯一定位链，
  交换两份证据的登记绑定会改变柜台定位到的花与应退押金；
- 两条捷径都被证明错误：只按花新鲜放行会让逾期券得利；
  只按券到期清柜会错退另一笔未过龄的押金；
- :class:`WalkBackMap` 记录每个检查点的动作、双时钟读数与规范化快照，
  可从 JSON 成件原样回走，并定位两条定位轨迹第一次分歧的节点。

GUI、场景函数与测试都从这里取同一套脚本与裁定函数，保证画面、复现与断言同源。
"""

from __future__ import annotations

import argparse
import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path

from .clock import WorldClock
from .engine import WorldEngine
from .models import EventKind, MailEnvelope
from .sources import BacklogSource

# ---------------------------------------------------------------------------
# 稳定文案代号（画面、地图、测试共用，不随描述措辞变化）
# ---------------------------------------------------------------------------

SCENE_ID = "flower-consignment-delivery"
MAP_SCHEMA = "frozen-rooms.flower-delivery-map/v1"

CABINET_ROOM = "冻室寄售柜"
COUNTER_ROOM = "鲜花柜台"

# 开箱时两张取货券的券面完全相同：同一文案、同一版式，券面不含委托定位信息。
FACE_VOUCHER = "冻室寄售柜 · 鲜花取货券（凭券取花，押金随封箱证据核退）"

TICKET_VALID = "票据有效"
TICKET_EXPIRED = "票据已到期"
FLOWER_FRESH = "花龄未过"
FLOWER_OVER_AGE = "花束已过龄"

# 核定时刻：买家世界与箱内时间都走到 tick=8。
AUDIT_WORLD_TICK = 8
AUDIT_BOX_TICK = 8

# 两笔委托的稳定材料编号（「旧材料」在重走时原样复用，不重新生成）。
ORDER_A = "FL-01"
ORDER_B = "FL-02"
VOUCHER_A = "V-01"
VOUCHER_B = "V-02"
BOUQUET_A = "B-01"
BOUQUET_B = "B-02"
SEAL_A = "SEAL-A"
SEAL_B = "SEAL-B"
DEPOSIT_A = "DEP-01"
DEPOSIT_B = "DEP-02"

# 仓库根目录下的成件（可回走地图 + 核验报告）。
DOCS_MAP_PATH = Path(__file__).resolve().parent.parent / "docs" / "flower-delivery-map.json"


class DeliveryRejected(RuntimeError):
    """交付核定未通过：券或花的闸门不满足。"""


# ---------------------------------------------------------------------------
# 双时钟与实体
# ---------------------------------------------------------------------------


class BoxClock(WorldClock):
    """箱内时间：花龄的唯一基准。

    与世界时钟同为单调整数 tick、不可回拨；它是寄售柜内部的时间基准，
    与买家世界时钟各自独立读数。
    """


@dataclass
class PickupVoucher:
    """取货券：有效期随买家世界时钟走。两张券的 ``face`` 完全相同。"""

    voucher_id: str
    order_id: str
    face: str
    issued_world_tick: int
    expires_world_tick: int
    redeemed: bool = False

    def is_expired(self, world_now: int) -> bool:
        # 到期 tick 当天仍有效，下一个 tick 起为「票据已到期」。
        return world_now > self.expires_world_tick

    def ticket_status(self, world_now: int) -> str:
        return TICKET_EXPIRED if self.is_expired(world_now) else TICKET_VALID

    def to_dict(self) -> dict:
        return {
            "voucher_id": self.voucher_id,
            "order_id": self.order_id,
            "face": self.face,
            "issued_world_tick": self.issued_world_tick,
            "expires_world_tick": self.expires_world_tick,
            "redeemed": self.redeemed,
        }


@dataclass
class FlowerBouquet:
    """花束：花龄随箱内时间走，``age > age_limit`` 即为「花束已过龄」。"""

    bouquet_id: str
    name: str
    placed_box_tick: int
    age_limit: int
    picked: bool = False

    def age(self, box_now: int) -> int:
        return box_now - self.placed_box_tick

    def is_over_age(self, box_now: int) -> bool:
        return self.age(box_now) > self.age_limit

    def flower_status(self, box_now: int) -> str:
        return FLOWER_OVER_AGE if self.is_over_age(box_now) else FLOWER_FRESH

    def to_dict(self) -> dict:
        return {
            "bouquet_id": self.bouquet_id,
            "name": self.name,
            "placed_box_tick": self.placed_box_tick,
            "age_limit": self.age_limit,
            "picked": self.picked,
        }


@dataclass
class Deposit:
    """寄售押金：归属随封箱证据定位，退款不得跨委托错退。"""

    deposit_id: str
    order_id: str
    seal_id: str
    amount: int
    status: str = "escrow"  # escrow / refunded / held
    resolved_tick: int | None = None
    reason: str = ""

    def to_dict(self) -> dict:
        return {
            "deposit_id": self.deposit_id,
            "order_id": self.order_id,
            "seal_id": self.seal_id,
            "amount": self.amount,
            "status": self.status,
            "resolved_tick": self.resolved_tick,
            "reason": self.reason,
        }


@dataclass
class Parcel:
    """一个封箱位：物理花束与押金都在箱内，不随证据登记交换而移动。"""

    seal_id: str
    order_id: str
    bouquet: FlowerBouquet
    deposit: Deposit
    sealed: bool = True
    opened: bool = False

    def to_dict(self) -> dict:
        return {
            "seal_id": self.seal_id,
            "order_id": self.order_id,
            "bouquet_id": self.bouquet.bouquet_id,
            "deposit_id": self.deposit.deposit_id,
            "sealed": self.sealed,
            "opened": self.opened,
        }


@dataclass
class SealEvidence:
    """封箱证据：封箱时刻写下的不可变定位（封箱位 -> 委托/花/押金）。

    地图里的 ``manifest`` 保留封箱当时的记录，是「早先的决定」；
    柜台当前使用的登记是 ``evidence_register``，交换动作只改登记映射。
    """

    seal_id: str
    order_id: str
    bouquet_id: str
    deposit_id: str
    sealed_world_tick: int
    sealed_box_tick: int
    token: str

    def to_dict(self) -> dict:
        return {
            "seal_id": self.seal_id,
            "order_id": self.order_id,
            "bouquet_id": self.bouquet_id,
            "deposit_id": self.deposit_id,
            "sealed_world_tick": self.sealed_world_tick,
            "sealed_box_tick": self.sealed_box_tick,
            "token": self.token,
        }


@dataclass
class CounterFlower:
    """交付时柜台查到的一行「能取的花」核定结果。"""

    seal_id: str
    order_id: str | None
    voucher_id: str | None
    bouquet_id: str
    bouquet_name: str
    deposit_id: str
    deposit_amount: int
    world_tick: int
    box_tick: int
    ticket_status: str
    flower_status: str
    available: bool
    blockers: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "seal_id": self.seal_id,
            "order_id": self.order_id,
            "voucher_id": self.voucher_id,
            "bouquet_id": self.bouquet_id,
            "bouquet_name": self.bouquet_name,
            "deposit_id": self.deposit_id,
            "deposit_amount": self.deposit_amount,
            "world_tick": self.world_tick,
            "box_tick": self.box_tick,
            "ticket_status": self.ticket_status,
            "flower_status": self.flower_status,
            "available": self.available,
            "blockers": list(self.blockers),
        }


@dataclass
class DeliveryRecord:
    delivery_id: str
    seal_id: str
    order_id: str
    voucher_id: str
    bouquet_id: str
    deposit_id: str
    refund_amount: int
    world_tick: int
    box_tick: int
    note: str

    def to_dict(self) -> dict:
        return dict(self.__dict__)


@dataclass
class MapNode:
    """可回走地图的一个检查点：动作、参数、双时钟读数与动作后快照。"""

    node_id: str
    seq: int
    phase: str
    action: str
    args: dict
    title: str
    detail: str
    world_tick: int
    box_tick: int
    snapshot: dict
    decision: dict | None = None
    branch: str = "main"

    def to_dict(self) -> dict:
        return {
            "node_id": self.node_id,
            "seq": self.seq,
            "phase": self.phase,
            "action": self.action,
            "args": self.args,
            "title": self.title,
            "detail": self.detail,
            "world_tick": self.world_tick,
            "box_tick": self.box_tick,
            "decision": self.decision,
            "branch": self.branch,
            "snapshot": self.snapshot,
        }


class WalkBackMap:
    """按检查点顺序记录的可回走地图；JSON 化后可由世界时钟侧原样重走。"""

    def __init__(self, title: str = "冻室寄售柜的鲜花交付 · 可回走地图"):
        self.title = title
        self.scene_id = SCENE_ID
        self.nodes: list[MapNode] = []
        self.decisions: list[dict] = []

    def add(self, *, phase: str, action: str, args: dict, title: str, detail: str,
            world_tick: int, box_tick: int, snapshot: dict,
            decision: dict | None = None, branch: str = "main") -> MapNode:
        seq = len(self.nodes)
        node = MapNode(
            node_id=f"n{seq:02d}_{action}",
            seq=seq, phase=phase, action=action, args=dict(args),
            title=title, detail=detail,
            world_tick=world_tick, box_tick=box_tick,
            snapshot=snapshot, decision=decision, branch=branch,
        )
        self.nodes.append(node)
        if decision is not None:
            self.decisions.append({"node_id": node.node_id, **decision})
        return node

    def node(self, node_id: str) -> MapNode:
        for n in self.nodes:
            if n.node_id == node_id:
                return n
        raise KeyError(node_id)

    def find(self, action: str, occurrence: int = 0) -> MapNode:
        hits = [n for n in self.nodes if n.action == action]
        return hits[occurrence]

    def to_dict(self) -> dict:
        return {
            "schema": MAP_SCHEMA,
            "scene_id": self.scene_id,
            "title": self.title,
            "nodes": [n.to_dict() for n in self.nodes],
            "decisions": list(self.decisions),
        }


# ---------------------------------------------------------------------------
# 委托聚合根：双时钟 + 实体台账 + 封箱证据登记 + 地图记录
# ---------------------------------------------------------------------------


class FlowerDeliveryCommission:
    """冻室寄售柜鲜花委托的全部状态与操作。

    买家世界时钟直接使用内部 :class:`WorldEngine` 的 ``clock``，
    使场景天然落在原工程的世界时钟/来信核定体系上；箱内时钟独立。
    """

    def __init__(self, engine: WorldEngine | None = None,
                 box_clock: BoxClock | None = None):
        self.engine = engine or WorldEngine(
            room_a_id=CABINET_ROOM, room_b_id=COUNTER_ROOM)
        self.world: WorldClock = self.engine.clock
        self.box: BoxClock = box_clock or BoxClock(0)
        self.map = WalkBackMap()
        self.script: list[dict] = []
        self.vouchers: dict[str, PickupVoucher] = {}
        self.parcels: dict[str, Parcel] = {}
        # 当前柜台定位登记：seal_id -> order_id（交换证据只改这里）
        self.evidence_register: dict[str, str] = {}
        # 封箱当时写下的证据，不可变：地图核对的「早先决定」
        self.manifest: dict[str, SealEvidence] = {}
        self.envelope_materials: list[dict] = []
        self.policy_traps: list[dict] = []
        self.deliveries: list[DeliveryRecord] = []
        self.dispositions: dict[str, dict] = {}
        self.swap_log: list[dict] = []
        self.opened = False
        self.closed_editing = False
        self._delivery_seq = 0

    # ---- 快照（地图核对的规范化状态） ------------------------------------

    def snapshot(self) -> dict:
        cabinet = self.engine.room(CABINET_ROOM)
        board = [r.to_dict() for r in self.counter_board()]
        return {
            "world_tick": self.world.now,
            "box_tick": self.box.now,
            "opened": self.opened,
            "closed_editing": self.closed_editing,
            "face": FACE_VOUCHER,
            "faces_identical": len({v.face for v in self.vouchers.values()}) <= 1
            and bool(self.vouchers),
            "vouchers": {
                vid: {
                    **v.to_dict(),
                    "ticket_status": v.ticket_status(self.world.now),
                }
                for vid, v in self.vouchers.items()
            },
            "bouquets": {
                p.bouquet.bouquet_id: {
                    **p.bouquet.to_dict(),
                    "age": p.bouquet.age(self.box.now),
                    "flower_status": p.bouquet.flower_status(self.box.now),
                }
                for p in self.parcels.values()
            },
            "deposits": {
                p.deposit.deposit_id: p.deposit.to_dict()
                for p in self.parcels.values()
            },
            "parcels": {sid: p.to_dict() for sid, p in self.parcels.items()},
            "evidence_register": dict(self.evidence_register),
            "manifest": {sid: e.to_dict() for sid, e in self.manifest.items()},
            "counter_board": board,
            "counter_available": [r.bouquet_id for r in self.counter_available_flowers()],
            "deliveries": [d.to_dict() for d in self.deliveries],
            "dispositions": dict(self.dispositions),
            "policy_traps": list(self.policy_traps),
            "swap_log": list(self.swap_log),
            "engine": {
                "cabinet_state": cabinet.state.value,
                "applied": [a.event_id for a in cabinet.applied],
                "backlog": [e.event_id for e in cabinet.backlog],
                "dead_letters": [d.envelope.event_id for d in cabinet.dead_letters],
            },
        }

    # ---- 材料投递（原工程 MailEnvelope 素材） ----------------------------

    def _post_material(self, event_id: str, *, sender: str, source: BacklogSource,
                       kind: EventKind = EventKind.CUSTOM,
                       sent_tick: int | None = None, payload: dict | None = None,
                       domain: str = "flower-commission") -> None:
        tick = self.world.now if sent_tick is None else sent_tick
        envelope = MailEnvelope(
            event_id=event_id,
            sender=sender,
            recipient=CABINET_ROOM,
            kind=kind,
            sent_tick=tick,
            execute_tick=tick,
            source=source,
            domain=domain,
            payload=payload or {},
        )
        self.engine._deliver(envelope)  # 同包内复用引擎投递/日志/积压核定
        self.envelope_materials.append({
            "event_id": event_id,
            "sender": sender,
            "recipient": CABINET_ROOM,
            "kind": kind.value,
            "sent_tick": tick,
            "execute_tick": tick,
            "source_label": source.value,
            "source_code": source_code_safe(source),
            "domain": domain,
            "payload": dict(payload or {}),
        })

    # ---- 脚本动作（每个动作同时是地图检查点） ----------------------------

    def step(self, action: str, args: dict | None = None,
             *, phase: str = "commission", title: str = "", detail: str = "") -> dict:
        """执行一个脚本动作并写入地图节点。脚本重走与首跑共用此入口。"""
        args = dict(args or {})
        self.script.append({"action": action, "args": args})
        handler = getattr(self, f"_act_{action}")
        result, decision = handler(args)
        node = self.map.add(
            phase=phase, action=action, args=args,
            title=title or action, detail=detail or result.get("detail", ""),
            world_tick=self.world.now, box_tick=self.box.now,
            snapshot=self.snapshot(), decision=decision,
        )
        result["node_id"] = node.node_id
        return result

    def _act_start(self, args):
        return {"detail": "委托建档：双时钟归零，地图开始记录。"}, None

    def _act_freeze_cabinet(self, args):
        self.engine.freeze(CABINET_ROOM)
        return {"detail": f"冻室寄售柜在买家世界 tick={self.world.now} 冻结，材料来信进入积压。"}, None

    def _act_advance_world(self, args):
        steps = int(args.get("steps", 1))
        self.world.tick(steps)
        return {"detail": f"买家世界时钟 +{steps} → tick={self.world.now}（取货券随此钟）。"}, None

    def _act_advance_box(self, args):
        steps = int(args.get("steps", 1))
        self.box.tick(steps)
        return {"detail": f"箱内时钟 +{steps} → tick={self.box.now}（花龄随此钟）。"}, None

    def _act_issue_voucher(self, args):
        vid = args["voucher_id"]
        order_id = args["order_id"]
        expires = int(args["expires_at"])
        voucher = PickupVoucher(
            voucher_id=vid, order_id=order_id, face=FACE_VOUCHER,
            issued_world_tick=self.world.now, expires_world_tick=expires,
        )
        self.vouchers[vid] = voucher
        self._post_material(
            f"mat-voucher-{vid}", sender="买家世界",
            source=BacklogSource.CROSS_DOMAIN,
            domain="buyer-world",
            payload={"material": "voucher", **voucher.to_dict()},
        )
        decision = {
            "kind": "voucher_issued",
            "voucher_id": vid, "order_id": order_id,
            "face": FACE_VOUCHER,
            "issued_world_tick": voucher.issued_world_tick,
            "expires_world_tick": expires,
        }
        return {"detail": f"发出取货券 {vid}（{order_id}），券面与另一张完全相同，"
                          f"买家世界 tick={voucher.issued_world_tick} 发出、tick={expires} 到期。"}, decision

    def _act_place_flowers(self, args):
        sid = args["seal_id"]
        order_id = args["order_id"]
        bid = args["bouquet_id"]
        name = args["name"]
        limit = int(args["age_limit"])
        did = args["deposit_id"]
        amount = int(args["amount"])
        placed = int(args.get("placed_box_tick", self.box.now))
        bouquet = FlowerBouquet(bid, name, placed, limit)
        deposit = Deposit(did, order_id, sid, amount)
        parcel = Parcel(seal_id=sid, order_id=order_id, bouquet=bouquet, deposit=deposit)
        self.parcels[sid] = parcel
        self._post_material(
            f"mat-flower-{bid}", sender="寄售人",
            source=BacklogSource.EXTERNAL_OPERATOR,
            payload={"material": "flowers", **bouquet.to_dict(),
                     "deposit_id": did, "deposit_amount": amount, "seal_id": sid},
        )
        decision = {
            "kind": "flowers_placed", "seal_id": sid, "order_id": order_id,
            "bouquet_id": bid, "name": name,
            "placed_box_tick": placed, "age_limit": limit,
            "deposit_id": did, "deposit_amount": amount,
        }
        return {"detail": f"花束 {bid}「{name}」入封箱位 {sid}，箱内 tick={placed} 起算花龄，"
                          f"花龄上限 {limit}；押金 {did}={amount} 同箱托管。"}, decision

    def _act_seal_parcel(self, args):
        sid = args["seal_id"]
        parcel = self.parcels[sid]
        evidence = SealEvidence(
            seal_id=sid, order_id=parcel.order_id,
            bouquet_id=parcel.bouquet.bouquet_id,
            deposit_id=parcel.deposit.deposit_id,
            sealed_world_tick=self.world.now,
            sealed_box_tick=self.box.now,
            token=f"SEAL-TOKEN-{sid}",
        )
        self.manifest[sid] = evidence
        self.evidence_register[sid] = parcel.order_id
        parcel.sealed = True
        self._post_material(
            f"mat-seal-{sid}", sender=CABINET_ROOM,
            source=BacklogSource.INTERNAL_FREEZE,
            kind=EventKind.CUSTOM,
            payload={"material": "seal_evidence", **evidence.to_dict()},
        )
        decision = {"kind": "sealed", **evidence.to_dict()}
        return {"detail": f"封箱 {sid}：封箱证据 {evidence.token} 写下定位 "
                          f"{sid} → {parcel.order_id}（花 {parcel.bouquet.bouquet_id}/"
                          f"押金 {parcel.deposit.deposit_id}），双时钟读数 "
                          f"W={self.world.now}/B={self.box.now}。"}, decision

    def _act_open_cabinet(self, args):
        self.opened = True
        for parcel in self.parcels.values():
            parcel.opened = True
        applied = self.engine.resume_room(CABINET_ROOM)
        ids = [a.event_id for a in applied]
        return {"detail": f"开箱：柜内材料积压在买家世界 tick={self.world.now} 恢复核定，"
                          f"采用 {len(ids)} 份旧材料：{', '.join(ids) or '无'}。"}, None

    def _act_observe_faces(self, args):
        faces = {v.face for v in self.vouchers.values()}
        identical = len(faces) == 1
        decision = {
            "kind": "faces_observed",
            "face": next(iter(faces)) if faces else None,
            "identical": identical,
            "note": "开箱时两种券面完全相同；券面无法把取货券定位到具体封箱位，"
                    "身份只能依靠封箱证据与台账。",
        }
        return {"detail": "开箱核验券面：两张取货券文案、版式完全相同，券面不含委托差异。"}, decision

    def _act_swap_evidence(self, args):
        a, b = args["seal_a"], args["seal_b"]
        record = self.swap_seal_evidence(a, b)
        loc = self._divergence_at_current_swap()
        decision = {
            "kind": "evidence_swapped",
            "first_divergence": loc.to_dict() if loc else None,
            "routing_change": self._routing_change(),
        }
        return {"detail": f"交换 {a}/{b} 的封箱证据登记：定位由 "
                          f"{a}→{record['before'][a]}、{b}→{record['before'][b]} "
                          f"改为 {a}→{record['after'][a]}、{b}→{record['after'][b]}；"
                          f"柜台据此定位到的花与押金随之改变。"}, decision

    def _divergence_at_current_swap(self):
        """交换节点尚未入图时，把交换后的当前登记作为轨迹末点计算首次分歧。"""
        node_id = f"n{len(self.map.nodes):02d}_swap_evidence"
        manifest_view = {sid: ev.order_id for sid, ev in self.manifest.items()}
        trace_a = [(n.node_id, {"register": self._manifest_view(n.snapshot)})
                   for n in self.map.nodes]
        trace_b = [(n.node_id, {"register": n.snapshot["evidence_register"]})
                   for n in self.map.nodes]
        trace_a.append((node_id, {"register": dict(manifest_view)}))
        trace_b.append((node_id, {"register": dict(self.evidence_register)}))
        return locate_first_divergence(trace_a, trace_b)

    @staticmethod
    def _manifest_view(snapshot: dict) -> dict:
        return {sid: e["order_id"] for sid, e in snapshot["manifest"].items()}

    def _act_evaluate_naive_freshness(self, args):
        vid = args["voucher_id"]
        trap = self.naive_freshness_release(vid)
        self.policy_traps.append(trap)
        decision = {"kind": "naive_freshness_check", **trap}
        return {"detail": "捷径一（只按花新鲜程度放行）核定：" + trap["consequence"]}, decision

    def _act_evaluate_naive_expiry_clear(self, args):
        vid = args["voucher_id"]
        trap = self.naive_expiry_clear(vid)
        self.policy_traps.append(trap)
        decision = {"kind": "naive_expiry_clear_check", **trap}
        return {"detail": "捷径二（只按券到期清柜退款）核定：" + trap["consequence"]}, decision

    def _act_restore_localization(self, args):
        restored = self.restore_localization()
        return {"detail": "按可回走地图中封箱当时的 manifest 重新定位，"
                          "封箱证据登记恢复为早先的决定。"}, {"kind": "localization_restored",
                                                          "register": restored}

    def _act_query_counter(self, args):
        rows = self.counter_available_flowers()
        board = [r.to_dict() for r in self.counter_board()]
        decision = {
            "kind": "counter_query",
            "world_tick": self.world.now, "box_tick": self.box.now,
            "counter_available": [r.bouquet_id for r in rows],
            "counter_board": board,
            "rule": "柜台可取的花须同时通过：买家世界券有效、箱内花未过龄、"
                    "封箱证据定位一致、柜已开箱。",
        }
        return {"detail": "交付时查「柜台能取的花」："
                          + (", ".join(r.bouquet_id for r in rows) or "无")
                          + "（逐行核定见快照 counter_board）。"}, decision

    def _act_deliver(self, args):
        vid = args["voucher_id"]
        use_manifest = bool(args.get("use_manifest", False))
        record = self.deliver(vid, use_manifest=use_manifest,
                              seal_id=args.get("seal_id"))
        decision = {"kind": "delivery_completed", **record.to_dict()}
        return {"detail": f"交付完成：{record.voucher_id} 凭有效券取走 {record.bouquet_id}，"
                          f"押金 {record.deposit_id} 退款 {record.refund_amount}。"}, decision

    def _act_dispose_branch(self, args):
        vid = args["voucher_id"]
        disposition = self.dispose_expired_branch(vid)
        self.dispositions[disposition["order_id"]] = disposition
        decision = {"kind": "branch_disposed", **disposition}
        return {"detail": f"「{vid}」带旧材料继续办理：{disposition['summary']}"}, decision

    def _act_close_editing(self, args):
        self.closed_editing = True
        digest = self.decisions_digest()
        return {"detail": f"冻结房间侧编辑关闭，成件封卷（决定摘要 digest={digest[:12]}…），"
                          f"交世界时钟关卡作者重新打开核对。",
                }, {"kind": "editing_closed", "digest": digest}

    # ---- 核定规则 ---------------------------------------------------------

    def swap_seal_evidence(self, seal_a: str, seal_b: str) -> dict:
        """交换两份封箱证据的当前登记绑定（物理箱与花/押金不动）。"""
        before = dict(self.evidence_register)
        oa, ob = self.evidence_register[seal_a], self.evidence_register[seal_b]
        self.evidence_register[seal_a], self.evidence_register[seal_b] = ob, oa
        record = {
            "action": "swap_evidence", "seal_a": seal_a, "seal_b": seal_b,
            "before": before,
            "after": dict(self.evidence_register),
            "world_tick": self.world.now, "box_tick": self.box.now,
        }
        self.swap_log.append(record)
        return record

    def restore_localization(self) -> dict[str, str]:
        """按封箱 manifest（地图记录的早先决定）恢复当前定位登记。"""
        restored = {sid: ev.order_id for sid, ev in self.manifest.items()}
        self.evidence_register = dict(restored)
        return dict(restored)

    def _register_for(self, use_manifest: bool) -> dict[str, str]:
        if use_manifest:
            return {sid: ev.order_id for sid, ev in self.manifest.items()}
        return dict(self.evidence_register)

    def seal_for_order(self, order_id: str, *, use_manifest: bool = False) -> str | None:
        register = self._register_for(use_manifest)
        for sid, oid in register.items():
            if oid == order_id:
                return sid
        return None

    def counter_board(self, *, at_world: int | None = None, at_box: int | None = None,
                      use_manifest: bool = False) -> list[CounterFlower]:
        """逐封箱位给出柜台核定行（含被阻断原因）。"""
        w = self.world.now if at_world is None else at_world
        b = self.box.now if at_box is None else at_box
        register = self._register_for(use_manifest)
        rows: list[CounterFlower] = []
        for sid, parcel in self.parcels.items():
            order_id = register.get(sid)
            voucher = self.vouchers.get(
                next((v.voucher_id for v in self.vouchers.values()
                      if v.order_id == order_id), "")) if order_id else None
            ticket_status = voucher.ticket_status(w) if voucher else "无取货券"
            flower_status = parcel.bouquet.flower_status(b)
            blockers: list[str] = []
            if not self.opened:
                blockers.append("柜未开箱")
            if order_id is None:
                blockers.append("封箱证据缺失定位")
            if ticket_status == TICKET_EXPIRED:
                blockers.append(TICKET_EXPIRED)
            if flower_status == FLOWER_OVER_AGE:
                blockers.append(FLOWER_OVER_AGE)
            rows.append(CounterFlower(
                seal_id=sid, order_id=order_id,
                voucher_id=voucher.voucher_id if voucher else None,
                bouquet_id=parcel.bouquet.bouquet_id,
                bouquet_name=parcel.bouquet.name,
                deposit_id=parcel.deposit.deposit_id,
                deposit_amount=parcel.deposit.amount,
                world_tick=w, box_tick=b,
                ticket_status=ticket_status, flower_status=flower_status,
                available=not blockers, blockers=blockers,
            ))
        return sorted(rows, key=lambda r: r.seal_id)

    def counter_available_flowers(self, *, at_world: int | None = None,
                                  at_box: int | None = None,
                                  use_manifest: bool = False) -> list[CounterFlower]:
        """交付时查「柜台能取的花」：双闸门 + 证据定位全部通过的行。"""
        return [r for r in self.counter_board(
            at_world=at_world, at_box=at_box, use_manifest=use_manifest) if r.available]

    def route_voucher(self, voucher_id: str, *, use_manifest: bool = False) -> dict:
        """把一张券沿 当前/封箱 manifest 登记 定位到物理封箱位的花与押金。"""
        voucher = self.vouchers[voucher_id]
        sid = self.seal_for_order(voucher.order_id, use_manifest=use_manifest)
        if sid is None:
            return {"voucher_id": voucher_id, "order_id": voucher.order_id,
                    "seal_id": None}
        parcel = self.parcels[sid]
        return {
            "voucher_id": voucher_id,
            "order_id": voucher.order_id,
            "ticket_status": voucher.ticket_status(self.world.now),
            "seal_id": sid,
            "bouquet_id": parcel.bouquet.bouquet_id,
            "bouquet_name": parcel.bouquet.name,
            "flower_status": parcel.bouquet.flower_status(self.box.now),
            "bouquet_age": parcel.bouquet.age(self.box.now),
            "age_limit": parcel.bouquet.age_limit,
            "deposit_id": parcel.deposit.deposit_id,
            "deposit_amount": parcel.deposit.amount,
        }

    def naive_freshness_release(self, voucher_id: str) -> dict:
        """捷径一：只看花新不新鲜就放行（不查买家世界的券到期）。

        在交换后的登记下，逾期券会被定位到另一箱仍未过龄的花，从而得利。
        """
        route = self.route_voucher(voucher_id)
        fresh = route.get("flower_status") == FLOWER_FRESH
        expired = route.get("ticket_status") == TICKET_EXPIRED
        consequence = "按花新鲜程度放行：逾期券得利" if (fresh and expired) else (
            "花已过龄，新鲜度闸门本身不放行" if not fresh else "券未到期，不构成逾期得利")
        return {
            "policy": "freshness_only_release",
            "voucher_id": voucher_id,
            "routed": route,
            "would_release": fresh,
            "ticket_ignored": True,
            "consequence": consequence,
            "injustice": "逾期券得利" if (fresh and expired) else None,
        }

    def naive_expiry_clear(self, voucher_id: str) -> dict:
        """捷径二：券一到期就清柜并按当前登记退押金。

        交换证据后，到期券会沿被交换的登记退到另一笔「未过龄」花束的押金。
        """
        voucher = self.vouchers[voucher_id]
        expired = voucher.is_expired(self.world.now)
        route = self.route_voucher(voucher_id)
        target_fresh = route.get("flower_status") == FLOWER_FRESH
        consequence = "按券到期清柜：错退另一笔未过龄的押金" if (
            expired and target_fresh) else "未触发错退条件"
        return {
            "policy": "expiry_only_clear_and_refund",
            "voucher_id": voucher_id,
            "ticket_expired": expired,
            "routed": route,
            "would_refund_deposit_id": route.get("deposit_id"),
            "would_refund_amount": route.get("deposit_amount"),
            "target_flower_status": route.get("flower_status"),
            "consequence": consequence,
            "wrongful_refund_of_unaged_deposit": bool(expired and target_fresh),
        }

    def deliver(self, voucher_id: str, *, use_manifest: bool = True,
                seal_id: str | None = None) -> DeliveryRecord:
        """正确交付：地图核对封箱证据 → 柜台查询 → 双闸门通过才摘花退押金。"""
        voucher = self.vouchers[voucher_id]
        if voucher.redeemed:
            raise DeliveryRejected(f"{voucher_id} 已兑付，不能重复交付")
        if seal_id is None:
            seal_id = self.seal_for_order(voucher.order_id, use_manifest=use_manifest)
        if seal_id is None or seal_id not in self.parcels:
            raise DeliveryRejected(f"{voucher_id} 无法沿封箱证据定位封箱位")
        row = next((r for r in self.counter_board(use_manifest=use_manifest)
                    if r.seal_id == seal_id), None)
        if row is None or not row.available:
            blockers = row.blockers if row else ["封箱位无核定行"]
            raise DeliveryRejected(f"{voucher_id} 交付被阻断：{'、'.join(blockers)}")
        parcel = self.parcels[seal_id]
        voucher.redeemed = True
        parcel.bouquet.picked = True
        deposit = parcel.deposit
        deposit.status = "refunded"
        deposit.resolved_tick = self.world.now
        deposit.reason = (
            "凭买家世界有效取货券与箱内未过龄花束交付，封箱证据与地图 manifest 核对一致，"
            "押金原路核退")
        self._delivery_seq += 1
        record = DeliveryRecord(
            delivery_id=f"DEL-{self._delivery_seq:03d}",
            seal_id=seal_id, order_id=parcel.order_id,
            voucher_id=voucher_id, bouquet_id=parcel.bouquet.bouquet_id,
            deposit_id=deposit.deposit_id, refund_amount=deposit.amount,
            world_tick=self.world.now, box_tick=self.box.now,
            note=deposit.reason,
        )
        self.deliveries.append(record)
        return record

    def dispose_expired_branch(self, voucher_id: str) -> dict:
        """「票据已到期」分支带旧材料继续办理：不摘花、不错退；本委托押金暂挂。"""
        voucher = self.vouchers[voucher_id]
        route = self.route_voucher(voucher_id, use_manifest=True)
        parcel = self.parcels[route["seal_id"]]
        labels = [voucher.ticket_status(self.world.now),
                  parcel.bouquet.flower_status(self.box.now)]
        deposit = parcel.deposit
        if deposit.status == "escrow":
            deposit.status = "held"
            deposit.resolved_tick = self.world.now
            deposit.reason = (
                "票据已到期且花束已过龄：不得凭过期券摘花，也不按到期清柜跨委托退款；"
                "押金按封箱证据留在本委托名下暂挂，等待寄售人按逾期/过龄规则处理")
        return {
            "branch": "ticket_expired_holdout",
            "voucher_id": voucher_id,
            "order_id": voucher.order_id,
            "seal_id": route["seal_id"],
            "labels": labels,
            "deposit_id": deposit.deposit_id,
            "deposit_amount": deposit.amount,
            "deposit_status": deposit.status,
            "released_flowers": [],
            "refunded_deposit_ids": [],
            "summary": f"{voucher_id} 核定为「{TICKET_EXPIRED}」，"
                       f"对应花束 {parcel.bouquet.bouquet_id} 为「{FLOWER_OVER_AGE}」；"
                       f"旧材料（券/花/封证/押金编号不变）继续在案，"
                       f"押金 {deposit.deposit_id}={deposit.amount} 暂挂，未跨委托错退。",
        }

    # ---- 分歧定位与地图摘要 ----------------------------------------------

    def _routing_change(self) -> dict:
        change = {}
        for vid in (VOUCHER_A, VOUCHER_B):
            before = self.route_voucher(vid, use_manifest=True)
            after = self.route_voucher(vid, use_manifest=False)
            change[vid] = {
                "before": {k: before.get(k) for k in
                           ("order_id", "seal_id", "bouquet_id", "flower_status",
                            "deposit_id", "deposit_amount")},
                "after": {k: after.get(k) for k in
                          ("order_id", "seal_id", "bouquet_id", "flower_status",
                           "deposit_id", "deposit_amount")},
            }
        return change

    def localization_divergence(self):
        """比较 manifest 定位轨迹与当前登记轨迹，返回第一次分歧位置。"""
        trace_manifest = [
            (node.node_id, {"register": self._manifest_view(node.snapshot)})
            for node in self.map.nodes
        ]
        trace_register = [
            (node.node_id, {"register": node.snapshot["evidence_register"]})
            for node in self.map.nodes
        ]
        return locate_first_divergence(trace_manifest, trace_register)

    def decisions_digest(self) -> str:
        payload = canonical_json({
            "nodes": [n.to_dict() for n in self.map.nodes],
            "decisions": self.map.decisions,
        })
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    # ---- 从成件材料重建（世界时钟侧「重新打开」） -------------------------

    def load_materials(self, materials: dict, *, world_tick: int = AUDIT_WORLD_TICK,
                       box_tick: int = AUDIT_BOX_TICK) -> None:
        """从地图成件的 materials 段原样载入旧材料，时钟走到核定时刻。"""
        if world_tick > self.world.now:
            self.world.tick(world_tick - self.world.now)
        if box_tick > self.box.now:
            self.box.tick(box_tick - self.box.now)
        for v in materials.get("vouchers", []):
            self.vouchers[v["voucher_id"]] = PickupVoucher(
                voucher_id=v["voucher_id"], order_id=v["order_id"], face=v["face"],
                issued_world_tick=v["issued_world_tick"],
                expires_world_tick=v["expires_world_tick"],
                redeemed=v.get("redeemed", False))
        bouquet_by_id = {b["bouquet_id"]: FlowerBouquet(
            bouquet_id=b["bouquet_id"], name=b["name"],
            placed_box_tick=b["placed_box_tick"], age_limit=b["age_limit"])
            for b in materials.get("bouquets", [])}
        deposit_by_id = {d["deposit_id"]: Deposit(
            deposit_id=d["deposit_id"], order_id=d["order_id"], seal_id=d["seal_id"],
            amount=d["amount"], status="escrow")
            for d in materials.get("deposits", [])}
        for p in materials.get("parcels", []):
            bouquet = bouquet_by_id[p["bouquet_id"]]
            deposit = deposit_by_id[p["deposit_id"]]
            self.parcels[p["seal_id"]] = Parcel(
                seal_id=p["seal_id"], order_id=p["order_id"],
                bouquet=bouquet, deposit=deposit)
        for e in materials.get("manifest", []):
            evidence = SealEvidence(**{k: e[k] for k in (
                "seal_id", "order_id", "bouquet_id", "deposit_id",
                "sealed_world_tick", "sealed_box_tick", "token")})
            self.manifest[e["seal_id"]] = evidence
            self.evidence_register[e["seal_id"]] = e["order_id"]
        self.opened = True
        for parcel in self.parcels.values():
            parcel.opened = True

    def materials_package(self) -> dict:
        # materials 只保存封箱/发券时的旧材料（不可变台账）；
        # 兑付、摘花、退款、暂挂等运行结果一律由 nodes/decisions/deliveries 承载，
        # 这样世界时钟侧重开成件时能用同一批旧材料从核定时刻重新办理。
        return {
            "face": FACE_VOUCHER,
            "clocks": {
                "buyer_world": "frozen_rooms.clock.WorldClock（经 WorldEngine.clock）",
                "box_inner": "frozen_rooms.flower_delivery.BoxClock",
                "audit_world_tick": AUDIT_WORLD_TICK,
                "audit_box_tick": AUDIT_BOX_TICK,
            },
            "vouchers": [
                {**v.to_dict(), "redeemed": False} for v in self.vouchers.values()
            ],
            "bouquets": [
                {**p.bouquet.to_dict(), "picked": False} for p in self.parcels.values()
            ],
            "deposits": [
                {"deposit_id": p.deposit.deposit_id,
                 "order_id": p.deposit.order_id, "seal_id": p.deposit.seal_id,
                 "amount": p.deposit.amount, "status": "escrow",
                 "resolved_tick": None, "reason": ""}
                for p in self.parcels.values()
            ],
            "parcels": [p.to_dict() for p in self.parcels.values()],
            "manifest": [e.to_dict() for e in self.manifest.values()],
            "envelopes": list(self.envelope_materials),
        }

    def to_package(self, *, verification: dict | None = None) -> dict:
        divergence = self._divergence_summary()
        pkg = {
            "schema": MAP_SCHEMA,
            "scene_id": SCENE_ID,
            "title": self.map.title,
            "face": FACE_VOUCHER,
            "audit_ticks": {"world": AUDIT_WORLD_TICK, "box": AUDIT_BOX_TICK},
            "script": list(self.script),
            "nodes": [n.to_dict() for n in self.map.nodes],
            "decisions": list(self.map.decisions),
            "materials": self.materials_package(),
            "divergence": divergence,
            "policy_traps": list(self.policy_traps),
            "deliveries": [d.to_dict() for d in self.deliveries],
            "dispositions": dict(self.dispositions),
            "closed_editing": self.closed_editing,
            "verification": verification or {},
        }
        pkg["digest"] = package_digest(pkg)
        return pkg

    def _divergence_summary(self) -> dict:
        loc = self.localization_divergence()
        first = loc.to_dict() if loc else None
        swap_node = self.map.find("swap_evidence")
        return {
            "kind": "frozen_room_localization_first_divergence",
            "traces": ["frozen-room-seal-manifest", "swapped-evidence-register"],
            "first_node_id": first["node_id"] if first else swap_node.node_id,
            "first_node_seq": first["index"] if first else swap_node.seq,
            "field": "evidence_register",
            "location": first,
            "before": {sid: ev.order_id for sid, ev in self.manifest.items()},
            "after": dict(swap_node.snapshot["evidence_register"]),
            "routing_change": swap_node.decision["routing_change"],
            "consequence": "交换封箱证据后，到期券 V-01 沿登记从 SEAL-A/B-01/DEP-01"
                           "（花束已过龄）改定位到 SEAL-B/B-02/DEP-02（花龄未过），"
                           "能摘下的花与该退的押金都被改变。",
        }

    # ---- 画面文本 ---------------------------------------------------------

    def panel_text(self) -> str:
        lines = [
            "【冻室寄售柜 · 鲜花交付】",
            f"买家世界时钟 W={self.world.now}（取货券到期基准）　"
            f"箱内时钟 B={self.box.now}（花龄基准）",
            f"开箱券面（两张完全相同）：{FACE_VOUCHER}",
            "",
            "取货券（随买家世界走）：",
        ]
        for vid, v in sorted(self.vouchers.items()):
            lines.append(
                f"  · {vid} → {v.order_id}：{v.ticket_status(self.world.now)}"
                f"（发出 W={v.issued_world_tick}，到期 W={v.expires_world_tick}"
                f"{'，已兑付' if v.redeemed else ''}）")
        lines.append("花束（随箱内时间走）：")
        for sid, p in sorted(self.parcels.items()):
            b = p.bouquet
            lines.append(
                f"  · {b.bouquet_id}「{b.name}」@{sid}：花龄 {b.age(self.box.now)}"
                f"/上限 {b.age_limit} → {b.flower_status(self.box.now)}"
                f"{'，已摘下' if b.picked else ''}；押金 {p.deposit.deposit_id}="
                f"{p.deposit.amount}（{p.deposit.status}）")
        lines.append("封箱证据定位（当前登记 → 封箱 manifest）：")
        for sid in sorted(self.parcels):
            lines.append(f"  · {sid}：当前 {self.evidence_register.get(sid)}"
                         f" / 封箱 {self.manifest[sid].order_id}")
        avail = self.counter_available_flowers()
        lines.append("交付时柜台能取的花：" + (", ".join(r.bouquet_id for r in avail) or "无"))
        for trap in self.policy_traps:
            lines.append(f"  捷径核验·{trap['policy']}：{trap['consequence']}")
        for d in self.deliveries:
            lines.append(f"  交付 {d.delivery_id}：{d.voucher_id}→{d.bouquet_id}，"
                         f"退押金 {d.deposit_id}={d.refund_amount}")
        for disp in self.dispositions.values():
            lines.append(f"  分支处置：{disp['summary']}")
        div = self._divergence_summary()
        lines.append(f"可回走地图：{len(self.map.nodes)} 个检查点；"
                     f"第一次分歧定位在 {div['first_node_id']}（交换封箱证据）。")
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# 定位第一次分歧
# ---------------------------------------------------------------------------


@dataclass
class DivergenceLocation:
    node_id: str
    index: int
    field: str
    trace_a_value: object
    trace_b_value: object

    def to_dict(self) -> dict:
        return {
            "node_id": self.node_id,
            "index": self.index,
            "field": self.field,
            "trace_a_value": self.trace_a_value,
            "trace_b_value": self.trace_b_value,
        }


def locate_first_divergence(trace_a: list[tuple[str, dict]],
                            trace_b: list[tuple[str, dict]],
                            field: str = "register") -> DivergenceLocation | None:
    """按检查点顺序比较两条 ``(node_id, view)`` 轨迹，返回第一次分歧。

    视图为 ``{"register": {...}}`` 时比较其中的登记映射；节点数不一致也在
    较短序列结束后由调用方的快照核对覆盖。
    """
    for index, ((id_a, view_a), (id_b, view_b)) in enumerate(zip(trace_a, trace_b)):
        if id_a != id_b:
            return DivergenceLocation(id_a, index, "node_id", id_a, id_b)
        va = view_a.get(field, view_a)
        vb = view_b.get(field, view_b)
        if va != vb:
            return DivergenceLocation(id_a, index, field, va, vb)
    if len(trace_a) != len(trace_b):
        longer = trace_a if len(trace_a) > len(trace_b) else trace_b
        nid = longer[min(len(trace_a), len(trace_b))][0]
        return DivergenceLocation(nid, min(len(trace_a), len(trace_b)),
                                  "length", len(trace_a), len(trace_b))
    return None


# ---------------------------------------------------------------------------
# 规范脚本：首跑与地图重走共用
# ---------------------------------------------------------------------------


def canonical_script() -> list[dict]:
    """冻室寄售柜鲜花交付的标准操作序列（23 个检查点，交换点固定为 n15）。"""
    return [
        {"action": "start", "args": {}},
        {"action": "freeze_cabinet", "args": {}},
        {"action": "place_flowers", "args": {
            "seal_id": SEAL_A, "order_id": ORDER_A, "bouquet_id": BOUQUET_A,
            "name": "红玫瑰·初雪束", "placed_box_tick": 0, "age_limit": 4,
            "deposit_id": DEPOSIT_A, "amount": 120}},
        {"action": "seal_parcel", "args": {"seal_id": SEAL_A}},
        {"action": "advance_world", "args": {"steps": 1}},
        {"action": "issue_voucher", "args": {
            "voucher_id": VOUCHER_A, "order_id": ORDER_A, "expires_at": 6}},
        {"action": "advance_world", "args": {"steps": 1}},
        {"action": "advance_box", "args": {"steps": 2}},
        {"action": "place_flowers", "args": {
            "seal_id": SEAL_B, "order_id": ORDER_B, "bouquet_id": BOUQUET_B,
            "name": "铃兰·晨露束", "placed_box_tick": 2, "age_limit": 7,
            "deposit_id": DEPOSIT_B, "amount": 200}},
        {"action": "issue_voucher", "args": {
            "voucher_id": VOUCHER_B, "order_id": ORDER_B, "expires_at": 12}},
        {"action": "seal_parcel", "args": {"seal_id": SEAL_B}},
        {"action": "advance_world", "args": {"steps": 6}},
        {"action": "advance_box", "args": {"steps": 6}},
        {"action": "open_cabinet", "args": {}},
        {"action": "observe_faces", "args": {}},
        {"action": "swap_evidence", "args": {"seal_a": SEAL_A, "seal_b": SEAL_B}},
        {"action": "evaluate_naive_freshness", "args": {"voucher_id": VOUCHER_A}},
        {"action": "evaluate_naive_expiry_clear", "args": {"voucher_id": VOUCHER_A}},
        {"action": "restore_localization", "args": {}},
        {"action": "query_counter", "args": {}},
        {"action": "deliver", "args": {"voucher_id": VOUCHER_B, "use_manifest": True}},
        {"action": "dispose_branch", "args": {"voucher_id": VOUCHER_A}},
        {"action": "close_editing", "args": {}},
    ]


def run_script(script: list[dict] | None = None,
               commission: FlowerDeliveryCommission | None = None) -> FlowerDeliveryCommission:
    commission = commission or FlowerDeliveryCommission()
    for step in script if script is not None else canonical_script():
        commission.step(step["action"], step.get("args", {}))
    return commission


def build_canonical_commission() -> FlowerDeliveryCommission:
    """世界时钟场景一键载入的标准委托（GUI 与测试同源）。"""
    return run_script(canonical_script())


def reproduce_bouquet_over_age() -> dict:
    """从世界时钟场景再现「花束已过龄」当时的操作。

    返回产生过龄结论的地图节点与操作链；该结论由规范脚本中
    「B-01 箱内 t=0 入箱、花龄上限 4、箱内钟再走 6 到 B=8」的同一组操作产生。
    """
    commission = build_canonical_commission()
    target = None
    for node in commission.map.nodes:
        b = node.snapshot["bouquets"].get(BOUQUET_A)
        if b and b["flower_status"] == FLOWER_OVER_AGE:
            target = node
            break
    assert target is not None
    return {
        "scene_id": SCENE_ID,
        "bouquet_id": BOUQUET_A,
        "node_id": target.node_id,
        "world_tick": target.world_tick,
        "box_tick": target.box_tick,
        "age": target.snapshot["bouquets"][BOUQUET_A]["age"],
        "age_limit": target.snapshot["bouquets"][BOUQUET_A]["age_limit"],
        "result": FLOWER_OVER_AGE,
        "operations": [
            {"action": "place_flowers",
             "args": {"bouquet_id": BOUQUET_A, "placed_box_tick": 0, "age_limit": 4}},
            {"action": "advance_box", "args": {"steps": 6}},
        ],
        "reproduced_by": "frozen_rooms.flower_delivery.build_canonical_commission",
    }


# ---------------------------------------------------------------------------
# 成件序列化、地图回走核对与「票据已到期」留出检验（世界时钟另一角度）
# ---------------------------------------------------------------------------


def canonical_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def package_digest(pkg: dict) -> str:
    payload = canonical_json({
        "script": pkg.get("script"),
        "nodes": pkg.get("nodes"),
        "decisions": pkg.get("decisions"),
        "materials": pkg.get("materials"),
        "divergence": pkg.get("divergence"),
        "policy_traps": pkg.get("policy_traps"),
    })
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def replay_package(pkg: dict) -> dict:
    """用成件里的脚本在全新委托上重走地图，逐节点比对快照。"""
    commission = run_script(pkg.get("script") or canonical_script())
    recorded = pkg.get("nodes", [])
    mismatches: list[dict] = []
    if len(commission.map.nodes) != len(recorded):
        mismatches.append({"kind": "node_count",
                           "replayed": len(commission.map.nodes),
                           "recorded": len(recorded)})
    for replayed, old in zip(commission.map.nodes, recorded):
        if replayed.node_id != old.get("node_id"):
            mismatches.append({"kind": "node_id",
                               "replayed": replayed.node_id,
                               "recorded": old.get("node_id")})
        if replayed.snapshot != old.get("snapshot"):
            diffs = _snapshot_diff(replayed.snapshot, old.get("snapshot", {}))
            mismatches.append({"kind": "snapshot", "node_id": replayed.node_id,
                               "diffs": diffs[:12]})
    return {
        "ok": not mismatches,
        "nodes_checked": min(len(commission.map.nodes), len(recorded)),
        "mismatches": mismatches,
        "commission": commission,
    }


def _snapshot_diff(a: dict, b: dict, prefix: str = "") -> list[dict]:
    diffs = []
    keys = set(a) | set(b)
    for key in sorted(keys):
        path = f"{prefix}.{key}" if prefix else key
        va, vb = a.get(key, "<missing>"), b.get(key, "<missing>")
        if isinstance(va, dict) and isinstance(vb, dict):
            diffs.extend(_snapshot_diff(va, vb, path))
        elif va != vb:
            diffs.append({"path": path, "replayed": va, "recorded": vb})
    return diffs


def build_world_scene_mail_order(envelopes: list[dict], *, reverse_backlog: bool = False) -> list[str]:
    """把成件中的旧材料以 MailEnvelope 投入独立世界时钟场景，恢复时核定。

    反转积压列表后结果必须仍按 ``(execute_tick, event_id)`` 采用——
    缓存次序不得冒充因果，这是原工程的核心断言在新委托上的延续。
    """
    engine = WorldEngine(room_a_id=CABINET_ROOM, room_b_id=COUNTER_ROOM)
    engine.freeze(CABINET_ROOM)
    room = engine.room(CABINET_ROOM)
    for d in envelopes:
        env = MailEnvelope(
            event_id=d["event_id"],
            sender=d["sender"],
            recipient=CABINET_ROOM,
            kind=EventKind(d.get("kind", EventKind.CUSTOM.value)),
            sent_tick=d["sent_tick"],
            execute_tick=d["execute_tick"],
            source=BacklogSource(d["source_label"]),
            domain=d.get("domain", "flower-commission"),
            payload=dict(d.get("payload", {})),
        )
        room.receive(env, engine.now)
    engine.tick(AUDIT_WORLD_TICK)
    if reverse_backlog:
        room.backlog.reverse()
    applied = engine.resume_room(CABINET_ROOM)
    return [a.event_id for a in applied]


def run_ticket_expired_holdout(pkg: dict) -> dict:
    """「票据已到期」留出检验：从世界时钟场景另一个角度重走该分支。

    不使用首跑内存对象，只重新打开成件 JSON 中的旧材料与地图脚本：
    1. 地图脚本在全新 ``WorldEngine`` 委托上回走并逐点核对；
    2. 旧材料信封在独立世界时钟场景中按原 tick 投递，正反两种积压次序同果；
    3. 从 materials 原样重建审计态，重算第一次分歧、两条捷径后果与正确交付。
    """
    checks: dict[str, object] = {}

    replay = replay_package(pkg)
    checks["map_replay_matches"] = replay["ok"]

    envelopes = pkg.get("materials", {}).get("envelopes", [])
    order_normal = build_world_scene_mail_order(envelopes, reverse_backlog=False)
    order_reversed = build_world_scene_mail_order(envelopes, reverse_backlog=True)
    expected_order = [
        eid for _, eid in sorted(
            (d["execute_tick"], d["event_id"]) for d in envelopes)
    ]
    checks["mail_order_invariant"] = (
        order_normal == order_reversed == expected_order)
    checks["mail_adopted_order"] = order_normal

    scene = FlowerDeliveryCommission()
    scene.load_materials(pkg.get("materials", {}))
    checks["face_identical"] = len({v.face for v in scene.vouchers.values()}) == 1
    checks["ticket_expired_V01"] = (
        scene.vouchers[VOUCHER_A].ticket_status(AUDIT_WORLD_TICK) == TICKET_EXPIRED)
    checks["ticket_valid_V02"] = (
        scene.vouchers[VOUCHER_B].ticket_status(AUDIT_WORLD_TICK) == TICKET_VALID)
    checks["bouquet_over_age_B01"] = (
        scene.parcels[SEAL_A].bouquet.flower_status(AUDIT_BOX_TICK) == FLOWER_OVER_AGE)
    checks["bouquet_fresh_B02"] = (
        scene.parcels[SEAL_B].bouquet.flower_status(AUDIT_BOX_TICK) == FLOWER_FRESH)

    # 第一次分歧：用成件地图节点投影两条定位轨迹并现场重算。
    manifest_trace, register_trace = [], []
    for node in pkg.get("nodes", []):
        snap = node["snapshot"]
        manifest_trace.append((node["node_id"], {
            "register": {sid: e["order_id"] for sid, e in snap["manifest"].items()}}))
        register_trace.append((node["node_id"], {"register": snap["evidence_register"]}))
    loc = locate_first_divergence(manifest_trace, register_trace)
    recorded_div = pkg.get("divergence", {}).get("first_node_id")
    checks["first_divergence_located"] = bool(loc) and loc.node_id == recorded_div == "n15_swap_evidence"

    # 交换证据后两条捷径的错误后果必须与地图记录一致。
    scene.swap_seal_evidence(SEAL_A, SEAL_B)
    trap_fresh = scene.naive_freshness_release(VOUCHER_A)
    trap_clear = scene.naive_expiry_clear(VOUCHER_A)
    checks["freshness_shortcut_benefits_expired_ticket"] = (
        trap_fresh["injustice"] == "逾期券得利"
        and trap_fresh["routed"]["bouquet_id"] == BOUQUET_B
        and trap_fresh["routed"]["deposit_id"] == DEPOSIT_B)
    checks["expiry_clear_misrefunds_unaged_deposit"] = (
        trap_clear["wrongful_refund_of_unaged_deposit"]
        and trap_clear["would_refund_deposit_id"] == DEPOSIT_B
        and trap_clear["target_flower_status"] == FLOWER_FRESH)

    # 地图引导恢复封箱定位后，正确办理：柜台能取的花只有 B-02，交付并退 DEP-02；
    # 「票据已到期」分支带旧材料继续处置，DEP-01 暂挂、不被错退。
    scene.restore_localization()
    available = [r.bouquet_id for r in scene.counter_available_flowers()]
    checks["map_guided_counter_only_B02"] = available == [BOUQUET_B]
    delivery = scene.deliver(VOUCHER_B, use_manifest=True)
    disposition = scene.dispose_expired_branch(VOUCHER_A)
    checks["correct_delivery_refunds_DEP02"] = (
        delivery.bouquet_id == BOUQUET_B and delivery.deposit_id == DEPOSIT_B
        and scene.parcels[SEAL_B].deposit.status == "refunded"
        and scene.parcels[SEAL_B].deposit.amount == 200)
    checks["expired_branch_continues_with_old_materials"] = (
        disposition["labels"] == [TICKET_EXPIRED, FLOWER_OVER_AGE]
        and scene.parcels[SEAL_A].deposit.status == "held"
        and scene.parcels[SEAL_A].deposit.amount == 120
        and not scene.vouchers[VOUCHER_A].redeemed)
    old_ids = {d["event_id"] for d in envelopes}
    checks["old_materials_ids_preserved"] = {
        "mat-voucher-V-01", "mat-voucher-V-02", "mat-flower-B-01",
        "mat-flower-B-02", "mat-seal-SEAL-A", "mat-seal-SEAL-B",
    } <= old_ids

    passed = all(bool(v) for v in checks.values())
    return {
        "name": "票据已到期 · 留出检验",
        "angle": "世界时钟场景（WorldEngine + MailEnvelope 积压核定），从成件 JSON 重开",
        "branch": "ticket-expired",
        "passed": passed,
        "checks": checks,
        "first_divergence_node": loc.node_id if loc else None,
        "continuation": {
            "delivered": delivery.to_dict(),
            "expired_disposition": disposition,
        },
    }


def build_artifact() -> dict:
    """跑规范脚本 → 地图自走核对 → 留出检验 → 组装成件。"""
    commission = build_canonical_commission()
    pkg = commission.to_package()
    replay = replay_package(pkg)
    holdout = run_ticket_expired_holdout(pkg)
    pkg["replay"] = {
        "ok": replay["ok"],
        "nodes_checked": replay["nodes_checked"],
        "mismatches": replay["mismatches"],
    }
    pkg["holdout"] = holdout
    pkg["reproduction"] = reproduce_bouquet_over_age()
    # verification 段承载最终核验结论；digest 覆盖的是早先决定，不含核验报告。
    pkg["verification"] = {
        "map_replay_ok": replay["ok"],
        "holdout_passed": holdout["passed"],
        "artifact_ready": replay["ok"] and holdout["passed"],
    }
    pkg["digest"] = package_digest(pkg)
    return pkg


def write_map_artifact(path: Path | str = DOCS_MAP_PATH) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    pkg = build_artifact()
    path.write_text(json.dumps(pkg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def verify_artifact(source: Path | str | dict = DOCS_MAP_PATH) -> dict:
    """世界时钟关卡作者重新打开实际收到的成件，由可回走地图核对早先决定。"""
    if isinstance(source, dict):
        pkg = source
        loaded_from = "<in-memory>"
    else:
        path = Path(source)
        pkg = json.loads(path.read_text(encoding="utf-8"))
        loaded_from = str(path)
    recorded_digest = pkg.get("digest")
    recomputed = package_digest(pkg)
    digest_ok = recorded_digest == recomputed
    replay = replay_package(pkg)
    holdout = run_ticket_expired_holdout(pkg)
    passed = digest_ok and replay["ok"] and holdout["passed"]
    return {
        "ok": passed,
        "loaded_from": loaded_from,
        "digest_ok": digest_ok,
        "digest": recorded_digest,
        "map_replay": {"ok": replay["ok"], "nodes_checked": replay["nodes_checked"],
                       "mismatches": replay["mismatches"]},
        "holdout": {"passed": holdout["passed"], "checks": holdout["checks"],
                    "first_divergence_node": holdout["first_divergence_node"]},
    }


def format_holdout_report(report: dict) -> str:
    lines = [f"【留出检验】{report['name']}（{report['angle']}）",
             f"结论：{'通过' if report['passed'] else '未通过'}",
             f"第一次分歧位置：{report.get('first_divergence_node')}"]
    for name, ok in report["checks"].items():
        if isinstance(ok, bool):
            lines.append(f"  [{'✓' if ok else '✗'}] {name}")
    cont = report.get("continuation", {})
    if cont:
        d = cont.get("delivered", {})
        lines.append(f"  重走交付：{d.get('voucher_id')}→{d.get('bouquet_id')}，"
                     f"退 {d.get('deposit_id')}={d.get('refund_amount')}")
        disp = cont.get("expired_disposition", {})
        lines.append(f"  到期分支：{disp.get('summary', '')}")
    return "\n".join(lines)


def source_code_safe(source: BacklogSource) -> str:
    from .sources import SOURCE_CODES
    return SOURCE_CODES[source]


# ---------------------------------------------------------------------------
# 命令行：build / verify / replay
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python3 -m frozen_rooms.flower_delivery",
        description="冻室寄售柜的鲜花交付：生成/核验可回走地图成件")
    sub = parser.add_subparsers(dest="command", required=True)
    p_build = sub.add_parser("build", help="跑规范委托并写出地图成件 JSON")
    p_build.add_argument("--out", default=str(DOCS_MAP_PATH))
    p_verify = sub.add_parser("verify", help="重新打开成件并按地图核对")
    p_verify.add_argument("--map", default=str(DOCS_MAP_PATH))
    p_replay = sub.add_parser("replay", help="打印地图检查点回走序列")
    p_replay.add_argument("--map", default=str(DOCS_MAP_PATH))
    args = parser.parse_args(argv)

    if args.command == "build":
        path = write_map_artifact(args.out)
        pkg = json.loads(path.read_text(encoding="utf-8"))
        print(f"已写出可回走地图成件：{path}")
        print(f"检查点 {len(pkg['nodes'])} 个；第一次分歧："
              f"{pkg['divergence']['first_node_id']}")
        print(f"地图自走：{'OK' if pkg['replay']['ok'] else 'MISMATCH'}；"
              f"留出检验：{'PASS' if pkg['holdout']['passed'] else 'FAIL'}")
        return 0 if pkg["verification"]["artifact_ready"] else 1

    if args.command == "verify":
        report = verify_artifact(args.map)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        print("核验结论：", "全部通过" if report["ok"] else "存在不一致")
        return 0 if report["ok"] else 1

    if args.command == "replay":
        pkg = json.loads(Path(args.map).read_text(encoding="utf-8"))
        for n in pkg["nodes"]:
            print(f"{n['node_id']}  W={n['world_tick']} B={n['box_tick']}  "
                  f"[{n['phase']}] {n['title']}")
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
