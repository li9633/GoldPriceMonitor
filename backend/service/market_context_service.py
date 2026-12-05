"""跨品种比价 —— 把金价放回它所在的市场里（行情扩展 P2）。

单看金价只能回答「贵不贵」，回答不了「为什么」。金银比说明这是避险还是
复苏，内外溢价说明国内实物需求与汇率预期，期现基差说明资金对未来的定价，
美元指数与 VIX 说明外部环境。这些量**全部来自同一次批量请求**，不新增源。

三条实现原则：

1. **能算就算，算不出就是 None**：任何一环缺数据（外盘休市、某品种没返回）
   只让对应指标为 None 并记进 `missing`，不整体失败 —— 比价是背景信息，
   不该因为它挂了就阻断主链路；
2. **单位先统一再相除**：伦敦金与纽约金是 USD/oz、上金所是 CNY/g，
   金银比可以直接除（同为 USD/oz），内外价差必须先折算成 CNY/g；
3. **派生量只读不写 prices**：这些品种不是监控品种，写进 `prices` 会让
   首页统计与日线聚合凭空膨胀。
"""

from dataclasses import dataclass, field
from datetime import datetime

from mapper.market_mapper import MarketMapper, encode_missing
from mapper.price_mapper import PriceMapper
from models.market import MarketTick
from providers.fx import SOURCE_SINA_SPOT
from service.price_service import PriceService
from utils.currency_utils import (
    FX_SYMBOL,
    convert_london_gold_to_cny,
    get_fx_snapshot,
    save_fx_history,
)
from utils.logger import get_logger
from utils.time_utils import CHINA_TZ, now

logger = get_logger("MarketContextService")

#: 比价采样品种。含监控品种本身（gds_AUTD/hf_XAU）是为了让一次快照内的
#: 所有输入来自**同一时刻** —— 拿 10 秒前的金价和 5 分钟前的银价算比值，
#: 波动大的时候误差足以翻转结论。
CONTEXT_SYMBOLS: tuple[str, ...] = (
    "gds_AUTD",   # 国内现货（主体）
    "hf_XAU",     # 伦敦金
    "hf_XAG",     # 伦敦银 → 金银比
    "hf_GC",      # 纽约金 → 期现基差
    "nf_AU0",     # 沪金主力 → 持仓量/成交量、沪金-T+D 价差
    "gds_AGTD",   # 国内白银延期
    "DINIW",      # 美元指数
    "znb_VIX",    # 恐慌指数
    "hf_CL",      # 原油 → 油金比
    "hf_HG",      # 美铜 → 铜金比
    # 汇率与金价同批取回，内外溢价才是「同一时刻」的比值。
    # 改造前溢价用的是日频参考价（滞后 1–7 小时），误差能吃掉一半信号。
    FX_SYMBOL,
)

#: 比价快照保留天数（288 条/天，一年不到 11 万行）
CONTEXT_RETENTION_DAYS = 365


@dataclass
class MarketContext:
    """一次比价快照 —— 与 `market_context` 表同构"""

    london_usd: float | None = None
    london_cny: float | None = None
    domestic: float | None = None
    silver_usd: float | None = None
    gold_silver_ratio: float | None = None
    premium_cny: float | None = None
    premium_pct: float | None = None
    basis_usd: float | None = None
    dxy: float | None = None
    vix: float | None = None
    oil_gold_ratio: float | None = None
    copper_gold_ratio: float | None = None
    shfe_oi: float | None = None
    shfe_volume: float | None = None
    td_volume: float | None = None
    shfe_td_spread: float | None = None
    #: 本次折算实际使用的汇率与它的来源/时点 —— 溢价率能否复现全靠这几个字段
    fx_rate: float | None = None
    fx_as_of: str | None = None
    fx_source: str | None = None
    fx_age_seconds: float | None = None
    missing: list[str] = field(default_factory=list)

    def as_row(self) -> tuple:
        """落库参数元组（顺序与 `MarketMapper._COLUMNS` 对齐，不含 timestamp）"""
        return (
            self.london_usd,
            self.london_cny,
            self.domestic,
            self.silver_usd,
            self.gold_silver_ratio,
            self.premium_cny,
            self.premium_pct,
            self.basis_usd,
            self.dxy,
            self.vix,
            self.oil_gold_ratio,
            self.copper_gold_ratio,
            self.shfe_oi,
            self.shfe_volume,
            self.td_volume,
            self.shfe_td_spread,
            self.fx_rate,
            self.fx_as_of,
            self.fx_source,
            self.fx_age_seconds,
            encode_missing(self.missing),
        )

    def to_dict(self) -> dict:
        """给 LLM / 前端的形式：去掉 None，保留 missing 以便解释「为什么缺」"""
        data = {
            key: round(value, 4) if isinstance(value, float) else value
            for key, value in self.__dict__.items()
            if value is not None and key != "missing"
        }
        if self.missing:
            data["missing"] = list(self.missing)
        return data

    @property
    def has_any(self) -> bool:
        return bool(self.to_dict().get("gold_silver_ratio") or self.domestic)


def compute_context(prices: dict[str, dict | None]) -> MarketContext:
    """纯函数：报价字典 → 比价快照。不联网、不写库，便于单测与回放。"""
    ctx = MarketContext()

    def price(symbol: str) -> float | None:
        data = prices.get(symbol) or {}
        value = data.get("price")
        return float(value) if value else None

    ctx.london_usd = price("hf_XAU")
    ctx.domestic = price("gds_AUTD")
    ctx.silver_usd = price("hf_XAG")
    ctx.dxy = price("DINIW")
    ctx.vix = price("znb_VIX")

    # ---- 汇率：优先用本批同一次请求带回的即期，溢价率才可能是「同一时刻」的比值 ----
    fx_quote = prices.get(FX_SYMBOL) or {}
    ctx.fx_rate = _as_float(fx_quote.get("price"))
    if ctx.fx_rate:
        ctx.fx_source = SOURCE_SINA_SPOT
        date_text = fx_quote.get("date") or ""
        time_text = fx_quote.get("time") or ""
        ctx.fx_as_of = f"{date_text} {time_text}".strip() or None
        ctx.fx_age_seconds = _age_seconds(ctx.fx_as_of)

    # ---- 伦敦金人民币折算：内外价差的唯一可比口径 ----
    if ctx.london_usd:
        try:
            if ctx.fx_rate:
                # 本批汇率：与金价同一时刻、同一来源
                ctx.london_cny = convert_london_gold_to_cny(ctx.london_usd, ctx.fx_rate)
            else:
                # 兜底：用 PriceService 已折算的值，再退到快照
                converted = (prices.get("hf_XAU") or {}).get("converted_cny_price")
                ctx.london_cny = (
                    float(converted)
                    if converted
                    else convert_london_gold_to_cny(ctx.london_usd, None)
                )
                snapshot = get_fx_snapshot()
                if snapshot is not None:
                    ctx.fx_rate = snapshot.rate
                    ctx.fx_source = snapshot.source
                    ctx.fx_age_seconds = snapshot.age_seconds
                    ctx.fx_as_of = (
                        snapshot.as_of.isoformat(timespec="seconds")
                        if snapshot.as_of
                        else None
                    )
        except RuntimeError as exc:
            logger.warning(f"伦敦金折算失败，内外价差不可用：{exc}")
            ctx.london_cny = None
    else:
        ctx.missing.append("london_usd")

    if ctx.fx_rate is None:
        ctx.missing.append("fx_rate")

    # ---- 金银比：同为 USD/oz，可直接相除 ----
    if ctx.london_usd and ctx.silver_usd and ctx.silver_usd > 0:
        ctx.gold_silver_ratio = round(ctx.london_usd / ctx.silver_usd, 4)
    else:
        ctx.missing.append("gold_silver_ratio")

    # ---- 内外价差：>0 表示内盘溢价（实物需求/汇率预期偏强）----
    if ctx.domestic and ctx.london_cny and ctx.london_cny > 0:
        ctx.premium_cny = round(ctx.domestic - ctx.london_cny, 4)
        ctx.premium_pct = round(ctx.premium_cny / ctx.london_cny * 100, 4)
    else:
        ctx.missing.append("premium_pct")

    # ---- 期现基差：纽约金（期货）− 伦敦金（现货），>0 为期货升水 ----
    gc = price("hf_GC")
    if gc and ctx.london_usd:
        ctx.basis_usd = round(gc - ctx.london_usd, 4)
    else:
        ctx.missing.append("basis_usd")

    # ---- 油金比 / 铜金比：通胀与增长预期的廉价代理 ----
    oil = price("hf_CL")
    if oil and ctx.london_usd:
        ctx.oil_gold_ratio = round(oil / ctx.london_usd * 1000, 4)
    copper = price("hf_HG")
    if copper and ctx.london_usd:
        ctx.copper_gold_ratio = round(copper / ctx.london_usd, 6)

    # ---- 上期所持仓量与成交量：唯一能拿到「持仓」的地方 ----
    au0 = prices.get("nf_AU0") or {}
    ctx.shfe_oi = _as_float(au0.get("open_interest"))
    ctx.shfe_volume = _as_float(au0.get("volume"))
    ctx.td_volume = _as_float((prices.get("gds_AUTD") or {}).get("volume"))
    if ctx.shfe_oi is None:
        ctx.missing.append("shfe_oi")

    # ---- 沪金 − T+D：两个市场的资金分歧 ----
    au0_price = _as_float(au0.get("price"))
    if au0_price and ctx.domestic:
        ctx.shfe_td_spread = round(au0_price - ctx.domestic, 4)

    return ctx


class MarketContextService:
    """采集 → 计算 → 落库。失败不抛异常，只记日志（背景数据不该阻断主链路）。"""

    def __init__(
        self,
        price_service: PriceService | None = None,
        price_mapper: PriceMapper | None = None,
        market_mapper: MarketMapper | None = None,
    ) -> None:
        self.price_service = price_service or PriceService()
        self.price_mapper = price_mapper or PriceMapper()
        self.market_mapper = market_mapper or MarketMapper()

    def refresh(self, at: datetime | None = None) -> MarketContext | None:
        moment = at or now()
        prices = self.price_service.fetch_all_gold_prices(list(CONTEXT_SYMBOLS))

        # 快照先落库：即使后面算比价出错，原始量也已经留下，
        # 事后可以用同一份 tick 重算，不必再依赖当时的网络。
        ticks = [
            MarketTick.from_mapping(symbol, data)
            for symbol, data in prices.items()
            if data and data.get("price")
        ]
        try:
            self.price_mapper.save_ticks(ticks)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"比价品种快照落库失败：{exc}")

        # 汇率历史落库（前端汇率页与图表读它），频率 5 分钟，与改造前一致
        save_fx_history()

        ctx = compute_context(prices)
        if not ctx.has_any:
            logger.warning(
                f"比价快照为空（{len(CONTEXT_SYMBOLS)} 个品种全部无数据），跳过落库"
            )
            return None

        try:
            self.market_mapper.save_context(int(moment.timestamp()), ctx.as_row())
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"比价快照落库失败：{exc}")
            return None

        if ctx.missing:
            logger.info(f"比价快照缺项：{','.join(ctx.missing)}")
        return ctx

    def prune(self, keep_days: int = CONTEXT_RETENTION_DAYS) -> int:
        return self.market_mapper.prune_context(keep_days)


def _age_seconds(text: str | None) -> float | None:
    """「YYYY-MM-DD HH:MM:SS」→ 距今秒数；解析不了就返回 None（不猜）"""
    if not text:
        return None
    for pattern in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            moment = datetime.strptime(text, pattern).replace(tzinfo=CHINA_TZ)
            return max((now() - moment).total_seconds(), 0.0)
        except ValueError:
            continue
    return None


def _as_float(value) -> float | None:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None
