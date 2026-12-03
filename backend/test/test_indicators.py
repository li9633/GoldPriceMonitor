"""行情扩展 P4 测试 —— 指标纯函数。

每个断言都对着**手算值**，而不是「跑出来是多少就写多少」。这些函数之后要
驱动真金白银的建议，公式错了不会报错，只会给出一条自信的错误结论。

覆盖的边界：
- 样本不足一律 None（不拿残缺窗口凑结果）
- 除零/常量序列（布林带宽度为 0、RSI 全平）
- 成交量差分与跨日归零（最容易算错且最难发现的一处）
- 四种价量持仓状态（增仓上涨 / 减仓上涨 / 增仓下跌 / 减仓下跌）

运行：
    cd backend && uv run python -m pytest test/test_indicators.py -q
"""

import pytest

from service.indicators import (
    Bar,
    TickPoint,
    amplitude_rank,
    atr,
    atr_pct,
    bollinger,
    build_bars,
    change_pct,
    compute_all,
    day_change_pct,
    distance_from_extreme,
    ema_series,
    gap_pct,
    intraday_amplitude,
    linear_slope,
    macd,
    max_drawdown_pct,
    obv,
    obv_slope,
    oi_change_pct,
    open_interest_regime,
    percentile_rank,
    price_volume_divergence,
    roc,
    rsi,
    slope_pct_per_bar,
    sma,
    spread_bp,
    stdev,
    swing_points,
    trend_structure,
    true_range,
    volume_ratio,
)


def _bar(close: float, *, high=None, low=None, volume=None, oi=None, ts=0) -> Bar:
    return Bar(
        ts=ts,
        open=close,
        high=high if high is not None else close,
        low=low if low is not None else close,
        close=close,
        volume=volume,
        open_interest=oi,
    )


# ==================== 重采样 ====================


def test_build_bars_groups_and_aggregates() -> None:
    ticks = [
        TickPoint(ts=0, price=100),
        TickPoint(ts=10, price=101),
        TickPoint(ts=20, price=99),
        TickPoint(ts=30, price=102),
    ]
    bars = build_bars(ticks, interval_seconds=20)
    assert len(bars) == 2
    assert (bars[0].open, bars[0].high, bars[0].low, bars[0].close) == (100, 101, 100, 101)
    assert (bars[1].open, bars[1].high, bars[1].low, bars[1].close) == (99, 102, 99, 102)


def test_build_bars_converts_cumulative_volume_to_delta() -> None:
    """源给的是当日累计量：直接比较两根 tick 永远约等于 1，必须差分"""
    ticks = [
        TickPoint(ts=0, price=100, volume=100),
        TickPoint(ts=10, price=101, volume=110),
        TickPoint(ts=20, price=99, volume=130),
        TickPoint(ts=30, price=102, volume=150),
    ]
    bars = build_bars(ticks, interval_seconds=20)
    assert [bar.volume for bar in bars] == [110, 40]
    # 不变量：各段增量之和 == 最后一条累计值（同一交易日内）
    assert sum(bar.volume for bar in bars) == 150


def test_build_bars_resets_volume_on_new_session() -> None:
    """隔夜后累计值从头开始，做差会得到负数 —— 必须按会话起点处理"""
    ticks = [
        TickPoint(ts=0, price=100, volume=5000, trade_date="2026-12-02"),
        TickPoint(ts=10, price=100, volume=5100, trade_date="2026-12-02"),
        TickPoint(ts=20, price=101, volume=200, trade_date="2026-12-03"),
        TickPoint(ts=30, price=101, volume=260, trade_date="2026-12-03"),
    ]
    bars = build_bars(ticks, interval_seconds=20)
    assert bars[0].volume == 5100, "首段 = 开盘至今累计"
    assert bars[1].volume == 260, "新会话首条直接作为增量，而不是 200−5100"


def test_build_bars_sorts_and_skips_invalid_prices() -> None:
    ticks = [
        TickPoint(ts=20, price=101),
        TickPoint(ts=0, price=100),
        TickPoint(ts=10, price=0),
    ]
    bars = build_bars(ticks, interval_seconds=60)
    assert len(bars) == 1, "乱序输入按时间排序后应落进同一个桶"
    assert bars[0].open == 100 and bars[0].close == 101


def test_build_bars_requires_positive_interval() -> None:
    with pytest.raises(ValueError):
        build_bars([TickPoint(ts=0, price=1)], 0)


def test_build_bars_empty_input() -> None:
    assert build_bars([], 300) == []


# ==================== 序列基础 ====================


def test_sma_and_stdev() -> None:
    values = [1, 2, 3, 4, 5]
    assert sma(values, 5) == 3
    assert sma(values, 6) is None, "样本不足返回 None，不缩短窗口"
    # 总体标准差：sqrt(((1-3)^2+(2-3)^2+0+1+1)/5) = sqrt(2)
    assert stdev(values, 5) == pytest.approx(2**0.5)


def test_ema_starts_from_first_value() -> None:
    """EMA 起点用首值，长度与输入一致 —— 下游 MACD 不必处理索引偏移"""
    result = ema_series([1, 2, 3], 2)
    assert result[0] == 1
    # alpha=2/3：1 → 1.6667 → 2.5556（23/9）
    assert result[-1] == pytest.approx(23 / 9, abs=1e-9)


def test_linear_slope() -> None:
    assert linear_slope([1, 2, 3, 4]) == pytest.approx(1.0)
    assert linear_slope([4, 3, 2, 1]) == pytest.approx(-1.0)
    assert linear_slope([5]) is None


def test_change_pct_never_fakes_zero() -> None:
    """分母为 0 时返回 None，而不是 0 —— 0 会被读成「没变化」"""
    assert change_pct(110, 100) == pytest.approx(10.0)
    assert change_pct(100, 0) is None
    assert change_pct(None, 100) is None


def test_percentile_rank_needs_enough_samples() -> None:
    assert percentile_rank([float(i) for i in range(19)], 5) is None
    values = [float(i) for i in range(1, 21)]
    assert percentile_rank(values, 10.5) == pytest.approx(50.0)


def test_max_drawdown() -> None:
    assert max_drawdown_pct([100, 120, 90, 110]) == pytest.approx(25.0)


# ==================== 波动 ====================


def _atr_bars() -> list[Bar]:
    return [
        _bar(100, high=102, low=99),
        _bar(103, high=104, low=101),
        _bar(104, high=105, low=102),
        _bar(107, high=108, low=104),
    ]


def test_true_range_includes_gap() -> None:
    """跳空必须计入：只算 高−低 会低估隔夜消息造成的波动"""
    assert true_range(prev_close=100, high=104, low=101) == 4, "|104−100| 大于 高−低"
    assert true_range(prev_close=103, high=105, low=102) == 3


def test_atr_hand_computed() -> None:
    # TR: [max(3,|104-100|,|101-100|)=4, 3, 4] → 均值 11/3
    assert atr(_atr_bars(), period=3) == pytest.approx(11 / 3)
    assert atr(_atr_bars(), period=4) is None, "只有 3 根 TR，样本不足"


def test_atr_pct_is_relative_to_last_close() -> None:
    value = atr_pct(_atr_bars(), period=3)
    assert value == pytest.approx(11 / 3 / 107 * 100)


def test_bollinger_hand_computed() -> None:
    closes = [float(i) for i in range(1, 21)]
    result = bollinger(closes, period=20)
    assert result is not None
    assert result["mid"] == pytest.approx(10.5)
    # 总体标准差 sqrt(399*20/12/20) = sqrt(33.25)
    assert result["sd"] == pytest.approx(33.25**0.5)
    assert result["percent_b"] == pytest.approx((20 + 1.0326) / 23.0651, abs=1e-3)


def test_bollinger_constant_series_has_no_percent_b() -> None:
    """价格完全不动时带宽为 0，%B 无定义 —— 不能返回 0 或 0.5"""
    result = bollinger([100.0] * 20, period=20)
    assert result is not None
    assert result["percent_b"] is None
    assert result["bandwidth_pct"] == pytest.approx(0.0)


# ==================== 动量 ====================


def test_rsi_all_up_is_100_and_flat_is_50() -> None:
    assert rsi([float(i) for i in range(1, 16)]) == 100
    assert rsi([100.0] * 15) == 50, "完全不动是中性，不是超卖"


def test_rsi_needs_period_plus_one() -> None:
    assert rsi([float(i) for i in range(1, 15)]) is None, "14 个点只够 13 个变动"


def test_macd_on_linear_uptrend() -> None:
    closes = [100.0 + i for i in range(40)]
    result = macd(closes)
    assert result is not None
    assert result["macd"] > 0, "线性上涨时快线应在慢线之上"
    assert isinstance(result["hist_rising"], bool)


def test_macd_needs_enough_samples() -> None:
    assert macd([100.0] * 30) is None, "26+9=35 根起算"


def test_roc() -> None:
    closes = [100.0] * 20 + [110.0]
    assert roc(closes, period=20) == pytest.approx(10.0)


# ==================== 量能 ====================


def test_volume_ratio() -> None:
    bars = [_bar(100, volume=100), _bar(100, volume=100), _bar(100, volume=200)]
    assert volume_ratio(bars, lookback=2) == pytest.approx(2.0)
    assert volume_ratio(bars, lookback=5) is None


def test_volume_ratio_ignores_zero_baseline() -> None:
    bars = [_bar(100, volume=0), _bar(100, volume=0), _bar(100, volume=50)]
    assert volume_ratio(bars, lookback=2) is None, "基准为 0 时量比无定义"


def test_obv_hand_computed() -> None:
    bars = [
        _bar(100, volume=10),
        _bar(101, volume=20),  # 涨 → +20
        _bar(100, volume=30),  # 跌 → −30
        _bar(102, volume=40),  # 涨 → +40
    ]
    assert obv(bars) == [0, 20, -10, 30]
    assert obv_slope(bars, period=3) == pytest.approx(5.0)


def test_obv_requires_complete_volume() -> None:
    bars = [_bar(100, volume=10), _bar(101, volume=None)]
    assert obv(bars) is None, "部分缺失会让累积值整体偏移且不易发现"


def test_oi_change_pct() -> None:
    bars = [_bar(100, oi=1000), _bar(101, oi=1100)]
    assert oi_change_pct(bars) == pytest.approx(10.0)


@pytest.mark.parametrize(
    ("prev_close", "close", "prev_oi", "oi", "expected"),
    [
        (100, 101, 1000, 1100, "增仓上涨"),
        (100, 101, 1000, 900, "减仓上涨"),
        (100, 99, 1000, 1100, "增仓下跌"),
        (100, 99, 1000, 900, "减仓下跌"),
        (100, 100, 1000, 900, "平仓整理"),
        (100, 101, 1000, 1000, "平仓整理"),
    ],
)
def test_open_interest_regime_four_quadrants(
    prev_close, close, prev_oi, oi, expected
) -> None:
    """价量持仓四象限：只看价格永远分不出「新多进场」和「空头回补」"""
    bars = [_bar(prev_close, oi=prev_oi), _bar(close, oi=oi)]
    assert open_interest_regime(bars) == expected


def test_price_volume_divergence_bearish() -> None:
    bars = [_bar(100 + i, volume=100) for i in range(19)]
    bars.append(_bar(200, volume=10))  # 新高但量能骤减
    assert price_volume_divergence(bars, lookback=20) == "bearish"


def test_price_volume_divergence_absent_when_volume_expands() -> None:
    bars = [_bar(100 + i, volume=100) for i in range(19)]
    bars.append(_bar(200, volume=500))
    assert price_volume_divergence(bars, lookback=20) is None


def test_intraday_metrics() -> None:
    assert intraday_amplitude(110, 90, 100) == pytest.approx(20.0)
    assert gap_pct(102, 100) == pytest.approx(2.0)
    assert day_change_pct(105, 100) == pytest.approx(5.0)
    assert intraday_amplitude(110, 90, 0) is None, "昨收为 0 时不给结论"


def test_spread_bp() -> None:
    # (0.50 / 786.65) * 10000 ≈ 6.36 bp
    assert spread_bp(786.40, 786.90) == pytest.approx(0.5 / 786.65 * 10000, rel=1e-6)
    assert spread_bp(None, 1.0) is None


def test_amplitude_rank() -> None:
    history = [float(i) for i in range(1, 21)]
    assert amplitude_rank(history, 10.5) == pytest.approx(50.0)
    assert amplitude_rank(history[:10], 10.5) is None


# ==================== 结构 ====================


def _zigzag(closes: list[float]) -> list[Bar]:
    return [_bar(close) for close in closes]


def test_swing_points_on_zigzag() -> None:
    bars = _zigzag([10, 11, 13, 11, 10, 11, 13, 15, 13, 11, 12, 14, 17, 14, 12])
    points = swing_points(bars, left=2, right=2)
    highs = [p["price"] for p in points if p["kind"] == "high"]
    lows = [p["price"] for p in points if p["kind"] == "low"]
    assert highs == [13, 15, 17]
    assert lows == [10, 11]


def test_trend_structure_up() -> None:
    bars = _zigzag([10, 11, 13, 11, 10, 11, 13, 15, 13, 11, 12, 14, 17, 14, 12])
    result = trend_structure(bars, left=2, right=2)
    assert result is not None
    assert result["structure"] == "up", "更高的高点 + 更高的低点"
    assert result["higher_high"] and result["higher_low"]


def test_trend_structure_down() -> None:
    bars = _zigzag([20, 19, 17, 19, 20, 19, 17, 15, 17, 19, 18, 16, 13, 16, 18])
    result = trend_structure(bars, left=2, right=2)
    assert result is not None
    assert result["structure"] == "down"


def test_trend_structure_range() -> None:
    """高点下移但低点上移（收敛）→ 区间，不硬凑方向"""
    bars = _zigzag([10, 11, 13, 11, 10, 11, 13, 15, 13, 11, 12, 13, 12, 11])
    result = trend_structure(bars, left=2, right=2)
    assert result is not None
    assert result["structure"] == "range"


def test_slope_pct_per_bar_is_fallback_when_no_swings() -> None:
    """近乎单边的窗口里一个摆动点都找不到，此时只有斜率能给方向"""
    bars = _zigzag([100 + i for i in range(20)])
    assert trend_structure(bars, left=2, right=2) is None
    slope = slope_pct_per_bar(bars, period=20)
    assert slope is not None and slope > 0
    assert slope == pytest.approx(1 / 119 * 100, rel=1e-6), "每根线涨 1 元，末价 119"


def test_trend_structure_needs_two_swings() -> None:
    assert trend_structure(_zigzag([10, 11, 12]), left=2, right=2) is None


def test_distance_from_extreme() -> None:
    bars = _zigzag([100, 110, 90, 100])
    result = distance_from_extreme(bars)
    assert result is not None
    assert result["window_high"] == 110 and result["window_low"] == 90
    assert result["position"] == pytest.approx(0.5)
    assert result["pct_above_low"] == pytest.approx(100 / 90 * 100 - 100)


# ==================== 组装 ====================


def test_compute_all_returns_grouped_snapshot() -> None:
    ticks = [
        TickPoint(
            ts=i * 60,
            price=100 + (i % 5),
            volume=1000 + i * 10,
            open_interest=5000 + i,
            trade_date="2026-12-03",
        )
        for i in range(60)
    ]
    result = compute_all(ticks, interval_seconds=300)
    assert result["bars"] == 12
    assert result["price"] is not None
    for group in ("volatility", "momentum", "volume", "structure"):
        assert group in result
    assert result["volume"]["oi_regime"] in {
        "增仓上涨",
        "减仓上涨",
        "增仓下跌",
        "减仓下跌",
        "平仓整理",
    }


def test_compute_all_on_empty_input() -> None:
    assert compute_all([]) == {"bars": 0, "price": None}
