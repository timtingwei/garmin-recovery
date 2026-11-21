"""负荷 0–21（纯函数）。公式见 docs/specs/metrics.md 第 3 节。"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

HRR_THRESHOLD = 0.40  # ADR-006
MAX_GAP_MIN = 5.0
TRIMP_REF = 1900.0  # ADR-006
MAX_STRAIN = 21.0
COEF = {"male": (0.64, 1.92), "female": (0.86, 1.67)}


@dataclass(frozen=True)
class Strain:
    score: float | None
    trimp: float
    reason: str | None
    activity_scores: dict[str, float] = field(default_factory=dict)
    other_score: float | None = None


def max_hr(
    profile_max: int | None,
    activity_maxes: Sequence[int | None],
    birth_year: int | None,
    today: date,
) -> int | None:
    """最大心率：用户设置 → 过去 365 天运动的最大心率 → Tanaka 公式 208 − 0.7 × 年龄。

    调用方负责只传过去 365 天（含当天）的运动最大心率。年龄 = 当天年份 − 出生年份，结果四舍五入。
    参考：Tanaka H, Monahan KD, Seals DR (2001). Age-predicted maximal heart rate revisited. JACC.
    """
    if profile_max:
        return int(profile_max)
    observed = [m for m in activity_maxes if m]
    if observed:
        return int(max(observed))
    if birth_year:
        return math.floor(208 - 0.7 * (today.year - birth_year) + 0.5)  # 四舍五入（half-up）
    return None


def strain_score(trimp: float) -> float:
    """负荷 = min(21, round(21 · ln(1 + TRIMP) / ln(1 + 1900), 1))（基准见 ADR-006）。"""
    return min(MAX_STRAIN, round(MAX_STRAIN * math.log1p(trimp) / math.log1p(TRIMP_REF), 1))


def strain(
    samples: Sequence[tuple[datetime, int]],
    resting_hr: float | None,
    max_hr: int | None,
    sex: str | None,
    activities: Sequence[tuple[str, datetime, float]],
) -> Strain:
    """当天负荷，基于 Banister TRIMP（训练冲量）。

    公式：
        HRr  = clamp((心率 − 静息心率) / (最大心率 − 静息心率), 0, 1)
        Δt_i = 到当天下一个采样点的分钟数，上限 5；最后一个点 Δt = 0
        TRIMP = Σ Δt_i · HRr_i · a · e^(b·HRr_i)，只累加 HRr_i ≥ 0.40 的点（ADR-006）
                男（或未知）a=0.64 b=1.92；女 a=0.86 b=1.67
        负荷  = min(21, round(21 · ln(1+TRIMP) / ln(1+1900), 1))
    拆分：落在运动 [开始, 开始+时长) 内的点计入该运动（重叠时归属开始最早的运动），
        运动贡献 = 负荷 × 运动TRIMP / 总TRIMP（保留 1 位小数），日常 = 负荷 − Σ 运动贡献；
        总 TRIMP 为 0 时全部为 0。
    参考：Banister EW (1991). Modeling elite athletic performance（TRIMP）。
    """
    if not samples:
        return Strain(None, 0.0, "no_hr_samples")
    if resting_hr is None:
        return Strain(None, 0.0, "no_resting_hr")
    if not max_hr or max_hr <= resting_hr:
        return Strain(None, 0.0, "no_max_hr")

    a, b = COEF["female"] if (sex or "").upper() == "FEMALE" else COEF["male"]
    acts = sorted(activities, key=lambda x: x[1])
    windows = [(aid, start, start + timedelta(seconds=dur)) for aid, start, dur in acts]
    pts = sorted(samples, key=lambda p: p[0])

    total = 0.0
    per_act: dict[str, float] = {aid: 0.0 for aid, _, _ in windows}
    for i, (ts, bpm) in enumerate(pts):
        dt = 0.0
        if i + 1 < len(pts):
            dt = min(MAX_GAP_MIN, (pts[i + 1][0] - ts).total_seconds() / 60.0)
        hrr = max(0.0, min(1.0, (bpm - resting_hr) / (max_hr - resting_hr)))
        if hrr < HRR_THRESHOLD or dt <= 0:
            continue
        t = dt * hrr * a * math.exp(b * hrr)
        total += t
        for aid, start, end in windows:
            if start <= ts < end:
                per_act[aid] += t
                break

    score = strain_score(total)
    if total <= 0:
        return Strain(score, 0.0, None, {aid: 0.0 for aid in per_act}, 0.0)
    act_scores = {aid: round(score * t / total, 1) for aid, t in per_act.items()}
    other = round(score - sum(act_scores.values()), 1)
    return Strain(score, total, None, act_scores, other)
