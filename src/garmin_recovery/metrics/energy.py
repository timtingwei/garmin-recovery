"""热量与体重（纯函数）。公式见 docs/specs/nutrition-weight.md「减重分析」和
docs/specs/deficit-streak.md（消耗口径、统一口径、连续达成）。"""

from __future__ import annotations

import math
from collections.abc import Sequence

KCAL_PER_KG = 7700
DEFAULT_KCAL_PER_STEP = 0.04
STEPS_PER_MINUTE = 100
MIN_COMPLETE_DAYS = 7
K_MIN, K_MAX = 0.80, 1.20
FLOOR_FEMALE, FLOOR_OTHER = 1200, 1500
MIN_DAY_FRACTION = 0.9


def ema(values: Sequence[float | None], alpha: float = 0.25) -> list[float | None]:
    """体重趋势线：按间隔天数修正的指数平均（docs/specs/weight-fix.md 第 2 节）。

    values 按天对齐，None 表示当天没有称重。
    公式：trend_0 = 第一次称重；
          trend_i = trend_{i−1} + α_i × (w_i − trend_{i−1})，
          α_i = 1 − (1 − α)^Δd_i，Δd_i = 本次与上一次称重相隔的天数（≥ 1），α = 0.25。
    每天都称时 α_i = α，与普通指数平均相同；隔 n 天称一次时相当于中间每天都看到了这次的读数，
    滞后按天数计而不是按称重次数计。没有称重的天沿用前一天的趋势值；第一次称重之前为 None。
    参考：指数平滑（Brown 1956）；The Hacker's Diet（J. Walker）的体重趋势线。
    """
    out: list[float | None] = []
    trend: float | None = None
    last = 0
    for i, v in enumerate(values):
        if v is not None:
            if trend is None:
                trend = v
            else:
                a_i = 1 - (1 - alpha) ** (i - last)
                trend = trend + a_i * (v - trend)
            last = i
        out.append(trend)
    return out


MIN_RATE_SPAN_DAYS = 4


def weekly_rate(points: Sequence[tuple[int, float]]) -> float | None:
    """称重的每周变化速度（kg/周），docs/specs/weight-fix.md 第 4 节。

    points = [(天序号, 体重)]，天序号为相对某天的整数天数。
    公式：最小二乘斜率 b = Σ (x − x̄)(y − ȳ) ÷ Σ (x − x̄)²，每周速度 = b × 7。
    少于 2 次称重，或首末称重相隔 < 4 天 → None。
    """
    if len(points) < 2:
        return None
    xs = [float(x) for x, _ in points]
    if max(xs) - min(xs) < MIN_RATE_SPAN_DAYS:
        return None
    ys = [y for _, y in points]
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    sxx = sum((x - mx) ** 2 for x in xs)
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True))
    return sxy / sxx * 7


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
    floor = _floor(sex)
    if kcal < floor:
        return floor, True
    return int(kcal), False


def target_deficit(weekly_rate_kg: float) -> float:
    """每天的目标热量缺口 D = 每周目标减重 × 7700 / 7（0.5 kg/周 → 550 kcal）。"""
    return weekly_rate_kg * KCAL_PER_KG / 7


def projected_burn(
    burn_so_far: float | None,
    avg_burn: float | None,
    avg_exercise: float | None,
    exercise_today: float,
    k: float,
    eat_back_pct: int,
    *,
    is_today: bool,
) -> float | None:
    """预计全天消耗 P = N + X（docs/specs/deficit-streak.md 1.2）。

    S = burn_so_far（修正后消耗 S'；今天为截至目前），B = avg_burn，Ē = avg_exercise，
    E = exercise_today，r = eat_back_pct / 100：
        今天        N = k × max(B − Ē, S − E)     （S 为 None 时 N = k × (B − Ē)）
        过去的日子  N = k × (S − E)                （S 为 None → P = None）
        计入的运动  X = Ē + r × (E − Ē)            （r = 1 → E；r = 0 → Ē；双向生效）
    没有 14 天消耗数据（B 或 Ē 为 None）时 X = E；今天 N = k × S（S 也为 None → None），
    过去的日子 N 不变。
    """
    s, e = burn_so_far, exercise_today
    if avg_burn is None or avg_exercise is None:
        return None if s is None else k * (s if is_today else s - e) + e
    x = avg_exercise + eat_back_pct / 100 * (e - avg_exercise)
    if not is_today:
        return None if s is None else k * (s - e) + x
    base = avg_burn - avg_exercise
    return k * (base if s is None else max(base, s - e)) + x


def daily_budget(
    projected: float | None, weekly_rate_kg: float, sex: str | None
) -> tuple[int | None, bool]:
    """今日可吃额度，返回 (额度, 是否触发安全下限)。

    额度 = max(安全下限, round(P − D))，D = 每周目标减重 × 7700 / 7；
    安全下限：女性（sex = FEMALE，不区分大小写）1200，其他 1500；正好等于下限不算触发。
    P 为 None → (None, False)。
    """
    if projected is None:
        return None, False
    kcal = round(projected - target_deficit(weekly_rate_kg))
    floor = _floor(sex)
    if kcal < floor:
        return floor, True
    return int(kcal), False


def _floor(sex: str | None) -> int:
    return FLOOR_FEMALE if (sex or "").upper() == "FEMALE" else FLOOR_OTHER


def deficit_met(
    projected: float | None, intake: float | None, complete: bool, weekly_rate_kg: float
) -> bool:
    """某天是否达到缺口目标（1.4）：记录完整 且 P 不为 None 且 P − 摄入 ≥ D（等于也算）。

    D = 每周目标减重 × 7700 / 7；intake 为 None（没有饮食记录）→ False。
    """
    if not complete or projected is None or intake is None:
        return False
    return projected - intake >= target_deficit(weekly_rate_kg) - 1e-9


def streak(met: Sequence[bool | None]) -> int:
    """连续达成天数 = 从序列末尾往前数连续 True 的个数。

    序列按日期升序，最后一项为昨天；None = 跳过（不中断也不累计），False 中断。
    """
    n = 0
    for m in reversed(met):
        if m is None:
            continue
        if not m:
            break
        n += 1
    return n


def best_streak(met: Sequence[bool | None]) -> int:
    """历史最长连续达成 = max(各段连续 True 的长度)；None 跳过，False 中断。"""
    best = cur = 0
    for m in met:
        if m is None:
            continue
        cur = cur + 1 if m else 0
        best = max(best, cur)
    return best


def bmr_mifflin(
    weight_kg: float | None, height_cm: float | None, age: int | None, sex: str | None
) -> float | None:
    """公式基础代谢 F（Mifflin-St Jeor，kcal/天）。

        女        F = 10 × 体重kg + 6.25 × 身高cm − 5 × 年龄 − 161
        男        F = 10 × 体重kg + 6.25 × 身高cm − 5 × 年龄 + 5
        其他/未知 F = 10 × 体重kg + 6.25 × 身高cm − 5 × 年龄 − 78（男女平均）
    sex 不区分大小写；体重、身高、年龄任一缺失 → None。
    参考：Mifflin MD et al. (1990) A new predictive equation for resting energy expenditure
    in healthy individuals. Am J Clin Nutr 51:241–247
    """
    if weight_kg is None or height_cm is None or age is None:
        return None
    base = 10 * weight_kg + 6.25 * height_cm - 5 * age
    sx = (sex or "").upper()
    return base + (-161 if sx == "FEMALE" else 5 if sx == "MALE" else -78)


def day_fraction(garmin_bmr: float | None, ref_bmr: float | None) -> float | None:
    """当天完整度 f = min(1, 当天 Garmin bmr ÷ 参考 bmr b_ref)。

    b_ref = 当天之前 14 天里步数不为空的日子的 Garmin bmr 中位数（由调用方计算）；
    任一为 None 或 ref ≤ 0 → None。
    """
    if garmin_bmr is None or ref_bmr is None or ref_bmr <= 0:
        return None
    return min(1.0, garmin_bmr / ref_bmr)


def adjusted_burn(
    active_kcal: float | None,
    steps: int | None,
    bmr: float | None,
    fraction: float | None,
    *,
    is_today: bool,
) -> float | None:
    """修正后全天消耗 S' = active_kcal + bmr × f（docs/specs/deficit-streak.md 0.3）。

    bmr 为调用方选好的公式值 F 或 Garmin 参考值。步数为空（0 不算空）、active / bmr / f
    任一为空 → None；过去的日子 f < 0.9 也 → None（只拿到部分数据）；今天 f < 0.9 照常计算。
    """
    if steps is None or active_kcal is None or bmr is None or fraction is None:
        return None
    if not is_today and fraction < MIN_DAY_FRACTION - 1e-9:
        return None
    return active_kcal + bmr * fraction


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
