"""快照 → K 线重采样。

10 秒一条的 tick 不能直接算 ATR/RSI/布林 —— 这些指标定义在「K 线」上，
必须先决定「一根线多长」。本模块只做这一件事，并且把两个容易忽略的
口径问题一次性处理掉：

1. **成交量是当日累计值，必须差分**。源给的 `volume` 是「今天到此刻累计成交」，
   直接拿两根 tick 比较永远接近 1:1。差分后才是「这一段成交了多少」。
2. **差分必须跨日归零**。隔夜后累计值从头开始，`v_t - v_{t-1}` 会变成负数。
   检测到 `trade_date` 变化时，把当日第一个值直接当成本段增量（它就是开盘至今
   的累计），而不是做差。

跨日还有第三种情况：进程停机跨过了收盘，`trade_date` 从周五直接跳到周一。
同样按「日期变化」处理即可 —— 不需要知道中间有没有交易日。
"""

from service.indicators.types import Bar, TickPoint


def build_bars(ticks: list[TickPoint], interval_seconds: int) -> list[Bar]:
    """把快照序列聚合成固定宽度的 K 线。

    - `open` = 桶内第一条价格，`close` = 最后一条，`high/low` = 桶内极值；
    - `volume` = 桶内累计值的增量（已做日切）；
    - `open_interest` = 桶内最后一条的持仓量（存量，不差分）。

    桶按时间戳整除对齐（`ts // interval * interval`），不做交易日历对齐 ——
    指标只关心「相邻两根线之间的相对关系」，绝对边界落在哪里不影响结论。
    """
    if interval_seconds <= 0:
        raise ValueError("interval_seconds 必须为正")
    if not ticks:
        return []

    ordered = sorted(
        (tick for tick in ticks if tick.price > 0), key=lambda tick: tick.ts
    )
    if not ordered:
        return []

    bars: list[Bar] = []
    bucket_ts: int | None = None
    prices: list[float] = []
    volume_sum = 0.0
    volume_seen = False
    last_oi: float | None = None
    prev_volume: float | None = None
    prev_date: str | None = None

    def flush() -> None:
        nonlocal prices, volume_sum, volume_seen, last_oi
        if not prices:
            return
        bars.append(
            Bar(
                ts=bucket_ts or 0,
                open=prices[0],
                high=max(prices),
                low=min(prices),
                close=prices[-1],
                volume=round(volume_sum, 4) if volume_seen else None,
                open_interest=last_oi,
                ticks=len(prices),
            )
        )
        prices = []
        volume_sum = 0.0
        volume_seen = False
        last_oi = None

    for tick in ordered:
        bucket = tick.ts // interval_seconds * interval_seconds
        if bucket_ts is not None and bucket != bucket_ts:
            flush()
        bucket_ts = bucket
        prices.append(tick.price)
        if tick.open_interest is not None:
            last_oi = tick.open_interest

        if tick.volume is not None:
            volume_seen = True
            if prev_volume is None or tick.trade_date != prev_date:
                # 会话起点：这个值本身就是「开盘至今」，直接作为本段增量
                volume_sum += tick.volume
            else:
                # 累计值只增不减；出现回退说明源做了重置，按会话起点处理
                delta = tick.volume - prev_volume
                volume_sum += delta if delta >= 0 else tick.volume
            prev_volume = tick.volume
            prev_date = tick.trade_date

    flush()
    return bars


def closes(bars: list[Bar]) -> list[float]:
    return [bar.close for bar in bars]


def volumes(bars: list[Bar]) -> list[float]:
    return [bar.volume for bar in bars if bar.volume is not None]
