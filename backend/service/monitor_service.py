import time

from mapper.price_mapper import MARKET_TICKS_RETENTION_DAYS, PriceMapper
from models.advice import AdviceStatus
from models.market import MarketTick
from service.advice.advice_engine import AdviceEngine, ComputedAdvice
from service.history_import_service import init_historical_data
from service.macro_service import MacroService
from service.market_context_service import MarketContextService
from service.notification_service import NotificationService
from service.price_service import PriceService
from service.runtime_status_service import get_runtime_status
from service.send_gate import GateDecision, SendGate
from service.system_settings_service import SystemSettingsService
from service.triggers import (
    AdviceTrigger,
    DailyDigestTrigger,
    FollowupTrigger,
    ReopenGapTrigger,
    TickContext,
    TriggerOutcome,
    TriggerRegistry,
    VolatilityTrigger,
)
from utils.currency_utils import FX_SYMBOL
from utils.due_timer import DueTimer
from utils.logger import cleanup_old_logs, get_logger
from utils.market_session import SendPolicy
from utils.time_utils import now

#: 配置热更新间隔（秒）
SETTINGS_REFRESH_SECONDS = 60.0
#: 建议回访价格回填间隔（秒）。回访档位是 T+1/T+7/T+30，小时级完全够用；
#: 真正的到期判定是按「建议发出时间 + N 天」算的，所以间隔大小不影响正确性。
REVIEW_REFRESH_SECONDS = 3600.0
#: 日志清理间隔（秒）
LOG_CLEANUP_SECONDS = 86400.0
#: 数据库统计信息刷新间隔（秒）。表持续增长后 sqlite_stat1 会过期，
#: 规划器可能挑错索引（实测同一查询 0.34ms 与 62ms 的差别）。
DB_OPTIMIZE_SECONDS = 86400.0
#: 买入后 T+n 复盘的检查间隔（秒）。触发条件按「买入日期 + N 天」判定，
#: 所以间隔大小不影响是否会漏 —— 只影响最迟多久被发现。
FOLLOWUP_REVIEW_SECONDS = 3600.0
#: 比价快照的采样间隔（秒）。
#:
#: 为什么不跟主巡检一样 10 秒：金银比、美元指数、VIX 这类量在 5 分钟内
#: 几乎不动，而 10 秒采样会让快照表从 288 条/天涨到 8.6 万条/天（30 倍），
#: 却换不来任何判断精度的提升。
CONTEXT_REFRESH_SECONDS = 300.0
#: 宏观序列的刷新间隔（秒）。
#:
#: 四个源的节奏都远慢于 1 小时（上期所/FRED 是 T+1、COT 周度），所以真正的
#: 节流在 `MacroService` 里按「库里最新一天」判断；这里定 1 小时只是保证
#: 收盘后能在一小时内拿到当日数据。
MACRO_REFRESH_SECONDS = 3600.0


class MonitorService:
    def __init__(self):
        self.logger = get_logger("GoldPriceMonitor")
        self.settings = SystemSettingsService()
        self.price_mapper = PriceMapper()
        self.price_service = PriceService()
        # 跨品种比价：复用同一个 PriceMapper，避免二次建表与日线自愈
        self.market_context = MarketContextService(
            price_service=self.price_service, price_mapper=self.price_mapper
        )
        # 宏观序列：上期所 / FRED / COT / ETF
        self.macro = MacroService(price_mapper=self.price_mapper)
        self.notification_service = NotificationService()
        # 规则在 signals / strategies，LLM 只负责措辞
        self.advice_engine = AdviceEngine()
        self.send_gate = SendGate()
        # 通知触发器：谁动了才发；评估逻辑在 triggers/，本类只做闸门与投递
        self.advice_trigger = AdviceTrigger(self.advice_engine)
        self.followup_trigger = FollowupTrigger(
            self.advice_engine, self.price_mapper, FOLLOWUP_REVIEW_SECONDS
        )
        self.volatility_trigger = VolatilityTrigger(self.settings)
        self.digest_trigger = DailyDigestTrigger(
            self.settings, self.price_mapper, self.advice_engine.portfolio_mapper
        )
        self.reopen_gap_trigger = ReopenGapTrigger(
            self.settings, self.price_mapper, self.advice_engine.portfolio_mapper
        )
        self.trigger_registry = TriggerRegistry(
            [
                self.advice_trigger,
                self.followup_trigger,
                self.volatility_trigger,
                self.digest_trigger,
                self.reopen_gap_trigger,
            ]
        )
        self.check_count = 0
        self.alert_count = 0
        self._last_suppressed: str | None = None
        # 运行状态采集（替代原先每 100 轮打日志的做法）
        self.runtime = get_runtime_status()

        # 定时任务统一用 DueTimer，不再各自维护 _last_xxx 时间戳
        self._settings_timer = DueTimer("设置刷新", SETTINGS_REFRESH_SECONDS)
        self._review_timer = DueTimer("回访价格回填", REVIEW_REFRESH_SECONDS)
        self._cleanup_timer = DueTimer("日志清理", LOG_CLEANUP_SECONDS)
        self._optimize_timer = DueTimer("统计信息刷新", DB_OPTIMIZE_SECONDS)
        self._context_timer = DueTimer("比价快照", CONTEXT_REFRESH_SECONDS)
        self._macro_timer = DueTimer("宏观序列", MACRO_REFRESH_SECONDS)

        self._refresh_settings()

    def _refresh_settings(self) -> None:
        monitor_config = self.settings.get_monitor_config()
        self.main_symbol = monitor_config.get("main_symbol", "gds_AUTD")
        self.monitor_symbols = monitor_config.get(
            "monitor_symbols", ["gds_AUTD", "hf_XAU"]
        )
        # 巡检顺带取汇率：与金价同一次批量请求，零额外开销，
        # 且保证「折算用的汇率」与「金价」是同一时刻的数
        self.fetch_symbols = [
            *self.monitor_symbols,
            *([FX_SYMBOL] if FX_SYMBOL not in self.monitor_symbols else []),
        ]
        self.check_interval = monitor_config.get("check_interval", 10)

        ai_config = self.settings.get_ai_config()
        self.ai_check_interval_minutes = ai_config.get("check_interval_minutes", 5)
        self.advice_trigger.set_interval(self.ai_check_interval_minutes * 60)

        self._settings_timer.mark(now())

    def run(self) -> None:
        self._print_banner()
        self._init_historical_data()
        self._init_modules()
        self._show_db_status()
        self.runtime.record_startup(
            check_interval=self.check_interval, monitor_symbols=self.monitor_symbols
        )

        self.logger.info("=" * 50)
        self.logger.info("开始实时监控...\n")

        while True:
            try:
                self._tick()
            except KeyboardInterrupt:
                self.logger.info("\n程序被用户中断")
                break
            except Exception as e:
                self.logger.error(f"主循环发生错误：{e}", exc_info=e)
                self.runtime.record_error(f"{type(e).__name__}: {e}")

            time.sleep(self.check_interval)

    def _print_banner(self) -> None:
        self.logger.info("=" * 50)
        self.logger.info("黄金价格智能监控系统启动")
        self.logger.info("=" * 50)

    def _init_historical_data(self) -> None:
        self.logger.info("正在初始化历史数据...")
        init_historical_data()

    def _init_modules(self) -> None:
        self.logger.info(
            f"监控配置 main_symbol={self.main_symbol} "
            f"symbols={','.join(self.monitor_symbols)} "
            f"check_interval={self.check_interval}s "
            f"ai_interval={self.ai_check_interval_minutes}min"
        )

    def _show_db_status(self) -> None:
        try:
            db_count = self.price_mapper.get_record_count(self.main_symbol)
            self.logger.info(f"历史记录数 symbol={self.main_symbol} count={db_count}")
        except Exception as e:
            self.logger.error(f"启动时查询历史记录数失败 symbol={self.main_symbol}: {e}", exc_info=e)

    def _tick(self) -> None:
        started = time.monotonic()
        events_before = self.alert_count

        self._refresh_settings_if_needed()
        # 比价快照不依赖主品种：主品种抓价失败时它照样该采样，
        # 否则「主源抖动 → 比价断档」会变成一条查不出来的数据空洞。
        self._refresh_context_if_due()
        self._refresh_macro_if_due()

        prices_data = self.price_service.fetch_all_gold_prices(self.fetch_symbols)

        main_symbol_data = prices_data.get(self.main_symbol)
        if not main_symbol_data:
            self.logger.warning(
                f"主品种价格缺失，跳过本轮 symbol={self.main_symbol}"
            )
            self.check_count += 1
            self.runtime.record_tick(
                ok=False,
                latency_ms=(time.monotonic() - started) * 1000,
                detail="main_price_missing",
            )
            return

        current_price = main_symbol_data["price"]
        self.logger.debug(
            f"tick 价格 symbol={self.main_symbol} price={current_price} "
            f"intl={prices_data.get('hf_XAU', {}).get('price')}"
        )

        self._save_prices(prices_data, current_price)

        # 时段闸门：每个巡检周期只判断一次
        decision = self.send_gate.policy_decision()
        if not decision.allowed:
            self._note_suppressed("建议", decision.reason, decision.detail)
        # 全部触发器统一走 registry 评估（异常隔离在 registry 内，单触发器
        # 失败不影响其余触发器与本 tick 的后续步骤）
        outcome = self.trigger_registry.evaluate_all(
            self._tick_context(prices_data, decision, current_price)
        )
        self._handle_outcome(outcome, decision)
        self._refresh_reviews_if_due()
        self._cleanup_logs()
        self._optimize_databases()

        self.check_count += 1
        self.runtime.record_tick(
            ok=True,
            latency_ms=(time.monotonic() - started) * 1000,
            price=current_price,
            events=self.alert_count - events_before,
        )

    def _save_prices(self, prices_data: dict, current_price: float) -> None:
        """一轮巡检的多品种点位一次事务落库（含行情快照）。

        原来是每个品种各开连接各提交一次（实测 17.5ms/tick，两次提交的
        fsync 各付一遍）；合并后一次提交，且顺带更新日线聚合。

        快照（`market_ticks`）与价格同事务、同时间戳：成交量与持仓量必须和
        价格是同一时刻的数，否则量比、持仓变化会拿两个时点做除法。
        """
        items = [(self.main_symbol, current_price)]
        london_data = prices_data.get("hf_XAU")
        if london_data:
            items.append(("hf_XAU", london_data["price"]))
        # 汇率不进快照表：它每 5 分钟落一次 exchange_rate_history 就够了，
        # 10 秒一条会让 market_ticks 白涨 8,640 行/天，而汇率在 10 秒尺度上几乎不动。
        ticks = [
            MarketTick.from_mapping(symbol, data)
            for symbol, data in prices_data.items()
            if data and data.get("price") and symbol != FX_SYMBOL
        ]
        self.price_mapper.save_prices(items, ticks=ticks)

    # ==================== 建议 ====================

    def _tick_context(
        self,
        prices_data: dict,
        decision: GateDecision,
        current_price: float | None = None,
    ) -> TickContext:
        london = prices_data.get("hf_XAU") or {}
        market_symbol, valuation_note = self._market_view(prices_data, decision)
        if market_symbol:
            # INTL_ONLY：SGE 价格冻结，口径价切到国际金折算价
            market_price = float(london["converted_cny_price"])
        elif current_price is not None:
            market_price = current_price
        else:
            main = prices_data.get(self.main_symbol) or {}
            market_price = float(main.get("price") or 0.0)
        return TickContext(
            at=now(),
            decision=decision,
            prices_data=prices_data,
            main_symbol=self.main_symbol,
            market_symbol=market_symbol,
            market_price=market_price,
            london_cny=london.get("converted_cny_price"),
            london_usd=london.get("price"),
            valuation_note=valuation_note,
        )

    def _advise(
        self, prices_data: dict, current_price: float, decision: GateDecision
    ) -> None:
        """生成建议并按闸门决定是否推送。

        兼容入口（测试用）：生产路径已统一走 `trigger_registry.evaluate_all`
        （见 `_tick`）。评估逻辑在 `AdviceTrigger`，这里只做闸门与分发。
        """
        # 时段闸门：休市静默 —— 不生成建议、也不调用 AI
        if not decision.allowed:
            self._note_suppressed("建议", decision.reason, decision.detail)
            return
        outcome = self.advice_trigger.evaluate(
            self._tick_context(prices_data, decision, current_price)
        )
        self._handle_outcome(outcome, decision)

    @staticmethod
    def _market_view(
        prices_data: dict, decision: GateDecision
    ) -> tuple[str | None, str]:
        """决定本轮建议的行情口径。

        INTL_ONLY（SGE 休市、国际金开市）且有国际金折算价时，建议的指标与
        估值价来自国际金（主体仍是 SGE 品种），消息中注明可能有计算误差。
        返回 `(口径品种, 估值说明)`；正常时段返回 `(None, "")`。
        """
        if decision.policy is not SendPolicy.INTL_ONLY:
            return None, ""
        london = prices_data.get("hf_XAU") or {}
        if not london.get("converted_cny_price"):
            return None, ""
        return "hf_XAU", "休市期间以国际金折算价估算，可能与国内开盘价存在偏差"

    def _suppress(self, computed: ComputedAdvice, reason: str, detail: str) -> None:
        """被抑制的建议也落库（标记 suppressed），这样「当时为什么没发」以后查得到"""
        self.advice_engine.save(
            computed, status=AdviceStatus.SUPPRESSED.value, suppressed_reason=reason
        )
        self._note_suppressed("推送", reason, detail)

    # ==================== 买入后 T+n 复盘 ====================

    def _run_followups(self, prices_data: dict, decision: GateDecision) -> None:
        """为到点的买入生成复盘建议（T+1 / T+7 / T+30）。

        兼容入口（测试用）：生产路径已统一走 `trigger_registry.evaluate_all`。
        """
        outcome = self.followup_trigger.evaluate(
            self._tick_context(prices_data, decision)
        )
        self._handle_outcome(outcome, decision)

    # ==================== 事件执行（终审闸门 + 落库 + 投递） ====================

    def _handle_outcome(
        self, outcome: TriggerOutcome, decision: GateDecision
    ) -> None:
        """触发器产出的候选事件统一过终审闸门，再落库 / 投递。"""
        for sup in outcome.suppressed:
            if sup.computed is not None:
                self._suppress(sup.computed, sup.reason, sup.detail)
            else:
                self._note_suppressed(sup.source, sup.reason, sup.detail)

        for ev in outcome.events:
            send_decision = self.send_gate.review(
                decision,
                key=ev.dedup_key,
                price=ev.price_basis,
                urgency=ev.urgency,
                cooldown_minutes=ev.cooldown_minutes,
            )
            if not send_decision.allowed:
                if ev.computed is not None and ev.save_suppressed:
                    self._suppress(
                        ev.computed, send_decision.reason, send_decision.detail
                    )
                else:
                    self.logger.debug(
                        f"事件被闸门拦下 kind={ev.kind} reason={send_decision.reason} "
                        f"detail={send_decision.detail}"
                    )
                continue

            if ev.computed is not None:
                record = self.advice_engine.save(ev.computed)
                if self.notification_service.send_advice(
                    record, ev.current_price, extra_info=ev.extra_info or None
                ):
                    self.alert_count += 1
                    self._clear_suppressed()
                    self.logger.info(
                        f"建议已投递 kind={ev.kind} advice_id={record.id} "
                        f"action={record.action.value} price={ev.current_price}"
                    )
                else:
                    # 投递失败：把刚才落库的记录改为 suppressed ——
                    # has_review 与 last_pushed 都跳过 suppressed 记录，
                    # 复盘会在下个追补窗口自动重试，建议节流基准自动回退。
                    if self.advice_engine.advice_mapper.update_status(
                        record.id,
                        AdviceStatus.SUPPRESSED.value,
                        suppressed_reason="send_failed",
                    ):
                        self.logger.warning(
                            f"建议投递失败（无渠道成功），已回滚为待重试 "
                            f"advice_id={record.id} action={record.action.value}"
                        )
                    else:
                        self.logger.warning(
                            f"建议投递失败（无渠道成功），回滚失败 "
                            f"advice_id={record.id} action={record.action.value}"
                        )
            elif ev.notification is not None:
                if self.notification_service.send(ev.notification):
                    self.alert_count += 1
                    self._clear_suppressed()
                else:
                    self.logger.warning(
                        f"通知投递失败（无渠道成功） kind={ev.kind} "
                        f"dedup_key={ev.dedup_key}"
                    )

    def _refresh_reviews_if_due(self) -> None:
        """定期回填 T+1/T+7/T+30 的回访价格。

        这是「建议准不准」这组数据能否**自动**积累的关键 —— 在此之前只能靠手动调
        `/advice/reviews/refresh`，实际上就没人会去调。

        刻意放在时段闸门之外：回填读的是历史价格，与当前是否休市无关，
        周末/节假日反而正是补齐回访的好时机。
        """
        at = now()
        if not self._review_timer.is_due(at):
            return
        self._review_timer.mark(at)
        try:
            result = self.advice_engine.refresh_reviews(at)
        except Exception as exc:
            self.logger.error(f"回访价格回填失败：{exc}", exc_info=exc)
            return
        if result["filled"] or result["skipped"]:
            self.logger.info(
                f"回访价格回填：检查 {result['checked']} 条，"
                f"成功 {result['filled']} 条，缺价跳过 {result['skipped']} 条"
            )

    def _refresh_context_if_due(self) -> None:
        """定期采集跨品种比价（金银比 / 内外溢价 / 期现基差 / DXY / VIX…）。

        失败只记日志：比价是背景信息，不该因为它挂了就中断主巡检。
        """
        at = now()
        if not self._context_timer.is_due(at):
            return
        self._context_timer.mark(at)
        try:
            ctx = self.market_context.refresh(at)
        except Exception as exc:  # noqa: BLE001
            self.logger.warning(f"比价快照采集失败：{exc}")
            return
        if ctx is None:
            return
        self.logger.debug(
            f"比价快照 金银比={ctx.gold_silver_ratio} 内外溢价={ctx.premium_pct}% "
            f"基差={ctx.basis_usd} 持仓={ctx.shfe_oi}"
        )

    def _refresh_macro_if_due(self) -> None:
        """定期刷新宏观序列（上期所 / FRED / COT / ETF）。

        真正的节流在 `MacroService` 里按「库里最新一天」判断，这里只管到点。
        失败只记日志：宏观是背景信息，不该中断主巡检。
        """
        at = now()
        if not self._macro_timer.is_due(at):
            return
        self._macro_timer.mark(at)
        try:
            self.macro.refresh(at)
        except Exception as exc:  # noqa: BLE001
            self.logger.warning(f"宏观序列刷新失败：{exc}")

    def _refresh_settings_if_needed(self) -> None:
        at = now()
        if not self._settings_timer.is_due(at):
            return
        self._settings_timer.mark(at)
        self._refresh_settings()

    def _note_suppressed(self, source: str, reason: str, detail: str) -> None:
        """记录被抑制的原因。

        同一原因只在首次记 INFO，重复时降为 DEBUG —— 静默期可能持续整个周末，
        否则日志会被刷屏，真正的原因反而看不见。
        """
        signature = f"{source}:{reason}"
        if self._last_suppressed == signature:
            self.logger.debug(
                f"持续抑制 source={source} reason={reason} detail={detail}"
            )
            return
        self._last_suppressed = signature
        self.logger.info(f"通知已抑制 source={source} reason={reason} detail={detail}")

    def _clear_suppressed(self) -> None:
        self._last_suppressed = None

    def _cleanup_logs(self) -> None:
        at = now()
        if not self._cleanup_timer.is_due(at):
            return
        self._cleanup_timer.mark(at)
        log_config = self.settings.get_log_config()
        keep_days = log_config.get("keep_days", 30) if log_config else 30
        cleanup_old_logs(keep_days)
        self._prune_market_ticks()

    def _prune_market_ticks(self) -> None:
        """裁剪过期行情快照。

        挂在日志清理同一个日级定时器里：两者都是「每天一次、删旧数据」的
        同类事务，再开一个定时器只会多一个可能忘记 mark 的状态。
        """
        try:
            removed = self.price_mapper.prune_market_ticks()
        except Exception as exc:  # noqa: BLE001
            self.logger.warning(f"行情快照裁剪失败：{exc}")
            return
        if removed:
            self.logger.info(
                f"行情快照裁剪：删除 {removed} 行"
                f"（保留 {MARKET_TICKS_RETENTION_DAYS} 天）"
            )
        try:
            dropped = self.market_context.prune()
        except Exception as exc:  # noqa: BLE001
            self.logger.warning(f"比价快照裁剪失败：{exc}")
            return
        if dropped:
            self.logger.info(f"比价快照裁剪：删除 {dropped} 行")

    def _optimize_databases(self) -> None:
        """每日刷新一次 SQLite 统计信息（`PRAGMA optimize`，必要时才真正 ANALYZE）。

        表一直在长，但 `sqlite_stat1` 只在建表时算过一次。统计信息一旦偏离实际，
        规划器就会挑错索引 —— 实测同一句 30 万行表的统计查询，选对索引 0.34ms、
        选错 62ms。这里挂在巡检循环里，顺带把三张会持续增长的表都刷一遍。
        """
        at = now()
        if not self._optimize_timer.is_due(at):
            return
        self._optimize_timer.mark(at)
        for mapper, name in (
            (self.price_mapper, "prices"),
            (self.advice_engine.advice_mapper, "advice"),
            (self.advice_engine.portfolio_mapper, "portfolio"),
        ):
            try:
                mapper.optimize()
            except Exception as exc:  # noqa: BLE001
                self.logger.warning(f"刷新 {name} 查询统计信息失败：{exc}")
        self.logger.info("数据库统计信息刷新完成")
