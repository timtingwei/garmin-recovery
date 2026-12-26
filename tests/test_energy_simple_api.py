"""energy-simple：/api/today 的 energy.correction、energy.burn_breakdown、weight_progress
（docs/specs/energy-simple.md 4.2、4.3；不新增接口）。数据集见 tests/simpleworld.py，全部虚构。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from simpleworld import (
    A_W,
    A_W_TODAY,
    C_EXAMPLE,
    CORRECTION_KEYS,
    EXPLAIN_KEYS,
    MON,
    PAST_BREAKDOWN_KEYS,
    PREV_MON,
    PROGRESS_KEYS,
    REMOVED_EXPLAIN_KEYS,
    REMOVED_PROGRESS_KEYS,
    TODAY_BREAKDOWN_KEYS,
    SimpleWorld,
    ago,
    api_energy,
    ds,
    today_body,
)
from webworld import Clock, D


def enabled(clock: Clock | None = None) -> SimpleWorld:
    w = SimpleWorld(clock)
    w.enable()
    w.goal(w.a, 80.02, 0.5)
    return w


def test_api_today_correction() -> None:
    """4.3：/api/today 的 energy.correction 按 4.2；calibration_k = c。"""
    w = enabled()
    e = api_energy(w.alice())
    c = e["correction"]
    assert set(c) >= CORRECTION_KEYS
    assert c["c"] == pytest.approx(C_EXAMPLE, abs=1e-6)
    assert e["calibration_k"] == pytest.approx(C_EXAMPLE, abs=1e-6)
    assert e["calibration_reason"] is None
    assert c["week_start"] == MON.isoformat()
    assert (c["need_logged"], c["need_weigh_ins"], c["need_span"]) == (14, 4, 14)
    assert isinstance(c["clamped"], bool)
    assert isinstance(c["sentence"], str) and c["sentence"]
    assert e["bmr_source"] == "garmin"


def test_api_correction_progress_sentence_when_not_enabled() -> None:
    """c 未启用：c = 1、原因、进度句。"""
    w = SimpleWorld()
    w.log(w.a, D, 500.0)
    e = api_energy(w.alice())
    assert e["calibration_k"] == 1.0
    assert e["correction"]["c"] == 1.0
    assert e["correction"]["reason"] == "insufficient_logs"
    assert "体重" in e["correction"]["sentence"]


def test_api_burn_breakdown_today_and_past() -> None:
    """4.2：burn_breakdown
    今天 {kind, bmr, fraction, active_so_far, rest_fill, exercise, c, total}，
    过去 {kind, garmin_active, garmin_bmr, c, total}；k 字段改名为 c。"""
    w = enabled()
    c = w.alice()
    bd = api_energy(c)["burn_breakdown"]
    assert set(bd) >= TODAY_BREAKDOWN_KEYS
    assert "k" not in bd and "bmr_source" not in bd
    assert bd["kind"] == "today"
    assert bd["c"] == pytest.approx(C_EXAMPLE, abs=1e-6)
    assert bd["total"] == pytest.approx(C_EXAMPLE * A_W_TODAY, abs=1e-3)
    past = api_energy(c, ago(8))
    bd = past["burn_breakdown"]
    assert set(bd) >= PAST_BREAKDOWN_KEYS
    assert "k" not in bd
    assert bd["kind"] == "past"
    assert (bd["garmin_active"], bd["garmin_bmr"]) == (pytest.approx(400), pytest.approx(1600))
    assert bd["total"] == pytest.approx(past["projected_burn"])
    assert bd["total"] == pytest.approx(bd["c"] * A_W)


def test_api_past_date_uses_that_weeks_c() -> None:
    """?date= 过去的日子：calibration_k 是那一周周一的 c（上周的数据与本周不同）。"""
    w = enabled()
    for i in range(5, 12):
        w.log(w.a, ago(i), 400.0, meal="dinner")  # 只进本周窗口
    c = w.alice()
    assert api_energy(c, ago(8))["calibration_k"] == pytest.approx(C_EXAMPLE, abs=1e-6)
    assert api_energy(c)["calibration_k"] == pytest.approx((1900 + 385) / 2000, abs=1e-6)


def test_api_weight_progress_fields() -> None:
    """4.3：weight_progress 按 4.2；旧字段删除。"""
    wp = today_body(enabled().alice())["weight_progress"]
    assert set(wp) >= PROGRESS_KEYS
    assert not (set(wp) & REMOVED_PROGRESS_KEYS)
    assert wp["mode"] == "actual"
    assert wp["rate_kg_per_week"] == pytest.approx(-0.35, abs=1e-6)
    assert len(wp["history"]) == 30
    ex = wp["explain"]
    assert set(ex) >= EXPLAIN_KEYS
    assert not (set(ex) & REMOVED_EXPLAIN_KEYS)
    assert ex["days"] == wp["days"]
    days = [r["day"] for r in ex["weigh_ins"]]
    assert days == sorted(days)
    assert all(isinstance(r["used"], bool) and isinstance(r["suspect"], bool)
               for r in ex["weigh_ins"])  # fmt: skip


def test_api_trends_eta_matches_history() -> None:
    """不新增接口：/api/trends?metric=eta 与 history 相同（每天同样的规则）。"""
    c = enabled().alice()
    pts = c.get("/api/trends", params={"metric": "eta", "days": 30}).json()["points"]
    hist = today_body(c)["weight_progress"]["history"]
    assert [(p["day"], p["value"]) for p in pts] == [(h["day"], h["days"]) for h in hist]


def test_api_isolation() -> None:
    """验收「多账号：c、称重、饮食只取本账号」：bob 有足够的数据（c = 1.30），alice 没有。"""
    w = SimpleWorld()
    w.enable(w.b)
    w.goal(w.b, 50.03, 0.5)
    alice, bob = w.alice(), w.bob()
    ea, eb = api_energy(alice), api_energy(bob)
    assert ea["calibration_k"] == 1.0
    assert ea["correction"]["reason"] == "insufficient_logs"
    assert ea["correction"]["weigh_ins"] == 0
    assert eb["calibration_k"] == pytest.approx(1.30)
    assert eb["correction"]["clamped"] is True
    wa, wb = today_body(alice)["weight_progress"], today_body(bob)["weight_progress"]
    assert wa["trend_kg"] is None
    assert wa["reason"] == "no_goal"
    assert wb["mode"] == "actual"
    assert wb["explain"]["weigh_ins"]


def test_api_week_start_by_account_timezone() -> None:
    """验收「时区：周一按账号时区」：UTC 11-15 17:00 = 上海 11-16 01:00（周一）、伦敦 11-15 17:00
    （周日）→ alice 的 week_start = 11-16、窗口到 11-15；bob 的 week_start = 11-09。"""
    w = SimpleWorld(Clock(datetime(2026, 11, 15, 17, 0, tzinfo=UTC)))
    ca = api_energy(w.alice())["correction"]
    cb = api_energy(w.bob())["correction"]
    assert ca["week_start"] == MON.isoformat()
    assert ds(ca["window_end"]) == "2026-11-15"
    assert cb["week_start"] == PREV_MON.isoformat()
    assert ds(cb["window_end"]) == "2026-11-08"


@pytest.mark.parametrize(("hour", "week", "c"), [(15, PREV_MON, C_EXAMPLE),
                                                 (17, MON, (1900 + 385) / 2000)])  # fmt: skip
def test_api_c_switches_at_local_monday(hour: int, week: Any, c: float) -> None:
    """时区：上海周日 23:00（UTC 15:00）仍用上周的 c；上海周一 01:00（UTC 17:00）换成本周的 c。
    上周（D−11 … D−5）摄入 2200，只进本周的窗口。"""
    w = enabled(Clock(datetime(2026, 11, 15, hour, 0, tzinfo=UTC)))
    for i in range(5, 12):
        w.log(w.a, ago(i), 400.0, meal="dinner")
    e = api_energy(w.alice())
    assert e["correction"]["week_start"] == week.isoformat()
    assert e["calibration_k"] == pytest.approx(c, abs=1e-6)


def test_api_new_user() -> None:
    """验收「全新账号：第一天有手表数据就有额度（c = 1，进度句），预计达成为计划模式」。"""
    w = SimpleWorld(history=False)
    c = w.alice()
    assert c.post("/api/weight", json={"weight_kg": 80.0}).status_code in (200, 201)
    assert c.put("/api/goal", json={"target_kg": 70.3, "weekly_rate_kg": 0.5}).status_code == 200
    body = today_body(c)
    e = body["energy"]
    assert e["suggested_kcal"] is not None
    assert e["calibration_k"] == 1.0
    assert e["correction"]["reason"] == "insufficient_logs"
    wp = body["weight_progress"]
    assert (wp["mode"], wp["reason"]) == ("plan", "plan")
    assert wp["days"] == 136  # ceil(9.7 ÷ (0.5 ÷ 7)) = ceil(135.8)


def test_api_today_requires_login() -> None:
    w = SimpleWorld()
    assert TestClient(w.app).get("/api/today").status_code == 401


def test_api_food_energy_same_correction() -> None:
    """/api/food 的 energy 与 /api/today 同口径（deficit-streak 3.1）：c 相同。"""
    w = enabled()
    c = w.alice()
    r = c.get("/api/food")
    assert r.status_code == 200, r.text
    fe, te = r.json()["energy"], api_energy(c)
    assert fe["calibration_k"] == pytest.approx(te["calibration_k"])
    assert fe["projected_burn"] == pytest.approx(te["projected_burn"])
