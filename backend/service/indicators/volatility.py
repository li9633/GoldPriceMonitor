"""波动类指标 —— ATR 与布林带。

为什么不用现成的「标准差/均价」当波动率：那个算法把**跳空**当普通波动，
而跳空往往是隔夜消息造成的，和日内震荡不是一回事。ATR 用真实波幅
（含昨收缺口）衡量「一根线平均走多远」，用来设止损宽度和价位区间更靠谱。
"""

from collections.abc import Sequence

from service.indicators.series import stdev
from service.indicators.types import Bar


def true_range(prev_close: float, high: float, low: float) -> float:
    """真实波幅 = max(高−低, |高−昨收|, |低−昨收|)"""
    return max(high - low, abs(high - prev_close), abs(low - prev_close))


def true_ranges(bars: list[Bar]) -> list[float]:
    """逐根线的真实波幅；长度 = len(bars) − 1（第一根没有前收）"""
    return [
        true_range(bars[i - 1].close, bars[i].high, bars[i].low)
        for i in range(1, len(bars))
    ]


def atr(bars: list[Bar], period: int = 14) -> float | None:
    """平均真实波幅（Wilder 平滑）。

    样本不足 period 根时返回 None —— 用更短的窗口硬算会得到偏大的值
    （短窗口更容易撞上单根大波动），进而把止损设得过宽。
    """
    trs = true_ranges(bars)
    if period <= 0 or len(trs) < period:
        return None
    value = sum(trs[:period]) / period
    for tr in trs[period:]:
        value = (value * (period - 1) + tr) / period
    return value


def atr_pct(bars: list[Bar], period: int = 14) -> float | None:
    """ATR 占现价的百分比 —— 跨品种可比的波动率口径"""
    value = atr(bars, period)
    if value is None or not bars:
        return None
    last = bars[-1].close
    return value / last * 100 if last > 0 else None


def bollinger(
    closes: Sequence[float], period: int = 20, k: float = 2.0
) -> dict | None:
    """布林带：`percent_b` 表示价格在带内的相对位置，`bandwidth` 表示带宽。

    - `%B > 1` 突破上轨、`< 0` 跌破下轨；
    - 带宽收缩（挤压）常预示方向选择，但**不指示方向** —— 只能当「要动了」，
      不能当「要涨了」。
    """
    if period <= 0 or len(closes) < period:
        return None
    window = closes[-period:]
    mid = sum(window) / period
    sd = stdev(closes, period)
    if sd is None:
        return None
    upper = mid + k * sd
    lower = mid - k * sd
    last = closes[-1]
    width = upper - lower
    return {
        "mid": mid,
        "upper": upper,
        "lower": lower,
        "percent_b": (last - lower) / width if width > 0 else None,
        "bandwidth_pct": width / mid * 100 if mid > 0 else None,
        "sd": sd,
    }
