"""审查修复第 1 轮第 2 条：校准除以 0（docs/specs/nutrition-weight.md「审查修复第 1 轮」）。

energy-simple（docs/specs/energy-simple.md 3）删除了 calibration()：它的纯函数用例已删除，
W̄ ≤ 0 → no_watch_data 的用例见 tests/test_energy_simple_metrics.py；这里只保留 report 层不抛异常。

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
    linear_weights,
    log_days,
    nutrition_store,
    report_energy,
    set_burn,
)
from webworld import D, World, make_world

LOSS = 500 / KCAL_PER_KG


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


# deficit-streak 重写：Garmin bmr 为负 → day_fraction 为 None → S' 为 None（没有消耗数据）。
# energy-simple 重写（1.2、4.1）：校正系数 c 的原因改为 insufficient_logs / no_watch_data 等；
# 这里 D−28 起才有饮食记录，窗口 [开始日 + 14, 周一 − 1] 只有 10 天 → insufficient_logs；
# 两者都是 c = 1。
NO_BURN_REASONS = ("insufficient_logs", "no_watch_data")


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
