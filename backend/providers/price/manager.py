"""金价数据源管理器 —— 优先级链 + 失败切换（对齐汇率 manager 的模式）。

huilvbiao 为主源，新浪为备源。每次调用从当前主源开始逐个尝试：
主源失败立即落到备源，**成功者成为新的当前源**（含单次失败的软漂移；
连续失败 2 次会在循环内主动切换）。备源成功后主源恢复，会自然回切。

三个与「批量」相关的约定：

1. **一次请求尽量拿多个品种**：`fetch_many` 让每个源自己决定怎么批量
   （新浪逗号分隔、huilvbiao 固定三品种快照），而不是上层循环调 `fetch`；
2. **按品种回退**：主源给了 3 个、缺 2 个，缺的那 2 个才去问备源 ——
   不能因为缺 1 个品种就把整批重发给备源；
3. **`supports()` 为 False 的源跳过且不计失败**：huilvbiao 没有 `nf_` 系列，
   把「不支持」算成「失败」会让备源顶替主源，之后连 `gds_` 也改走备源。

另有一处易错点：一轮里最多只切换一次数据源。否则两个源全挂时，第二轮会在
循环内来回切换两次，最后又指回主源，等于「失败了但没换人」。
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
        return self.fetch_many([symbol]).get(symbol)

    def fetch_many(self, symbols: list[str]) -> dict[str, PriceQuote]:
        """批量取报价。返回的字典里只有取到的品种，缺失的不补 None。"""
        remaining = list(dict.fromkeys(symbols))
        results: dict[str, PriceQuote] = {}
        if not remaining:
            return results

        # 顺序在本轮开始时固定：`_on_failure` 会改 `_current_index`，
        # 边循环边重算 idx 会让同一个源在一轮里被访问两次。
        order = [
            (self._current_index + offset) % len(self._providers)
            for offset in range(len(self._providers))
        ]
        failures = 0
        switched = False

        for idx in order:
            if not remaining:
                break
            provider = self._providers[idx]
            supports = getattr(provider, "supports", None)
            batch = [s for s in remaining if supports is None or supports(s)]
            if not batch:
                continue

            try:
                quotes = provider.fetch_many(batch)
            except Exception:  # noqa: BLE001
                logger.exception(
                    f"{provider.provider_name} 批量获取 {len(batch)} 个品种时未预期异常"
                )
                quotes = {}

            delivered = 0
            for symbol in batch:
                quote = quotes.get(symbol)
                if quote is None:
                    failures += 1
                    if self._on_failure(idx, symbol, allow_switch=not switched):
                        switched = True
                    continue
                quote.source = provider.provider_name
                results[symbol] = quote
                remaining.remove(symbol)
                delivered += 1

            if delivered:
                # 只有「真的失败过」才让备源顶替主源；跳过不算失败，
                # 否则查一次 nf_ 品种就会把主源永久降级。
                self._on_success(idx, promote=failures > 0)

        if remaining:
            if failures == 0:
                logger.error(f"没有数据源支持这些品种：{','.join(remaining)}")
            else:
                logger.error(f"所有金价数据源均不可用：{','.join(remaining)}")
        return results

    def _on_success(self, idx: int, *, promote: bool) -> None:
        name = self._providers[idx].provider_name
        self._fail_counts[name] = 0
        if not promote:
            return
        if idx < self._current_index:
            logger.info(f"金价数据源已恢复: {name}")
        self._current_index = idx

    def _on_failure(self, idx: int, symbol: str, *, allow_switch: bool = True) -> bool:
        """记录一次失败；返回本轮是否发生了数据源切换"""
        provider = self._providers[idx]
        name = provider.provider_name
        self._fail_counts[name] = self._fail_counts.get(name, 0) + 1
        count = self._fail_counts[name]
        logger.warning(f"{name} 获取 {symbol} 失败（连续失败 {count} 次）")
        if (
            allow_switch
            and count >= _MAX_FAILURES_BEFORE_SWITCH
            and idx == self._current_index
        ):
            self._current_index = (self._current_index + 1) % len(self._providers)
            logger.warning(
                f"金价数据源已切换: {name} → "
                f"{self._providers[self._current_index].provider_name}"
            )
            return True
        return False
