"""动量类指标 —— RSI、MACD、ROC。

三者都在回答同一个问题的不同侧面：**最近的变动是在加速还是衰竭**。
放在一起是因为它们经常互相矛盾（RSI 超买但 MACD 柱还在放大），
而矛盾本身就是信息 —— 与其让某单个指标下结论，不如把三个都摆出来。

RSI 必须注明适用边界：它在震荡市有效，单边市会长期钝化（一路 70+ 不回头）。
所以上层只在「趋势判定为 range」时才允许 RSI 参与决策。
"""

from collections.abc import Sequence

from service.indicators.series import ema_series


def rsi(closes: Sequence[float], period: int = 14) -> float | None:
    """相对强弱指标（Wilder 平滑），0-100。

    边界处理：平均跌幅为 0 时返回 100（全是涨），平均涨幅为 0 时返回 0。
    两者都为 0（价格完全不动）返回 50 —— 不是 0 也不是 100，避免把「没波动」
    误报成「极度超卖」。
    """
    if period <= 0 or len(closes) < period + 1:
        return None

    gains: list[float] = []
    losses: list[float] = []
    for i in range(1, len(closes)):
        delta = closes[i] - closes[i - 1]
        gains.append(max(delta, 0.0))
        losses.append(max(-delta, 0.0))

    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for i in range(period, len(gains)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period

    if avg_gain == 0 and avg_loss == 0:
        return 50.0
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100 - 100 / (1 + rs)


def macd(
    closes: Sequence[float], fast: int = 12, slow: int = 26, signal: int = 9
) -> dict | None:
    """MACD：快慢 EMA 之差 + 信号线 + 柱体。

    `hist` 是最有用的那一个：它的**符号**表示多空，**斜率**表示动量在加强还是
    衰减。零轴上方柱体收缩，比「MACD 还在零轴上方」更早给出转弱信号。
    """
    if fast <= 0 or slow <= 0 or signal <= 0 or fast >= slow:
        return None
    if len(closes) < slow + signal:
        return None

    ema_fast = ema_series(closes, fast)
    ema_slow = ema_series(closes, slow)
    macd_line = [f - s for f, s in zip(ema_fast, ema_slow, strict=True)]
    signal_line = ema_series(macd_line, signal)
    hist = macd_line[-1] - signal_line[-1]
    prev_hist = macd_line[-2] - signal_line[-2]
    return {
        "macd": macd_line[-1],
        "signal": signal_line[-1],
        "hist": hist,
        "hist_prev": prev_hist,
        "hist_rising": hist > prev_hist,
    }


def roc(closes: Sequence[float], period: int = 20) -> float | None:
    """变化率（%）：与 period 根之前相比涨跌多少"""
    if period <= 0 or len(closes) < period + 1:
        return None
    base = closes[-period - 1]
    if base == 0:
        return None
    return (closes[-1] - base) / base * 100
