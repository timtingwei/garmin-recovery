"""审查修复第 1 轮第 2 条：校准除以 0（docs/specs/nutrition-weight.md「审查修复第 1 轮」）。

校准区间内 Garmin 平均消耗 ≤ 0 时不启用校准，返回 (1.0, "calibration_no_burn")，页面正常显示；
建议摄入在 14 天平均消耗 ≤ 0 时视为没有消耗数据（suggested_kcal 为 null）。
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from nutritionworld import (
    KCAL_PER_KG,
    days_back,
    energy_json,
    energy_mod,
    linear_weights,
    log_days,
    nutrition_store,
    report_energy,
    set_burn,
)
from webworld import D, World, make_world

N = 28
LOSS = 500 / KCAL_PER_KG


def trend(start: float = 80.0) -> list[float | None]:
    return [start - j * LOSS for j in range(N + 1)]


# ================================================================ metrics.energy.calibration


@pytest.mark.parametrize("burn", [0.0, -10.0])
def test_calibration_zero_burn_full_window(burn: float) -> None:
    k, reason = energy_mod().calibration([2000.0] * N, [burn] * N, trend(), [True] * N)
    assert k == 1.0
    assert reason == "calibration_no_burn"


def test_calibration_zero_burn_in_longest_interval() -> None:
    """最长连续完整区间（第 15–28 天）消耗全为 0；更早的天有消耗但不在区间内。"""
    complete = [not (7 <= i <= 13) for i in range(N)]
    intakes: list[float | None] = [2000.0 if c else None for c in complete]
    burns: list[float | None] = [2500.0] * 14 + [0.0] * 14
    k, reason = energy_mod().calibration(intakes, burns, trend(), complete)
    assert k == 1.0
    assert reason == "calibration_no_burn"


def test_calibration_burns_average_not_positive() -> None:
    burns: list[float | None] = [100.0, -100.0] * (N // 2)
    k, reason = energy_mod().calibration([2000.0] * N, burns, trend(), [True] * N)
    assert k == 1.0
    assert reason == "calibration_no_burn"


# ================================================================ report.energy.energy_day


def zero_burn_world() -> World:
    """A：D−130 … D 的 total_kcal 全为 0；D−28 … D−1 每天摄入 2000；每天早上称重。"""
    w = make_world()
    a = w.a.id
    ns = nutrition_store(w.store)
    set_burn(w.store, a, days_back(130), 0)
    linear_weights(ns, a, D - timedelta(days=120), D - timedelta(days=1), 90.0, -LOSS)
    log_days(ns, a, {d: 2000.0 for d in days_back(28, D - timedelta(days=1))})
    return w


@pytest.fixture
def zworld() -> World:
    return zero_burn_world()


# deficit-streak 重写：Garmin bmr 为负 → day_fraction 为 None → S' 为 None（没有消耗数据），
# 校准拿不到消耗时可能报 calibration_no_burn，也可能报 calibration_insufficient_days；
# 两者都是 k = 1。
NO_BURN_REASONS = ("calibration_no_burn", "calibration_insufficient_days")


def test_energy_day_zero_burn_no_exception(zworld: World) -> None:
    e = report_energy().energy_day(zworld.store, zworld.a.id, D)
    assert e.calibration_reason in NO_BURN_REASONS
    assert e.calibration_k == 1.0
    assert e.suggested_kcal is None
    assert e.ratio is None
    assert e.remaining_kcal is None
    assert e.status == "under"


def test_energy_day_zero_burn_past_day_with_logs(zworld: World) -> None:
    """有饮食记录的过去一天同样不抛异常。"""
    e = report_energy().energy_day(zworld.store, zworld.a.id, D - timedelta(days=1))
    assert e.calibration_reason in NO_BURN_REASONS
    assert e.suggested_kcal is None
    assert e.status == "under"


# ================================================================ API


def test_api_today_zero_burn_200(zworld: World) -> None:
    """deficit-unify 重写（1.1）：今天 S' 为 None 时 Ĉ = k × (M + Ā + E)，M 不为 None（公式基础代谢
    或 Garmin 参考值）→ 有额度（原来为 null）；接口不报错。"""
    e = energy_json(zworld, zworld.alice())
    assert e["suggested_kcal"] is not None
    assert e["remaining_kcal"] == pytest.approx(e["suggested_kcal"])
    assert e["status"] == "under"


def test_api_food_zero_burn_200(zworld: World) -> None:
    """过去的日子 C = k × S' = None → 额度 null；今天见上一条（deficit-unify 重写）。"""
    c: Any = zworld.alice()
    for day in (D, D - timedelta(days=1)):
        r = c.get("/api/food", params={"date": day.isoformat()})
        assert r.status_code == 200, r.text
        if day == D:
            assert r.json()["energy"]["suggested_kcal"] is not None
        else:
            assert r.json()["energy"]["suggested_kcal"] is None
