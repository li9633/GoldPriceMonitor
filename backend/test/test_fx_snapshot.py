"""汇率统一改造测试 —— 快照、口径、落库。

要守住的三件事：

1. **折算不再联网**：热路径读快照，快照为空才走日频兜底；
2. **同一时刻**：一次批量里的金价与汇率同批写入，溢价率不会拿两个时点的数相除；
3. **可追溯**：溢价快照里记下用了哪个汇率、来自哪里、多旧。

运行：
    cd backend && uv run python -m pytest test/test_fx_snapshot.py -q
"""

import sqlite3
from datetime import timedelta

import pytest

from mapper.market_mapper import MarketMapper
from models.market import MarketTick
from providers.fx import (
    DEFAULT_STALE_SECONDS,
    SOURCE_SINA_SPOT,
    FxSnapshot,
    get_fx_store,
)
from providers.price import PriceProviderManager, PriceQuote
from service.market_context_service import compute_context
from service.price_service import PriceService
from utils.currency_utils import (
    FX_SYMBOL,
    absorb_fx_quote,
    convert_london_gold_to_cny,
    get_usd_exchange,
)
from utils.time_utils import now

OZ = 31.1035


# ==================== 快照本身 ====================


def test_store_update_and_get() -> None:
    store = get_fx_store()
    assert store.get() is None
    snapshot = store.update(6.6702, source=SOURCE_SINA_SPOT, provider="sina")
    assert snapshot is not None
    assert store.get().rate == pytest.approx(6.6702)
    assert snapshot.source == SOURCE_SINA_SPOT


def test_store_rejects_non_positive_rate() -> None:
    """无效值不能覆盖掉上一份好数据"""
    store = get_fx_store()
    store.update(6.67, source=SOURCE_SINA_SPOT)
    assert store.update(0, source=SOURCE_SINA_SPOT) is None
    assert store.update(-1, source=SOURCE_SINA_SPOT) is None
    assert store.get().rate == pytest.approx(6.67)


def test_snapshot_staleness_by_source() -> None:
    """即期源 2 分钟没更新就算陈旧；日频兜底源给 26 小时"""
    fresh = FxSnapshot(rate=6.67, source=SOURCE_SINA_SPOT, fetched_at=now())
    assert fresh.stale is False

    old_spot = FxSnapshot(
        rate=6.67, source=SOURCE_SINA_SPOT, fetched_at=now() - timedelta(minutes=5)
    )
    assert old_spot.stale is True

    old_daily = FxSnapshot(
        rate=6.67, source="daily", fetched_at=now() - timedelta(hours=7)
    )
    assert old_daily.stale is False, "日频数据 7 小时是正常状态，不该判陈旧"
    assert DEFAULT_STALE_SECONDS == 26 * 3600


def test_snapshot_age_prefers_source_moment() -> None:
    """源给了数据时点就用它 —— 抓取时间新不代表数据新"""
    snapshot = FxSnapshot(
        rate=6.67,
        source=SOURCE_SINA_SPOT,
        as_of=now() - timedelta(minutes=3),
        fetched_at=now(),
    )
    assert snapshot.age_seconds >= 180


# ==================== 取值口径 ====================


def test_get_usd_exchange_prefers_snapshot(monkeypatch) -> None:
    """有快照就不该去碰数据源链（那会串行超时 30 秒）"""
    import utils.currency_utils as currency

    def boom():
        raise AssertionError("不应调用日频源")

    monkeypatch.setattr(currency, "get_rate_manager", lambda: type("M", (), {"get_rate": boom})())
    get_fx_store().update(6.6702, source=SOURCE_SINA_SPOT)
    assert get_usd_exchange() == pytest.approx(6.6702)


def test_get_usd_exchange_uses_stale_snapshot_over_daily(monkeypatch) -> None:
    """快照陈旧也优先用它：日频兜底只会更旧"""
    import utils.currency_utils as currency

    def boom():
        raise AssertionError("不应调用日频源")

    monkeypatch.setattr(currency, "get_rate_manager", lambda: type("M", (), {"get_rate": boom})())
    get_fx_store().update(
        6.6702, source=SOURCE_SINA_SPOT, fetched_at=now() - timedelta(hours=2)
    )
    assert get_usd_exchange() == pytest.approx(6.6702)


def test_convert_uses_snapshot_when_rate_omitted(monkeypatch) -> None:
    monkeypatch.setattr("utils.currency_utils._get_ounce_to_gram", lambda: OZ)
    get_fx_store().update(7.0, source=SOURCE_SINA_SPOT)
    assert convert_london_gold_to_cny(311.035) == 70.0


def test_absorb_fx_quote_parses_source_moment() -> None:
    quote = PriceQuote(
        symbol=FX_SYMBOL,
        price=6.6702,
        trade_time="15:14:01",
        trade_date="2026-12-05",
        source="sina",
    )
    snapshot = absorb_fx_quote(quote)
    assert snapshot is not None
    assert snapshot.rate == pytest.approx(6.6702)
    assert snapshot.as_of is not None and snapshot.as_of.hour == 15


def test_absorb_fx_quote_ignores_missing() -> None:
    assert absorb_fx_quote(None) is None
    assert absorb_fx_quote(PriceQuote(symbol=FX_SYMBOL, price=0)) is None


# ==================== 与批量取价的联动 ====================


class _StubManager:
    """按品种返回固定报价，模拟一次批量请求的结果"""

    def __init__(self, quotes: dict[str, PriceQuote]):
        self._quotes = quotes

    def fetch_many(self, symbols):
        return {s: self._quotes[s] for s in symbols if s in self._quotes}


def test_batch_with_fx_updates_snapshot_before_conversion(monkeypatch) -> None:
    """同一批里先吸收汇率再折算 —— 分子分母同一时刻"""
    monkeypatch.setattr("utils.currency_utils._get_ounce_to_gram", lambda: OZ)
    manager = _StubManager(
        {
            "hf_XAU": PriceQuote("hf_XAU", 3671.88, source="sina"),
            FX_SYMBOL: PriceQuote(
                FX_SYMBOL, 6.6702, trade_time="15:14:01", trade_date="2026-12-05"
            ),
        }
    )
    service = PriceService(provider_manager=manager)
    data = service.fetch_all_gold_prices(["hf_XAU", FX_SYMBOL])

    assert get_fx_store().get().rate == pytest.approx(6.6702)
    assert data["hf_XAU"]["converted_cny_price"] == pytest.approx(
        round(3671.88 * 6.6702 / OZ, 2)
    )


def test_batch_without_fx_uses_existing_snapshot() -> None:
    """建议层单独取 hf_XAU 时不该再触发一次汇率请求"""
    get_fx_store().update(6.6702, source=SOURCE_SINA_SPOT)
    manager = _StubManager({"hf_XAU": PriceQuote("hf_XAU", 3671.88)})
    service = PriceService(provider_manager=manager)
    data = service.fetch_all_gold_prices(["hf_XAU"])
    assert data["hf_XAU"]["converted_cny_price"] == pytest.approx(
        round(3671.88 * 6.6702 / OZ, 2)
    )


# ==================== 比价快照记录汇率 ====================


def test_context_records_fx_provenance() -> None:
    prices = {
        "hf_XAU": {"price": 3671.88},
        "gds_AUTD": {"price": 787.0},
        FX_SYMBOL: {"price": 6.6702, "time": "15:14:01", "date": "2026-12-05"},
    }
    ctx = compute_context(prices)
    assert ctx.fx_rate == pytest.approx(6.6702)
    assert ctx.fx_source == "sina_spot"
    assert ctx.fx_as_of == "2026-12-05 15:14:01"
    assert ctx.fx_age_seconds is not None
    assert "fx_rate" not in ctx.missing


def test_context_marks_missing_fx_when_absent(monkeypatch) -> None:
    """快照为空且数据源也不可用时，溢价率不可信 —— 必须显式记缺项

    这里把兜底也掐断：否则 `get_usd_exchange` 会真的去打日频源，
    测试既慢又依赖网络，还会掩盖「没有汇率时该怎么降级」这个问题。
    """
    import utils.currency_utils as currency

    def unavailable():
        raise RuntimeError("所有汇率源不可用")

    monkeypatch.setattr(currency, "get_usd_exchange", unavailable)
    prices = {"hf_XAU": {"price": 3671.88}, "gds_AUTD": {"price": 787.0}}
    ctx = compute_context(prices)
    assert ctx.fx_rate is None
    assert ctx.london_cny is None
    assert "fx_rate" in ctx.missing
    assert "premium_pct" in ctx.missing


# ==================== 落库与迁移 ====================


def test_context_row_persists_fx_fields(tmp_path) -> None:
    mapper = MarketMapper(db_file=str(tmp_path / "market.db"))
    prices = {
        "hf_XAU": {"price": 3671.88},
        "gds_AUTD": {"price": 787.0},
        FX_SYMBOL: {"price": 6.6702, "time": "15:14:01", "date": "2026-12-05"},
    }
    mapper.save_context(1_800_000_000, compute_context(prices).as_row())

    latest = mapper.get_latest_context()
    assert latest["fx_rate"] == pytest.approx(6.6702)
    assert latest["fx_source"] == "sina_spot"
    assert latest["fx_as_of"] == "2026-12-05 15:14:01"


def test_old_database_gets_fx_columns(tmp_path) -> None:
    """生产库已有 268 行旧数据：必须补列而不是重建表"""
    db = str(tmp_path / "old.db")
    conn = sqlite3.connect(db)
    conn.execute(
        """CREATE TABLE market_context (
            timestamp INTEGER PRIMARY KEY, london_usd REAL, london_cny REAL,
            domestic REAL, silver_usd REAL, gold_silver_ratio REAL,
            premium_cny REAL, premium_pct REAL, basis_usd REAL, dxy REAL,
            vix REAL, oil_gold_ratio REAL, copper_gold_ratio REAL,
            shfe_oi REAL, shfe_volume REAL, td_volume REAL, shfe_td_spread REAL,
            missing TEXT)"""
    )
    conn.execute(
        "INSERT INTO market_context (timestamp, london_usd, domestic, missing) "
        "VALUES (100, 3671.88, 787.0, NULL)"
    )
    conn.commit()
    conn.close()

    mapper = MarketMapper(db_file=db)  # 构造即迁移
    latest = mapper.get_latest_context()
    assert latest is not None
    assert latest["london_usd"] == pytest.approx(3671.88), "旧数据不能丢"
    assert latest["fx_rate"] is None, "历史行本来没记汇率，补 NULL 是如实表达"
    assert mapper.count_context() == 1


# ==================== 巡检不把汇率写进快照表 ====================


class _FakePriceMapper:
    def __init__(self) -> None:
        self.saved_ticks: list[MarketTick] = []

    def save_prices(self, items, ticks=None):
        self.saved_ticks = list(ticks or [])


def test_monitor_excludes_fx_from_tick_snapshot() -> None:
    """汇率每 5 分钟落 exchange_rate_history 就够，10 秒一条是白涨行数"""
    from service.monitor_service import MonitorService

    monitor = object.__new__(MonitorService)
    monitor.main_symbol = "gds_AUTD"
    monitor.price_mapper = _FakePriceMapper()
    prices_data = {
        "gds_AUTD": {"price": 787.0},
        "hf_XAU": {"price": 3671.88},
        FX_SYMBOL: {"price": 6.6702},
    }
    monitor._save_prices(prices_data, 787.0)

    symbols = {tick.symbol for tick in monitor.price_mapper.saved_ticks}
    assert symbols == {"gds_AUTD", "hf_XAU"}
    assert FX_SYMBOL not in symbols


def test_manager_still_supports_fx_symbol() -> None:
    """fx_ 前缀必须能被解析（否则汇率永远拿不到，退回日频兜底）"""
    from providers.price.base import resolve_layout

    layout = resolve_layout(FX_SYMBOL)
    assert layout["price"] == 1
    assert layout["date"] == 17
    assert PriceProviderManager is not None
