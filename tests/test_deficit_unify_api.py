"""deficit-unify PR A：POST / DELETE /api/today/finish、/api/today 的 finish 和 burn_breakdown、
多账号隔离与时区（docs/specs/deficit-unify.md 3.1–3.4、「接口定义 / web/app.py」）。

数据集见 tests/unifyworld.py，全部虚构。A（alice，上海）今天 Ĉ = 2050、Q₀ = 1500、D = 550。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from streakworld import StreakWorld, setup_streak_b
from unifyworld import (
    MET_INTAKE,
    SW_C_TODAY,
    SW_Q0_TODAY,
    ago,
    calendar_days,
    delete_finish,
    finish_rows,
    full_day,
    lock,
    post_finish,
    shanghai,
    streak_world,
    today_energy,
)
from webworld import Clock, D

FINISH_KEYS = {"met", "intake_kcal", "budget_raw_kcal", "projected_burn", "target_deficit",
               "finished_at"}  # fmt: skip
TOMORROW = D + timedelta(days=1)


@pytest.fixture
def w() -> StreakWorld:
    return streak_world()


def log_today(c: TestClient, kcal: float, day: Any = D, meal: str = "lunch") -> dict[str, Any]:
    r = c.post("/api/food/log", json={"day": day.isoformat(), "meal": meal, "name": "x",
                                      "kcal": kcal})  # fmt: skip
    assert r.status_code in (200, 201), r.text
    return dict(r.json())


# ================================================================ POST /api/today/finish


def test_post_finish_body(w: StreakWorld) -> None:
    """接口定义：POST → 200 {met, intake_kcal, budget_raw_kcal, projected_burn, target_deficit,
    finished_at}，值取当时的 Ĉ、Q₀、D、已吃合计。"""
    c = w.alice()
    log_today(c, 1000.0)
    log_today(c, 500.0, meal="dinner")
    body = post_finish(c)
    assert set(body) >= FINISH_KEYS
    assert body["met"] is True
    assert body["intake_kcal"] == pytest.approx(1500.0)
    assert body["budget_raw_kcal"] == SW_Q0_TODAY
    assert body["projected_burn"] == pytest.approx(SW_C_TODAY)
    assert body["target_deficit"] == pytest.approx(550.0)
    assert isinstance(body["finished_at"], str) and body["finished_at"]


def test_today_finish_matches_post(w: StreakWorld) -> None:
    """3.3：/api/today 的 energy.finish = {met, intake_kcal, budget_raw_kcal, finished_at, …}。"""
    c = w.alice()
    assert today_energy(c)["finish"] is None
    log_today(c, 1400.0)
    body = post_finish(c)
    f = today_energy(c)["finish"]
    assert isinstance(f, dict)
    for key in FINISH_KEYS:
        assert f[key] == body[key], key


@pytest.mark.parametrize(
    ("intake", "met"), [(1400.0, True), (1500.0, True), (1500.4, False), (1501.0, False),
                        (2600.0, False), (1.0, True)],
)  # fmt: skip
def test_post_finish_met_vs_budget_raw(w: StreakWorld, intake: float, met: bool) -> None:
    """验收「POST finish：记录完整且 已吃 ≤ Q₀ → met = 1；已吃 > Q₀ → met = 0」（Q₀ = 1500）。"""
    c = w.alice()
    log_today(c, intake)
    assert post_finish(c)["met"] is met
    assert today_energy(c)["finish"]["met"] is met


@pytest.mark.parametrize(("intake", "met"), [(900.0, True), (950.0, True), (951.0, False),
                                             (1200.0, False), (1500.0, False)])  # fmt: skip
def test_post_finish_floor_uses_budget_raw(intake: float, met: bool) -> None:
    """验收「触发下限且 Q₀ < 已吃 ≤ 下限 → met = 0」：每周 1 kg → D = 1100，
    Q₀ = round(2050 − 1100) = 950，Q = 1500（下限不让人「达成」）。"""
    w = StreakWorld()
    w.ns.set_goal(w.a, None, 1.0)
    c = w.alice()
    log_today(c, intake)
    e = today_energy(c)
    assert (e["suggested_kcal"], e["budget_raw_kcal"], e["floor_applied"]) == (1500, 950, True)
    body = post_finish(c)
    assert body["met"] is met
    assert body["budget_raw_kcal"] == 950


def test_post_finish_no_logs_not_met(w: StreakWorld) -> None:
    """3.1：met 需要记录完整（有饮食记录）：没吃任何东西点「吃完了」→ met = false。"""
    body = post_finish(w.alice())
    assert body["met"] is False
    assert body["intake_kcal"] == pytest.approx(0.0)


def test_post_finish_flagged_incomplete_not_met(w: StreakWorld) -> None:
    """3.1：标了「没记全」→ met = false（标记在 POST 之前）。"""
    c = w.alice()
    log_today(c, 1000.0)
    r = c.put(f"/api/food/day/{D.isoformat()}", json={"incomplete": True})
    assert r.status_code == 200, r.text
    assert post_finish(c)["met"] is False


def test_post_finish_no_burn_not_met() -> None:
    """3.1：Ĉ 为 None（M、S' 都没有）→ met = false，budget_raw_kcal / projected_burn 为 null。"""
    w = StreakWorld(a_history=False, a_today=False)
    c = w.alice()
    log_today(c, 500.0)
    body = post_finish(c)
    assert body["met"] is False
    assert body["budget_raw_kcal"] is None
    assert body["projected_burn"] is None
    assert today_energy(c)["finish"]["met"] is False


def test_post_finish_repeated_one_row(w: StreakWorld) -> None:
    """验收「重复 POST finish 只保留一行」：同一天覆盖。"""
    c = w.alice()
    log_today(c, 1400.0)
    post_finish(c)
    post_finish(c)
    assert finish_rows(w, w.a, D) == 1
    log_today(c, 300.0, meal="snack")  # 锁定失效
    body = post_finish(c)
    assert body["intake_kcal"] == pytest.approx(1700.0)
    assert body["met"] is False
    post_finish(c)
    assert finish_rows(w, w.a, D) == 1
    assert today_energy(c)["finish"]["intake_kcal"] == pytest.approx(1700.0)


def test_post_finish_ignores_date(w: StreakWorld) -> None:
    """3.1：只能锁今天：请求里不带日期，服务器按账号时区取今天——带了日期也不会锁过去的日子。"""
    c = w.alice()
    r = c.post("/api/today/finish", params={"date": ago(2).isoformat()})
    assert r.status_code in (200, 422), r.text
    assert w.ns.finish_of(w.a, ago(2)) is None
    r = c.post("/api/today/finish", json={"day": ago(3).isoformat()})
    assert r.status_code in (200, 422), r.text
    assert w.ns.finish_of(w.a, ago(3)) is None


@pytest.mark.parametrize("method", ["POST", "DELETE"])
def test_finish_requires_login(w: StreakWorld, method: str) -> None:
    """接口定义：未登录 → 401（同其他接口），不写入。"""
    r = TestClient(w.app).request(method, "/api/today/finish")
    assert r.status_code == 401
    assert w.ns.finish_of(w.a, D) is None
    assert w.ns.finish_of(w.b, D) is None


# ================================================================ DELETE /api/today/finish


def test_delete_finish(w: StreakWorld) -> None:
    """验收「DELETE finish 后今天的 finish 为 null」；今天没有锁定也返回 200 {"ok": true}。"""
    c = w.alice()
    log_today(c, 1400.0)
    post_finish(c)
    assert delete_finish(c) == {"ok": True}
    assert today_energy(c)["finish"] is None
    assert finish_rows(w, w.a, D) == 0
    assert delete_finish(c) == {"ok": True}


def test_delete_finish_only_today(w: StreakWorld) -> None:
    """DELETE 只删今天那一行，过去的锁定不动。"""
    lock(w, w.a, ago(1), met=True)
    c = w.alice()
    post_finish(c)
    delete_finish(c)
    assert w.ns.finish_of(w.a, ago(1)) is not None


# ================================================================ 失效（经由 API）


def _locked_client(w: StreakWorld) -> tuple[TestClient, dict[str, Any]]:
    c = w.alice()
    log = log_today(c, 1400.0)
    post_finish(c)
    assert today_energy(c)["finish"] is not None
    return c, log


def test_api_add_log_clears_finish(w: StreakWorld) -> None:
    """验收「锁定后增、删、改当天饮食记录，或标『没记全』→ 锁定被删除」：增。"""
    c, _ = _locked_client(w)
    log_today(c, 100.0, meal="snack")
    assert today_energy(c)["finish"] is None


def test_api_patch_log_clears_finish(w: StreakWorld) -> None:
    c, log = _locked_client(w)
    r = c.patch(f"/api/food/log/{log['id']}", json={"kcal": 1300})
    assert r.status_code == 200, r.text
    assert today_energy(c)["finish"] is None


def test_api_delete_log_clears_finish(w: StreakWorld) -> None:
    c, log = _locked_client(w)
    r = c.delete(f"/api/food/log/{log['id']}")
    assert r.status_code in (200, 204), r.text
    assert today_energy(c)["finish"] is None


@pytest.mark.parametrize("flag", [True, False])
def test_api_set_incomplete_clears_finish(w: StreakWorld, flag: bool) -> None:
    c, _ = _locked_client(w)
    r = c.put(f"/api/food/day/{D.isoformat()}", json={"incomplete": flag})
    assert r.status_code == 200, r.text
    assert today_energy(c)["finish"] is None


def test_api_log_combo_clears_finish(w: StreakWorld) -> None:
    c, _ = _locked_client(w)
    combo = w.ns.add_combo(w.a, "加餐", [{"name": "苹果", "kcal": 80}])
    r = c.post(f"/api/food/combos/{combo}/log", json={"day": D.isoformat(), "meal": "snack"})
    assert r.status_code in (200, 201), r.text
    assert today_energy(c)["finish"] is None


def test_api_change_past_day_clears_that_lock(w: StreakWorld) -> None:
    """改过去某天的记录只删除那天的锁定；今天的锁定不受影响。"""
    c, _ = _locked_client(w)
    lock(w, w.a, ago(2), met=True)
    log_id = w.ns.logs(w.a, ago(2))[0]["id"]
    r = c.patch(f"/api/food/log/{log_id}", json={"kcal": 1600})
    assert r.status_code == 200, r.text
    assert w.ns.finish_of(w.a, ago(2)) is None
    assert today_energy(c)["finish"] is not None


# ================================================================ 锁定与连续达成（端到端）


def test_evening_lock_then_next_morning() -> None:
    """验收「模拟『21:00 同步后点吃完了 → 第二天 08:00 打开』：连续天数与前一晚显示的相同，
    徽章不熄灭」。

    上海 D 21:00：数据只到 21 点（Garmin bmr 1575 ÷ 1800 = 0.875），按额度吃完并锁定为达成。
    第二天 08:00（09:00 同步前）D 的 f 仍 < 0.9。前一晚显示的连续 = 昨天以前的连续 + 今天已达成。"""
    w = streak_world(shanghai(D, 21))
    w.stats(w.a, D, 15000, 400, 1575)
    c = w.alice()
    q0 = today_energy(c)["budget_raw_kcal"]
    log_today(c, float(q0))
    assert post_finish(c)["met"] is True
    evening = today_energy(c)
    shown = evening["streak"]["current"] + (1 if evening["finish"]["met"] else 0)
    w.clock.advance(hours=11)  # 上海 D+1 08:00
    e = today_energy(c)
    assert e["day"] == TOMORROW.isoformat()
    assert e["streak"]["current"] == shown
    assert e["streak"]["yesterday_status"] == "met"
    assert e["streak"]["yesterday_met"] is True
    assert e["finish"] is None  # 新的一天还没有锁定


def test_lock_survives_actual_shortfall_api() -> None:
    """验收「锁定达成后，第二天该日实际缺口 < D，连续达成和月历仍判达成，月历 locked = true」。

    上海 D 21:00 按 Q₀ = 1500 吃完并锁定；第二天同步到 D 的完整数据：C = 200 + 1800 = 2000 →
    实际缺口 500 < 550。"""
    w = streak_world(shanghai(D, 21))
    c = w.alice()
    log_today(c, float(SW_Q0_TODAY))
    assert post_finish(c)["met"] is True
    w.clock.advance(hours=15)  # 上海 D+1 12:00
    full_day(w, D, 200)
    e = today_energy(c)
    assert e["streak"]["yesterday_status"] == "met"
    assert e["streak"]["current"] == 7
    day = calendar_days(c)[D.isoformat()]
    assert day["status"] == "met"
    assert day["locked"] is True
    assert day["deficit"] == pytest.approx(500.0)


def test_no_lock_after_9am_sync_missed() -> None:
    """验收「模拟『09:00 同步拿到完整数据，没锁定，实际缺口 < D』：yesterday_status = missed，
    current 按实际」。"""
    w = streak_world(shanghai(D, 21))
    c = w.alice()
    log_today(c, float(SW_Q0_TODAY))
    w.clock.advance(hours=12, minutes=5)  # 上海 D+1 09:05
    full_day(w, D, 200)
    s = today_energy(c)["streak"]
    assert s["yesterday_status"] == "missed"
    assert s["yesterday_met"] is False
    assert s["current"] == 0
    assert calendar_days(c)[D.isoformat()]["locked"] is False


def test_no_lock_before_sync_pending_api() -> None:
    """验收「没点『吃完了』的昨天，S' 为 None（f < 0.9）→ yesterday_status = pending，
    current 计入」；
    月历该天 pending。"""
    w = streak_world(shanghai(D, 21))
    c = w.alice()
    log_today(c, 1400.0)
    before = today_energy(c)["streak"]["current"]
    w.clock.advance(hours=11)
    s = today_energy(c)["streak"]
    assert s["yesterday_status"] == "pending"
    assert s["yesterday_met"] is False
    assert s["current"] == before + 1
    assert calendar_days(c)[D.isoformat()]["status"] == "pending"


def test_streak_has_yesterday_status(w: StreakWorld) -> None:
    """接口定义：streak 增加 yesterday_status，yesterday_met = (yesterday_status == met)。"""
    s = today_energy(w.alice())["streak"]
    assert set(s) >= {"current", "yesterday_met", "best", "yesterday_status"}
    assert s["yesterday_status"] in ("met", "pending", "missed", "skipped")
    assert s["yesterday_status"] == "met"
    assert s["yesterday_met"] is True
    assert today_energy(w.bob())["streak"]["yesterday_status"] == "skipped"  # B 没有饮食记录


# ================================================================ /api/today 的新字段


def test_today_energy_new_fields(w: StreakWorld) -> None:
    """接口定义：/api/today 的 energy 带 budget_raw_kcal、finish、burn_breakdown。"""
    e = today_energy(w.alice())
    assert e["budget_raw_kcal"] == SW_Q0_TODAY
    assert e["suggested_kcal"] == SW_Q0_TODAY
    assert e["projected_burn"] == pytest.approx(SW_C_TODAY)
    assert e["finish"] is None
    bd = e["burn_breakdown"]
    assert bd["kind"] == "today"
    assert bd["total"] == pytest.approx(SW_C_TODAY)
    # energy-simple 4.2：k 改名为 c，去掉 bmr_source
    assert set(bd) >= {"kind", "bmr", "fraction", "active_so_far", "rest_fill",
                       "exercise", "c", "total"}  # fmt: skip
    assert "k" not in bd


def test_past_day_energy_fields(w: StreakWorld) -> None:
    """?date= 过去的日子：finish 为 null（即使那天有锁定），burn_breakdown 为 past。"""
    lock(w, w.a, ago(1), met=True)
    e = today_energy(w.alice(), ago(1))
    assert e["finish"] is None
    bd = e["burn_breakdown"]
    assert bd["kind"] == "past"
    # energy-simple 4.2：过去 {kind, garmin_active, garmin_bmr, c, total}
    assert set(bd) >= {"kind", "garmin_active", "garmin_bmr", "c", "total"}
    assert "k" not in bd
    assert bd["total"] == pytest.approx(e["projected_burn"])
    assert e["deficit_kcal"] == pytest.approx(e["deficit_today"])
    assert e["deficit_today"] == pytest.approx(2300 - MET_INTAKE)


def test_today_no_burn_data_fields_null() -> None:
    """Ĉ 为 None：额度、原始额度、计算过程都为 null（卡片显示「暂时算不出额度」）。"""
    w = StreakWorld(a_history=False, a_today=False)
    e = today_energy(w.alice())
    for key in ("projected_burn", "suggested_kcal", "budget_raw_kcal", "burn_breakdown",
                "remaining_kcal", "deficit_today"):  # fmt: skip
        assert e[key] is None, key


def test_food_energy_same_budget_raw(w: StreakWorld) -> None:
    """饮食页顶部与今日页同口径。"""
    c = w.alice()
    log_today(c, 900.0)
    r = c.get("/api/food")
    assert r.status_code == 200, r.text
    fe, te = r.json()["energy"], today_energy(c)
    for key in ("budget_raw_kcal", "suggested_kcal", "projected_burn", "deficit_today"):
        assert fe[key] == te[key], key


def test_today_weight_progress_has_explain(w: StreakWorld) -> None:
    """/api/today 的 weight_progress 带 explain；/api/trends?metric=eta 的 progress 本身就是
    explain（energy-simple 4.2 重写：原断言 progress["explain"]，并断言 explain.reason = no_goal，
    新 explain 结构里没有 reason）。"""
    c = w.alice()
    r = c.get("/api/today")
    assert r.status_code == 200, r.text
    wp = r.json()["weight_progress"]
    assert isinstance(wp["explain"], dict)
    assert wp["reason"] == "no_goal"
    r = c.get("/api/trends", params={"metric": "eta", "days": 30})
    assert r.status_code == 200, r.text
    prog = r.json()["progress"]
    assert isinstance(prog, dict)
    assert {"mode", "weigh_ins"} <= set(prog)
    assert prog == wp["explain"]


def test_kcal_trend_api_positive_deficit(w: StreakWorld) -> None:
    """kcal 趋势：value = 统一缺口（正数 = 缺口）：过去 C = 2300、摄入 1500 → 800。"""
    r = w.alice().get("/api/trends", params={"metric": "kcal", "days": 7})
    assert r.status_code == 200, r.text
    body = r.json()
    pts = {p["day"]: p for p in body["points"]}
    for i in range(1, 7):
        assert pts[ago(i).isoformat()]["value"] == pytest.approx(800.0)
    assert body["summary"]["avg_deficit"] == pytest.approx(800.0, abs=0.01)
    assert body["summary"]["theoretical_kg"] == pytest.approx(6 * 800 / 7700, abs=0.001)


def test_calendar_api_locked_field(w: StreakWorld) -> None:
    lock(w, w.a, ago(3), met=True)
    days = calendar_days(w.alice())
    assert days[ago(3).isoformat()]["locked"] is True
    assert days[ago(4).isoformat()]["locked"] is False


# ================================================================ 多账号隔离


def test_finish_isolation_between_accounts(w: StreakWorld) -> None:
    """验收「finish 只作用于本账号：A 账号锁定不影响 B 账号（查询带 account_id）」。"""
    setup_streak_b(w)
    alice, bob = w.alice(), w.bob()
    log_today(alice, 1400.0)
    a_body = post_finish(alice)
    assert today_energy(bob)["finish"] is None
    assert w.ns.finish_of(w.b, D) is None
    assert delete_finish(bob) == {"ok": True}  # B 撤销不影响 A
    assert today_energy(alice)["finish"]["intake_kcal"] == pytest.approx(a_body["intake_kcal"])
    log_today(bob, 3000.0)
    b_body = post_finish(bob)
    assert b_body["met"] is False
    assert b_body["target_deficit"] == pytest.approx(275.0)  # B 自己的目标
    assert today_energy(alice)["finish"]["met"] is True
    assert finish_rows(w, w.a, D) == 1 and finish_rows(w, w.b, D) == 1


def test_b_food_change_does_not_clear_a_lock(w: StreakWorld) -> None:
    alice, bob = w.alice(), w.bob()
    log_today(alice, 1400.0)
    post_finish(alice)
    log_today(bob, 500.0)
    r = bob.put(f"/api/food/day/{D.isoformat()}", json={"incomplete": True})
    assert r.status_code == 200, r.text
    assert today_energy(alice)["finish"] is not None


def test_b_streak_ignores_a_lock(w: StreakWorld) -> None:
    """A 的锁定行不进入 B 的连续达成和月历。"""
    setup_streak_b(w)
    lock(w, w.a, ago(2), met=False)
    lock(w, w.a, ago(5), met=True)
    days = calendar_days(w.bob())
    assert days[ago(2).isoformat()]["locked"] is False
    # energy-simple 重写：W = 300 + Garmin bmr 1300 = 1600（不再用公式 1240.25）→ 缺口 300 ≥ 275
    assert days[ago(2).isoformat()]["status"] == "met"
    assert days[ago(5).isoformat()]["locked"] is False
    assert days[ago(5).isoformat()]["status"] == "incomplete"


# ================================================================ 时区


def test_finish_today_by_account_timezone() -> None:
    """验收「时区：『今天』按账号时区」：UTC 17:00 → 上海已是 D+1，伦敦仍是 D。
    跨 UTC 日界的饮食记录归属不变（记录按 day 字段归属）。"""
    w = streak_world(Clock(datetime(2026, 11, 20, 17, 0, tzinfo=UTC)))
    alice, bob = w.alice(), w.bob()
    log_today(alice, 1200.0, day=TOMORROW)
    a_body = post_finish(alice)
    assert a_body["intake_kcal"] == pytest.approx(1200.0)  # 只算上海 D+1 的记录
    assert w.ns.finish_of(w.a, TOMORROW) is not None
    assert w.ns.finish_of(w.a, D) is None
    log_today(bob, 700.0, day=D)
    b_body = post_finish(bob)
    assert b_body["intake_kcal"] == pytest.approx(700.0)
    assert w.ns.finish_of(w.b, D) is not None
    assert w.ns.finish_of(w.b, TOMORROW) is None
    assert today_energy(alice)["finish"]["intake_kcal"] == pytest.approx(1200.0)
    assert today_energy(bob)["finish"]["intake_kcal"] == pytest.approx(700.0)


def test_yesterday_by_account_timezone() -> None:
    """验收「『昨天』按账号时区」：UTC 17:00 时，上海的昨天是 D（只有半天数据 → pending），
    伦敦的昨天是 D−1（完整数据，达成）。"""
    w = streak_world(Clock(datetime(2026, 11, 20, 17, 0, tzinfo=UTC)))
    setup_streak_b(w)
    w.ns.add_log(w.a, D, "lunch", "x", 1400.0)
    sa = today_energy(w.alice())["streak"]
    sb = today_energy(w.bob())["streak"]
    assert sa["yesterday_status"] == "pending"
    assert sa["current"] == 7
    assert sb["yesterday_status"] == "met"
    assert sb["current"] == 4  # energy-simple 重写：B 的 W = 1600，D−1 … D−4 都达成（原 D−2 接近）
