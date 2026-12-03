"""CFTC 持仓报告（COT）—— 机构多空与拥挤度，周度。

端点：`https://www.cftc.gov/dea/newcot/deafut.txt`（约 430KB 纯文本，无 Key）
频率：每周五发布，数据截至**当周二**（滞后 3 天）。

格式是「定宽 + 逗号」的混合体，不能靠猜。黄金行的字段位序经算术校验确认
（2026-12-03 实测，报告日 2026-11-24）：

    [7]  总持仓 OI          373,563
    [8]  非商业多头         202,707
    [9]  非商业空头          45,358
    [10] 非商业价差          62,902
    [11] 商业多头            64,935
    [12] 商业空头           245,735
    [13] 总多头             330,544  ← 8 + 10 + 11
    [14] 总空头             353,995  ← 9 + 10 + 12

校验式成立才认为解析正确：位序错一格不会报错，只会给出一个「看起来合理」的
净持仓。**周度数据只能做背景，不能做触发** —— 否则会出现「周二的数据在周四
触发一条买入」。
"""

import requests

from utils.logger import get_logger

logger = get_logger("CotProvider")

_URL = "https://www.cftc.gov/dea/newcot/deafut.txt"
_TIMEOUT = 45
_MARKER = '"GOLD - COMMODITY EXCHANGE INC."'

_IDX = {
    "open_interest": 7,
    "nc_long": 8,
    "nc_short": 9,
    "nc_spread": 10,
    "comm_long": 11,
    "comm_short": 12,
    "total_long": 13,
    "total_short": 14,
}


def fetch_gold() -> dict | None:
    """取黄金的持仓结构；下载失败或解析校验不通过返回 None"""
    try:
        response = requests.get(
            _URL,
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=_TIMEOUT,
        )
        response.raise_for_status()
    except requests.RequestException as exc:
        logger.warning(f"CFTC 持仓报告下载失败：{exc}")
        return None

    line = next(
        (row for row in response.text.split("\n") if row.startswith(_MARKER)), None
    )
    if line is None:
        logger.warning("CFTC 报告中未找到黄金行")
        return None

    cells = [cell.strip() for cell in line.split(",")]
    if len(cells) <= _IDX["total_short"]:
        logger.warning(f"CFTC 黄金行字段不足（{len(cells)}）")
        return None

    raw = {key: _int(cells[index]) for key, index in _IDX.items()}
    if any(value is None for value in raw.values()):
        logger.warning("CFTC 黄金行存在无法解析的数值")
        return None
    # 收窄类型：上面的判空保证这里全是 int
    values: dict[str, int] = {k: int(v) for k, v in raw.items() if v is not None}

    # 算术自检：多头合计 = 非商业 + 价差 + 商业。不成立说明位序假设已过期。
    expected_long = (
        values["nc_long"] + values["nc_spread"] + values["comm_long"]
    )
    expected_short = (
        values["nc_short"] + values["nc_spread"] + values["comm_short"]
    )
    if expected_long != values["total_long"] or expected_short != values["total_short"]:
        logger.warning(
            "CFTC 字段位序校验失败，已丢弃本次结果："
            f"多头 {expected_long} vs {values['total_long']}，"
            f"空头 {expected_short} vs {values['total_short']}"
        )
        return None

    report_day = cells[2]  # 已是 YYYY-MM-DD
    return {
        "report_day": report_day,
        "open_interest": values["open_interest"],
        "nc_long": values["nc_long"],
        "nc_short": values["nc_short"],
        "nc_net": values["nc_long"] - values["nc_short"],
        "comm_long": values["comm_long"],
        "comm_short": values["comm_short"],
    }


def _int(raw: str) -> int | None:
    try:
        return int(raw.replace(",", ""))
    except (TypeError, ValueError):
        return None
