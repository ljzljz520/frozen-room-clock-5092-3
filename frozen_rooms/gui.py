"""独立图形入口：打开即可收信的冻结房间世界。

启动方式（需安装带 tkinter 的 Python）：
    python3 -m frozen_rooms.gui
或：
    python3 frozen_rooms/gui.py

画面元素与 docs/operation-diagram.svg 标注一一对应，
其中“积压事件来源”区域按 sources.BacklogSource 三类独立参照分组。
"""

try:
    import tkinter as tk
    from tkinter import ttk
except ImportError:  # pragma: no cover - 无头环境走这里
    tk = None

from .engine import WorldEngine
from .flower_delivery import format_holdout_report, verify_artifact
from .models import EventKind
from .scenarios import (
    dependent_events_frozen,
    flower_consignment_delivery,
    flower_ticket_expired_holdout,
    identity_lost_during_freeze,
    pause_and_external_delivery,
    recipient_deregistered_before_freeze,
    two_round_bells,
)
from .sources import SOURCE_CODES, BacklogSource

SOURCE_COLORS = {
    "INTERNAL_FREEZE": "#4C78A8",
    "CROSS_DOMAIN": "#F58518",
    "EXTERNAL_OPERATOR": "#54A24B",
}


def launch():  # pragma: no cover - 需要显示环境
    if tk is None:
        raise SystemExit(
            "当前 Python 缺少 tkinter，无法打开图形界面。\n"
            "Debian/Ubuntu 可执行：sudo apt-get install python3-tk\n"
            "领域逻辑与全部断言仍可通过 `python3 -m unittest discover -s tests` 运行。"
        )
    app = FrozenRoomApp()
    app.mainloop()


if tk is not None:  # pragma: no cover - 无头环境不定义界面类

    class FrozenRoomApp(tk.Tk):
        def __init__(self):
            super().__init__()
            self.title("冻结房间 · 可收信的世界时钟场景")
            self.geometry("1080x900")
            self.engine = WorldEngine()
            self._mail_seq = 0
            self.flower_commission = None
            self.room_wrap = None

            self._build_clock_bar()
            self._build_room_panels()
            self._build_action_bar()
            self._build_flower_panel()
            self._build_backlog_panel()
            self.refresh()

        # ---------- 布局 ----------

        def _build_clock_bar(self):
            bar = ttk.Frame(self, padding=8)
            bar.pack(fill="x")
            self.clock_var = tk.StringVar()
            ttk.Label(bar, textvariable=self.clock_var,
                      font=("Helvetica", 16, "bold")).pack(side="left")
            ttk.Button(bar, text="世界时钟 +1",
                       command=lambda: self._advance(1)).pack(side="left", padx=6)
            ttk.Button(bar, text="+5",
                       command=lambda: self._advance(5)).pack(side="left")

        def _build_room_panels(self):
            # 鲜花委托使用「冻室寄售柜 / 鲜花柜台」命名房间，载入不同场景时
            # 按当前引擎的 room_ids 重建面板，保证 refresh 的 room_vars 对齐。
            if self.room_wrap is None:
                self.room_wrap = ttk.Frame(self, padding=8)
                self.room_wrap.pack(fill="x")
            else:
                for child in self.room_wrap.winfo_children():
                    child.destroy()
            wrap = self.room_wrap
            self.room_vars = {}
            self.room_frames = {}
            for room_id in self.engine.room_ids:
                frame = ttk.LabelFrame(wrap, text=f"房间 {room_id}", padding=8)
                frame.pack(side="left", fill="both", expand=True, padx=6)
                info = tk.StringVar()
                ttk.Label(frame, textvariable=info, justify="left",
                          font=("Helvetica", 11)).pack(anchor="w")
                btns = ttk.Frame(frame)
                btns.pack(anchor="w", pady=6)
                ttk.Button(btns, text="冻结",
                           command=lambda r=room_id: self.engine.freeze(r)).grid(
                    row=0, column=0, padx=2)
                ttk.Button(btns, text="解冻/恢复",
                           command=lambda r=room_id: self.engine.resume_room(r)).grid(
                    row=0, column=1, padx=2)
                ttk.Button(btns, text="暂停",
                           command=lambda r=room_id: self.engine.pause(r)).grid(
                    row=0, column=2, padx=2)
                ttk.Button(btns, text="重试积压",
                           command=lambda r=room_id: self.engine.retry_backlog(r)).grid(
                    row=0, column=3, padx=2)
                ttk.Button(btns, text="取回铃舌",
                           command=lambda r=room_id: self.engine.remove_clapper(r)).grid(
                    row=1, column=0, padx=2, pady=2)
                ttk.Button(btns, text="封住盒盖",
                           command=lambda r=room_id: self.engine.seal_lid(r)).grid(
                    row=1, column=1, padx=2)
                ttk.Button(btns, text="注销身份",
                           command=lambda r=room_id: self.engine.deregister(r)).grid(
                    row=1, column=2, padx=2)
                ttk.Button(btns, text="恢复身份",
                           command=lambda r=room_id: self.engine.register(r)).grid(
                    row=1, column=3, padx=2)
                ttk.Button(btns, text="内部摇铃",
                           command=lambda r=room_id: self._internal_ring(r)).grid(
                    row=2, column=0, padx=2)
                ttk.Button(btns, text="外部来信",
                           command=lambda r=room_id: self._external_mail(r)).grid(
                    row=2, column=1, padx=2)
                self.room_vars[room_id] = info
                self.room_frames[room_id] = frame

        def _build_action_bar(self):
            bar = ttk.LabelFrame(self, text="世界时钟场景（一键载入）", padding=8)
            bar.pack(fill="x", padx=8)
            scenarios = [
                ("两局铃舌（同送达时钟/不同封盒顺序）", self._load_two_rounds),
                ("依赖事件解冻核定", self._load_dependent),
                ("冻结前已注销", self._load_dead_before),
                ("冻结期间失去身份", self._load_identity_lost),
                ("暂停后外部投递", self._load_pause),
            ]
            for i, (label, fn) in enumerate(scenarios):
                ttk.Button(bar, text=label, command=fn).grid(
                    row=0, column=i, padx=4)
            ttk.Button(bar, text="重置世界", command=self._reset).grid(
                row=0, column=len(scenarios), padx=12)
            ttk.Button(
                bar,
                text="冻室寄售柜·鲜花交付（花龄随箱内钟 / 券随买家世界 / 封箱证据 / 可回走地图）",
                command=self._load_flower_delivery,
            ).grid(row=1, column=0, columnspan=6, sticky="w", padx=4, pady=(6, 0))

        def _build_flower_panel(self):
            panel = ttk.LabelFrame(
                self,
                text="冻室寄售柜的鲜花交付（世界时钟场景新增委托；载入后上方房间面板即该委托的引擎）",
                padding=8)
            panel.pack(fill="x", padx=8, pady=(0, 8))
            btn_row = ttk.Frame(panel)
            btn_row.pack(fill="x")
            ttk.Button(btn_row, text="载入鲜花委托地图",
                       command=self._load_flower_delivery).pack(side="left", padx=2)
            ttk.Button(btn_row, text="票据已到期·世界时钟留出重走",
                       command=self._flower_holdout).pack(side="left", padx=2)
            ttk.Button(btn_row, text="重新打开成件·按地图核对",
                       command=self._flower_verify_artifact).pack(side="left", padx=2)
            self.flower_text = tk.Text(panel, height=12, wrap="word")
            self.flower_text.pack(fill="x", pady=(6, 0))
            self.flower_text.configure(state="disabled")

        def _build_backlog_panel(self):
            panel = ttk.LabelFrame(
                self, text="积压事件来源（独立参照：冻结内部 / 跨域来信 / 外部投递）",
                padding=8)
            panel.pack(fill="both", expand=True, padx=8, pady=8)
            self.backlog_text = tk.Text(panel, height=14, wrap="word")
            self.backlog_text.pack(side="left", fill="both", expand=True)
            scroll = ttk.Scrollbar(panel, command=self.backlog_text.yview)
            scroll.pack(side="right", fill="y")
            self.backlog_text.configure(yscrollcommand=scroll.set)
            for code, color in SOURCE_COLORS.items():
                self.backlog_text.tag_configure(code, foreground=color)
                self.backlog_text.tag_configure(
                    f"{code}-h", foreground=color, font=("Helvetica", 11, "bold"))

        # ---------- 动作 ----------

        def _advance(self, steps):
            self.engine.tick(steps)
            self.refresh()

        def _internal_ring(self, room_id):
            self._mail_seq += 1
            self.engine.enqueue_internal(
                room_id, f"ring-{self._mail_seq}", kind=EventKind.RING)
            self.refresh()

        def _external_mail(self, room_id):
            self._mail_seq += 1
            self.engine.inject_external(room_id, f"mail-{self._mail_seq}")
            self.refresh()

        def _load_two_rounds(self):
            r1, r2 = two_round_bells()
            self._set_engine(r1)
            messagebox_info(
                "两局铃舌",
                "已载入第一局（取甲房铃舌）。第二局结果可在断言中对照：\n"
                "第一声来自乙房；第二局封盒顺序相反，第一声来自甲房。\n"
                "两局送达时钟相同，差异只来自铃舌的实体状态。",
            )

        def _load_dependent(self):
            self._set_engine(dependent_events_frozen())

        def _load_dead_before(self):
            self._set_engine(recipient_deregistered_before_freeze())

        def _load_identity_lost(self):
            self._set_engine(identity_lost_during_freeze())

        def _load_pause(self):
            self._set_engine(pause_and_external_delivery())

        # ---------- 冻室寄售柜的鲜花交付 ----------

        def _load_flower_delivery(self):
            commission = flower_consignment_delivery()
            self.flower_commission = commission
            self._set_engine(commission.engine)
            self._render_flower()
            messagebox_info(
                "冻室寄售柜的鲜花交付",
                "已载入 23 个可回走检查点的标准委托。\n"
                "花龄随箱内时钟、取货券随买家世界时钟；开箱时两券面完全相同。\n"
                "第一次分歧定位在 n15_swap_evidence（交换封箱证据）。\n"
                "地图引导恢复封箱 manifest 后，交付时柜台能取的花只有 B-02，"
                "正确退 DEP-02；票据已到期的 V-01 与过龄 B-01 带旧材料继续处置，"
                "DEP-01 暂挂不错退。\n"
                "可用面板按钮做「票据已到期留出重走」与「成件地图核对」。",
            )

        def _render_flower(self, extra: str = ""):
            if self.flower_commission is None:
                return
            text = self.flower_commission.panel_text()
            if extra:
                text += "\n\n" + extra
            self.flower_text.configure(state="normal")
            self.flower_text.delete("1.0", "end")
            self.flower_text.insert("1.0", text)
            self.flower_text.configure(state="disabled")

        def _flower_holdout(self):
            if self.flower_commission is None:
                self._load_flower_delivery()
            report = flower_ticket_expired_holdout()
            self._render_flower(format_holdout_report(report))

        def _flower_verify_artifact(self):
            report = verify_artifact()
            lines = [
                "【重新打开实际收到的成件 · 按可回走地图核对】",
                f"成件：{report['loaded_from']}",
                f"封卷摘要一致：{'是' if report['digest_ok'] else '否'}",
                f"地图回走：{report['map_replay']['nodes_checked']} 个检查点，"
                f"{'无分歧' if report['map_replay']['ok'] else '存在快照分歧'}",
                f"留出检验：{'通过' if report['holdout']['passed'] else '未通过'}；"
                f"第一次分歧：{report['holdout']['first_divergence_node']}",
                "结论：" + ("早先决定全部核对一致" if report["ok"] else "核对发现不一致"),
            ]
            self._render_flower("\n".join(lines))

        def _reset(self):
            self._set_engine(WorldEngine())

        def _set_engine(self, engine):
            self.engine = engine
            if set(engine.room_ids) != set(self.room_vars):
                self._build_room_panels()
            self.refresh()

        # ---------- 渲染 ----------

        def refresh(self):
            snap = self.engine.snapshot()
            self.clock_var.set(f"世界时钟 tick = {snap['now']}")
            for room_id, room_snap in snap["rooms"].items():
                text = (
                    f"状态：{room_snap['state']}\n"
                    f"盒盖：{'已封住（不可干预）' if room_snap['sealed'] else '未封'}\n"
                    f"身份：{'有效' if room_snap['registered'] else '已注销'}\n"
                    f"铃舌：{'在场' if room_snap['has_clapper'] else '已被取走'}\n"
                    f"实际听到铃声：{', '.join(room_snap['heard']) or '无'}\n"
                    f"唤醒登记：{room_snap['woken_by'] or '无'}\n"
                    f"已采用事件：{len(room_snap['applied'])} 个\n"
                    f"死信：{len(room_snap['dead_letters'])} 封"
                )
                self.room_vars[room_id].set(text)

            self.backlog_text.configure(state="normal")
            self.backlog_text.delete("1.0", "end")
            for room_id, room_snap in snap["rooms"].items():
                self.backlog_text.insert("end", f"【房间 {room_id}】\n")
                grouped = {code: [] for code in SOURCE_COLORS}
                for item in room_snap["backlog"]:
                    grouped[item["source"]].append(item)
                for source in BacklogSource:
                    code = SOURCE_CODES[source]
                    items = grouped[code]
                    self.backlog_text.insert(
                        "end", f"  [{source.label}] {code}（{len(items)} 个）\n",
                        f"{code}-h")
                    for item in items:
                        self.backlog_text.insert(
                            "end",
                            f"    · {item['event_id']} 类型={item['kind']} "
                            f"发送时=t{item['sent_tick']} "
                            f"可执行时刻=t{item['execute_tick']}\n",
                            code)
                if room_snap["dead_letters"]:
                    self.backlog_text.insert("end", "  死信（已作废）：\n")
                    for dead in room_snap["dead_letters"]:
                        self.backlog_text.insert(
                            "end",
                            f"    · {dead['event_id']} 原因：{dead['reason']}"
                            f"（tick={dead['discarded_tick']}）\n")
                self.backlog_text.insert("end", "\n")
            self.backlog_text.configure(state="disabled")


def messagebox_info(title, message):  # pragma: no cover
    from tkinter import messagebox
    messagebox.showinfo(title, message)


if __name__ == "__main__":  # pragma: no cover
    launch()
