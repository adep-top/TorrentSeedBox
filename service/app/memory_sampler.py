"""进程 RSS 轻量采样器（E4 D43）。

口径边界：
- 采样来源为 `resource.getrusage(RUSAGE_SELF).ru_maxrss`（进程级常驻集峰值）。
  单条转换任务的峰值是「同进程内其他任务 RSS 之和」的上界，不是该任务独占内存；
  不读取 /proc、不引入 psutil 依赖。
- 历史转换任务在迁移前没有采样点，聚合保持 `peak_memory_rss=null`，不回填伪造。
- 单位统一返回字节：macOS `ru_maxrss` 为字节，Linux 为 KiB，这里做平台换算。
"""

from __future__ import annotations

import resource
import sys


def _rss_bytes() -> int:
    try:
        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    except Exception:
        return 0
    return rss * 1024 if sys.platform != "darwin" else rss


class MemorySampler:
    """记录转换开始/进度回调/结束处的进程 RSS，保留观测到的峰值。"""

    def __init__(self) -> None:
        self._peak = 0

    def start(self) -> int:
        self._peak = _rss_bytes()
        return self._peak

    def sample(self) -> int:
        rss = _rss_bytes()
        if rss > self._peak:
            self._peak = rss
        return rss

    def peak(self) -> int:
        return self._peak
