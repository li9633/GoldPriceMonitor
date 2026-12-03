"""金价数据源管理器 —— 优先级链 + 失败切换（对齐汇率 manager 的模式）。

huilvbiao 为主源，新浪为备源。每次调用从当前主源开始逐个尝试：
主源失败立即落到备源，**成功者成为新的当前源**（含单次失败的软漂移；
连续失败 2 次会在循环内主动切换）。备源成功后主源恢复，会自然回切。

`supports()` 为 False 的源**跳过且不计失败**：当前置换成 `nf_` 国内期货时，
huilvbiao 没有这个系列，把「不支持」算成「失败」会让备源顶替掉主源，
之后连 `gds_` 品种也改走备源 —— 一个品种的缺能力污染整条链路。
"""

from providers.price.base import PriceProvider, PriceQuote
from providers.price.huilvbiao import HuilvbiaoPriceProvider
from providers.price.sina import SinaPriceProvider
from utils.logger import get_logger

logger = get_logger("PriceProviderManager")

_MAX_FAILURES_BEFORE_SWITCH = 2


class PriceProviderManager:
    def __init__(self, providers: list[PriceProvider] | None = None) -> None:
        self._providers: list[PriceProvider] = providers or [
            HuilvbiaoPriceProvider(),
            SinaPriceProvider(),
        ]
        self._fail_counts: dict[str, int] = {
            p.provider_name: 0 for p in self._providers
        }
        self._current_index = 0

    @property
    def current_provider(self) -> str:
        return self._providers[self._current_index].provider_name

    def sources_status(self) -> list[dict]:
        """数据源链状态（供设置页展示）：名称、端点、角色、当前是否生效"""
        return [
            {
                "name": p.provider_name,
                "api_url": p.api_url,
                "role": "主源" if i == 0 else "备源",
                "active": i == self._current_index,
            }
            for i, p in enumerate(self._providers)
        ]

    def fetch(self, symbol: str) -> PriceQuote | None:
        failures = 0
        for offset in range(len(self._providers)):
            idx = (self._current_index + offset) % len(self._providers)
            provider = self._providers[idx]
            # getattr：测试里的 StubProvider 是鸭子类型替身，不带 supports()
            supports = getattr(provider, "supports", None)
            if supports is not None and not supports(symbol):
                continue
            try:
                quote = provider.fetch(symbol)
            except Exception:  # noqa: BLE001
                logger.exception(f"{provider.provider_name} 获取 {symbol} 时未预期异常")
                quote = None

            if quote is not None:
                quote.source = provider.provider_name
                # 只有「真的失败过」才让备源顶替主源；跳过不算失败，
                # 否则查一次 nf_ 品种就会把主源永久降级。
                self._on_success(idx, promote=failures > 0)
                return quote
            failures += 1
            self._on_failure(idx, symbol)

        if failures == 0:
            logger.error(f"没有数据源支持该品种：{symbol}")
        else:
            logger.error(f"所有金价数据源均不可用：{symbol}")
        return None

    def _on_success(self, idx: int, *, promote: bool) -> None:
        name = self._providers[idx].provider_name
        self._fail_counts[name] = 0
        if not promote:
            return
        if idx < self._current_index:
            logger.info(f"金价数据源已恢复: {name}")
        self._current_index = idx

    def _on_failure(self, idx: int, symbol: str) -> None:
        provider = self._providers[idx]
        name = provider.provider_name
        self._fail_counts[name] = self._fail_counts.get(name, 0) + 1
        count = self._fail_counts[name]
        logger.warning(f"{name} 获取 {symbol} 失败（连续失败 {count} 次）")
        if count >= _MAX_FAILURES_BEFORE_SWITCH and idx == self._current_index:
            self._current_index = (self._current_index + 1) % len(self._providers)
            logger.warning(
                f"金价数据源已切换: {name} → "
                f"{self._providers[self._current_index].provider_name}"
            )
