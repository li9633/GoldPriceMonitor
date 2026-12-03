"""品种规格 —— 单位与合约乘数（行情扩展 P1）。

为什么单独一个模块：`volume` 在各源里是**三种不同单位**，
`gds_` 是千克、`nf_` 是手（每手克数因品种而异）、`hf_` 根本不提供。
把换算写死在采集或指标里，迟早会出现「32,648 和 302,370 相加」这种错误，
而且不会报错，只会算出一个看起来正常的错数。

**原则：不认识就返回 None，绝不猜。** 猜错的代价是把「量」这个新维度直接废掉。
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class SymbolSpec:
    """一个品种的计价与计量口径"""

    name: str
    #: 价格单位（仅用于展示与跨品种比价换算）
    price_unit: str
    #: 成交量单位；None 表示该品种的源不提供成交量
    volume_unit: str | None = None
    #: 1 个成交量单位等于多少克；None 表示不适用
    grams_per_volume_unit: float | None = None


#: 2026-12-03 实测确认的品种口径。
#:
#: - 上金所（gds_）成交量以**千克**计：Au(T+D) 32,648 / Au99.99 168,938 量级吻合；
#: - 上期所（nf_）成交量以**手**计：au 1 手 = 1000g、ag 1 手 = 15kg（交易所合约规格）；
#: - 外盘（hf_）成交/持仓位恒为 0，视为不提供。
SPECS: dict[str, SymbolSpec] = {
    # ---- 上金所 ----
    "gds_AUTD": SymbolSpec("黄金延期", "CNY/g", "kg", 1000.0),
    "gds_AU9999": SymbolSpec("沪金99", "CNY/g", "kg", 1000.0),
    "gds_AU100G": SymbolSpec("沪金100g", "CNY/g", "kg", 1000.0),
    "gds_AGTD": SymbolSpec("白银延期", "CNY/kg", "kg", 1000.0),
    "gds_AG9999": SymbolSpec("沪银99", "CNY/kg", "kg", 1000.0),
    # ---- 上期所 ----
    "nf_AU0": SymbolSpec("沪金主力", "CNY/g", "lot", 1000.0),
    "nf_AG0": SymbolSpec("沪银主力", "CNY/kg", "lot", 15000.0),
    # ---- 外盘（无成交量）----
    "hf_XAU": SymbolSpec("伦敦金", "USD/oz"),
    "hf_XAG": SymbolSpec("伦敦银", "USD/oz"),
    "hf_GC": SymbolSpec("纽约黄金", "USD/oz"),
    "hf_SI": SymbolSpec("纽约白银", "USD/oz"),
    "hf_CL": SymbolSpec("纽约原油", "USD/bbl"),
    "hf_HG": SymbolSpec("美铜", "USD/lb"),
    "hf_CAD": SymbolSpec("伦铜", "USD/t"),
    # ---- 指数/汇率（无成交量）----
    "DINIW": SymbolSpec("美元指数", "idx"),
    "fx_susdcny": SymbolSpec("在岸人民币", "CNY"),
    "fx_susdjpy": SymbolSpec("美元兑日元", "JPY"),
    "znb_VIX": SymbolSpec("VIX恐慌指数", "idx"),
}


def get_spec(symbol: str) -> SymbolSpec | None:
    return SPECS.get(symbol)


def volume_in_grams(symbol: str, volume: float | None) -> float | None:
    """成交量 → 克；口径未知或该品种不提供成交量时返回 None

    调用方必须能处理 None：`hf_` 系列永远拿不到量，这不是异常。
    """
    if volume is None or volume <= 0:
        return None
    spec = SPECS.get(symbol)
    if spec is None or spec.grams_per_volume_unit is None:
        return None
    return volume * spec.grams_per_volume_unit
