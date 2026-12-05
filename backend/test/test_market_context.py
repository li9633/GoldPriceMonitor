"""行情扩展 P2 测试 —— 批量取价、跨品种比价、快照落库。

三组断言对应三个容易出错的地方：

1. **批量不是逐品种循环**：品种数从 2 涨到 10，若仍逐个请求，每轮巡检的连接数
   会跟着涨 5 倍；这里直接数 `requests.get` 的调用次数；
2. **比价要能算出「算不出来」**：外盘休市、银价缺失时必须给 None 并记进
   `missing`，不能补 0 —— 金银比 0 会被下游当成真实值；
3. **按品种回退**：主源只给了 3 个品种，缺的那几个才去问备源，
   不能因为缺 1 个就把整批重发。

运行：
    cd backend && uv run python -m pytest test/test_market_context.py -q
"""

from unittest import mock

import pytest

import providers.price.sina as sina_module
from mapper.market_mapper import MarketMapper
from providers.price import PriceProviderManager, PriceQuote
from providers.price.sina import SinaPriceProvider
from service.market_context_service import MarketContext, compute_context

#: 2026-12-03 实测的一批报价（10 个品种同一次批量请求的结果）
LIVE_PRICES = {
    "gds_AUTD": {"price": 787.00, "volume": 32648, "converted_cny_price": None},
    "hf_XAU": {"price": 3671.88, "converted_cny_price": 786.322},
    "hf_XAG": {"price": 45.86},
    "hf_GC": {"price": 3697.38},
    "nf_AU0": {"price": 787.50, "open_interest": 164311, "volume": 302370},
    "gds_AGTD": {"price": 10900.00, "volume": 377110},
    "DINIW": {"price": 105.0033},
    "znb_VIX": {"price": 18.37},
    "hf_CL": {"price": 87.068},
    "hf_HG": {"price": 570.692},
    # 汇率与金价同批取回：溢价率必须用它算，而不是用日频参考价
    "fx_susdcny": {"price": 6.6702, "time": "15:14:01", "date": "2026-12-05"},
}

#: 折算公式的另一半（盎司→克）在 settings 里，测试里按默认值算
OZ = 31.1035


class FakeResponse:
    def __init__(self, text: str):
        self.text = text

    def raise_for_status(self):
        pass


# ==================== 比价计算 ====================


def test_compute_context_full_payload() -> None:
    ctx = compute_context(LIVE_PRICES)

    assert ctx.gold_silver_ratio == pytest.approx(3671.88 / 45.86, rel=1e-6)
    assert ctx.gold_silver_ratio == pytest.approx(80.07, abs=0.01)
    # 折算必须用本批带回的汇率 6.6702，而不是 hf_XAU 自带的旧折算值
    expected_london_cny = round(3671.88 * 6.6702 / OZ, 2)
    assert ctx.fx_rate == pytest.approx(6.6702)
    assert ctx.fx_source == "sina_spot"
    assert ctx.london_cny == pytest.approx(expected_london_cny)
    assert ctx.premium_cny == pytest.approx(787.00 - expected_london_cny, abs=1e-4)
    assert ctx.premium_pct == pytest.approx(
        (787.00 - expected_london_cny) / expected_london_cny * 100, abs=1e-4
    )
    assert ctx.basis_usd == pytest.approx(3697.38 - 3671.88, abs=1e-6)
    assert ctx.shfe_td_spread == pytest.approx(787.50 - 787.00, abs=1e-6)
    assert ctx.shfe_oi == 164311
    assert ctx.shfe_volume == 302370
    assert ctx.td_volume == 32648
    assert ctx.dxy == pytest.approx(105.0033)
    assert ctx.vix == pytest.approx(18.37)
    assert ctx.oil_gold_ratio == pytest.approx(87.068 / 3671.88 * 1000, rel=1e-6)
    assert ctx.copper_gold_ratio == pytest.approx(570.692 / 3671.88, abs=1e-6), (
        "落库精度为 6 位小数，比较用绝对误差"
    )
    assert ctx.missing == [], "全部字段齐备时不应有缺项"


def test_compute_context_marks_missing_instead_of_zero() -> None:
    """银价缺失 → 金银比为 None 并记缺项；补 0 会让下游以为比值真的是 0"""
    prices = {k: v for k, v in LIVE_PRICES.items() if k != "hf_XAG"}
    ctx = compute_context(prices)
    assert ctx.gold_silver_ratio is None
    assert ctx.missing == ["gold_silver_ratio"], "汇率在批次里，不该被记为缺项"
    # 其他指标不受牵连
    assert ctx.premium_pct is not None


def test_compute_context_without_london_degrades_gracefully() -> None:
    """伦敦金缺失 → 所有依赖它的比值一起缺，但不能抛异常"""
    prices = {"gds_AUTD": {"price": 787.0}, "nf_AU0": {"price": 787.5, "open_interest": 1}}
    ctx = compute_context(prices)
    assert ctx.london_usd is None
    assert ctx.gold_silver_ratio is None
    assert ctx.premium_pct is None
    assert ctx.oil_gold_ratio is None
    assert "london_usd" in ctx.missing
    assert ctx.shfe_oi == 1, "与伦敦金无关的字段仍应算出"


def test_compute_context_uses_provided_conversion() -> None:
    """已折算过的价格优先用，避免重复请求汇率源"""
    prices = {"hf_XAU": {"price": 3671.88, "converted_cny_price": 800.0},
              "gds_AUTD": {"price": 787.0}}
    ctx = compute_context(prices)
    assert ctx.london_cny == 800.0
    assert ctx.premium_cny == pytest.approx(-13.0)


def test_context_to_dict_drops_none_but_keeps_missing() -> None:
    ctx = compute_context({"gds_AUTD": {"price": 787.0}})
    data = ctx.to_dict()
    assert "gold_silver_ratio" not in data, "None 不该出现在上下文里"
    assert data["missing"], "缺项必须显式告知，否则 LLM 会以为这些指标是 0"


def test_context_row_matches_table_columns() -> None:
    """行元组顺序与建表列顺序必须一致 —— 错位不会报错，只会写错列"""
    from mapper.market_mapper import _COLUMNS

    row = MarketContext().as_row()
    assert len(row) == len(_COLUMNS) - 1, "不含 timestamp"


# ==================== 批量取价 ====================


def test_sina_batch_uses_single_request() -> None:
    """10 个品种只发 1 次请求（改造前是 10 次）"""
    text = (
        'var hq_str_gds_AUTD="787.00,0,786.44,787.11,788.39,777.52,11:34:41,'
        '773.29,778.50,32640,6.00,12.00,2026-12-03,黄金延期";\n'
        'var hq_str_hf_XAU="3671.88,3660.580,3671.88,3672.23,3678.60,3637.66,'
        '11:34:00,3660.58,3662.25,0,0,0,2026-12-03,伦敦金";'
    )
    calls: list[str] = []

    def fake_get(url, *args, **kwargs):
        calls.append(url)
        return FakeResponse(text)

    with mock.patch.object(sina_module.requests, "get", fake_get):
        result = SinaPriceProvider().fetch_many(["gds_AUTD", "hf_XAU", "hf_XAG"])

    assert len(calls) == 1, "批量必须合并成一次请求"
    assert "," in calls[0], "多个品种应以逗号拼进 list 参数"
    assert set(result) == {"gds_AUTD", "hf_XAU"}, "没返回的品种不出现，而不是补 None"


class _BatchStub:
    """可配置「能提供哪些品种」的源替身"""

    def __init__(self, name: str, available: dict[str, float], supports_nf=True):
        self._name = name
        self._available = available
        self._supports_nf = supports_nf
        self.requests: list[list[str]] = []

    @property
    def provider_name(self) -> str:
        return self._name

    @property
    def api_url(self) -> str:
        return f"https://example.com/{self._name}"

    def supports(self, symbol: str) -> bool:
        return self._supports_nf or not symbol.startswith("nf_")

    def fetch(self, symbol):
        return self.fetch_many([symbol]).get(symbol)

    def fetch_many(self, symbols):
        self.requests.append(list(symbols))
        return {
            s: PriceQuote(s, self._available[s])
            for s in symbols
            if s in self._available
        }


def test_manager_fills_only_missing_symbols_from_backup() -> None:
    """主源给了 2 个，备源只被问缺的 2 个 —— 不是把整批重发"""
    primary = _BatchStub("huilvbiao", {"gds_AUTD": 787.0, "hf_XAU": 3671.88})
    backup = _BatchStub(
        "sina", {"gds_AUTD": 1.0, "hf_XAU": 2.0, "hf_XAG": 45.86, "DINIW": 105.0}
    )
    manager = PriceProviderManager([primary, backup])

    result = manager.fetch_many(["gds_AUTD", "hf_XAU", "hf_XAG", "DINIW"])

    assert set(result) == {"gds_AUTD", "hf_XAU", "hf_XAG", "DINIW"}
    assert result["gds_AUTD"].price == 787.0, "主源优先"
    assert result["hf_XAG"].source == "sina"
    assert backup.requests == [["hf_XAG", "DINIW"]], "备源只该收到主源缺的品种"
    assert primary.requests == [["gds_AUTD", "hf_XAU", "hf_XAG", "DINIW"]]


def test_manager_skips_unsupported_symbols_per_provider() -> None:
    """huilvbiao 没有 nf_：它收到的批次里不该出现 nf_AU0"""
    primary = _BatchStub("huilvbiao", {"gds_AUTD": 787.0}, supports_nf=False)
    backup = _BatchStub("sina", {"gds_AUTD": 787.0, "nf_AU0": 787.5})
    manager = PriceProviderManager([primary, backup])

    result = manager.fetch_many(["gds_AUTD", "nf_AU0"])

    assert primary.requests == [["gds_AUTD"]]
    assert backup.requests == [["nf_AU0"]]
    assert result["nf_AU0"].open_interest is None
    assert manager.current_provider == "huilvbiao", "跳过不该把主源降级"


# ==================== 快照落库 ====================


@pytest.fixture
def mapper(tmp_path) -> MarketMapper:
    return MarketMapper(db_file=str(tmp_path / "market.db"))


def test_save_and_read_context(mapper) -> None:
    ctx = compute_context(LIVE_PRICES)
    mapper.save_context(1_800_000_000, ctx.as_row())

    latest = mapper.get_latest_context()
    assert latest is not None
    assert latest["gold_silver_ratio"] == pytest.approx(80.07, abs=0.01)
    assert latest["shfe_oi"] == 164311
    assert latest["missing"] == []
    assert mapper.count_context() == 1


def test_context_is_idempotent_per_timestamp(mapper) -> None:
    """同一秒重复采集应覆盖而不是追加 —— 否则重跑一次就多一行"""
    ctx = compute_context(LIVE_PRICES)
    mapper.save_context(1_800_000_000, ctx.as_row())
    mapper.save_context(1_800_000_000, ctx.as_row())
    assert mapper.count_context() == 1


def test_missing_survives_round_trip(mapper) -> None:
    ctx = compute_context({"gds_AUTD": {"price": 787.0}})
    mapper.save_context(1_800_000_000, ctx.as_row())
    latest = mapper.get_latest_context()
    assert latest is not None
    assert "london_usd" in latest["missing"]


def test_prune_context_drops_expired(mapper) -> None:
    ctx = compute_context(LIVE_PRICES)
    mapper.save_context(1_800_000_000, ctx.as_row())
    assert mapper.prune_context(keep_days=365) == 0, "未来时间戳不该被删"

    import time

    old = int(time.time()) - 400 * 86400
    mapper.save_context(old, ctx.as_row())
    assert mapper.prune_context(keep_days=365) == 1
    assert mapper.count_context() == 1
