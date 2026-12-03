"""黄金 ETF 规模与隐含持仓吨数。

**为什么是「隐含吨数」而不是官网持仓**：SPDR 官网的持仓 CSV 会 302 到
`api.spdrgoldshares.com`，返回的却是 PDF；`gold.org` 只给 HTML，第三方接口
（jijinhao）返回空。要拿到干净的「吨数」字段只能写爬虫，性价比最低。

替代口径是**数学恒等式**，不是估算：

    ETF 持仓吨数 = 基金总市值(USD) ÷ 金价(USD/oz) ÷ 32150.7

32150.7 是 1 吨黄金折合的盎司数（1,000,000g ÷ 31.1035g/oz）。忽略现金与费用，
误差在千分之几，用来观察**趋势与变化**完全够用。

实测（2026-12-03）：IAU 市值 540.84 亿美元 ÷ 3671.88 ÷ 32150.7 ≈ **458 吨**，
与 iShares 公开的持仓量级一致，故取 IAU 而非 GLD（新浪 GLD 的市值字段恒为 0）。

国内用 `sh518880`（华安黄金 ETF）的成交额 —— 新浪直接给，比东财接口稳
（东财走 http 时被本机代理拦截，实测失败）。
"""

import requests

from utils.logger import get_logger

logger = get_logger("EtfProvider")

_SINA_URL = "https://hq.sinajs.cn/list={symbols}"
_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
    ),
    "Referer": "https://finance.sina.com.cn",
}
_TIMEOUT = 15

#: 1 吨黄金 = 1,000,000g ÷ 31.1035g/oz
OUNCES_PER_TONNE = 32150.7

#: `gb_iau` 的字段位序（38 字段，2026-12-03 实测）
_IAU_PRICE = 1
_IAU_VOLUME = 10
_IAU_MARKET_CAP = 12

#: `sh518880` 的字段位序（34 字段，2026-12-03 实测）
_CN_PRICE = 3
_CN_VOLUME = 8
_CN_TURNOVER = 9


def fetch_etf(london_usd: float | None) -> dict | None:
    """取美国 IAU 与国内 518880 的规模/成交；`london_usd` 用于折算吨数"""
    try:
        response = requests.get(
            _SINA_URL.format(symbols="gb_iau,sh518880"),
            headers=_HEADERS,
            timeout=_TIMEOUT,
        )
        response.raise_for_status()
        response.encoding = "gbk"
    except requests.RequestException as exc:
        logger.warning(f"ETF 行情获取失败：{exc}")
        return None

    rows = _parse_lines(response.text)
    result: dict = {}

    iau = rows.get("gb_iau") or []
    if len(iau) > _IAU_MARKET_CAP:
        aum = _num(iau[_IAU_MARKET_CAP])
        price = _num(iau[_IAU_PRICE])
        volume = _num(iau[_IAU_VOLUME])
        result["iau_aum_usd"] = aum
        result["iau_price"] = price
        result["iau_volume"] = volume
        # 市值或金价缺失时宁可不算，也不要用旧金价凑一个吨数
        if aum and london_usd and london_usd > 0:
            result["iau_tonnes"] = round(aum / london_usd / OUNCES_PER_TONNE, 2)

    cn = rows.get("sh518880") or []
    if len(cn) > _CN_TURNOVER:
        result["cn518880_price"] = _num(cn[_CN_PRICE])
        result["cn518880_volume"] = _num(cn[_CN_VOLUME])
        result["cn518880_turnover"] = _num(cn[_CN_TURNOVER])

    return result or None


def _parse_lines(text: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for line in text.strip().split("\n"):
        if "=" not in line:
            continue
        symbol = line.split("=")[0].split("_str_")[-1].strip()
        body = line.split('"')
        if len(body) > 1 and body[1]:
            out[symbol] = body[1].split(",")
    return out


def _num(raw: str) -> float | None:
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None
