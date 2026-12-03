"""宏观层 —— 把金价放回利率与资金的世界里（行情扩展 P3）。

四个源，频率与滞后完全不同，所以**各存各的序列**而不是挤在一张宽表里：

| 源 | 频率 | 滞后 | 关键指标 |
|---|---|---|---|
| 上期所 kx 日行情 | 每交易日 | T+1（收盘后） | 全市场持仓、持仓变化、成交量 |
| FRED | 每交易日 | T+1 | 实际利率、通胀预期、名义利率 |
| CFTC COT | 每周五 | 3 天（截至周二） | 非商业净多（拥挤度） |
| ETF（新浪） | 每交易日 | 当日 | IAU 隐含吨数、518880 成交额 |

三条实现原则：

1. **抓取幂等、按需跳过**：每次刷新先看库里最新一天，已经是最新就直接跳过。
   这样进程重启、定时器抖动、手动补抓都不会重复请求；
2. **滞后必须如实标注**：COT 是周度、FRED 是 T+1，把它们和 10 秒的价格混在
   一起喂给 LLM，模型会以为「净多 15.7 万手」是今天的数。`snapshot()` 里每个
   序列都带 `day` 与 `stale`，让上层能说清「这个数有多旧」；
3. **失败不抛异常**：宏观是背景，任何一环挂了都不该影响主巡检。
"""

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from mapper.market_mapper import MarketMapper
from mapper.price_mapper import PriceMapper
from providers.market import cot, etf, fred, shfe
from utils.logger import get_logger
from utils.market_session import is_trading_day
from utils.time_utils import now

logger = get_logger("MacroService")

#: 序列 → (中文名, 单位, 最大容忍陈旧天数)
#:
#: 容忍天数按「源本身的发布节奏」定，不是拍脑袋：上期所/FRED 是 T+1，
#: 遇长假会连停数天，给 4 天；COT 周度给 10 天；ETF 当日给 3 天。
SERIES_META: dict[str, tuple[str, str, int]] = {
    "shfe.au_oi_total": ("沪金全市场持仓", "手", 4),
    "shfe.au_oi_change": ("沪金持仓变化", "手", 4),
    "shfe.au_volume": ("沪金成交量", "手", 4),
    "shfe.au_main_oi": ("沪金主力合约持仓", "手", 4),
    "fred.DFII10": ("10年期TIPS实际利率", "%", 4),
    "fred.T10YIE": ("10年期通胀预期", "%", 4),
    "fred.DGS10": ("10年期美债名义利率", "%", 4),
    "cot.gold_nc_net": ("CFTC黄金非商业净多", "手", 10),
    "cot.gold_open_interest": ("CFTC黄金总持仓", "手", 10),
    "etf.iau_tonnes": ("IAU隐含持仓", "吨", 3),
    "etf.iau_aum_usd": ("IAU总市值", "美元", 3),
    "etf.cn518880_turnover": ("518880成交额", "元", 3),
}

#: 上期所当日文件大约在收盘（15:30）后十几分钟才发布。
#: 在此之前抓当天只会拿到 404，于是直接以「昨天」为目标，省一次必然失败的请求。
_SHFE_PUBLISH_HOUR = 15
_SHFE_PUBLISH_MINUTE = 35


@dataclass
class RefreshResult:
    """一次刷新的结果摘要 —— 供日志与 /api 展示「为什么没更新」"""

    shfe: str = ""
    fred: str = ""
    cot: str = ""
    etf: str = ""

    def to_dict(self) -> dict:
        return {
            "shfe": self.shfe,
            "fred": self.fred,
            "cot": self.cot,
            "etf": self.etf,
        }


class MacroService:
    def __init__(
        self,
        market_mapper: MarketMapper | None = None,
        price_mapper: PriceMapper | None = None,
    ) -> None:
        self.market_mapper = market_mapper or MarketMapper()
        self.price_mapper = price_mapper or PriceMapper()

    # ==================== 刷新 ====================

    def refresh(self, at: datetime | None = None, force: bool = False) -> RefreshResult:
        moment = at or now()
        result = RefreshResult()
        result.shfe = self._refresh_shfe(moment, force)
        result.fred = self._refresh_fred(moment, force)
        result.cot = self._refresh_cot(moment, force)
        result.etf = self._refresh_etf(moment, force)
        logger.info(
            f"宏观刷新 shfe={result.shfe} fred={result.fred} "
            f"cot={result.cot} etf={result.etf}"
        )
        return result

    def _refresh_shfe(self, at: datetime, force: bool) -> str:
        target = at.date()
        if (at.hour, at.minute) < (_SHFE_PUBLISH_HOUR, _SHFE_PUBLISH_MINUTE):
            target -= timedelta(days=1)
        if not is_trading_day(target):
            return "跳过:非交易日"

        latest = self.market_mapper.latest_day("shfe.au_oi_total")
        if latest and latest >= target.isoformat() and not force:
            return "跳过:已最新"

        # 逐日回溯：进程停机数天后重启，能一次把缺的交易日补齐
        for back in range(0, 8):
            day = target - timedelta(days=back)
            if not is_trading_day(day):
                continue
            data = shfe.fetch_gold_daily(day)
            if data is None:
                continue
            rows = [
                (key, data["day"], value, data["day"], None)
                for key, value in (
                    ("shfe.au_oi_total", data["oi_total"]),
                    ("shfe.au_oi_change", data["oi_change"]),
                    ("shfe.au_volume", data["volume"]),
                    ("shfe.au_main_oi", data["main_oi"]),
                )
                if value is not None
            ]
            self.market_mapper.upsert_daily(rows)
            return f"写入{data['day']}:{len(rows)}项"
        return "失败:无可用交易日"

    def _refresh_fred(self, at: datetime, force: bool) -> str:
        # FRED 是 T+1：今天不可能有今天的值，别为它每小时白跑一趟
        floor = (at.date() - timedelta(days=1)).isoformat()
        written = 0
        skipped = 0
        for series in fred.SERIES:
            key = f"fred.{series}"
            latest = self.market_mapper.latest_day(key)
            if latest and latest >= floor and not force:
                skipped += 1
                continue
            points = fred.fetch_series(series)
            if not points:
                continue
            self.market_mapper.upsert_daily(
                [(key, day, value, day, None) for day, value in points]
            )
            written += 1
        if written == 0 and skipped:
            return "跳过:已最新"
        return f"写入{written}条序列" if written else "失败:全部无数据"

    def _refresh_cot(self, at: datetime, force: bool) -> str:
        latest = self.market_mapper.latest_day("cot.gold_nc_net")
        if latest:
            try:
                age = (at.date() - date.fromisoformat(latest)).days
            except ValueError:
                age = 999
            # 周度数据：8 天内都算「还没到下一次发布」
            if age <= 8 and not force:
                return "跳过:未到发布"
        data = cot.fetch_gold()
        if data is None:
            return "失败:无数据"
        day = data["report_day"]
        rows = [
            (key, day, value, day, None)
            for key, value in (
                ("cot.gold_nc_net", data["nc_net"]),
                ("cot.gold_open_interest", data["open_interest"]),
                ("cot.gold_nc_long", data["nc_long"]),
                ("cot.gold_nc_short", data["nc_short"]),
            )
        ]
        self.market_mapper.upsert_daily(rows)
        return f"写入{day}:净多{data['nc_net']}"

    def _refresh_etf(self, at: datetime, force: bool) -> str:
        today = at.date().isoformat()
        latest = self.market_mapper.latest_day("etf.iau_aum_usd")
        if latest and latest >= today and not force:
            return "跳过:已最新"

        # 金价取自本地快照：不为了折算吨数再去打一次行情接口
        tick = self.price_mapper.get_latest_tick("hf_XAU") or {}
        data = etf.fetch_etf(tick.get("price"))
        if data is None:
            return "失败:无数据"
        rows = [
            (f"etf.{key}", today, value, today, None)
            for key, value in data.items()
            if value is not None
        ]
        self.market_mapper.upsert_daily(rows)
        return f"写入{len(rows)}项"

    # ==================== 快照 ====================

    def snapshot(self, at: datetime | None = None) -> dict:
        """最新值 + 陈旧标记 + 自洽性检查，供 P5 的 LLM 上下文使用"""
        moment = at or now()
        today = moment.date()
        series: dict[str, dict] = {}
        stale: list[str] = []

        for key, (label, unit, max_age) in SERIES_META.items():
            latest = self.market_mapper.latest_daily(key)
            if latest is None:
                continue
            try:
                age = (today - date.fromisoformat(latest["day"])).days
            except ValueError:
                age = None
            is_stale = age is not None and age > max_age
            series[key] = {
                "label": label,
                "unit": unit,
                "value": latest["value"],
                "day": latest["day"],
                "age_days": age,
                "stale": is_stale,
            }
            if is_stale:
                stale.append(key)

        return {
            "series": series,
            "stale": stale,
            "checks": self._consistency(series),
        }

    @staticmethod
    def _consistency(series: dict) -> dict:
        """实际利率自洽性：名义利率 − 通胀预期 应接近 TIPS 实际利率。

        三者来自同一个源的不同序列，理论上恒等。差距超过 0.3 个百分点，
        多半是某条序列滞后或口径变了 —— 这种偏差不报错，但会让「实际利率
        走低 → 利多黄金」这类推理建立在错误数字上。
        """
        nominal = (series.get("fred.DGS10") or {}).get("value")
        breakeven = (series.get("fred.T10YIE") or {}).get("value")
        real = (series.get("fred.DFII10") or {}).get("value")
        if nominal is None or breakeven is None or real is None:
            return {}
        implied = round(nominal - breakeven, 4)
        gap = round(implied - real, 4)
        return {
            "implied_real_rate": implied,
            "real_rate_gap": gap,
            "consistent": abs(gap) <= 0.3,
        }
