"""deficit-health PR A 的验收测试（docs/specs/deficit-health.md「PR A」）。

依据「PR A 实现约定（2026-11-22）」的公开接口，数据集见 tests/deficitworld.py。
界面（环、卡片顺序、"我的"页、算法说明页内容）由 Lead 用 Playwright 冒烟测试，这里只测
算法说明静态页能打开。

规格缺口按「PR A 规格缺口决议（2026-11-22）」：
- 决议 1：吃回对所有日子生效；决议 2：energy_day(…, *, today=None)，day == today 按今天算
- 决议 3：extra_exercise_kcal = X，eat_back_kcal = 比例 ÷ 100 × X
- 决议 4：过去的日子没有消耗数据时 projected_burn 等相关字段（含步数、分钟）为 None
- 决议 5：今天没有 14 天消耗历史时的 None 规则；决议 6：goal_reached → days 0、eta 今天
- 决议 7：/api/trends?metric=eta → {metric, days, points}，没有 summary；决议 8：null → 422
- 决议 9：/algorithms.html；决议 10：no_goal 时 history 30 项；决议 12：kcal ≤ 0 → (0, 0)

docs/specs/deficit-streak.md 取代了"建议摄入"、"预计全天消耗"、"吃回比例"的公式（2026-12-19）：
标注「deficit-streak 重写」的用例按新规格 1.2 / 1.3 重新计算期望值（规格 1.5 要求 Tester 重写）；
projected_burn 的纯函数用例按新签名移到 tests/test_deficit_streak_metrics.py。

docs/specs/weight-fix.md 6.1 把预计天数的"30 天等权平均缺口"改为半衰期 7 天的加权平均
（2026-12-21）：标注「weight-fix 重写」的用例改用 deficitworld.ref_avg / ref_days（加权）的期望值，
原测试意图（窗口、排除项、比昨天的方向等）不变。

docs/specs/energy-simple.md（2026-12-25）把预计达成改为按称重回归（第 2 节），删除 eta_days、
avg_deficit、complete_days：标注「energy-simple 重写」的用例按新规则重写，按饮食缺口构造期望值的
用例删除（新规则的用例见 tests/test_energy_simple_*.py）。

docs/specs/deficit-unify.md 统一了缺口口径（2026-12-25）：今天 Ĉ = k × (M + a + (1 − f) × Ā + E)，
过去 C = k × S'，额度 Q₀ = round(C − D − (1 − r) × k × X⁺)，吃回只作用在多做的运动上；
suggested_intake 被删除。标注「deficit-unify 重写」的用例按新公式重新计算期望值（参考值见
tests/unifyworld.py 的 DW_*），原测试意图不变；新公式本身的用例见 tests/test_deficit_unify_*.py。
"""

from __future__ import annotations

import dataclasses
import inspect
import math
import sqlite3
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest
from deficitworld import (
    A_B,
    A_BURN_TODAY,
    A_NO_BURN_DAY,
    A_PER_STEP,
    A_X,
    B_BURN_TODAY,
    B_E,
    B_PER_STEP,
    PROGRESS_INTAKES,
    TARGET,
    TARGET_D,
    TREND,
    DeficitWorld,
    act,
    ago,
    flat_weights,
    linear_burn_world,
    log_intakes,
    setup_progress,
    stats,
)
from nutritionworld import energy_json, energy_mod, g, morning_utc, nutrition_store, report_energy
from unifyworld import DW_ABAR, DW_B_C_TODAY, DW_B_Q0_TODAY, DW_C_TODAY, DW_Q0_TODAY
from webworld import TZ_A, D, window

from garmin_recovery.storage.db import Store

NEW_ENERGY_KEYS = {
    "target_deficit", "deficit_today", "projected_burn", "remaining_deficit",
    "extra_exercise_kcal", "eat_back_kcal", "steps_equiv", "walk_minutes",
}  # fmt: skip
OLD_ENERGY_KEYS = {
    "intake_kcal", "burn_kcal", "suggested_kcal", "remaining_kcal", "deficit_kcal", "ratio",
    "status", "floor_applied", "complete", "meals",
}  # fmt: skip
# energy-simple 4.2：avg_deficit、complete_days 删除，
# 新增 mode、note、rate_kg_per_week、plan_rate_kg
PROGRESS_KEYS = {
    "target_kg", "trend_kg", "remaining_kg", "days", "eta", "delta_vs_yesterday", "reason",
    "history", "mode", "note", "rate_kg_per_week", "plan_rate_kg",
}  # fmt: skip
PCTS = (0, 25, 50, 75, 100)


def E() -> Any:
    return energy_mod()


def R() -> Any:
    return report_energy()


@pytest.fixture
def dw() -> DeficitWorld:
    return DeficitWorld()


def steps_for(kcal: float, per_step: float) -> tuple[int, int]:
    steps = math.ceil(kcal / per_step)
    return steps, math.ceil(steps / 100)


def itemgetter_steps(e: dict[str, Any]) -> tuple[Any, Any]:
    return e["steps_equiv"], e["walk_minutes"]


def put_goal(c: Any, **body: Any) -> Any:
    body.setdefault("target_kg", None)
    body.setdefault("weekly_rate_kg", 0.5)
    return c.put("/api/goal", json=body)


def today_json(c: Any) -> dict[str, Any]:
    r = c.get("/api/today")
    assert r.status_code == 200, r.text
    return dict(r.json())


def progress(dw: DeficitWorld, today: date = D, account_id: int | None = None) -> dict[str, Any]:
    wp = R().weight_progress(dw.store, dw.a if account_id is None else account_id, today)
    assert isinstance(wp, dict), wp
    return wp


# ================================================================ A1 纯函数：target_deficit


@pytest.mark.parametrize(
    ("rate", "expected"), [(0.5, 550.0), (0.25, 275.0), (1.0, 1100.0), (0.0, 0.0), (0.7, 770.0)]
)
def test_target_deficit(rate: float, expected: float) -> None:
    """D = 每周减重目标 × 7700 ÷ 7。"""
    assert E().target_deficit(rate) == pytest.approx(expected)


# ======================================================== 吃回（原 suggested_intake 新参数）
# deficit-unify 删除了 suggested_intake；吃回改为只作用在多做的运动上（第 2 节），见 budget。


@pytest.mark.parametrize(("pct", "bonus"), [(0, 0), (25, 100), (50, 200), (75, 300), (100, 400)])
def test_budget_eat_back(pct: int, bonus: int) -> None:
    """deficit-unify 重写：C = 2500（已含当天运动 E = 400，Ē = 0）→
    Q₀ = round(2500 − 550 − (1 − r) × 400) = 1550 + r × 400。"""
    q, q0, floor = E().budget(2500.0, 400.0, 0.0, 1.0, 0.5, pct, "MALE")
    assert isinstance(q0, int)
    assert (q, q0, floor) == (1550 + bonus, 1550 + bonus, False)


# ================================================================ projected_burn
# deficit-streak 1.5：签名改为 projected_burn(…, k, eat_back_pct, *, is_today)，旧的
# test_projected_burn 按新规格重写在 tests/test_deficit_streak_metrics.py（test_projected_burn_*）。


# ================================================================ walk_equivalent


@pytest.mark.parametrize(
    ("kcal", "per_step", "expected"),
    [
        (250.0, 0.075, (3334, 34)),  # 3333.3 → 3334 步，33.34 → 34 分钟
        (300.0, 0.05, (6000, 60)),
        (1.0, 0.075, (14, 1)),
        (0.0, 0.075, (0, 0)),
        (0.0, None, (0, 0)),
        (-5.0, 0.075, (0, 0)),  # 决议 12：kcal ≤ 0 → (0, 0)
        (-100.0, None, (0, 0)),
        (250.0, None, (6250, 63)),  # 没有数据：0.04 kcal/步
        (250.0, 0.0, (6250, 63)),
        (250.0, -0.1, (6250, 63)),
        (100.0, None, (2500, 25)),
        (1.0, None, (25, 1)),
    ],
)
def test_walk_equivalent(kcal: float, per_step: float | None, expected: tuple[int, int]) -> None:
    """步数 = ceil(kcal ÷ 每步消耗)，每步消耗 None 或 ≤ 0 时用 0.04；分钟 = ceil(步数 ÷ 100)。"""
    out = E().walk_equivalent(kcal, per_step)
    assert tuple(out) == expected
    assert all(isinstance(v, int) for v in out)


# energy-simple 3 / 4.1：eta_days 删除（预计达成改按称重，见 eta_by_weight），
# 原 test_eta_days 删除，新用例见 tests/test_energy_simple_metrics.py。


def test_new_functions_document_formulas() -> None:
    """AGENTS.md：指标算法在 docstring 写明公式。"""
    # energy-simple：eta_days → eta_by_weight
    for name in ("target_deficit", "projected_burn_today", "walk_equivalent", "eta_by_weight"):
        doc = inspect.getdoc(getattr(E(), name)) or ""
        assert "=" in doc and len(doc) >= 20, name
    assert "7700" in (inspect.getdoc(E().target_deficit) or "").replace(",", "")
    assert "0.04" in (inspect.getdoc(E().walk_equivalent) or "")


# ================================================================ EnergyDay 新字段


def test_energy_day_has_new_fields() -> None:
    names = {f.name for f in dataclasses.fields(R().EnergyDay)}
    assert names >= NEW_ENERGY_KEYS
    assert names >= OLD_ENERGY_KEYS


def test_today_energy_formulas(dw: DeficitWorld) -> None:
    """验收：B = 2500、Ē = 100、E = 500、k = 1、D = 550、比例 50% → 手算一致。

    - 平时运动消耗不含今天、跳过没有消耗数据的 D−10、不含 14 天以前的 D−15
    - 运动按本地日期汇总（上海 07:00 的运动属于今天），kcal 为空当 0
    - 每步消耗跳过步数为空的 D−10，不含今天和 D−15

    deficit-unify 重写：Ĉ = M + a + (1 − f) × Ā + E = 1900 + 0 + (800 ÷ 1900) × 6600 ÷ 13 + 500
    ≈ 2613.77（a = max(0, 1200 − 1100 − 500) = 0）；Q₀ = round(Ĉ − 550 − 0.5 × 400) = 1864；
    吃回 = 0.5 × 400；步行建议按"超出"（还可以吃 = 1864 − 2600 = −736）计算。
    """
    c = dw.alice()
    dw.ns.add_log(dw.a, D, "lunch", "x", 2600.0)
    e = energy_json(dw, c)
    assert set(e) >= NEW_ENERGY_KEYS | OLD_ENERGY_KEYS
    assert e["target_deficit"] == pytest.approx(TARGET_D)
    assert e["extra_exercise_kcal"] == pytest.approx(A_X)  # E − Ē
    assert e["eat_back_kcal"] == pytest.approx(A_X / 2)
    assert e["suggested_kcal"] == DW_Q0_TODAY
    assert e["floor_applied"] is False
    assert e["projected_burn"] == pytest.approx(DW_C_TODAY)
    assert e["deficit_today"] == pytest.approx(DW_C_TODAY - 2600)  # ≈ 13.77
    assert e["remaining_deficit"] == pytest.approx(TARGET_D - (DW_C_TODAY - 2600))
    assert (e["steps_equiv"], e["walk_minutes"]) == steps_for(2600 - DW_Q0_TODAY, A_PER_STEP)
    # 原有字段含义不变
    assert e["intake_kcal"] == pytest.approx(2600)
    assert e["burn_kcal"] == A_BURN_TODAY
    assert e["remaining_kcal"] == pytest.approx(DW_Q0_TODAY - 2600)


def test_today_no_intake_remaining_zero(dw: DeficitWorld) -> None:
    """还差 = max(0, D − 今日缺口)：什么都没吃时缺口 Ĉ ≈ 2613.77 > 550 → 还差 0、0 步。
    deficit-unify 重写：缺口 = Ĉ（原 P = 2700）。"""
    e = energy_json(dw, dw.alice())
    assert e["intake_kcal"] == 0
    assert e["deficit_today"] == pytest.approx(DW_C_TODAY)
    assert e["remaining_deficit"] == pytest.approx(0)
    assert (e["steps_equiv"], e["walk_minutes"]) == (0, 0)


def test_today_deficit_negative_when_over_eating(dw: DeficitWorld) -> None:
    """deficit-unify 重写：缺口 = Ĉ − 3500；步行建议按超出 = 3500 − 1864 = 1636 计算。"""
    dw.ns.add_log(dw.a, D, "dinner", "feast", 3500.0)
    e = energy_json(dw, dw.alice())
    assert e["deficit_today"] == pytest.approx(DW_C_TODAY - 3500)
    assert e["remaining_deficit"] == pytest.approx(TARGET_D - (DW_C_TODAY - 3500))
    assert e["remaining_kcal"] == pytest.approx(DW_Q0_TODAY - 3500)
    assert (e["steps_equiv"], e["walk_minutes"]) == steps_for(1636, A_PER_STEP)  # (21814, 219)


def test_today_actual_burn_used_when_larger(dw: DeficitWorld) -> None:
    """验收：截至目前的消耗大于估算时用实际值。

    deficit-unify 重写：今天活动 2000、Garmin bmr 1900（f = 1）→ S' = 3900 ≥ M + E →
    Ĉ = k × S' = 3900；Q₀ = round(3900 − 550 − 0.5 × 400) = 3150。"""
    dw.store.upsert(dw.a, [stats(D, 3900, steps=20000, active=2000)])
    dw.ns.add_log(dw.a, D, "lunch", "x", 2700.0)
    e = energy_json(dw, dw.alice())
    assert e["projected_burn"] == pytest.approx(3900)
    assert e["deficit_today"] == pytest.approx(1200)
    assert e["remaining_deficit"] == pytest.approx(0)
    assert e["suggested_kcal"] == 3150
    assert (e["steps_equiv"], e["walk_minutes"]) == (0, 0)  # 没有超出
    dw.ns.add_log(dw.a, D, "dinner", "y", 550.0)  # 超出 100；今天的步数不影响每步消耗
    assert itemgetter_steps(energy_json(dw, dw.alice())) == steps_for(100, A_PER_STEP)


def test_today_without_stats_uses_estimate() -> None:
    """今天还没有 daily_stats：S' 为 None。
    deficit-unify 重写（1.1）：Ĉ = k × (M + Ā + E) = 1900 + 600 + 500 = 3000
    （M = b_ref = 1900，过去 S' = 2500、没有运动 → Ā = 600）。"""
    w = DeficitWorld(energy=False)
    rows = [stats(ago(i), 2500) for i in range(1, 30)] + [act("t", D, TZ_A, 8, 500)]
    w.store.upsert(w.a, rows)
    e = energy_json(w, w.alice())
    assert e["projected_burn"] == pytest.approx(3000)
    assert e["extra_exercise_kcal"] == pytest.approx(500)


def test_exercise_below_usual_no_extra(dw: DeficitWorld) -> None:
    """deficit-unify 重写（吃回只作用在多做的运动上）：今天运动 50 < 平时 100 → extra = E − Ē = −50
    （只用于显示），吃回 0；a = max(0, 1200 − 1100 − 50) = 50，
    Ĉ = 1900 + 50 + (800 ÷ 1900) × Ā + 50，额度 round(Ĉ − 550) = 1664。"""
    dw.store.upsert(dw.a, [act("x-today-1", D, TZ_A, 7, 30), act("a-today-2", D, TZ_A, 18, 20)])
    e = energy_json(dw, dw.alice())
    assert e["extra_exercise_kcal"] == pytest.approx(-50)
    assert e["eat_back_kcal"] == pytest.approx(0)
    assert e["suggested_kcal"] == 1664
    assert e["projected_burn"] == pytest.approx(1900 + 50 + (800 / 1900) * DW_ABAR + 50)


def test_kcal_per_step_default_when_no_step_data(dw: DeficitWorld) -> None:
    """验收：每步消耗没有数据时用 0.04。

    deficit-unify 重写：过去 14 天步数都为空 → 没有消耗数据（Ā、Ē 为 None）；b_ref 用当天的值
    （M = 1100，f = 1），S' = 1200 < M + E → a = 0，Ĉ = 1100 + 0 + 0 + 500 = 1600；
    额度 round(1050) → 下限 1500；超出 2600 − 1500 = 1100 → 1100 ÷ 0.04 = 27500 步。"""
    rows = [stats(ago(i), 2500, steps=None, active=None) for i in range(1, 16) if i != 10]
    dw.store.upsert(dw.a, rows)
    dw.ns.add_log(dw.a, D, "lunch", "x", 2600.0)
    e = energy_json(dw, dw.alice())
    assert e["projected_burn"] == pytest.approx(1600)
    assert (e["suggested_kcal"], e["floor_applied"]) == (1500, True)
    assert e["remaining_kcal"] == pytest.approx(-1100)
    assert (e["steps_equiv"], e["walk_minutes"]) == (27500, 275)


def test_kcal_per_step_default_when_steps_sum_zero(dw: DeficitWorld) -> None:
    """deficit-streak 重写：0 步不是"步数为空"，消耗数据照常。
    deficit-unify 重写：额度 1864，超出 736 → 736 ÷ 0.04 = 18400 步、184 分钟。"""
    rows = [stats(ago(i), 2500, steps=0, active=600) for i in range(1, 16) if i != 10]
    dw.store.upsert(dw.a, rows)
    dw.ns.add_log(dw.a, D, "lunch", "x", 2600.0)
    e = energy_json(dw, dw.alice())
    assert e["remaining_kcal"] == pytest.approx(DW_Q0_TODAY - 2600)
    assert (e["steps_equiv"], e["walk_minutes"]) == (18400, 184)


def test_past_day_uses_full_day_burn(dw: DeficitWorld) -> None:
    """deficit-unify 重写（1.1）：过去的日子 C = k × S'，运动不再另算。
    D−1：S' = 2500、E = 600（原来 P = 2500 − 600 + Ē + 0.5 × (E − Ē) ≈ 2419.23）。"""
    dw.ns.add_log(dw.a, ago(1), "lunch", "x", 2000.0)
    e = energy_json(dw, dw.alice(), ago(1))
    assert e["projected_burn"] == pytest.approx(2500)
    assert e["deficit_today"] == pytest.approx(500)
    assert e["remaining_deficit"] == pytest.approx(TARGET_D - 500)
    assert e["target_deficit"] == pytest.approx(TARGET_D)


def test_past_day_without_burn_is_none(dw: DeficitWorld) -> None:
    """deficit-streak 重写：过去的日子 S 为 None → P、额度、还可以吃、预计缺口都为 None（1.2）；
    澄清 4：P 为 None 时步数、分钟为 0；澄清 2：burn_kcal = S' = None。"""
    dw.ns.add_log(dw.a, A_NO_BURN_DAY, "lunch", "x", 2000.0)
    e = energy_json(dw, dw.alice(), A_NO_BURN_DAY)
    for key in ("projected_burn", "deficit_today", "remaining_deficit", "suggested_kcal",
                "remaining_kcal"):  # fmt: skip
        assert e[key] is None, key
    assert (e["steps_equiv"], e["walk_minutes"]) == (0, 0)
    assert e["burn_kcal"] is None


def test_projected_burn_uses_calibration_k() -> None:
    """k ≠ 1：过去 C = k × S'。
    deficit-unify 重写：今天 Ĉ = k × (M + a + (1 − f) × Ā + E)：M = 1800、f = 400 ÷ 1800、
    S' = 1000 → a = 600，Ā = 2400 − 1800 = 600，E = 0。"""
    w = linear_burn_world()
    e = energy_json(w, w.alice())
    k = e["calibration_k"]
    assert e["calibration_reason"] is None
    assert k == pytest.approx(2500 / 2400, abs=0.01)
    assert e["projected_burn"] == pytest.approx(k * (1800 + 600 + (1 - 400 / 1800) * 600), abs=0.5)
    past = energy_json(w, w.alice(), ago(1))
    assert past["projected_burn"] == pytest.approx(past["calibration_k"] * 2400, abs=0.5)


def test_food_energy_has_same_remaining(dw: DeficitWorld) -> None:
    """饮食页顶部显示同样的"还差"：/api/food 的 energy 与 /api/today 一致。"""
    c = dw.alice()
    dw.ns.add_log(dw.a, D, "lunch", "x", 2600.0)
    r = c.get("/api/food")
    assert r.status_code == 200, r.text
    food_e = r.json()["energy"]
    today_e = energy_json(dw, c)
    for key in NEW_ENERGY_KEYS:
        assert food_e[key] == today_e[key], key


# ================================================================ eat_back_pct：存储


def test_store_eat_back_default_50(store: Store, account_id: int) -> None:
    ns = nutrition_store(store)
    assert g(ns.get_goal(account_id), "eat_back_pct") == 50
    ns.set_goal(account_id, 70.0, 0.5)
    assert g(ns.get_goal(account_id), "eat_back_pct") == 50


def test_store_eat_back_set_and_none_keeps(store: Store, account_id: int) -> None:
    ns = nutrition_store(store)
    ns.set_goal(account_id, 70.0, 0.5, eat_back_pct=100)
    assert g(ns.get_goal(account_id), "eat_back_pct") == 100
    ns.set_goal(account_id, 68.0, 0.25)  # None：不修改
    goal = ns.get_goal(account_id)
    assert g(goal, "eat_back_pct") == 100
    assert g(goal, "target_kg") == pytest.approx(68.0)
    assert g(goal, "weekly_rate_kg") == pytest.approx(0.25)
    ns.set_goal(account_id, 68.0, 0.25, eat_back_pct=0)
    assert g(ns.get_goal(account_id), "eat_back_pct") == 0
    ns.set_goal(account_id, None, 0.5, eat_back_pct=None)
    assert g(ns.get_goal(account_id), "eat_back_pct") == 0


def test_store_new_goal_with_none_is_50(store: Store, account_id: int) -> None:
    nutrition_store(store).set_goal(account_id, 70.0, 0.5, eat_back_pct=None)
    assert g(nutrition_store(store).get_goal(account_id), "eat_back_pct") == 50


def test_store_eat_back_isolated(store: Store) -> None:
    a = int(store.add_account("me", "cn", TZ_A))
    b = int(store.add_account("family", "global", "Europe/London"))
    ns = nutrition_store(store)
    ns.set_goal(a, 70.0, 0.5, eat_back_pct=25)
    ns.set_goal(b, 60.0, 0.5, eat_back_pct=75)
    ns.set_goal(a, 70.0, 0.5, eat_back_pct=0)
    assert g(ns.get_goal(b), "eat_back_pct") == 75
    assert g(ns.get_goal(a), "eat_back_pct") == 0


def test_old_database_upgrade_eat_back_50(tmp_path: Path) -> None:
    """验收：旧库（weight_goal 没有 eat_back_pct 列）升级后 eat_back_pct = 50，原有值保留。"""
    path = tmp_path / "old.db"
    old = Store(path)
    a = int(old.add_account("me", "cn", TZ_A))
    old.db.executescript(
        "DROP TABLE IF EXISTS weight_goal;"
        "CREATE TABLE weight_goal (account_id INTEGER PRIMARY KEY, target_kg REAL, "
        "weekly_rate_kg REAL NOT NULL, start_day TEXT);"
    )
    old.db.execute("INSERT INTO weight_goal VALUES (?, 72.5, 0.25, '2026-10-01')", (a,))
    old.db.commit()
    old.db.close()

    store = Store(path)
    ns = nutrition_store(store)
    cols = {r[1] for r in store.db.execute("PRAGMA table_info(weight_goal)")}
    assert "eat_back_pct" in cols
    goal = ns.get_goal(a)
    assert g(goal, "eat_back_pct") == 50
    assert g(goal, "target_kg") == pytest.approx(72.5)
    assert g(goal, "weekly_rate_kg") == pytest.approx(0.25)
    ns.set_goal(a, 72.5, 0.25, eat_back_pct=75)
    assert g(ns.get_goal(a), "eat_back_pct") == 75
    # 再次打开不重复加列
    store.db.close()
    again = Store(path)
    assert g(nutrition_store(again).get_goal(a), "eat_back_pct") == 75
    raw = sqlite3.connect(path)
    assert raw.execute("SELECT eat_back_pct FROM weight_goal").fetchone()[0] == 75
    raw.close()


# ================================================================ eat_back_pct：API


def test_api_goal_default_eat_back(dw: DeficitWorld) -> None:
    r = dw.alice().get("/api/goal")
    assert r.status_code == 200, r.text
    assert r.json()["eat_back_pct"] == 50


@pytest.mark.parametrize("pct", PCTS)
def test_api_goal_eat_back_accepted(dw: DeficitWorld, pct: int) -> None:
    """deficit-unify 重写：额度 = round(Ĉ − D − (1 − r) × X⁺)，X⁺ = 400。"""
    c = dw.alice()
    r = put_goal(c, eat_back_pct=pct)
    assert r.status_code == 200, r.text
    assert c.get("/api/goal").json()["eat_back_pct"] == pct
    e = energy_json(dw, c)
    assert e["eat_back_kcal"] == pytest.approx(A_X * pct / 100)
    assert e["suggested_kcal"] == round(DW_C_TODAY - TARGET_D - (1 - pct / 100) * A_X)


@pytest.mark.parametrize("pct", [10, 33, 101, -25, 150, 12.5, 49.9, None])
def test_api_goal_eat_back_invalid_422(dw: DeficitWorld, pct: float | None) -> None:
    """验收：只接受 0/25/50/75/100，其他 422（决议 8：显式 null 也是 422），什么都不修改。"""
    c = dw.alice()
    assert put_goal(c, target_kg=65.0, eat_back_pct=75).status_code == 200
    r = put_goal(c, target_kg=60.0, weekly_rate_kg=0.25, eat_back_pct=pct)
    assert r.status_code == 422, r.text
    goal = c.get("/api/goal").json()
    assert goal["eat_back_pct"] == 75
    assert goal["target_kg"] == pytest.approx(65.0)
    assert goal["weekly_rate_kg"] == pytest.approx(0.5)


def test_api_goal_omit_eat_back_keeps_value(dw: DeficitWorld) -> None:
    c = dw.alice()
    assert put_goal(c, eat_back_pct=100).status_code == 200
    r = c.put("/api/goal", json={"target_kg": 66.0, "weekly_rate_kg": 0.25})
    assert r.status_code == 200, r.text
    goal = c.get("/api/goal").json()
    assert goal["eat_back_pct"] == 100
    assert goal["target_kg"] == pytest.approx(66.0)
    assert r.json()["eat_back_pct"] == 100  # PUT 返回更新后的目标


def test_api_goal_eat_back_isolated(dw: DeficitWorld) -> None:
    alice, bob = dw.alice(), dw.bob()
    assert put_goal(alice, eat_back_pct=0).status_code == 200
    assert bob.get("/api/goal").json()["eat_back_pct"] == 50
    assert put_goal(bob, eat_back_pct=100).status_code == 200
    assert alice.get("/api/goal").json()["eat_back_pct"] == 0


# ================================================================ 多账号隔离：能量


def test_energy_isolation_bob_uses_own_data(dw: DeficitWorld) -> None:
    """验收：新字段只用本人数据。B 有和 A 同 ID 的运动（kcal 不同），没有过去的运动。

    deficit-unify 重写：B 的 Ĉ = 1550 + (1100 ÷ 1550) × 450 + 900 ≈ 2769.35，
    Q₀ = round(Ĉ − 550 − 0.5 × 900) = 1769；超出 2550 − 1769 = 781；A 的 Ĉ ≈ 2613.77、额度 1864。"""
    alice, bob = dw.alice(), dw.bob()
    dw.ns.add_log(dw.b, D, "lunch", "x", 2550.0)
    eb = energy_json(dw, bob)
    assert eb["extra_exercise_kcal"] == pytest.approx(B_E)  # Ē = 0
    assert eb["eat_back_kcal"] == pytest.approx(B_E / 2)
    assert eb["suggested_kcal"] == DW_B_Q0_TODAY
    assert eb["projected_burn"] == pytest.approx(DW_B_C_TODAY)
    assert eb["burn_kcal"] == B_BURN_TODAY
    assert eb["deficit_today"] == pytest.approx(DW_B_C_TODAY - 2550)
    assert eb["remaining_deficit"] == pytest.approx(TARGET_D - (DW_B_C_TODAY - 2550))
    assert (eb["steps_equiv"], eb["walk_minutes"]) == steps_for(2550 - DW_B_Q0_TODAY, B_PER_STEP)
    # A 不受 B 的数据影响
    ea = energy_json(dw, alice)
    assert ea["extra_exercise_kcal"] == pytest.approx(A_X)
    assert ea["projected_burn"] == pytest.approx(DW_C_TODAY)
    assert ea["intake_kcal"] == 0
    assert ea["suggested_kcal"] == DW_Q0_TODAY


def test_energy_isolation_eat_back_pct(dw: DeficitWorld) -> None:
    alice, bob = dw.alice(), dw.bob()
    assert put_goal(alice, eat_back_pct=100).status_code == 200
    assert energy_json(dw, bob)["eat_back_kcal"] == pytest.approx(B_E / 2)
    assert energy_json(dw, alice)["eat_back_kcal"] == pytest.approx(A_X)


# ================================================================ A2 预计达成天数（report）
#
# energy-simple 第 2 节取代了「按平均缺口」（weight-fix 6.1 的加权平均）：天数只看称重。
# 原来按饮食缺口构造期望值的用例（window_30_days、burn_uses_full_day_not_suggestion、
# needs_7_complete_days、not_losing（按摄入）、delta_positive / negative /
# none_when_yesterday_none、
# uses_daily_calibration_k、api_today_uses_account_today_for_progress 里的平均缺口）删除；
# 保留意图不变的用例，期望值改按称重回归（setup_linear：每天 −0.1 kg → 每天速度 0.1 kg）。

PER_DAY_LOSS = 0.1


def setup_linear(dw: DeficitWorld, account_id: int | None = None, per_day: float = -PER_DAY_LOSS,
                 start_kg: float = 81.0, tz: str = TZ_A) -> None:  # fmt: skip
    """A（默认）：D−60 … D 每天本地 07:00 称重，从 start_kg 每天变化 per_day；目标 70.3、0.5 kg/周；
    饮食同 setup_progress 的完整日（饮食不影响天数）。"""
    acc = dw.a if account_id is None else account_id
    for k in range(61):
        dw.ns.add_weight(acc, morning_utc(ago(60 - k), tz), start_kg + per_day * k)
    log_intakes(dw.ns, acc, PROGRESS_INTAKES)
    dw.ns.set_goal(acc, TARGET, 0.5)


def actual_days(wp: dict[str, Any], per_day: float = PER_DAY_LOSS) -> int:
    """energy-simple 2.1：ceil(R ÷ (−v ÷ 7))。"""
    return math.ceil(round(wp["remaining_kg"] / per_day, 9))


def test_weight_progress_basic(dw: DeficitWorld) -> None:
    """energy-simple 重写：剩余 = 趋势 − 目标；天数 = ceil(R ÷ 每天速度)，实际模式。"""
    setup_linear(dw)
    wp = progress(dw)
    assert set(wp) >= PROGRESS_KEYS
    assert wp["target_kg"] == pytest.approx(TARGET)
    assert wp["remaining_kg"] == pytest.approx(wp["trend_kg"] - TARGET)
    assert wp["mode"] == "actual"
    assert wp["rate_kg_per_week"] == pytest.approx(-0.7, abs=1e-6)
    assert wp["days"] == actual_days(wp)
    assert wp["reason"] is None
    assert str(wp["eta"]) == (D + timedelta(days=wp["days"])).isoformat()


def test_weight_progress_excludes_today(dw: DeficitWorld) -> None:
    """今天吃多少都不改变天数（energy-simple：饮食根本不参与天数）。"""
    setup_linear(dw)
    before = progress(dw)
    dw.ns.add_log(dw.a, D, "dinner", "feast", 6000.0)
    assert progress(dw)["days"] == before["days"]


@pytest.mark.parametrize("target", [75.0, 76.0])
def test_weight_progress_goal_reached(dw: DeficitWorld, target: float) -> None:
    """剩余 ≤ 0 → goal_reached，即使称重不足（energy-simple 2.3：同现在）。"""
    setup_progress(dw, {2: 2000.0})
    dw.ns.set_goal(dw.a, target, 0.5)
    wp = progress(dw)
    assert wp["reason"] == "goal_reached"
    assert wp["days"] == 0
    assert str(wp["eta"]) == D.isoformat()  # 决议 6
    assert wp["remaining_kg"] == pytest.approx(TREND - target)


def test_weight_progress_no_target(dw: DeficitWorld) -> None:
    setup_progress(dw)
    dw.ns.set_goal(dw.a, None, 0.5)
    wp = progress(dw)
    assert wp["target_kg"] is None
    assert (wp["days"], wp["reason"], wp["eta"]) == (None, "no_goal", None)


def test_weight_progress_no_weights(dw: DeficitWorld) -> None:
    """设了目标但没有称重（没有趋势）→ no_goal。"""
    log_intakes(dw.ns, dw.a, PROGRESS_INTAKES)
    dw.ns.set_goal(dw.a, TARGET, 0.5)
    wp = progress(dw)
    assert wp["trend_kg"] is None
    assert (wp["days"], wp["reason"]) == (None, "no_goal")


def test_weight_progress_flat_weights_not_losing(dw: DeficitWorld) -> None:
    """energy-simple 重写（原 test_weight_progress_not_losing 按摄入）：体重不变 → v = 0 →
    not_losing；平均缺口再大也一样。"""
    setup_progress(dw, {i: 1000.0 for i in PROGRESS_INTAKES})
    wp = progress(dw)
    assert (wp["days"], wp["reason"], wp["eta"], wp["mode"]) == (None, "not_losing", None, "actual")


def test_weight_progress_trend_is_ema(dw: DeficitWorld) -> None:
    """剩余用今天的趋势体重（EMA），不是今天的称重。"""
    setup_progress(dw)
    dw.ns.add_weight(dw.a, "2026-11-20T03:00:00Z", 79.0)  # 上海 11:00，晚于 07:00 那次
    wp_same = progress(dw)
    assert wp_same["trend_kg"] == pytest.approx(TREND)  # 每天取最早一次
    w = DeficitWorld()
    setup_progress(w)
    w.ns.add_weight(w.a, "2026-11-19T22:00:00Z", 79.0)  # 上海 D 06:00，成为今天的称重
    wp = progress(w)
    expected = TREND + 0.25 * (79.0 - TREND)
    assert wp["trend_kg"] == pytest.approx(expected)
    assert wp["remaining_kg"] == pytest.approx(expected - TARGET)


def test_weight_progress_delta_matches_yesterday_call(dw: DeficitWorld) -> None:
    """delta_vs_yesterday = 昨天的天数 − 今天的天数（规则不变）。"""
    setup_linear(dw)
    wp, yesterday = progress(dw), progress(dw, ago(1))
    assert yesterday["days"] is not None and wp["days"] is not None
    assert wp["delta_vs_yesterday"] == yesterday["days"] - wp["days"]


def test_weight_progress_history(dw: DeficitWorld) -> None:
    """history：最近 30 天（含今天）每天的 {day, days}，每天以那天为"今天"计算。"""
    setup_linear(dw)
    hist = progress(dw)["history"]
    assert [str(h["day"]) for h in hist] == [d.isoformat() for d in window(D, 30)]
    for i in (29, 15, 1, 0):
        assert hist[29 - i]["days"] == progress(dw, ago(i))["days"]


def test_weight_progress_history_no_goal(dw: DeficitWorld) -> None:
    log_intakes(dw.ns, dw.a, PROGRESS_INTAKES)
    hist = progress(dw)["history"]
    assert len(hist) == 30
    assert all(h["days"] is None for h in hist)


def test_weight_progress_isolation(dw: DeficitWorld) -> None:
    """验收：B 的饮食、体重、目标不影响 A；B 没有目标 → no_goal。
    energy-simple 重写：天数按各自的称重（B 体重不变 → not_losing）。"""
    setup_linear(dw)
    a_days = progress(dw)["days"]
    ns = dw.ns
    log_intakes(ns, dw.b, {i: 0.0 for i in range(1, 31) if i % 3})
    flat_weights(ns, dw.b, "Europe/London", kg=60.0)
    wb = progress(dw, account_id=dw.b)
    assert wb["reason"] == "no_goal"
    assert wb["target_kg"] is None
    ns.set_goal(dw.b, 55.0, 0.5)
    wb = progress(dw, account_id=dw.b)
    assert wb["trend_kg"] == pytest.approx(60.0)
    assert (wb["days"], wb["reason"]) == (None, "not_losing")
    assert progress(dw)["days"] == a_days


# ================================================================ eta_trend（report）


def test_eta_trend_values(dw: DeficitWorld) -> None:
    setup_linear(dw)
    out = R().eta_trend(dw.store, dw.a, ago(29), D)
    pts = out["points"]
    assert [str(p["day"]) for p in pts] == [d.isoformat() for d in window(D, 30)]
    hist = progress(dw)["history"]
    assert [p["value"] for p in pts] == [h["days"] for h in hist]


def test_eta_trend_sub_range_and_isolation(dw: DeficitWorld) -> None:
    setup_linear(dw)
    pts = R().eta_trend(dw.store, dw.a, ago(2), ago(1))["points"]
    assert [str(p["day"]) for p in pts] == [ago(2).isoformat(), ago(1).isoformat()]
    assert [p["value"] for p in pts] == [progress(dw, ago(2))["days"],
                                          progress(dw, ago(1))["days"]]  # fmt: skip
    pts_b = R().eta_trend(dw.store, dw.b, ago(6), D)["points"]
    assert len(pts_b) == 7
    assert all(p["value"] is None for p in pts_b)


# ================================================================ API：/api/today、/api/trends


def test_api_today_weight_progress(dw: DeficitWorld) -> None:
    """energy-simple 重写：天数按称重回归。"""
    setup_linear(dw)
    body = today_json(dw.alice())
    wp = body["weight_progress"]
    ref = progress(dw)
    assert set(wp) >= PROGRESS_KEYS
    assert wp["target_kg"] == pytest.approx(TARGET)
    assert wp["trend_kg"] == pytest.approx(ref["trend_kg"])
    assert wp["days"] == actual_days(wp)
    assert wp["eta"] == (D + timedelta(days=wp["days"])).isoformat()
    assert wp["delta_vs_yesterday"] == progress(dw, ago(1))["days"] - wp["days"]
    assert wp["reason"] is None
    assert len(wp["history"]) == 30
    assert (wp["history"][-1]["day"], wp["history"][-1]["days"]) == (D.isoformat(), wp["days"])
    assert set(body["energy"]) >= NEW_ENERGY_KEYS


@pytest.mark.parametrize(
    ("setup", "reason"),
    [("no_goal", "no_goal"), ("few", "plan"), ("even", "not_losing"),
     ("reached", "goal_reached")],
)  # fmt: skip
def test_api_today_weight_progress_reasons(dw: DeficitWorld, setup: str, reason: str) -> None:
    """energy-simple 重写：「few」改为称重不足 → 计划模式（reason = plan，有天数）；
    「even」改为体重不变 → not_losing（原按平均缺口）。"""
    if setup == "few":
        for i in (20, 10, 0):
            dw.ns.add_weight(dw.a, morning_utc(ago(i)), TREND)
        dw.ns.set_goal(dw.a, TARGET, 0.5)
    elif setup == "even":
        setup_progress(dw, {i: 2500.0 for i in PROGRESS_INTAKES})
    else:
        setup_progress(dw)
        dw.ns.set_goal(dw.a, None if setup == "no_goal" else 80.0, 0.5)
    wp = today_json(dw.alice())["weight_progress"]
    assert wp["reason"] == reason
    if reason == "plan":
        assert wp["days"] == math.ceil(round((TREND - TARGET) / (0.5 / 7), 9))
    else:
        assert wp["days"] == (0 if reason == "goal_reached" else None)
        assert wp["eta"] == (D.isoformat() if reason == "goal_reached" else None)
    assert len(wp["history"]) == 30  # 决议 10


def test_api_today_weight_progress_isolation(dw: DeficitWorld) -> None:
    setup_linear(dw)
    wp_b = today_json(dw.bob())["weight_progress"]
    assert wp_b["reason"] == "no_goal"
    assert wp_b["target_kg"] is None
    assert wp_b["trend_kg"] is None
    assert today_json(dw.alice())["weight_progress"]["days"] == progress(dw)["days"]


def test_api_today_uses_account_today_for_progress() -> None:
    """时钟推进到上海第二天：A 的"今天"是 D+1。energy-simple 重写：天数按 D+1 那天的称重窗口，
    eta 从 D+1 起算。"""
    w = DeficitWorld()
    setup_linear(w)
    w.clock.advance(hours=13)  # 上海 D+1 01:00
    wp = today_json(w.alice())["weight_progress"]
    tomorrow = D + timedelta(days=1)
    assert wp["days"] == progress(w, tomorrow)["days"]
    assert wp["history"][-1]["day"] == tomorrow.isoformat()
    assert wp["eta"] == (tomorrow + timedelta(days=wp["days"])).isoformat()


@pytest.mark.parametrize("days", [7, 30, 90])
def test_api_trends_eta_shape(dw: DeficitWorld, days: int) -> None:
    setup_linear(dw)
    r = dw.alice().get("/api/trends", params={"metric": "eta", "days": days})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["metric"] == "eta"
    assert body["days"] == days
    assert "summary" not in body  # 决议 7
    assert [p["day"] for p in body["points"]] == [d.isoformat() for d in window(D, days)]
    for p in body["points"][-3:]:
        assert p["value"] == progress(dw, date.fromisoformat(p["day"]))["days"]


def test_api_trends_eta_matches_history(dw: DeficitWorld) -> None:
    setup_linear(dw)
    c = dw.alice()
    pts = c.get("/api/trends", params={"metric": "eta", "days": 30}).json()["points"]
    hist = today_json(c)["weight_progress"]["history"]
    assert [(p["day"], p["value"]) for p in pts] == [(h["day"], h["days"]) for h in hist]


def test_api_trends_eta_invalid_days_422(dw: DeficitWorld) -> None:
    r = dw.alice().get("/api/trends", params={"metric": "eta", "days": 5})
    assert r.status_code == 422


def test_api_trends_eta_isolation(dw: DeficitWorld) -> None:
    setup_linear(dw)
    pts = dw.bob().get("/api/trends", params={"metric": "eta", "days": 7}).json()["points"]
    assert len(pts) == 7
    assert all(p["value"] is None for p in pts)


def test_api_trends_eta_requires_login(dw: DeficitWorld) -> None:
    from fastapi.testclient import TestClient

    r = TestClient(dw.app).get("/api/trends", params={"metric": "eta", "days": 7})
    assert r.status_code == 401


# ======================================================== 极小速度：预计日期超出范围（Codex PR 29）
# energy-simple 重写：原来是「极小缺口」，现在天数按称重速度 → 改为体重每天只降 1e-6 kg。

TINY_PER_DAY = 1e-6  # 剩余约 5 kg → 约 500 万天，today + days 超出 date 范围


def setup_tiny_deficit(dw: DeficitWorld) -> None:
    setup_linear(dw, per_day=-TINY_PER_DAY, start_kg=75.0)
    dw.ns.set_goal(dw.a, 70.0, 0.5)


def test_weight_progress_tiny_deficit_eta_none(dw: DeficitWorld) -> None:
    setup_tiny_deficit(dw)
    wp = progress(dw)
    assert wp["reason"] is None
    days = wp["days"]
    assert isinstance(days, int)
    assert days > (date.max - D).days  # 确实不可表示
    assert days == pytest.approx(wp["remaining_kg"] / TINY_PER_DAY, rel=1e-3)
    assert wp["eta"] is None
    hist = wp["history"]
    assert len(hist) == 30
    assert hist[-1]["days"] == days


def test_eta_trend_tiny_deficit(dw: DeficitWorld) -> None:
    setup_tiny_deficit(dw)
    pts = R().eta_trend(dw.store, dw.a, ago(29), D)["points"]
    assert len(pts) == 30
    assert pts[-1]["value"] == progress(dw)["days"]


def test_api_today_tiny_deficit_200(dw: DeficitWorld) -> None:
    setup_tiny_deficit(dw)
    wp = today_json(dw.alice())["weight_progress"]
    assert wp["eta"] is None
    assert wp["days"] > (date.max - D).days
    assert len(wp["history"]) == 30


def test_api_trends_eta_tiny_deficit_200(dw: DeficitWorld) -> None:
    setup_tiny_deficit(dw)
    r = dw.alice().get("/api/trends", params={"metric": "eta", "days": 30})
    assert r.status_code == 200, r.text
    pts = r.json()["points"]
    assert len(pts) == 30
    assert pts[-1]["value"] > (date.max - D).days


# ================================================================ 算法说明页（静态）


def test_algorithms_page_served(dw: DeficitWorld) -> None:
    """决议 9：地址是 /algorithms.html（与首页同级）。"""
    r = dw.alice().get("/algorithms.html")
    assert r.status_code == 200, r.status_code
    assert r.headers["content-type"].startswith("text/html")
    text = r.text
    assert "恢复" in text
    assert "吃回" in text


# ================================================================ 决议 1：过去日子的吃回


def ref_past_suggestion_a_y() -> tuple[float, float, int]:
    """A 在 D−1：Ē = (D−5 的 700 + D−15 的 5000) ÷ 13（D−15 … D−2 里有消耗的 13 天，不含 D−10）；
    E = 600 → (E − Ē, 50% 吃回, 额度)。

    deficit-unify 重写：额度 = round(C − D − (1 − r) × X⁺)，C = S' = 2500，X⁺ = E − Ē > 0
    （数值与 deficit-streak 的 round(P − D) 相同）。"""
    ebar = (700 + 5000) / 13
    x = 600 - ebar
    return x, x / 2, round(A_B - TARGET_D - 0.5 * x)


def test_past_day_suggestion_includes_eat_back(dw: DeficitWorld) -> None:
    """决议 1：吃回对所有日子生效，按当天的运动计算。"""
    x, bonus, suggested = ref_past_suggestion_a_y()
    e = energy_json(dw, dw.alice(), ago(1))
    assert e["extra_exercise_kcal"] == pytest.approx(x)
    assert e["eat_back_kcal"] == pytest.approx(bonus)
    assert e["suggested_kcal"] == suggested
    ed = R().energy_day(dw.store, dw.a, ago(1))
    assert ed.suggested_kcal == suggested
    assert ed.eat_back_kcal == pytest.approx(bonus)


def test_past_day_suggestion_eat_back_pct(dw: DeficitWorld) -> None:
    """deficit-unify 重写：r = 0 → 额度 = round(2500 − 550 − X⁺) = 1788；
    r = 1 → round(2500 − 550) = 1950，吃回 = X⁺。"""
    x, _, _ = ref_past_suggestion_a_y()
    c = dw.alice()
    assert put_goal(c, eat_back_pct=0).status_code == 200
    assert energy_json(dw, c, ago(1))["suggested_kcal"] == round(A_B - TARGET_D - x)  # 1788
    assert put_goal(c, eat_back_pct=100).status_code == 200
    e = energy_json(dw, c, ago(1))
    assert e["eat_back_kcal"] == pytest.approx(x)
    assert e["suggested_kcal"] == 1950


# ================================================================ 决议 2：energy_day 的 today 参数


def test_energy_day_today_keyword_only() -> None:
    p = inspect.signature(R().energy_day).parameters["today"]
    assert p.kind is inspect.Parameter.KEYWORD_ONLY
    assert p.default is None


def test_energy_day_today_vs_past(dw: DeficitWorld) -> None:
    """day == today：按"今天"的公式；today 为 None 或不同：按过去的日子。

    deficit-unify 重写：今天 Ĉ ≈ 2613.77、额度 1864；当作过去的日子时 D 的 f = 1100 ÷ 1900 < 0.9 →
    只有半天数据，S' 为 None → C、缺口都为 None（0.3）。"""
    dw.ns.add_log(dw.a, D, "lunch", "x", 2600.0)
    now = R().energy_day(dw.store, dw.a, D, today=D)
    assert now.projected_burn == pytest.approx(DW_C_TODAY)
    assert now.deficit_today == pytest.approx(DW_C_TODAY - 2600)
    assert now.remaining_deficit == pytest.approx(TARGET_D - (DW_C_TODAY - 2600))
    assert (now.steps_equiv, now.walk_minutes) == steps_for(2600 - DW_Q0_TODAY, A_PER_STEP)
    for past in (
        R().energy_day(dw.store, dw.a, D),
        R().energy_day(dw.store, dw.a, D, today=None),
        R().energy_day(dw.store, dw.a, D, today=D + timedelta(days=1)),
    ):
        assert past.projected_burn is None
        assert past.deficit_today is None
        assert past.remaining_deficit is None
    # 吃回两种情况都一样（决议 1）
    assert now.eat_back_kcal == pytest.approx(A_X / 2)
    assert now.suggested_kcal == DW_Q0_TODAY


# ================================================================ 决议 5：今天没有 14 天消耗历史


def test_today_without_burn_history() -> None:
    """目标缺口照常、Ē 无法计算 → E − Ē 为 None。

    deficit-unify 重写：b_ref 用当天的值（M = 700，f = 1），S' = 600 + 700 = 1300 ≥ M + E →
    Ĉ = 1300；Ē 为 None → X⁺ = 0，吃回 = 0（第 2 节）；额度 round(750) → 下限 1500（sex 为 None）；
    缺口 300，还差 250；还可以吃 500 ≥ 0 → 没有步行建议。"""
    w = DeficitWorld(energy=False)
    w.store.upsert(w.a, [stats(D, 1300), act("t", D, TZ_A, 8, 400)])
    w.ns.add_log(w.a, D, "lunch", "x", 1000.0)
    e = energy_json(w, w.alice())
    assert (e["suggested_kcal"], e["floor_applied"]) == (1500, True)
    assert e["target_deficit"] == pytest.approx(TARGET_D)
    assert e["extra_exercise_kcal"] is None
    assert e["eat_back_kcal"] == pytest.approx(0)
    assert e["projected_burn"] == pytest.approx(1300)
    assert e["deficit_today"] == pytest.approx(300)
    assert e["remaining_deficit"] == pytest.approx(250)
    assert e["remaining_kcal"] == pytest.approx(500)
    assert (e["steps_equiv"], e["walk_minutes"]) == (0, 0)


def test_today_without_burn_history_or_today_stats() -> None:
    """deficit-unify 重写：M、S' 都为 None → Ĉ 为 None；Ē 为 None → X⁺ = 0，吃回 = 0（第 2 节）。"""
    w = DeficitWorld(energy=False)
    w.store.upsert(w.a, [act("t", D, TZ_A, 8, 400)])
    e = energy_json(w, w.alice())
    assert e["suggested_kcal"] is None
    assert e["target_deficit"] == pytest.approx(TARGET_D)
    for key in ("extra_exercise_kcal", "projected_burn", "deficit_today", "remaining_deficit",
                "remaining_kcal"):  # fmt: skip
        assert e[key] is None, key
    assert e["eat_back_kcal"] == pytest.approx(0)
    # deficit-streak 澄清 4：P 为 None 时步数、分钟为 0
    assert (e["steps_equiv"], e["walk_minutes"]) == (0, 0)
