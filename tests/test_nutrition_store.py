"""nutrition/store.py 和 report/energy.py 的验收测试（docs/specs/nutrition-weight.md）。

接口约定见 tests/nutritionworld.py。存储层不检查"7 天内"（由 API 层返回 422）。
EnergyDay 字段：intake_kcal, burn_kcal, suggested_kcal, remaining_kcal, deficit_kcal, ratio,
status, floor_applied, complete, meals。deficit-unify 起 deficit_kcal = 统一缺口（C − 摄入，
正数 = 缺口，
记录不完整的过去日子也给出数值）。WeightPoint 字段：day, weight_kg, trend_kg。
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import pytest
from nutritionworld import (
    KCAL_PER_KG,
    MEALS,
    days_back,
    ds,
    g,
    garmin_weigh_in,
    linear_weights,
    log_days,
    morning_utc,
    nutrition_store,
    ref_ema,
    report_energy,
    set_burn,
)
from webworld import TZ_A, D, World, local_dt, make_world, utc_str

from garmin_recovery.ingest.parse import ProfileRow, StatsRow
from garmin_recovery.storage.db import Store

LOSS = 500 / KCAL_PER_KG
Y = D - timedelta(days=1)


@pytest.fixture
def world() -> World:
    return make_world()


@pytest.fixture
def ns(world: World) -> Any:
    return nutrition_store(world.store)


def energy(world: World, day: date = D, acc: int | None = None) -> Any:
    return report_energy().energy_day(world.store, world.a.id if acc is None else acc, day)


# ================================================================ 记录、修改、删除


def test_add_log_and_read_back(world: World, ns: Any) -> None:
    a = world.a.id
    log_id = ns.add_log(a, D, "breakfast", "燕麦", 350, protein_g=12.0, fat_g=6.5, carbs_g=60.0)
    assert isinstance(log_id, int)
    rows = ns.logs(a, D)
    assert len(rows) == 1
    r = rows[0]
    assert g(r, "id") == log_id
    assert ds(g(r, "day")) == D.isoformat()
    assert g(r, "meal") == "breakfast"
    assert g(r, "name") == "燕麦"
    assert g(r, "kcal") == pytest.approx(350)
    assert g(r, "servings") == pytest.approx(1.0)
    assert g(r, "food_item_id") is None
    assert g(r, "protein_g") == pytest.approx(12.0)
    assert g(r, "fat_g") == pytest.approx(6.5)
    assert g(r, "carbs_g") == pytest.approx(60.0)
    assert ns.logs(a, D - timedelta(days=1)) == []


@pytest.mark.parametrize("meal", MEALS)
def test_all_meals_accepted(world: World, ns: Any, meal: str) -> None:
    ns.add_log(world.a.id, D, meal, "x", 100)
    assert [g(r, "meal") for r in ns.logs(world.a.id, D)] == [meal]


def test_invalid_meal_rejected(world: World, ns: Any) -> None:
    with pytest.raises(ValueError):
        ns.add_log(world.a.id, D, "brunch", "x", 100)


def test_update_and_delete_log(world: World, ns: Any) -> None:
    a = world.a.id
    log_id = ns.add_log(a, D, "lunch", "面条", 600)
    keep = ns.add_log(a, D, "dinner", "汤", 120)
    ns.update_log(a, log_id, kcal=450, meal="dinner")
    r = next(x for x in ns.logs(a, D) if g(x, "id") == log_id)
    assert g(r, "kcal") == pytest.approx(450)
    assert g(r, "meal") == "dinner"
    ns.update_log(a, log_id, servings=2.0)
    r = next(x for x in ns.logs(a, D) if g(x, "id") == log_id)
    assert g(r, "servings") == pytest.approx(2.0)
    ns.delete_log(a, log_id)
    assert [g(x, "id") for x in ns.logs(a, D)] == [keep]


def test_unknown_log_id_raises_keyerror(world: World, ns: Any) -> None:
    with pytest.raises(KeyError):
        ns.update_log(world.a.id, 99999, kcal=1)
    with pytest.raises(KeyError):
        ns.delete_log(world.a.id, 99999)


# ================================================================ 常用食物


def test_items_use_count_and_order(world: World, ns: Any) -> None:
    a = world.a.id
    x = ns.add_item(a, "鸡蛋", 70, "1 个")
    y = ns.add_item(a, "米饭", 200, "1 碗")
    z = ns.add_item(a, "苹果", 90)
    assert all(isinstance(i, int) for i in (x, y, z))
    for item_id in (y, z, y):
        ns.add_log(a, D, "lunch", "ignored", 1, food_item_id=item_id)
    items = ns.items(a)
    assert [g(i, "id") for i in items] == [y, z, x]
    counts = {g(i, "id"): g(i, "use_count") for i in items}
    assert counts == {y: 2, z: 1, x: 0}
    egg = next(i for i in items if g(i, "id") == x)
    assert g(egg, "name") == "鸡蛋"
    assert g(egg, "kcal_per_serving") == pytest.approx(70)
    assert g(egg, "serving_desc") == "1 个"


def test_log_is_snapshot_after_item_changes(world: World, ns: Any) -> None:
    """food_log 保存当时的卡路里快照：之后修改或删除常用食物不影响已有记录。"""
    a = world.a.id
    item = ns.add_item(a, "米饭", 200, "1 碗")
    log_id = ns.add_log(a, D, "lunch", "米饭", 300, servings=1.5, food_item_id=item)
    with world.store.db:
        world.store.db.execute(
            "UPDATE food_item SET kcal_per_serving = 999, name = '改名' WHERE id = ?", (item,)
        )
    r = next(x for x in ns.logs(a, D) if g(x, "id") == log_id)
    assert g(r, "kcal") == pytest.approx(300)
    assert g(r, "name") == "米饭"
    assert g(r, "servings") == pytest.approx(1.5)
    assert g(energy(world), "intake_kcal") == pytest.approx(300)
    ns.delete_item(a, item)
    assert ns.items(a) == []
    r = next(x for x in ns.logs(a, D) if g(x, "id") == log_id)
    assert g(r, "kcal") == pytest.approx(300)
    assert g(r, "name") == "米饭"


def test_unknown_item_id_raises_keyerror(world: World, ns: Any) -> None:
    with pytest.raises(KeyError):
        ns.delete_item(world.a.id, 99999)


# ================================================================ 隔离


def test_store_isolation(world: World, ns: Any) -> None:
    a, b = world.a.id, world.b.id
    log_a = ns.add_log(a, D, "lunch", "A 的饭", 500)
    item_a = ns.add_item(a, "A 的常用", 100)
    ns.set_goal(a, 65.0, 0.75)
    ns.add_weight(a, morning_utc(D), 72.0)
    assert ns.logs(b, D) == []
    assert ns.items(b) == []
    with pytest.raises(KeyError):
        ns.update_log(b, log_a, kcal=1)
    with pytest.raises(KeyError):
        ns.delete_log(b, log_a)
    with pytest.raises(KeyError):
        ns.delete_item(b, item_a)
    with pytest.raises(KeyError):
        ns.add_log(b, D, "lunch", "x", 100, food_item_id=item_a)
    # A 的数据没有被改动
    assert g(ns.logs(a, D)[0], "kcal") == pytest.approx(500)
    assert [g(i, "id") for i in ns.items(a)] == [item_a]
    assert g(ns.items(a)[0], "use_count") == 0
    goal_b = ns.get_goal(b)
    assert g(goal_b, "target_kg") is None
    assert g(goal_b, "weekly_rate_kg") == pytest.approx(0.5)
    assert all(p.weight_kg is None for p in report_energy().weight_series(world.store, b, D, D))
    assert g(energy(world, D, b), "intake_kcal") == 0


# ================================================================ 目标


def test_goal_default_and_set(world: World, ns: Any) -> None:
    a = world.a.id
    goal = ns.get_goal(a)
    assert g(goal, "target_kg") is None
    assert g(goal, "weekly_rate_kg") == pytest.approx(0.5)
    ns.set_goal(a, 68.0, 0.25)
    goal = ns.get_goal(a)
    assert g(goal, "target_kg") == pytest.approx(68.0)
    assert g(goal, "weekly_rate_kg") == pytest.approx(0.25)


# ================================================================ energy_day


def test_energy_day_no_logs(world: World) -> None:
    """没有任何饮食记录：intake = 0、complete = false。
    deficit-unify 重写：deficit_kcal 与 deficit_today 合并为同一个统一缺口（原决议 7：null）。"""
    e = energy(world)
    assert e.intake_kcal == 0
    assert e.complete is False
    assert e.deficit_kcal == e.deficit_today
    assert set(e.meals) == set(MEALS)
    assert all(e.meals[m] == {"kcal": 0, "count": 0} for m in MEALS)  # 决议 8
    assert e.burn_kcal == 2000
    assert e.status == "under"


def test_energy_day_basic_fields(world: World, ns: Any) -> None:
    """A：消耗固定 2500，k = 1（没有校准数据），默认每周 0.5 kg → 建议 1950。用昨天（Y）。

    Y 有 600 kcal 运动；吃回比例 100 → 额度 = round(C − D) = 1950（C = S' = 2500）。
    deficit-unify 重写：deficit_kcal = 统一缺口 = C − 摄入 = 2500 − 1100（原 摄入 − 消耗）。"""
    a = world.a.id
    set_burn(world.store, a, days_back(60), 2500)
    ns.set_goal(a, None, 0.5, eat_back_pct=100)
    ns.add_log(a, Y, "breakfast", "x", 400)
    ns.add_log(a, Y, "lunch", "y", 700)
    e = energy(world, Y)
    assert e.intake_kcal == pytest.approx(1100)
    assert e.burn_kcal == 2500
    assert abs(e.suggested_kcal - 1950) <= 1
    assert e.remaining_kcal == pytest.approx(e.suggested_kcal - 1100)
    assert e.deficit_kcal == pytest.approx(2500 - 1100)
    assert e.ratio == pytest.approx(1100 / e.suggested_kcal, abs=0.01)
    assert e.status == "under"
    assert e.floor_applied is False
    assert e.complete is True
    assert e.meals["breakfast"] == {"kcal": pytest.approx(400), "count": 1}
    assert e.meals["lunch"] == {"kcal": pytest.approx(700), "count": 1}
    assert e.meals["dinner"] == {"kcal": 0, "count": 0}
    assert e.meals["snack"] == {"kcal": 0, "count": 0}


def test_energy_day_status_boundary(world: World, ns: Any) -> None:
    """摄入 = 建议 → under（绿色）；比建议多 1 → over（红色）。"""
    a = world.a.id
    set_burn(world.store, a, days_back(60), 2500)
    suggested = energy(world).suggested_kcal
    log_id = ns.add_log(a, D, "dinner", "x", suggested)
    e = energy(world)
    assert e.intake_kcal == pytest.approx(suggested)
    assert e.status == "under"
    assert e.ratio == pytest.approx(1.0, abs=1e-3)
    ns.update_log(a, log_id, kcal=suggested + 1)
    assert energy(world).status == "over"


def test_energy_day_uses_goal_rate(world: World, ns: Any) -> None:
    """deficit-streak 重写：吃回比例 100 → 过去的日子 P = S = 2500（见上一条），额度 2500 − 275。"""
    a = world.a.id
    set_burn(world.store, a, days_back(60), 2500)
    ns.set_goal(a, 65.0, 0.25, eat_back_pct=100)
    assert abs(energy(world).suggested_kcal - 2225) <= 1  # 2500 − 0.25 × 1100


def test_energy_day_floor_for_male(world: World, ns: Any) -> None:
    """A 是 MALE：消耗 1800 − 550 = 1250 < 1500 → 1500，触发下限。"""
    set_burn(world.store, world.a.id, days_back(60), 1800)
    e = energy(world)
    assert e.suggested_kcal == 1500
    assert e.floor_applied is True


def test_energy_day_floor_for_female(world: World, ns: Any) -> None:
    """B 是 FEMALE：消耗 1700，每周 1 kg → 600 < 1200 → 1200。"""
    b = world.b.id
    set_burn(world.store, b, days_back(10), 1700)
    ns.set_goal(b, 55.0, 1.0)
    e = energy(world, D, b)
    assert e.suggested_kcal == 1200
    assert e.floor_applied is True


def test_energy_day_avg_burn_ignores_missing_days(world: World) -> None:
    """B 只有 10 天消耗数据：14 天平均只算有数据的天，缺失不当成 0。决议 2：窗口 D−14 … D−1。

    deficit-unify 重写：平时数据只在"今天"的 Ĉ 里用（Ā，平时非运动活动消耗），按 today=D 计算，
    B 今天改成上午的部分数据：M = b_ref = 1500，Garmin bmr 300 → f = 0.2，S' = 100 + 300 = 400，
    E = 0 → a = 100。B 的 D−9 … D−1：S' = 2200，非运动活动 = max(0, 2200 − 1500 − E)：
    D−1（E = 777）、D−2（E = 999）为 0，其余 7 天 700 → Ā = 4900 ÷ 9（缺失当 0 会是 4900 ÷ 14）。
    Ĉ = 1500 + 100 + 0.8 × Ā；Ē = 1776 ÷ 9 > E → 额度 round(Ĉ − 550)。"""
    b = world.b.id
    world.store.upsert(b, [StatsRow(D, 70, 40, 80, 10, 1000, 400, 100, 300)])
    abar = 4900 / 9
    c = 1500 + 100 + 0.8 * abar
    e = report_energy().energy_day(world.store, b, D, today=D)
    assert e.projected_burn == pytest.approx(c)
    assert e.suggested_kcal == round(c - 550)
    assert e.floor_applied is False


def test_energy_day_avg_burn_window_is_previous_14_days(world: World, ns: Any) -> None:
    """决议 2：14 天平均 = D−14 … D−1，不含当天，也不含 D−15。

    deficit-unify 重写：平时数据只在"今天"的 Ĉ 里用（Ā），按 today=D 计算。D−60 … D−15 全天 9000
    （Garmin bmr 保持 1900，多出的放进活动消耗，见下），D−14 … D−1 为 2500（活动 600）；D 改成上午的
    部分数据：M = 1900，f = 300 ÷ 1900，S' = 100 + 300 = 400，E = 0 → a = 100。
    窗口内非运动活动 = max(0, 2500 − 1900 − E)：D−1（E = 600）、D−4（E = 850）为 0，D−2（E = 250）
    为 350，其余 11 天 600 → Ā = 6950 ÷ 14；
    含 D−15（7100）的口径会大得多。E = 0 < Ē → 额度 round(Ĉ − 550)。
    9000 的日子 Garmin bmr 保持 1900：否则 b_ref 变成 8400，D−14 … D−7 的完整度 f ≈ 0.23 < 0.9，
    会被判为没有消耗数据（规格 0.3），测不到窗口（PR #45 Implementer 指出）。"""
    a = world.a.id
    ns.set_goal(a, None, 0.5, eat_back_pct=0)
    world.store.upsert(
        a, [StatsRow(d, 55, 30, 90, 20, 8000, 9000, 7100, 1900) for d in days_back(60)]
    )
    set_burn(world.store, a, days_back(14, D - timedelta(days=1)), 2500)
    world.store.upsert(a, [StatsRow(D, 55, 30, 90, 20, 2000, 400, 100, 300)])
    abar = 6950 / 14
    c = 1900 + 100 + (1 - 300 / 1900) * abar
    e = report_energy().energy_day(world.store, a, D, today=D)
    assert e.projected_burn == pytest.approx(c)
    assert abs(e.suggested_kcal - round(c - 550)) <= 1


def test_energy_day_incomplete_flag(world: World, ns: Any) -> None:
    """deficit-unify 重写：记录不完整的过去日子 deficit_kcal 仍给出统一缺口（原决议 7：null），
    只是不计入达成和平均。"""
    a = world.a.id
    ns.add_log(a, Y, "lunch", "x", 500)
    assert energy(world, Y).complete is True
    ns.set_incomplete(a, Y, True)
    e = energy(world, Y)
    assert e.complete is False
    assert e.intake_kcal == pytest.approx(500)  # 摄入照常显示
    assert e.deficit_kcal == pytest.approx(e.projected_burn - 500)
    ns.set_incomplete(a, Y, False)
    assert energy(world, Y).complete is True


def test_energy_day_updates_after_change(world: World, ns: Any) -> None:
    a = world.a.id
    x = ns.add_log(a, D, "lunch", "x", 500)
    ns.add_log(a, D, "dinner", "y", 300)
    assert energy(world).intake_kcal == pytest.approx(800)
    ns.update_log(a, x, kcal=200)
    assert energy(world).intake_kcal == pytest.approx(500)
    ns.delete_log(a, x)
    assert energy(world).intake_kcal == pytest.approx(300)


# ---------------------------------------------------------------- 校准（端到端）


def no_height_full_eat_back(world: World, ns: Any) -> None:
    world.store.upsert(world.a.id, [ProfileRow("MALE", 1990, None, 190, "2026-11-01T00:00:00Z")])
    ns.set_goal(world.a.id, None, 0.5, eat_back_pct=100)


def calibration_world(world: World, ns: Any, gap: str | None = None) -> None:
    """A：Garmin 消耗固定 2400（真实 2500），D−60 … D−1 每天摄入 2000
    （energy-simple 重写，原 D−28），
    D−120 … D−1 每天早上称重，体重每天下降 500/7700 kg（EMA 已稳定，趋势斜率相同）。

    gap = "flagged"：D−14 标记"没记全"且摄入记成 9000；gap = "empty"：D−14 没有任何记录。
    energy-simple 重写：窗口 [D−32, D−5] 里 D−14 不计入 Ī（没记全 / 没记录），
    c = 2500/2400，建议 = 2500 − 550。

    deficit-streak 重写：资料去掉身高 → 退回 Garmin 基础代谢，S' = 2400（否则有称重时用公式
    基础代谢）；吃回比例 100 → 过去的日子 P = k × (S − E) + E = k × 2400（今天 E = 0）。
    """
    a = world.a.id
    no_height_full_eat_back(world, ns)
    set_burn(world.store, a, days_back(130), 2400)
    linear_weights(ns, a, D - timedelta(days=120), D - timedelta(days=1), 90.0, -LOSS)
    # energy-simple 1.1：开始日后头 14 天不参与校正，
    # 窗口 = [max(周一 − 28, 开始日 + 14), 周一 − 1]；
    # 从 D−60 起记录，窗口才有 28 天（原来只从 D−28 起记录）
    intakes = {d: 2000.0 for d in days_back(60, D - timedelta(days=1))}
    gap_day = D - timedelta(days=14)
    if gap == "flagged":
        intakes[gap_day] = 9000.0
    elif gap == "empty":
        del intakes[gap_day]
    log_days(ns, a, intakes)
    if gap == "flagged":
        ns.set_incomplete(a, gap_day, True)


@pytest.mark.parametrize("gap", [None, "flagged", "empty"])
def test_energy_day_calibrated_suggestion(world: World, ns: Any, gap: str | None) -> None:
    """没有记录的天、标记"没记全"的天不参与校准。"""
    calibration_world(world, ns, gap)
    e = energy(world)
    assert abs(e.suggested_kcal - 1950) <= 3  # k × 2400 − 550，k = 2500/2400
    assert e.floor_applied is False


def test_energy_day_insufficient_calibration_uses_k1(world: World, ns: Any) -> None:
    """只有 10 天完整记录：k = 1，建议 = 2400 − 550。
    deficit-streak 重写：同上，去掉身高、吃回 100。"""
    a = world.a.id
    no_height_full_eat_back(world, ns)
    set_burn(world.store, a, days_back(130), 2400)
    linear_weights(ns, a, D - timedelta(days=120), D - timedelta(days=1), 90.0, -LOSS)
    log_days(ns, a, {d: 2000.0 for d in days_back(10, D - timedelta(days=1))})
    assert abs(energy(world).suggested_kcal - 1850) <= 1


# ================================================================ 体重


def series(world: World, start: date, end: date, acc: int | None = None) -> list[Any]:
    return list(
        report_energy().weight_series(world.store, world.a.id if acc is None else acc, start, end)
    )


def test_weight_series_shape(world: World) -> None:
    pts = series(world, D - timedelta(days=6), D)
    assert [ds(p.day) for p in pts] == [d.isoformat() for d in days_back(7)]
    assert all(p.weight_kg is None and p.trend_kg is None for p in pts)


def test_weight_earliest_local_time_of_day(world: World, ns: Any) -> None:
    """每天取账号本地时间最早的一次。UTC 11-19 23:30 = 上海 11-20 07:30，属于 11-20。"""
    a = world.a.id
    ns.add_weight(a, "2026-11-19T23:30:00Z", 70.0)  # 上海 11-20 07:30
    ns.add_weight(a, "2026-11-20T13:00:00Z", 71.0)  # 上海 11-20 21:00
    garmin_weigh_in(world.store, a, "2026-11-20T01:00:00Z", 70.6)  # 上海 11-20 09:00
    garmin_weigh_in(world.store, a, "2026-11-19T15:00:00Z", 69.0)  # 上海 11-19 23:00
    pts = {ds(p.day): p for p in series(world, D - timedelta(days=1), D)}
    assert pts["2026-11-20"].weight_kg == pytest.approx(70.0)
    assert pts["2026-11-19"].weight_kg == pytest.approx(69.0)


def test_weight_garmin_earlier_than_manual_wins(world: World, ns: Any) -> None:
    a = world.a.id
    garmin_weigh_in(world.store, a, morning_utc(D, h=6), 70.1)
    ns.add_weight(a, morning_utc(D, h=8), 70.9)
    assert series(world, D, D)[0].weight_kg == pytest.approx(70.1)


def test_weight_manual_wins_at_same_time(world: World, ns: Any) -> None:
    """同一时刻 Garmin 和手动都有时以手动为准。"""
    a = world.a.id
    ts = morning_utc(D, h=7)
    garmin_weigh_in(world.store, a, ts, 70.8)
    ns.add_weight(a, ts, 70.2, body_fat_pct=21.5)
    assert series(world, D, D)[0].weight_kg == pytest.approx(70.2)


def test_weight_series_trend(world: World, ns: Any) -> None:
    """趋势 = 每日体重的 EMA（α = 0.25），包含区间开始前的称重；没有称重的天沿用前一天。"""
    a = world.a.id
    weights = {
        D - timedelta(days=12): 72.0,
        D - timedelta(days=10): 71.0,
        D - timedelta(days=5): 73.0,
        D - timedelta(days=4): 70.5,
        D - timedelta(days=1): 71.2,
    }
    for d, kg in weights.items():
        ns.add_weight(a, morning_utc(d), kg)
    all_days = days_back(15)
    exp_trend = dict(zip(all_days, ref_ema([weights.get(d) for d in all_days]), strict=True))
    start = D - timedelta(days=7)
    pts = series(world, start, D)
    assert [ds(p.day) for p in pts] == [d.isoformat() for d in days_back(8)]
    for p in pts:
        d = date.fromisoformat(ds(p.day))
        assert p.weight_kg == (pytest.approx(weights[d]) if d in weights else None)
        assert p.trend_kg == pytest.approx(exp_trend[d], abs=1e-6)
    # 第一次称重之前：趋势为 None
    early = series(world, D - timedelta(days=14), D - timedelta(days=13))
    assert all(p.trend_kg is None for p in early)


def test_weight_series_uses_local_day_for_other_timezone(world: World, ns: Any) -> None:
    """B 在伦敦：UTC 11-20 00:30 = 伦敦 11-20 00:30（冬令时），属于 11-20。"""
    b = world.b.id
    ns.add_weight(b, "2026-11-20T00:30:00Z", 60.0)
    ns.add_weight(b, "2026-11-19T23:30:00Z", 61.0)  # 伦敦 11-19 23:30
    pts = {ds(p.day): p.weight_kg for p in series(world, D - timedelta(days=1), D, b)}
    assert pts == {"2026-11-19": pytest.approx(61.0), "2026-11-20": pytest.approx(60.0)}


# ================================================================ ingest 不影响手动数据


def weigh_payload(entries: list[tuple[str, float]]) -> dict[str, Any]:
    from datetime import datetime

    metrics = [
        {
            "timestampGMT": int(
                datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp() * 1000
            ),
            "weight": kg * 1000,
            "bodyFat": None,
        }
        for ts, kg in entries
    ]
    return {"dailyWeightSummaries": [{"allWeightMetrics": metrics}]}


def manual_counts(store: Store, account_id: int) -> dict[str, int]:
    out = {}
    for table in ("food_log", "food_item", "food_day", "manual_weigh_in", "weight_goal"):
        row = store.db.execute(
            f"SELECT COUNT(*) FROM {table} WHERE account_id = ?",  # noqa: S608
            (account_id,),
        ).fetchone()
        out[table] = row[0]
    return out


def test_rebuild_and_range_delete_keep_manual_data(world: World, ns: Any) -> None:
    """验收：ingest 的 rebuild、范围删除不会改动 food_log、food_item、food_day、manual_weigh_in。"""
    a, store = world.a.id, world.store
    day = D - timedelta(days=2)
    item = ns.add_item(a, "米饭", 200)
    ns.add_log(a, day, "lunch", "米饭", 200, food_item_id=item)
    ns.add_log(a, D, "dinner", "面", 500)
    ns.set_incomplete(a, day, True)
    ns.set_goal(a, 66.0, 0.3)
    manual_ts = morning_utc(day, h=6)
    ns.add_weight(a, manual_ts, 70.4)
    garmin_ts = morning_utc(D, h=7)
    key = f"{(D - timedelta(days=9)).isoformat()}_{D.isoformat()}"
    store.apply_raw(a, "weigh_ins", key, weigh_payload([(garmin_ts, 71.0)]))
    assert series(world, D, D)[0].weight_kg == pytest.approx(71.0)
    before = manual_counts(store, a)
    assert before == {
        "food_log": 2, "food_item": 1, "food_day": 1, "manual_weigh_in": 1, "weight_goal": 1,
    }  # fmt: skip

    # 范围删除：新的权威数据为空 → Garmin 称重被删，手动称重保留
    store.apply_raw(a, "weigh_ins", key, weigh_payload([]))
    assert manual_counts(store, a) == before
    pts = {ds(p.day): p.weight_kg for p in series(world, day, D)}
    assert pts[day.isoformat()] == pytest.approx(70.4)
    assert pts[D.isoformat()] is None

    store.rebuild(a)
    assert manual_counts(store, a) == before
    assert [g(r, "kcal") for r in ns.logs(a, day)] == [pytest.approx(200)]
    assert [g(r, "name") for r in ns.logs(a, D)] == ["面"]
    assert [g(i, "use_count") for i in ns.items(a)] == [1]
    assert g(ns.get_goal(a), "target_kg") == pytest.approx(66.0)
    assert energy(world, day).complete is False
    assert series(world, day, day)[0].weight_kg == pytest.approx(70.4)


def test_rebuild_keeps_manual_weight_at_same_ts_as_garmin(world: World, ns: Any) -> None:
    a, store = world.a.id, world.store
    ts = utc_str(local_dt(TZ_A, D, 7))
    key = f"{(D - timedelta(days=9)).isoformat()}_{D.isoformat()}"
    store.apply_raw(a, "weigh_ins", key, weigh_payload([(ts, 71.0)]))
    ns.add_weight(a, ts, 70.0)
    store.rebuild(a)
    assert series(world, D, D)[0].weight_kg == pytest.approx(70.0)
    assert len(store.query(a, "weigh_in")) == 1  # Garmin 那条也还在（来自 raw）
