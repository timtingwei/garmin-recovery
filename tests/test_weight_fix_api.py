"""weight-fix 手动体重管理与可疑称重的接口测试（docs/specs/weight-fix.md 第 1、3、5、6.2 节）。

公开接口：
- GET    /api/weight?days=60 → {"items": [{id, source, ts_utc, weight_kg, body_fat_pct, used,
  suspect}]}，时间倒序
- PATCH  /api/weight/{id} {"weight_kg"?, "body_fat_pct"?, "time"?} → 200 更新后的条目
- DELETE /api/weight/{id} → 204
- NutritionStore.update_weight(account_id, id, ...)、delete_weight(account_id, id)
- /api/today 的 weight_progress 新字段、energy 新字段

数据全部虚构：DeficitWorld（A 上海 alice、B 伦敦 bob，D = 2026-11-20，时钟 = 上海 12:00）。

假设（见汇报）：
- NutritionStore.update_weight 接受关键字参数 weight_kg=（与 add_weight 的参数名一致）；
  不属于该账号的 id 抛 KeyError（沿用 NutritionStore 其他方法的约定，见 tests/nutritionworld.py）
- ts_utc 的字符串格式不固定，比较时解析成带时区的 datetime
- "最近 days 天"的边界那一天不做断言，只测明显在内 / 明显在外的称重
- 时间倒序里同一时刻的两条（手动和 Garmin）先后不限
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

import pytest
from deficitworld import TARGET, TREND, DeficitWorld, ago, setup_progress
from fastapi.testclient import TestClient
from nutritionworld import garmin_weigh_in, morning_utc
from webworld import TZ_A, TZ_B, D

ITEM_KEYS = {"id", "source", "ts_utc", "weight_kg", "body_fat_pct", "used", "suspect"}


# ================================================================ 辅助


def ts(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


def items(c: TestClient, days: int | None = None) -> list[dict[str, Any]]:
    r = c.get("/api/weight", params={} if days is None else {"days": days})
    assert r.status_code == 200, r.text
    body = r.json()
    assert isinstance(body, dict) and isinstance(body.get("items"), list), body
    return list(body["items"])


def find(rows: list[dict[str, Any]], when: str) -> dict[str, Any]:
    hits = [x for x in rows if ts(x["ts_utc"]) == ts(when)]
    assert len(hits) >= 1, (when, rows)
    return hits[0]


def find_src(rows: list[dict[str, Any]], when: str, source: str) -> dict[str, Any]:
    hits = [x for x in rows if ts(x["ts_utc"]) == ts(when) and x["source"] == source]
    assert len(hits) == 1, (when, source, rows)
    return hits[0]


def manual_id(c: TestClient, when: str) -> int:
    row = find_src(items(c, 365), when, "manual")
    assert isinstance(row["id"], int), row
    return int(row["id"])


def weight_trend_api(c: TestClient, days: int = 30) -> dict[str, Any]:
    r = c.get("/api/trends", params={"metric": "weight", "days": days})
    assert r.status_code == 200, r.text
    return dict(r.json())


def today_api(c: TestClient, day: date | None = None) -> dict[str, Any]:
    r = c.get("/api/today", params={"date": day.isoformat()} if day else {})
    assert r.status_code == 200, r.text
    return dict(r.json())


def points(c: TestClient, days: int = 30) -> dict[str, Any]:
    return {p["day"]: p for p in weight_trend_api(c, days)["points"]}


# energy-simple 4.2：avg_deficit、weight_rate_kg、weight_eta_days 删除，改比较新字段
PROGRESS_COMPARE = ("trend_kg", "days", "remaining_kg", "mode", "reason", "rate_kg_per_week",
                    "explain")  # fmt: skip


def progress_view(c: TestClient) -> dict[str, Any]:
    wp = today_api(c)["weight_progress"]
    return {k: wp.get(k) for k in PROGRESS_COMPARE}


# ---------------------------------------------------------------- A 的称重（上海）

M1 = morning_utc(ago(2), TZ_A, 7)  # 手动 70.0，体脂 20.0 → 选用
G1 = morning_utc(ago(2), TZ_A, 8)  # Garmin 70.4 → 同天更晚，不选用
M2 = morning_utc(ago(1), TZ_A, 7)  # 手动 69.8 → 与 G2 同一时刻，手动优先
G2 = M2  # Garmin 70.6
G3 = morning_utc(D, TZ_A, 6, 30)  # Garmin 69.5 → 选用
M3 = morning_utc(D, TZ_A, 21)  # 手动 70.9 → 不选用


def seed_list(w: DeficitWorld) -> None:
    ns = w.ns
    ns.add_weight(w.a, M1, 70.0, body_fat_pct=20.0)
    garmin_weigh_in(w.store, w.a, G1, 70.4)
    ns.add_weight(w.a, M2, 69.8)
    garmin_weigh_in(w.store, w.a, G2, 70.6)
    garmin_weigh_in(w.store, w.a, G3, 69.5)
    ns.add_weight(w.a, M3, 70.9)


@pytest.fixture
def w() -> DeficitWorld:
    return DeficitWorld(energy=False)


# ================================================================ GET /api/weight


def test_get_weight_lists_manual_and_garmin_desc(w: DeficitWorld) -> None:
    """验收：返回手动和 Garmin 称重，时间倒序；手动有 id，Garmin 的 id 为 null。"""
    seed_list(w)
    rows = items(w.alice())
    assert len(rows) == 6
    assert all(set(x) >= ITEM_KEYS for x in rows)
    times = [ts(x["ts_utc"]) for x in rows]
    assert times == sorted(times, reverse=True)
    for x in rows:
        assert x["source"] in ("manual", "garmin")
        if x["source"] == "manual":
            assert isinstance(x["id"], int) and not isinstance(x["id"], bool)
        else:
            assert x["id"] is None
    assert sorted(x["source"] for x in rows) == ["garmin"] * 3 + ["manual"] * 3
    ids = [x["id"] for x in rows if x["source"] == "manual"]
    assert len(set(ids)) == 3
    m1 = find_src(rows, M1, "manual")
    assert m1["weight_kg"] == pytest.approx(70.0)
    assert m1["body_fat_pct"] == pytest.approx(20.0)
    assert find_src(rows, M3, "manual")["body_fat_pct"] is None
    assert find_src(rows, G1, "garmin")["weight_kg"] == pytest.approx(70.4)


def test_get_weight_used_matches_daily_weights(w: DeficitWorld) -> None:
    """验收：used 与 daily_weights 选用规则一致（当天本地时间最早一条；同一时刻手动优先）。"""
    seed_list(w)
    rows = items(w.alice())
    assert find_src(rows, M1, "manual")["used"] is True
    assert find_src(rows, G1, "garmin")["used"] is False
    assert find_src(rows, M2, "manual")["used"] is True
    assert find_src(rows, G2, "garmin")["used"] is False
    assert find_src(rows, G3, "garmin")["used"] is True
    assert find_src(rows, M3, "manual")["used"] is False
    # 与趋势页每天的称重值一致
    pts = points(w.alice(), 7)
    assert pts[ago(2).isoformat()]["value"] == pytest.approx(70.0)
    assert pts[ago(1).isoformat()]["value"] == pytest.approx(69.8)
    assert pts[D.isoformat()]["value"] == pytest.approx(69.5)


def test_get_weight_used_by_account_local_day(w: DeficitWorld) -> None:
    """边界（时区）：按账号时区划分"当天"。Garmin 在上海 D 00:30（UTC D−1 16:30）是 D 的
    第一条 → used；手动在上海 D−1 20:00（UTC D−1 12:00）是 D−1 唯一一条 → used；
    手动在上海 D 07:00 → 不选用。按 UTC 日期划分会得到相反的结果。"""
    garmin_weigh_in(w.store, w.a, "2026-11-19T16:30:00Z", 71.0)
    w.ns.add_weight(w.a, "2026-11-19T12:00:00Z", 71.4)
    w.ns.add_weight(w.a, "2026-11-19T23:00:00Z", 70.8)
    rows = items(w.alice())
    assert find_src(rows, "2026-11-19T16:30:00Z", "garmin")["used"] is True
    assert find_src(rows, "2026-11-19T12:00:00Z", "manual")["used"] is True
    assert find_src(rows, "2026-11-19T23:00:00Z", "manual")["used"] is False


def test_get_weight_days_window(w: DeficitWorld) -> None:
    """days：最近 days 天（默认 60）。"""
    for i in (3, 20, 45, 100):
        w.ns.add_weight(w.a, morning_utc(ago(i)), 70.0 + i / 100)
    c = w.alice()
    in7 = {round(x["weight_kg"], 2) for x in items(c, 7)}
    assert in7 == {70.03}
    default = {round(x["weight_kg"], 2) for x in items(c)}
    assert default == {70.03, 70.2, 70.45}
    assert len(items(c, 365)) == 4


@pytest.mark.parametrize("days", [1, 365])
def test_get_weight_days_bounds_ok(w: DeficitWorld, days: int) -> None:
    w.ns.add_weight(w.a, morning_utc(D, h=8), 70.0)
    rows = items(w.alice(), days)
    assert [x["weight_kg"] for x in rows] == [pytest.approx(70.0)]


@pytest.mark.parametrize("days", ["0", "366", "-1", "1000", "abc", "1.5"])
def test_get_weight_days_out_of_range_422(w: DeficitWorld, days: str) -> None:
    """验收：days 超出 1–365 → 422。"""
    r = w.alice().get("/api/weight", params={"days": days})
    assert r.status_code == 422, r.text


def test_get_weight_empty(w: DeficitWorld) -> None:
    """边界：没有任何称重 → items 为空，不报错。"""
    assert items(w.alice()) == []
    assert items(w.bob(), 365) == []


def test_get_weight_isolation(w: DeficitWorld) -> None:
    """边界（多账号）：只返回当前账号的称重；带别人的 account_id 参数也没用。"""
    seed_list(w)
    w.ns.add_weight(w.b, morning_utc(ago(1), TZ_B), 55.5)
    garmin_weigh_in(w.store, w.b, morning_utc(D, TZ_B, 6), 55.1)
    bob = w.bob()
    rows = items(bob)
    assert sorted(x["weight_kg"] for x in rows) == [pytest.approx(55.1), pytest.approx(55.5)]
    r = bob.get("/api/weight", params={"account_id": w.a})
    assert r.status_code in (200, 422)
    if r.status_code == 200:
        assert all(x["weight_kg"] < 60 for x in r.json()["items"])
    assert len(items(w.alice())) == 6


# ================================================================ 可疑称重（第 3 节）


def flat(w: DeficitWorld, first: int, last: int, kg: float = 70.0, acc: int | None = None,
         tz: str = TZ_A) -> None:  # fmt: skip
    for i in range(first, last - 1, -1):
        w.ns.add_weight(w.a if acc is None else acc, morning_utc(ago(i), tz), kg)


@pytest.mark.parametrize(("kg", "suspect"), [(72.0, True), (71.9, False), (68.0, True),
                                             (68.1, False)])  # fmt: skip
def test_suspect_threshold(w: DeficitWorld, kg: float, suspect: bool) -> None:
    """验收：与前一天趋势相差 2.0 kg → suspect；1.9 kg → 不是（两个方向都算）。"""
    flat(w, 10, 1)
    w.ns.add_weight(w.a, morning_utc(D), kg)
    rows = items(w.alice())
    assert find(rows, morning_utc(D))["suspect"] is suspect
    assert all(x["suspect"] is False for x in rows if ts(x["ts_utc"]) != ts(morning_utc(D)))


def test_suspect_compares_previous_day_trend_not_previous_weighing(w: DeficitWorld) -> None:
    """前一天的趋势值：D−3 称 73（可疑），D−2 称 70：前一天趋势 70.75，相差 0.75 → 不可疑
    （若和上一次称重 73 比会误判）。"""
    flat(w, 10, 4)
    w.ns.add_weight(w.a, morning_utc(ago(3)), 73.0)
    w.ns.add_weight(w.a, morning_utc(ago(2)), 70.0)
    rows = items(w.alice())
    assert find(rows, morning_utc(ago(3)))["suspect"] is True
    assert find(rows, morning_utc(ago(2)))["suspect"] is False


def test_suspect_after_gap_uses_carried_trend(w: DeficitWorld) -> None:
    """没称重的天沿用前值：D−10 … D−6 称 70，D 称 72.5 → 前一天（D−1）趋势 70 → 可疑。"""
    flat(w, 10, 6)
    w.ns.add_weight(w.a, morning_utc(D), 72.5)
    assert find(items(w.alice()), morning_utc(D))["suspect"] is True


def test_suspect_first_weighing_never(w: DeficitWorld) -> None:
    """验收：第一次称重不标记（即使数值极端）。"""
    w.ns.add_weight(w.a, morning_utc(ago(5)), 250.0)
    w.ns.add_weight(w.a, morning_utc(ago(4)), 249.0)
    rows = items(w.alice())
    assert find(rows, morning_utc(ago(5)))["suspect"] is False
    assert find(rows, morning_utc(ago(4)))["suspect"] is False


def test_suspect_unused_entry_never(w: DeficitWorld) -> None:
    """验收：未被选用的条目不标记（当天晚些时候的 75 kg、同一时刻被手动覆盖的 Garmin）。"""
    flat(w, 10, 0)
    w.ns.add_weight(w.a, morning_utc(D, h=21), 75.0)
    garmin_weigh_in(w.store, w.a, morning_utc(ago(1)), 66.0)  # 与手动同一时刻 → 手动优先
    rows = items(w.alice())
    late = find_src(rows, morning_utc(D, h=21), "manual")
    assert (late["used"], late["suspect"]) == (False, False)
    g = find_src(rows, morning_utc(ago(1)), "garmin")
    assert (g["used"], g["suspect"]) == (False, False)


def test_suspect_garmin_weighing_can_be_suspect(w: DeficitWorld) -> None:
    """被选用的 Garmin 称重同样按规则标记（只读，但会提示）。"""
    flat(w, 10, 1)
    garmin_weigh_in(w.store, w.a, morning_utc(D, h=6), 73.0)
    g = find_src(items(w.alice()), morning_utc(D, h=6), "garmin")
    assert (g["used"], g["suspect"], g["id"]) == (True, True, None)


def test_suspect_still_counts_in_trend(w: DeficitWorld) -> None:
    """验收：可疑称重仍计入趋势（不自动剔除）：D 的趋势 = 70 + 0.25 × (72 − 70) = 70.5。"""
    flat(w, 10, 1)
    w.ns.add_weight(w.a, morning_utc(D), 72.0)
    c = w.alice()
    assert find(items(c), morning_utc(D))["suspect"] is True
    p = points(c, 7)[D.isoformat()]
    assert p["value"] == pytest.approx(72.0)
    assert p["trend"] == pytest.approx(70.5, abs=1e-3)


def test_suspect_isolation(w: DeficitWorld) -> None:
    """多账号：B 的称重不影响 A 的前一天趋势（A 只在 D 称了一次 → 第一次，不可疑）。"""
    flat(w, 10, 1, kg=50.0, acc=w.b, tz=TZ_B)
    w.ns.add_weight(w.a, morning_utc(D), 80.0)
    assert find(items(w.alice()), morning_utc(D))["suspect"] is False


# ================================================================ PATCH /api/weight/{id}


def test_patch_weight_value(w: DeficitWorld) -> None:
    """验收：PATCH 修改体重后，GET 和体重趋势都使用新值。"""
    flat(w, 10, 1)
    when = morning_utc(D)
    w.ns.add_weight(w.a, when, 77.0)
    c = w.alice()
    wid = manual_id(c, when)
    r = c.patch(f"/api/weight/{wid}", json={"weight_kg": 70.4})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["id"] == wid
    assert body["weight_kg"] == pytest.approx(70.4)
    row = find_src(items(c), when, "manual")
    assert (row["id"], row["weight_kg"]) == (wid, pytest.approx(70.4))
    p = points(c, 7)[D.isoformat()]
    assert p["value"] == pytest.approx(70.4)
    assert p["trend"] == pytest.approx(70.0 + 0.25 * 0.4, abs=1e-3)


def test_patch_weight_time_moves_day(w: DeficitWorld) -> None:
    """验收：PATCH 修改时间后，GET 和体重趋势都使用新时间（换到另一天）。"""
    when = morning_utc(D)
    w.ns.add_weight(w.a, when, 71.0)
    c = w.alice()
    wid = manual_id(c, when)
    r = c.patch(f"/api/weight/{wid}", json={"time": "2026-11-18T07:30:00+08:00"})
    assert r.status_code == 200, r.text
    rows = items(c)
    assert len(rows) == 1
    assert ts(rows[0]["ts_utc"]) == datetime(2026, 11, 17, 23, 30, tzinfo=UTC)
    assert rows[0]["id"] == wid
    pts = points(c, 7)
    assert pts["2026-11-18"]["value"] == pytest.approx(71.0)
    assert pts[D.isoformat()]["value"] is None


def test_patch_body_fat_to_null(w: DeficitWorld) -> None:
    when = morning_utc(D)
    w.ns.add_weight(w.a, when, 71.0, body_fat_pct=25.0)
    c = w.alice()
    wid = manual_id(c, when)
    r = c.patch(f"/api/weight/{wid}", json={"body_fat_pct": None})
    assert r.status_code == 200, r.text
    row = find_src(items(c), when, "manual")
    assert row["body_fat_pct"] is None
    assert row["weight_kg"] == pytest.approx(71.0)  # 没带的字段不变


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"time": "2026-11-18T07:30:00"},
        {"weight_kg": 19.9},
        {"weight_kg": 300.1},
        {"weight_kg": -70},
        {"weight_kg": "heavy"},
        {"time": "not-a-time"},
    ],
)
def test_patch_invalid_422_and_unchanged(w: DeficitWorld, body: dict[str, Any]) -> None:
    """验收：time 不带时区 → 422；体重超范围 → 422；空 body → 422。失败时数据不变。"""
    when = morning_utc(D)
    w.ns.add_weight(w.a, when, 71.0)
    c = w.alice()
    wid = manual_id(c, when)
    r = c.patch(f"/api/weight/{wid}", json=body)
    assert r.status_code == 422, r.text
    row = find_src(items(c), when, "manual")
    assert row["weight_kg"] == pytest.approx(71.0)


@pytest.mark.parametrize("kg", [20.0, 300.0])
def test_patch_weight_bounds_ok(w: DeficitWorld, kg: float) -> None:
    """极端数值：20 和 300 kg 在范围内（与 POST 相同）。"""
    when = morning_utc(D)
    w.ns.add_weight(w.a, when, 71.0)
    c = w.alice()
    wid = manual_id(c, when)
    assert c.patch(f"/api/weight/{wid}", json={"weight_kg": kg}).status_code == 200
    assert find_src(items(c), when, "manual")["weight_kg"] == pytest.approx(kg)


def test_patch_nonexistent_404(w: DeficitWorld) -> None:
    assert w.alice().patch("/api/weight/987654", json={"weight_kg": 70.0}).status_code == 404


def test_patch_updates_trend_and_progress_like_fresh_data() -> None:
    """验收：PATCH 后趋势、每周速度、ETA 与"一开始就是正确数值"的数据集一致。"""
    fixed, fresh = DeficitWorld(), DeficitWorld()
    for dw in (fixed, fresh):
        setup_progress(dw)
    fixed.ns.add_weight(fixed.a, morning_utc(ago(3), TZ_A, 6), 77.5)  # 误填（比 07:00 那次早）
    fresh.ns.add_weight(fresh.a, morning_utc(ago(3), TZ_A, 6), TREND)
    c, c0 = fixed.alice(), fresh.alice()
    assert weight_trend_api(c)["summary"] != weight_trend_api(c0)["summary"]
    wid = manual_id(c, morning_utc(ago(3), TZ_A, 6))
    assert c.patch(f"/api/weight/{wid}", json={"weight_kg": TREND}).status_code == 200
    assert weight_trend_api(c) == weight_trend_api(c0)
    assert progress_view(c) == progress_view(c0)


# ================================================================ DELETE /api/weight/{id}


def test_delete_weight(w: DeficitWorld) -> None:
    """验收：DELETE → 204，该条不再出现；再删一次 → 404。"""
    seed_list(w)
    c = w.alice()
    wid = manual_id(c, M1)
    r = c.delete(f"/api/weight/{wid}")
    assert r.status_code == 204, r.text
    rows = items(c, 365)
    assert len(rows) == 5
    assert all(x["id"] != wid for x in rows)
    assert not [x for x in rows if x["source"] == "manual" and ts(x["ts_utc"]) == ts(M1)]
    # 删掉之后 G1 成为 D−2 唯一（最早）一条 → used
    assert find_src(rows, G1, "garmin")["used"] is True
    assert c.delete(f"/api/weight/{wid}").status_code == 404


def test_delete_recomputes_trend_rate_and_eta() -> None:
    """验收：DELETE 后趋势、每周速度、ETA 都按删除后的数据计算（与从没有那条的数据集一致）。"""
    bad, clean = DeficitWorld(), DeficitWorld()
    for dw in (bad, clean):
        setup_progress(dw)
    when = morning_utc(ago(3), TZ_A, 6)
    bad.ns.add_weight(bad.a, when, 77.5)
    c, c0 = bad.alice(), clean.alice()
    assert progress_view(c)["trend_kg"] != pytest.approx(progress_view(c0)["trend_kg"])
    assert c.delete(f"/api/weight/{manual_id(c, when)}").status_code == 204
    assert weight_trend_api(c) == weight_trend_api(c0)
    assert weight_trend_api(c, 90) == weight_trend_api(c0, 90)
    assert progress_view(c) == progress_view(c0)
    assert progress_view(c)["trend_kg"] == pytest.approx(TREND)
    assert progress_view(c)["remaining_kg"] == pytest.approx(TREND - TARGET)
    eta = c.get("/api/trends", params={"metric": "eta", "days": 30}).json()
    eta0 = c0.get("/api/trends", params={"metric": "eta", "days": 30}).json()
    assert eta == eta0


def test_delete_nonexistent_404(w: DeficitWorld) -> None:
    assert w.alice().delete("/api/weight/987654").status_code == 404


# ================================================================ 多账号


def test_patch_delete_other_account_404_and_unchanged(w: DeficitWorld) -> None:
    """验收：用另一个账号的 id 做 PATCH/DELETE → 404，且对方数据不变。"""
    bob_when = morning_utc(ago(1), TZ_B)
    w.ns.add_weight(w.b, bob_when, 55.5, body_fat_pct=30.0)
    seed_list(w)
    alice, bob = w.alice(), w.bob()
    bob_id = manual_id(bob, bob_when)
    before_bob = items(bob, 365)
    before_alice = items(alice, 365)
    r = alice.patch(f"/api/weight/{bob_id}", json={"weight_kg": 99.0})
    assert r.status_code == 404
    assert "55.5" not in r.text
    assert alice.delete(f"/api/weight/{bob_id}").status_code == 404
    assert items(bob, 365) == before_bob
    assert items(alice, 365) == before_alice
    assert [x["weight_kg"] for x in w.ns.manual_weights(w.b)] == [pytest.approx(55.5)]
    # bob 自己可以改
    assert bob.patch(f"/api/weight/{bob_id}", json={"weight_kg": 55.0}).status_code == 200


def test_store_update_delete_weight_scoped_by_account(w: DeficitWorld) -> None:
    """NutritionStore.update_weight / delete_weight：带 account_id；别人的 id → KeyError，
    对方数据不变。"""
    ns = w.ns
    a_id = ns.add_weight(w.a, morning_utc(D), 71.0)
    b_id = ns.add_weight(w.b, morning_utc(D, TZ_B), 56.0)
    with pytest.raises(KeyError):
        ns.update_weight(w.a, b_id, weight_kg=99.0)
    with pytest.raises(KeyError):
        ns.delete_weight(w.a, b_id)
    assert [x["weight_kg"] for x in ns.manual_weights(w.b)] == [pytest.approx(56.0)]
    ns.update_weight(w.a, a_id, weight_kg=70.5)
    assert [x["weight_kg"] for x in ns.manual_weights(w.a)] == [pytest.approx(70.5)]
    ns.delete_weight(w.a, a_id)
    assert ns.manual_weights(w.a) == []
    assert [x["weight_kg"] for x in ns.manual_weights(w.b)] == [pytest.approx(56.0)]


def test_progress_new_fields_isolation_api() -> None:
    """边界（多账号）：bob 的称重不影响 alice 的 weight_progress；bob 没有称重时趋势为 null。
    energy-simple 重写：字段改为 trend_kg、rate_kg_per_week、explain.weigh_ins
    （原 latest_kg 等）。"""
    dw = DeficitWorld()
    setup_progress(dw)
    alice, bob = dw.alice(), dw.bob()
    before = progress_view(alice)
    wp_b = today_api(bob)["weight_progress"]
    assert wp_b["trend_kg"] is None
    flat(dw, 30, 0, kg=58.0, acc=dw.b, tz=TZ_B)
    assert progress_view(alice) == before
    wp_b = today_api(bob)["weight_progress"]
    assert wp_b["trend_kg"] == pytest.approx(58.0)
    assert len(wp_b["explain"]["weigh_ins"]) == 28


# ================================================================ 未登录


@pytest.mark.parametrize(
    ("method", "path"),
    [("GET", "/api/weight"), ("GET", "/api/weight?days=30"), ("PATCH", "/api/weight/1"),
     ("DELETE", "/api/weight/1")],
)  # fmt: skip
def test_unauthenticated_401(w: DeficitWorld, method: str, path: str) -> None:
    """验收：未登录 → 401。"""
    w.ns.add_weight(w.a, morning_utc(D), 71.0)
    r = TestClient(w.app).request(method, path, json={"weight_kg": 70.0})
    assert r.status_code == 401
    assert [x["weight_kg"] for x in w.ns.manual_weights(w.a)] == [pytest.approx(71.0)]


# ================================================================ /api/today 的新字段


def test_today_api_new_fields_present() -> None:
    """规格 5 / 6.2：/api/today 的 weight_progress 和 energy 带上新字段。"""
    dw = DeficitWorld()
    setup_progress(dw)
    body = today_api(dw.alice())
    # energy-simple 4.2 重写：第 5 节字段删除，改查新字段
    for key in ("mode", "note", "rate_kg_per_week", "plan_rate_kg", "explain"):
        assert key in body["weight_progress"], key
    for key in ("weight_rate_kg", "weight_eta_days", "bmr_gap_pct", "avg_deficit"):
        assert key not in body["weight_progress"], key
    for key in ("fat_g_today", "eta_gain_days"):
        assert key in body["energy"], key


def test_today_api_feedback_today_and_past() -> None:
    """规格 6.2：今天有值（预计缺口为正）；?date= 过去的日子为 null。
    energy-simple 重写（2.3）：eta_gain_days 要求速度 > 0，setup_progress 的体重不变（not_losing）
    → 改为 D−60 … D 每天降 0.1 kg（实际模式）。"""
    dw = DeficitWorld()
    for k in range(61):
        dw.ns.add_weight(dw.a, morning_utc(ago(60 - k), TZ_A), 81.0 - 0.1 * k)
    dw.ns.set_goal(dw.a, TARGET, 0.5)
    dw.ns.add_log(dw.a, D, "lunch", "today", 100.0)
    c = dw.alice()
    e = today_api(c)["energy"]
    assert e["deficit_today"] > 0
    assert e["fat_g_today"] == round(e["deficit_today"] / 7.7)
    assert e["eta_gain_days"] is not None and e["eta_gain_days"] > 0
    past = today_api(c, ago(2))["energy"]
    assert past["fat_g_today"] is None
    assert past["eta_gain_days"] is None


def test_today_api_feedback_account_timezone() -> None:
    """边界（时区）：按账号时区划分"今天"。时钟推进到 UTC 17:00：上海已是 D+1，D 变成过去的
    日子（null）；伦敦仍是 D（有值）。"""
    dw = DeficitWorld()
    setup_progress(dw)
    dw.ns.add_log(dw.b, D, "lunch", "b-meal", 300.0)
    dw.clock.advance(hours=13)  # UTC 17:00
    alice, bob = dw.alice(), dw.bob()
    ea = today_api(alice, D)["energy"]
    assert ea["fat_g_today"] is None and ea["eta_gain_days"] is None
    eb = today_api(bob)["energy"]
    assert eb["day"] == D.isoformat()
    assert eb["deficit_today"] is not None and eb["deficit_today"] > 0
    assert eb["fat_g_today"] == round(eb["deficit_today"] / 7.7)
    # energy-simple 澄清 12：B 没有目标（no_goal）→ eta_gain_days 为 None，fat_g_today 照常
    assert today_api(bob)["weight_progress"]["reason"] == "no_goal"
    assert eb["eta_gain_days"] is None
    # B 设了目标、只称一次 → 计划模式，每天速度 = 每周目标 ÷ 7 > 0 → 有值（今天仍按伦敦的 D）
    dw.ns.add_weight(dw.b, morning_utc(D, TZ_B), 60.0)
    dw.ns.set_goal(dw.b, 55.3, 0.5)
    wp_b = today_api(bob)["weight_progress"]
    assert (wp_b["mode"], wp_b["reason"]) == ("plan", "plan")
    eb = today_api(bob)["energy"]
    assert eb["day"] == D.isoformat()
    assert eb["eta_gain_days"] == pytest.approx(round(eb["deficit_today"] / (7700 * 0.5 / 7), 1))
