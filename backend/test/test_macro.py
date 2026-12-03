"""行情扩展 P3 测试 —— 宏观层四个源的解析与节流。

每个用例对应一个「不报错但会算错」的场景：

1. 上期所逐合约 `VOLUME` 求和会翻倍（双边计数），成交量必须取品种汇总；
2. FRED 的空值是常态（周末/未更新），当 0 解析会把实际利率算成 0%；
3. COT 位序错一格不会报错，只会给出「看起来合理」的净持仓 —— 用算术校验兜住；
4. ETF 吨数是市值÷金价的恒等式，金价缺失时必须不算，而不是拿旧价凑。

运行：
    cd backend && uv run python -m pytest test/test_macro.py -q
"""

from datetime import date, datetime

import pytest

import providers.market.cot as cot_module
import providers.market.etf as etf_module
import providers.market.fred as fred_module
import providers.market.shfe as shfe_module
import service.macro_service as macro_module
from mapper.market_mapper import MarketMapper
from providers.market import cot, etf, fred, shfe
from service.macro_service import MacroService

# ==================== 夹具 ====================


def _shfe_payload() -> dict:
    """真实结构（2026-12-03 抓包），保留两个合约 + 品种汇总"""
    return {
        "report_date": "20261203",
        "o_curinstrument": [
            {
                "PRODUCTGROUPID": "au",
                "DELIVERYMONTH": "2612",
                "OPENINTEREST": 3627,
                "OPENINTERESTCHG": -615,
                "VOLUME": 1470,
                "OPENPRICE": 780.88,
                "HIGHESTPRICE": 789,
                "LOWESTPRICE": 778.62,
            },
            {
                "PRODUCTGROUPID": "au",
                "DELIVERYMONTH": "2702",
                "OPENINTEREST": 604601,
                "OPENINTERESTCHG": 8869,
                "VOLUME": 731338,
                "OPENPRICE": 781.0,
                "HIGHESTPRICE": 790.0,
                "LOWESTPRICE": 779.0,
            },
            {  # 非黄金，必须被忽略
                "PRODUCTGROUPID": "ag",
                "DELIVERYMONTH": "2612",
                "OPENINTEREST": 999999,
                "OPENINTERESTCHG": 1,
                "VOLUME": 1,
            },
        ],
        "o_curproduct": [
            {"PRODUCTGROUPID": "ag", "VOLUME": 888888},
            {"PRODUCTGROUPID": "au", "VOLUME": 366404},
        ],
    }


class _Resp:
    def __init__(self, payload=None, text: str = ""):
        self._payload = payload
        self.text = text

    def raise_for_status(self):
        pass

    def json(self):
        return self._payload


# ==================== 上期所 ====================


def test_shfe_uses_product_volume_and_summed_open_interest(monkeypatch) -> None:
    """成交量取品种汇总（逐合约求和会翻倍）；持仓量逐合约求和"""
    monkeypatch.setattr(
        shfe_module.requests, "get", lambda *a, **k: _Resp(_shfe_payload())
    )
    data = shfe.fetch_gold_daily(date(2026, 12, 3))
    assert data is not None
    assert data["day"] == "2026-12-03"
    assert data["oi_total"] == 3627 + 604601, "持仓量单边，求和即全市场"
    assert data["oi_change"] == -615 + 8869
    assert data["volume"] == 366404, "必须取 o_curproduct，不能是逐合约之和"
    assert data["main_oi"] == 604601, "主力 = 持仓最大的合约"
    assert data["main_month"] == "2702"
    assert data["contracts"] == 2, "非黄金合约要被过滤掉"


def test_shfe_returns_none_when_no_data(monkeypatch) -> None:
    """休市/未收盘时接口 404，必须返回 None 而不是空指标"""

    def boom(*args, **kwargs):
        raise shfe_module.requests.RequestException("404")

    monkeypatch.setattr(shfe_module.requests, "get", boom)
    assert shfe.fetch_gold_daily(date(2026, 12, 6)) is None


# ==================== FRED ====================


def test_fred_skips_empty_observations(monkeypatch) -> None:
    """空值行是常态（周末/未更新），当 0 解析会把实际利率算成 0%"""
    text = (
        "observation_date,DFII10\n"
        "2026-11-27,2.79\n"
        "2026-11-30,\n"
        "2026-12-01,2.88\n"
    )
    monkeypatch.setattr(fred_module.requests, "get", lambda *a, **k: _Resp(text=text))
    points = fred.fetch_series("DFII10")
    assert points == [("2026-11-27", 2.79), ("2026-12-01", 2.88)]


def test_fred_returns_empty_on_failure(monkeypatch) -> None:
    def boom(*args, **kwargs):
        raise fred_module.requests.RequestException("timeout")

    monkeypatch.setattr(fred_module.requests, "get", boom)
    assert fred.fetch_series("DFII10") == []


# ==================== CFTC ====================


COT_LINE = (
    '"GOLD - COMMODITY EXCHANGE INC.",261124,2026-11-24,088691,CMX,01,088,'
    "373563,202707,45358,62902,64935,245735,330544,353995,43019,19568,373563"
)


def test_cot_parses_with_arithmetic_check(monkeypatch) -> None:
    monkeypatch.setattr(
        cot_module.requests, "get", lambda *a, **k: _Resp(text="header\n" + COT_LINE)
    )
    data = cot.fetch_gold()
    assert data is not None
    assert data["report_day"] == "2026-11-24"
    assert data["nc_long"] == 202707
    assert data["nc_short"] == 45358
    assert data["nc_net"] == 157349, "非商业净多 = 多头 − 空头"
    assert data["open_interest"] == 373563


def test_cot_rejects_line_when_arithmetic_fails(monkeypatch) -> None:
    """位序错一格不会报错，只会给出一个「看起来合理」的净持仓 —— 必须校验"""
    broken = COT_LINE.replace(",330544,353995,", ",330545,353995,")
    monkeypatch.setattr(
        cot_module.requests, "get", lambda *a, **k: _Resp(text="header\n" + broken)
    )
    assert cot.fetch_gold() is None


def test_cot_returns_none_when_gold_row_missing(monkeypatch) -> None:
    monkeypatch.setattr(
        cot_module.requests, "get", lambda *a, **k: _Resp(text="header\nother row")
    )
    assert cot.fetch_gold() is None


# ==================== ETF ====================


IAU_LINE = (
    'var hq_str_gb_iau="黄金ETF-iShares,68.8000,1.47,2026-12-03 09:16:07,1.0000,'
    "68.4900,68.9400,68.3200,104.4000,64.3900,5015500,9418344,54083680000,4.62,"
    '14.890000,0.00,0.00,0.00,0.00,0.00,786100000,0,68.4000";'
)
CN_LINE = (
    'var hq_str_sh518880="黄金ETF华安,7.418,7.348,7.460,7.492,7.406,7.459,7.460,'
    '357586265,2665715116.000,106400,7.459";'
)


def test_etf_computes_implied_tonnes(monkeypatch) -> None:
    monkeypatch.setattr(
        etf_module.requests,
        "get",
        lambda *a, **k: _Resp(text=IAU_LINE + "\n" + CN_LINE),
    )
    data = etf.fetch_etf(3671.88)
    assert data is not None
    assert data["iau_aum_usd"] == 54_083_680_000
    assert data["iau_tonnes"] == pytest.approx(458.1, abs=0.2), (
        "市值 ÷ 金价 ÷ 32150.7"
    )
    assert data["cn518880_turnover"] == pytest.approx(2_665_715_116.0)


def test_etf_without_gold_price_skips_tonnes(monkeypatch) -> None:
    """金价缺失时宁可不算吨数，也不要用旧价凑一个看似合理的数"""
    monkeypatch.setattr(
        etf_module.requests, "get", lambda *a, **k: _Resp(text=IAU_LINE)
    )
    data = etf.fetch_etf(None)
    assert data is not None
    assert data["iau_aum_usd"] == 54_083_680_000
    assert "iau_tonnes" not in data


# ==================== 服务编排 ====================


@pytest.fixture
def service(tmp_path) -> MacroService:
    return MacroService(
        market_mapper=MarketMapper(db_file=str(tmp_path / "market.db")),
        price_mapper=_StubPriceMapper(),
    )


class _StubPriceMapper:
    """只提供「最新金价」，不碰数据库"""

    def get_latest_tick(self, symbol):
        return {"price": 3671.88} if symbol == "hf_XAU" else None


def _patch_sources(monkeypatch, *, shfe_data=None, fred_points=None, cot_data=None):
    monkeypatch.setattr(
        shfe_module,
        "fetch_gold_daily",
        lambda day: shfe_data,
    )
    monkeypatch.setattr(
        fred_module,
        "fetch_series",
        lambda series, days=30: (fred_points or {}).get(series, []),
    )
    monkeypatch.setattr(cot_module, "fetch_gold", lambda: cot_data)
    monkeypatch.setattr(
        etf_module,
        "fetch_etf",
        lambda price: {"iau_aum_usd": 54_083_680_000, "iau_tonnes": 458.1},
    )
    monkeypatch.setattr(macro_module, "is_trading_day", lambda day: True)


SHFE_DATA = {
    "day": "2026-12-03",
    "oi_total": 608228,
    "oi_change": 8254,
    "volume": 366404,
    "main_oi": 164311,
    "main_month": "2612",
    "open": 780.88,
    "high": 789.0,
    "low": 778.62,
    "contracts": 9,
}
FRED_POINTS = {"DFII10": [("2026-12-01", 2.88)], "T10YIE": [("2026-12-02", 2.16)],
               "DGS10": [("2026-12-01", 5.06)]}
COT_DATA = {
    "report_day": "2026-11-24",
    "open_interest": 373563,
    "nc_long": 202707,
    "nc_short": 45358,
    "nc_net": 157349,
    "comm_long": 64935,
    "comm_short": 245735,
}


def test_refresh_writes_all_series(service, monkeypatch) -> None:
    _patch_sources(
        monkeypatch, shfe_data=SHFE_DATA, fred_points=FRED_POINTS, cot_data=COT_DATA
    )
    at = datetime(2026, 12, 3, 16, 0)
    result = service.refresh(at)

    assert result.shfe.startswith("写入2026-12-03")
    assert "写入" in result.fred
    assert "写入2026-11-24" in result.cot
    assert "写入" in result.etf

    mapper = service.market_mapper
    assert mapper.latest_day("shfe.au_oi_total") == "2026-12-03"
    assert mapper.latest_daily("shfe.au_oi_change")["value"] == 8254
    assert mapper.latest_day("fred.DFII10") == "2026-12-01"
    assert mapper.latest_daily("cot.gold_nc_net")["value"] == 157349
    assert mapper.latest_daily("etf.iau_tonnes")["value"] == pytest.approx(458.1)


def test_refresh_is_idempotent_and_skips_when_current(service, monkeypatch) -> None:
    """第二次刷新不应重复请求 —— 节流靠「库里最新一天」，不靠内存状态"""
    calls = {"shfe": 0}

    def counting_shfe(day):
        calls["shfe"] += 1
        return SHFE_DATA

    _patch_sources(
        monkeypatch, shfe_data=SHFE_DATA, fred_points=FRED_POINTS, cot_data=COT_DATA
    )
    monkeypatch.setattr(shfe_module, "fetch_gold_daily", counting_shfe)

    # 取 11-27：COT 报告日 11-24 只差 3 天，处于「未到下一次发布」窗口内
    at = datetime(2026, 11, 27, 16, 0)
    service.refresh(at)
    first = calls["shfe"]
    result = service.refresh(at)

    assert first == 1
    assert calls["shfe"] == 1, "已是最新时不该再请求"
    assert result.shfe == "跳过:已最新"
    assert result.fred == "跳过:已最新"
    assert result.cot == "跳过:未到发布"


def test_refresh_before_publish_targets_previous_day(service, monkeypatch) -> None:
    """15:35 前当日文件还没发布，目标应直接落到前一天，省一次必然 404 的请求"""
    requested: list[date] = []

    def record(day):
        requested.append(day)
        return SHFE_DATA

    _patch_sources(monkeypatch)
    monkeypatch.setattr(shfe_module, "fetch_gold_daily", record)

    service.refresh(datetime(2026, 12, 3, 13, 0))
    assert requested and requested[0] == date(2026, 12, 2)


def test_refresh_skips_non_trading_day(service, monkeypatch) -> None:
    _patch_sources(monkeypatch, shfe_data=SHFE_DATA)
    monkeypatch.setattr(macro_module, "is_trading_day", lambda day: False)
    result = service.refresh(datetime(2026, 12, 5, 16, 0))
    assert result.shfe == "跳过:非交易日"


def test_snapshot_marks_stale_series(service, monkeypatch) -> None:
    """陈旧必须显式标注：COT 是周度数据，混在实时行情里会被误读成「今天」"""
    _patch_sources(
        monkeypatch, shfe_data=SHFE_DATA, fred_points=FRED_POINTS, cot_data=COT_DATA
    )
    service.refresh(datetime(2026, 12, 3, 16, 0))

    snap = service.snapshot(datetime(2026, 12, 20, 10, 0))
    assert snap["series"]["shfe.au_oi_total"]["stale"] is True
    assert "shfe.au_oi_total" in snap["stale"]
    assert snap["series"]["cot.gold_nc_net"]["age_days"] == 26

    fresh = service.snapshot(datetime(2026, 12, 3, 20, 0))
    assert fresh["stale"] == []


def test_snapshot_real_rate_consistency(service, monkeypatch) -> None:
    """名义 − 通胀 应接近 TIPS 实际利率；差太多说明某条序列滞后或口径变了"""
    _patch_sources(
        monkeypatch, shfe_data=SHFE_DATA, fred_points=FRED_POINTS, cot_data=COT_DATA
    )
    service.refresh(datetime(2026, 12, 3, 16, 0))

    checks = service.snapshot(datetime(2026, 12, 3, 20, 0))["checks"]
    assert checks["implied_real_rate"] == pytest.approx(5.06 - 2.16, abs=1e-6)
    assert checks["real_rate_gap"] == pytest.approx(2.90 - 2.88, abs=1e-6)
    assert checks["consistent"] is True


def test_series_round_trip_keeps_order(tmp_path) -> None:
    mapper = MarketMapper(db_file=str(tmp_path / "market.db"))
    mapper.upsert_daily(
        [("fred.DFII10", "2026-12-01", 2.88, "2026-12-01", None),
         ("fred.DFII10", "2026-11-28", 2.7, "2026-11-28", None)]
    )
    series = mapper.daily_series("fred.DFII10")
    assert [p["day"] for p in series] == ["2026-11-28", "2026-12-01"], "必须正序"
    assert mapper.list_daily_series() == ["fred.DFII10"]


def test_market_daily_is_idempotent(tmp_path) -> None:
    mapper = MarketMapper(db_file=str(tmp_path / "market.db"))
    row = ("shfe.au_oi_total", "2026-12-03", 608228, "2026-12-03", None)
    mapper.upsert_daily([row])
    mapper.upsert_daily([row])
    assert mapper.count_daily() == 1
