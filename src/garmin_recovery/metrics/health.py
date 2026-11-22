"""每周健康习惯分与训练负荷比（纯函数）。规格：docs/specs/deficit-health.md「PR B」。

健康习惯分（0–100）= 睡眠 50（睡够了 30 + 规律 20）+ 锻炼 50（负荷达标 30 + 运动量底线 20）。
运动量参考 WHO 身体活动指南（每周 150 分钟中等强度，1 分钟高强度 ≈ 2 分钟中等强度）。
"""

from __future__ import annotations

import statistics
from collections.abc import Mapping, Sequence
from typing import Any

MIN_DAYS = 4
REGULAR_FULL_MIN, REGULAR_ZERO_MIN = 30.0, 90.0
WHO_MINUTES = 150.0
LOAD_MIN_DAYS = 14


def _r1(v: float | None) -> float | None:
    return None if v is None else round(v, 1)


def sleep_enough_score(
    slept_hours: Sequence[float | None], need_hours: Sequence[float | None]
) -> float | None:
    """睡够了（0–30）= 30 × 平均(min(1, 当晚睡眠 / 当晚睡眠需求))。

    只取睡眠和需求都有值（需求 > 0）的晚上；这样的晚上 < 4 → None。
    """
    ratios = [
        min(1.0, s / n)
        for s, n in zip(slept_hours, need_hours, strict=True)
        if s is not None and n is not None and n > 0
    ]
    if len(ratios) < MIN_DAYS:
        return None
    return 30.0 * sum(ratios) / len(ratios)


def sleep_regular_score(onset_minutes: Sequence[float | None]) -> float | None:
    """规律（0–20）：入睡时间的总体标准差 σ（分钟），σ ≤ 30 → 20，σ ≥ 90 → 0，中间线性：
    20 × (90 − σ) / 60。

    入睡时间用"距当地 12:00 的分钟数" = (时 × 60 + 分 − 720) mod 1440，
    这样 23:00（660）和次日 01:00（780）相差 120 分钟，不会被午夜切开。有值 < 4 → None。
    """
    vals = [float(v) for v in onset_minutes if v is not None]
    if len(vals) < MIN_DAYS:
        return None
    sd = statistics.pstdev(vals)
    if sd <= REGULAR_FULL_MIN:
        return 20.0
    if sd >= REGULAR_ZERO_MIN:
        return 0.0
    return 20.0 * (REGULAR_ZERO_MIN - sd) / (REGULAR_ZERO_MIN - REGULAR_FULL_MIN)


def strain_fit(strain: float | None, target: tuple[float, float] | None) -> float | None:
    """单日负荷达标分（0–1），target = 当天按恢复分给出的建议区间 (低, 高)：

    区间内 = 1；低于下限 = max(0, 负荷 / 低)；高于上限 = max(0.5, 1 − (负荷 − 高) / 6)
    （练多了有风险，但扣得比偷懒少）。负荷或区间为 None → None。
    """
    if strain is None or target is None:
        return None
    low, high = target
    if strain < low:
        return max(0.0, strain / low) if low > 0 else 1.0
    if strain > high:
        return max(0.5, 1.0 - (strain - high) / 6.0)
    return 1.0


def strain_fit_score(fits: Sequence[float | None]) -> float | None:
    """负荷达标（0–30）= 30 × 平均(单日达标分)，忽略 None；没有任何值 → None。"""
    vals = [f for f in fits if f is not None]
    if not vals:
        return None
    return 30.0 * sum(vals) / len(vals)


def equivalent_minutes(zone_seconds: Mapping[int, float]) -> float:
    """等效中等强度分钟 = (2、3 区秒数 + 2 × 4、5 区秒数) / 60；1 区不计入。"""
    moderate = sum(zone_seconds.get(z, 0.0) or 0.0 for z in (2, 3))
    vigorous = sum(zone_seconds.get(z, 0.0) or 0.0 for z in (4, 5))
    return (moderate + 2.0 * vigorous) / 60.0


def volume_score(equiv_minutes: float) -> float:
    """运动量底线（0–20）= 20 × min(1, 等效分钟 / 150)。"""
    return 20.0 * min(1.0, max(0.0, equiv_minutes) / WHO_MINUTES)


def health_score(
    sleep_enough: float | None,
    sleep_regular: float | None,
    strain_fit: float | None,
    volume: float | None,
) -> dict[str, Any]:
    """组合四个小项：sleep = 睡够了 + 规律，exercise = 负荷达标 + 运动量，total = sleep + exercise。

    任一加数为 None 时和为 None；小项各自保留 1 位小数，和用未取整的值求和后再保留 1 位。
    """

    def add(a: float | None, b: float | None) -> float | None:
        return None if a is None or b is None else a + b

    sleep = add(sleep_enough, sleep_regular)
    exercise = add(strain_fit, volume)
    return {
        "total": _r1(add(sleep, exercise)),
        "sleep": _r1(sleep),
        "exercise": _r1(exercise),
        "parts": {
            "sleep_enough": _r1(sleep_enough),
            "sleep_regular": _r1(sleep_regular),
            "strain_fit": _r1(strain_fit),
            "volume": _r1(volume),
        },
    }


def load_ratio(last7: Sequence[float | None], last28: Sequence[float | None]) -> float | None:
    """训练负荷比 = 最近 7 天平均负荷 / 最近 28 天平均负荷（都忽略 None），保留 2 位小数。

    28 天里有负荷的日子 < 14、7 天里没有负荷、或 28 天平均为 0 → None。
    > 1.5 表示最近加量较猛（急性 / 慢性负荷比，Gabbett 2016）。
    """
    v7 = [v for v in last7 if v is not None]
    v28 = [v for v in last28 if v is not None]
    if len(v28) < LOAD_MIN_DAYS or not v7:
        return None
    avg28 = sum(v28) / len(v28)
    if avg28 <= 0:
        return None
    return round((sum(v7) / len(v7)) / avg28, 2)
