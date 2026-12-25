"""deficit-unify PR A 测试用的虚构数据集和参考值（docs/specs/deficit-unify.md）。

公开接口（规格「接口定义」）：
- metrics.energy：projected_burn_today(s_prime, bmr, fraction, exercise, avg_nonex_active, k)、
  deficit(burn, intake)、budget(burn, exercise, usual_exercise, k, weekly_rate_kg, eat_back_pct,
  sex) -> (Q, Q₀, floor_applied)；streak / best_streak 接受 "pending"
- report.energy：EnergyDay 新字段 budget_raw_kcal、finish、burn_breakdown，streak.yesterday_status；
  deficit_calendar 每天 locked、status pending；weight_progress / eta_trend progress 的 explain；
  kcal_trend 的统一缺口
- NutritionStore：finish_day / unfinish_day / finish_of / finishes_between
- POST / DELETE /api/today/finish

数据集都是虚构的（D = 2026-11-20，见 tests/streakworld.py、tests/deficitworld.py）。

StreakWorld A 今天（garmin 口径，M = b_ref = 1800）：S' = 100 + 1800 × 0.5 = 1000，f = 0.5，E = 0；
过去每天 S' = 2300、E = 200 → Ā = 2300 − 1800 − 200 = 300，Ē = 200
→ a = max(0, 1000 − 900 − 0) = 100，Ĉ = 1800 + 100 + 0.5 × 300 + 0 = 2050
→ E ≤ Ē：Q₀ = round(2050 − 550) = 1500 = 男性下限（不算触发）

DeficitWorld A 今天（garmin 口径，M = 1900）：S' = 1200，f = 1100 ÷ 1900，E = 500，Ē = 100；
过去 14 天有数据的 13 天里 D−1（E = 600）、D−5（E = 700）的非运动活动为 0，其余 11 天 600
→ Ā = 6600 ÷ 13，a = max(0, 1200 − 1100 − 500) = 0，Ĉ = 1900 + 0 + (800 ÷ 1900) × Ā + 500
→ X⁺ = 400，Q₀ = round(Ĉ − 550 − 0.5 × 400) = 1864，eat_back = 0.5 × 400 = 200
"""

from __future__ import annotations

import importlib
from datetime import UTC, date, datetime, timedelta
from typing import Any

from deficitworld import act
from fastapi.testclient import TestClient
from nutritionworld import morning_utc
from streakworld import StreakWorld, ago, profile, srow
from webworld import TZ_A, Clock

KCAL_PER_KG = 7700

# ---------------------------------------------------------------- StreakWorld A 今天
SW_M = 1800.0
SW_ABAR = 300.0
SW_C_TODAY = SW_M + 100 + 0.5 * SW_ABAR  # 2050
SW_Q0_TODAY = 1500
SW_C_PAST = 2300.0
# a_formula()：M = F = 1718.75，过去 S' = 2218.75，Ā 仍为 300
SW_F = 1718.75
SW_C_TODAY_FORMULA = SW_F + 100 + 0.5 * SW_ABAR  # 1968.75

# ---------------------------------------------------------------- DeficitWorld A / B 今天
DW_ABAR = 6600 / 13
DW_C_TODAY = 1900 + (1 - 1100 / 1900) * DW_ABAR + 500  # ≈ 2613.77
DW_Q0_TODAY = 1864
# B：M = 1550，S' = 500，f = 450 ÷ 1550，E = 900，Ē = 0，Ā = 450 → a = 0
DW_B_C_TODAY = 1550 + (1 - 450 / 1550) * 450 + 900  # ≈ 2769.35
DW_B_Q0_TODAY = 1769  # round(Ĉ − 550 − 0.5 × 900)


def metrics() -> Any:
    return importlib.import_module("garmin_recovery.metrics.energy")


def report() -> Any:
    return importlib.import_module("garmin_recovery.report.energy")


def gf(obj: Any, key: str) -> Any:
    return obj[key] if isinstance(obj, dict) else getattr(obj, key)


def ds(value: Any) -> str:
    return value.isoformat() if isinstance(value, date) else str(value)


# ---------------------------------------------------------------- 文首例子


EX_I = 3  # 例子那天 = D − 3（不是昨天、前天，避开 pending）
EX_DAY = ago(EX_I)
EX_INTAKE = 1350.0
EX_D = 275.0  # 0.25 kg/周


def example_world() -> StreakWorld:
    """文首例子（虚构）：平时运动 Ē = 300，当天休息 E = 0，非运动消耗 1500，摄入 1350，r = 50%，
    k = 1，D = 275 → 统一缺口 = 1500 − 1350 = 150（旧口径徽章 / 月历 300，趋势页 −150）。

    A 资料去掉身高（garmin 口径，M = Garmin bmr 1200，f = 1）：D−130 … D−1 每天活动 600
    （S' = 1800）、一条 300 kcal 的运动；例子那天活动 300（S' = 1500）、运动 0 kcal。
    D−60 … D 每天称重 80 kg、目标 75 kg（explain 需要趋势体重）；只有例子那天有饮食记录（k = 1）。
    """
    w = StreakWorld()
    rows: list[Any] = []
    for i in range(1, 131):
        rows.append(srow(ago(i), 8000, 300 if i == EX_I else 600, 1200))
        rows.append(act(f"a-ex-{i}", ago(i), TZ_A, 7, 0 if i == EX_I else 300))
    rows.append(profile("MALE", 1990, None))
    w.store.upsert(w.a, rows)
    for i in range(60, -1, -1):
        w.ns.add_weight(w.a, morning_utc(ago(i), TZ_A), 80.0)
    w.ns.set_goal(w.a, 75.0, 0.25, eat_back_pct=50)
    w.ns.add_log(w.a, EX_DAY, "lunch", "example", EX_INTAKE)
    return w


# ---------------------------------------------------------------- 连续达成 / 待确认


MET_INTAKE = 1500.0  # 过去 C = 2300 → 缺口 800 ≥ 550


def streak_world(clock: Clock | None = None, days: int = 6) -> StreakWorld:
    """StreakWorld，A 目标 0.5 kg/周（D = 550）；D−1 … D−days 每天摄入 1500（缺口 800，达成）。"""
    w = StreakWorld(clock)
    w.ns.set_goal(w.a, None, 0.5)
    w.logs(w.a, dict.fromkeys(range(1, days + 1), MET_INTAKE))
    return w


def partial(w: StreakWorld, i: int, acc: int | None = None) -> None:
    """D − i 只同步到一半：Garmin bmr 900 ÷ b_ref 1800 → f = 0.5 < 0.9 → 过去的日子 S' = None。"""
    w.stats(w.a if acc is None else acc, ago(i), 8000, 500, 900)


def full_day(w: StreakWorld, day: date, active: int) -> None:
    """day 的完整数据：步数 8000、Garmin bmr 1800（f = 1）→ S' = active + 1800。"""
    w.store.upsert(w.a, [srow(day, 8000, active, 1800)])


# ---------------------------------------------------------------- 时钟


def shanghai(day: date, h: int, m: int = 0) -> Clock:
    """上海 day h:m 的时钟（UTC = 上海 − 8 小时）。"""
    return Clock(datetime(day.year, day.month, day.day, h, m, tzinfo=UTC) - timedelta(hours=8))


# ---------------------------------------------------------------- API


def today_energy(c: TestClient, day: date | None = None) -> dict[str, Any]:
    r = c.get("/api/today", params={"date": day.isoformat()} if day else {})
    assert r.status_code == 200, r.text
    e = r.json()["energy"]
    assert isinstance(e, dict), e
    return dict(e)


def post_finish(c: TestClient) -> dict[str, Any]:
    r = c.post("/api/today/finish")
    assert r.status_code == 200, r.text
    return dict(r.json())


def delete_finish(c: TestClient) -> dict[str, Any]:
    r = c.delete("/api/today/finish")
    assert r.status_code == 200, r.text
    return dict(r.json())


def calendar_days(c: TestClient, month: str = "2026-11") -> dict[str, dict[str, Any]]:
    r = c.get("/api/deficit/calendar", params={"month": month})
    assert r.status_code == 200, r.text
    return {d["day"]: d for d in r.json()["days"]}


def finish_rows(w: Any, acc: int, day: date) -> int:
    """day_finish 表里 (acc, day) 的行数（表结构见规格 3.1）。"""
    row = w.store.db.execute(
        "SELECT COUNT(*) FROM day_finish WHERE account_id = ? AND day = ?", (acc, day.isoformat())
    ).fetchone()
    return int(row[0])


def lock(w: Any, acc: int, day: date, *, met: bool, intake: float = MET_INTAKE) -> None:
    """直接在存储层写一行 day_finish（模拟当天晚上点了「今天吃完了」）。"""
    w.ns.finish_day(
        acc, day, intake_kcal=intake, budget_raw_kcal=1500.0, projected_burn=2050.0,
        target_deficit=550.0, met=met,
    )  # fmt: skip
