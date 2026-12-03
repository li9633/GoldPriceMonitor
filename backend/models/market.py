"""行情快照的存储模型（行情扩展 P1）。

`PriceQuote` 是**数据源的返回物**（provider 层，允许字段缺失、单位随源变化）；
`MarketTick` 是**落库的行**（mapper 层，字段与 `market_ticks` 表一一对应）。

分两层的原因：provider 会换（新浪/代理/期货公司），表结构不能跟着变；
而表里每一列的含义必须唯一确定，才能被后面的指标层直接消费。
"""

from dataclasses import dataclass

from providers.price.base import PriceQuote


@dataclass
class MarketTick:
    """一条行情快照 —— 与 `market_ticks` 表同构

    数值**保持源口径**（不做单位换算）：`volume` 在 `gds_` 下是千克、在 `nf_`
    下是手。换算交给 `providers.market.units`，读的时候按 symbol 决定，
    写的时候不猜 —— 否则「同一个数字两种含义」迟早会算错。
    """

    symbol: str
    price: float
    trade_date: str | None = None
    bid: float | None = None
    ask: float | None = None
    open: float | None = None
    high: float | None = None
    low: float | None = None
    prev_close: float | None = None
    volume: float | None = None
    open_interest: float | None = None
    source: str = ""

    @classmethod
    def from_quote(cls, quote: PriceQuote) -> "MarketTick":
        return cls(
            symbol=quote.symbol,
            price=quote.price,
            trade_date=quote.trade_date or None,
            bid=quote.bid,
            ask=quote.ask,
            open=quote.open,
            high=quote.high,
            low=quote.low,
            prev_close=quote.prev_close,
            volume=quote.volume,
            open_interest=quote.open_interest,
            source=quote.source,
        )

    @classmethod
    def from_mapping(cls, symbol: str, data: dict) -> "MarketTick":
        """从 `PriceService` 的展示字典还原。

        `symbol` 由调用方传入（取自字典的键）而不是读 `data["symbol"]`：
        快照表里 symbol 是主键的一部分，不能依赖展示字典一定带这个字段。
        """
        return cls(
            symbol=symbol,
            price=float(data["price"]),
            trade_date=data.get("date") or None,
            bid=data.get("bid"),
            ask=data.get("ask"),
            open=data.get("open"),
            high=data.get("high"),
            low=data.get("low"),
            prev_close=data.get("prev_close"),
            volume=data.get("volume"),
            open_interest=data.get("open_interest"),
            source=data.get("source") or "",
        )

    @property
    def has_volume(self) -> bool:
        return self.volume is not None and self.volume > 0

    def as_row(self, timestamp: int) -> tuple:
        """落库参数元组（顺序与 `PriceMapper.save_market_ticks` 的 SQL 对齐）"""
        return (
            timestamp,
            self.symbol,
            self.trade_date,
            self.price,
            self.bid,
            self.ask,
            self.open,
            self.high,
            self.low,
            self.prev_close,
            self.volume,
            self.open_interest,
            self.source,
        )
