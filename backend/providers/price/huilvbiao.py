"""huilvbiao 数据源 —— 现有主源，解析逻辑自 `PriceService` 原样迁入。

`GOLD_PRICE_API_URL` 返回新浪格式的文本（每行 `var hq_str_<symbol>="..."`），
字段位置见 `providers.price.base.LAYOUTS`。与迁移前相比只多做了一件事：
把响应里本来就有、但一直被丢掉的字段（买卖价、今开高低、昨收、成交量）也取出来。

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
    symbol_prefix,
)
from utils.http_utils import safe_get
from utils.logger import get_logger
from utils.time_utils import now

logger = get_logger("HuilvbiaoProvider")

#: 该代理只覆盖上金所与伦敦金两个系列；`nf_` 国内期货不在其数据范围内。
_SUPPORTED_PREFIXES = frozenset({"gds", "hf"})


class HuilvbiaoPriceProvider(PriceProvider):
    @property
    def provider_name(self) -> str:
        return "huilvbiao"

    @property
    def api_url(self) -> str:
        return GOLD_PRICE_API_URL

    def supports(self, symbol: str) -> bool:
        prefix = symbol_prefix(symbol)
        return prefix is None or prefix in _SUPPORTED_PREFIXES

    def fetch(self, symbol: str) -> PriceQuote | None:
        try:
            timestamp = int(time.time() * 1000)
            url = f"{GOLD_PRICE_API_URL}?t={timestamp}"
            response = safe_get(url, timeout=10)
            if response is None:
                return None

            data_lines = response.text.strip().split("\n")
            for line in data_lines:
                if f"var hq_str_{symbol}=" not in line:
                    continue
                parts = line.split('"')
                if len(parts) < 2:
                    logger.warning(f"[{now()}] 解析{symbol}数据格式错误")
                    continue

                fields = parts[1].split(",")
                layout = resolve_layout(symbol)
                if len(fields) <= max(layout.values()):
                    logger.warning(
                        f"[{now()}] 解析{symbol}数据字段不足 ({len(fields)})"
                    )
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

        except Exception as e:  # noqa: BLE001
            logger.error(f"[{now()}] 获取{symbol}价格网络请求失败: {e}")

        return None
