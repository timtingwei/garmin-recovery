"""热量与体重（纯函数）。公式见 docs/specs/nutrition-weight.md「减重分析」和
docs/specs/deficit-streak.md（消耗口径、连续达成）、docs/specs/deficit-unify.md（统一缺口、额度）。"""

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


def target_deficit(weekly_rate_kg: float) -> float:
    """每天的目标热量缺口 D = 每周目标减重 × 7700 / 7（0.5 kg/周 → 550 kcal）。"""
    return weekly_rate_kg * KCAL_PER_KG / 7


def projected_burn_today(
    s_prime: float | None,
    bmr: float | None,
    fraction: float | None,
    exercise: float,
    avg_nonex_active: float | None,
    k: float,
) -> float | None:
    """今天的预计全天消耗 Ĉ（docs/specs/deficit-unify.md 1.1）。

    M = bmr（当天全天基础代谢），f = fraction（None 按 1），E = exercise，
    Ā = avg_nonex_active（None 按 0）：
        已发生的非运动活动  a = max(0, S' − M × f − E)
        预计全天消耗        Ĉ = k × (M + a + (1 − f) × Ā + E)
    S' 为 None（今天步数为空）时 Ĉ = k × (M + Ā + E)；M 为 None → None。
    含义：基础代谢按全天算，非运动活动 = 已发生的 + 剩下时间按平时速度补，运动只算已经做的。
    """
    if bmr is None:
        return None
    abar = avg_nonex_active or 0.0
    if s_prime is None:
        return k * (bmr + abar + exercise)
    f = 1.0 if fraction is None else fraction
    a = max(0.0, s_prime - bmr * f - exercise)
    return k * (bmr + a + (1 - f) * abar + exercise)


def deficit(burn: float | None, intake: float | None) -> float | None:
    """统一缺口（deficit-unify 1.2）：缺口 = C − 摄入（正数 = 有缺口）。

    C = 校准后全天消耗（过去的日子 k × S'，今天 Ĉ）；任一为 None → None。
    """
    if burn is None or intake is None:
        return None
    return burn - intake


def budget(
    burn: float | None,
    exercise: float,
    usual_exercise: float | None,
    k: float,
    weekly_rate_kg: float,
    eat_back_pct: int,
    sex: str | None,
) -> tuple[int | None, int | None, bool]:
    """可吃额度，返回 (Q, Q₀, 是否触发安全下限)（deficit-unify 第 2 节）。

        多做的运动  X⁺ = max(0, E − Ē)             （Ē 为 None → 0）
        原始额度    Q₀ = round(C − D − (1 − r) × k × X⁺)
        额度        Q  = max(安全下限, Q₀)
    C = burn（已乘 k；今天为 Ĉ），D = 每周目标减重 × 7700 / 7，r = eat_back_pct / 100。
    安全下限：女性（sex = FEMALE，不区分大小写）1200，其他 1500；Q₀ 正好等于下限不算触发。
    由此 摄入 ≤ Q₀ ⇔ 缺口 ≥ D + (1 − r) × k × X⁺ ≥ D。burn 为 None → (None, None, False)。
    """
    if burn is None:
        return None, None, False
    q0 = round(
        burn
        - target_deficit(weekly_rate_kg)
        - (1 - eat_back_pct / 100) * k * extra_exercise(exercise, usual_exercise)
    )
    floor = _floor(sex)
    if q0 < floor:
        return floor, int(q0), True
    return int(q0), int(q0), False


def extra_exercise(exercise: float, usual_exercise: float | None) -> float:
    """多做的运动 X⁺ = max(0, E − Ē)；Ē 为 None → 0。"""
    return 0.0 if usual_exercise is None else max(0.0, exercise - usual_exercise)


def _floor(sex: str | None) -> int:
    return FLOOR_FEMALE if (sex or "").upper() == "FEMALE" else FLOOR_OTHER


def streak(met: Sequence[bool | str | None]) -> int:
    """连续达成天数 = 从序列末尾往前数连续 True 的个数。

    序列按日期升序，最后一项为昨天；None = 跳过（不中断也不累计），False 中断；
    "pending"（数据还没同步完，deficit-unify 3.2）按 True 计。
    """
    n = 0
    for m in reversed(met):
        if m is None:
            continue
        if not m:
            break
        n += 1
    return n


def best_streak(met: Sequence[bool | str | None]) -> int:
    """历史最长连续达成 = max(各段连续 True 的长度)。

    None 跳过，False 中断，"pending" 按 True 计。
    """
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
