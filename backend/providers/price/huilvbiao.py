"""huilvbiao 数据源 —— 现有主源，解析逻辑自 `PriceService` 原样迁入。

`GOLD_PRICE_API_URL` 返回新浪格式的文本（每行 `var hq_str_<symbol>="..."`），
字段位置见 `providers.price.base.LAYOUTS`。与迁移前相比只多做了一件事：
把响应里本来就有、但一直被丢掉的字段（买卖价、今开高低、昨收、成交量）也取出来。

**该端点返回的是固定三个品种**（实测 2026-12-03：`gds_AUTD`、`hf_XAU`、`hf_GC`），
不接受品种参数 —— 所以 `fetch_many` 只需请求一次，再按需从中挑；
不在这三个里的品种返回空，由管理器交给新浪。

它只有 `gds_`/`hf_` 系列；`nf_` 系列请走新浪（见 `supports()`）。
"""

import time

from config import GOLD_PRICE_API_URL
from providers.price.base import (
    PriceProvider,
    PriceQuote,
    normalize_trade_time,
    parse_field,
    parse_positive,
    resolve_layout,
)
from utils.http_utils import safe_get
from utils.logger import get_logger
from utils.time_utils import now

logger = get_logger("HuilvbiaoProvider")

#: 该端点**固定返回这三个品种**（2026-12-03 实测），不按品种参数变化。
#:
#: 不能按前缀声明「支持 gds_/hf_」：它虽然同属新浪格式，但并不真的带
#: `gds_AGTD`、`hf_XAG` 这些品种。按前缀声明会让比价采集里 6 个品种全部
#: 「失败」，把失败计数刷到阈值，于是整条链路被切到备源 —— 一次比价采集
#: 就把主源降级，属于典型的「用错能力声明换来的隐性故障」。
_SERVED_SYMBOLS = frozenset({"gds_AUTD", "hf_XAU", "hf_GC"})


class HuilvbiaoPriceProvider(PriceProvider):
    @property
    def provider_name(self) -> str:
        return "huilvbiao"

    @property
    def api_url(self) -> str:
        return GOLD_PRICE_API_URL

    def supports(self, symbol: str) -> bool:
        return symbol in _SERVED_SYMBOLS

    def fetch(self, symbol: str) -> PriceQuote | None:
        return self.fetch_many([symbol]).get(symbol)

    def fetch_many(self, symbols: list[str]) -> dict[str, PriceQuote]:
        """一次请求拿全部可用品种（端点是固定三品种的快照，无品种参数）"""
        wanted = list(dict.fromkeys(symbols))
        if not wanted:
            return {}
        text = self._request_text()
        if text is None:
            return {}

        results: dict[str, PriceQuote] = {}
        for symbol in wanted:
            quote = self._parse(symbol, text)
            if quote is not None:
                results[symbol] = quote
        return results

    @staticmethod
    def _request_text() -> str | None:
        try:
            timestamp = int(time.time() * 1000)
            response = safe_get(f"{GOLD_PRICE_API_URL}?t={timestamp}", timeout=10)
            if response is None:
                return None
            return response.text
        except Exception as e:  # noqa: BLE001
            logger.error(f"[{now()}] huilvbiao 请求失败: {e}")
            return None

    @staticmethod
    def _parse(symbol: str, text: str) -> PriceQuote | None:
        for line in text.strip().split("\n"):
            if f"var hq_str_{symbol}=" not in line:
                continue
            parts = line.split('"')
            if len(parts) < 2:
                logger.warning(f"[{now()}] 解析{symbol}数据格式错误")
                continue

            fields = parts[1].split(",")
            layout = resolve_layout(symbol)
            if len(fields) <= max(layout.values()):
                logger.warning(f"[{now()}] 解析{symbol}数据字段不足 ({len(fields)})")
                continue

            price = parse_field(fields, layout, "price")
            # 与新浪同一口径：价格为 0/缺失即视为无数据，绝不入库。
            if price is None or price <= 0:
                logger.warning(f"[{now()}] {symbol} 价格无效，跳过该行")
                continue

            time_index = layout.get("time")
            date_index = layout.get("date")
            return PriceQuote(
                symbol=symbol,
                price=price,
                trade_time=normalize_trade_time(
                    fields[time_index] if time_index is not None else ""
                ),
                trade_date=fields[date_index] if date_index is not None else "",
                bid=parse_positive(fields, layout, "bid"),
                ask=parse_positive(fields, layout, "ask"),
                open=parse_positive(fields, layout, "open"),
                high=parse_positive(fields, layout, "high"),
                low=parse_positive(fields, layout, "low"),
                prev_close=parse_positive(fields, layout, "prev_close"),
                volume=parse_positive(fields, layout, "volume"),
                open_interest=parse_positive(fields, layout, "open_interest"),
            )
        return None
