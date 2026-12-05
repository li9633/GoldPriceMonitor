"""汇率快照 —— 折算口径的唯一来源（2026-12-05 重构）。

**为什么要这个模块**（生产实测的三条证据）：

1. 三个汇率源都是**日频参考价**：`open.er-api` 的 `time_last_update` 实测滞后
   7 小时，`exchangerate.dev` 甚至返回过 3 天前的数据（`source=market_daily`）。
   用日频汇率折算秒级金价，误差 0.05%–0.5%；
2. 而**内外溢价信号本身只有 0.03%–0.2%** —— 汇率口径的差异能吃掉一半以上的信号，
   溢价率基本等于噪声；
3. 三个调用点（价格折算、比价快照、建议层）各自触发取数，而
   `ExchangeRateManager.get_rate()` 把网络请求放在锁内，三个源串行超时最坏 30 秒。
   生产日志里 111 次 31–50 秒的 tick 延迟就是这么来的。

**目标形态**：

- **唯一写入者**：巡检（批量请求里本就带回 `fx_susdcny`，零额外请求、同一时刻）
- **读者只读**：价格折算、内外溢价、建议层读同一份快照，不再联网
- **读路径无锁**：整对象原子替换，不做「锁内 IO」

日频三源不删，降级为**冷启动兜底**（快照为空时才用），并标记 `source`，
让上层一眼看出这个数是即期还是日频兜底。
"""

import threading
from dataclasses import dataclass
from datetime import datetime

from utils.time_utils import now

#: 即期来源标识（新浪在岸人民币）
SOURCE_SINA_SPOT = "sina_spot"

#: 各来源的「陈旧」判定阈值（秒）。
#:
#: 即期源每 10 秒刷新一次，2 分钟没更新就说明推送断了；
#: 日频兜底源本身一天才更新一次，给它 26 小时 —— 用 600 秒去卡日频源，
#: 等于对正常状态永久误报（这正是改造前日志里那条「延迟 7.4 小时」的由来）。
STALE_SECONDS: dict[str, float] = {
    SOURCE_SINA_SPOT: 120.0,
}
DEFAULT_STALE_SECONDS = 26 * 3600.0


@dataclass(frozen=True)
class FxSnapshot:
    """一次汇率取值 —— 带来源与时点，便于追溯与判定可用性"""

    rate: float
    source: str
    provider: str = ""
    #: 数据自身时点（源给的）
    as_of: datetime | None = None
    #: 我们拿到它的时点
    fetched_at: datetime | None = None

    @property
    def age_seconds(self) -> float | None:
        """数据有多旧。优先用源时点，源没给就用抓取时点"""
        anchor = self.as_of or self.fetched_at
        if anchor is None:
            return None
        return max((now() - anchor).total_seconds(), 0.0)

    @property
    def stale(self) -> bool:
        age = self.age_seconds
        if age is None:
            return True
        return age > STALE_SECONDS.get(self.source, DEFAULT_STALE_SECONDS)

    def describe(self) -> str:
        age = self.age_seconds
        age_text = "未知" if age is None else f"{age:.0f}s"
        return f"{self.rate:.4f}（{self.source}，龄 {age_text}）"


class FxSnapshotStore:
    """进程内单例：一次写入、多处只读。

    只持有**一个不可变对象**，写入即整体替换 —— 读方要么看到旧快照、要么看到新快照，
    不会读到「rate 是新的、as_of 是旧的」这种撕裂状态。因此读路径不需要加锁，
    锁只在写侧防止并发覆盖顺序错乱。
    """

    def __init__(self) -> None:
        self._snapshot: FxSnapshot | None = None
        self._write_lock = threading.Lock()

    def update(
        self,
        rate: float,
        source: str,
        provider: str = "",
        as_of: datetime | None = None,
        fetched_at: datetime | None = None,
    ) -> FxSnapshot | None:
        """写入新快照；`rate <= 0` 视为无效，保留旧值不动"""
        if not rate or rate <= 0:
            return None
        snapshot = FxSnapshot(
            rate=float(rate),
            source=source,
            provider=provider,
            as_of=as_of,
            fetched_at=fetched_at or now(),
        )
        with self._write_lock:
            self._snapshot = snapshot
        return snapshot

    def get(self) -> FxSnapshot | None:
        return self._snapshot

    def clear(self) -> None:
        """仅供测试与配置切换时重置"""
        with self._write_lock:
            self._snapshot = None


_store: FxSnapshotStore | None = None


def get_fx_store() -> FxSnapshotStore:
    global _store
    if _store is None:
        _store = FxSnapshotStore()
    return _store
