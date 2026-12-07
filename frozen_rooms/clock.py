"""世界时钟：所有事件的唯一时间基准。

时间是单调递增的整数 tick，事件携带的“发送时”和“可执行时刻”都以它为单位。
缓存里的排列顺序不参与因果判断，因果只由这些时间字段与实体状态决定。
"""


class WorldClock:
    def __init__(self, start: int = 0):
        self._now = int(start)

    @property
    def now(self) -> int:
        return self._now

    def tick(self, steps: int = 1) -> int:
        if steps < 0:
            raise ValueError("世界时钟不能回拨")
        self._now += steps
        return self._now

    def reset(self, start: int = 0) -> None:
        self._now = int(start)
