"""汇率取值与折算 —— 全部走同一个快照。

改造前这里每次调用都会问 `ExchangeRateManager`，而后者把网络请求放在锁里，
三个日频源串行超时最坏 30 秒；三个调用点各自触发，等于同一时刻可能有三个
不同的汇率在算同一个溢价率。

现在：
- **写**：巡检把批量请求里带回的 `fx_susdcny` 写进快照（`absorb_fx_quote`）
- **读**：`get_usd_exchange()` 只读快照，不联网
- **兜底**：快照为空（冷启动）时才问日频源，并标记 `source` 为日频口径
"""

import sqlite3
from datetime import datetime

from mapper.exchange_rate_mapper import ExchangeRateMapper
from providers import get_rate_manager
from providers.fx import SOURCE_SINA_SPOT, FxSnapshot, get_fx_store
from providers.price.base import PriceQuote
from service.system_settings_service import SystemSettingsService
from utils.logger import get_logger
from utils.time_utils import CHINA_TZ

logger = get_logger("CurrencyUtils")

#: 折算专用汇率品种（新浪在岸人民币即期，与金价同一次批量请求）
FX_SYMBOL = "fx_susdcny"

#: 日频兜底源的来源标记（快照里出现它，说明当前不是即期口径）
SOURCE_DAILY_FALLBACK = "daily_fallback"


def _get_ounce_to_gram() -> float:
    settings = SystemSettingsService()
    monitor_config = settings.get_monitor_config()
    return monitor_config.get("ounce_to_gram", 31.1035)


# ==================== 快照写入（唯一入口） ====================


def absorb_fx_quote(quote: PriceQuote | None) -> FxSnapshot | None:
    """把一次行情返回里的汇率写进快照。

    调用方是巡检（每 10 秒）与比价刷新（每 5 分钟）—— 它们本来就批量取了
    `fx_susdcny`，这里只是把结果留下来，不额外发请求。
    """
    if quote is None or not quote.price or quote.price <= 0:
        return None
    return get_fx_store().update(
        rate=quote.price,
        source=SOURCE_SINA_SPOT,
        provider=quote.source or "sina",
        as_of=_parse_trade_moment(quote.trade_date, quote.trade_time),
    )


def _parse_trade_moment(trade_date: str, trade_time: str) -> datetime | None:
    """源给的「日期 + 时间」拼成时点；拼不出来就返回 None（由 age 退化为抓取时点）"""
    if not trade_date:
        return None
    for pattern in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        text = f"{trade_date} {trade_time}".strip()
        try:
            # 源给的是北京时间，补上时区标签才能和 now() 相减
            return datetime.strptime(text, pattern).replace(tzinfo=CHINA_TZ)
        except ValueError:
            continue
    return None


# ==================== 快照读取 ====================


def get_fx_snapshot() -> FxSnapshot | None:
    return get_fx_store().get()


def get_usd_exchange() -> float:
    """美元兑人民币汇率。

    优先读快照（即期、10 秒级、与金价同一时刻）。**即使快照已陈旧也优先用它** ——
    日频兜底源只会更旧，换回去等于用一个更差的数。
    只有在完全没有快照（冷启动/首次部署）时才走数据源链。
    """
    snapshot = get_fx_store().get()
    if snapshot is not None and snapshot.rate > 0:
        if snapshot.stale:
            logger.debug(f"汇率快照偏旧，仍按即期口径使用：{snapshot.describe()}")
        return snapshot.rate

    result = get_rate_manager().get_rate()
    if result is not None and result.rate > 0:
        get_fx_store().update(
            rate=result.rate,
            source=result.source or SOURCE_DAILY_FALLBACK,
            provider=result.provider,
            as_of=result.data_updated_at,
        )
        logger.warning(
            f"汇率快照为空，已用日频源兜底 rate={result.rate} "
            f"provider={result.provider} source={result.source} —— "
            "此期间折算与溢价率均按日频口径，精度有限"
        )
        return result.rate

    db_rate = ExchangeRateMapper().get_latest_rate()
    if db_rate is not None:
        logger.warning("所有汇率数据源不可用，返回数据库最新汇率作为兜底")
        return db_rate

    raise RuntimeError("无法获取美元汇率：快照为空、数据源不可用且数据库无缓存")


def convert_london_gold_to_cny(
    usd_price: float, exchange_rate: float | None = None
) -> float:
    """伦敦金 USD/oz → 人民币元/克。不传汇率时读快照（不联网）"""
    if exchange_rate is None:
        exchange_rate = get_usd_exchange()
    cny_per_gram = (usd_price * exchange_rate) / _get_ounce_to_gram()
    return round(cny_per_gram, 2)


# ==================== 落库（供前端汇率页与图表） ====================


def save_fx_history(snapshot: FxSnapshot | None = None) -> None:
    """把当前快照写进 `exchange_rate_history`。

    由比价刷新（每 5 分钟）调用，与改造前的落库频率一致（约 288 行/天）。
    「读函数顺手写库」太脏，所以刻意放在这里由调度方显式调用。
    """
    snapshot = snapshot or get_fx_store().get()
    if snapshot is None:
        return
    data_ts = int(snapshot.as_of.timestamp()) if snapshot.as_of else 0
    try:
        ExchangeRateMapper().save_rate(
            rate=snapshot.rate,
            source=snapshot.source,
            provider=snapshot.provider,
            data_updated_at=data_ts,
        )
    except sqlite3.Error as e:
        logger.warning(f"汇率写入历史表失败（不影响主流程）：{e}")
