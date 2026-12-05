"""黄金价格数据源抽象（infra-refactor-plan §3 + 行情扩展 P1）。

与汇率（`providers/`）、日历（`providers/calendar/`）同一模式：
调用方只认接口，数据源可替换。

报价结构 `PriceQuote` 携带**源数据**：价格与交易时间之外，从 2026-12 起
还带上成交量、持仓量、买卖价、今开/最高/最低/昨收 —— 这些字段原本就在
新浪响应里，只是一直没被取。品种中文名、人民币折算等展示层逻辑仍留在
`PriceService`。

**单位不在本层换算**：`gds_`（千克）、`nf_`（手，1 手 1000g）、`hf_`（无成交量）
三套口径见 `providers/market/units.py`。这里只负责「取到数」。
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass

#: 兜底布局：只取价格/时间/日期。
#: 新浪系行情文本的字段位置（huilvbiao 为新浪的代理，布局一致）。
FIELD_INDEX_MAP = {"default": {"price": 0, "time": 6, "date": 12}}

#: 按品种前缀区分的完整布局（2026-12-03 实测确认，见
#: `scripts/probe_market_indicators.py`）。
#:
#: - `gds_` 上金所现货/延期：14 字段，[9] 为成交量，**无持仓量**；
#: - `hf_` 外盘：14-15 字段，[1] 昨收常为空串，成交/持仓位为 0（源不提供）；
#: - `nf_` 国内期货：44 字段，[13] 持仓量、[14] 成交量，另含 5 档盘口。
#:   [1] 时间为 HHMMSS 而非 HH:MM:SS，解析时统一归一。
LAYOUTS: dict[str, dict[str, int]] = {
    "gds": {
        "price": 0,
        "bid": 2,
        "ask": 3,
        "high": 4,
        "low": 5,
        "time": 6,
        "prev_close": 7,
        "open": 8,
        "volume": 9,
        "date": 12,
    },
    "hf": {
        "price": 0,
        "bid": 2,
        "ask": 3,
        "high": 4,
        "low": 5,
        "time": 6,
        "prev_close": 7,
        "open": 8,
        "date": 12,
    },
    "nf": {
        "price": 8,
        "bid": 6,
        "ask": 7,
        "high": 3,
        "low": 4,
        "time": 1,
        "prev_close": 5,
        "open": 2,
        "volume": 14,
        "open_interest": 13,
        "date": 17,
    },
    #: `znb_` 指标类（VIX 等）：名称打头，价格在 [1]，日期在时间之前。
    #: 实测校验：18.37 − 19.25 = −0.88，与源给出的涨跌额完全吻合，
    #: 故 [9] 为昨收、[8] 为今开。
    "znb": {
        "price": 1,
        "time": 7,
        "date": 6,
        "open": 8,
        "prev_close": 9,
        "high": 10,
        "low": 11,
    },
    #: `fx_` 汇率（在岸人民币即期）：时间打头、价格在 [1]、日期在末尾。
    #: 买卖价位（[2]/[3]）在实测中出现过「买 > 卖」的反常排列，故不映射 ——
    #: 折算只需要中间价，点差不可信就别取。
    "fx": {
        "price": 1,
        "time": 0,
        "date": 17,
    },
}

#: 个别品种的布局与同前缀其它品种都不同，按 symbol 精确覆盖。
#:
#: `DINIW`（美元指数）以时间打头、日期在末尾，只有 11 个字段 ——
#: 用 `hf_` 布局解析会直接报「字段不足」，这正是 2026-12-03 冒烟时发现的。
#: 它没有可靠的买卖价与昨收（[8] 与现价恒等），故这两项刻意不映射：
#: 宁可缺，也不要一个「涨跌幅恒为 0」的假指标。
EXACT_LAYOUTS: dict[str, dict[str, int]] = {
    "DINIW": {
        "price": 1,
        "time": 0,
        "date": 10,
        "open": 5,
        "high": 6,
        "low": 7,
    },
}


def symbol_prefix(symbol: str) -> str | None:
    """取品种前缀（`gds_AUTD` → `gds`），无匹配返回 None"""
    prefix, sep, _ = symbol.partition("_")
    if not sep:
        return None
    return prefix if prefix in LAYOUTS else None


def resolve_layout(symbol: str) -> dict[str, int]:
    """品种 → 字段布局。

    优先级：**精确品种 → 前缀 → 兜底**。
    先查精确表是必须的：`DINIW` 没有下划线，前缀解析不出东西，
    落到兜底布局会取到时间字符串当价格。
    """
    exact = EXACT_LAYOUTS.get(symbol)
    if exact is not None:
        return exact
    prefix = symbol_prefix(symbol)
    return LAYOUTS[prefix] if prefix else FIELD_INDEX_MAP["default"]


def parse_field(fields: list[str], layout: dict[str, int], key: str) -> float | None:
    """按布局取一个数值字段；缺失、空串、`--` 一律返回 None

    源里「没有这个数」和「这个数是 0」是两回事：`hf_` 的成交量恒为 "0"
    表示不提供，而 `nf_` 的持仓量 0 是真实值（冷门合约）。空串一律 None，
    显式 "0" 保留 —— 让上层自己判断。
    """
    index = layout.get(key)
    if index is None or index >= len(fields):
        return None
    raw = fields[index].strip()
    if not raw or raw == "--":
        return None
    try:
        return float(raw)
    except ValueError:
        return None


def parse_positive(
    fields: list[str], layout: dict[str, int], key: str
) -> float | None:
    """取一个「非正数即无意义」的字段（买卖价/开高低/昨收/成交量/持仓量）

    `nf_` 的昨收恒为 `0.000`、`hf_` 的成交量恒为 `0` —— 都是「源不提供」的
    占位写法，不是真实数值。若原样入库，后面算涨跌幅会除以 0、算量比会得到
    恒为 0 的分母。统一折成 None，让「没有」在数据层就可辨认。
    """
    value = parse_field(fields, layout, key)
    return value if value is not None and value > 0 else None


def normalize_trade_time(raw: str) -> str:
    """把 HHMMSS 归一成 HH:MM:SS；已经是冒号格式的原样返回

    `nf_` 前缀返回 `113000`，`gds_`/`hf_` 返回 `11:34:41`。统一后
    `PriceQuote.trade_time` 的消费方（日志、前端、落库）不用再分支。
    """
    text = (raw or "").strip()
    if len(text) == 6 and text.isdigit():
        return f"{text[:2]}:{text[2:4]}:{text[4:]}"
    return text


@dataclass
class PriceQuote:
    """单个品种的源报价

    除 `symbol`/`price` 外全部可选：兜底布局拿不到量，老数据源也可能缺字段。
    `source` 由 `PriceProviderManager` 在成功时回填，便于落库后追溯是哪个源给的数。
    """

    symbol: str
    price: float
    trade_time: str = ""
    trade_date: str = ""
    bid: float | None = None
    ask: float | None = None
    open: float | None = None
    high: float | None = None
    low: float | None = None
    prev_close: float | None = None
    volume: float | None = None
    open_interest: float | None = None
    source: str = ""

    @property
    def has_order_book(self) -> bool:
        """有没有可用的买卖价（用于算点差）"""
        return bool(self.bid and self.ask and self.ask > 0)

    @property
    def spread_bp(self) -> float | None:
        """买卖价差（基点）。>0 说明有流动性成本，异常放大说明流动性变差"""
        bid, ask, price = self.bid, self.ask, self.price
        if bid is None or ask is None or not price:
            return None
        mid = (bid + ask) / 2
        if mid <= 0:
            return None
        return (ask - bid) / mid * 10000


class PriceProvider(ABC):
    """金价数据源抽象基类"""

    @property
    @abstractmethod
    def provider_name(self) -> str: ...

    @property
    @abstractmethod
    def api_url(self) -> str:
        """数据端点（供设置页展示；含 {symbol} 占位符的为按品种请求）"""
        ...

    def supports(self, symbol: str) -> bool:
        """是否支持该品种。不支持时管理器**跳过且不计失败**。

        存在的意义：huilvbiao 是新浪的代理，只有 `gds_`/`hf_` 系列；
        若把 `nf_AU0` 交给它，字段布局对不上会解析出错误的价格而不是失败。
        宁可跳过，也不能把错误数字写进库。
        """
        return True

    @abstractmethod
    def fetch(self, symbol: str) -> PriceQuote | None:
        """获取单品种报价；失败返回 None（不抛异常）"""

    def fetch_many(self, symbols: list[str]) -> dict[str, PriceQuote]:
        """批量取报价，返回 `{symbol: quote}`；缺失的品种不出现在结果里。

        默认实现逐个调用 `fetch`，只为让老数据源不必改就能接批量接口。
        真正能省请求的源要覆盖它 —— 新浪系一次请求可以带多个品种，
        按品种逐个请求在品种数上来之后会变成 N 倍连接开销。
        """
        results: dict[str, PriceQuote] = {}
        for symbol in symbols:
            quote = self.fetch(symbol)
            if quote is not None:
                results[symbol] = quote
        return results
