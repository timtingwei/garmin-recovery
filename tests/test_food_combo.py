"""常用组合的验收测试（docs/specs/food-photo.md「PR A」A2、A3 和「PR A 验收标准」）。

数据集见 tests/webworld.py（alice → A "me" 上海，bob → B "family" 伦敦，D = 2026-11-20）。

接口约定（规格 A3；规格没写清楚的部分为测试暂用假设，见 PR 描述的"规格缺口"）：
- NutritionStore：combos(account_id)、add_combo(account_id, name, items) -> int、
  delete_combo(account_id, combo_id)、log_combo(account_id, combo_id, day, meal) -> list[int]；
  不属于该账号的 ID 抛 KeyError（与 nutritionworld 的约定一致）；存储层不检查"7 天内"
- 组合对象：{id, name, items: [{name, kcal}], kcal（各项合计）, use_count}
- 假设：POST /api/food/combos 返回 201 + 组合对象；名字按去首尾空格后保存；
  记录出来的 food_log 顺序与 items 顺序一致，servings = 1、food_item_id = null
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import pytest
from nutritionworld import ds, g, nutrition_store
from webworld import D, World, make_world

Y = D - timedelta(days=1)
OK = (200, 201)
DELETED = (200, 204)

BREAKFAST = [
    {"name": "燕麦", "kcal": 350},
    {"name": "鸡蛋", "kcal": 140},
    {"name": "牛奶", "kcal": 465},
]


@pytest.fixture
def world() -> World:
    return make_world()


@pytest.fixture
def ns(world: World) -> Any:
    return nutrition_store(world.store)


# ---------------------------------------------------------------- 辅助


def combos(c: Any) -> list[dict[str, Any]]:
    r = c.get("/api/food/combos")
    assert r.status_code == 200, r.text
    body = r.json()
    assert isinstance(body, list), body
    return list(body)


def post_combo(c: Any, name: str = "早餐 A", items: list[dict[str, Any]] | None = None) -> Any:
    return c.post("/api/food/combos", json={"name": name, "items": items or BREAKFAST})


def new_combo(c: Any, name: str = "早餐 A", items: list[dict[str, Any]] | None = None) -> int:
    r = post_combo(c, name, items)
    assert r.status_code == 201, r.text
    cid = r.json()["id"]
    assert isinstance(cid, int)
    return cid


def log_combo(c: Any, cid: int, day: date = D, meal: str = "breakfast") -> Any:
    return c.post(f"/api/food/combos/{cid}/log", json={"day": day.isoformat(), "meal": meal})


def food(c: Any, day: date = D) -> dict[str, Any]:
    r = c.get("/api/food", params={"date": day.isoformat()})
    assert r.status_code == 200, r.text
    return dict(r.json())


def item_pairs(items: list[Any]) -> list[tuple[str, float]]:
    return [(g(i, "name"), float(g(i, "kcal"))) for i in items]


# ================================================================ NutritionStore


def test_store_add_and_list_combo(world: World, ns: Any) -> None:
    a = world.a.id
    assert ns.combos(a) == []
    cid = ns.add_combo(a, "早餐 A", BREAKFAST)
    assert isinstance(cid, int)
    rows = ns.combos(a)
    assert len(rows) == 1
    r = rows[0]
    assert g(r, "id") == cid
    assert g(r, "name") == "早餐 A"
    assert item_pairs(g(r, "items")) == [("燕麦", 350), ("鸡蛋", 140), ("牛奶", 465)]
    assert g(r, "use_count") == 0


def test_store_log_combo_one_log_per_item(world: World, ns: Any) -> None:
    a = world.a.id
    cid = ns.add_combo(a, "早餐 A", BREAKFAST)
    ids = ns.log_combo(a, cid, D, "breakfast")
    assert isinstance(ids, list)
    assert len(ids) == 3
    assert all(isinstance(i, int) for i in ids)
    rows = ns.logs(a, D)
    assert sorted(g(r, "id") for r in rows) == sorted(ids)
    by_id = {g(r, "id"): r for r in rows}
    got = [(g(by_id[i], "name"), float(g(by_id[i], "kcal"))) for i in ids]
    assert got == [("燕麦", 350), ("鸡蛋", 140), ("牛奶", 465)]
    for r in rows:
        assert g(r, "meal") == "breakfast"
        assert ds(g(r, "day")) == D.isoformat()
        assert g(r, "servings") == pytest.approx(1.0)
    assert g(ns.combos(a)[0], "use_count") == 1
    # 再记一次（另一天、另一餐）：再多 3 条，use_count = 2
    ids2 = ns.log_combo(a, cid, Y, "lunch")
    assert len(ids2) == 3
    assert set(ids2).isdisjoint(ids)
    assert {g(r, "meal") for r in ns.logs(a, Y)} == {"lunch"}
    assert len(ns.logs(a, D)) == 3
    assert g(ns.combos(a)[0], "use_count") == 2


def test_store_logged_entries_editable_and_deletable(world: World, ns: Any) -> None:
    a = world.a.id
    cid = ns.add_combo(a, "早餐 A", BREAKFAST)
    ids = ns.log_combo(a, cid, D, "breakfast")
    ns.update_log(a, ids[0], kcal=200)
    ns.delete_log(a, ids[1])
    rows = {g(r, "id"): r for r in ns.logs(a, D)}
    assert set(rows) == {ids[0], ids[2]}
    assert g(rows[ids[0]], "kcal") == pytest.approx(200)
    # 改记录不影响组合
    assert item_pairs(g(ns.combos(a)[0], "items"))[0] == ("燕麦", 350)


def test_store_combos_sorted_by_use_count(world: World, ns: Any) -> None:
    a = world.a.id
    x = ns.add_combo(a, "X", [{"name": "x", "kcal": 1}])
    y = ns.add_combo(a, "Y", [{"name": "y", "kcal": 1}])
    z = ns.add_combo(a, "Z", [{"name": "z", "kcal": 1}])
    for cid, n in ((x, 1), (y, 3), (z, 2)):
        for _ in range(n):
            ns.log_combo(a, cid, D, "snack")
    rows = ns.combos(a)
    assert [g(r, "id") for r in rows] == [y, z, x]
    assert [g(r, "use_count") for r in rows] == [3, 2, 1]


def test_store_delete_combo_keeps_logs(world: World, ns: Any) -> None:
    a = world.a.id
    cid = ns.add_combo(a, "早餐 A", BREAKFAST)
    keep = ns.add_combo(a, "午餐 A", [{"name": "面", "kcal": 600}])
    ids = ns.log_combo(a, cid, D, "breakfast")
    ns.delete_combo(a, cid)
    assert [g(r, "id") for r in ns.combos(a)] == [keep]
    assert sorted(g(r, "id") for r in ns.logs(a, D)) == sorted(ids)
    with pytest.raises(KeyError):
        ns.log_combo(a, cid, D, "breakfast")
    with pytest.raises(KeyError):
        ns.delete_combo(a, cid)


def test_store_unknown_combo_keyerror(world: World, ns: Any) -> None:
    with pytest.raises(KeyError):
        ns.delete_combo(world.a.id, 99999)
    with pytest.raises(KeyError):
        ns.log_combo(world.a.id, 99999, D, "lunch")
    assert ns.logs(world.a.id, D) == []


def test_store_combo_isolation(world: World, ns: Any) -> None:
    a, b = world.a.id, world.b.id
    cid = ns.add_combo(a, "A 的组合", BREAKFAST)
    assert ns.combos(b) == []
    with pytest.raises(KeyError):
        ns.log_combo(b, cid, D, "lunch")
    with pytest.raises(KeyError):
        ns.delete_combo(b, cid)
    assert ns.logs(b, D) == []
    assert ns.logs(a, D) == []
    rows = ns.combos(a)
    assert [(g(r, "id"), g(r, "use_count")) for r in rows] == [(cid, 0)]


# ================================================================ API：新增、列出、记录、删除


def test_api_create_and_list(world: World) -> None:
    c = world.alice()
    assert combos(c) == []
    r = post_combo(c)
    assert r.status_code == 201, r.text
    created = r.json()
    cid = created["id"]
    lst = combos(c)
    assert len(lst) == 1
    x = lst[0]
    assert set(x) >= {"id", "name", "items", "kcal", "use_count"}
    assert x["id"] == cid
    assert x["name"] == "早餐 A"
    assert item_pairs(x["items"]) == [("燕麦", 350), ("鸡蛋", 140), ("牛奶", 465)]
    assert x["kcal"] == pytest.approx(955)
    assert x["use_count"] == 0


def test_api_kcal_is_sum_of_items(world: World) -> None:
    c = world.alice()
    new_combo(c, "零", [{"name": "水", "kcal": 0}])
    new_combo(c, "小数", [{"name": "a", "kcal": 12.5}, {"name": "b", "kcal": 7.5}])
    got = {x["name"]: x["kcal"] for x in combos(c)}
    assert got["零"] == pytest.approx(0)
    assert got["小数"] == pytest.approx(20)


def test_api_name_trimmed(world: World) -> None:
    c = world.alice()
    new_combo(c, "  早餐 B  ")
    assert combos(c)[0]["name"] == "早餐 B"


def test_api_log_combo(world: World) -> None:
    """验收：记录后每样食物各一条 food_log，记到指定餐别；返回 201 {log_ids}。"""
    c = world.alice()
    cid = new_combo(c)
    r = log_combo(c, cid, D, "breakfast")
    assert r.status_code == 201, r.text
    log_ids = r.json()["log_ids"]
    assert isinstance(log_ids, list) and len(log_ids) == 3
    body = food(c)
    logs = {x["id"]: x for x in body["logs"]}
    assert set(logs) == set(log_ids)
    assert [(logs[i]["name"], logs[i]["kcal"]) for i in log_ids] == [
        ("燕麦", pytest.approx(350)),
        ("鸡蛋", pytest.approx(140)),
        ("牛奶", pytest.approx(465)),
    ]
    assert {x["meal"] for x in logs.values()} == {"breakfast"}
    assert {x["day"] for x in logs.values()} == {D.isoformat()}
    assert body["energy"]["intake_kcal"] == pytest.approx(955)
    assert combos(c)[0]["use_count"] == 1


def test_api_log_combo_to_other_meal_and_day(world: World) -> None:
    c = world.alice()
    cid = new_combo(c)
    assert log_combo(c, cid, Y, "dinner").status_code == 201
    assert food(c)["logs"] == []
    assert {x["meal"] for x in food(c, Y)["logs"]} == {"dinner"}
    assert len(food(c, Y)["logs"]) == 3


def test_api_logged_entries_editable_and_deletable(world: World) -> None:
    """验收：记录出来的条目可以用现有接口单独修改、删除。"""
    c = world.alice()
    cid = new_combo(c)
    ids = log_combo(c, cid).json()["log_ids"]
    r = c.patch(f"/api/food/log/{ids[0]}", json={"kcal": 200, "meal": "snack"})
    assert r.status_code == 200, r.text
    assert c.patch(f"/api/food/log/{ids[1]}", json={"servings": 2}).status_code == 200
    assert c.delete(f"/api/food/log/{ids[2]}").status_code in DELETED
    logs = {x["id"]: x for x in food(c)["logs"]}
    assert set(logs) == {ids[0], ids[1]}
    assert logs[ids[0]]["kcal"] == pytest.approx(200)
    assert logs[ids[0]]["meal"] == "snack"
    assert logs[ids[1]]["kcal"] == pytest.approx(280)
    assert food(c)["energy"]["intake_kcal"] == pytest.approx(480)
    # 组合本身不变
    x = combos(c)[0]
    assert x["kcal"] == pytest.approx(955)
    assert item_pairs(x["items"]) == [("燕麦", 350), ("鸡蛋", 140), ("牛奶", 465)]


def test_api_delete_combo_keeps_logs(world: World) -> None:
    c = world.alice()
    cid = new_combo(c)
    keep = new_combo(c, "午餐 A", [{"name": "面", "kcal": 600}])
    ids = log_combo(c, cid).json()["log_ids"]
    assert c.delete(f"/api/food/combos/{cid}").status_code == 204
    assert [x["id"] for x in combos(c)] == [keep]
    assert sorted(x["id"] for x in food(c)["logs"]) == sorted(ids)
    assert food(c)["energy"]["intake_kcal"] == pytest.approx(955)
    # 删掉之后再记录、再删除都是 404
    assert log_combo(c, cid).status_code == 404
    assert c.delete(f"/api/food/combos/{cid}").status_code == 404


def test_api_use_count_affects_order(world: World) -> None:
    c = world.alice()
    x = new_combo(c, "X", [{"name": "x", "kcal": 100}])
    y = new_combo(c, "Y", [{"name": "y", "kcal": 100}])
    z = new_combo(c, "Z", [{"name": "z", "kcal": 100}])
    assert {i["use_count"] for i in combos(c)} == {0}
    for cid, n in ((z, 1), (y, 2)):
        for _ in range(n):
            assert log_combo(c, cid, meal="snack").status_code == 201
    lst = combos(c)
    assert [i["id"] for i in lst] == [y, z, x]
    assert [i["use_count"] for i in lst] == [2, 1, 0]
    # 再记 x 两次：x 与 y 同为 2、z 为 1 → z 在最后
    for _ in range(2):
        log_combo(c, x, meal="snack")
    assert [i["id"] for i in combos(c)][-1] == z


def test_api_food_includes_combos(world: World) -> None:
    c = world.alice()
    body = food(c)
    assert body["combos"] == []
    a1 = new_combo(c, "A1", [{"name": "x", "kcal": 100}])
    a2 = new_combo(c, "A2", [{"name": "y", "kcal": 50}, {"name": "z", "kcal": 25}])
    log_combo(c, a2)
    for day in (D, Y):  # 组合不随日期变化
        got = food(c, day)["combos"]
        assert [x["id"] for x in got] == [a2, a1]
        assert got == combos(c)
        assert set(got[0]) >= {"id", "name", "items", "kcal", "use_count"}
        assert got[0]["kcal"] == pytest.approx(75)
        assert got[0]["use_count"] == 1


# ================================================================ 校验


@pytest.mark.parametrize(
    "name", ["", "   ", "一" * 21, " " + "一" * 21 + " ", None, 123]
)  # fmt: skip
def test_api_name_invalid_422(world: World, name: Any) -> None:
    c = world.alice()
    r = c.post("/api/food/combos", json={"name": name, "items": BREAKFAST})
    assert r.status_code == 422
    assert combos(c) == []


@pytest.mark.parametrize("name", ["A", "一" * 20, "  " + "一" * 20 + "  "])
def test_api_name_bounds_accepted(world: World, name: str) -> None:
    c = world.alice()
    assert post_combo(c, name).status_code == 201
    assert combos(c)[0]["name"] == name.strip()


def _items(n: int) -> list[dict[str, Any]]:
    return [{"name": f"食物{k}", "kcal": 10} for k in range(n)]


@pytest.mark.parametrize(
    "items",
    [
        [],
        _items(21),
        [{"name": "", "kcal": 100}],
        [{"name": "x" * 81, "kcal": 100}],
        [{"name": "x", "kcal": -1}],
        [{"name": "x", "kcal": 5001}],
        [{"name": "x", "kcal": 5000.5}],
        [{"name": "x"}],
        [{"kcal": 100}],
        [{"name": "x", "kcal": "多"}],
        [{"name": "ok", "kcal": 100}, {"name": "x", "kcal": 9999}],
    ],
)
def test_api_items_invalid_422(world: World, items: list[dict[str, Any]]) -> None:
    c = world.alice()
    r = c.post("/api/food/combos", json={"name": "组合", "items": items})
    assert r.status_code == 422
    assert combos(c) == []


@pytest.mark.parametrize(
    "items",
    [
        _items(1),
        _items(20),
        [{"name": "x" * 80, "kcal": 0}],
        [{"name": "一", "kcal": 5000}],
    ],
)
def test_api_items_bounds_accepted(world: World, items: list[dict[str, Any]]) -> None:
    c = world.alice()
    r = c.post("/api/food/combos", json={"name": "组合", "items": items})
    assert r.status_code == 201, r.text
    got = combos(c)[0]
    assert len(got["items"]) == len(items)
    assert got["kcal"] == pytest.approx(sum(i["kcal"] for i in items))


@pytest.mark.parametrize("body", [{}, {"name": "组合"}, {"items": BREAKFAST}])
def test_api_missing_fields_422(world: World, body: dict[str, Any]) -> None:
    c = world.alice()
    assert c.post("/api/food/combos", json=body).status_code == 422
    assert combos(c) == []


def test_api_limit_30_combos(world: World) -> None:
    c = world.alice()
    ids = [new_combo(c, f"组合{k}", [{"name": "x", "kcal": k}]) for k in range(30)]
    r = post_combo(c, "第 31 个")
    assert r.status_code == 409
    assert "too_many_combos" in r.text
    assert len(combos(c)) == 30
    # 删一个后可以再加
    assert c.delete(f"/api/food/combos/{ids[0]}").status_code == 204
    assert post_combo(c, "第 31 个").status_code == 201
    assert len(combos(c)) == 30


def test_api_limit_is_per_account(world: World) -> None:
    alice, bob = world.alice(), world.bob()
    for k in range(30):
        new_combo(alice, f"组合{k}")
    assert post_combo(bob, "B 的组合").status_code == 201


# ---------------------------------------------------------------- 记录：7 天、餐别


@pytest.mark.parametrize("back", [0, 1, 6])
def test_api_log_within_7_days(world: World, back: int) -> None:
    c = world.alice()
    cid = new_combo(c)
    day = D - timedelta(days=back)
    assert log_combo(c, cid, day).status_code == 201
    assert len(food(c, day)["logs"]) == 3


@pytest.mark.parametrize(
    "day", [D - timedelta(days=7), D - timedelta(days=30), D + timedelta(days=1)]
)
def test_api_log_outside_7_days_422(world: World, day: date) -> None:
    """与 /api/food/log 一致：只能记录过去 7 天内（含今天）；不写记录、use_count 不变。"""
    c = world.alice()
    cid = new_combo(c)
    assert log_combo(c, cid, day).status_code == 422
    assert nutrition_store(world.store).logs(world.a.id, day) == []
    assert combos(c)[0]["use_count"] == 0


def test_api_log_range_uses_account_timezone(world: World) -> None:
    """时钟 UTC 11-20 17:00：上海已是 11-21（可记 11-15 … 11-21），伦敦仍是 11-20。"""
    world.clock.t = world.clock.t.replace(hour=17)
    a, b = world.alice(), world.bob()
    ca, cb = new_combo(a), new_combo(b)
    assert log_combo(a, ca, date(2026, 11, 21)).status_code == 201
    assert log_combo(b, cb, date(2026, 11, 21)).status_code == 422
    assert log_combo(a, ca, date(2026, 11, 14)).status_code == 422
    assert log_combo(b, cb, date(2026, 11, 14)).status_code == 201


@pytest.mark.parametrize(
    "body",
    [
        {"day": D.isoformat(), "meal": "brunch"},
        {"day": "not-a-date", "meal": "lunch"},
        {"day": D.isoformat()},
        {"meal": "lunch"},
        {},
    ],
)
def test_api_log_invalid_body_422(world: World, body: dict[str, Any]) -> None:
    c = world.alice()
    cid = new_combo(c)
    assert c.post(f"/api/food/combos/{cid}/log", json=body).status_code == 422
    assert food(c)["logs"] == []
    assert combos(c)[0]["use_count"] == 0


def test_api_unknown_combo_404(world: World) -> None:
    c = world.alice()
    assert log_combo(c, 99999).status_code == 404
    assert c.delete("/api/food/combos/99999").status_code == 404


# ================================================================ 多账号隔离、未登录


def test_api_combo_isolation(world: World) -> None:
    """验收：看不到、记不了、删不了别人的组合（一律 404）。"""
    alice, bob = world.alice(), world.bob()
    cid = new_combo(alice, "A 的早餐")

    assert combos(bob) == []
    for params in ({}, {"account_id": world.a.id}):
        assert bob.get("/api/food", params=params).json()["combos"] == []
    assert log_combo(bob, cid).status_code == 404
    assert bob.delete(f"/api/food/combos/{cid}").status_code == 404
    assert food(bob)["logs"] == []
    assert food(alice)["logs"] == []

    lst = combos(alice)
    assert [(x["id"], x["use_count"]) for x in lst] == [(cid, 0)]

    # 反方向
    bid = new_combo(bob, "B 的早餐")
    assert [x["id"] for x in combos(alice)] == [cid]
    assert log_combo(alice, bid).status_code == 404
    assert alice.delete(f"/api/food/combos/{bid}").status_code == 404
    assert [x["id"] for x in combos(bob)] == [bid]


def test_api_logged_entries_not_editable_by_others(world: World) -> None:
    alice, bob = world.alice(), world.bob()
    ids = log_combo(alice, new_combo(alice)).json()["log_ids"]
    assert bob.patch(f"/api/food/log/{ids[0]}", json={"kcal": 1}).status_code == 404
    assert bob.delete(f"/api/food/log/{ids[0]}").status_code == 404
    assert len(food(alice)["logs"]) == 3


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/food/combos"),
        ("POST", "/api/food/combos"),
        ("POST", "/api/food/combos/1/log"),
        ("DELETE", "/api/food/combos/1"),
    ],
)
def test_combo_unauthenticated_401(world: World, method: str, path: str) -> None:
    r = world.client().request(method, path, json={})
    assert r.status_code == 401
