"""序列基础运算 —— 所有指标的公共底座。

刻意保持「小函数、无副作用、输入长度不足返回 None」：
指标层最怕的不是算错公式，而是**悄悄用一个残缺窗口算出结果**。
所以这里所有函数在样本不足时一律返回 None，由调用方决定降级方式。
"""

from collections.abc import Sequence


def sma(values: Sequence[float], period: int) -> float | None:
    """简单移动平均（取最后 period 个）"""
    if period <= 0 or len(values) < period:
        return None
    window = values[-period:]
    return sum(window) / period


def ema_series(values: Sequence[float], period: int) -> list[float]:
    """指数移动平均序列。

    起点用第一个值（而非前 period 个的均值）：这样长度与输入一致，
    下游 `macd` 不必再处理索引偏移。对趋势判断影响可忽略，对实现复杂度影响很大。
    """
    if period <= 0 or not values:
        return []
    alpha = 2 / (period + 1)
    result = [float(values[0])]
    for value in values[1:]:
        result.append(result[-1] + alpha * (value - result[-1]))
    return result


def stdev(values: Sequence[float], period: int) -> float | None:
    """总体标准差（除以 n）。

    与 `price_mapper.statistics()` 的口径保持一致 —— 两处算法不同会让
    「波动率」在图表和信号里给出两个数。
    """
    if period <= 0 or len(values) < period:
        return None
    window = values[-period:]
    mean = sum(window) / period
    variance = sum((value - mean) ** 2 for value in window) / period
    return variance**0.5


def linear_slope(values: Sequence[float]) -> float | None:
    """最小二乘斜率（每步变化量）"""
    n = len(values)
    if n < 2:
        return None
    x_mean = (n - 1) / 2
    y_mean = sum(values) / n
    numerator = sum((i - x_mean) * (v - y_mean) for i, v in enumerate(values))
    denominator = sum((i - x_mean) ** 2 for i in range(n))
    return numerator / denominator if denominator else None


def change_pct(current: float | None, previous: float | None) -> float | None:
    """变化率（%）；分母为 0 或缺失时返回 None，绝不返回 0 冒充「没变化」"""
    if current is None or previous is None or previous == 0:
        return None
    return (current - previous) / previous * 100


def percentile_rank(values: Sequence[float], value: float | None) -> float | None:
    """value 在样本中的分位（0-100）。

    用于「这个量比算大还是小」这类**相对**判断：绝对值 1.8 在不同品种、
    不同时段含义完全不同，分位数才是可比的。样本少于 20 个不给结论。
    """
    if value is None or len(values) < 20:
        return None
    below = sum(1 for item in values if item < value)
    equal = sum(1 for item in values if item == value)
    return (below + equal / 2) / len(values) * 100


def max_drawdown_pct(values: Sequence[float]) -> float | None:
    """区间最大回撤（%，正数）"""
    if len(values) < 2:
        return None
    peak = values[0]
    worst = 0.0
    for value in values:
        peak = max(peak, value)
        if peak > 0:
            worst = max(worst, (peak - value) / peak * 100)
    return worst
