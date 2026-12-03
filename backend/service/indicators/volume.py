"""量能类指标 —— 本次改造的核心增量。

在此之前系统只能看价格，于是「涨」和「涨得实不实」分不开。有了成交量与
持仓量之后，同一根阳线可以拆成四种完全不同的含义：

| 价格 | 持仓量 | 含义 |
|---|---|---|
| 涨 | 增 | 新资金进场做多，趋势最扎实 |
| 涨 | 减 | 空头回补，燃料是别人的平仓，随时结束 |
| 跌 | 增 | 新空进场，下跌有延续性 |
| 跌 | 减 | 多头认输离场，往往是阶段性尾声 |

`open_interest_regime()` 就是把这四种状态命名的函数。只看价格永远得不到这个区分，
而这恰恰是「该追还是该等」的关键依据。

**口径提醒**：`bars` 里的 `volume` 必须是 bar 内增量（`build_bars` 已处理），
若误传当日累计值，量比会永远约等于 1。
"""

from collections.abc import Sequence

from service.indicators.series import linear_slope
from service.indicators.types import Bar


def volume_ratio(bars: list[Bar], lookback: int = 6) -> float | None:
    """量比 = 本根量 ÷ 之前 lookback 根的平均量。

    **已知局限**：日内成交量是 U 型分布（开盘尾盘大、午间小），拿紧邻的几根
    做基准会系统性高估开盘、低估午间。严谨做法是「近 N 日同一时段均量」，
    那需要多日数据与日线对齐；本函数先给可用近似，上层若要更准可传
    已经按「同时段」分组好的 bars。
    """
    if lookback <= 0 or len(bars) < lookback + 1:
        return None
    current = bars[-1].volume
    baseline = [bar.volume for bar in bars[-lookback - 1 : -1] if bar.volume]
    if current is None or not baseline:
        return None
    average = sum(baseline) / len(baseline)
    return current / average if average > 0 else None


def obv(bars: list[Bar]) -> list[float] | None:
    """能量潮：涨则加量、跌则减量，累积成一条「量能价格线」。

    缺任何一根的量就返回 None —— 部分缺失会让累积值整体偏移，
    而偏移后的斜率仍然「看起来正常」，这种错最难发现。
    """
    if not bars or any(bar.volume is None for bar in bars):
        return None
    result = [0.0]
    for i in range(1, len(bars)):
        volume = bars[i].volume or 0.0
        if bars[i].close > bars[i - 1].close:
            result.append(result[-1] + volume)
        elif bars[i].close < bars[i - 1].close:
            result.append(result[-1] - volume)
        else:
            result.append(result[-1])
    return result


def obv_slope(bars: list[Bar], period: int = 20) -> float | None:
    """OBV 近 period 根的斜率 —— 量能是否在领先价格转向"""
    series = obv(bars)
    if series is None or len(series) < period:
        return None
    return linear_slope(series[-period:])


def oi_change_pct(bars: list[Bar], lookback: int = 1) -> float | None:
    """持仓量变化率（%）"""
    if lookback <= 0 or len(bars) < lookback + 1:
        return None
    current = bars[-1].open_interest
    previous = bars[-lookback - 1].open_interest
    if current is None or previous is None or previous == 0:
        return None
    return (current - previous) / previous * 100


def open_interest_regime(bars: list[Bar], lookback: int = 1) -> str | None:
    """价量持仓组合状态（见模块文档的四象限）。

    返回 `增仓上涨 / 减仓上涨 / 增仓下跌 / 减仓下跌 / 平仓整理`；
    数据不足返回 None。价格或持仓任一未变时归为「平仓整理」，
    不硬凑方向 —— 「没变」本身就是一个状态。
    """
    if lookback <= 0 or len(bars) < lookback + 1:
        return None
    current, previous = bars[-1], bars[-lookback - 1]
    if current.open_interest is None or previous.open_interest is None:
        return None
    oi_delta = current.open_interest - previous.open_interest
    price_delta = current.close - previous.close
    if oi_delta == 0 or price_delta == 0:
        return "平仓整理"
    if oi_delta > 0:
        return "增仓上涨" if price_delta > 0 else "增仓下跌"
    return "减仓上涨" if price_delta > 0 else "减仓下跌"


def price_volume_divergence(bars: list[Bar], lookback: int = 20) -> str | None:
    """量价背离：价创新高但量能萎缩（看跌），或价创新低但量能萎缩（看涨）。

    只在「创新高/新低」且「量能低于窗口均量」时给出结论 —— 普通的价涨量缩
    在震荡市里太常见，当信号用会淹没真正有意义的背离。
    """
    if lookback < 3 or len(bars) < lookback:
        return None
    window = bars[-lookback:]
    last = window[-1]
    prior = window[:-1]
    volumes = [bar.volume for bar in prior if bar.volume]
    if last.volume is None or not volumes:
        return None
    average = sum(volumes) / len(volumes)
    if average <= 0:
        return None
    shrinking = last.volume < average
    if not shrinking:
        return None
    if last.close >= max(bar.close for bar in prior):
        return "bearish"
    if last.close <= min(bar.close for bar in prior):
        return "bullish"
    return None


# ==================== 单根快照自带的日线口径 ====================


def intraday_amplitude(high: float | None, low: float | None, prev_close: float | None) -> float | None:
    """日内振幅（%）：(高 − 低) / 昨收。比 std 更贴近「今天到底晃了多少」"""
    if high is None or low is None or not prev_close or prev_close <= 0:
        return None
    return (high - low) / prev_close * 100


def gap_pct(open_price: float | None, prev_close: float | None) -> float | None:
    """跳空幅度（%）：隔夜消息面的强度"""
    if open_price is None or not prev_close or prev_close <= 0:
        return None
    return (open_price - prev_close) / prev_close * 100


def day_change_pct(price: float | None, prev_close: float | None) -> float | None:
    """当日涨跌幅（%）"""
    if price is None or not prev_close or prev_close <= 0:
        return None
    return (price - prev_close) / prev_close * 100


def spread_bp(bid: float | None, ask: float | None) -> float | None:
    """买卖价差（基点）：流动性成本，异常放大说明盘口变薄"""
    if bid is None or ask is None or bid <= 0 or ask <= 0:
        return None
    mid = (bid + ask) / 2
    return (ask - bid) / mid * 10000 if mid > 0 else None


def amplitude_rank(history: Sequence[float], current: float | None) -> float | None:
    """当前振幅在历史中的分位（0-100），用于「今天算不算异常波动」"""
    if current is None or len(history) < 20:
        return None
    below = sum(1 for item in history if item < current)
    return below / len(history) * 100
