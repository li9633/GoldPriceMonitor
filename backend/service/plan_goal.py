"""目标型计划的评估 —— 纯函数，不碰数据库，便于单测。

两类计划共用这里的事实计算：

- `avg_cost`：把持仓均价摊薄到目标价，还差多少克 / 多少钱；
- `return_target`：持仓收益率达到目标（目标价 = 均价 × (1 + r)），
  以及按历史日线估计的「同类窗口达标占比」。

算术（克数、金额、百分比、概率）全部在这里算好，策略与通知只复用 `headline`，
不再自己推导数字 —— 否则同一条计划在不同入口会出现两套口径。
"""

from datetime import date

from models.portfolio import PlanGoal

GOAL_ACCUMULATE = "accumulate"
GOAL_AVG_COST = "avg_cost"
GOAL_RETURN_TARGET = "return_target"

GOAL_TYPES = (GOAL_ACCUMULATE, GOAL_AVG_COST, GOAL_RETURN_TARGET)

#: 历史概率至少要有这么多个窗口才展示（太少会把噪声当结论）
MIN_PROBABILITY_SAMPLES = 20
#: 没有截止日时，按 90 天窗口估计
DEFAULT_PROBABILITY_HORIZON_DAYS = 90


def _money(value: float) -> str:
    return f"¥{value:,.0f}"


def evaluate_avg_cost(
    *,
    held_grams: float,
    current_avg_cost: float,
    current_price: float,
    target_avg_price: float,
    budget_remaining: float | None = None,
) -> PlanGoal:
    """摊薄成本：现价低于目标均价时，算出需要补的克数与资金。

    预算不够时**不拒绝执行**，而是给出「这些钱最多能摊到多少」——
    用户需要知道现实可达的位置，而不是一个无法完成的数字。
    """
    target = float(target_avg_price)

    if held_grams <= 0 or current_avg_cost <= 0:
        return PlanGoal(
            goal_type=GOAL_AVG_COST,
            status="no_position",
            action="WAIT",
            headline=f"摊薄到 ¥{target:.2f}：当前还没有持仓，先记一笔买入才能计算补仓克数",
            target_avg_price=target,
        )

    if current_avg_cost <= target:
        return PlanGoal(
            goal_type=GOAL_AVG_COST,
            status="done",
            action="HOLD",
            headline=(
                f"摊薄到 ¥{target:.2f}：当前均价 ¥{current_avg_cost:.2f} 已达标，无需补仓"
            ),
            target_avg_price=target,
        )

    if current_price <= 0 or current_price >= target:
        return PlanGoal(
            goal_type=GOAL_AVG_COST,
            status="waiting",
            action="WAIT",
            headline=(
                f"摊薄到 ¥{target:.2f}：现价 ¥{current_price:.2f} 未低于目标均价，"
                "此时补仓反而抬高成本，先等回落"
            ),
            target_avg_price=target,
        )

    required_grams = held_grams * (current_avg_cost - target) / (target - current_price)
    required_capital = required_grams * current_price
    achievable = target
    shortfall: float | None = None

    if budget_remaining is not None and budget_remaining < required_capital:
        if budget_remaining <= 0:
            return PlanGoal(
                goal_type=GOAL_AVG_COST,
                status="waiting",
                action="WAIT",
                headline=(
                    f"摊薄到 ¥{target:.2f}：计划预算已用完，"
                    f"当前均价 ¥{current_avg_cost:.2f}，暂无法继续摊薄"
                ),
                target_avg_price=target,
            )
        shortfall = required_capital - budget_remaining
        required_grams = budget_remaining / current_price
        required_capital = budget_remaining
        achievable = (
            held_grams * current_avg_cost + required_capital
        ) / (held_grams + required_grams)
        headline = (
            f"摊薄到 ¥{target:.2f}：现价 ¥{current_price:.2f}，"
            f"预算 {_money(budget_remaining)} 只能买入 {required_grams:.2f}g，"
            f"均价可摊到 ¥{achievable:.2f}"
        )
    else:
        headline = (
            f"摊薄到 ¥{target:.2f}：现价 ¥{current_price:.2f}，"
            f"还需买入 {required_grams:.2f}g / 约 {_money(required_capital)}"
        )

    return PlanGoal(
        goal_type=GOAL_AVG_COST,
        status="actionable",
        action="BUY_PARTIAL",
        headline=headline,
        target_avg_price=target,
        required_grams=round(required_grams, 4),
        required_capital=round(required_capital, 2),
        achievable_avg_price=round(achievable, 2),
        budget_shortfall=None if shortfall is None else round(shortfall, 2),
    )


def historical_achieve_probability(
    closes: list[float],
    horizon_days: int,
    required_rise_pct: float,
) -> tuple[float | None, int]:
    """历史同类窗口的达标占比。

    对每个起点，看之后 `horizon_days` 个交易日内的最高价能否达到
    `required_rise_pct` 的涨幅。返回 `(概率%, 样本数)`；样本不足返回 `(None, n)`。

    这是**历史统计，不是预测** —— 展示时必须标明口径，避免被读成承诺。
    """
    if horizon_days <= 0 or required_rise_pct <= 0 or len(closes) <= horizon_days:
        return None, 0

    hits = 0
    total = 0
    for start_idx in range(len(closes) - horizon_days):
        start = closes[start_idx]
        if start <= 0:
            continue
        peak = max(closes[start_idx + 1 : start_idx + horizon_days + 1])
        upside = (peak - start) / start * 100
        total += 1
        if upside >= required_rise_pct:
            hits += 1

    if total < MIN_PROBABILITY_SAMPLES:
        return None, total
    return round(hits / total * 100, 1), total


def evaluate_return_target(
    *,
    held_grams: float,
    current_avg_cost: float,
    current_price: float,
    target_return_pct: float,
    end_date: str | None = None,
    today: date | None = None,
    daily_closes: list[float] | None = None,
    trigger_price: float | None = None,
) -> PlanGoal:
    """收益目标：现价相对持仓均价的收益率，以及距目标价还差多少。"""
    rate = float(target_return_pct)
    label = f"收益目标 {rate:g}%"

    if held_grams <= 0 or current_avg_cost <= 0:
        return PlanGoal(
            goal_type=GOAL_RETURN_TARGET,
            status="no_position",
            action="WAIT",
            headline=f"{label}：当前还没有持仓，先记一笔买入才能计算目标价",
            target_return_pct=rate,
        )

    target_price = current_avg_cost * (1 + rate / 100)
    current_return = (current_price - current_avg_cost) / current_avg_cost * 100
    today = today or date.today()

    days_left: int | None = None
    if end_date:
        try:
            days_left = (date.fromisoformat(str(end_date)) - today).days
        except ValueError:  # pragma: no cover - 写入时已校验
            days_left = None

    required_rise = (
        (target_price - current_price) / current_price * 100 if current_price > 0 else 0.0
    )

    if current_price >= target_price:
        return PlanGoal(
            goal_type=GOAL_RETURN_TARGET,
            status="done",
            action="TAKE_PROFIT",
            headline=(
                f"{label}：现价 ¥{current_price:.2f} 已达到目标价 ¥{target_price:.2f}"
                f"（持仓均价 ¥{current_avg_cost:.2f} +{rate:g}%），可考虑止盈"
            ),
            target_return_pct=rate,
            target_price=round(target_price, 2),
            current_return_pct=round(current_return, 2),
            required_rise_pct=round(required_rise, 2),
            days_left=days_left,
        )

    if days_left is not None and days_left < 0:
        return PlanGoal(
            goal_type=GOAL_RETURN_TARGET,
            status="expired",
            action="WAIT",
            headline=(
                f"{label}：已过计划截止日，当前收益 {current_return:+.1f}%，"
                f"距目标价 ¥{target_price:.2f} 还差 {required_rise:.1f}%"
            ),
            target_return_pct=rate,
            target_price=round(target_price, 2),
            current_return_pct=round(current_return, 2),
            required_rise_pct=round(required_rise, 2),
            days_left=days_left,
        )

    probability, samples = (None, 0)
    if daily_closes:
        horizon = days_left if days_left and days_left > 0 else DEFAULT_PROBABILITY_HORIZON_DAYS
        probability, samples = historical_achieve_probability(
            daily_closes, horizon, required_rise
        )

    horizon_text = (
        f"剩余 {days_left} 天"
        if days_left is not None
        else f"按 {DEFAULT_PROBABILITY_HORIZON_DAYS} 天窗口估算"
    )
    probability_text = (
        f"历史同类窗口达标占比 {probability:.0f}%"
        if probability is not None
        else "历史样本不足，暂不给概率"
    )
    headline = (
        f"{label}：当前 {current_return:+.1f}%，距目标还差 {required_rise:.1f}%，"
        f"{horizon_text}；{probability_text}"
    )

    hit_trigger = bool(trigger_price and current_price <= trigger_price)
    return PlanGoal(
        goal_type=GOAL_RETURN_TARGET,
        status="actionable" if hit_trigger else "waiting",
        action="ADD" if hit_trigger else "HOLD",
        headline=(
            f"{headline}；现价已到补仓触发价 ¥{trigger_price:.2f}"
            if hit_trigger and trigger_price
            else headline
        ),
        target_return_pct=rate,
        target_price=round(target_price, 2),
        current_return_pct=round(current_return, 2),
        required_rise_pct=round(required_rise, 2),
        days_left=days_left,
        probability_pct=probability,
        probability_samples=samples,
        trigger_price=trigger_price,
    )
