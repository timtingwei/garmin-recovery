"""饮食、体重、目标接口的验收测试（docs/specs/nutrition-weight.md「API」「与 web 的衔接」）。

JSON 约定（测试即规格，Lead 确认的部分见 tests/nutritionworld.py）：
- 记录对象（log）：{id, day, meal, name, kcal, servings, food_item_id, protein_g, fat_g, carbs_g}
- 常用食物对象（item）：{id, name, kcal_per_serving, serving_desc, use_count, ...}
- GET /api/food?date=（默认今天）：{day, logs: [log], items: [item]（按 use_count 降序）,
  incomplete: bool（"这天没记全"开关）, energy: 与 /api/today 的 energy 相同}
- POST /api/food/log：手动 {day, meal, name, kcal, servings?, save_as_item?, protein_g?, fat_g?,
  carbs_g?}；从常用食物 {day, meal, food_item_id, servings?}（kcal = kcal_per_serving × servings）。
  返回 200/201 + 新记录（log）。day 必须在账号"今天"往前 7 天内（含今天），否则 422
- PATCH /api/food/log/{id}：{servings?, kcal?, meal?} → 200 + 修改后的记录；DELETE → 200/204
- PUT /api/food/day/{date}：{incomplete: bool} → 200（日期同样限 7 天内）
- GET /api/food/items → {"items": [item]}；POST {name, kcal_per_serving, serving_desc?} → item；
  DELETE /api/food/items/{id} → 200/204
- POST /api/weight：{weight_kg, body_fat_pct?, time?（UTC ISO，缺省为当前时间）} → 200/201
- GET / PUT /api/goal：{target_kg, weekly_rate_kg}，默认 {null, 0.5}
- 别人的 ID 一律 404；servings 范围 0.1–10，meal ∈ breakfast/lunch/dinner/snack，否则 422
- /api/today 的 energy、/api/trends kcal / weight 的键名见规格「与 web 的衔接」
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import pytest
from nutritionworld import (
    KCAL_PER_KG,
    days_back,
    energy_json,
    morning_utc,
    nutrition_store,
    ref_ema,
    set_burn,
)
from webworld import D, World, make_world, window

from garmin_recovery.ingest.parse import StatsRow

Y = D - timedelta(days=1)

ENERGY_KEYS = {
    "intake_kcal", "burn_kcal", "suggested_kcal", "remaining_kcal", "deficit_kcal", "ratio",
    "status", "floor_applied", "complete", "meals",
}  # fmt: skip
OK = (200, 201)
DELETED = (200, 204)


@pytest.fixture
def world() -> World:
    w = make_world()
    set_burn(w.store, w.a.id, days_back(130), 2500)  # A：消耗固定 2500
    return w


# deficit-unify 重写：A 今天 S' = 2500（f = 1）≥ M + E（M = 1900，E = 0）→ Ĉ = S' = 2500；
# E = 0 < Ē → 额度 = round(Ĉ − D) = 1950（deficit-streak 的 P ≈ 2560.71、额度 2011 已被取代）
A_P = 2500.0
A_BUDGET = round(A_P - 550)  # 1950


def food(c: Any, day: date | None = None) -> dict[str, Any]:
    r = c.get("/api/food", params={"date": day.isoformat()} if day else {})
    assert r.status_code == 200, r.text
    return dict(r.json())


def post_log(c: Any, **body: Any) -> dict[str, Any]:
    body.setdefault("day", D.isoformat())
    body.setdefault("meal", "lunch")
    r = c.post("/api/food/log", json=body)
    assert r.status_code in OK, r.text
    return dict(r.json())


def post_item(c: Any, name: str, kcal: float, desc: str | None = None) -> dict[str, Any]:
    r = c.post(
        "/api/food/items", json={"name": name, "kcal_per_serving": kcal, "serving_desc": desc}
    )
    assert r.status_code in OK, r.text
    return dict(r.json())


def items(c: Any) -> list[dict[str, Any]]:
    r = c.get("/api/food/items")
    assert r.status_code == 200, r.text
    return list(r.json()["items"])


def trends(c: Any, metric: str, days: int) -> dict[str, Any]:
    r = c.get("/api/trends", params={"metric": metric, "days": days})
    assert r.status_code == 200, r.text
    return dict(r.json())


# ================================================================ 记录、汇总立即更新


def test_food_empty_day(world: World) -> None:
    body = food(world.alice())
    assert body["day"] == D.isoformat()
    assert body["logs"] == []
    assert body["items"] == []
    assert body["incomplete"] is False
    assert set(body["energy"]) >= ENERGY_KEYS
    assert body["energy"]["intake_kcal"] == 0
    assert body["energy"]["complete"] is False
    assert abs(body["energy"]["suggested_kcal"] - A_BUDGET) <= 1


def test_today_energy_fields(world: World) -> None:
    e = energy_json(world, world.alice())
    assert set(e) >= ENERGY_KEYS
    assert e["intake_kcal"] == 0
    assert e["complete"] is False
    assert e["burn_kcal"] == 2500
    assert abs(e["suggested_kcal"] - A_BUDGET) <= 1
    assert e["floor_applied"] is False
    assert e["status"] == "under"


def test_log_updates_food_and_today(world: World) -> None:
    """验收：记录一餐后 /api/food 和 /api/today 的汇总立即更新；修改、删除同样生效。"""
    c = world.alice()
    log = post_log(c, meal="breakfast", name="燕麦", kcal=350, protein_g=12)
    assert isinstance(log["id"], int)
    assert (log["meal"], log["name"], log["day"]) == ("breakfast", "燕麦", D.isoformat())
    assert log["kcal"] == pytest.approx(350)
    assert log["servings"] == pytest.approx(1.0)
    post_log(c, meal="lunch", name="面", kcal=650)
    body = food(c)
    assert sorted(x["name"] for x in body["logs"]) == ["燕麦", "面"]
    assert body["energy"]["intake_kcal"] == pytest.approx(1000)
    e = energy_json(world, c)
    assert e["intake_kcal"] == pytest.approx(1000)
    assert e["remaining_kcal"] == pytest.approx(e["suggested_kcal"] - 1000)
    assert e["ratio"] == pytest.approx(1000 / e["suggested_kcal"], abs=0.01)

    r = c.patch(f"/api/food/log/{log['id']}", json={"kcal": 150, "meal": "snack"})
    assert r.status_code == 200, r.text
    assert r.json()["kcal"] == pytest.approx(150)
    assert r.json()["meal"] == "snack"
    assert food(c)["energy"]["intake_kcal"] == pytest.approx(800)
    assert energy_json(world, c)["intake_kcal"] == pytest.approx(800)

    r = c.patch(f"/api/food/log/{log['id']}", json={"servings": 2})
    assert r.status_code == 200, r.text
    assert r.json()["servings"] == pytest.approx(2.0)

    assert c.delete(f"/api/food/log/{log['id']}").status_code in DELETED
    body = food(c)
    assert [x["name"] for x in body["logs"]] == ["面"]
    assert body["energy"]["intake_kcal"] == pytest.approx(650)
    assert energy_json(world, c)["intake_kcal"] == pytest.approx(650)


def test_food_date_param(world: World) -> None:
    c = world.alice()
    yesterday = D - timedelta(days=1)
    post_log(c, day=yesterday.isoformat(), name="昨天", kcal=900)
    assert food(c)["logs"] == []
    body = food(c, yesterday)
    assert body["day"] == yesterday.isoformat()
    assert [x["name"] for x in body["logs"]] == ["昨天"]
    assert energy_json(world, c, yesterday)["intake_kcal"] == pytest.approx(900)
    assert c.get("/api/food", params={"date": "2026-02-30"}).status_code == 422


@pytest.mark.parametrize(
    "body",
    [
        {"meal": "brunch", "name": "x", "kcal": 100},
        {"meal": "lunch", "name": "x", "kcal": 100, "servings": 0},
        {"meal": "lunch", "name": "x", "kcal": 100, "servings": 11},
        {"meal": "lunch", "kcal": 100},  # 手动输入缺食物名
        {"meal": "lunch", "name": "x"},  # 手动输入缺卡路里
        {"meal": "lunch", "name": "x", "kcal": 100, "day": "not-a-date"},
    ],
)
def test_log_invalid_body_422(world: World, body: dict[str, Any]) -> None:
    body = {"day": D.isoformat(), **body}
    assert world.alice().post("/api/food/log", json=body).status_code == 422


@pytest.mark.parametrize("patch", [{"meal": "brunch"}, {"servings": 0}, {"servings": 10.5}])
def test_patch_invalid_422(world: World, patch: dict[str, Any]) -> None:
    c = world.alice()
    log = post_log(c, name="x", kcal=100)
    assert c.patch(f"/api/food/log/{log['id']}", json=patch).status_code == 422
    assert food(c)["logs"][0]["kcal"] == pytest.approx(100)


@pytest.mark.parametrize("servings", [0.1, 0.5, 1.5, 2, 10])
def test_servings_range_accepted(world: World, servings: float) -> None:
    log = post_log(world.alice(), name="x", kcal=100, servings=servings)
    assert log["servings"] == pytest.approx(servings)


# ================================================================ 7 天补记范围


@pytest.mark.parametrize("back", [0, 1, 6])
def test_backfill_within_7_days(world: World, back: int) -> None:
    c = world.alice()
    day = D - timedelta(days=back)
    post_log(c, day=day.isoformat(), name="x", kcal=100)
    r = c.put(f"/api/food/day/{day.isoformat()}", json={"incomplete": True})
    assert r.status_code == 200, r.text


@pytest.mark.parametrize(
    "day", [D - timedelta(days=7), D - timedelta(days=30), D + timedelta(days=1)]
)
def test_backfill_outside_range_422(world: World, day: date) -> None:
    """只能补记过去 7 天内（含今天），更早或未来日期返回 422。"""
    c = world.alice()
    r = c.post(
        "/api/food/log", json={"day": day.isoformat(), "meal": "lunch", "name": "x", "kcal": 1}
    )
    assert r.status_code == 422
    assert c.put(f"/api/food/day/{day.isoformat()}", json={"incomplete": True}).status_code == 422
    assert nutrition_store(world.store).logs(world.a.id, day) == []


def test_backfill_range_uses_account_timezone(world: World) -> None:
    """时钟 UTC 11-20 17:00：上海已是 11-21（可记 11-15 … 11-21），伦敦仍是 11-20。"""
    world.clock.t = world.clock.t.replace(hour=17)
    a, b = world.alice(), world.bob()
    body = {"day": "2026-11-21", "meal": "lunch", "name": "x", "kcal": 1}
    assert a.post("/api/food/log", json=body).status_code in OK
    assert b.post("/api/food/log", json=body).status_code == 422
    old = {**body, "day": "2026-11-14"}
    assert a.post("/api/food/log", json=old).status_code == 422
    assert b.post("/api/food/log", json=old).status_code in OK


# ================================================================ 常用食物


def test_log_from_item_uses_item_kcal_and_servings(world: World) -> None:
    """验收：从常用食物添加时带出卡路里，份数可改；use_count 增加。"""
    c = world.alice()
    item = post_item(c, "米饭", 200, "1 碗")
    assert item["use_count"] == 0
    log = post_log(c, food_item_id=item["id"], servings=1.5)
    assert log["name"] == "米饭"
    assert log["kcal"] == pytest.approx(300)
    assert log["servings"] == pytest.approx(1.5)
    assert log["food_item_id"] == item["id"]
    log2 = post_log(c, meal="dinner", food_item_id=item["id"])
    assert log2["kcal"] == pytest.approx(200)
    assert items(c)[0]["use_count"] == 2
    assert food(c)["energy"]["intake_kcal"] == pytest.approx(500)


def test_items_sorted_by_use_count(world: World) -> None:
    c = world.alice()
    x = post_item(c, "鸡蛋", 70)
    y = post_item(c, "米饭", 200)
    z = post_item(c, "苹果", 90)
    for item in (z, y, z, z, y):
        post_log(c, food_item_id=item["id"])
    exp = [z["id"], y["id"], x["id"]]
    assert [i["id"] for i in items(c)] == exp
    assert [i["use_count"] for i in items(c)] == [3, 2, 0]
    assert [i["id"] for i in food(c)["items"]] == exp


def test_save_as_item(world: World) -> None:
    c = world.alice()
    post_log(c, name="拿铁", kcal=180, save_as_item=True)
    saved = [i for i in items(c) if i["name"] == "拿铁"]
    assert len(saved) == 1
    assert saved[0]["kcal_per_serving"] == pytest.approx(180)
    assert saved[0]["use_count"] == 1  # 决议 10
    post_log(c, name="可乐", kcal=140)
    assert [i["name"] for i in items(c)] == ["拿铁"]


def test_item_change_does_not_affect_logs(world: World) -> None:
    """验收：修改（这里是删除、以及直接改库）常用食物不影响已有的 food_log。"""
    c = world.alice()
    item = post_item(c, "米饭", 200)
    log = post_log(c, food_item_id=item["id"], servings=2)
    with world.store.db:
        world.store.db.execute(
            "UPDATE food_item SET kcal_per_serving = 999 WHERE id = ?", (item["id"],)
        )
    assert food(c)["logs"][0]["kcal"] == pytest.approx(400)
    assert c.delete(f"/api/food/items/{item['id']}").status_code in DELETED
    assert items(c) == []
    logs = food(c)["logs"]
    assert [(x["id"], x["name"]) for x in logs] == [(log["id"], "米饭")]
    assert logs[0]["kcal"] == pytest.approx(400)
    assert food(c)["energy"]["intake_kcal"] == pytest.approx(400)


def test_log_from_unknown_item_404(world: World) -> None:
    r = world.alice().post(
        "/api/food/log", json={"day": D.isoformat(), "meal": "lunch", "food_item_id": 99999}
    )
    assert r.status_code == 404


def test_unknown_ids_404(world: World) -> None:
    c = world.alice()
    assert c.patch("/api/food/log/99999", json={"kcal": 1}).status_code == 404
    assert c.delete("/api/food/log/99999").status_code == 404
    assert c.delete("/api/food/items/99999").status_code == 404


# ================================================================ "这天没记全"


def test_incomplete_toggle(world: World) -> None:
    """用昨天（Y）测试：今天按决议 5 总是不完整。
    deficit-unify 重写：deficit_kcal = 统一缺口 C − 摄入 = 2500 − 800（原 摄入 − 消耗）；
    不完整时仍给出数值（原决议 7：null）。"""
    c = world.alice()
    post_log(c, day=Y.isoformat(), name="x", kcal=800)
    e = energy_json(world, c, Y)
    assert e["complete"] is True
    assert e["deficit_kcal"] == pytest.approx(2500 - 800)
    assert c.put(f"/api/food/day/{Y.isoformat()}", json={"incomplete": True}).status_code == 200
    body = food(c, Y)
    assert body["incomplete"] is True
    assert body["energy"]["complete"] is False
    assert body["energy"]["intake_kcal"] == pytest.approx(800)
    assert body["energy"]["deficit_kcal"] == pytest.approx(2500 - 800)
    e = energy_json(world, c, Y)
    assert e["complete"] is False
    assert e["deficit_kcal"] == pytest.approx(2500 - 800)
    assert c.put(f"/api/food/day/{Y.isoformat()}", json={"incomplete": False}).status_code == 200
    assert food(c, Y)["incomplete"] is False
    assert energy_json(world, c, Y)["complete"] is True


@pytest.mark.parametrize("body", [{}, {"incomplete": "yes"}, {"incomplete": None}])
def test_incomplete_invalid_body_422(world: World, body: dict[str, Any]) -> None:
    assert world.alice().put(f"/api/food/day/{D.isoformat()}", json=body).status_code == 422


# ================================================================ 热量环状态


def test_status_boundary(world: World) -> None:
    """验收：摄入 ≤ 建议时为 under（绿色），> 建议时为 over（红色）。"""
    c = world.alice()
    suggested = energy_json(world, c)["suggested_kcal"]
    log = post_log(c, name="x", kcal=suggested)
    e = energy_json(world, c)
    assert e["status"] == "under"
    assert e["ratio"] == pytest.approx(1.0, abs=1e-3)
    assert e["remaining_kcal"] == pytest.approx(0)
    c.patch(f"/api/food/log/{log['id']}", json={"kcal": suggested + 1})
    e = energy_json(world, c)
    assert e["status"] == "over"
    assert e["ratio"] > 1.0
    assert food(c)["energy"]["status"] == "over"


def test_floor_applied_in_today(world: World) -> None:
    """A（MALE）消耗 1800：1800 − 550 < 1500 → 建议 1500、floor_applied。"""
    set_burn(world.store, world.a.id, days_back(130), 1800)
    e = energy_json(world, world.alice())
    assert e["suggested_kcal"] == 1500
    assert e["floor_applied"] is True


# ================================================================ 目标


def test_goal_default_and_update(world: World) -> None:
    c = world.alice()
    r = c.get("/api/goal")
    assert r.status_code == 200, r.text
    assert r.json()["target_kg"] is None
    assert r.json()["weekly_rate_kg"] == pytest.approx(0.5)
    r = c.put("/api/goal", json={"target_kg": 65.0, "weekly_rate_kg": 0.25})
    assert r.status_code == 200, r.text
    goal = c.get("/api/goal").json()
    assert goal["target_kg"] == pytest.approx(65.0)
    assert goal["weekly_rate_kg"] == pytest.approx(0.25)
    # 额度随每周减重速度变化：round(P − 0.25 × 7700 / 7)（deficit-streak 重写，原 2225）
    assert abs(energy_json(world, c)["suggested_kcal"] - round(A_P - 275)) <= 1


# ================================================================ 体重


def test_weight_post_with_time(world: World) -> None:
    c = world.alice()
    r = c.post(
        "/api/weight",
        json={"weight_kg": 70.2, "body_fat_pct": 22.5, "time": "2026-11-19T23:30:00Z"},
    )
    assert r.status_code in OK, r.text
    pts = {p["day"]: p for p in trends(c, "weight", 7)["points"]}
    assert pts[D.isoformat()]["value"] == pytest.approx(70.2)  # 上海 11-20 07:30
    assert pts[(D - timedelta(days=1)).isoformat()]["value"] is None


def test_weight_post_default_time_is_now(world: World) -> None:
    c = world.alice()
    assert c.post("/api/weight", json={"weight_kg": 69.8}).status_code in OK
    pts = {p["day"]: p for p in trends(c, "weight", 7)["points"]}
    assert pts[D.isoformat()]["value"] == pytest.approx(69.8)


@pytest.mark.parametrize("body", [{}, {"weight_kg": "heavy"}, {"weight_kg": 70, "time": "x"}])
def test_weight_invalid_422(world: World, body: dict[str, Any]) -> None:
    assert world.alice().post("/api/weight", json=body).status_code == 422


def test_weight_manual_overrides_garmin_same_time(world: World) -> None:
    from nutritionworld import garmin_weigh_in

    c = world.alice()
    ts = morning_utc(D)
    garmin_weigh_in(world.store, world.a.id, ts, 71.5)
    c.post("/api/weight", json={"weight_kg": 70.5, "time": ts})
    pts = {p["day"]: p for p in trends(c, "weight", 7)["points"]}
    assert pts[D.isoformat()]["value"] == pytest.approx(70.5)


# ================================================================ trends：kcal


@pytest.mark.parametrize("days", [7, 30, 90])
@pytest.mark.parametrize("metric", ["kcal", "weight"])
def test_trends_kcal_weight_shape(world: World, metric: str, days: int) -> None:
    body = trends(world.alice(), metric, days)
    assert body["metric"] == metric
    assert body["days"] == days
    assert [p["day"] for p in body["points"]] == [d.isoformat() for d in window(D, days)]
    keys = {"day", "value", "intake", "burn", "complete"} if metric == "kcal" else {
        "day", "value", "trend"}  # fmt: skip
    assert all(set(p) >= keys for p in body["points"])
    summary_keys = (
        {"avg_intake", "avg_burn", "avg_deficit", "theoretical_kg", "missing_days"}
        if metric == "kcal"
        else {"current_trend", "change_kg", "weekly_rate_kg"}
    )
    assert set(body["summary"]) >= summary_keys


def test_trends_kcal_values_and_summary(world: World) -> None:
    """只有记录完整的天参与缺口和理论减重；没有记录、标记"没记全"的天算漏记。

    决议 4：avg_burn = 区间内所有有消耗数据的天（含不完整天）。
    决议 5：今天 complete = false，不计入 avg_intake / avg_deficit / theoretical_kg / missing_days。
    决议 11：漏记天有记录时 intake = 记录合计，没有任何记录时为 null。
    deficit-unify 重写：value = 统一缺口 = k × S' − 摄入（正数 = 缺口；这里 k = 1），
    avg_deficit、theoretical_kg = Σ缺口 ÷ 7700 同号（原 摄入 − 消耗）。
    """
    a = world.a.id
    ns = nutrition_store(world.store)
    # i → 消耗：完整天 2500，不完整天 2900 / 3100；今天的消耗取前 6 天的平均（含不含今天结果相同）
    burns = {6: 2500, 5: 2900, 4: 3100, 3: 2500, 2: 2500, 1: 2500}
    burns[0] = sum(burns.values()) // 6  # 2666
    # deficit-streak：kcal 趋势用 S' = 活动 + 基础代谢 × f。这里固定 Garmin bmr = 1900
    # （= b_ref，f = 1），
    # 用活动消耗凑出全天消耗，使 S' = burns[i]（不依赖"退回 Garmin 基础代谢时用哪一个值"）
    for i, kcal in burns.items():
        world.store.upsert(a, [StatsRow(D - timedelta(days=i), 55, 30, 90, 20, 8000, kcal,
                                        kcal - 1900, 1900)])  # fmt: skip
    intakes = {6: 2000.0, 5: 1800.0, 3: 2200.0, 2: 2600.0, 1: 2100.0, 0: 1500.0}  # i → 摄入
    for i, kcal in intakes.items():
        ns.add_log(a, D - timedelta(days=i), "lunch", "x", kcal)
    ns.set_incomplete(a, D - timedelta(days=5), True)  # D−5 没记全；D−4 没有记录
    body = trends(world.alice(), "kcal", 7)
    pts = {date.fromisoformat(p["day"]): p for p in body["points"]}
    complete = {1, 2, 3, 6}
    for i in range(7):
        p = pts[D - timedelta(days=i)]
        assert p["burn"] == pytest.approx(burns[i])
        assert p["complete"] is (i in complete), i
        if i in complete:
            assert p["intake"] == pytest.approx(intakes[i])
            assert p["value"] == pytest.approx(burns[i] - intakes[i])
        else:
            assert p["value"] is None
    assert pts[D]["intake"] == pytest.approx(1500)  # 今天有记录：显示合计
    assert pts[D - timedelta(days=5)]["intake"] == pytest.approx(1800)  # 没记全：显示记录合计
    assert pts[D - timedelta(days=4)]["intake"] is None  # 没有任何记录
    s = body["summary"]
    deficits = [burns[i] - intakes[i] for i in complete]
    assert s["missing_days"] == 2
    assert s["avg_intake"] == pytest.approx(sum(intakes[i] for i in complete) / 4, abs=0.051)
    assert s["avg_burn"] == pytest.approx(sum(burns.values()) / 7, abs=0.2)
    assert s["avg_deficit"] == pytest.approx(sum(deficits) / 4, abs=0.051)
    assert s["theoretical_kg"] == pytest.approx(sum(deficits) / KCAL_PER_KG, abs=0.006)


def test_trends_kcal_today_never_complete(world: World) -> None:
    """决议 5：今天即使有记录也是 complete = false，不计入汇总。"""
    a = world.a.id
    ns = nutrition_store(world.store)
    ns.add_log(a, D, "lunch", "x", 9999)
    ns.add_log(a, Y, "lunch", "y", 2000)
    body = trends(world.alice(), "kcal", 7)
    today = body["points"][-1]
    assert today["day"] == D.isoformat()
    assert today["complete"] is False
    assert today["value"] is None
    s = body["summary"]
    assert s["avg_intake"] == pytest.approx(2000, abs=0.051)
    # deficit-unify 重写：统一缺口 = 2500 − 2000（正数 = 缺口，原 −500）
    assert s["avg_deficit"] == pytest.approx(500, abs=0.051)
    assert s["theoretical_kg"] == pytest.approx(500 / KCAL_PER_KG, abs=0.006)
    assert s["missing_days"] == 5  # D−6 … D−2


def test_trends_kcal_no_logs(world: World) -> None:
    body = trends(world.alice(), "kcal", 30)
    s = body["summary"]
    assert s["missing_days"] == 29  # 今天不计入（决议 5）
    assert all(p["intake"] is None for p in body["points"])  # 决议 11
    assert s["avg_intake"] is None
    assert s["avg_deficit"] is None
    assert s["theoretical_kg"] in (None, 0, 0.0)


# ================================================================ trends：weight


def test_trends_weight_values_and_summary(world: World) -> None:
    """趋势值 = EMA（α = 0.25，包含区间之前的称重）；区间变化 = 最后趋势 − 第一个趋势；
    每周速度 = 区间变化 / 天数 × 7。

    weight-fix（docs/specs/weight-fix.md 第 2、4 节）改了定义：EMA 按间隔天数修正 α（ref_ema
    已更新）；change_kg = 窗口最后一天的趋势 − 窗口内第一次称重那天的趋势；
    weekly_rate_kg = 窗口内称重对日期的最小二乘斜率 × 7。"""
    a = world.a.id
    ns = nutrition_store(world.store)
    weights: dict[date, float] = {}
    for i in range(40, -1, -1):
        if i % 3 == 1:  # 不是每天都称
            continue
        kg = 80.0 - (40 - i) * 0.05 + (0.6 if i % 5 == 0 else 0.0)
        ns.add_weight(a, morning_utc(D - timedelta(days=i)), kg)
        weights[D - timedelta(days=i)] = kg
    all_days = days_back(41)
    exp_trend = dict(zip(all_days, ref_ema([weights.get(d) for d in all_days]), strict=True))
    body = trends(world.alice(), "weight", 30)
    for p in body["points"]:
        d = date.fromisoformat(p["day"])
        assert p["value"] == (pytest.approx(weights[d]) if d in weights else None)
        assert p["trend"] == pytest.approx(exp_trend[d], abs=0.006)
    w = window(D, 30)
    weighed = [d for d in w if d in weights]
    change = exp_trend[w[-1]] - exp_trend[weighed[0]]  # type: ignore[operator]
    xs = [(d - weighed[0]).days for d in weighed]
    ys = [weights[d] for d in weighed]
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True)) / sum(
        (x - mx) ** 2 for x in xs
    )
    s = body["summary"]
    assert s["current_trend"] == pytest.approx(exp_trend[D], abs=0.006)
    assert s["change_kg"] == pytest.approx(change, abs=0.011)
    assert s["weekly_rate_kg"] == pytest.approx(slope * 7, abs=0.011)


def test_trends_weight_no_data(world: World) -> None:
    body = trends(world.bob(), "weight", 7)
    assert all(p["value"] is None and p["trend"] is None for p in body["points"])
    assert body["summary"]["current_trend"] is None


# ================================================================ 未登录


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/food"),
        ("POST", "/api/food/log"),
        ("PATCH", "/api/food/log/1"),
        ("DELETE", "/api/food/log/1"),
        ("PUT", "/api/food/day/2026-11-20"),
        ("GET", "/api/food/items"),
        ("POST", "/api/food/items"),
        ("DELETE", "/api/food/items/1"),
        ("POST", "/api/weight"),
        ("GET", "/api/goal"),
        ("PUT", "/api/goal"),
    ],
)
def test_unauthenticated_401(world: World, method: str, path: str) -> None:
    r = world.client().request(method, path, json={})
    assert r.status_code == 401


# ================================================================ 隔离


def test_isolation_food(world: World) -> None:
    """验收：用户 A 不能读写用户 B 的饮食、常用食物、体重和目标；改别人的 ID 返回 404。"""
    alice, bob = world.alice(), world.bob()
    log = post_log(alice, name="A 的午饭", kcal=600)
    item = post_item(alice, "A 的常用", 300)

    # bob 看不到
    for params in ({}, {"account_id": world.a.id}, {"user_id": 1}):
        body = bob.get("/api/food", params=params).json()
        assert body["logs"] == []
        assert body["items"] == []
        assert body["energy"]["intake_kcal"] == 0
    assert items(bob) == []
    assert energy_json(world, bob)["intake_kcal"] == 0

    # bob 改不了
    assert bob.patch(f"/api/food/log/{log['id']}", json={"kcal": 1}).status_code == 404
    assert bob.delete(f"/api/food/log/{log['id']}").status_code == 404
    assert bob.delete(f"/api/food/items/{item['id']}").status_code == 404
    r = bob.post(
        "/api/food/log", json={"day": D.isoformat(), "meal": "lunch", "food_item_id": item["id"]}
    )
    assert r.status_code == 404

    # alice 的数据原样
    body = food(alice)
    assert [(x["id"], x["kcal"]) for x in body["logs"]] == [(log["id"], pytest.approx(600))]
    assert [(i["id"], i["use_count"]) for i in body["items"]] == [(item["id"], 0)]

    # bob 自己的记录 alice 也看不到、改不了
    blog = post_log(bob, name="B 的饭", kcal=111)
    assert [x["id"] for x in food(alice)["logs"]] == [log["id"]]
    assert alice.delete(f"/api/food/log/{blog['id']}").status_code == 404
    assert [x["id"] for x in food(bob)["logs"]] == [blog["id"]]


def test_isolation_incomplete_flag(world: World) -> None:
    alice, bob = world.alice(), world.bob()
    post_log(alice, day=Y.isoformat(), name="x", kcal=500)
    post_log(bob, day=Y.isoformat(), name="y", kcal=500)
    bob.put(f"/api/food/day/{Y.isoformat()}", json={"incomplete": True})
    assert food(alice, Y)["incomplete"] is False
    assert food(bob, Y)["incomplete"] is True
    assert energy_json(world, alice, Y)["complete"] is True
    assert energy_json(world, bob, Y)["complete"] is False


def test_isolation_weight_and_goal(world: World) -> None:
    alice, bob = world.alice(), world.bob()
    assert bob.post("/api/weight", json={"weight_kg": 55.5}).status_code in OK
    assert all(p["value"] is None for p in trends(alice, "weight", 7)["points"])
    assert trends(bob, "weight", 7)["points"][-1]["value"] == pytest.approx(55.5)

    alice.put("/api/goal", json={"target_kg": 65.0, "weekly_rate_kg": 1.0})
    bob_goal = bob.get("/api/goal").json()
    assert bob_goal["target_kg"] is None
    assert bob_goal["weekly_rate_kg"] == pytest.approx(0.5)
    bob.put("/api/goal", json={"target_kg": 50.0, "weekly_rate_kg": 0.25})
    goal = alice.get("/api/goal").json()
    assert goal["target_kg"] == pytest.approx(65.0)
    assert goal["weekly_rate_kg"] == pytest.approx(1.0)


def test_isolation_trends_kcal(world: World) -> None:
    alice, bob = world.alice(), world.bob()
    post_log(alice, name="x", kcal=1234)
    pts = trends(bob, "kcal", 7)["points"]
    assert all(p["value"] is None for p in pts)
    assert trends(bob, "kcal", 7)["summary"]["missing_days"] == 6  # 今天不计入（决议 5）
    assert trends(alice, "kcal", 7)["points"][-1]["intake"] == pytest.approx(1234)


# ================================================================ 规格缺口决议


def test_patch_servings_scales_kcal(world: World) -> None:
    """决议 6：只改 servings 时 kcal = 原 kcal ÷ 原份数 × 新份数；同时传 kcal 则用传入值。"""
    c = world.alice()
    item = post_item(c, "米饭", 200)
    log = post_log(c, food_item_id=item["id"], servings=1.5)  # 300
    r = c.patch(f"/api/food/log/{log['id']}", json={"servings": 0.5})
    assert r.status_code == 200, r.text
    assert r.json()["servings"] == pytest.approx(0.5)
    assert r.json()["kcal"] == pytest.approx(100)
    manual = post_log(c, meal="dinner", name="汤", kcal=150, servings=2)
    r = c.patch(f"/api/food/log/{manual['id']}", json={"servings": 3})
    assert r.json()["kcal"] == pytest.approx(225)
    r = c.patch(f"/api/food/log/{manual['id']}", json={"servings": 1, "kcal": 90})
    assert r.json()["kcal"] == pytest.approx(90)
    assert r.json()["servings"] == pytest.approx(1)
    assert food(c)["energy"]["intake_kcal"] == pytest.approx(190)


def test_energy_meals_structure(world: World) -> None:
    """决议 8：meals = {breakfast|lunch|dinner|snack: {kcal, count}}，四个键都在。"""
    c = world.alice()
    empty = energy_json(world, c)["meals"]
    assert empty == {m: {"kcal": 0, "count": 0} for m in ("breakfast", "lunch", "dinner", "snack")}
    post_log(c, meal="breakfast", name="a", kcal=300)
    post_log(c, meal="breakfast", name="b", kcal=150)
    post_log(c, meal="snack", name="c", kcal=80)
    for meals in (energy_json(world, c)["meals"], food(c)["energy"]["meals"]):
        assert set(meals) == {"breakfast", "lunch", "dinner", "snack"}
        assert meals["breakfast"]["kcal"] == pytest.approx(450)
        assert meals["breakfast"]["count"] == 2
        assert meals["snack"]["kcal"] == pytest.approx(80)
        assert meals["snack"]["count"] == 1
        assert meals["lunch"] == {"kcal": 0, "count": 0}
        assert meals["dinner"] == {"kcal": 0, "count": 0}


def test_deficit_fields_equal_when_no_logs(world: World) -> None:
    """没有记录（不完整）的天：complete = false。
    deficit-unify 重写：deficit_kcal 与 deficit_today 是同一个统一缺口（原决议 7：
    deficit_kcal 为 null）。"""
    e = energy_json(world, world.alice(), Y)
    assert e["complete"] is False
    assert e["deficit_kcal"] == e["deficit_today"]


@pytest.mark.parametrize(
    "body",
    [
        {"name": "x", "kcal": -1},
        {"name": "x", "kcal": 10001},
        {"name": "x", "kcal": 100, "servings": 0.05},
        {"name": "x", "kcal": 100, "servings": 10.01},
    ],
)
def test_log_value_ranges_422(world: World, body: dict[str, Any]) -> None:
    """决议 9：kcal 0–10000；servings 0.1–10。"""
    body = {"day": D.isoformat(), "meal": "lunch", **body}
    assert world.alice().post("/api/food/log", json=body).status_code == 422


@pytest.mark.parametrize("kcal", [0, 10000])
def test_log_kcal_bounds_accepted(world: World, kcal: int) -> None:
    assert post_log(world.alice(), name="x", kcal=kcal)["kcal"] == pytest.approx(kcal)


@pytest.mark.parametrize(
    "patch", [{"kcal": -1}, {"kcal": 10001}, {"day": "2026-11-19"}, {"day": "2026-11-18"}]
)
def test_patch_value_ranges_and_day_422(world: World, patch: dict[str, Any]) -> None:
    """决议 9：PATCH 不能修改 day；kcal 范围同上。"""
    c = world.alice()
    log = post_log(c, name="x", kcal=100)
    assert c.patch(f"/api/food/log/{log['id']}", json=patch).status_code == 422
    logs = food(c)["logs"]
    assert [(x["day"], x["kcal"]) for x in logs] == [(D.isoformat(), pytest.approx(100))]


def test_patch_delete_old_log_422(world: World) -> None:
    """决议 9：修改、删除只允许 7 天内（含今天）的记录，超出返回 422。"""
    a = world.a.id
    ns = nutrition_store(world.store)
    old_day = D - timedelta(days=7)
    old = ns.add_log(a, old_day, "lunch", "旧", 500)
    edge = ns.add_log(a, D - timedelta(days=6), "lunch", "边界", 400)
    c = world.alice()
    assert c.patch(f"/api/food/log/{old}", json={"kcal": 1}).status_code == 422
    assert c.delete(f"/api/food/log/{old}").status_code == 422
    rows = ns.logs(a, old_day)
    assert len(rows) == 1
    assert (rows[0]["kcal"] if isinstance(rows[0], dict) else rows[0].kcal) == pytest.approx(500)
    assert c.patch(f"/api/food/log/{edge}", json={"kcal": 1}).status_code == 200
    assert c.delete(f"/api/food/log/{edge}").status_code in DELETED


@pytest.mark.parametrize(
    "body",
    [
        {"weight_kg": 19.9},
        {"weight_kg": 300.1},
        {"weight_kg": 70, "body_fat_pct": 0.5},
        {"weight_kg": 70, "body_fat_pct": 70.5},
    ],
)
def test_weight_value_ranges_422(world: World, body: dict[str, Any]) -> None:
    """决议 9：weight_kg 20–300；body_fat_pct 1–70。"""
    c = world.alice()
    assert c.post("/api/weight", json=body).status_code == 422
    assert all(p["value"] is None for p in trends(c, "weight", 7)["points"])


@pytest.mark.parametrize(
    "body", [{"weight_kg": 20}, {"weight_kg": 300}, {"weight_kg": 70, "body_fat_pct": 1},
             {"weight_kg": 70, "body_fat_pct": 70}]
)  # fmt: skip
def test_weight_bounds_accepted(world: World, body: dict[str, Any]) -> None:
    assert world.alice().post("/api/weight", json=body).status_code in OK


@pytest.mark.parametrize(
    "body",
    [
        {"target_kg": 19, "weekly_rate_kg": 0.5},
        {"target_kg": 301, "weekly_rate_kg": 0.5},
        {"target_kg": 65, "weekly_rate_kg": -0.1},
        {"target_kg": 65, "weekly_rate_kg": 1.01},
    ],
)
def test_goal_value_ranges_422(world: World, body: dict[str, Any]) -> None:
    """决议 9：target_kg 20–300 或 null；weekly_rate_kg 0–1.0。"""
    c = world.alice()
    assert c.put("/api/goal", json=body).status_code == 422
    goal = c.get("/api/goal").json()
    assert goal["target_kg"] is None
    assert goal["weekly_rate_kg"] == pytest.approx(0.5)


@pytest.mark.parametrize(
    "body",
    [
        {"target_kg": None, "weekly_rate_kg": 0},
        {"target_kg": 20, "weekly_rate_kg": 1.0},
        {"target_kg": 300, "weekly_rate_kg": 0.25},
    ],
)
def test_goal_bounds_accepted(world: World, body: dict[str, Any]) -> None:
    c = world.alice()
    assert c.put("/api/goal", json=body).status_code == 200
    goal = c.get("/api/goal").json()
    assert goal["target_kg"] == (
        None if body["target_kg"] is None else pytest.approx(body["target_kg"])
    )
    assert goal["weekly_rate_kg"] == pytest.approx(body["weekly_rate_kg"])
