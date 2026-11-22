"""热量与体重（纯函数）。公式见 docs/specs/nutrition-weight.md「减重分析」。"""

from __future__ import annotations

import math
from collections.abc import Sequence

KCAL_PER_KG = 7700
DEFAULT_KCAL_PER_STEP = 0.04
STEPS_PER_MINUTE = 100
MIN_COMPLETE_DAYS = 7
K_MIN, K_MAX = 0.80, 1.20
FLOOR_FEMALE, FLOOR_OTHER = 1200, 1500


def ema(values: Sequence[float | None], alpha: float = 0.25) -> list[float | None]:
    """体重趋势线：指数移动平均。

    公式：trend_0 = 第一个有值的称重；
          trend_i = trend_{i−1} + α × (w_i − trend_{i−1})，α = 0.25（≈ 7 天平均）。
    没有称重的天（None）沿用前一天的趋势值；第一个称重之前为 None。
    """
    out: list[float | None] = []
    trend: float | None = None
    for v in values:
        if v is not None:
            trend = v if trend is None else trend + alpha * (v - trend)
        out.append(trend)
    return out


def calibration(
    intakes: Sequence[float | None],
    burns: Sequence[float | None],
    trend_kg: Sequence[float | None],
    complete: Sequence[bool],
    min_days: int = 14,
) -> tuple[float, str | None]:
    """用实际体重变化校准 Garmin 的消耗估算，返回 (k, 未启用原因)。

    序列按天对齐（最近 28 天，最后一项是今天之前的最后一天）；
    trend_kg 多一项，trend_kg[0] 是窗口开始前一天。
    取最长的一段"连续记录完整"的区间 [a, b]（长度相同时取较近的一段）：
        体重变化     = trend_kg[b+1] − trend_kg[a]
        实际隐含消耗 = (Σ 摄入 − 体重变化 × 7700) / 天数
        k            = clamp(实际隐含消耗 / 区间内 Garmin 平均消耗, 0.80, 1.20)
    区间长度 < min_days → (1.0, "calibration_insufficient_days")；
    区间开始前一天或最后一天的趋势值为 None → (1.0, "calibration_no_trend")；
    区间内 Garmin 平均消耗 ≤ 0 → (1.0, "calibration_no_burn")。
    """
    n = len(intakes)
    if len(burns) != n or len(complete) != n or len(trend_kg) != n + 1:
        raise ValueError("trend_kg must have len(intakes) + 1 items; other sequences len(intakes)")
    best: tuple[int, int] | None = None
    i = 0
    while i < n:
        if not complete[i]:
            i += 1
            continue
        j = i
        while j + 1 < n and complete[j + 1]:
            j += 1
        if best is None or j - i >= best[1] - best[0]:
            best = (i, j)
        i = j + 1
    if best is None or best[1] - best[0] + 1 < min_days:
        return 1.0, "calibration_insufficient_days"
    a, b = best
    start, end = trend_kg[a], trend_kg[b + 1]
    if start is None or end is None:
        return 1.0, "calibration_no_trend"
    days = b - a + 1
    intake = [v for v in intakes[a : b + 1] if v is not None]
    burn = [v for v in burns[a : b + 1] if v is not None]
    if len(intake) < days or not burn:
        return 1.0, "calibration_insufficient_days"
    avg_burn = sum(burn) / len(burn)
    if avg_burn <= 0:  # Garmin 消耗为 0（数据缺失）时无法校准
        return 1.0, "calibration_no_burn"
    implied = (sum(intake) - (end - start) * KCAL_PER_KG) / days
    k = implied / avg_burn
    return max(K_MIN, min(K_MAX, k)), None


def suggested_intake(
    avg_burn: float,
    k: float,
    weekly_rate_kg: float,
    sex: str | None,
    *,
    extra_exercise_kcal: float = 0.0,
    eat_back_pct: int = 0,
) -> tuple[int, bool]:
    """建议摄入，返回 (kcal, 是否触发安全下限)。

    公式：建议 = round(k × 平均消耗 − 每周目标减重 × 7700 / 7 + 吃回比例 × 额外运动消耗)
    额外运动消耗 X = max(0, 今天运动消耗 − 平时运动消耗)，由调用方计算；
    吃回比例 = eat_back_pct / 100。
    安全下限（在加上吃回之后兜底）：女性（sex = FEMALE，不区分大小写）1200，其他 1500；
    低于下限时返回下限，正好等于下限不算触发。
    """
    kcal = round(
        k * avg_burn - target_deficit(weekly_rate_kg) + eat_back_pct / 100 * extra_exercise_kcal
    )
    floor = FLOOR_FEMALE if (sex or "").upper() == "FEMALE" else FLOOR_OTHER
    if kcal < floor:
        return floor, True
    return int(kcal), False


def target_deficit(weekly_rate_kg: float) -> float:
    """每天的目标热量缺口 D = 每周目标减重 × 7700 / 7（0.5 kg/周 → 550 kcal）。"""
    return weekly_rate_kg * KCAL_PER_KG / 7


def projected_burn(
    burn_so_far: float | None,
    avg_burn: float,
    avg_exercise: float,
    exercise_today: float,
    k: float,
) -> float:
    """今天的预计全天消耗 P = max(截至目前的消耗（没有时为 0）, k × (B − Ē) + E)。

    B = 过去 14 天平均全天消耗，Ē = 过去 14 天平均运动消耗，E = 今天运动消耗，k = 体重校准系数。
    白天 Garmin 的消耗只算到当前时刻，所以用"平时不含运动的消耗 + 今天的运动"估算全天。
    """
    return max(burn_so_far or 0.0, k * (avg_burn - avg_exercise) + exercise_today)


def walk_equivalent(kcal: float, kcal_per_step: float | None) -> tuple[int, int]:
    """把还差的缺口换算成走路：步数 = ceil(kcal / 每步消耗)，分钟 = ceil(步数 / 100)。

    每步消耗 = 过去 14 天活动消耗合计 / 步数合计；为 None 或 ≤ 0 时用 0.04 kcal/步。
    kcal ≤ 0 时返回 (0, 0)。
    """
    if kcal <= 0:
        return 0, 0
    ok = kcal_per_step is not None and kcal_per_step > 0
    per = kcal_per_step if ok and kcal_per_step is not None else DEFAULT_KCAL_PER_STEP
    steps = math.ceil(round(kcal / per, 6))
    return steps, math.ceil(steps / STEPS_PER_MINUTE)


def eta_days(
    trend_kg: float | None,
    target_kg: float | None,
    avg_deficit: float | None,
    complete_days: int,
) -> tuple[int | None, str | None]:
    """预计达成目标体重的天数，返回 (天数, 原因)。

    天数 = ceil((趋势体重 − 目标体重) × 7700 / 平均每天缺口)
    判断顺序：没有目标或趋势 → (None, "no_goal")；剩余 ≤ 0 → (0, "goal_reached")；
    完整日 < 7 → (None, "insufficient_days")；平均缺口 ≤ 0 → (None, "not_losing")。
    """
    if trend_kg is None or target_kg is None:
        return None, "no_goal"
    remaining = trend_kg - target_kg
    if remaining <= 0:
        return 0, "goal_reached"
    if complete_days < MIN_COMPLETE_DAYS or avg_deficit is None:
        return None, "insufficient_days"
    if avg_deficit <= 0:
        return None, "not_losing"
    return math.ceil(round(remaining * KCAL_PER_KG / avg_deficit, 9)), None
