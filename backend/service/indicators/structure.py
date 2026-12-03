"""趋势结构 —— 用摆动高低点判定「上升 / 下降 / 区间」。

为什么不用均线斜率：斜率分不清「趋势中的回调」和「趋势反转」。
价格从 100 涨到 110 回落到 105，斜率可能已经转负，但结构仍然是
更高的高点 + 更高的低点（HH/HL），趋势没坏。结构法看的是拐点序列，
比斜率更贴近交易者实际判断趋势的方式。

代价是**滞后**：摆动点必须等右侧确认（`right` 根不回破）才能成立，
所以最近的拐点总要晚几根线才知道。这是结构法的固有属性，不是缺陷。
"""

from service.indicators.series import linear_slope
from service.indicators.types import Bar


def swing_points(
    bars: list[Bar], left: int = 2, right: int = 2
) -> list[dict]:
    """找出摆动高/低点。

    判定条件：该根的高点严格高于左右各 `left`/`right` 根的高点（低点同理）。
    用严格大于而不是大于等于，是为了让「平台整理」不产生伪拐点 ——
    一堆等高的高点如果都算拐点，结构判定会得到随机的 HH/LH。
    """
    if left <= 0 or right <= 0 or len(bars) < left + right + 1:
        return []

    points: list[dict] = []
    for i in range(left, len(bars) - right):
        window_left = bars[i - left : i]
        window_right = bars[i + 1 : i + 1 + right]
        if all(bars[i].high > bar.high for bar in window_left) and all(
            bars[i].high > bar.high for bar in window_right
        ):
            points.append({"index": i, "price": bars[i].high, "kind": "high"})
        if all(bars[i].low < bar.low for bar in window_left) and all(
            bars[i].low < bar.low for bar in window_right
        ):
            points.append({"index": i, "price": bars[i].low, "kind": "low"})
    points.sort(key=lambda point: point["index"])
    return points


def trend_structure(bars: list[Bar], left: int = 2, right: int = 2) -> dict | None:
    """结构判定：`up`（HH+HL）/ `down`（LH+LL）/ `range`（其余）。

    需要至少两个高点与两个低点。样本不足返回 None —— 用一个拐点判断趋势
    等于没有判断，而且会给出很自信的错误结论。
    """
    points = swing_points(bars, left, right)
    highs = [point for point in points if point["kind"] == "high"]
    lows = [point for point in points if point["kind"] == "low"]
    if len(highs) < 2 or len(lows) < 2:
        return None

    higher_high = highs[-1]["price"] > highs[-2]["price"]
    higher_low = lows[-1]["price"] > lows[-2]["price"]

    if higher_high and higher_low:
        structure = "up"
    elif not higher_high and not higher_low:
        structure = "down"
    else:
        structure = "range"

    return {
        "structure": structure,
        "last_high": highs[-1]["price"],
        "prev_high": highs[-2]["price"],
        "last_low": lows[-1]["price"],
        "prev_low": lows[-2]["price"],
        "higher_high": higher_high,
        "higher_low": higher_low,
        "swing_count": len(points),
    }


def slope_pct_per_bar(bars: list[Bar], period: int = 20) -> float | None:
    """回归斜率折算成「每根线涨跌百分之几」。

    为什么需要它：`trend_structure()` 要求至少两个高点 + 两个低点，在近乎单边的
    窗口里**一个摆动点都找不出来**，会返回 None。这时斜率是唯一可用的方向信息。

    返回的是**原始斜率**而不是 up/down 判定：判定需要阈值，而阈值属于信号层
    （要拿真实数据校准）。这里只回答「每根线平均涨 0.02%」。
    """
    if period <= 1 or len(bars) < period:
        return None
    window = bars[-period:]
    slope = linear_slope([bar.close for bar in window])
    last = window[-1].close
    if slope is None or last <= 0:
        return None
    return slope / last * 100


def distance_from_extreme(
    bars: list[Bar], lookback: int = 60
) -> dict | None:
    """距区间高低点的位置（0 = 最低，1 = 最高）与百分比距离。"""
    if len(bars) < 2:
        return None
    window = bars[-lookback:]
    high = max(bar.high for bar in window)
    low = min(bar.low for bar in window)
    last = window[-1].close
    span = high - low
    return {
        "window_high": high,
        "window_low": low,
        "position": (last - low) / span if span > 0 else None,
        "pct_below_high": (high - last) / high * 100 if high > 0 else None,
        "pct_above_low": (last - low) / low * 100 if low > 0 else None,
    }
