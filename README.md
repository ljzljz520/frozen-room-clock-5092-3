# 冻结房间（Frozen Rooms）

一个带**独立图形入口**的事件因果实验：使用者打开可收信的冻结房间即可开始。
两间冻结房各有一枚能唤醒对方的铃；邮差只能在盒盖封住前取走一侧铃舌，
封盒后无法再干预。所有因果由**世界时钟与实体状态**裁定，缓存次序不参与。

## 启动世界时钟场景并打开可收信的冻结房间

图形入口（需要带 tkinter 的 Python）：

```bash
# 方式一：包入口
python3 -m frozen_rooms

# 方式二：快捷脚本
python3 run_gui.py
```

若环境缺少 tkinter（如无头容器），程序会直接打印安装提示
（Debian/Ubuntu：`sudo apt-get install python3-tk`），领域逻辑不受影响。

打开后即可：

1. 顶部 **世界时钟** 条用 `+1 / +5` 推进时间；
2. 两个房间面板上点 **冻结**，房间即成为“可收信的冻结房间”；
3. 用 **外部来信 / 内部摇铃** 向冻结房投信，来信进入下方积压；
4. 用场景条一键载入预置世界时钟场景，或点 **解冻/恢复 / 重试积压** 观察核定结果。

## 操作图：积压事件来源所处的位置

见 [`docs/operation-diagram.svg`](docs/operation-diagram.svg)。
红色箭头标注的**窗口下半部红框面板**就是“积压事件来源”区域，
按三个独立参照分组（代号定义在 `frozen_rooms/sources.py`）：

| 代号 | 含义 | 颜色 |
| --- | --- | --- |
| `INTERNAL_FREEZE` | 冻结内部产生的事件 | 蓝 |
| `CROSS_DOMAIN` | 跨域来信 | 橙 |
| `EXTERNAL_OPERATOR` | 操作者暂停后从外部投递 | 绿 |

## 运行断言

```bash
python3 -m unittest discover -s tests -v
```

共 17 个测试，覆盖以下规则。

### 规则与代码/测试对照

- **两房铃与铃舌、封盒后不可干预**：`frozen_rooms/room.py`
  （`remove_clapper` / `seal_lid` / `InterventionError`）；
  测试 `test_clapper_only_removable_before_seal`、
  `test_sealed_box_blocks_intervention`、`test_sealed_room_rejects_post_seal_intervention`。
- **送达时钟相同、封盒顺序不同的两局**：`frozen_rooms/scenarios.py::two_round_bells`
  与 `test_same_delivery_clock_different_seal_order`。两局摇铃事件都在 tick=2 发出，
  差异只来自铃舌实体状态——第一局甲付出铃舌、第一声来自乙；第二局相反。
- **缓存次序不得冒充游戏因果**：解冻排序键是 `(可执行时刻, 事件 id)`，
  与入列顺序无关；`test_cache_order_does_not_impersonate_causality`
  故意反转积压列表，结果不变。
- **跨域事件按发送时/解冻时收件状态暂存或作废，且两房不互相唤醒**：
  `frozen_rooms/engine.py::_deliver`、`_process_bell_effects`
  （`mark_woken` 保证一枚铃只唤醒一次，无连锁）；
  测试 `test_bell_wakes_other_once_and_no_cascade`。
- **两个互相依赖事件的实际采用时间**：`dependent_events_frozen`
  与 `test_adopted_times_taken_from_entity_state`——发送时 t2/t3，
  解冻 tick=5 时才采用，且前置事件先于依赖事件；
  前置缺失时 `test_dependency_holds_letter_until_retry` 验证可暂停与重试。
- **暂停后外部投递、画面展示积压来源**：`pause_and_external_delivery`
  与 `test_paused_room_collects_sources_and_resumes`；
  冻结内部与跨域来源的区分见 `test_internal_vs_cross_domain_kept_distinct`。
- **恢复时保留源时间与可执行时刻**：`MailEnvelope.sent_tick` 不可变，
  `AppliedEvent.adopted_tick` 记录实体采用时刻（同一测试中同时断言两者）。
- **来信对象在冻结前已注销 → 无效收件者不会被复活**：
  `recipient_deregistered_before_freeze` 与
  `test_dead_recipient_before_freeze_never_revived`（独立断言见
  `test_dead_recipient_is_not_revived`）。
- **冻结期间失去有效身份 → 恢复后可查丢弃原因**：
  `identity_lost_during_freeze` 与
  `test_identity_lost_during_freeze_records_reason`，原因与丢弃 tick 记入死信。
- **为冻结房间建立独立断言**：`tests/test_room.py` 直接对
  `FrozenRoom` / `MailableFrozenRoom` 做不经引擎的独立测试。

## 目录结构

```
frozen_rooms/
  clock.py      世界时钟（单调整数 tick）
  sources.py    积压事件来源的独立参照
  models.py     信件、死信、事件类型
  room.py       FrozenRoom 与可收信的 MailableFrozenRoom
  engine.py     跨域投递、解冻核定、防互相唤醒、重试
  scenarios.py  可复现的世界时钟场景（GUI 与测试同源）
  gui.py        tkinter 独立图形入口
tests/          17 个 unittest 断言
docs/           操作图 SVG
run_gui.py      图形入口快捷方式
```
