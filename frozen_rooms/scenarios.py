"""可复现场景：两局铃舌局、依赖事件、注销来信、暂停投递、冻室寄售柜鲜花交付。

场景不依赖 GUI，GUI 与测试都调用这里的函数，保证画面演示与断言同源。
"""

from .engine import WorldEngine
from .flower_delivery import (
    build_canonical_commission,
    reproduce_bouquet_over_age,
    run_ticket_expired_holdout,
)
from .models import EventKind


def two_round_bells() -> tuple[WorldEngine, WorldEngine]:
    """送达时钟完全相同、仅封盒/取铃舌顺序不同的两局。

    两房都在 tick=1 冻结、tick=2 各自内部产生摇铃事件（送达时钟相同）。
    邮差在封盒前从一侧取回铃舌；封盒后无法再干预。
    解冻后由铃舌的实体状态决定第一声来自谁，而不是积压缓存的排列顺序。
    """
    rounds = []
    # 第一局：先取甲房铃舌、封甲盒，再封乙盒
    rounds.append(_one_round(take_from="甲房", order=("甲房", "乙房")))
    # 第二局：先取乙房铃舌、封乙盒，再封甲盒（封盒顺序相反）
    rounds.append(_one_round(take_from="乙房", order=("乙房", "甲房")))
    return rounds[0], rounds[1]


def _one_round(take_from: str, order: tuple[str, str]) -> WorldEngine:
    engine = WorldEngine()
    a, b = engine.room_ids

    engine.tick()  # tick=1：同时冻结两房
    engine.freeze(a)
    engine.freeze(b)

    engine.tick()  # tick=2：两房内部在同一时钟各产生一次摇铃
    engine.enqueue_internal(a, "ring-A", kind=EventKind.RING)
    engine.enqueue_internal(b, "ring-B", kind=EventKind.RING)

    # 邮差离开前按本局顺序封盒；封盒房间一侧的铃舌在封盒前取走
    for room_id in order:
        if room_id == take_from:
            engine.remove_clapper(room_id, by="postman")
        engine.seal_lid(room_id)

    # 任意时刻尝试干预已封盒房间都会失败（测试中另行断言）
    engine.tick()  # tick=3：解冻
    engine.resume_room(a)
    engine.resume_room(b)
    return engine


def dependent_events_frozen() -> WorldEngine:
    """向冻住的房间先后投入两个互相依赖的事件。

    解冻时以实体（世界时钟）状态核对它们实际采用的时间：
    两者都在解冻 tick 才被采用，且前置事件先于依赖事件，与插入顺序的因果一致。
    """
    engine = WorldEngine()
    room = engine.room_ids[0]
    engine.tick()                      # tick=1 冻结
    engine.freeze(room)
    engine.tick()                      # tick=2 投入前置事件
    engine.inject_external(room, "evt-1", payload={"step": 1})
    engine.tick()                      # tick=3 投入依赖事件
    engine.inject_external(
        room, "evt-2", kind=EventKind.DEPENDS, payload={"depends_on": "evt-1"}
    )
    engine.tick(2)                     # tick=5 解冻
    engine.resume_room(room)
    return engine


def recipient_deregistered_before_freeze() -> WorldEngine:
    """来信对象在冻结前已注销：信作废，之后身份恢复也不会被复活。"""
    engine = WorldEngine()
    a, b = engine.room_ids
    engine.tick()                      # tick=1
    engine.deregister(b)               # 乙在冻结前注销
    engine.freeze(a)
    engine.freeze(b)
    engine.tick()                      # tick=2 来信
    engine.send_cross_domain(a, "mail-to-dead")
    engine.tick()                      # tick=3 身份恢复后再解冻
    engine.register(b)
    engine.resume_room(a)
    engine.resume_room(b)
    return engine


def identity_lost_during_freeze() -> WorldEngine:
    """收信者在冻结期间失去有效身份：恢复后可查看被丢弃来信的原因。"""
    engine = WorldEngine()
    a, b = engine.room_ids
    engine.tick()                      # tick=1 冻结
    engine.freeze(a)
    engine.freeze(b)
    engine.tick()                      # tick=2 来信先暂存
    record = engine.send_cross_domain(a, "mail-pending")
    assert record.verdict == "buffered"
    engine.tick()                      # tick=3 冻结期间注销
    engine.deregister(b)
    engine.tick()                      # tick=4 解冻：暂存信因身份失效作废
    engine.resume_room(a)
    engine.resume_room(b)
    return engine


def pause_and_external_delivery() -> WorldEngine:
    """操作者暂停房间后从外部投递事件，画面可展示积压来源；随后重试。"""
    engine = WorldEngine()
    a, b = engine.room_ids
    engine.tick()                      # tick=1 暂停
    engine.pause(a)
    engine.tick()                      # tick=2 外部投递（暂停房）
    engine.inject_external(a, "ext-1")
    engine.tick()                      # tick=3 跨域来信（暂停房）
    engine.send_cross_domain(b, "cross-1")
    engine.tick()                      # tick=4 恢复
    engine.resume_room(a)
    return engine


# ---------------------------------------------------------------------------
# 冻室寄售柜的鲜花交付（世界时钟场景新增委托）
# ---------------------------------------------------------------------------


def flower_consignment_delivery():
    """「冻室寄售柜的鲜花交付」标准委托：23 个可回走检查点的完整一局。

    双时钟裁定：花龄随箱内时钟、取货券随买家世界时钟；开箱时两券面完全相同；
    n15 交换封箱证据是冻结房间定位结果第一次分歧的位置；地图引导恢复封箱
    manifest 后，交付时柜台能取的花只有 B-02，正确退 DEP-02；
    「票据已到期」的 V-01/B-01 分支带旧材料继续处置，DEP-01 暂挂不错退。
    """
    return build_canonical_commission()


def flower_bouquet_over_age_reproduction() -> dict:
    """从世界时钟场景再现「花束已过龄」当时的同一组操作与检查点。"""
    return reproduce_bouquet_over_age()


def flower_ticket_expired_holdout() -> dict:
    """以「票据已到期」作留出检验：在世界时钟场景从另一角度重走并出报告。"""
    commission = build_canonical_commission()
    return run_ticket_expired_holdout(commission.to_package())
