"""热量与体重（纯函数）。公式见 docs/specs/nutrition-weight.md「减重分析」和
docs/specs/deficit-streak.md（消耗口径、连续达成）、docs/specs/deficit-unify.md（统一缺口、额度）。"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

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


C_MIN, C_MAX = 0.70, 1.30
NEED_LOGGED, NEED_WEIGH_INS, NEED_SPAN = 14, 4, 14


def _slope(points: Sequence[tuple[int, float]]) -> float | None:
    """最小二乘斜率 b = Σ (x − x̄)(y − ȳ) ÷ Σ (x − x̄)²（x = 天序号，y = kg）。

    少于 2 点或 x 全相同 → None。
    """
    if len(points) < 2:
        return None
    xs = [float(x) for x, _ in points]
    ys = [y for _, y in points]
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx == 0:
        return None
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True)) / sxx


def _enough_weigh_ins(weigh_ins: Sequence[tuple[int, float]]) -> str | None:
    if len(weigh_ins) < NEED_WEIGH_INS:
        return "insufficient_weigh_ins"
    xs = [x for x, _ in weigh_ins]
    if max(xs) - min(xs) < NEED_SPAN:
        return "insufficient_span"
    return None


def correction(
    intakes: Sequence[float],
    burns: Sequence[float],
    weigh_ins: Sequence[tuple[int, float]],
) -> tuple[float, str | None, dict[str, Any]]:
    """手表消耗的校正系数 c（docs/specs/energy-simple.md 1.2、1.3），返回 (c, 原因, 明细)。

    intakes = 窗口内记全日子的摄入；burns = 窗口内手表消耗 W（不为 None 的日子）；
    weigh_ins = [(天序号, kg)] 窗口内的有效称重（已排除可疑称重）。
        平均摄入      Ī = mean(intakes)
        体重速度      b = 有效称重对日期的最小二乘斜率（kg/天）
        实际消耗      T = Ī − b × 7700
        手表平均消耗  W̄ = mean(burns)
        c             = clamp(T ÷ W̄, 0.70, 1.30)
    启用条件（按顺序判断，不满足时 c = 1）：记全 ≥ 14 天（insufficient_logs）、
    有效称重 ≥ 4 次（insufficient_weigh_ins）、首末称重相隔 ≥ 14 天（insufficient_span）、
    W̄ 有值且 > 0（no_watch_data）。明细里能算的项照常给出，算不出的为 None；
    clamped 只在 T ÷ W̄ 严格超出 [0.70, 1.30] 时为 True。
    参考：能量平衡法估计总消耗（Hall KD 2008, Int J Obes 32:573–576，7700 kcal/kg 近似）。
    """
    avg_intake = sum(intakes) / len(intakes) if intakes else None
    b = _slope(weigh_ins)
    implied = None if avg_intake is None or b is None else avg_intake - b * KCAL_PER_KG
    avg_watch = sum(burns) / len(burns) if burns else None
    ratio = None if implied is None or avg_watch is None or avg_watch <= 0 else implied / avg_watch
    detail: dict[str, Any] = {
        "avg_intake": avg_intake,
        "intake_days": len(intakes),
        "rate_kg_per_day": b,
        "implied_burn": implied,
        "avg_watch": avg_watch,
        "watch_days": len(burns),
        "raw_ratio": ratio,
        "clamped": ratio is not None and not C_MIN <= ratio <= C_MAX,
    }
    reason: str | None = None
    if len(intakes) < NEED_LOGGED:
        reason = "insufficient_logs"
    else:
        reason = _enough_weigh_ins(weigh_ins)
    if reason is None and (avg_watch is None or avg_watch <= 0):
        reason = "no_watch_data"
    if reason is not None or ratio is None:
        detail["clamped"] = False if reason is not None else detail["clamped"]
        return 1.0, reason or "no_watch_data", detail
    return max(C_MIN, min(C_MAX, ratio)), None, detail


def eta_by_weight(
    remaining_kg: float | None,
    weigh_ins: Sequence[tuple[int, float]],
    plan_rate_kg: float,
) -> tuple[int | None, str | None, str]:
    """预计达成天数（energy-simple 第 2 节），返回 (天数, 原因, 模式)。

    实际模式（有效称重 ≥ 4 次且首末相隔 ≥ 14 天）：
        v = 有效称重的最小二乘斜率 × 7（kg/周），天数 = ceil(R ÷ (−v ÷ 7))
        v ≥ 0 → (None, not_losing)
    计划模式（称重不够）：天数 = ceil(R ÷ (每周目标 ÷ 7))，原因 plan；每周目标 ≤ 0 → 天数 None
    R 为 None → (None, no_goal)；R ≤ 0 → (0, goal_reached)。
    """
    mode = "plan" if _enough_weigh_ins(weigh_ins) else "actual"
    if remaining_kg is None:
        return None, "no_goal", mode
    if remaining_kg <= 0:
        return 0, "goal_reached", mode
    if mode == "plan":
        if plan_rate_kg <= 0:
            return None, "plan", mode
        return math.ceil(round(remaining_kg / (plan_rate_kg / 7), 9)), "plan", mode
    b = _slope(weigh_ins)
    if b is None or b >= 0:
        return None, "not_losing", mode
    return math.ceil(round(remaining_kg / -b, 9)), None, mode
