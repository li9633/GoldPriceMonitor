"""行情扩展 P1 测试 —— 字段解析、品种口径、快照落库。

覆盖三件事，每件都对应一个**已经踩过或必然会踩**的坑：

1. **字段位序**：`gds_`/`hf_`/`nf_` 三套布局互不相同，`nf_` 的时间是 HHMMSS
   而不是 HH:MM:SS，按错位取数不会报错，只会得到一个看起来正常的价格；
2. **0 不是数据**：`nf_` 昨收恒为 0.000、`hf_` 成交量恒为 0，原样入库会让
   涨跌幅除零、量比分母恒为 0；
3. **单位不可混用**：`gds_` 成交量是千克、`nf_` 是手（每手克数因品种而异），
   把两个数直接比较会得出完全错误的结论。

运行：
    cd backend && uv run python -m pytest test/test_market_ticks.py -q
"""

from unittest import mock

import pytest

import providers.price.sina as sina_module
from mapper.price_mapper import PriceMapper
from models.market import MarketTick
from providers.market.units import volume_in_grams
from providers.price import (
    HuilvbiaoPriceProvider,
    PriceProviderManager,
    PriceQuote,
    SinaPriceProvider,
)
from providers.price.base import (
    FIELD_INDEX_MAP,
    normalize_trade_time,
    parse_field,
    parse_positive,
    resolve_layout,
)

#: 2026-12-03 实测原文（上金所黄金延期）
GDS_AUTD_LINE = (
    'var hq_str_gds_AUTD="787.00,0,786.44,787.11,788.39,777.52,11:34:41,'
    '773.29,778.50,32640,6.00,12.00,2026-12-03,黄金延期";'
)

#: 2026-12-03 实测原文（上期所黄金主力连续，43 字段，含持仓量与成交量）
NF_AU0_LINE = (
    'var hq_str_nf_AU0="黄金连续,113000,782.000,790.820,779.480,0.000,787.480,'
    '787.520,787.500,0.000,776.820,1,1,164311.000,302370,沪,黄金,2026-12-03,1,'
    ',,,,,,,784.976,787.320,6,787.220,1,787.200,1,787.180,1,787.720,1,787.820,1,'
    '788.000,1,788.100,10";'
)

#: 外盘：成交/持仓位恒为 0（源不提供）
HF_XAU_LINE = (
    'var hq_str_hf_XAU="3671.88,3660.580,3671.88,3672.23,3678.60,3637.66,'
    '11:34:00,3660.58,3662.25,0,0,0,2026-12-03,伦敦金（现货黄金）";'
)


class FakeResponse:
    def __init__(self, text: str):
        self.text = text

    def raise_for_status(self):
        pass


def _fetch_sina(symbol: str, text: str) -> PriceQuote | None:
    provider = SinaPriceProvider()
    with mock.patch.object(
        sina_module.requests, "get", lambda *a, **k: FakeResponse(text)
    ):
        return provider.fetch(symbol)


# ==================== 字段布局 ====================


def test_layout_differs_by_prefix() -> None:
    """三套前缀的位序必须各不相同 —— 用兜底布局解析 nf_ 会取到名称字符串"""
    assert resolve_layout("gds_AUTD")["volume"] == 9
    assert resolve_layout("nf_AU0")["open_interest"] == 13
    assert resolve_layout("nf_AU0")["volume"] == 14
    assert resolve_layout("hf_XAU")["price"] == 0
    # 未识别前缀退回兜底布局（只取价/时/日）
    assert resolve_layout("xyz_FOO") == FIELD_INDEX_MAP["default"]


def test_parse_field_distinguishes_empty_from_zero() -> None:
    fields = ["", "--", "0", "12.5"]
    layout = {"a": 0, "b": 1, "c": 2, "d": 3, "e": 9}
    assert parse_field(fields, layout, "a") is None, "空串=源没给"
    assert parse_field(fields, layout, "b") is None, "-- 同样是没给"
    assert parse_field(fields, layout, "c") == 0.0, "显式 0 是真实数值"
    assert parse_field(fields, layout, "d") == 12.5
    assert parse_field(fields, layout, "e") is None, "下标越界不抛异常"


def test_parse_positive_folds_zero_to_none() -> None:
    """非正数一律视为「源不提供」—— 否则后面会除零"""
    fields = ["0.000", "787.5"]
    layout = {"prev_close": 0, "price": 1}
    assert parse_positive(fields, layout, "prev_close") is None
    assert parse_positive(fields, layout, "price") == 787.5


def test_normalize_trade_time() -> None:
    assert normalize_trade_time("113000") == "11:30:00"
    assert normalize_trade_time("11:34:41") == "11:34:41", "已是冒号格式原样返回"
    assert normalize_trade_time("") == ""


# ==================== 新浪富字段解析 ====================


def test_sina_parses_full_gds_fields() -> None:
    quote = _fetch_sina("gds_AUTD", GDS_AUTD_LINE)
    assert quote is not None
    assert quote.price == 787.00
    assert quote.bid == 786.44
    assert quote.ask == 787.11
    assert quote.high == 788.39
    assert quote.low == 777.52
    assert quote.prev_close == 773.29
    assert quote.open == 778.50
    assert quote.volume == 32640, "上金所成交量，单位千克"
    assert quote.open_interest is None, "gds_ 不提供持仓量"
    assert quote.spread_bp is not None and quote.spread_bp > 0


def test_sina_parses_nf_fields_and_normalizes_time() -> None:
    """nf_ 是唯一能拿到持仓量的前缀，位序与 gds_ 完全不同"""
    quote = _fetch_sina("nf_AU0", NF_AU0_LINE)
    assert quote is not None
    assert quote.price == 787.500
    assert quote.open == 782.000
    assert quote.high == 790.820
    assert quote.low == 779.480
    assert quote.open_interest == 164311, "持仓量"
    assert quote.volume == 302370, "成交量（手，1 手 1000g）"
    assert quote.trade_time == "11:30:00", "HHMMSS 已归一"
    assert quote.trade_date == "2026-12-03"
    assert quote.prev_close is None, "源里 0.000 表示不提供，不是真的昨收为 0"


def test_sina_hf_has_no_volume() -> None:
    """外盘成交/持仓位恒为 0 → 折成 None，避免出现「量为 0」的假数据"""
    quote = _fetch_sina("hf_XAU", HF_XAU_LINE)
    assert quote is not None
    assert quote.price == 3671.88
    assert quote.volume is None
    assert quote.open_interest is None


def test_sina_parses_index_symbols_with_own_layout() -> None:
    """DINIW / znb_ 的布局与 hf_ 不同，2026-12-03 冒烟时按 hf_ 解析直接失败"""
    assert resolve_layout("DINIW")["price"] == 1
    assert resolve_layout("DINIW")["date"] == 10, "日期在末尾（共 11 字段）"
    assert resolve_layout("znb_VIX")["price"] == 1
    assert resolve_layout("znb_VIX")["date"] == 6, "日期在时间之前"

    dxy = _fetch_sina(
        "DINIW",
        'var hq_str_DINIW="11:35:00,105.0122,105.0122,104.8439,2534,104.8492,'
        '105.0267,104.7733,105.0122,美元指数,2026-12-03";',
    )
    assert dxy is not None
    assert dxy.price == 105.0122
    assert dxy.trade_time == "11:35:00"
    assert dxy.trade_date == "2026-12-03"
    assert dxy.high == 105.0267 and dxy.low == 104.7733
    assert dxy.bid is None and dxy.prev_close is None, "指数没有可信买卖价/昨收，宁缺勿猜"

    vix = _fetch_sina(
        "znb_VIX",
        'var hq_str_znb_VIX="VIX恐慌指数,18.3700,-0.88,-4.57,,,2026-12-03,'
        '05:15:01,19.8600,19.2500,19.9300,18.1900,0";',
    )
    assert vix is not None
    assert vix.price == 18.37
    assert vix.prev_close == 19.25, "18.37−19.25=−0.88，与源给出的涨跌额吻合"
    assert vix.trade_date == "2026-12-03"
    assert vix.trade_time == "05:15:01"


def test_sina_rejects_non_positive_price() -> None:
    """收盘后 nf_ 可能返回 0.000；当成真实价格入库会污染均线与盈亏"""
    line = (
        'var hq_str_nf_AU0="黄金连续,113000,0,0,0,0,0,0,0.000,0,0,1,1,0,0,沪,'
        '黄金,2026-12-03,1,,,,,,,,,0,0,0,0,1,0,1,0,1,0,1,0,1,0,1";'
    )
    assert _fetch_sina("nf_AU0", line) is None


# ==================== 品种口径 ====================


def test_huilvbiao_does_not_support_futures() -> None:
    """huilvbiao 没有 nf_ 系列；硬解析会得到错误价格而不是失败"""
    provider = HuilvbiaoPriceProvider()
    assert provider.supports("gds_AUTD") is True
    assert provider.supports("hf_XAU") is True
    assert provider.supports("nf_AU0") is False


def test_huilvbiao_claims_only_what_it_really_serves() -> None:
    """同属 gds_/hf_ 前缀但不在这三个里的品种，必须声明为不支持。

    2026-12-03 冒烟实测：比价采集一次要 10 个品种，若按前缀声明支持，
    huilvbiao 会对 6 个品种「失败」，失败计数瞬间到阈值，整条链路被切到备源
    —— 一次比价采集就把主源降级了。
    """
    provider = HuilvbiaoPriceProvider()
    assert provider.supports("hf_GC") is True, "端点确实带纽约金"
    assert provider.supports("hf_XAG") is False, "虽同前缀，但端点不返回它"
    assert provider.supports("gds_AGTD") is False
    assert provider.supports("DINIW") is False


class _Stub:
    def __init__(self, name: str, quote: PriceQuote | None = None, supports=True):
        self._name = name
        self._quote = quote
        self._supports = supports
        self.calls = 0

    @property
    def provider_name(self) -> str:
        return self._name

    @property
    def api_url(self) -> str:
        return f"https://example.com/{self._name}"

    def supports(self, symbol: str) -> bool:
        return self._supports

    def fetch(self, symbol: str):
        self.calls += 1
        return self._quote

    def fetch_many(self, symbols: list[str]) -> dict[str, PriceQuote]:
        return {s: q for s in symbols if (q := self.fetch(s)) is not None}


def test_unsupported_provider_is_skipped_without_demoting_primary() -> None:
    """跳过 ≠ 失败：查一次 nf_ 品种不能把主源永久降级成备源"""
    primary = _Stub("huilvbiao", quote=None, supports=False)
    backup = _Stub("sina", quote=PriceQuote("nf_AU0", 787.5))
    manager = PriceProviderManager([primary, backup])

    quote = manager.fetch("nf_AU0")
    assert quote is not None and quote.source == "sina"
    assert primary.calls == 0, "不支持的源根本不该被调用"
    assert manager.current_provider == "huilvbiao", "主源偏好不应被跳过事件改变"


def test_manager_marks_source_on_quote() -> None:
    manager = PriceProviderManager([_Stub("huilvbiao", PriceQuote("gds_AUTD", 787.0))])
    quote = manager.fetch("gds_AUTD")
    assert quote is not None and quote.source == "huilvbiao"


def test_volume_units_are_not_interchangeable() -> None:
    assert volume_in_grams("gds_AUTD", 32640) == 32640 * 1000
    assert volume_in_grams("nf_AU0", 302370) == 302370 * 1000
    assert volume_in_grams("nf_AG0", 100) == 100 * 15000, "沪银 1 手 = 15kg"
    assert volume_in_grams("hf_XAU", 0) is None, "外盘无量"
    assert volume_in_grams("unknown_X", 100) is None, "不认识就不猜"


# ==================== 快照落库 ====================


def _tick(symbol: str, price: float, **kwargs) -> MarketTick:
    return MarketTick(symbol=symbol, price=price, **kwargs)


@pytest.fixture
def mapper(tmp_path) -> PriceMapper:
    """每个用例一个独立库：快照表跨用例累计会让「行数」断言互相污染"""
    return PriceMapper(db_file=str(tmp_path / "prices.db"))


def test_save_prices_writes_ticks_in_same_transaction(mapper) -> None:
    mapper.save_prices(
        [("gds_AUTD", 787.0)],
        ticks=[
            _tick(
                "gds_AUTD",
                787.0,
                trade_date="2026-12-03",
                bid=786.44,
                ask=787.11,
                open=778.5,
                high=788.39,
                low=777.52,
                prev_close=773.29,
                volume=32640,
                source="sina",
            ),
            _tick("nf_AU0", 787.5, open_interest=164311, volume=302370, source="sina"),
        ],
    )

    latest = mapper.get_latest_tick("gds_AUTD")
    assert latest is not None
    assert latest["volume"] == 32640
    assert latest["prev_close"] == 773.29
    assert latest["source"] == "sina"
    assert latest["open_interest"] is None, "gds_ 没有持仓量，不能补 0"

    nf = mapper.get_latest_tick("nf_AU0")
    assert nf is not None and nf["open_interest"] == 164311
    assert mapper.count_market_ticks() == 2


def test_save_prices_without_ticks_keeps_old_behaviour(mapper) -> None:
    """不传 ticks 时行为与改造前完全一致（历史导入、测试替身都走这条路）"""
    mapper.save_prices([("gds_AUTD", 787.0)])
    assert mapper.get_latest_tick("gds_AUTD") is None
    assert mapper.get_latest_price("gds_AUTD") == 787.0


def test_prune_market_ticks_drops_only_expired_rows(mapper) -> None:
    mapper.save_prices([("gds_AUTD", 787.0)], ticks=[_tick("gds_AUTD", 787.0)])
    assert mapper.count_market_ticks("gds_AUTD") == 1

    assert mapper.prune_market_ticks(keep_days=180) == 0, "刚写入的不该被删"
    # keep_days=0 的边界是「此刻」，同一秒写入的行不算过期，用负数才是全清
    assert mapper.prune_market_ticks(keep_days=-1) == 1
    assert mapper.count_market_ticks("gds_AUTD") == 0
