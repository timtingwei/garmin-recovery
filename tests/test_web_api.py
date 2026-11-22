"""web 数据接口的验收测试（docs/specs/web.md）。

覆盖 today、trends、activities、隔离、设置、管理员、静态文件。

数据集和接口约定见 tests/webworld.py。JSON 约定（测试即规格）：
- /api/today：DailySummary 的字段（recovery、strain 为对象，含各自的 reason）+ day + energy（null）
- /api/trends：{"metric", "days", "points": [{"day", "value"}], "summary": {...}}，
  points 按日期升序，最后一项是今天；summary 键名见各 metric 的测试；
  平均值不要求取整（容差 0.051，允许保留 1 位小数）
- /api/activities：{"items": [...]}，按 start_utc 倒序；
  before = 上一页最后一项的 start_utc（严格早于）
- /api/activities/{id}：运动字段 + hr_zones（[{zone, seconds, low_bpm}]）+ strain（当天负荷贡献）
- /api/me：{"username", "is_admin", "settings": {display_name, default_page, style, show_food,
  show_recovery, base_sleep_hours}, "account": {"region", "last_sync_at", ...}}
- /api/family/status：成员列表（JSON 数组），每项只有 display_name、region、last_sync_at、
  last_sync_error、auth_expired
"""

from __future__ import annotations

import dataclasses
import json
import math
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from webworld import (
    PW_ALICE,
    Clock,
    D,
    World,
    below_baseline,
    hrv_baseline,
    make_world,
    mean,
    present,
    report,
    window,
)

AVG_TOL = 0.051
TREND_METRICS = ("recovery", "hrv", "rhr", "sleep", "strain", "activity_days")


@pytest.fixture
def world() -> World:
    return make_world()


def jsonable(obj: Any) -> Any:
    """dataclass → 与 JSON 相同的结构（date → 字符串，tuple → list）。"""
    return json.loads(json.dumps(dataclasses.asdict(obj), default=str))


def assert_matches(actual: Any, expected: Any, path: str = "$") -> None:
    """actual 必须包含 expected 的全部键（可以多），数值按相对 1e-6 比较。"""
    if isinstance(expected, dict):
        assert isinstance(actual, dict), f"{path}: {actual!r} is not an object"
        for k, v in expected.items():
            assert k in actual, f"{path}.{k} missing"
            assert_matches(actual[k], v, f"{path}.{k}")
    elif isinstance(expected, list):
        assert isinstance(actual, list), f"{path}: {actual!r} is not a list"
        assert len(actual) == len(expected), f"{path}: length {len(actual)} != {len(expected)}"
        for i, (x, y) in enumerate(zip(actual, expected, strict=True)):
            assert_matches(x, y, f"{path}[{i}]")
    elif isinstance(expected, float) and not isinstance(expected, bool):
        assert actual == pytest.approx(expected, rel=1e-6), f"{path}: {actual} != {expected}"
    else:
        assert actual == expected, f"{path}: {actual!r} != {expected!r}"


def trends(c: Any, metric: str, days: int, **params: Any) -> dict[str, Any]:
    r = c.get("/api/trends", params={"metric": metric, "days": days, **params})
    assert r.status_code == 200, r.text
    return dict(r.json())


def by_day(body: dict[str, Any]) -> dict[date, Any]:
    return {date.fromisoformat(p["day"]): p["value"] for p in body["points"]}


# ================================================================ today


def test_today_matches_daily_summary(world: World) -> None:
    exp = jsonable(report().daily_summary(world.store, world.a.id, D, base_sleep_hours=7.5))
    r = world.alice().get("/api/today")
    assert r.status_code == 200, r.text
    body = r.json()
    for key in ("recovery", "strain", "strain_target", "sleep_score", "sleep_hours",
                "sleep_need_hours", "sleep_stages", "sleep_start_utc", "sleep_end_utc",
                "activities", "burn_kcal", "day", "energy"):  # fmt: skip
        assert key in body, key
    assert body["day"] == "2026-11-20"
    # 热量环由 nutrition-weight 提供（键名见该规格「与 web 的衔接」）
    assert isinstance(body["energy"], dict)
    assert set(body["energy"]) >= {
        "intake_kcal", "burn_kcal", "suggested_kcal", "remaining_kcal", "deficit_kcal",
        "ratio", "status", "floor_applied", "complete", "meals",
    }  # fmt: skip
    assert_matches(body, exp)
    assert body["recovery"]["score"] is not None
    assert body["burn_kcal"] == 2000


def test_today_date_param(world: World) -> None:
    day = D - timedelta(days=1)
    exp = jsonable(report().daily_summary(world.store, world.a.id, day))
    body = world.alice().get("/api/today", params={"date": day.isoformat()}).json()
    assert body["day"] == day.isoformat()
    assert_matches(body, exp)
    # 当天的运动带负荷贡献
    assert [a["id"] for a in body["activities"]] == ["a-1"]
    assert body["activities"][0]["strain"] == pytest.approx(exp["activities"][0]["strain"])


def test_today_invalid_date_is_422(world: World) -> None:
    assert world.alice().get("/api/today", params={"date": "2026-13-01"}).status_code == 422


def test_today_none_metrics_carry_reason(world: World) -> None:
    """B 只有 10 天数据（HRV 基线建立中），没有心率采样：恢复和负荷为 None 且带原因。"""
    body = world.bob().get("/api/today").json()
    assert body["recovery"]["score"] is None
    assert body["recovery"]["reason"] == "baseline_building"
    assert body["strain"]["score"] is None
    assert body["strain"]["reason"] == "no_hr_samples"
    assert body["strain_target"] is None


def test_today_no_hrv_reason(world: World) -> None:
    day = D - timedelta(days=6)  # i = 6：没有 HRV
    body = world.alice().get("/api/today", params={"date": day.isoformat()}).json()
    assert body["recovery"]["score"] is None
    assert body["recovery"]["reason"] == "no_hrv"


# ================================================================ "今天"按账号时区


def test_today_uses_account_timezone() -> None:
    """UTC 2026-11-20 17:00 = 上海 11-21 01:00 = 伦敦 11-20 17:00。"""
    w = make_world(clock=Clock(datetime(2026, 11, 20, 17, 0, tzinfo=UTC)))
    assert w.alice().get("/api/today").json()["day"] == "2026-11-21"
    assert w.bob().get("/api/today").json()["day"] == "2026-11-20"


def test_today_before_local_midnight() -> None:
    w = make_world(clock=Clock(datetime(2026, 11, 20, 15, 59, tzinfo=UTC)))  # 上海 23:59
    assert w.alice().get("/api/today").json()["day"] == "2026-11-20"


def test_trends_window_ends_at_account_today() -> None:
    w = make_world(clock=Clock(datetime(2026, 11, 20, 17, 0, tzinfo=UTC)))
    body = trends(w.alice(), "rhr", 7)
    assert body["points"][-1]["day"] == "2026-11-21"
    assert body["points"][0]["day"] == "2026-11-15"
    body_b = trends(w.bob(), "rhr", 7)
    assert body_b["points"][-1]["day"] == "2026-11-20"


# ================================================================ trends：结构


@pytest.mark.parametrize("days", [7, 30, 90])
@pytest.mark.parametrize("metric", TREND_METRICS)
def test_trends_shape(world: World, metric: str, days: int) -> None:
    body = trends(world.alice(), metric, days)
    assert body["metric"] == metric
    assert body["days"] == days
    assert [p["day"] for p in body["points"]] == [d.isoformat() for d in window(D, days)]
    assert all("value" in p for p in body["points"])
    assert isinstance(body["summary"], dict)


@pytest.mark.parametrize("metric", ["kcal", "weight"])
def test_trends_kcal_weight_available(world: World, metric: str) -> None:
    """nutrition-weight 补上了 kcal、weight（原来返回 422 metric_not_available）。
    详细数值见 tests/test_nutrition_api.py。"""
    r = world.alice().get("/api/trends", params={"metric": metric, "days": 7})
    assert r.status_code == 200, r.text
    assert "metric_not_available" not in r.text
    body = r.json()
    assert body["metric"] == metric
    assert body["days"] == 7
    assert [p["day"] for p in body["points"]] == [d.isoformat() for d in window(D, 7)]
    assert all("value" in p for p in body["points"])
    assert isinstance(body["summary"], dict)


@pytest.mark.parametrize(
    "params",
    [
        {"metric": "foo", "days": 7},
        {"metric": "recovery", "days": 14},
        {"metric": "recovery", "days": "abc"},
        {"days": 7},
        {"metric": "sleep_score", "days": 7},
    ],
)
def test_trends_invalid_params_422(world: World, params: dict[str, Any]) -> None:
    assert world.alice().get("/api/trends", params=params).status_code == 422


# ================================================================ trends：数值和汇总


@pytest.mark.parametrize("days", [7, 30, 90])
def test_trends_recovery(world: World, days: int) -> None:
    w = window(D, days)
    exp = dict(report().series(world.store, world.a.id, "recovery", w[0], w[-1]))
    body = trends(world.alice(), "recovery", days)
    assert by_day(body) == exp
    vals = present(list(exp.values()))
    s = body["summary"]
    assert s["avg"] == pytest.approx(mean(vals), abs=AVG_TOL)
    assert s["green_days"] == sum(v >= 67 for v in vals)
    assert s["red_days"] == sum(v <= 33 for v in vals)
    if days == 90:  # 数据设计：区间里同时有绿色和红色的天
        assert s["green_days"] > 0 and s["red_days"] > 0


@pytest.mark.parametrize("days", [7, 30, 90])
def test_trends_hrv(world: World, days: int) -> None:
    a, w = world.a, window(D, days)
    body = trends(world.alice(), "hrv", days)
    assert by_day(body) == {d: a.hrv.get(d) for d in w}
    s = body["summary"]
    assert s["avg"] == pytest.approx(mean([a.hrv.get(d) for d in w]), abs=AVG_TOL)
    bl = hrv_baseline(a, D)
    assert s["baseline_range"] == pytest.approx(
        [math.exp(bl.mean - bl.sd), math.exp(bl.mean + bl.sd)], abs=AVG_TOL
    )
    below, judged = below_baseline(a, w)
    assert s["below_baseline_days"] == below
    assert s["judged_days"] == judged


def test_trends_hrv_below_baseline_uses_each_days_own_baseline(world: World) -> None:
    """90 天区间内 HRV 水平从 ≈42 变到 ≈60：用今天的基线判断会得到完全不同的结果。"""
    a, w = world.a, window(D, 90)
    below, judged = below_baseline(a, w)
    bl_today = hrv_baseline(a, D)
    naive = sum(
        1
        for d in w
        if a.hrv.get(d) is not None and a.hrv[d] < math.exp(bl_today.mean - bl_today.sd)
    )
    assert naive != below  # 数据设计前提
    # 最早几天（D−89 … D−86）之前不足 14 天数据，基线为 None，不计入
    assert hrv_baseline(a, w[0]) is None
    days_with_hrv = sum(1 for d in w if a.hrv.get(d) is not None)
    assert judged < days_with_hrv
    s = trends(world.alice(), "hrv", 90)["summary"]
    assert s["below_baseline_days"] == below
    assert s["judged_days"] == judged


def test_trends_hrv_baseline_building(world: World) -> None:
    s = trends(world.bob(), "hrv", 7)["summary"]
    assert s["baseline_range"] is None  # 基线建立中
    assert s["below_baseline_days"] == 0
    assert s["judged_days"] == 0


@pytest.mark.parametrize("days", [7, 30, 90])
def test_trends_rhr(world: World, days: int) -> None:
    a, w = world.a, window(D, days)
    body = trends(world.alice(), "rhr", days)
    assert by_day(body) == {d: a.rhr.get(d) for d in w}
    vals = present([a.rhr.get(d) for d in w])
    s = body["summary"]
    assert s["avg"] == pytest.approx(mean(vals), abs=AVG_TOL)
    assert s["min"] == min(vals)
    assert s["max"] == max(vals)


@pytest.mark.parametrize("days", [7, 30, 90])
def test_trends_sleep(world: World, days: int) -> None:
    a, w = world.a, window(D, days)
    body = trends(world.alice(), "sleep", days)
    got = by_day(body)
    for d in w:
        if a.sleep_h.get(d) is None:
            assert got[d] is None
        else:
            assert got[d] == pytest.approx(a.sleep_h[d])
    vals = present([a.sleep_h.get(d) for d in w])
    s = body["summary"]
    assert s["avg"] == pytest.approx(mean(vals), abs=AVG_TOL)
    assert s["short_days"] == sum(v < 7 for v in vals)
    assert s["sleep_debt_hours"] == pytest.approx(sum(max(0.0, 7.5 - v) for v in vals), abs=AVG_TOL)


def test_trends_sleep_debt_ignores_high_strain(world: World) -> None:
    """D−10 负荷很高（今晚需求有加成），但睡眠债只用基础睡眠需求 7.5 计算。"""
    a, w = world.a, window(D, 30)
    hi = D - timedelta(days=10)
    st = report().daily_summary(world.store, a.id, hi)
    assert st.strain.score is not None and st.strain.score >= 14
    assert st.sleep_need_hours > 7.5  # 数据设计前提：DailySummary 的今晚需求更高
    vals = present([a.sleep_h.get(d) for d in w])
    s = trends(world.alice(), "sleep", 30)["summary"]
    assert s["sleep_debt_hours"] == pytest.approx(sum(max(0.0, 7.5 - v) for v in vals), abs=AVG_TOL)


def test_trends_sleep_debt_uses_users_base_sleep_hours(world: World) -> None:
    c = world.alice()
    assert c.patch("/api/me/settings", json={"base_sleep_hours": 8.0}).status_code == 200
    vals = present([world.a.sleep_h.get(d) for d in window(D, 30)])
    s = trends(c, "sleep", 30)["summary"]
    assert s["sleep_debt_hours"] == pytest.approx(sum(max(0.0, 8.0 - v) for v in vals), abs=AVG_TOL)


@pytest.mark.parametrize("days", [7, 30, 90])
def test_trends_strain(world: World, days: int) -> None:
    w = window(D, days)
    exp = dict(report().series(world.store, world.a.id, "strain", w[0], w[-1]))
    body = trends(world.alice(), "strain", days)
    got = by_day(body)
    for d in w:
        if exp[d] is None:
            assert got[d] is None
        else:
            assert got[d] == pytest.approx(exp[d])
    vals = present(list(exp.values()))
    s = body["summary"]
    assert s["avg"] == pytest.approx(mean(vals), abs=AVG_TOL)
    assert s["high_days"] == sum(v >= 14 for v in vals)
    assert s["max"] == pytest.approx(max(vals))
    if days == 90:  # 数据设计：有 ≥14 的天（含恰好 14.0），也有 < 14 的天
        assert 0 < s["high_days"] < len(vals)


@pytest.mark.parametrize("days", [7, 30, 90])
def test_trends_activity_days(world: World, days: int) -> None:
    w = window(D, days)
    acts = [a for a in world.a.acts if w[0] <= a.day <= w[-1]]
    dur: dict[date, float] = {}
    kcal: dict[date, int] = {}
    for a in acts:
        dur[a.day] = dur.get(a.day, 0.0) + a.duration_s
        kcal[a.day] = kcal.get(a.day, 0) + a.kcal
    body = trends(world.alice(), "activity_days", days)
    pts = {date.fromisoformat(p["day"]): p for p in body["points"]}
    for d in w:
        if d in dur:
            assert pts[d]["value"] == pytest.approx(dur[d])  # 当天运动总时长（秒）
            assert pts[d]["kcal"] == kcal[d]
        else:
            assert pts[d]["value"] in (0, None)
    s = body["summary"]
    assert s["active_days"] == len(dur)
    assert s["total_duration_s"] == pytest.approx(sum(dur.values()))
    assert s["total_kcal"] == sum(kcal.values())
    assert s["avg_active_days_per_week"] == pytest.approx(len(dur) / days * 7, abs=AVG_TOL)


def test_trends_activity_days_two_activities_one_day(world: World) -> None:
    pts = {p["day"]: p for p in trends(world.alice(), "activity_days", 7)["points"]}
    d4 = (D - timedelta(days=4)).isoformat()
    assert pts[d4]["value"] == pytest.approx(1800.0 + 3600.0)
    assert pts[d4]["kcal"] == 300 + 550
    s = trends(world.alice(), "activity_days", 7)["summary"]
    assert s["active_days"] == 3  # D−1、D−2、D−4


# ================================================================ activities


def test_activities_default_limit_and_order(world: World) -> None:
    r = world.alice().get("/api/activities")
    assert r.status_code == 200, r.text
    items = r.json()["items"]
    assert len(items) == 30
    starts = [it["start_utc"] for it in items]
    assert starts == sorted(starts, reverse=True)
    newest = sorted(world.a.acts, key=lambda a: a.start, reverse=True)
    assert [it["id"] for it in items] == [a.id for a in newest[:30]]


def test_activities_pagination(world: World) -> None:
    c = world.alice()
    seen: list[str] = []
    before: str | None = None
    for _ in range(20):
        params: dict[str, Any] = {"limit": 7}
        if before:
            params["before"] = before
        items = c.get("/api/activities", params=params).json()["items"]
        if not items:
            break
        assert len(items) <= 7
        seen += [it["id"] for it in items]
        before = items[-1]["start_utc"]
    newest = sorted(world.a.acts, key=lambda a: a.start, reverse=True)
    assert seen == [a.id for a in newest]  # 没有重复、没有遗漏、整体倒序


def test_activities_item_fields(world: World) -> None:
    items = world.alice().get("/api/activities", params={"limit": 1}).json()["items"]
    assert len(items) == 1
    it = items[0]
    assert it["id"] == "a-1"
    assert it["day"] == (D - timedelta(days=1)).isoformat()
    assert it["duration_s"] == pytest.approx(3600.0)
    assert it["kcal"] == 600
    assert it["avg_hr"] == 155
    assert it["max_hr"] == 175
    assert it["type"] == "running"


def test_activity_detail(world: World) -> None:
    day = D - timedelta(days=1)
    exp = report().daily_summary(world.store, world.a.id, day).activities[0]
    assert exp.id == "a-1" and exp.strain is not None
    r = world.alice().get("/api/activities/a-1")
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["id"] == "a-1"
    assert b["duration_s"] == pytest.approx(3600.0)
    assert b["kcal"] == 600
    assert b["avg_hr"] == 155
    assert b["max_hr"] == 175
    assert b["aerobic_te"] == pytest.approx(3.2)
    assert b["anaerobic_te"] == pytest.approx(1.1)
    assert b["device_id"] == "dev-a"
    assert "distance_m" in b  # 当前数据表没有距离，可以为 null
    zones = sorted(b["hr_zones"], key=lambda z: z["zone"])
    assert [(z["zone"], z["seconds"], z["low_bpm"]) for z in zones] == [
        (1, 300.0, 98), (2, 900.0, 117), (3, 1200.0, 136), (4, 900.0, 155), (5, 300.0, 174),
    ]  # fmt: skip
    assert b["strain"] == pytest.approx(exp.strain)  # 当天负荷贡献


def test_activity_detail_without_zones(world: World) -> None:
    b = world.alice().get("/api/activities/a-20").json()
    assert b["hr_zones"] == []


def test_activity_detail_unknown_404(world: World) -> None:
    assert world.alice().get("/api/activities/does-not-exist").status_code == 404


# ================================================================ 隔离


def test_isolation_today(world: World) -> None:
    c = world.alice()
    exp = jsonable(report().daily_summary(world.store, world.a.id, D))
    for params in ({}, {"account_id": world.b.id}, {"user_id": 2, "account": "family"}):
        body = c.get("/api/today", params=params).json()
        assert_matches(body, exp)
        assert body["burn_kcal"] == 2000  # B 是 3000
    bob_body = world.bob().get("/api/today").json()
    assert bob_body["burn_kcal"] == 3000


def test_isolation_trends(world: World) -> None:
    c = world.alice()
    w = window(D, 7)
    exp = {d: world.a.rhr.get(d) for d in w}
    for params in ({}, {"account_id": world.b.id}, {"user_id": 2}):
        assert by_day(trends(c, "rhr", 7, **params)) == exp
    assert by_day(trends(world.bob(), "rhr", 7)) == {d: world.b.rhr.get(d) for d in w}


def test_isolation_activities_list(world: World) -> None:
    c = world.alice()
    a_ids = {a.id for a in world.a.acts}
    for params in ({"limit": 100}, {"limit": 100, "account_id": world.b.id}):
        ids = [it["id"] for it in c.get("/api/activities", params=params).json()["items"]]
        assert set(ids) == a_ids
        assert "b-run-1" not in ids
    bob_ids = [it["id"] for it in world.bob().get("/api/activities").json()["items"]]
    assert sorted(bob_ids) == ["b-run-1", "shared-1"]


def test_isolation_activity_detail(world: World) -> None:
    c = world.alice()
    assert c.get("/api/activities/b-run-1").status_code == 404
    assert c.get("/api/activities/b-run-1", params={"account_id": world.b.id}).status_code == 404
    # 两个账号都有 "shared-1"：各自只看到自己的
    assert c.get("/api/activities/shared-1").json()["kcal"] == 250
    assert world.bob().get("/api/activities/shared-1").json()["kcal"] == 999
    assert world.bob().get("/api/activities/a-1").status_code == 404


# ================================================================ /api/me 和设置

DEFAULTS = {
    "default_page": "today",
    "style": "clean",
    "show_food": True,
    "show_recovery": True,
    "base_sleep_hours": 7.5,
}


def test_me_defaults(world: World) -> None:
    me = world.bob().get("/api/me").json()
    assert me["username"] == "bob"
    assert me["is_admin"] is False
    assert me["settings"]["display_name"] == "bob"  # 默认 = 用户名
    for k, v in DEFAULTS.items():
        assert me["settings"][k] == v, k
    assert me["account"]["region"] == "global"
    assert "last_sync_at" in me["account"]


def test_me_display_name_and_admin(world: World) -> None:
    me = world.alice().get("/api/me").json()
    assert me["settings"]["display_name"] == "Alice"
    assert me["is_admin"] is True
    assert me["account"]["region"] == "cn"


def test_me_account_last_sync(world: World) -> None:
    world.store.log_sync(world.a.id, "2026-11-20T01:00:00Z", "2026-11-20T01:05:00Z", 3, 0, None)
    acc = world.alice().get("/api/me").json()["account"]
    assert acc["last_sync_at"] == "2026-11-20T01:05:00Z"


@pytest.mark.parametrize(
    "patch",
    [
        {"default_page": "trend"},
        {"default_page": "food"},
        {"default_page": "sport"},
        {"default_page": "me"},
        {"style": "night"},
        {"style": "clean"},
        {"show_food": False},
        {"show_recovery": False},
        {"base_sleep_hours": 8.0},
        {"display_name": "Bobby"},
        {"style": "night", "default_page": "sport", "show_food": False},
    ],
)
def test_settings_patch_valid(world: World, patch: dict[str, Any]) -> None:
    c = world.bob()
    r = c.patch("/api/me/settings", json=patch)
    assert r.status_code == 200, r.text
    settings = c.get("/api/me").json()["settings"]
    for k, v in patch.items():
        assert settings[k] == v
    for k, v in DEFAULTS.items():  # 没有修改的字段保持不变
        if k not in patch:
            assert settings[k] == v


@pytest.mark.parametrize(
    "patch",
    [
        {"default_page": "home"},
        {"default_page": "trends"},
        {"style": "dark"},
        {"style": "Night"},
        {"show_food": "maybe"},
        {"show_recovery": [1]},
        {"base_sleep_hours": "abc"},
        {"base_sleep_hours": 0},
        {"base_sleep_hours": -1},
        {"base_sleep_hours": 25},
        {"is_admin": True},
        {"account_id": 2},
        {"username": "alice"},
        {"password": "x"},
    ],
)
def test_settings_patch_invalid_422(world: World, patch: dict[str, Any]) -> None:
    c = world.bob()
    r = c.patch("/api/me/settings", json=patch)
    assert r.status_code == 422, r.text
    me = c.get("/api/me").json()
    assert me["username"] == "bob"
    assert me["is_admin"] is False
    for k, v in DEFAULTS.items():
        assert me["settings"][k] == v


def test_settings_persist_on_server(world: World) -> None:
    """风格保存在服务器：另一台设备（新会话）看到同样的风格。"""
    assert world.bob().patch("/api/me/settings", json={"style": "night"}).status_code == 200
    assert world.bob().get("/api/me").json()["settings"]["style"] == "night"
    # 不影响别人
    assert world.alice().get("/api/me").json()["settings"]["style"] == "clean"


def test_login_returns_me(world: World) -> None:
    r = world.client().post("/api/login", json={"username": "alice", "password": PW_ALICE})
    assert r.status_code == 200
    body = r.json()
    assert body["username"] == "alice"
    assert body["settings"]["default_page"] == "today"


# ================================================================ 管理员


# 规格 web-followup-2「PR B 规格缺口决议」7：新增 garmin_display_name、bound（仍然没有健康数据）
FAMILY_KEYS = {
    "display_name",
    "region",
    "last_sync_at",
    "last_sync_error",
    "auth_expired",
    "garmin_display_name",
    "bound",
}


def test_family_status_admin(world: World) -> None:
    world.store.log_sync(world.a.id, "2026-11-20T01:00:00Z", "2026-11-20T01:05:00Z", 3, 0, None)
    world.store.log_sync(
        world.b.id, "2026-11-20T02:00:00Z", "2026-11-20T02:00:01Z", 0, 0, "auth_expired"
    )
    r = world.alice().get("/api/family/status")
    assert r.status_code == 200, r.text
    members = r.json()
    assert isinstance(members, list)
    for m in members:
        assert set(m) == FAMILY_KEYS  # 只有状态字段，没有任何健康数据
    by_name = {m["display_name"]: m for m in members}
    bob = by_name["bob"]
    assert bob["region"] == "global"
    assert bob["last_sync_at"] == "2026-11-20T02:00:01Z"
    assert bob["last_sync_error"] == "auth_expired"
    assert bob["auth_expired"] is True
    if "Alice" in by_name:
        assert by_name["Alice"]["auth_expired"] is False
        assert by_name["Alice"]["last_sync_error"] is None


def test_family_status_never_synced(world: World) -> None:
    members = world.alice().get("/api/family/status").json()
    bob = {m["display_name"]: m for m in members}["bob"]
    assert bob["last_sync_at"] is None
    assert bob["auth_expired"] is False


def test_family_status_contains_no_health_values(world: World) -> None:
    text = world.alice().get("/api/family/status").text
    for word in ("hrv", "recovery", "strain", "sleep", "kcal", "resting", "3000", "95.0"):
        assert word not in text.lower(), word


def test_family_status_non_admin_403(world: World) -> None:
    assert world.bob().get("/api/family/status").status_code == 403


# ================================================================ 静态文件


def test_index_without_login(world: World) -> None:
    r = world.client().get("/")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/html")
    assert "<html" in r.text.lower()
