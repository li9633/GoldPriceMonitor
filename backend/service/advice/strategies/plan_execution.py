"""计划执行策略：有进行中的购买计划时，判断「这一批该不该买 / 该不该止盈」。

优先级最高 —— 用户已经定好了计划，系统要做的是帮他执行，而不是另起炉灶。

两类目标型计划的判断全部来自 `PlanGoal`（`service.plan_goal` 算好的事实），
这里只负责把事实映射成动作与措辞，不重复推导数字。
"""

from models.advice import AdviceAction, AdviceDraft, AdviceKind, Signal
from service.advice.context import AdviceContext
from service.advice.signals import has
from service.advice.strategies.common import (
    DraftBase,
    confidence_from,
    market_context_text,
    price_band_around,
)
from service.plan_goal import GOAL_ACCUMULATE


def build(ctx: AdviceContext, signals: list[Signal]) -> AdviceDraft:
    state = ctx.active_plan
    assert state is not None  # 由 dispatch 保证

    base: DraftBase = {
        "kind": AdviceKind.PLAN_EXECUTION,
        "symbol": ctx.symbol,
        "signals": signals,
        "evidence": ctx.to_evidence(),
        "confidence": confidence_from(signals),
    }

    if has(signals, "no_market_data"):
        return AdviceDraft(
            action=AdviceAction.WAIT,
            rationale="缺少行情数据，无法判断本批是否适合买入，建议等数据恢复后再执行计划",
            **base,
        )

    if state.progress.goal_type != GOAL_ACCUMULATE:
        return _build_goal(ctx, signals, base)

    if has(signals, "position_ratio_high"):
        return AdviceDraft(
            action=AdviceAction.HOLD,
            rationale=(
                f"{market_context_text(ctx)}。持仓市值已占总可投资金 "
                f"{ctx.position_ratio_pct():.0f}%，仓位偏重，本批建议暂缓执行计划"
            ),
            **base,
        )

    if not state.due_by_interval() and not state.due_by_drop(ctx.current_price):
        policy = state.trigger_policy
        if policy.get("type") == "interval":
            due_hint = (
                f"距上次买入 {state.days_since_last_lot} 天，"
                f"未到 {policy.get('days')} 天的间隔"
                if state.days_since_last_lot is not None
                else "尚未开始建仓"
            )
        elif policy.get("type") == "drop_pct":
            due_hint = (
                f"现价 ¥{ctx.current_price:.2f} 尚未较上次买入价 "
                f"¥{state.last_lot_price:.2f} 回落 {policy.get('pct')}%"
                if state.last_lot_price
                else "尚未开始建仓"
            )
        else:
            due_hint = "计划未设置触发条件"
        return AdviceDraft(
            action=AdviceAction.WAIT,
            rationale=f"{market_context_text(ctx)}。{due_hint}，本批不急于买入",
            **base,
        )

    grams = state.next_tranche_grams()
    low, high = price_band_around(ctx.current_price)
    progress = state.progress
    trigger = state.trigger_policy
    if trigger.get("type") == "drop_pct" and state.last_lot_price:
        reason = (
            f"现价 ¥{ctx.current_price:.2f} 较上次买入价 ¥{state.last_lot_price:.2f} "
            f"已回落，达到 {trigger.get('pct')}% 的补仓条件"
        )
    elif trigger.get("type") == "interval":
        reason = (
            f"距上次买入已 {state.days_since_last_lot} 天，达到 "
            f"{trigger.get('days')} 天的间隔"
            if state.days_since_last_lot is not None
            else "计划尚未开始建仓"
        )
    else:
        reason = "计划本批已到点"

    return AdviceDraft(
        action=AdviceAction.BUY_PARTIAL,
        target_grams=grams,
        price_band_low=low,
        price_band_high=high,
        rationale=(
            f"{reason}。{market_context_text(ctx)}。"
            f"建议按计划买入约 {grams}g，完成后进度 "
            f"{progress.filled_grams + grams:.1f}/{progress.target_grams:.0f}g"
        ),
        **base,
    )


def _build_goal(
    ctx: AdviceContext, signals: list[Signal], base: DraftBase
) -> AdviceDraft:
    """目标型计划：摊薄成本 / 收益目标 —— 只按 `PlanGoal` 的结论出动作"""
    state = ctx.active_plan
    assert state is not None
    goal = state.goal

    if goal is None:
        return AdviceDraft(
            action=AdviceAction.WAIT,
            rationale="缺少行情或持仓数据，暂时无法评估计划目标，等数据恢复后再提示",
            **base,
        )

    context = market_context_text(ctx)

    if goal.status == "no_position":
        return AdviceDraft(action=AdviceAction.WAIT, rationale=goal.headline, **base)

    if goal.status == "done":
        if goal.action == AdviceAction.TAKE_PROFIT.value:
            low, high = price_band_around(ctx.current_price)
            return AdviceDraft(
                action=AdviceAction.TAKE_PROFIT,
                target_grams=round(ctx.position.total_grams, 4) or None,
                price_band_low=low,
                price_band_high=high,
                rationale=f"{goal.headline}。{context}",
                **base,
            )
        return AdviceDraft(action=AdviceAction.HOLD, rationale=goal.headline, **base)

    if goal.status == "expired":
        return AdviceDraft(action=AdviceAction.WAIT, rationale=goal.headline, **base)

    if goal.action == AdviceAction.BUY_PARTIAL.value:
        if has(signals, "position_ratio_high"):
            return AdviceDraft(
                action=AdviceAction.HOLD,
                rationale=(
                    f"{goal.headline}。但持仓市值已占总可投资金 "
                    f"{ctx.position_ratio_pct():.0f}%，仓位偏重，建议暂缓补仓"
                ),
                **base,
            )
        low, high = price_band_around(ctx.current_price)
        grams = goal.required_grams or 0.0
        tail = "（预算不足，已按预算给出可买克数）" if goal.budget_shortfall else ""
        return AdviceDraft(
            action=AdviceAction.BUY_PARTIAL,
            target_grams=grams or None,
            price_band_low=low,
            price_band_high=high,
            rationale=f"{goal.headline}。{context}。建议补仓约 {grams:.2f}g{tail}",
            **base,
        )

    if goal.action == AdviceAction.ADD.value:
        return AdviceDraft(
            action=AdviceAction.ADD,
            rationale=f"{goal.headline}。{context}",
            **base,
        )

    return AdviceDraft(
        action=AdviceAction.WAIT,
        rationale=f"{goal.headline}。{context}",
        **base,
    )
