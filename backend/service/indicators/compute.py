"""把一组快照算成一份指标快照（纯函数，无 IO）。

边界：**只算「能从 tick 序列算出来」的东西**。跨品种比价（金银比、内外溢价）
来自 `market_context`，宏观（实际利率、COT）来自 `market_daily` —— 那些不是
时间序列指标，硬塞进来会让这个函数开始依赖数据库。P5 在组装 LLM 上下文时
把三者合并。

所有字段都可能为 None（样本不足/源不提供该字段），调用方必须能处理。
这不是「偷懒」，而是刻意的：用一个残缺窗口算出的指标比 None 危险得多。
"""

from service.indicators.bars import build_bars, closes
from service.indicators.momentum import macd, roc, rsi
from service.indicators.structure import (
    distance_from_extreme,
    slope_pct_per_bar,
    trend_structure,
)
from service.indicators.types import TickPoint
from service.indicators.volatility import atr, atr_pct, bollinger
from service.indicators.volume import (
    obv_slope,
    oi_change_pct,
    open_interest_regime,
    price_volume_divergence,
    volume_ratio,
)

#: 默认重采样粒度。5 分钟在「噪声足够小」和「样本足够多」之间比较平衡：
#: 14 根 ATR 覆盖 70 分钟，20 根布林覆盖 100 分钟，日内能算出有意义的值。
DEFAULT_INTERVAL_SECONDS = 300


def compute_all(
    ticks: list[TickPoint], interval_seconds: int = DEFAULT_INTERVAL_SECONDS
) -> dict:
    """算出一份完整的指标快照（价格类 + 量能类 + 结构类）。"""
    bars = build_bars(ticks, interval_seconds)
    if not bars:
        return {"bars": 0, "price": None}

    prices = closes(bars)
    boll = bollinger(prices)
    macd_value = macd(prices)
    structure = trend_structure(bars)
    extreme = distance_from_extreme(bars)

    return {
        "bars": len(bars),
        "interval_seconds": interval_seconds,
        "price": prices[-1],
        "volatility": {
            "atr": atr(bars),
            "atr_pct": atr_pct(bars),
            "percent_b": (boll or {}).get("percent_b"),
            "bandwidth_pct": (boll or {}).get("bandwidth_pct"),
        },
        "momentum": {
            "rsi14": rsi(prices),
            "macd_hist": (macd_value or {}).get("hist"),
            "macd_hist_rising": (macd_value or {}).get("hist_rising"),
            "roc20": roc(prices),
        },
        "volume": {
            "volume_ratio": volume_ratio(bars),
            "obv_slope": obv_slope(bars),
            "oi_change_pct": oi_change_pct(bars),
            "oi_regime": open_interest_regime(bars),
            "divergence": price_volume_divergence(bars),
        },
        "structure": {
            "trend": (structure or {}).get("structure"),
            # trend 为 None（摆动点不足）时用它兜底
            "slope_pct_per_bar": slope_pct_per_bar(bars),
            "position_in_range": (extreme or {}).get("position"),
            "pct_below_high": (extreme or {}).get("pct_below_high"),
            "pct_above_low": (extreme or {}).get("pct_above_low"),
        },
    }
