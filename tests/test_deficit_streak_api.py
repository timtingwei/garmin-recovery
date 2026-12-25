"""deficit-streak PR A：/api/today 的 energy / streak / hrv_nights 与 GET /api/deficit/calendar
（docs/specs/deficit-streak.md 第 0–2 节；数据集见 tests/streakworld.py）。

界面（Playwright 冒烟）不在这里；"12 晚时文案显示"只测接口 hrv_nights = 12（文案属 PR B）。

docs/specs/deficit-unify.md 取代了 1.2–1.4（2026-12-25）：今天 Ĉ = k × (M + a + (1 − f) × Ā + E)、
过去 C = k × S'、额度 Q₀ = round(C − D − (1 − r) × k × X⁺)；昨天、前天 S' 为 None 时 pending
（计入连续，月历 status = pending）；streak 增加 yesterday_status；kcal 趋势 value = 统一缺口
（正数 = 缺口）。标注「deficit-unify 重写」的用例按新规格重新计算期望值。
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from deficitworld import act
from fastapi.testclient import TestClient
from nutritionworld import linear_weights
from streakworld import (
    A_BUDGET,
    A_C_TODAY,
    A_C_TODAY_FORMULA,
    A_S_FORMULA,
    B_S,
    B_TARGET_D,
    STREAK_A,
    TARGET_D,
    StreakWorld,
    ago,
    calendar,
    energy,
    profile,
    setup_streak_a,
    setup_streak_b,
    srow,
    today_body,
)
from webworld import TZ_A, Clock, D

from garmin_recovery.report.daily import daily_summary

NUM = (int, float)


@pytest.fixture
def w() -> StreakWorld:
    return StreakWorld()


def is_num(v: Any) -> bool:
    return isinstance(v, NUM) and not isinstance(v, bool)


def is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def put_goal(c: TestClient, **body: Any) -> None:
    body.setdefault("target_kg", None)
    body.setdefault("weekly_rate_kg", 0.5)
    r = c.put("/api/goal", json=body)
    assert r.status_code == 200, r.text


def close(a: Any, b: Any, tol: float = 1e-6) -> bool:
    """递归比较（数值允许误差，None / 字符串 / 布尔要求相等）。"""
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(close(a[k], b[k], tol) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(close(x, y, tol) for x, y in zip(a, b, strict=True))
    if is_num(a) and is_num(b):
        return abs(a - b) <= tol
    return bool(a == b)


def by_day(cal: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {d["day"]: d for d in cal["days"]}


def nov(day: int) -> str:
    return date(2026, 11, day).isoformat()


# ================================================================ 0.2 公式基础代谢


def test_bmr_formula_used_with_weight_and_profile(w: StreakWorld) -> None:
    """验收（0.2 / 0.4）：体重、身高、出生年份齐全 → bmr_source = formula，bmr_kcal = round(F)；
    S' 用 F：A 称重 80 kg → F = 1718.75，过去 S' = 2218.75。
    deficit-unify 重写：今天 Ĉ = 1718.75 + 100 + 0.5 × 300 = 1968.75，过去 C = S'。"""
    w.a_formula()
    e = energy(w.alice())
    assert e["bmr_source"] == "formula"
    assert e["bmr_kcal"] == 1719
    assert is_int(e["bmr_kcal"])
    assert e["projected_burn"] == pytest.approx(A_C_TODAY_FORMULA)  # 1968.75
    past = energy(w.alice(), ago(1))
    assert past["bmr_kcal"] == 1719
    assert past["projected_burn"] == pytest.approx(A_S_FORMULA)  # 2218.75


def test_bmr_garmin_when_no_weigh_in(w: StreakWorld) -> None:
    """验收「没有任何称重 → 用 Garmin 基础代谢，bmr_source = garmin」：过去 S' = 500 + 1800 = 2300。
    deficit-unify 重写：今天 Ĉ = 1800 + 100 + 150 = 2050。"""
    e = energy(w.alice())
    assert e["bmr_source"] == "garmin"
    assert is_int(e["bmr_kcal"])
    assert e["projected_burn"] == pytest.approx(A_C_TODAY)
    assert energy(w.alice(), ago(1))["projected_burn"] == pytest.approx(2300)


@pytest.mark.parametrize(
    "prof", [("MALE", 1990, None), ("MALE", None, 175.0), ("MALE", None, None)]
)  # fmt: skip
def test_bmr_garmin_when_profile_incomplete(
    w: StreakWorld, prof: tuple[str, int | None, float | None]
) -> None:
    """验收「资料缺身高或出生年份 → 用 Garmin 基础代谢，bmr_source = garmin」（有称重也一样）。"""
    w.a_formula()
    w.store.upsert(w.a, [profile(*prof)])
    e = energy(w.alice())
    assert e["bmr_source"] == "garmin"
    assert e["projected_burn"] == pytest.approx(A_C_TODAY)


def test_bmr_uses_trend_weight_of_that_day(w: StreakWorld) -> None:
    """验收「体重用当天的趋势体重，之后的称重不影响过去的日子」。

    D−60 … D−1 每天 80 kg；之后 D 称重 100 kg → D 的趋势 = 80 + 0.25 × 20 = 85，
    F(D) = 1768.75（不是用当天称重 100 的 1918.75）；D−1 仍是 1718.75。
    deficit-unify 重写：今天 Ĉ 用今天的 M：S' = 100 + 1768.75 × 0.5，a = 100，
    Ā = 300（过去各天用自己的 M）→ Ĉ = 1768.75 + 100 + 150 = 2018.75。"""
    w.weights(w.a, TZ_A, 60, 1, 80.0)
    c = w.alice()
    before = energy(c, ago(1))
    assert before["bmr_kcal"] == 1719
    assert energy(c)["bmr_kcal"] == 1719  # D 没有称重：沿用趋势 80
    w.weights(w.a, TZ_A, 0, 0, 100.0)
    after = energy(c, ago(1))
    assert after["bmr_kcal"] == 1719
    assert after["projected_burn"] == pytest.approx(before["projected_burn"])
    assert after["projected_burn"] == pytest.approx(A_S_FORMULA)
    e = energy(c)
    assert e["bmr_kcal"] == 1769
    assert e["bmr_source"] == "formula"
    assert e["projected_burn"] == pytest.approx(1768.75 + 100 + 150)


def test_bmr_age_from_birth_year(w: StreakWorld) -> None:
    """年龄 = 当天的年份 − 出生年份：出生年份改成 1980（46 岁）→ F 少 50 → 1668.75。
    deficit-unify 重写：Ĉ = M + a + 0.5 × Ā 里只有 M 少 50（a、Ā 不变）。"""
    w.a_formula()
    w.store.upsert(w.a, [profile("MALE", 1980, 175.0)])
    e = energy(w.alice())
    assert e["bmr_kcal"] == 1669
    assert e["projected_burn"] == pytest.approx(A_C_TODAY_FORMULA - 50)


# ================================================================ 0.3 完整度 f 与 S'


def test_today_partial_fraction_still_counts(w: StreakWorld) -> None:
    """验收「今天：步数不为空时 S' = active + F × f，f < 0.9 也照常计算」。

    公式 F = 1718.75；今天活动 2000、Garmin bmr 900（f = 0.5）→ S' = 2859.375。
    deficit-unify 重写：a = 2859.375 − 859.375 − 0 = 2000，
    Ĉ = 1718.75 + 2000 + 0.5 × 300 = 3868.75。"""
    w.a_formula()
    w.stats(w.a, D, 20000, 2000, 900)
    e = energy(w.alice())
    assert e["burn_kcal"] == round(2859.375)
    assert e["projected_burn"] == pytest.approx(3868.75)


def test_today_no_steps_burn_is_none(w: StreakWorld) -> None:
    """规格 0.3：今天步数为空 → S' = None（活动消耗再大也不计入）。
    deficit-unify 重写（1.1）：Ĉ = k × (M + Ā + E) = 1718.75 + 300 + 0。"""
    w.a_formula()
    w.stats(w.a, D, None, 5000, 900)
    e = energy(w.alice())
    assert e["burn_kcal"] is None
    assert e["projected_burn"] == pytest.approx(1718.75 + 300)


def test_b_ref_median_of_prior_14_days_with_steps(w: StreakWorld) -> None:
    """验收「b_ref 只用当天之前 14 天里步数不为空的日子，取中位数」。

    D−1 … D−14 中 D−2、D−9 步数为空（bmr 9000），其余 12 天 bmr：1600 ×5、1700、1900、2600 ×5
    → 中位数 1800（平均 2050；含步数为空的日子 2250；含 D−15 … 的 1000 会更低）。
    今天活动 2000、Garmin bmr 1440 → f = 0.8，S' = 2000 + 1718.75 × 0.8 = 3375。
    deficit-unify 重写：改为直接核对 burn_kcal = round(S')（Ĉ 还含 Ā，与 b_ref 无直接关系）。"""
    w.a_formula()
    bmr = {1: 1600, 3: 2600, 4: 1600, 5: 2600, 6: 1700, 7: 2600, 8: 1600, 10: 1900, 11: 2600,
           12: 1600, 13: 2600, 14: 1600}  # fmt: skip
    for i in range(15, 131):
        w.stats(w.a, ago(i), 8000, 500, 1000)
    for i, v in bmr.items():
        w.stats(w.a, ago(i), 8000, 500, v)
    for i in (2, 9):
        w.stats(w.a, ago(i), None, 500, 9000)
    w.stats(w.a, D, 20000, 2000, 1440)
    assert energy(w.alice())["burn_kcal"] == 3375


@pytest.mark.parametrize(("bmr", "has_data"), [(1619, False), (1620, True)])
def test_past_day_fraction_threshold(w: StreakWorld, bmr: int, has_data: bool) -> None:
    """验收「过去的日子：f < 0.9 → None（半天数据的回归用例）；f = 0.9 → 有数据」。

    b_ref = 1800：1619 → f ≈ 0.8994；1620 → f = 0.9，S' = 500 + 1718.75 × 0.9 = 2046.875。
    有饮食记录（1400）时月历为 pending / met（deficit-unify 3.4：昨天没有数据 → pending，
    原 no_data）。"""
    w.a_formula()
    w.ns.set_goal(w.a, None, 0.5)
    w.stats(w.a, ago(1), 8000, 500, bmr)
    w.logs(w.a, {1: 1400.0})
    e = energy(w.alice(), ago(1))
    day = by_day(calendar(w.alice(), "2026-11"))[nov(19)]
    if has_data:
        assert e["projected_burn"] == pytest.approx(2046.875)
        assert e["deficit_today"] == pytest.approx(646.875)
        assert day["status"] == "met"
        assert day["projected_burn"] == pytest.approx(2046.875)
    else:
        for key in ("projected_burn", "suggested_kcal", "remaining_kcal", "deficit_today",
                    "burn_kcal"):  # fmt: skip
            assert e[key] is None, key
        assert (e["steps_equiv"], e["walk_minutes"]) == (0, 0)  # 澄清 4
        assert day["status"] == "pending"
        assert day["intake"] == pytest.approx(1400)  # 澄清 6
        assert day["projected_burn"] is None
        assert day["deficit"] is None


def no_steps_regression(w: StreakWorld) -> None:
    """D−1：步数为空、活动消耗 0、Garmin bmr = b_ref = 1800（全天正好等于基础代谢），
    当天没有运动。"""
    w.stats(w.a, ago(1), None, 0, 1800)
    w.store.upsert(w.a, [act("a-ex-1", ago(1), TZ_A, 7, 0)])


def test_regression_no_steps_day_has_no_burn(w: StreakWorld) -> None:
    """验收「过去的日子：步数为空 → S' = None（回归用例：步数空、活动 0、bmr = ref → 没有消耗数据，
    不计入 B、k、ETA、月历）」：该天 C 等都为 None。
    deficit-unify 重写：今天的 Ā 不含该天（仍为 300 → Ĉ = 2050；若计入 S' = 1800，Ā ≈ 278.6）；
    该天是昨天 → 月历 pending（3.4，原 no_data）。"""
    no_steps_regression(w)
    w.ns.set_goal(w.a, None, 0.5)
    w.logs(w.a, {1: 1500.0})
    c = w.alice()
    e = energy(c, ago(1))
    for key in ("projected_burn", "suggested_kcal", "remaining_kcal", "deficit_today"):
        assert e[key] is None, key
    assert energy(c)["projected_burn"] == pytest.approx(A_C_TODAY)
    day = by_day(calendar(c, "2026-11"))[nov(19)]
    assert day["status"] == "pending"
    assert day["deficit"] is None


def test_regression_no_steps_day_not_in_eta(w: StreakWorld) -> None:
    """验收（同上）不计入 ETA：公式 F = 1718.75，D−2 … D−8 摄入 1700（缺口 518.75），D−1 是回归日
    （摄入 1000，记录完整）→ 平均缺口 518.75、完整日 7、天数 ceil(10 × 7700 ÷ 518.75) = 149。
    若 D−1 按 S' = 1718.75 计入，平均缺口会变成 543.75。"""
    w.a_formula()
    no_steps_regression(w)
    w.logs(w.a, {i: 1700.0 for i in range(2, 9)} | {1: 1000.0})
    w.ns.set_goal(w.a, 70.0, 0.5)
    wp = today_body(w.alice())["weight_progress"]
    assert wp["complete_days"] == 7
    assert wp["avg_deficit"] == pytest.approx(518.75)
    assert wp["days"] == 149


# ---------------------------------------------------------------- S' 用在所有地方


def variant_world(variant: str, *, consecutive: bool) -> StreakWorld:
    """A：D−100 … D 步数 8000、Garmin bmr 1800、活动 500；体重从 90 kg 每天降 500 ÷ 7700 kg；
    D−40 … D−1 摄入 2000（consecutive=False 时只有偶数日，k = 1）；目标 70 kg、0.5 kg/周。

    variant："base"；"total" 只改 Garmin total_kcal（+700，S' 不变）；
    "active" 活动消耗 +300（S' 变）。
    """
    w = StreakWorld()
    for i in range(0, 101):
        active = 800 if variant == "active" else 500
        total = active + 1800 + (700 if variant == "total" else 0)
        w.stats(w.a, ago(i), 8000, active, 1800, total)
    linear_weights(w.ns, w.a, ago(100), D, 90.0, -500 / 7700)
    w.logs(w.a, {i: 2000.0 for i in range(1, 41) if consecutive or i % 2 == 0})
    w.ns.set_goal(w.a, 70.0, 0.5)
    return w


def s_prime_outputs(w: StreakWorld) -> dict[str, Any]:
    c = w.alice()
    body = today_body(c)
    r = c.get("/api/trends", params={"metric": "kcal", "days": 30})
    assert r.status_code == 200, r.text
    kcal = r.json()
    cal = calendar(c, "2026-11")
    return {
        "k": body["energy"]["calibration_k"],
        "k_reason": body["energy"]["calibration_reason"],
        "avg_deficit": body["weight_progress"]["avg_deficit"],
        "kcal_points": [{"value": p["value"], "burn": p["burn"]} for p in kcal["points"]],
        "kcal_avg_deficit": kcal["summary"]["avg_deficit"],
        "calendar": [
            {key: d[key] for key in ("status", "projected_burn", "deficit")} for d in cal["days"]
        ],
    }


def test_calibration_k_uses_s_prime() -> None:
    """验收「校准系数 k … 改用 S'（旧的 total_kcal 改变时结果不变，S' 改变时结果改变）」。"""
    base = s_prime_outputs(variant_world("base", consecutive=True))
    total = s_prime_outputs(variant_world("total", consecutive=True))
    active = s_prime_outputs(variant_world("active", consecutive=True))
    assert base["k_reason"] is None and active["k_reason"] is None
    assert 0.8 < base["k"] < 1.2 and 0.8 < active["k"] < 1.2  # 没有被限制
    assert total["k"] == pytest.approx(base["k"])
    assert abs(active["k"] - base["k"]) > 0.05


@pytest.mark.parametrize("key", ["avg_deficit", "kcal_points", "kcal_avg_deficit", "calendar"])
def test_eta_kcal_trend_calendar_use_s_prime(key: str) -> None:
    """验收「ETA、kcal 趋势、月历都改用 S'（旧的 total_kcal 改变时结果不变，S' 改变时结果改变）」。
    k = 1（饮食只记偶数日）。"""
    base = s_prime_outputs(variant_world("base", consecutive=False))
    total = s_prime_outputs(variant_world("total", consecutive=False))
    active = s_prime_outputs(variant_world("active", consecutive=False))
    assert base["k"] == 1.0
    assert base["avg_deficit"] is not None
    assert close(total[key], base[key]), key
    assert not close(active[key], base[key], tol=1.0), key


def test_s_prime_shift_values() -> None:
    """S' 变化 300 → 平均缺口、kcal 趋势完整日的值、月历过去日子的预计消耗都变化 300（k = 1）。
    deficit-unify 重写：kcal 趋势 value = S' − 摄入（统一缺口，原来是 摄入 − S'）。"""
    base = s_prime_outputs(variant_world("base", consecutive=False))
    active = s_prime_outputs(variant_world("active", consecutive=False))
    assert active["avg_deficit"] - base["avg_deficit"] == pytest.approx(300, abs=0.01)
    pts = zip(active["kcal_points"], base["kcal_points"], strict=True)
    pairs = [(a["value"], b["value"]) for a, b in pts if b["value"] is not None]
    assert len(pairs) >= 10
    assert all(a - b == pytest.approx(300, abs=0.01) for a, b in pairs)  # value = S' − 摄入
    past = [(a, b) for a, b in zip(active["calendar"], base["calendar"], strict=True)
            if b["status"] in ("met", "near", "missed")]  # fmt: skip
    assert len(past) >= 5
    assert all(a["projected_burn"] - b["projected_burn"] == pytest.approx(300, abs=0.01)
               for a, b in past)  # fmt: skip


# ================================================================ 1.2 统一口径（/api/today）


def test_today_unified_formula(w: StreakWorld) -> None:
    """deficit-unify 重写（1.1、2）：今天 Ĉ = 1800 + 100 + 0.5 × 300 + 0 = 2050；E = 0 ≤ Ē = 200 →
    额度 round(2050 − 550) = 1500（= 男性下限，不算触发）；extra = E − Ē = −200（只用于显示），
    eat_back = 0（原 P = 2200、额度 1650、eat_back = −100）。"""
    e = energy(w.alice())
    assert e["projected_burn"] == pytest.approx(A_C_TODAY)
    assert e["suggested_kcal"] == A_BUDGET
    assert e["floor_applied"] is False
    assert e["target_deficit"] == pytest.approx(TARGET_D)
    assert e["extra_exercise_kcal"] == pytest.approx(-200)
    assert e["eat_back_kcal"] == pytest.approx(0)
    assert e["intake_kcal"] == 0
    assert e["remaining_kcal"] == pytest.approx(A_BUDGET)
    assert e["deficit_today"] == pytest.approx(A_C_TODAY)
    assert e["remaining_deficit"] == pytest.approx(0)
    assert (e["steps_equiv"], e["walk_minutes"]) == (0, 0)


def test_regression_over_shows_only_excess(w: StreakWorld) -> None:
    """验收「回归用例（虚构数值）：Ē = 200、E = 0、r = 0.5、已吃接近旧建议摄入 → 显示超出，
    不同时出现'还可以吃'和'还差'」。deficit-unify 重写：额度 1500，
    已吃 1700 → 还可以吃 −200（超出），
    缺口 2050 − 1700 = 350，还差 200，步行 200 ÷ 0.0625 = 3200 步、32 分钟。"""
    w.ns.add_log(w.a, D, "lunch", "x", 1700.0)
    e = energy(w.alice())
    assert e["remaining_kcal"] == pytest.approx(-200)
    assert e["deficit_today"] == pytest.approx(350)
    assert e["remaining_deficit"] == pytest.approx(200)
    assert (e["steps_equiv"], e["walk_minutes"]) == (3200, 32)
    assert not (e["remaining_kcal"] >= 0 and e["deficit_today"] < e["target_deficit"])


@pytest.mark.parametrize("intake", [0.0, 900.0, 1650.0, 1700.0, 2600.0])
def test_today_remaining_plus_target_equals_deficit(w: StreakWorld, intake: float) -> None:
    """验收「还可以吃 + D = P − 已吃（未触发下限时恒成立）」（接口层）。"""
    if intake:
        w.ns.add_log(w.a, D, "lunch", "x", intake)
    e = energy(w.alice())
    assert e["floor_applied"] is False
    assert e["remaining_kcal"] + e["target_deficit"] == pytest.approx(e["deficit_today"], abs=0.5)
    assert e["deficit_today"] == pytest.approx(e["projected_burn"] - intake)


@pytest.mark.parametrize("pct", [0, 25, 50, 75, 100])
def test_today_eat_back_pct_rest_day(w: StreakWorld, pct: int) -> None:
    """deficit-unify 重写（第 2 节，取代「吃回双向生效」）：今天没运动（E = 0 < Ē = 200），
    吃回比例不影响 Ĉ 和额度：Ĉ = 2050、额度 1500、eat_back = 0；extra = −200 只用于显示。"""
    c = w.alice()
    put_goal(c, eat_back_pct=pct)
    e = energy(c)
    assert e["projected_burn"] == pytest.approx(A_C_TODAY)
    assert e["suggested_kcal"] == A_BUDGET
    assert e["eat_back_kcal"] == pytest.approx(0)
    assert e["extra_exercise_kcal"] == pytest.approx(-200)


def test_today_more_exercise_adds(w: StreakWorld) -> None:
    """今天运动 500（> Ē = 200）：extra = 300，eat_back = 0.5 × 300 = 150。
    deficit-unify 重写：a = max(0, 1000 − 900 − 500) = 0，Ĉ = 1800 + 0 + 150 + 500 = 2450；
    额度 = round(2450 − 550 − (1 − 0.5) × 300) = 1750（原 1900）。"""
    w.store.upsert(w.a, [act("a-today", D, TZ_A, 9, 500)])
    e = energy(w.alice())
    assert e["extra_exercise_kcal"] == pytest.approx(300)
    assert e["eat_back_kcal"] == pytest.approx(150)
    assert e["projected_burn"] == pytest.approx(2450)
    assert e["suggested_kcal"] == 1750


def test_today_safety_floor_deficit_still_on_p(w: StreakWorld) -> None:
    """规格 1.2：安全下限触发时，还可以吃按额度计算，缺口仍按 Ĉ 计算；
    验收「步行建议只在还可以吃 < 0 时非 0」。

    每周 1 kg → D = 1100，round(2050 − 1100) = 950 < 1500 → 额度 1500（触发）。
    已吃 1400：还可以吃 100（不给步行建议），缺口 650，还差 450（deficit-unify 重写，
    原 800 / 300）；
    已吃 1600：超出 100 → 1600 步。"""
    c = w.alice()
    put_goal(c, weekly_rate_kg=1.0)
    w.ns.add_log(w.a, D, "lunch", "x", 1400.0)
    e = energy(c)
    assert (e["suggested_kcal"], e["floor_applied"]) == (1500, True)
    assert e["remaining_kcal"] == pytest.approx(100)
    assert e["deficit_today"] == pytest.approx(650)
    assert e["remaining_deficit"] == pytest.approx(450)
    assert (e["steps_equiv"], e["walk_minutes"]) == (0, 0)
    w.ns.add_log(w.a, D, "snack", "y", 200.0)
    e = energy(c)
    assert e["remaining_kcal"] == pytest.approx(-100)
    assert (e["steps_equiv"], e["walk_minutes"]) == (1600, 16)


def test_today_without_history() -> None:
    """「kcal_per_step 缺失时用 0.04」（接口层）。

    没有过去的数据：b_ref 用当天的值（f = 1），S' = 100 + 900 = 1000；今天运动 300。
    deficit-unify 重写：M = 900，a = max(0, 1000 − 900 − 300) = 0，Ā 按 0 → Ĉ = 900 + 300 = 1200
    （原 P = k × S + E = 1300）；额度 round(650) → 安全下限 1500；Ē 无法计算 → extra 为 None。
    已吃 1700 → 超出 200 → 5000 步。"""
    w = StreakWorld(a_history=False)
    w.store.upsert(w.a, [act("a-today", D, TZ_A, 9, 300)])
    w.ns.add_log(w.a, D, "lunch", "x", 1700.0)
    e = energy(w.alice())
    assert e["projected_burn"] == pytest.approx(1200)
    assert (e["suggested_kcal"], e["floor_applied"]) == (1500, True)
    assert e["extra_exercise_kcal"] is None
    assert e["remaining_kcal"] == pytest.approx(-200)
    assert e["deficit_today"] == pytest.approx(-500)
    assert (e["steps_equiv"], e["walk_minutes"]) == (5000, 50)


def test_today_without_history_or_stats_steps_zero() -> None:
    """澄清 4：Ĉ 为 None 时 steps_equiv / walk_minutes 精确为 0。
    deficit-unify 重写：Ē 为 None → X⁺ = 0 → eat_back = 0（第 2 节，原为 None）。"""
    w = StreakWorld(a_history=False, a_today=False)
    w.ns.add_log(w.a, D, "lunch", "x", 1700.0)
    e = energy(w.alice())
    assert e["projected_burn"] is None
    assert (e["steps_equiv"], e["walk_minutes"]) == (0, 0)
    assert e["extra_exercise_kcal"] is None
    assert e["eat_back_kcal"] == pytest.approx(0)


def test_today_without_history_or_stats() -> None:
    """验收「没有 14 天消耗数据 … S 也为 None → None」；P 为 None → 额度 None（1.5）。"""
    w = StreakWorld(a_history=False, a_today=False)
    w.store.upsert(w.a, [act("a-today", D, TZ_A, 9, 300)])
    e = energy(w.alice())
    for key in ("projected_burn", "suggested_kcal", "remaining_kcal", "deficit_today",
                "remaining_deficit"):  # fmt: skip
        assert e[key] is None, key
    assert e["floor_applied"] is False
    assert e["target_deficit"] == pytest.approx(TARGET_D)


def test_past_day_formula(w: StreakWorld) -> None:
    """deficit-unify 重写（1.1、2）：过去的日子 C = k × S' = 2300（不再另加运动）；D−1 再加一条 400
    的运动 → E = 600、Ē = 200、X⁺ = 400 → 额度 round(2300 − 550 − 0.5 × 400) = 1550；已吃 1500 →
    缺口 800（原 P = 2100、缺口 600）。"""
    w.store.upsert(w.a, [act("a-ex-1b", ago(1), TZ_A, 18, 400)])
    w.ns.add_log(w.a, ago(1), "lunch", "x", 1500.0)
    e = energy(w.alice(), ago(1))
    assert e["projected_burn"] == pytest.approx(2300)
    assert e["suggested_kcal"] == 1550
    assert e["extra_exercise_kcal"] == pytest.approx(400)
    assert e["eat_back_kcal"] == pytest.approx(200)
    assert e["deficit_today"] == pytest.approx(800)
    assert e["remaining_kcal"] == pytest.approx(50)
    assert (e["steps_equiv"], e["walk_minutes"]) == (0, 0)


def test_food_energy_matches_today(w: StreakWorld) -> None:
    """规格 3.1：饮食页顶部用同一口径：/api/food 的 energy 与 /api/today 一致。"""
    w.ns.add_log(w.a, D, "lunch", "x", 1700.0)
    c = w.alice()
    r = c.get("/api/food")
    assert r.status_code == 200, r.text
    fe, te = r.json()["energy"], energy(c)
    for key in ("projected_burn", "suggested_kcal", "remaining_kcal", "deficit_today",
                "steps_equiv", "walk_minutes"):  # fmt: skip
        assert fe[key] == te[key], key


# ================================================================ 3.2 连续达成（接口）


def streak_of(c: TestClient, day: date | None = None) -> dict[str, Any]:
    s = energy(c, day)["streak"]
    assert isinstance(s, dict), s
    return s


def test_streak_current_best_yesterday(w: StreakWorld) -> None:
    """验收「current 不含今天；yesterday_met 与 1.4 一致」「best_streak 正确」：
    D−1、D−2（正好 = D）达标，D−3 记录完整但 P 为 None（跳过），D−4 达标，D−5 接近 → current = 3；
    最长 D−10 … D−6 = 5。"""
    setup_streak_a(w)
    s = streak_of(w.alice())
    assert s == {"current": 3, "yesterday_met": True, "best": 5, "yesterday_status": "met"}
    assert is_int(s["current"]) and is_int(s["best"])


def test_streak_excludes_today(w: StreakWorld) -> None:
    """验收「current 不含今天」：今天吃多少都不改变 current / best。"""
    setup_streak_a(w)
    c = w.alice()
    before = streak_of(c)
    w.ns.add_log(w.a, D, "dinner", "feast", 5000.0)
    assert streak_of(c) == before
    w.ns.set_incomplete(w.a, D, True)
    assert streak_of(c) == before


@pytest.mark.parametrize(
    ("i", "expected"),
    [
        # deficit-unify 重写：D−3（S' 为 None）是 D−1 的前天、D−2 的昨天 → pending，计入连续
        (1, {"current": 3, "yesterday_met": True, "best": 5, "yesterday_status": "met"}),
        (2, {"current": 2, "yesterday_met": False, "best": 5, "yesterday_status": "pending"}),
        (5, {"current": 5, "yesterday_met": True, "best": 5, "yesterday_status": "met"}),
        (6, {"current": 4, "yesterday_met": True, "best": 4, "yesterday_status": "met"}),
        (11, {"current": 3, "yesterday_met": True, "best": 3, "yesterday_status": "met"}),
        (12, {"current": 2, "yesterday_met": True, "best": 2, "yesterday_status": "met"}),
        (15, {"current": 0, "yesterday_met": False, "best": 0, "yesterday_status": "missed"}),
    ],
)
def test_streak_date_param_is_today(w: StreakWorld, i: int, expected: dict[str, Any]) -> None:
    """验收「/api/today?date=X 的 streak 以 X 为今天」「best 不含今天」
    「yesterday_met 与 1.4 一致（昨天 P 为 None 时为 false）」。
    deficit-unify 重写：加 yesterday_status；昨天、前天 S' 为 None → pending（计入 current）。"""
    setup_streak_a(w)
    assert streak_of(w.alice(), ago(i)) == expected


def test_streak_flagged_and_missing_log_break(w: StreakWorld) -> None:
    """验收「没记全、没有饮食记录 → 中断连续」：以 D−5 为今天，D−11 没记全 → current = 5；
    取消没记全后 D−11（缺口 1300）达标，接上 D−12 … D−14 → 9；D−15 没有记录仍然中断。"""
    setup_streak_a(w)
    c = w.alice()
    assert streak_of(c, ago(5))["current"] == 5
    w.ns.set_incomplete(w.a, ago(11), False)
    s = streak_of(c, ago(5))
    assert s["current"] == 9
    assert s["best"] == 9
    w.logs(w.a, {15: 1500.0})
    assert streak_of(c, ago(5))["current"] == 10  # D−15 补上记录后不再中断，D−16 missed
    assert streak_of(c, ago(5))["best"] == 10


def test_streak_no_data_day_skipped_not_counted(w: StreakWorld) -> None:
    """验收「P 为 None 但记录完整 → 跳过（不中断也不累计）」：给 D−3 补上步数后它达标（缺口 1300），
    current 从 3 变成 4；反过来 D−3 没有饮食记录时会中断（current = 2）。"""
    setup_streak_a(w)
    c = w.alice()
    assert streak_of(c)["current"] == 3
    w.stats(w.a, ago(3), 8000, 500, 1800)
    assert streak_of(c)["current"] == 4


def test_streak_no_data_day_without_log_breaks() -> None:
    w = StreakWorld()
    setup_streak_a(w)
    w2 = StreakWorld()
    w2.ns.set_goal(w2.a, None, 0.5)
    w2.stats(w2.a, ago(3), None, 500, 1800)
    w2.logs(w2.a, {i: v for i, v in STREAK_A.items() if i != 3})
    w2.flag(w2.a, [11])
    assert streak_of(w.alice())["current"] == 3
    assert streak_of(w2.alice())["current"] == 2


# ================================================================ 2.2 缺口月历

STATUS_NOV_A = {
    1: "incomplete", 2: "incomplete", 3: "near", 4: "missed", 5: "incomplete",
    6: "met", 7: "met", 8: "met", 9: "incomplete",
    10: "met", 11: "met", 12: "met", 13: "met", 14: "met",
    15: "near", 16: "met", 17: "no_data", 18: "met", 19: "met", 20: "today",
    **{d: "future" for d in range(21, 31)},
}  # fmt: skip


def test_calendar_statuses(w: StreakWorld) -> None:
    """验收「返回该月全部天数，status 取值正确（含 near 的 70% 边界、today、future）」：
    11-03 缺口 385 = 0.7 × 550 → near；11-04 缺口 384 → missed；11-18 缺口 550 → met。"""
    setup_streak_a(w)
    cal = calendar(w.alice(), "2026-11")
    assert cal["month"] == "2026-11"
    assert cal["target_deficit"] == pytest.approx(TARGET_D)
    assert [d["day"] for d in cal["days"]] == [nov(i) for i in range(1, 31)]
    assert {int(d["day"][-2:]): d["status"] for d in cal["days"]} == STATUS_NOV_A


def test_calendar_day_values(w: StreakWorld) -> None:
    """days 每项 {day, status, intake, projected_burn, deficit}：
    完整日 P = 2300、deficit = P − 已吃；today / future 三个数为 None；
    incomplete 的 deficit 为 None。"""
    setup_streak_a(w)
    days = by_day(calendar(w.alice(), "2026-11"))
    for i, intake in STREAK_A.items():
        d = days[ago(i).isoformat()]
        assert set(d) >= {"day", "status", "intake", "projected_burn", "deficit"}
        if d["status"] in ("met", "near", "missed"):
            assert d["intake"] == pytest.approx(intake)
            assert d["projected_burn"] == pytest.approx(2300)
            assert d["deficit"] == pytest.approx(2300 - intake)
    assert days[nov(3)]["deficit"] == pytest.approx(385)
    assert days[nov(4)]["deficit"] == pytest.approx(384)
    for day in [nov(20), *(nov(i) for i in range(21, 31))]:
        assert (days[day]["intake"], days[day]["projected_burn"], days[day]["deficit"]) == (
            None, None, None)  # fmt: skip
    for day in (nov(1), nov(5), nov(9)):
        assert days[day]["status"] == "incomplete"
        assert days[day]["deficit"] is None


def test_calendar_summary(w: StreakWorld) -> None:
    """验收「summary 的四个数与 days 一致」：met 11、完整 14、本月最长连续 met 5（11-10 … 11-14）、
    累计缺口 = 8250（met）+ 785（near）+ 384（missed）= 9419。"""
    setup_streak_a(w)
    cal = calendar(w.alice(), "2026-11")
    s = cal["summary"]
    assert s["met_days"] == 11
    assert s["complete_days"] == 14
    assert s["best_streak"] == 5
    assert s["total_deficit_kcal"] == pytest.approx(9419)
    days = cal["days"]
    complete = [d for d in days if d["status"] in ("met", "near", "missed")]
    assert s["met_days"] == sum(d["status"] == "met" for d in days)
    assert s["complete_days"] == len(complete)
    assert s["total_deficit_kcal"] == pytest.approx(sum(d["deficit"] for d in complete))


def test_calendar_default_month_is_account_month(w: StreakWorld) -> None:
    """验收「缺省为账号时区本月」。"""
    setup_streak_a(w)
    assert calendar(w.alice())["month"] == "2026-11"
    assert calendar(w.alice())["days"] == calendar(w.alice(), "2026-11")["days"]


@pytest.mark.parametrize(
    "month",
    ["2026-13", "2026-00", "2026-1", "26-11", "abc", "2026/11", "2026-11-01", "2019-12", "2000-01",
     "2026-12", "2027-01", "0000-01"],
)  # fmt: skip
def test_calendar_invalid_month_422(w: StreakWorld, month: str) -> None:
    """验收「month 格式错误 / 早于 2020-01 / 晚于本月 → 422」。"""
    r = w.alice().get("/api/deficit/calendar", params={"month": month})
    assert r.status_code == 422, r.text


def test_calendar_earliest_month_ok(w: StreakWorld) -> None:
    """2020-01 是允许的最早月份：31 天，没有饮食记录 → 全部 incomplete，汇总为 0。"""
    cal = calendar(w.alice(), "2020-01")
    assert len(cal["days"]) == 31
    assert {d["status"] for d in cal["days"]} == {"incomplete"}
    s = cal["summary"]
    assert (s["met_days"], s["complete_days"], s["best_streak"]) == (0, 0, 0)
    assert s["total_deficit_kcal"] == pytest.approx(0)


@pytest.mark.parametrize(("month", "n"), [("2026-02", 28), ("2024-02", 29), ("2026-10", 31),
                                          ("2026-09", 30)])  # fmt: skip
def test_calendar_month_lengths(w: StreakWorld, month: str, n: int) -> None:
    cal = calendar(w.alice(), month)
    assert cal["month"] == month
    assert len(cal["days"]) == n
    assert cal["days"][0]["day"] == f"{month}-01"
    assert "today" not in {d["status"] for d in cal["days"]}
    assert "future" not in {d["status"] for d in cal["days"]}


def test_calendar_timezone_month_boundary() -> None:
    """验收「跨时区：账号时区已是 1 号而 UTC 还是上月最后一天时，本月按账号时区」。

    UTC 2026-11-30 17:00 = 上海 12-01 01:00 = 伦敦 11-30 17:00。"""
    w = StreakWorld(Clock(datetime(2026, 11, 30, 17, 0, tzinfo=UTC)))
    alice, bob = w.alice(), w.bob()
    cal = calendar(alice)
    assert cal["month"] == "2026-12"
    assert len(cal["days"]) == 31
    assert cal["days"][0]["status"] == "today"
    assert {d["status"] for d in cal["days"][1:]} == {"future"}
    assert calendar(alice, "2026-12")["month"] == "2026-12"
    cal_b = calendar(bob)
    assert cal_b["month"] == "2026-11"
    assert by_day(cal_b)[nov(30)]["status"] == "today"
    r = bob.get("/api/deficit/calendar", params={"month": "2026-12"})
    assert r.status_code == 422, r.text


def test_calendar_requires_login(w: StreakWorld) -> None:
    r = TestClient(w.app).get("/api/deficit/calendar", params={"month": "2026-11"})
    assert r.status_code == 401


# ================================================================ 0.5 HRV 基线进度


def hrv_nights_of(c: TestClient, day: date | None = None) -> tuple[Any, Any]:
    rec = today_body(c, day)["recovery"]
    return rec.get("hrv_nights", "missing"), rec["reason"]


def setup_hrv_12(w: StreakWorld) -> None:
    """A：D−1 … D−11 和 D−30 有效 HRV（12 晚）；D−12 的 HRV 为 0（无效）；D−31 有效但在窗口外；
    今天 D 也有 HRV（不计入"当天之前"）。"""
    w.hrv(w.a, {i: 50.0 + i for i in range(1, 12)} | {30: 55.0, 12: 0.0, 31: 56.0, 0: 58.0})


def test_hrv_nights_12_baseline_building(w: StreakWorld) -> None:
    """验收「hrv_nights = 当天之前 30 天里 HRV > 0 的晚数；12 晚时（接口）hrv_nights = 12」。"""
    setup_hrv_12(w)
    nights, reason = hrv_nights_of(w.alice())
    assert reason == "baseline_building"
    assert nights == 12
    assert is_int(nights)


def test_hrv_nights_window_follows_date(w: StreakWorld) -> None:
    """以 D−1 为当天：窗口 D−31 … D−2 → D−2 … D−11（10）+ D−30 + D−31 = 12；
    以 D−11 为当天：D−12 是 0、D−30、D−31 → 2。"""
    setup_hrv_12(w)
    assert hrv_nights_of(w.alice(), ago(1))[0] == 12
    assert hrv_nights_of(w.alice(), ago(11))[0] == 2


def test_hrv_nights_returned_when_score_available(w: StreakWorld) -> None:
    """规格 0.5：其他情况也返回该字段：14 晚 → 有恢复分，hrv_nights = 14；没有 HRV → 0。"""
    assert hrv_nights_of(w.alice())[0] == 0
    setup_hrv_12(w)
    w.hrv(w.a, {12: 49.0, 13: 51.0})
    nights, reason = hrv_nights_of(w.alice())
    assert reason != "baseline_building"
    assert today_body(w.alice())["recovery"]["score"] is not None
    assert nights == 14


def test_hrv_nights_in_daily_summary(w: StreakWorld) -> None:
    """规格 0.5：hrv_nights 在 daily_summary 的恢复分里（report 层）。"""
    setup_hrv_12(w)
    s = daily_summary(w.store, w.a, D)
    assert s.recovery.reason == "baseline_building"
    assert s.recovery.hrv_nights == 12


def test_hrv_nights_isolation(w: StreakWorld) -> None:
    """验收「所有新字段只用本人数据」：B 有 30 晚 HRV，不影响 A 的 12。"""
    setup_hrv_12(w)
    w.hrv(w.b, {i: 80.0 + i % 5 for i in range(0, 40)})
    assert hrv_nights_of(w.alice())[0] == 12
    assert hrv_nights_of(w.bob())[0] == 30


# ================================================================ 多账号与兼容


def test_isolation_energy_bmr_and_streak(w: StreakWorld) -> None:
    """验收「所有新字段、新接口只用本人数据」：A 没有称重（garmin），B 有称重和完整资料（formula）；
    两人同一天都有饮食记录。"""
    setup_streak_a(w)
    setup_streak_b(w)
    alice, bob = w.alice(), w.bob()
    ea, eb = energy(alice), energy(bob)
    assert ea["bmr_source"] == "garmin"
    assert ea["projected_burn"] == pytest.approx(A_C_TODAY)
    assert eb["bmr_source"] == "formula"
    assert eb["bmr_kcal"] == 1240
    # deficit-unify 重写：B 今天 f = 100 ÷ 1300，S' = 20 + 1240.25 × f，a = 20，Ā = 300 →
    # Ĉ = 1240.25 + 20 + (1 − f) × 300；额度 round(Ĉ − 275) = 1262（原 P = 1540.25、额度 1265）
    f = 100 / 1300
    eb_c = 1240.25 + 20 + (1 - f) * 300
    assert eb["projected_burn"] == pytest.approx(eb_c)
    assert eb["target_deficit"] == pytest.approx(B_TARGET_D)
    assert (eb["suggested_kcal"], eb["floor_applied"]) == (round(eb_c - 275), False)
    assert ea["streak"] == {"current": 3, "yesterday_met": True, "best": 5,
                            "yesterday_status": "met"}  # fmt: skip
    # B：D−1 达标（340.25 ≥ 275），D−2 接近（240.25），D−3、D−4 达标
    assert eb["streak"] == {"current": 1, "yesterday_met": True, "best": 2,
                            "yesterday_status": "met"}  # fmt: skip


def test_isolation_calendar(w: StreakWorld) -> None:
    setup_streak_a(w)
    setup_streak_b(w)
    cal_b = calendar(w.bob(), "2026-11")
    assert cal_b["target_deficit"] == pytest.approx(B_TARGET_D)
    days = by_day(cal_b)
    assert [days[nov(i)]["status"] for i in (16, 17, 18, 19, 20, 21)] == [
        "met", "met", "near", "met", "today", "future"]  # fmt: skip
    assert days[nov(19)]["projected_burn"] == pytest.approx(B_S)
    assert days[nov(19)]["deficit"] == pytest.approx(B_S - 1200)
    others = {days[nov(i)]["status"] for i in range(1, 16)}
    assert others == {"incomplete"}
    s = cal_b["summary"]
    assert (s["met_days"], s["complete_days"], s["best_streak"]) == (3, 4, 2)
    assert s["total_deficit_kcal"] == pytest.approx(3 * (B_S - 1200) + (B_S - 1300))
    assert calendar(w.alice(), "2026-11")["summary"]["met_days"] == 11


def test_no_goal_account_still_works(w: StreakWorld) -> None:
    """验收「未设置减重目标的账号：energy 原有行为不报错」：A、B 都没有 weight_goal 行，
    按默认 0.5 kg/周照常计算；澄清 8：后端始终返回 streak（是否显示由前端决定）。"""
    for c in (w.alice(), w.bob()):
        body = today_body(c)
        e = body["energy"]
        assert e["target_deficit"] == pytest.approx(TARGET_D)
        assert e["projected_burn"] is not None
        assert set(e["streak"]) == {"current", "yesterday_met", "best", "yesterday_status"}
        r = c.get("/api/deficit/calendar")
        assert r.status_code == 200, r.text


OLD_TOP_KEYS = (
    "recovery", "strain", "strain_target", "sleep_score", "sleep_hours", "sleep_need_hours",
    "sleep_stages", "sleep_start_utc", "sleep_end_utc", "activities", "burn_kcal", "day",
    "energy", "weight_progress", "hrv", "resting_hr", "resp",
)  # fmt: skip


def test_today_old_fields_kept_with_types(w: StreakWorld) -> None:
    """验收「原有 /api/today 字段都还在（含 remaining_deficit），类型不变」，并检查新字段类型。"""
    w.ns.add_log(w.a, D, "lunch", "x", 1700.0)
    body = today_body(w.alice())
    for key in OLD_TOP_KEYS:
        assert key in body, key
    e = body["energy"]
    nums = ("intake_kcal", "remaining_kcal", "deficit_kcal", "ratio", "calibration_k",
            "target_deficit", "deficit_today", "projected_burn", "remaining_deficit",
            "extra_exercise_kcal", "eat_back_kcal")  # fmt: skip
    for key in nums:
        assert is_num(e[key]), (key, e[key])
    for key in ("burn_kcal", "suggested_kcal", "steps_equiv", "walk_minutes", "bmr_kcal"):
        assert is_int(e[key]), (key, e[key])
    assert e["status"] in ("under", "over")
    assert isinstance(e["floor_applied"], bool)
    assert e["complete"] is True
    assert set(e["meals"]) == {"breakfast", "lunch", "dinner", "snack"}
    assert e["calibration_reason"] is None or isinstance(e["calibration_reason"], str)
    assert e["bmr_source"] in ("formula", "garmin")
    s = e["streak"]
    assert set(s) == {"current", "yesterday_met", "best", "yesterday_status"}  # deficit-unify
    assert is_int(s["current"]) and is_int(s["best"]) and isinstance(s["yesterday_met"], bool)
    assert "hrv_nights" in body["recovery"]


def test_streak_shape_with_no_history() -> None:
    """边界：没有任何数据的账号 → streak = {0, False, 0}，月历 200。"""
    w = StreakWorld(a_history=False, a_today=False)
    c = w.alice()
    assert energy(c)["streak"] == {"current": 0, "yesterday_met": False, "best": 0,
                                   "yesterday_status": "skipped"}  # fmt: skip
    cal = calendar(c, "2026-11")
    assert cal["summary"]["met_days"] == 0
    assert len(cal["days"]) == 30


def test_bob_today_in_london(w: StreakWorld) -> None:
    """B 的"今天"按伦敦时间（04:00 仍是 D）：streak 以 D 为今天。"""
    setup_streak_b(w)
    w.ns.add_log(w.b, D, "lunch", "x", 100.0)
    assert energy(w.bob())["streak"]["yesterday_met"] is True
    assert energy(w.bob(), D - timedelta(days=1))["streak"]["yesterday_met"] is False  # D−2 near


# ================================================================ 澄清（2026-12-20）


def test_garmin_mode_today_partial_uses_b_ref() -> None:
    """澄清 1：garmin 模式 S' = active + b_ref × f，bmr_kcal = round(b_ref)。

    A 没有称重，b_ref = 1800；今天活动 2000、Garmin bmr 900 → f = 0.5，S' = 2000 + 900 = 2900
    （若误用当天 bmr：2000 + 900 × 0.5 = 2450）。澄清 2：burn_kcal = round(S') = 2900。
    deficit-unify 重写：a = 2900 − 900 − 0 = 2000，
    Ĉ = 1800 + 2000 + 0.5 × 300 = 3950（原 3000）。"""
    w = StreakWorld()
    w.stats(w.a, D, 20000, 2000, 900)
    e = energy(w.alice())
    assert e["bmr_source"] == "garmin"
    assert e["bmr_kcal"] == 1800
    assert e["burn_kcal"] == 2900
    assert e["projected_burn"] == pytest.approx(3950)


def test_garmin_mode_default_today_burn_and_bmr(w: StreakWorld) -> None:
    """澄清 1、2：默认数据今天 f = 900 ÷ 1800 = 0.5 → S' = 100 + 1800 × 0.5 = 1000，
    bmr_kcal 1800。"""
    e = energy(w.alice())
    assert e["bmr_kcal"] == 1800
    assert e["burn_kcal"] == 1000


def test_garmin_mode_bmr_above_b_ref_capped(w: StreakWorld) -> None:
    """澄清 1：当天 Garmin bmr > b_ref 时 f = 1，S' = active + b_ref（不是 active + 当天 bmr）。

    过去 D−1：Garmin bmr 2500 > b_ref 1800 → S' = 500 + 1800 = 2300（不是 3000），C = 2300；
    bmr_kcal = 1800。今天：活动 2000、Garmin bmr 2500 → S' = 3800。
    deficit-unify 重写：今天 f = 1 且 S' ≥ M + E → Ĉ = S' = 3800（原 3900）。"""
    w.stats(w.a, ago(1), 8000, 500, 2500)
    w.stats(w.a, D, 20000, 2000, 2500)
    c = w.alice()
    past = energy(c, ago(1))
    assert past["bmr_kcal"] == 1800
    assert past["burn_kcal"] == 2300
    assert past["projected_burn"] == pytest.approx(2300)
    e = energy(c)
    assert e["bmr_kcal"] == 1800
    assert e["burn_kcal"] == 3800
    assert e["projected_burn"] == pytest.approx(3800)


def test_burn_kcal_is_rounded_s_prime_formula(w: StreakWorld) -> None:
    """澄清 2：formula 模式 burn_kcal = round(S')：今天 100 + 1718.75 × 0.5 = 959.375 → 959；
    D−1 = 500 + 1718.75 = 2218.75 → 2219。kcal 趋势的 burn 相同；步数为空的日子为 None。"""
    w.a_formula()
    w.stats(w.a, ago(2), None, 500, 1800)
    c = w.alice()
    assert energy(c)["burn_kcal"] == 959
    assert energy(c, ago(1))["burn_kcal"] == 2219
    assert energy(c, ago(2))["burn_kcal"] is None
    r = c.get("/api/trends", params={"metric": "kcal", "days": 7})
    assert r.status_code == 200, r.text
    pts = {p["day"]: p for p in r.json()["points"]}
    assert pts[D.isoformat()]["burn"] == pytest.approx(959)
    assert pts[ago(1).isoformat()]["burn"] == pytest.approx(2219)
    assert pts[ago(2).isoformat()]["burn"] is None


def test_calendar_best_streak_skips_no_data(w: StreakWorld) -> None:
    """澄清 6：summary.best_streak 与 best_streak() 同规则，no_data 跳过。

    在 STREAK_A 基础上把 11-15（D−5）改成达标：11-10 … 11-16 met（7 天），11-17 no_data（跳过），
    11-18、11-19 met → 本月最长 9（不跳过只有 7）；streak.current 也是 9。"""
    w.ns.set_goal(w.a, None, 0.5)
    w.stats(w.a, ago(3), None, 500, 1800)
    w.logs(w.a, {**STREAK_A, 5: 1500.0})
    w.flag(w.a, [11])
    c = w.alice()
    assert calendar(c, "2026-11")["summary"]["best_streak"] == 9
    assert energy(c)["streak"]["current"] == 9


def test_calendar_incomplete_and_no_data_values(w: StreakWorld) -> None:
    """澄清 6：incomplete / no_data 的 intake = 当天已记总量（没有记录为 None），projected_burn = P
    （可为 None），deficit 为 None。

    11-09 标了没记全（已记 1000，P = 2300）；11-05 没有记录（P = 2300）；11-17 no_data（已记 1000，
    步数为空 → P None）。"""
    setup_streak_a(w)
    days = by_day(calendar(w.alice(), "2026-11"))
    d9, d5, d17 = days[nov(9)], days[nov(5)], days[nov(17)]
    assert (d9["status"], d9["intake"], d9["deficit"]) == ("incomplete", pytest.approx(1000), None)
    assert d9["projected_burn"] == pytest.approx(2300)
    assert (d5["status"], d5["intake"], d5["deficit"]) == ("incomplete", None, None)
    assert d5["projected_burn"] == pytest.approx(2300)
    assert (d17["status"], d17["intake"]) == ("no_data", pytest.approx(1000))
    assert (d17["projected_burn"], d17["deficit"]) == (None, None)


def calibration_world(d5: tuple[int | None, int, int], d6: tuple[int | None, int, int]) -> float:
    """variant_world("base", consecutive=True) 的数据，再覆盖 D−5、D−6 的 (步数, 活动, Garmin bmr)；
    返回今天的校准系数 k。"""
    w = variant_world("base", consecutive=True)
    w.stats(w.a, ago(5), *d5)
    w.stats(w.a, ago(6), *d6)
    e = energy(w.alice())
    assert e["calibration_reason"] is None
    return float(e["calibration_k"])


def test_calibration_ignores_days_without_s_prime() -> None:
    """澄清 7：S' 为 None 的日子不进入校准：D−5 步数为空、D−6 只有半天（f = 0.5 < 0.9）时，
    这两天的活动消耗再大也不影响 k；它们有完整数据时活动消耗会改变 k。"""
    base = calibration_world((None, 500, 1800), (8000, 500, 900))
    noisy = calibration_world((None, 6000, 1800), (8000, 6000, 900))
    valid = calibration_world((8000, 6000, 1800), (8000, 6000, 1800))
    assert noisy == pytest.approx(base, abs=1e-9)
    assert abs(valid - base) > 0.01


# ================================================================ Codex 审查（PR #45）回归


def sparse_s_prime_world(extra: float) -> StreakWorld:
    """variant_world("base", consecutive=True)：D−40 … D−1 每天摄入 2000（全部完整）。
    D−28 … D−1 里只有 D−4、D−11、D−18、D−25 有 S'，其余 24 天步数为空（S' 为 None）；
    extra > 0 时给这 24 天各加一条 extra kcal 的记录。"""
    w = variant_world("base", consecutive=True)
    keep = {4, 11, 18, 25}
    for i in range(1, 29):
        if i not in keep:
            w.stats(w.a, ago(i), None, 500, 1800)
            if extra:
                w.ns.add_log(w.a, ago(i), "snack", f"extra-{i}", extra)
    return w


def test_calibration_breaks_interval_on_days_without_s_prime() -> None:
    """Codex P2 / 澄清 7：S' 为 None 的日子在校准里视同记录不完整、断开区间。

    28 天窗口里饮食全部完整，但有 S' 的只有 4 天（互不相邻）→ 最长区间 1 天 < 14 →
    k = 1、calibration_insufficient_days；只改无 S' 日子的摄入，k 和原因都不变。"""
    out = []
    for extra in (0.0, 1000.0):
        e = energy(sparse_s_prime_world(extra).alice())
        out.append((e["calibration_k"], e["calibration_reason"]))
    assert out[0] == (1.0, "calibration_insufficient_days")
    assert out[1] == out[0]


def old_logs_world(days: list[int]) -> StreakWorld:
    """A：把消耗数据补到 D−420；只在 days（D − i）记一条 1000 kcal（P ≥ 2300，必然达标）。"""
    w = StreakWorld()
    w.ns.set_goal(w.a, None, 0.5)
    w.store.upsert(w.a, [srow(ago(i), 8000, 500, 1800) for i in range(131, 421)])
    w.logs(w.a, {i: 1000.0 for i in days})
    return w


def test_streak_best_ignores_runs_older_than_365_days() -> None:
    """Codex P2 / 规格 3.2：best = 今天之前 365 天里的最长连续。
    只在 D−400、D−399 达标，最近一年没有饮食记录 → best = 0，current = 0。"""
    s = energy(old_logs_world([400, 399]).alice())["streak"]
    # deficit-unify：有饮食记录的账号，昨天没有记录 → 记录不完整 → missed
    assert s == {"current": 0, "yesterday_met": False, "best": 0, "yesterday_status": "missed"}


def test_streak_best_365_day_boundary() -> None:
    """边界：D−367 … D−364 连续达标 4 天；today−365 计入、today−366 不计入 → best = 2
    （D−365、D−364）。"""
    s = energy(old_logs_world([367, 366, 365, 364]).alice())["streak"]
    assert s == {"current": 0, "yesterday_met": False, "best": 2, "yesterday_status": "missed"}


# ================================================================ 验收补充（/verify）


@pytest.mark.parametrize(
    ("intake", "flag", "expected"),
    [
        (
            1700.0,
            False,
            {"current": 1, "yesterday_met": True, "best": 1, "yesterday_status": "met"},
        ),
        (
            1900.0,
            False,
            {"current": 0, "yesterday_met": False, "best": 0, "yesterday_status": "missed"},
        ),  # near
        (
            1000.0,
            True,
            {"current": 0, "yesterday_met": False, "best": 0, "yesterday_status": "missed"},
        ),  # 没记全
    ],
)
def test_streak_first_log_is_yesterday(
    w: StreakWorld, intake: float, flag: bool, expected: dict[str, Any]
) -> None:
    """边界：第一条饮食记录就在昨天（D−1，P = 2300）。"""
    w.ns.set_goal(w.a, None, 0.5)
    w.logs(w.a, {1: intake})
    if flag:
        w.flag(w.a, [1])
    assert energy(w.alice())["streak"] == expected


def test_garmin_mode_no_history_b_ref_is_own_value() -> None:
    """规格 0.3 / 澄清 1：没有任何历史时 b_ref 用当天的 Garmin bmr（900）→ f = 1，
    S' = 100 + 900 = 1000，bmr_kcal = round(b_ref) = 900，bmr_source = garmin。
    deficit-unify：Ĉ = 900 + a（100）+ 0 + 0 = 1000（f = 1，数值不变）。"""
    w = StreakWorld(a_history=False)
    e = energy(w.alice())
    assert e["bmr_source"] == "garmin"
    assert e["bmr_kcal"] == 900
    assert e["burn_kcal"] == 1000
    assert e["projected_burn"] == pytest.approx(1000)


def test_food_energy_has_same_streak_and_bmr(w: StreakWorld) -> None:
    """规格 3.1：/api/food 的 energy 与 /api/today 同口径，包括 streak、bmr_kcal、bmr_source。"""
    setup_streak_a(w)
    c = w.alice()
    for day in (None, ago(5)):
        r = c.get("/api/food", params={"date": day.isoformat()} if day else {})
        assert r.status_code == 200, r.text
        fe, te = r.json()["energy"], energy(c, day)
        for key in ("streak", "bmr_kcal", "bmr_source", "burn_kcal"):
            assert fe[key] == te[key], (day, key)
    assert energy(c, ago(5))["streak"] == {"current": 5, "yesterday_met": True, "best": 5,
                                           "yesterday_status": "met"}  # fmt: skip


@pytest.mark.parametrize(("i", "expected"), [(30, 1), (31, 0), (1, 1)])
def test_hrv_nights_window_exactly_30_days(w: StreakWorld, i: int, expected: int) -> None:
    """hrv_nights 窗口 = 当天之前 30 天（D−30 计入，D−31 不计入）。"""
    w.hrv(w.a, {i: 55.0})
    assert hrv_nights_of(w.alice())[0] == expected


def test_calendar_current_month_after_today_is_future(w: StreakWorld) -> None:
    """当月今天之后的日子都是 future，三个数为 None，且不计入 summary（即使有饮食记录）。"""
    setup_streak_a(w)
    w.ns.add_log(w.a, D + timedelta(days=2), "lunch", "later", 100.0)
    cal = calendar(w.alice(), "2026-11")
    fut = [d for d in cal["days"] if d["day"] > D.isoformat()]
    assert len(fut) == 10
    assert all(
        (d["status"], d["intake"], d["projected_burn"], d["deficit"])
        == ("future", None, None, None)
        for d in fut
    )
    assert cal["summary"]["met_days"] == 11
