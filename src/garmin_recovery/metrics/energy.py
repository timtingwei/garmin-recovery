"""热量与体重（纯函数）。公式见 docs/specs/nutrition-weight.md「减重分析」。"""

from __future__ import annotations

from collections.abc import Sequence

KCAL_PER_KG = 7700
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
    avg_burn: float, k: float, weekly_rate_kg: float, sex: str | None
) -> tuple[int, bool]:
    """建议摄入，返回 (kcal, 是否触发安全下限)。

    公式：建议 = round(k × 平均消耗 − 每周目标减重 × 7700 / 7)
    安全下限：女性（sex = FEMALE，不区分大小写）1200，其他 1500；
    低于下限时返回下限，正好等于下限不算触发。
    """
    kcal = round(k * avg_burn - weekly_rate_kg * KCAL_PER_KG / 7)
    floor = FLOOR_FEMALE if (sex or "").upper() == "FEMALE" else FLOOR_OTHER
    if kcal < floor:
        return floor, True
    return int(kcal), False
