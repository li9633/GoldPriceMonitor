"""新浪财经数据源 —— huilvbiao 的同源备胎，同时是**富字段**的唯一来源。

接口：`https://hq.sinajs.cn/list=<symbol>`（gds_* 上金所品种、hf_* 国际金、
nf_* 国内期货），字段布局见 `providers.price.base.LAYOUTS`（2026-12-03 实测）。

与 huilvbiao 的差异：
- 必须带 `Referer: https://finance.sina.com.cn`（防盗链）；
- 返回 GBK 编码（价格/时间为 ASCII，不受影响，但需自行设置编码取品种名）；
- 空行（如 `var hq_str_gds_au9999=""`）表示当前无数据 → None；
- 支持 `nf_` 系列（huilvbiao 不支持，见 `supports()`）。

因此不走 `safe_get`（它强制 utf-8 且不带 Referer），直接用 requests。
"""

import requests

from providers.price.base import (
    PriceProvider,
    PriceQuote,
    normalize_trade_time,
    parse_field,
    parse_positive,
    resolve_layout,
)
from utils.logger import get_logger
from utils.time_utils import now

logger = get_logger("SinaProvider")

_API_URL = "https://hq.sinajs.cn/list={symbol}"
_TIMEOUT = 10

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
    ),
    "Referer": "https://finance.sina.com.cn",
}


class SinaPriceProvider(PriceProvider):
    @property
    def provider_name(self) -> str:
        return "sina"

    @property
    def api_url(self) -> str:
        return _API_URL

    def fetch(self, symbol: str) -> PriceQuote | None:
        try:
            response = requests.get(
                _API_URL.format(symbol=symbol), headers=_HEADERS, timeout=_TIMEOUT
            )
            response.raise_for_status()
            response.encoding = "gbk"
            return self._parse(symbol, response.text)
        except requests.RequestException as e:
            logger.error(f"[{now()}] 新浪获取{symbol}价格失败: {e}")
            return None

    @staticmethod
    def _parse(symbol: str, text: str) -> PriceQuote | None:
        for line in text.strip().split("\n"):
            if f"var hq_str_{symbol}=" not in line:
                continue
            parts = line.split('"')
            if len(parts) < 2 or not parts[1]:
                logger.warning(f"[{now()}] 新浪返回 {symbol} 无数据")
                return None

            fields = parts[1].split(",")
            layout = resolve_layout(symbol)
            needed = max(layout.values())
            if len(fields) <= needed:
                logger.warning(
                    f"[{now()}] 新浪解析{symbol}数据字段不足 ({len(fields)})"
                )
                return None

            price = parse_field(fields, layout, "price")
            # 价格是唯一必需字段：0 或缺失都视为无效。
            # 不校验就会把 nf_ 收盘后的 0.000 当成真实价格写进库，
            # 之后的均线、区间位置、盈亏全部被一个 0 污染。
            if price is None or price <= 0:
                logger.warning(
                    f"[{now()}] 新浪返回 {symbol} 价格无效（{fields[layout['price']]!r}）"
                )
                return None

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
        logger.warning(f"[{now()}] 新浪响应中不含 {symbol} 数据行")
        return None
