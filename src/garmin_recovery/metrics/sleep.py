"""睡眠需求与睡眠表现（纯函数）。公式见 docs/specs/metrics.md 第 4 节。"""

from __future__ import annotations

from collections.abc import Sequence

STRAIN_BONUS_FROM = 10.0
STRAIN_BONUS_MAX_H = 0.75
DEBT_SHARE = 1 / 3
DEBT_CAP_H = 1.0


def sleep_need_hours(
    base_hours: float, strain_today: float | None, last_nights_hours: Sequence[float | None]
) -> float:
    """今晚需要的睡眠小时数。

    公式：
        负荷加成 = max(0, (负荷 − 10) / 11) × 0.75 小时（负荷为 None 时为 0）
        睡眠债   = min(1, Σ max(0, 基础需求 − 当晚实际睡眠) / 3)，缺失的晚上忽略
        需求     = 基础需求 + 负荷加成 + 睡眠债
    这是本项目自定的启发式规则（没有对应文献），系数见 docs/specs/metrics.md。
    """
    bonus = 0.0
    if strain_today is not None:
        bonus = max(0.0, (strain_today - STRAIN_BONUS_FROM) / 11.0) * STRAIN_BONUS_MAX_H
    debt = sum(max(0.0, base_hours - h) for h in last_nights_hours if h is not None)
    return base_hours + bonus + min(DEBT_CAP_H, debt * DEBT_SHARE)


def sleep_performance(actual_hours: float | None, need_hours: float) -> float | None:
    """睡眠表现 = 实际睡眠 / 需求，上限 1.0；无睡眠数据时为 None。"""
    if actual_hours is None or need_hours <= 0:
        return None
    return min(1.0, actual_hours / need_hours)
