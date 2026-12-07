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
4. 用场景条一键载入预置世界时钟场景，或点 **解冻/恢复 / 重试积压** 观察核定结果；
5. 用场景条第二行或下方 **冻室寄售柜的鲜花交付** 面板载入新委托，
   三个按钮分别做标准地图回走、「票据已到期」留出重走、重新打开磁盘成件核对。

## 新委托：冻室寄售柜的鲜花交付

世界时钟关卡的新增委托（`frozen_rooms/flower_delivery.py`，场景入口
`frozen_rooms/scenarios.py::flower_consignment_delivery`），全部使用原工程的
`WorldClock` / `WorldEngine` / `MailEnvelope` 素材，没有另起计时与投递管线。

### 规则如何落到可测行为

- **双时钟**：花龄随独立的箱内整数钟 `BoxClock(WorldClock)`
  （`age = box_now - placed_box_tick`，`age > age_limit` 为「花束已过龄」，
  等于上限仍算未过）；取货券到期随买家世界钟（`now > expires_world_tick`
  为「票据已到期」，到期 tick 当天仍有效）。审计交叉点 W=8 / B=8：
  V-01（expires=6）已到期而 V-02（expires=12）有效；B-01（t0 入箱、上限 4）
  已过龄而 B-02（t2 入箱、上限 7）未过龄。
- **同面券**：两张取货券的 `face` 是同一段文案
  `FACE_VOUCHER`，券面只写取货规则，不写订单/封箱位/押金，
  因此券面本身不能定位委托（`test_two_voucher_faces_are_exactly_identical`）。
- **封箱证据交换**：封箱证据 manifest 是「封箱位 → 委托/花/押金」的不可变
  定位链；运行时 `evidence_register` 可被 `swap_seal_evidence` 交换。
  标准地图第 15 个检查点 `n15_swap_evidence` 是定位轨迹第一次分歧
  （`locate_first_divergence`，逐节点比较 register 投影视图）：
  交换前 V-01 定位 `SEAL-A / B-01 / DEP-01 / 120 / 花束已过龄`，
  交换后被错误定位到 `SEAL-B / B-02 / DEP-02 / 200 / 花龄未过`。
  这与原工程两局铃舌「同一送达时钟、实体状态分歧决定结果」同构。
- **两条错误捷径都被证伪**（同一交换后审计态上的反例）：
  1. `naive_freshness_release(V-01)` 只按花新鲜放行 → 把**已到期券 V-01**
     配给新鲜的 B-02，结论 `injustice="逾期券得利"`；
  2. `naive_expiry_clear(V-01)` 只按券到期清柜 → 按交换后的错误登记
     退掉 **FL-02 那笔未过龄押金 DEP-02=200**，
     结论 `wrongful_refund_of_unaged_deposit`。
- **正确核定与交付闸门**：`restore_localization()` 用不可变 manifest 恢复登记；
  交付前必须查 `counter_available_flowers(at_world, at_box, use_manifest=True)`
  （题面「交付时查柜台能取的花」）——恢复后双闸门（券有效 + 花未过龄 +
  manifest 定位一致）下柜台唯一可取是 `B-02`（对应 V-02 / FL-02 / DEP-02=200）。
  `deliver("V-02")` 生成 `DEL-001`：B-02 摘下、DEP-02 退 200；
  V-01 不兑付，FL-01 分支带同一批旧材料编号续办，标签
  `[票据已到期, 花束已过龄]`，DEP-01=120 转 `held` 不错退。
  交换态下即使对 V-01 调 `deliver(use_manifest=False)` 也会被双闸门拒绝。
- **旧材料走原管线**：六份旧材料（两束花、两张券、两份封箱证据，
  来源覆盖 `EXTERNAL_OPERATOR` / `CROSS_DOMAIN` / `INTERNAL_FREEZE` 三类）
  以 `MailEnvelope` 经真实 `engine._deliver` / 房间积压与排序
  `(execute_tick, event_id)` 恢复采用，采用顺序与积压反转无关。

### 可回走地图成件与交接仪式

留给接手人的成件是 [`docs/flower-delivery-map.json`](docs/flower-delivery-map.json)
（schema `frozen-rooms.flower-delivery-map/v1`，无墙钟时间戳，重复构建字节一致）：
包含规范脚本 23 步、23 个检查点（每点含 action/args/双 tick/规范化快照/decision）、
15 条决定、基线旧材料、第一次分歧记录、两条政策陷阱、交付与处置、
留出检验、回走与摘要 digest。

```bash
# 由代码重新生成成件（确定性）
python3 -m frozen_rooms.flower_delivery build

# 关卡作者重新打开实际收到的成件：digest 校验 + JSON 原样重放 23 节点 + 留出检验
python3 -m frozen_rooms.flower_delivery verify

# 只逐节点回走地图并打印双时钟
python3 -m frozen_rooms.flower_delivery replay

# 根目录快捷方式（无参数等同 verify）
python3 run_flower_delivery.py
```

- **第一次分歧定位**：成件 `divergence.first_node_id = n15_swap_evidence`，
  交换节点的 decision 自带 `first_divergence` 与 V-01 路由 before/after。
- **「票据已到期」留出检验**：`run_ticket_expired_holdout(pkg)` 不依赖首跑内存对象，
  从磁盘成件重建材料并经独立 `WorldEngine` 重投六份信封，从到期分支另一角度重走；
  15 项检查（地图重放一致、邮件序不变量、券面相同、双钟边界、分歧定位、
  两条捷径证伪、柜台仅 B-02、DEL-001 退 DEP-02、到期分支带旧材料续办、
  材料编号保留）全部通过，且正常/反转积压两种次序采用顺序一致。
- **「花束已过龄」再现**：`reproduce_bouquet_over_age()` /
  `scenarios.flower_bouquet_over_age_reproduction()` 返回节点
  `n12_advance_box`、age=8、limit=4 与产生该状态的同源操作序列
  （`place_flowers(... placed_box_tick=0, age_limit=4)` + `advance_box(6)`）。
- **GUI 核对**：无头容器无 tkinter，界面类不定义；带 tkinter 环境启动
  `python3 -m frozen_rooms.gui` 后，鲜花面板的
  **重新打开成件·按地图核对** 按钮即调用 `verify_artifact()` 渲染核对结论。
  无头环境已用最小 tkinter 桩完成实例化与三个按钮/全部旧场景加载的冒烟。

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

共 44 个测试（原工程 17 个 + 鲜花交付 27 个，见 `tests/test_flower_delivery.py`），覆盖以下规则。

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
- **冻室寄售柜的鲜花交付（27 个新测试）**：`tests/test_flower_delivery.py`
  覆盖双时钟边界、同面券、六份旧材料走真实邮件管线、W=8/B=8 交叉审计态、
  第一次分歧定位 `n15_swap_evidence`、交换前后路由与押金变化、
  两条错误捷径的不公正结论、`counter_available_flowers` 交付闸门、
  DEL-001 正确退 DEP-02 与 DEP-01 暂挂、23 脚本/节点一一对应、
  磁盘成件 `verify_artifact` 全项通过、CLI 与根 runner 退出码 0、
  到期留出检验 14 个具名检查、积压反转序不变、过龄再现与 GUI 无头导入。

## 目录结构

```
frozen_rooms/
  clock.py            世界时钟（单调整数 tick）；BoxClock 为其箱内钟子类
  sources.py          积压事件来源的独立参照
  models.py           信件、死信、事件类型
  room.py             FrozenRoom 与可收信的 MailableFrozenRoom
  engine.py           跨域投递、解冻核定、防互相唤醒、重试
  scenarios.py        可复现的世界时钟场景（GUI 与测试同源，含鲜花委托入口）
  flower_delivery.py 鲜花交付领域模型、23 步可回走地图、成件/核验/CLI
  gui.py              tkinter 独立图形入口（含鲜花交付面板）
tests/                44 个 unittest 断言（test_engine / test_room / test_flower_delivery）
docs/                 操作图 SVG 与 flower-delivery-map.json 可回走地图成件
run_gui.py            图形入口快捷方式
run_flower_delivery.py 鲜花地图 build/verify/replay 快捷方式（无参数即 verify）
```
