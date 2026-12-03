"""上期所（SHFE）日行情 —— 持仓量与持仓变化的官方来源。

接口：`/data/tradedata/future/dailydata/kx{YYYYMMDD}.dat`（无 Key，T+1）。
返回约 120KB JSON，`o_curinstrument` 是逐合约明细，`o_curproduct` 是品种汇总。

**两个口径坑**（2026-12-03 实测）：

1. **成交量只能用 `o_curproduct` 的汇总值**。逐合约 `VOLUME` 求和恰好是汇总值的
   2 倍（732,808 vs 366,404），说明合约明细是双边计数。拿它当成交量会凭空翻倍。
2. **持仓量必须逐合约求和**。`o_curproduct` 里没有持仓量字段；合约持仓量是单边，
   求和即为全市场持仓（实测 9 个合约合计 608,228 手，其中主力 2612 合约 164,311 手）。

持仓变化（`OPENINTERESTCHG`）是判断「增仓上涨 vs 减仓上涨」的唯一数据 ——
两者含义相反，而只看价格永远分不出来。
"""

from datetime import date

import requests

from utils.logger import get_logger

logger = get_logger("ShfeProvider")

_URL = (
    "https://www.shfe.com.cn/data/tradedata/future/dailydata/kx{day}.dat"
)
_TIMEOUT = 25
_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
    ),
    "Referer": "https://www.shfe.com.cn/",
}


def fetch_gold_daily(day: date) -> dict | None:
    """取某一交易日的黄金（au）汇总；当日无数据（未收盘/休市）返回 None"""
    url = _URL.format(day=day.strftime("%Y%m%d"))
    try:
        response = requests.get(url, headers=_HEADERS, timeout=_TIMEOUT)
        response.raise_for_status()
        payload = response.json()
    except (requests.RequestException, ValueError) as exc:
        logger.debug(f"上期所 {day} 无数据或请求失败：{exc}")
        return None

    rows = [
        row
        for row in payload.get("o_curinstrument", [])
        if str(row.get("PRODUCTGROUPID", "")).strip() == "au"
    ]
    if not rows:
        logger.warning(f"上期所 {day} 返回中不含黄金合约")
        return None

    # 逐合约求和：持仓量是单边口径，求和即全市场持仓
    oi_total = sum(_num(row.get("OPENINTEREST")) or 0 for row in rows)
    oi_chg = sum(_num(row.get("OPENINTERESTCHG")) or 0 for row in rows)

    # 成交量取品种汇总：逐合约 VOLUME 是双边计数，求和会翻倍
    volume = None
    for product in payload.get("o_curproduct", []):
        if str(product.get("PRODUCTGROUPID", "")).strip() == "au":
            volume = _num(product.get("VOLUME"))
            break
    if volume is None:
        logger.warning(f"上期所 {day} 缺少 au 品种汇总，成交量不可用")

    main = max(rows, key=lambda r: _num(r.get("OPENINTEREST")) or 0)
    report = str(payload.get("report_date") or day.strftime("%Y%m%d"))
    return {
        "day": f"{report[:4]}-{report[4:6]}-{report[6:8]}",
        "oi_total": oi_total or None,
        "oi_change": oi_chg,
        "volume": volume,
        "main_oi": _num(main.get("OPENINTEREST")),
        "main_month": main.get("DELIVERYMONTH"),
        "open": _num(main.get("OPENPRICE")),
        "high": _num(main.get("HIGHESTPRICE")),
        "low": _num(main.get("LOWESTPRICE")),
        "contracts": len(rows),
    }


def _num(value) -> float | None:
    if value in (None, "", "--"):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None
