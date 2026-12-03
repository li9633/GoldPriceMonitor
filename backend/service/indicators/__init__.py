"""指标层（行情扩展 P4）—— 纯函数，无 IO、无全局状态。

设计约定：

- 输入是内存里的序列（`TickPoint` / `Bar` / `list[float]`），输出是数值或字典；
- 样本不足一律返回 None，不返回「凑合算出来」的数；
- 阈值**不在这里**。这里只回答「量比是 1.8」，回答「1.8 算不算放量」是信号层的事
  —— 因为阈值需要拿真实数据校准，而计算逻辑不需要。

分层：

    types      输入/输出值对象
    bars       快照 → K 线（含成交量差分与日切）
    series     均值/标准差/斜率/分位
    volatility ATR、布林带
    momentum   RSI、MACD、ROC
    volume     量比、OBV、持仓状态、量价背离
    structure  摆动点、趋势结构
    compute    以上各项的组装入口
"""

from service.indicators.bars import build_bars, closes, volumes
from service.indicators.compute import DEFAULT_INTERVAL_SECONDS, compute_all
from service.indicators.momentum import macd, roc, rsi
from service.indicators.series import (
    change_pct,
    ema_series,
    linear_slope,
    max_drawdown_pct,
    percentile_rank,
    sma,
    stdev,
)
from service.indicators.structure import (
    distance_from_extreme,
    slope_pct_per_bar,
    swing_points,
    trend_structure,
)
from service.indicators.types import Bar, TickPoint
from service.indicators.volatility import (
    atr,
    atr_pct,
    bollinger,
    true_range,
    true_ranges,
)
from service.indicators.volume import (
    amplitude_rank,
    day_change_pct,
    gap_pct,
    intraday_amplitude,
    obv,
    obv_slope,
    oi_change_pct,
    open_interest_regime,
    price_volume_divergence,
    spread_bp,
    volume_ratio,
)

__all__ = [
    "DEFAULT_INTERVAL_SECONDS",
    "Bar",
    "TickPoint",
    "amplitude_rank",
    "atr",
    "atr_pct",
    "bollinger",
    "build_bars",
    "change_pct",
    "closes",
    "compute_all",
    "day_change_pct",
    "distance_from_extreme",
    "ema_series",
    "gap_pct",
    "intraday_amplitude",
    "linear_slope",
    "macd",
    "max_drawdown_pct",
    "obv",
    "obv_slope",
    "oi_change_pct",
    "open_interest_regime",
    "percentile_rank",
    "price_volume_divergence",
    "roc",
    "rsi",
    "slope_pct_per_bar",
    "sma",
    "spread_bp",
    "stdev",
    "swing_points",
    "trend_structure",
    "true_range",
    "true_ranges",
    "volumes",
    "volume_ratio",
]
