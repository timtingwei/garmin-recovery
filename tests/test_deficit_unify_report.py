"""deficit-unify PR A：report/energy.py 与 nutrition/store.py（docs/specs/deficit-unify.md
第 1–4 节、「接口定义 / report/energy.py、nutrition/store.py」）。

数据集见 tests/unifyworld.py（以及 streakworld.py、deficitworld.py），全部虚构。
"""

from __future__ import annotations

import math
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest
from deficitworld import (
    PROGRESS_INTAKES,
    TARGET,
    TREND,
    DeficitWorld,
    act,
    linear_burn_world,
    ref_avg,
    ref_days,
    setup_progress,
    stats,
)
from nutritionworld import nutrition_store
from streakworld import StreakWorld
from unifyworld import (
    DW_ABAR,
    DW_C_TODAY,
    DW_Q0_TODAY,
    EX_DAY,
    EX_INTAKE,
    MET_INTAKE,
    SW_ABAR,
    SW_C_PAST,
    SW_C_TODAY,
    SW_C_TODAY_FORMULA,
    SW_M,
    SW_Q0_TODAY,
    ago,
    ds,
    example_world,
    full_day,
    gf,
    lock,
    partial,
    report,
    streak_world,
)
from webworld import TZ_A, D

from garmin_recovery.storage.db import Store

KCAL_PER_KG = 7700
WINDOW = 30


def R() -> Any:
    return report()


def eday(w: Any, day: date, acc: int | None = None, today: date | None = D) -> Any:
    return R().energy_day(w.store, w.a if acc is None else acc, day, today=today)


def cal(w: Any, month: date = D, acc: int | None = None, today: date = D) -> dict[str, Any]:
    out = R().deficit_calendar(w.store, w.a if acc is None else acc, month, today)
    assert isinstance(out, dict), out
    return out


def cal_days(w: Any, acc: int | None = None, today: date = D) -> dict[str, dict[str, Any]]:
    """today 所在月和上个月的月历，按日期索引。"""
    out: dict[str, dict[str, Any]] = {}
    first = today.replace(day=1)
    for month in (first - timedelta(days=1), first):
        out.update({d["day"]: d for d in cal(w, month, acc, today)["days"]})
    return out


def progress(w: Any, today: date = D, acc: int | None = None) -> dict[str, Any]:
    wp = R().weight_progress(w.store, w.a if acc is None else acc, today)
    assert isinstance(wp, dict), wp
    return wp


def explain(w: Any, today: date = D, acc: int | None = None) -> dict[str, Any]:
    ex = progress(w, today, acc)["explain"]
    assert isinstance(ex, dict), ex
    return ex


def trend_points(w: Any, start: date, end: date = D, today: date = D) -> dict[str, Any]:
    body = R().kcal_trend(w.store, w.a, start, end, today)
    return {p["day"]: p for p in body["points"]}


def streak(w: Any, today: date = D, acc: int | None = None) -> dict[str, Any]:
    s = gf(eday(w, today, acc, today), "streak")
    assert isinstance(s, dict), s
    return s


# ================================================================ 1 统一缺口


def test_example_unified_everywhere() -> None:
    """验收「文首例子（Ē = 300，E = 0，非运动 1500，摄入 1350，r = 50%，k = 1）：
    各处缺口都是 150」：
    当天卡片、月历、预计达成 used 列表、热量趋势页。旧口径徽章 / 月历是 300（判达成），
    趋势页 −150。"""
    w = example_world()
    e = eday(w, EX_DAY)
    assert gf(e, "calibration_k") == pytest.approx(1.0)
    assert gf(e, "projected_burn") == pytest.approx(1500.0)
    assert gf(e, "deficit_today") == pytest.approx(150.0)
    assert gf(e, "deficit_kcal") == pytest.approx(150.0)
    day = cal_days(w)[EX_DAY.isoformat()]
    assert day["deficit"] == pytest.approx(150.0)
    assert day["projected_burn"] == pytest.approx(1500.0)
    assert day["status"] == "missed"  # 150 < 0.7 × 275
    assert trend_points(w, ago(6))[EX_DAY.isoformat()]["value"] == pytest.approx(150.0)
    used = {ds(u["day"]): u for u in explain(w)["used"]}
    assert used[EX_DAY.isoformat()]["deficit"] == pytest.approx(150.0)
    assert used[EX_DAY.isoformat()]["burn"] == pytest.approx(1500.0)
    assert used[EX_DAY.isoformat()]["intake"] == pytest.approx(EX_INTAKE)


def test_example_streak_not_met() -> None:
    """文首例子：缺口 150 < D = 275 → 这一天不达成（旧口径判达成）。"""
    w = example_world()
    s = streak(w, EX_DAY + timedelta(days=1))
    assert s["yesterday_status"] == "missed"
    assert s["yesterday_met"] is False
    assert s["current"] == 0


def test_same_day_same_deficit_everywhere() -> None:
    """验收「同一天（过去），今日/当天卡片、月历、预计达成 used 列表、热量趋势页的缺口完全相同，
    = k × S' − 摄入」。k ≠ 1（linear_burn_world：S' = 2400，摄入 2000，k ≈ 1.042）。"""
    w = linear_burn_world()
    days = cal_days(w)
    pts = trend_points(w, ago(29))
    used = {ds(u["day"]): u for u in explain(w)["used"]}
    assert len(used) >= 10
    for i in range(1, 30):
        d = ago(i)
        e = eday(w, d)
        k = gf(e, "calibration_k")
        expected = k * 2400 - 2000
        assert gf(e, "deficit_kcal") == pytest.approx(expected), d
        assert gf(e, "deficit_today") == pytest.approx(expected), d
        assert gf(e, "projected_burn") == pytest.approx(k * 2400), d
        assert days[d.isoformat()]["deficit"] == pytest.approx(expected), d
        assert pts[d.isoformat()]["value"] == pytest.approx(expected), d
        assert used[d.isoformat()]["deficit"] == pytest.approx(expected), d
        assert used[d.isoformat()]["k"] == pytest.approx(k), d
    assert any(abs(gf(eday(w, ago(i)), "calibration_k") - 1) > 0.01 for i in range(1, 30))


def test_past_burn_is_k_times_s_prime_ignores_exercise() -> None:
    """1.1：过去的日子 C = k × S'，不再加 Ē + r × (E − Ē)。DeficitWorld D−1：S' = 2500，
    E = 600 ≠ Ē（旧口径 ≈ 2419.23）。"""
    dw = DeficitWorld()
    dw.ns.add_log(dw.a, ago(1), "lunch", "x", 2000.0)
    for pct in (0, 50, 100):
        dw.ns.set_goal(dw.a, None, 0.5, eat_back_pct=pct)
        e = eday(dw, ago(1))
        assert gf(e, "projected_burn") == pytest.approx(2500.0)
        assert gf(e, "deficit_today") == pytest.approx(500.0)
        assert gf(e, "remaining_deficit") == pytest.approx(50.0)


def test_incomplete_past_day_still_has_deficit() -> None:
    """接口定义：记录不完整的过去日子 deficit_kcal / deficit_today 仍给出数值
    （只是不计入达成和平均）。"""
    w = streak_world()
    w.flag(w.a, [4])
    e = eday(w, ago(4))
    assert gf(e, "complete") is False
    assert gf(e, "deficit_kcal") == pytest.approx(SW_C_PAST - MET_INTAKE)
    assert gf(e, "deficit_today") == pytest.approx(SW_C_PAST - MET_INTAKE)
    assert cal_days(w)[ago(4).isoformat()]["status"] == "incomplete"
    assert trend_points(w, ago(6))[ago(4).isoformat()]["value"] is None


def test_deficit_kcal_equals_deficit_today_today() -> None:
    """接口定义：deficit_kcal 与 deficit_today 合并为同一个值（今天用 Ĉ）。"""
    dw = DeficitWorld()
    dw.ns.add_log(dw.a, D, "lunch", "x", 2600.0)
    e = eday(dw, D)
    assert gf(e, "deficit_today") == pytest.approx(DW_C_TODAY - 2600)
    assert gf(e, "deficit_kcal") == pytest.approx(gf(e, "deficit_today"))


def test_no_watch_data_past_day_none() -> None:
    """缺失数据不当 0：S' 为 None 的过去日子 C、缺口、额度都为 None。"""
    w = streak_world()
    w.stats(w.a, ago(5), None, 500, 1800)
    e = eday(w, ago(5))
    keys = ("projected_burn", "deficit_today", "deficit_kcal", "suggested_kcal", "budget_raw_kcal",
            "remaining_kcal", "remaining_deficit", "burn_breakdown")  # fmt: skip
    for key in keys:
        assert gf(e, key) is None, key


# ---------------------------------------------------------------- 今天的 Ĉ（report 层）


def test_today_half_day_streakworld() -> None:
    """验收「f = 0.5 时 Ĉ = k × (M + a + 0.5 × Ā + E)」：1800 + 100 + 150 + 0 = 2050；
    也是「a < f × Ā 时 Ĉ < 旧 max() 算法」的回归（旧 P = 2200）。"""
    w = StreakWorld()
    e = eday(w, D)
    assert gf(e, "projected_burn") == pytest.approx(SW_C_TODAY)
    assert gf(e, "projected_burn") < 2200
    assert gf(e, "deficit_today") == pytest.approx(SW_C_TODAY)


def test_today_full_day_equals_k_s_prime() -> None:
    """验收「今天 f = 1 且 S' ≥ M + E 时 Ĉ = k × S'」：DeficitWorld 今天改为活动 2000、
    Garmin bmr 1900（f = 1）→ S' = 3900 ≥ 1900 + 500。"""
    dw = DeficitWorld()
    dw.store.upsert(dw.a, [stats(D, 3900, steps=20000, active=2000)])
    e = eday(dw, D)
    assert gf(e, "projected_burn") == pytest.approx(3900.0)
    assert gf(e, "budget_raw_kcal") == 3150  # round(3900 − 550 − 0.5 × 400)


def test_today_formula_bmr() -> None:
    """公式基础代谢 F = 1718.75：Ĉ = 1718.75 + 100 + 0.5 × 300 = 1968.75。"""
    w = StreakWorld()
    w.a_formula()
    assert gf(eday(w, D), "projected_burn") == pytest.approx(SW_C_TODAY_FORMULA)


def test_today_no_steps_uses_m_plus_abar() -> None:
    """1.1：今天 S' 为 None（步数为空）时 Ĉ = k × (M + Ā + E) = 1718.75 + 300 + 0。"""
    w = StreakWorld()
    w.a_formula()
    w.stats(w.a, D, None, 5000, 900)
    assert gf(eday(w, D), "projected_burn") == pytest.approx(1718.75 + SW_ABAR)


def test_today_negative_active_clipped() -> None:
    """验收「a 不出现负数」：DeficitWorld A 今天 S' − M × f − E = 1200 − 1100 − 500 < 0 → a = 0。"""
    dw = DeficitWorld()
    assert gf(eday(dw, D), "projected_burn") == pytest.approx(DW_C_TODAY)
    bd = gf(eday(dw, D), "burn_breakdown")
    assert bd["active_so_far"] == pytest.approx(0.0)


def test_today_no_history_abar_zero() -> None:
    """验收「Ā 为 None（没有 14 天数据）时按 0」：没有过去数据，b_ref 用当天的值（f = 1），
    S' = 1000、M = 900、E = 300 → a = 0，Ĉ = 900 + 0 + 0 + 300 = 1200。"""
    w = StreakWorld(a_history=False)
    w.store.upsert(w.a, [act("a-today", D, TZ_A, 9, 300)])
    e = eday(w, D)
    assert gf(e, "projected_burn") == pytest.approx(1200.0)
    assert gf(e, "extra_exercise_kcal") is None
    assert gf(e, "budget_raw_kcal") == 650
    assert (gf(e, "suggested_kcal"), gf(e, "floor_applied")) == (1500, True)


def test_today_no_bmr_no_s_prime_none() -> None:
    """验收「M 为 None 且 S' 为 None → Ĉ = None」：额度、原始额度、还可以吃、计算过程都为 None。"""
    w = StreakWorld(a_history=False, a_today=False)
    w.ns.add_log(w.a, D, "lunch", "x", 500.0)
    e = eday(w, D)
    for key in ("projected_burn", "deficit_today", "suggested_kcal", "budget_raw_kcal",
                "remaining_kcal", "remaining_deficit", "burn_breakdown"):  # fmt: skip
        assert gf(e, key) is None, key
    assert gf(e, "floor_applied") is False


# ================================================================ 2 额度（EnergyDay 字段）


def test_today_budget_fields_more_exercise() -> None:
    """接口定义：suggested_kcal = Q，budget_raw_kcal = Q₀，remaining_kcal = Q − 已吃，
    remaining_deficit = max(0, D − 缺口)，eat_back_kcal = r × k × X⁺，extra_exercise_kcal = E − Ē。
    DeficitWorld A：X⁺ = 400，Q₀ = 1864。"""
    dw = DeficitWorld()
    dw.ns.add_log(dw.a, D, "lunch", "x", 1200.0)
    e = eday(dw, D)
    assert gf(e, "budget_raw_kcal") == DW_Q0_TODAY
    assert gf(e, "suggested_kcal") == DW_Q0_TODAY
    assert gf(e, "floor_applied") is False
    assert gf(e, "remaining_kcal") == pytest.approx(DW_Q0_TODAY - 1200)
    assert gf(e, "deficit_today") == pytest.approx(DW_C_TODAY - 1200)
    assert gf(e, "remaining_deficit") == pytest.approx(0.0)
    assert gf(e, "eat_back_kcal") == pytest.approx(200.0)
    assert gf(e, "extra_exercise_kcal") == pytest.approx(400.0)
    assert gf(e, "target_deficit") == pytest.approx(550.0)


@pytest.mark.parametrize("pct", [0, 25, 50, 75, 100])
def test_today_budget_rest_day_independent_of_r(pct: int) -> None:
    """验收「E ≤ Ē：Q₀ = round(C − D)」：StreakWorld A 今天 E = 0 < Ē = 200 →
    Q₀ = round(2050 − 550) = 1500，与 r 无关；eat_back = 0，extra = −200（只用于显示）。
    Q₀ = 1500 正好等于男性下限：不算触发。"""
    w = StreakWorld()
    w.ns.set_goal(w.a, None, 0.5, eat_back_pct=pct)
    e = eday(w, D)
    assert gf(e, "budget_raw_kcal") == SW_Q0_TODAY
    assert gf(e, "suggested_kcal") == SW_Q0_TODAY
    assert gf(e, "floor_applied") is False
    assert gf(e, "eat_back_kcal") == pytest.approx(0.0)
    assert gf(e, "extra_exercise_kcal") == pytest.approx(-200.0)
    assert gf(e, "projected_burn") == pytest.approx(SW_C_TODAY)


def test_today_budget_floor() -> None:
    """验收「安全下限：Q₀ < 下限 → Q = 下限、floor_applied = True」：每周 1 kg → D = 1100，
    Q₀ = round(2050 − 1100) = 950 → Q = 1500；缺口仍按 Ĉ 计算。"""
    w = StreakWorld()
    w.ns.set_goal(w.a, None, 1.0)
    w.ns.add_log(w.a, D, "lunch", "x", 1400.0)
    e = eday(w, D)
    assert (gf(e, "suggested_kcal"), gf(e, "budget_raw_kcal"), gf(e, "floor_applied")) == (
        1500, 950, True)  # fmt: skip
    assert gf(e, "remaining_kcal") == pytest.approx(100.0)
    assert gf(e, "deficit_today") == pytest.approx(SW_C_TODAY - 1400)
    assert gf(e, "remaining_deficit") == pytest.approx(1100 - (SW_C_TODAY - 1400))


def test_past_budget_fields() -> None:
    """过去的日子同样：DeficitWorld D−1，C = 2500，E = 600，Ē = (700 + 5000) ÷ 13 →
    X⁺ = 600 − Ē，Q₀ = round(2500 − 550 − 0.5 × X⁺)。"""
    dw = DeficitWorld()
    ebar = 5700 / 13
    x = 600 - ebar
    e = eday(dw, ago(1))
    assert gf(e, "budget_raw_kcal") == round(2500 - 550 - 0.5 * x)
    assert gf(e, "eat_back_kcal") == pytest.approx(0.5 * x)
    assert gf(e, "extra_exercise_kcal") == pytest.approx(x)


def test_eat_back_uses_k() -> None:
    """eat_back_kcal = r × k × X⁺（k ≠ 1）：linear_burn_world 今天加一条 600 kcal 的运动
    （Ē = 0 → X⁺ = 600）。"""
    w = linear_burn_world()
    w.store.upsert(w.a, [act("t", D, TZ_A, 9, 600)])
    e = eday(w, D)
    k = gf(e, "calibration_k")
    assert abs(k - 1) > 0.01
    assert gf(e, "eat_back_kcal") == pytest.approx(0.5 * k * 600)
    c = gf(e, "projected_burn")
    assert gf(e, "budget_raw_kcal") == round(c - 550 - 0.5 * k * 600)


def test_eating_budget_raw_meets_target() -> None:
    """验收「摄入 = Q₀ 时缺口 ≥ D」（report 层）：按 Q₀ 吃，当天缺口 ≥ D（取整误差 0.5）。"""
    worlds: list[Any] = [DeficitWorld(), StreakWorld()]
    for w in worlds:
        q0 = gf(eday(w, D), "budget_raw_kcal")
        w.ns.add_log(w.a, D, "lunch", "x", float(q0))
        e = eday(w, D)
        assert gf(e, "deficit_today") >= gf(e, "target_deficit") - 0.5


# ================================================================ 4.2 burn_breakdown


def test_burn_breakdown_today() -> None:
    """接口定义：今天 {kind: today, bmr, bmr_source, fraction, active_so_far = a,
    rest_fill = (1 − f) × Ā, exercise, k, total = Ĉ}。"""
    w = StreakWorld()
    bd = gf(eday(w, D), "burn_breakdown")
    assert bd["kind"] == "today"
    assert bd["bmr"] == pytest.approx(SW_M)
    assert bd["bmr_source"] == "garmin"
    assert bd["fraction"] == pytest.approx(0.5)
    assert bd["active_so_far"] == pytest.approx(100.0)
    assert bd["rest_fill"] == pytest.approx(0.5 * SW_ABAR)
    assert bd["exercise"] == pytest.approx(0.0)
    assert bd["k"] == pytest.approx(1.0)
    assert bd["total"] == pytest.approx(SW_C_TODAY)


def test_burn_breakdown_today_adds_up() -> None:
    """total = k × (bmr + active_so_far + rest_fill + exercise) = projected_burn
    （DeficitWorld A）。"""
    dw = DeficitWorld()
    e = eday(dw, D)
    bd = gf(e, "burn_breakdown")
    assert bd["exercise"] == pytest.approx(500.0)
    assert bd["rest_fill"] == pytest.approx((1 - 1100 / 1900) * DW_ABAR)
    assert bd["k"] * (bd["bmr"] + bd["active_so_far"] + bd["rest_fill"] + bd["exercise"]) == (
        pytest.approx(bd["total"]))  # fmt: skip
    assert bd["total"] == pytest.approx(gf(e, "projected_burn"))


def test_burn_breakdown_past() -> None:
    """接口定义：过去 {kind: past, garmin_active, bmr, bmr_source, fraction, bmr_part = M × f,
    k, total = C}；StreakWorld D−1：活动 500、M = 1800、f = 1 → 2300。"""
    w = StreakWorld()
    bd = gf(eday(w, ago(1)), "burn_breakdown")
    assert bd["kind"] == "past"
    assert bd["garmin_active"] == pytest.approx(500.0)
    assert bd["bmr"] == pytest.approx(SW_M)
    assert bd["bmr_source"] == "garmin"
    assert bd["fraction"] == pytest.approx(1.0)
    assert bd["bmr_part"] == pytest.approx(SW_M)
    assert bd["k"] == pytest.approx(1.0)
    assert bd["total"] == pytest.approx(SW_C_PAST)


def test_burn_breakdown_past_formula_and_k() -> None:
    """公式基础代谢、k ≠ 1：total = k × (garmin_active + bmr_part)。"""
    w = linear_burn_world()
    e = eday(w, ago(1))
    bd = gf(e, "burn_breakdown")
    assert bd["kind"] == "past"
    assert bd["k"] == pytest.approx(gf(e, "calibration_k"))
    assert bd["total"] == pytest.approx(bd["k"] * (bd["garmin_active"] + bd["bmr_part"]))
    assert bd["total"] == pytest.approx(gf(e, "projected_burn"))
    s = StreakWorld()
    s.a_formula()
    bd = gf(eday(s, ago(1)), "burn_breakdown")
    assert bd["bmr_source"] == "formula"
    assert bd["bmr"] == pytest.approx(1718.75)
    assert bd["total"] == pytest.approx(500 + 1718.75)


def test_burn_breakdown_none_without_burn() -> None:
    """接口定义：没有消耗数据 → None（过去的日子步数为空 / 只有半天）。"""
    w = StreakWorld()
    w.stats(w.a, ago(4), None, 500, 1800)
    partial(w, 5)
    assert gf(eday(w, ago(4)), "burn_breakdown") is None
    assert gf(eday(w, ago(5)), "burn_breakdown") is None


# ================================================================ 3.3 EnergyDay.finish


def test_finish_only_for_today() -> None:
    """接口定义：finish = 今天的 day_finish 行；只在 day == today 时给，其余为 None。"""
    w = streak_world()
    assert gf(eday(w, D), "finish") is None
    w.ns.add_log(w.a, D, "lunch", "x", 1500.0)
    lock(w, w.a, D, met=True, intake=1500.0)
    lock(w, w.a, ago(1), met=True)
    f = gf(eday(w, D), "finish")
    assert isinstance(f, dict)
    assert f["met"] is True
    assert f["intake_kcal"] == pytest.approx(1500.0)
    assert f["budget_raw_kcal"] == pytest.approx(1500.0)
    assert f["projected_burn"] == pytest.approx(2050.0)
    assert f["target_deficit"] == pytest.approx(550.0)
    assert isinstance(f["finished_at"], str) and f["finished_at"]
    assert gf(eday(w, ago(1)), "finish") is None  # 过去的日子不给（即使有锁定）
    assert gf(R().energy_day(w.store, w.a, D), "finish") is None  # today 为 None：当作过去


def test_finish_met_false_is_bool() -> None:
    w = streak_world()
    w.ns.add_log(w.a, D, "lunch", "x", 3000.0)
    lock(w, w.a, D, met=False, intake=3000.0)
    assert gf(eday(w, D), "finish")["met"] is False


# ================================================================ 3.2 达成判定与锁定


def test_locked_met_survives_actual_shortfall() -> None:
    """验收「锁定达成后，第二天该日实际缺口 < D，连续达成和月历仍判达成，月历 locked = true」。

    D−1 实际 C = 2300、摄入 2000 → 缺口 300 < 550；前一晚按 Ĉ 锁定为达成。"""
    w = streak_world()
    w.ns.add_log(w.a, ago(1), "dinner", "more", 500.0)  # D−1 共 2000
    lock(w, w.a, ago(1), met=True, intake=2000.0)
    s = streak(w)
    assert s["yesterday_status"] == "met"
    assert s["yesterday_met"] is True
    assert s["current"] == 6
    day = cal_days(w)[ago(1).isoformat()]
    assert day["status"] == "met"
    assert day["locked"] is True
    assert day["deficit"] == pytest.approx(300.0)  # 详情里另外显示实际缺口


def test_without_lock_actual_shortfall_missed() -> None:
    """对照：同样的数据没有锁定 → 按实际缺口判 missed（3.2 第 5 条）。"""
    w = streak_world()
    w.ns.add_log(w.a, ago(1), "dinner", "more", 500.0)
    s = streak(w)
    assert s["yesterday_status"] == "missed"
    assert s["yesterday_met"] is False
    assert s["current"] == 0
    day = cal_days(w)[ago(1).isoformat()]
    assert (day["status"], day["locked"]) == ("missed", False)


def test_locked_not_met_overrides_actual() -> None:
    """3.2 第 1 条：有 day_finish 行就用它的 met——锁定为未达成的日子，后来实际缺口 ≥ D 也不改判。"""
    w = streak_world()
    lock(w, w.a, ago(2), met=False)
    s = streak(w)
    assert s["current"] == 1  # D−1 达成，D−2 锁定未达成
    day = cal_days(w)[ago(2).isoformat()]
    # 锁定未达成后 near / missed 怎么分规格没写（实际缺口 800 ≥ 0.7 × D），只要求不是 met
    assert day["status"] in ("near", "missed")
    assert day["locked"] is True
    assert day["deficit"] == pytest.approx(SW_C_PAST - MET_INTAKE)


def test_locked_beats_missing_watch_data() -> None:
    """3.2 第 1 条先于第 3、4 条：锁定达成的日子即使 S' 为 None 也算达成（不是跳过 / 待确认）。"""
    w = streak_world()
    partial(w, 4)  # D−4 只有半天数据，三天前 → 本来跳过
    assert streak(w)["current"] == 5
    lock(w, w.a, ago(4), met=True)
    assert streak(w)["current"] == 6
    day = cal_days(w)[ago(4).isoformat()]
    assert (day["status"], day["locked"]) == ("met", True)


@pytest.mark.parametrize("i", [1, 2])
def test_pending_yesterday_and_day_before(i: int) -> None:
    """验收「没点『吃完了』的昨天，S' 为 None（f < 0.9）→ yesterday_status = pending，
    current 计入这一天；前天同样」。D−1 … D−6 记录完整（缺口 800）。"""
    w = streak_world()
    partial(w, i)
    s = streak(w)
    assert s["current"] == 6  # pending 计入（若按跳过只有 5）
    if i == 1:
        assert s["yesterday_status"] == "pending"
        assert s["yesterday_met"] is False  # yesterday_met = (yesterday_status == met)
    else:
        assert s["yesterday_status"] == "met"
        assert s["yesterday_met"] is True
    day = cal_days(w)[ago(i).isoformat()]
    assert day["status"] == "pending"
    assert day["locked"] is False
    assert day["deficit"] is None


@pytest.mark.parametrize("i", [3, 4, 6])
def test_three_days_ago_skipped(i: int) -> None:
    """验收「三天前及更早 → 跳过（None）」：不中断也不累计；月历 no_data。"""
    w = streak_world()
    partial(w, i)
    s = streak(w)
    assert s["current"] == 5
    assert s["yesterday_status"] == "met"
    assert cal_days(w)[ago(i).isoformat()]["status"] == "no_data"


def test_pending_both_yesterday_and_day_before() -> None:
    w = streak_world()
    partial(w, 1)
    partial(w, 2)
    s = streak(w)
    assert (s["current"], s["yesterday_status"]) == (6, "pending")


def test_pending_relative_to_today_param() -> None:
    """pending 的「昨天、前天」相对于传入的 today：以 D−3 为今天时 D−4、D−5 才是 pending。"""
    w = streak_world(days=10)
    partial(w, 5)
    assert streak(w, ago(3))["current"] == 7  # D−4 … D−10，D−5 pending 计入
    assert streak(w)["current"] == 9  # 以 D 为今天：D−5 是五天前 → 跳过
    assert cal_days(w, today=ago(3))[ago(5).isoformat()]["status"] == "pending"
    assert cal_days(w)[ago(5).isoformat()]["status"] == "no_data"


def test_pending_incomplete_is_missed() -> None:
    """3.2 第 2 条先于第 3 条：记录不完整（标了没记全）的昨天，即使 S' 为 None 也是 missed。"""
    w = streak_world()
    partial(w, 1)
    w.flag(w.a, [1])
    s = streak(w)
    assert (s["yesterday_status"], s["current"]) == ("missed", 0)
    assert cal_days(w)[ago(1).isoformat()]["status"] == "incomplete"


def test_yesterday_status_skipped_without_logs() -> None:
    """接口定义：没有饮食记录的账号 yesterday_status = skipped。"""
    w = StreakWorld()
    s = streak(w)
    assert s["yesterday_status"] == "skipped"
    assert (s["current"], s["yesterday_met"]) == (0, False)


def test_yesterday_status_missed_when_no_log_yesterday() -> None:
    """有饮食记录的账号，昨天没有记录 → 记录不完整 → missed（3.2 第 2 条）。"""
    w = streak_world()
    w.ns.delete_log(w.a, w.ns.logs(w.a, ago(1))[0]["id"])
    s = streak(w)
    assert (s["yesterday_status"], s["yesterday_met"], s["current"]) == ("missed", False, 0)


def test_morning_after_evening_lock() -> None:
    """验收「模拟『21:00 同步后点吃完了 → 第二天 08:00 打开』：连续天数与前一晚显示的相同，
    徽章不熄灭」。

    D 晚上：数据只到 21 点（Garmin bmr 1575 ÷ 1800 = 0.875），按 Ĉ 的额度吃完并锁定为达成；
    第二天早上 09:00 同步前 D 的 f 仍 < 0.9（过去的日子 S' = None）。"""
    w = streak_world()
    w.stats(w.a, D, 15000, 400, 1575)
    evening = eday(w, D)
    q0 = gf(evening, "budget_raw_kcal")
    w.ns.add_log(w.a, D, "dinner", "x", float(q0))
    evening = eday(w, D)
    lock(w, w.a, D, met=True, intake=float(q0))
    shown = gf(evening, "streak")["current"] + 1  # 前一晚：昨天以前的连续 + 今天已达成
    tomorrow = D + timedelta(days=1)
    s = streak(w, tomorrow)
    assert s["current"] == shown
    assert s["yesterday_status"] == "met"
    assert s["yesterday_met"] is True


def test_morning_without_lock_pending() -> None:
    """同上但前一晚没点「吃完了」：第二天早上 yesterday_status = pending，current 同样不少 1。"""
    w = streak_world()
    w.stats(w.a, D, 15000, 400, 1575)
    w.ns.add_log(w.a, D, "dinner", "x", 1000.0)
    before = streak(w)["current"]
    s = streak(w, D + timedelta(days=1))
    assert s["yesterday_status"] == "pending"
    assert s["current"] == before + 1


def test_after_9am_sync_full_data_shortfall_missed() -> None:
    """验收「模拟『09:00 同步拿到完整数据，没锁定，实际缺口 < D』：yesterday_status = missed，
    current 按实际」：D 完整 C = 2000（活动 200 + 1800），摄入 1600 → 缺口 400 < 550。"""
    w = streak_world()
    w.ns.add_log(w.a, D, "dinner", "x", 1600.0)
    full_day(w, D, 200)
    s = streak(w, D + timedelta(days=1))
    assert s["yesterday_status"] == "missed"
    assert s["current"] == 0


def test_after_9am_sync_full_data_met() -> None:
    """对照：完整数据、缺口 ≥ D（摄入 1450 → 550，等于也算）→ met，current = 7。"""
    w = streak_world()
    w.ns.add_log(w.a, D, "dinner", "x", 1450.0)
    full_day(w, D, 200)
    s = streak(w, D + timedelta(days=1))
    assert (s["yesterday_status"], s["current"]) == ("met", 7)


def test_streak_best_counts_locked_and_pending() -> None:
    """best 与 current 同一套判定：锁定达成计入、pending 计入。"""
    w = streak_world()
    w.ns.add_log(w.a, ago(3), "dinner", "more", 900.0)  # D−3 缺口 −100：中断
    assert streak(w)["best"] == 3
    lock(w, w.a, ago(3), met=True)
    assert streak(w)["best"] == 6


# ================================================================ 3.4 月历


def test_calendar_days_have_locked_bool() -> None:
    w = streak_world()
    lock(w, w.a, ago(2), met=True)
    days = cal(w)["days"]
    assert all(isinstance(d["locked"], bool) for d in days)
    assert [d["day"] for d in days if d["locked"]] == [ago(2).isoformat()]


def test_calendar_summary_pending_and_locked() -> None:
    """接口定义：summary.met_days 计锁定达成和实际达成；pending 不计入 met_days 和 complete_days；
    total_deficit_kcal = 完整日子的统一缺口之和。

    D−1 pending；D−2 锁定达成但实际缺口 300；D−3 … D−6 实际达成（800）。"""
    w = streak_world()
    partial(w, 1)
    w.ns.add_log(w.a, ago(2), "dinner", "more", 500.0)
    lock(w, w.a, ago(2), met=True, intake=2000.0)
    c = cal(w)
    s = c["summary"]
    assert s["met_days"] == 5
    assert s["complete_days"] == 5
    assert s["total_deficit_kcal"] == pytest.approx(300 + 4 * 800)
    statuses = {d["day"]: d["status"] for d in c["days"]}
    assert statuses[ago(1).isoformat()] == "pending"
    assert statuses[ago(2).isoformat()] == "met"


def test_calendar_near_threshold_unchanged() -> None:
    """3.4：near 的阈值不变（缺口 ≥ 0.7 × D = 385）。"""
    w = streak_world()
    w.ns.add_log(w.a, ago(4), "dinner", "more", 415.0)  # 缺口 385
    w.ns.add_log(w.a, ago(5), "dinner", "more", 416.0)  # 缺口 384
    days = cal_days(w)
    assert days[ago(4).isoformat()]["status"] == "near"
    assert days[ago(5).isoformat()]["status"] == "missed"


def test_calendar_example_total_uses_unified() -> None:
    """文首例子：月历 summary 的累计缺口用统一缺口（150，不是 300）。"""
    w = example_world()
    s = cal(w)["summary"]
    assert s["complete_days"] == 1
    assert s["met_days"] == 0
    assert s["total_deficit_kcal"] == pytest.approx(150.0)


# ================================================================ 4.1 预计达成的 explain


@pytest.fixture
def pw() -> DeficitWorld:
    dw = DeficitWorld()
    setup_progress(dw)
    return dw


def test_explain_present_only_today(pw: DeficitWorld) -> None:
    """4.1：weight_progress() 增加 explain（只对「今天」那一天生成，history 里不带）。"""
    wp = progress(pw)
    assert isinstance(wp["explain"], dict)
    assert all("explain" not in h for h in wp["history"])


def test_explain_main_numbers(pw: DeficitWorld) -> None:
    """验收「explain.days = weight_progress.days；kcal_needed = remaining_kg × 7700」。"""
    wp = progress(pw)
    ex = wp["explain"]
    assert ex["trend_kg"] == pytest.approx(TREND)
    assert ex["latest_kg"] == pytest.approx(TREND)
    assert ex["target_kg"] == pytest.approx(TARGET)
    assert ex["remaining_kg"] == pytest.approx(TREND - TARGET)
    assert ex["kcal_needed"] == pytest.approx(ex["remaining_kg"] * KCAL_PER_KG)
    assert ex["avg_deficit"] == pytest.approx(wp["avg_deficit"])
    assert ex["avg_deficit"] == pytest.approx(ref_avg(PROGRESS_INTAKES, 0))
    assert ex["days"] == wp["days"]
    assert ex["days"] == ref_days(PROGRESS_INTAKES, 0)
    assert ex["days"] == math.ceil(round(ex["kcal_needed"] / ex["avg_deficit"], 9))
    assert ds(ex["window_start"]) == ago(WINDOW).isoformat()
    assert ds(ex["window_end"]) == ago(1).isoformat()
    assert ex["half_life_days"] == 7


def test_explain_used_rows(pw: DeficitWorld) -> None:
    """4.1 used：{day, intake, burn = k × S', k, deficit, age, weight = 0.5^(age/7),
    share = weight ÷ Σweight}，日期升序。"""
    used = explain(pw)["used"]
    days = [ds(u["day"]) for u in used]
    assert days == sorted(days)
    assert days == [ago(i).isoformat() for i in sorted(PROGRESS_INTAKES, reverse=True)]
    total_w = sum(0.5 ** (i / 7) for i in PROGRESS_INTAKES)
    for u in used:
        i = (D - date.fromisoformat(ds(u["day"]))).days
        assert u["age"] == i
        assert u["intake"] == pytest.approx(PROGRESS_INTAKES[i])
        assert u["k"] == pytest.approx(1.0)
        assert u["burn"] == pytest.approx(2500.0)
        assert u["deficit"] == pytest.approx(2500.0 - PROGRESS_INTAKES[i])
        assert u["weight"] == pytest.approx(0.5 ** (i / 7))
        assert u["share"] == pytest.approx(0.5 ** (i / 7) / total_w)


def test_explain_shares_reproduce_average(pw: DeficitWorld) -> None:
    """验收「Σ(share × deficit) 与 avg_deficit 的差 < 0.01；Σ share = 1」。"""
    ex = explain(pw)
    used = ex["used"]
    assert sum(u["share"] for u in used) == pytest.approx(1.0, abs=1e-9)
    assert abs(sum(u["share"] * u["deficit"] for u in used) - ex["avg_deficit"]) < 0.01


def test_explain_used_matches_calendar(pw: DeficitWorld) -> None:
    """验收「used 里每一天的 deficit 与该天月历的 deficit 相同」。"""
    days = cal_days(pw)
    for u in explain(pw)["used"]:
        assert u["deficit"] == pytest.approx(days[ds(u["day"])]["deficit"]), u["day"]


def test_explain_excluded_and_window(pw: DeficitWorld) -> None:
    """验收「excluded 列出窗口内每个不计入的日子和原因；used + excluded = 窗口天数（30）」；
    「缺失数据不当 0：S' 为 None 的日子不进 used，不进平均」。

    D−10 记录完整但没有手表数据 → no_watch_data；D−12 标了没记全、其余没有饮食记录 → incomplete。"""
    ex = explain(pw)
    used = {ds(u["day"]) for u in ex["used"]}
    excluded = {ds(x["day"]): x["reason"] for x in ex["excluded"]}
    window = {ago(i).isoformat() for i in range(1, WINDOW + 1)}
    assert len(ex["used"]) + len(ex["excluded"]) == WINDOW
    assert used | set(excluded) == window
    assert not used & set(excluded)
    assert D.isoformat() not in used | set(excluded)  # 今天不在窗口里
    assert excluded[ago(10).isoformat()] == "no_watch_data"
    assert excluded[ago(12).isoformat()] == "incomplete"
    assert excluded[ago(1).isoformat()] == "incomplete"  # 没有饮食记录
    assert set(excluded.values()) <= {"incomplete", "no_watch_data"}
    assert ago(10).isoformat() not in used


def test_explain_bmr_and_calibration(pw: DeficitWorld) -> None:
    """4.1 / 4.4：bmr {source, kcal = 今天的 M, gap_pct}；
    calibration {k, reason, longest_run, need: 14}。

    DeficitWorld A 没有身高 → garmin，M = b_ref = 1900；完整日最长连续 2 天 → k = 1，校准未启用。"""
    ex = explain(pw)
    assert ex["bmr"]["source"] == "garmin"
    assert ex["bmr"]["kcal"] == pytest.approx(1900.0)
    assert ex["bmr"]["gap_pct"] == progress(pw)["bmr_gap_pct"]
    cal_ = ex["calibration"]
    assert cal_["k"] == pytest.approx(1.0)
    assert isinstance(cal_["reason"], str) and cal_["reason"]
    assert cal_["need"] == 14
    assert cal_["longest_run"] == 2  # (D−3, D−2)、(D−6, D−5)、(D−9, D−8)


def test_explain_calibration_enabled() -> None:
    """k 启用时 calibration.reason 为 null，k 与当天的 calibration_k 相同；longest_run ≥ 14。"""
    w = linear_burn_world()
    ex = explain(w)
    assert ex["calibration"]["reason"] is None
    assert ex["calibration"]["k"] == pytest.approx(gf(eday(w, D), "calibration_k"))
    assert ex["calibration"]["longest_run"] >= 14
    assert ex["calibration"]["need"] == 14


def test_explain_by_weight(pw: DeficitWorld) -> None:
    """4.1 by_weight：{latest_kg, rate_kg_per_week, days = weight_eta_days, points, span_days}。"""
    wp = progress(pw)
    bw = wp["explain"]["by_weight"]
    assert bw["latest_kg"] == pytest.approx(wp["latest_kg"])
    assert bw["rate_kg_per_week"] == pytest.approx(wp["weight_rate_kg"])
    assert bw["days"] == wp["weight_eta_days"]
    assert isinstance(bw["points"], int) and bw["points"] > 0
    assert isinstance(bw["span_days"], int) and bw["span_days"] >= 0


def test_explain_k_not_one_burn_is_k_s_prime() -> None:
    """used.burn = k × S'（k ≠ 1）。"""
    w = linear_burn_world()
    for u in explain(w)["used"]:
        assert u["burn"] == pytest.approx(u["k"] * 2400)
        assert u["deficit"] == pytest.approx(u["burn"] - u["intake"])


def test_explain_no_goal() -> None:
    """验收「没有目标 → explain.reason = no_goal」。"""
    dw = DeficitWorld()
    setup_progress(dw)
    ex = explain(dw, acc=dw.b)
    assert ex["reason"] == "no_goal"


def test_explain_insufficient_days_still_lists_used() -> None:
    """验收「完整日 < 7 → reason = insufficient_days，used 仍列出」。"""
    dw = DeficitWorld()
    intakes = {2: 2000.0, 3: 1900.0, 5: 2100.0, 8: 2000.0, 14: 1800.0}
    setup_progress(dw, intakes)
    ex = explain(dw)
    assert ex["reason"] == "insufficient_days"
    assert [ds(u["day"]) for u in ex["used"]] == [ago(i).isoformat() for i in (14, 8, 5, 3, 2)]
    assert len(ex["used"]) + len(ex["excluded"]) == WINDOW


def test_explain_empty_data() -> None:
    """边界：没有任何饮食记录 → used 为空，窗口 30 天全部 excluded。"""
    w = StreakWorld()
    w.ns.set_goal(w.a, 70.0, 0.5)
    w.a_formula()
    ex = explain(w)
    assert ex["used"] == []
    assert len(ex["excluded"]) == WINDOW
    assert ex["avg_deficit"] is None
    assert ex["days"] is None


def test_eta_trend_progress_explain_same(pw: DeficitWorld) -> None:
    """4.1：eta_trend()["progress"] 也带 explain，与以 end 为今天的 weight_progress 相同。"""
    prog = R().eta_trend(pw.store, pw.a, ago(29), D)["progress"]
    ex = prog["explain"]
    ref = explain(pw)
    assert ex["days"] == ref["days"]
    assert ex["avg_deficit"] == pytest.approx(ref["avg_deficit"])
    assert [ds(u["day"]) for u in ex["used"]] == [ds(u["day"]) for u in ref["used"]]
    assert [x["reason"] for x in ex["excluded"]] == [x["reason"] for x in ref["excluded"]]


def test_explain_isolation(pw: DeficitWorld) -> None:
    """多账号：B 的饮食不进入 A 的 used。"""
    before = explain(pw)
    for i in range(1, 31):
        pw.ns.add_log(pw.b, ago(i), "lunch", f"b-{i}", 100.0)
    after = explain(pw)
    assert [ds(u["day"]) for u in after["used"]] == [ds(u["day"]) for u in before["used"]]
    assert after["avg_deficit"] == pytest.approx(before["avg_deficit"])


# ================================================================ kcal_trend


def test_kcal_trend_value_is_unified_deficit() -> None:
    """接口定义：points.value = 统一缺口（正数 = 缺口，今天和不完整的日子为 None），
    summary.avg_deficit、theoretical_kg = Σ缺口 ÷ 7700 用统一缺口。"""
    w = streak_world()
    w.flag(w.a, [4])
    w.ns.add_log(w.a, D, "lunch", "today", 500.0)
    body = R().kcal_trend(w.store, w.a, ago(6), D, D)
    pts = {p["day"]: p for p in body["points"]}
    for i in (1, 2, 3, 5, 6):
        assert pts[ago(i).isoformat()]["value"] == pytest.approx(SW_C_PAST - MET_INTAKE)
    assert pts[ago(4).isoformat()]["value"] is None
    assert pts[D.isoformat()]["value"] is None
    s = body["summary"]
    assert s["avg_deficit"] == pytest.approx(800.0, abs=0.01)
    assert s["theoretical_kg"] == pytest.approx(5 * 800 / KCAL_PER_KG, abs=0.001)
    assert s["theoretical_kg"] > 0


def test_kcal_trend_uses_k() -> None:
    """统一缺口乘 k：linear_burn_world（k ≈ 1.042，S' = 2400，摄入 2000）→ value = k × 2400 − 2000
    （旧口径 2000 − 2400 = −400）。"""
    w = linear_burn_world()
    pts = trend_points(w, ago(6))
    for i in range(1, 7):
        k = gf(eday(w, ago(i)), "calibration_k")
        assert pts[ago(i).isoformat()]["value"] == pytest.approx(k * 2400 - 2000)


def test_kcal_trend_no_watch_data_none() -> None:
    """缺失数据不当 0：S' 为 None 的日子 value 为 None，不进平均。"""
    w = streak_world()
    w.stats(w.a, ago(5), None, 500, 1800)
    body = R().kcal_trend(w.store, w.a, ago(6), D, D)
    pts = {p["day"]: p for p in body["points"]}
    assert pts[ago(5).isoformat()]["value"] is None
    assert body["summary"]["avg_deficit"] == pytest.approx(800.0, abs=0.01)
    assert body["summary"]["theoretical_kg"] == pytest.approx(5 * 800 / KCAL_PER_KG, abs=0.001)


def test_kcal_trend_empty() -> None:
    """边界：没有饮食记录 → 所有 value 为 None，平均缺口为 None。"""
    w = StreakWorld()
    body = R().kcal_trend(w.store, w.a, ago(6), D, D)
    assert all(p["value"] is None for p in body["points"])
    assert body["summary"]["avg_deficit"] is None


# ================================================================ nutrition/store.py：day_finish


def finish(ns: Any, acc: int, day: Any, **kw: Any) -> None:
    args: dict[str, Any] = {
        "intake_kcal": 1500.0, "budget_raw_kcal": 1500.0, "projected_burn": 2050.0,
        "target_deficit": 550.0, "met": True,
    }  # fmt: skip
    args.update(kw)
    ns.finish_day(acc, day, **args)


def test_store_finish_roundtrip(store: Store, account_id: int) -> None:
    ns = nutrition_store(store)
    assert ns.finish_of(account_id, D) is None
    finish(ns, account_id, D, intake_kcal=1400.0, budget_raw_kcal=1450.0)
    row = ns.finish_of(account_id, D)
    assert isinstance(row, dict)
    assert bool(row["met"]) is True
    assert row["intake_kcal"] == pytest.approx(1400.0)
    assert row["budget_raw_kcal"] == pytest.approx(1450.0)
    assert row["projected_burn"] == pytest.approx(2050.0)
    assert row["target_deficit"] == pytest.approx(550.0)
    assert row["finished_at"]
    assert ns.finish_of(account_id, D.isoformat()) == row  # day 可以是 date 或字符串


def test_store_finish_none_values(store: Store, account_id: int) -> None:
    """budget_raw_kcal、projected_burn 可为 None（Ĉ 算不出时）。"""
    ns = nutrition_store(store)
    finish(ns, account_id, D, budget_raw_kcal=None, projected_burn=None, met=False)
    row = ns.finish_of(account_id, D)
    assert row["budget_raw_kcal"] is None and row["projected_burn"] is None
    assert bool(row["met"]) is False


def test_store_finish_overwrite_one_row(store: Store, account_id: int) -> None:
    """3.1 / 验收「重复 POST finish 只保留一行」：同一天覆盖。"""
    ns = nutrition_store(store)
    finish(ns, account_id, D, intake_kcal=1400.0, met=True)
    finish(ns, account_id, D.isoformat(), intake_kcal=1600.0, met=False)
    row = ns.finish_of(account_id, D)
    assert row["intake_kcal"] == pytest.approx(1600.0)
    assert bool(row["met"]) is False
    n = store.db.execute(
        "SELECT COUNT(*) FROM day_finish WHERE account_id = ?", (account_id,)
    ).fetchone()[0]
    assert n == 1


def test_store_unfinish(store: Store, account_id: int) -> None:
    ns = nutrition_store(store)
    finish(ns, account_id, D)
    finish(ns, account_id, ago(1))
    ns.unfinish_day(account_id, D)
    assert ns.finish_of(account_id, D) is None
    assert ns.finish_of(account_id, ago(1)) is not None
    ns.unfinish_day(account_id, D)  # 没有也不报错
    ns.unfinish_day(account_id, D.isoformat())


def test_store_finishes_between(store: Store, account_id: int) -> None:
    """finishes_between(account_id, start, end) -> {ISO 日期: 行}（含两端）。"""
    ns = nutrition_store(store)
    for i in (0, 2, 5, 9):
        finish(ns, account_id, ago(i), met=i % 2 == 0)
    got = ns.finishes_between(account_id, ago(5), D)
    assert set(got) == {D.isoformat(), ago(2).isoformat(), ago(5).isoformat()}
    assert bool(got[ago(2).isoformat()]["met"]) is True
    assert bool(got[ago(5).isoformat()]["met"]) is False
    assert ns.finishes_between(account_id, ago(30), ago(20)) == {}


def test_store_finish_isolation(store: Store, account_id: int) -> None:
    """验收「finish 只作用于本账号」（查询带 account_id）。"""
    ns = nutrition_store(store)
    other = int(store.add_account("other", "global", "Europe/London"))
    finish(ns, account_id, D, met=True)
    assert ns.finish_of(other, D) is None
    assert ns.finishes_between(other, ago(5), D) == {}
    finish(ns, other, D, met=False)
    ns.unfinish_day(other, D)
    assert ns.finish_of(account_id, D) is not None
    assert bool(ns.finish_of(account_id, D)["met"]) is True


def _locked(store: Store, account_id: int) -> tuple[Any, Any]:
    ns = nutrition_store(store)
    other = int(store.add_account("other", "global", "Europe/London"))
    for acc in (account_id, other):
        ns.add_log(acc, D, "lunch", "x", 500.0)
        ns.add_log(acc, ago(1), "lunch", "y", 600.0)
        finish(ns, acc, D)
        finish(ns, acc, ago(1))
    return ns, other


def _assert_only_today_cleared(ns: Any, account_id: int, other: int) -> None:
    assert ns.finish_of(account_id, D) is None
    assert ns.finish_of(account_id, ago(1)) is not None  # 别的日子不受影响
    assert ns.finish_of(other, D) is not None  # 别的账号不受影响


def test_store_add_log_clears_finish(store: Store, account_id: int) -> None:
    """验收「锁定后增、删、改当天饮食记录，或标『没记全』→ 锁定被删除」：增。"""
    ns, other = _locked(store, account_id)
    ns.add_log(account_id, D, "dinner", "z", 300.0)
    _assert_only_today_cleared(ns, account_id, other)


def test_store_update_log_clears_finish(store: Store, account_id: int) -> None:
    ns, other = _locked(store, account_id)
    log_id = ns.logs(account_id, D)[0]["id"]
    ns.update_log(account_id, log_id, kcal=800.0)
    _assert_only_today_cleared(ns, account_id, other)


@pytest.mark.parametrize("change", [{"servings": 2.0}, {"meal": "dinner"}, {"name": "renamed"}])
def test_store_update_log_any_field_clears_finish(
    store: Store, account_id: int, change: dict[str, Any]
) -> None:
    ns, other = _locked(store, account_id)
    ns.update_log(account_id, ns.logs(account_id, D)[0]["id"], **change)
    _assert_only_today_cleared(ns, account_id, other)


def test_store_delete_log_clears_finish(store: Store, account_id: int) -> None:
    ns, other = _locked(store, account_id)
    ns.delete_log(account_id, ns.logs(account_id, D)[0]["id"])
    _assert_only_today_cleared(ns, account_id, other)


def test_store_log_combo_clears_finish(store: Store, account_id: int) -> None:
    ns, other = _locked(store, account_id)
    combo = ns.add_combo(account_id, "早餐", [{"name": "燕麦", "kcal": 350}])
    ns.log_combo(account_id, combo, D, "breakfast")
    _assert_only_today_cleared(ns, account_id, other)


@pytest.mark.parametrize("flag", [True, False])
def test_store_set_incomplete_clears_finish(store: Store, account_id: int, flag: bool) -> None:
    """标 / 取消「没记全」都删除该天的锁定。"""
    ns, other = _locked(store, account_id)
    ns.set_incomplete(account_id, D, flag)
    _assert_only_today_cleared(ns, account_id, other)


def test_store_changes_on_other_day_keep_finish(store: Store, account_id: int) -> None:
    ns, _ = _locked(store, account_id)
    ns.add_log(account_id, ago(3), "lunch", "z", 300.0)
    ns.set_incomplete(account_id, ago(4), True)
    assert ns.finish_of(account_id, D) is not None
    assert ns.finish_of(account_id, ago(1)) is not None


def test_store_failed_change_keeps_finish(store: Store, account_id: int) -> None:
    """改别人的记录（KeyError）不会删除自己的锁定。"""
    ns, other = _locked(store, account_id)
    other_log = ns.logs(other, D)[0]["id"]
    with pytest.raises(KeyError):
        ns.delete_log(account_id, other_log)
    assert ns.finish_of(account_id, D) is not None
    assert ns.finish_of(other, D) is not None


def test_report_after_invalidation_uses_actual() -> None:
    """验收「锁定被删除，按 3.2 第 2–5 条判定」：D−1 锁定达成（实际缺口 300 < 550），
    之后改了 D−1 的记录 → 锁定删除 → missed。"""
    w = streak_world()
    w.ns.add_log(w.a, ago(1), "dinner", "more", 500.0)
    lock(w, w.a, ago(1), met=True, intake=2000.0)
    assert streak(w)["yesterday_status"] == "met"
    log_id = w.ns.logs(w.a, ago(1))[0]["id"]
    w.ns.update_log(w.a, log_id, kcal=1501.0)
    assert w.ns.finish_of(w.a, ago(1)) is None
    s = streak(w)
    assert s["yesterday_status"] == "missed"
    assert cal_days(w)[ago(1).isoformat()]["locked"] is False


def test_report_invalidation_flag_then_pending() -> None:
    """锁定删除后按 3.2 判定：标「没记全」→ missed；取消后 S' 为 None 的昨天 → pending。"""
    w = streak_world()
    partial(w, 1)
    lock(w, w.a, ago(1), met=True)
    w.ns.set_incomplete(w.a, ago(1), True)
    assert streak(w)["yesterday_status"] == "missed"
    w.ns.set_incomplete(w.a, ago(1), False)
    assert streak(w)["yesterday_status"] == "pending"


def test_old_database_gets_day_finish_table(tmp_path: Path) -> None:
    """3.1：旧库打开时自动创建 day_finish 表。"""
    path = tmp_path / "old.db"
    old = Store(path)
    a = int(old.add_account("me", "cn", TZ_A))
    nutrition_store(old)
    old.db.execute("DROP TABLE IF EXISTS day_finish")
    old.db.commit()
    old.db.close()

    store = Store(path)
    ns = nutrition_store(store)
    cols = {r[1] for r in store.db.execute("PRAGMA table_info(day_finish)")}
    assert cols >= {"account_id", "day", "intake_kcal", "budget_raw_kcal", "projected_burn",
                    "target_deficit", "met", "finished_at"}  # fmt: skip
    finish(ns, a, D)
    assert ns.finish_of(a, D) is not None
    store.db.close()
    again = Store(path)
    assert nutrition_store(again).finish_of(a, D) is not None  # 再次打开不丢数据
