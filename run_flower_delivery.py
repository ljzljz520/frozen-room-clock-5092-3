#!/usr/bin/env python3
"""冻室寄售柜的鲜花交付：重新打开 docs/flower-delivery-map.json 成件并按可回走地图核对。

用法：
    python3 run_flower_delivery.py            # 等价于 verify（默认）
    python3 run_flower_delivery.py verify     # 从磁盘成件回走地图 + 票据到期留出检验
    python3 run_flower_delivery.py build      # 重新生成地图成件
    python3 run_flower_delivery.py replay     # 打印 23 个检查点
"""

import sys

from frozen_rooms.flower_delivery import main

if __name__ == "__main__":
    args = sys.argv[1:] or ["verify"]
    if args[0] not in {"build", "verify", "replay"}:
        args = ["verify", *args]
    raise SystemExit(main(args))
