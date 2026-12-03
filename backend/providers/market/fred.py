"""FRED 宏观序列 —— 实际利率与通胀预期，无 Key 直取 CSV。

端点：`https://fred.stlouisfed.org/graph/fredgraph.csv?id=<series>&cosd=<start>`
返回 `observation_date,value`，**空值是常态**（周末、节假日、该序列未更新）。

两个必须处理的点：

1. **不要伪装成 Chrome 的 UA**。实测（2026-12-03）：同一个 URL，Chrome UA 连续
   4 次 40 秒超时，requests 默认 UA 0.6 秒返回。这是本次最容易踩、也最难查的坑 ——
   线上表现是「偶发超时」，而不是明确的 403。
2. **`cosd` 必填**。全量 CSV 从 2003 年起，生成慢且极易超时；近 30 天足够。

实际利率（DFII10）是黄金定价的第一性变量：黄金不生息，实际利率就是持有它的
机会成本。名义利率 − 通胀预期 ≈ 实际利率，三者互为校验。
"""

from datetime import timedelta

import requests

from utils.logger import get_logger
from utils.time_utils import now

logger = get_logger("FredProvider")

_BASE = "https://fred.stlouisfed.org/graph/fredgraph.csv"
_TIMEOUT = 25

#: 只保留三个互不冗余的序列。
#: DGS10（名义）与 DFII10/T10YIE 线性相关，喂给 LLM 会放大同一个观点，
#: 所以它只作为「实际利率自洽性」的校验项入库，不单独进上下文。
SERIES = {
    "DFII10": "10年期TIPS实际利率",
    "T10YIE": "10年期通胀预期",
    "DGS10": "10年期美债名义利率",
}


def fetch_series(series_id: str, days: int = 30) -> list[tuple[str, float]]:
    """取近 N 天的观测值，按日期升序；空值行直接跳过（不是 0）"""
    start = (now().date() - timedelta(days=days)).isoformat()
    try:
        # 刻意不传 headers：见模块文档第 1 条
        response = requests.get(
            _BASE, params={"id": series_id, "cosd": start}, timeout=_TIMEOUT
        )
        response.raise_for_status()
    except requests.RequestException as exc:
        logger.warning(f"FRED {series_id} 获取失败：{exc}")
        return []

    rows: list[tuple[str, float]] = []
    for line in response.text.strip().split("\n")[1:]:
        day, _, raw = line.partition(",")
        raw = raw.strip()
        if not raw or raw == ".":
            continue
        try:
            rows.append((day.strip(), float(raw)))
        except ValueError:
            continue
    return rows


def fetch_all(days: int = 30) -> dict[str, list[tuple[str, float]]]:
    """一次取全部序列；单个失败不影响其余"""
    return {series: fetch_series(series, days) for series in SERIES}
