"""指标层的输入/输出类型 —— 全部是不可变值对象，没有任何 IO。

为什么单独定义而不直接用字典：指标函数要能被单测逐一手算校验，
字段名拼错在字典里是 `None`，在 dataclass 里是 `TypeError`。
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class TickPoint:
    """一条原始快照（对应 `market_ticks` 的一行）

    `volume` 是**当日累计值**（源的口径），不是本笔成交量 —— 这个区别决定了
    所有量能指标都必须先做差分（见 `bars.build_bars`），否则「量比」会变成
    「今天的累计量 ÷ 今天的累计量 ≈ 1」，永远看不出放量。
    """

    ts: int
    price: float
    volume: float | None = None
    open_interest: float | None = None
    trade_date: str | None = None


@dataclass(frozen=True)
class Bar:
    """重采样后的一根 K 线

    `volume` 是**本 bar 内的增量**（已做差分与日切处理），可直接参与均值比较；
    `open_interest` 是 bar 末尾的持仓量（存量，不做差分）。
    """

    ts: int
    open: float
    high: float
    low: float
    close: float
    volume: float | None = None
    open_interest: float | None = None
    ticks: int = 1

    @property
    def typical(self) -> float:
        """典型价 (H+L+C)/3 —— 部分指标用它代替收盘价以降低噪声"""
        return (self.high + self.low + self.close) / 3
