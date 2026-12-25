"""weight-fix 的验收测试：趋势线、每周速度、预计达成补充、加权平均缺口、每日反馈
（docs/specs/weight-fix.md 第 2、4、5、6 节，Issue #55）。

只用规格里的公开接口：
- garmin_recovery.metrics.energy.ema(values, alpha=0.25)
- garmin_recovery.report.energy：weight_trend、weight_progress、energy_day
  （energy-simple 删除了第 5 节的新字段和 6.1 的加权平均，见下文对应位置的说明）
手动体重的接口（GET / PATCH / DELETE /api/weight）见 tests/test_weight_fix_api.py，
页面静态检查见 tests/test_weight_fix_ui.py。

数据全部虚构。账号 A 在上海、B 在伦敦，D = 2026-11-20（见 tests/webworld.py）。

假设（规格没写死的地方，见汇报）：
- weight_trend 的 summary 数值可能四舍五入到 3 位小数，比较时留 0.001–0.01 的误差
- "最近 28 天" / "最近 14 天" 是否含今天没写明：用例的数据让两种理解结果相同
- 只有一次称重时 span_days 为 0 或 None 都接受
"""

from __future__ import annotations

import inspect
from collections.abc import Sequence
from datetime import date, timedelta
from typing import Any

import pytest
from deficitworld import (
    TARGET,
    TREND,
    DeficitWorld,
    ago,
    log_intakes,
)
from nutritionworld import (
    energy_mod,
    g,
    garmin_weigh_in,
    morning_utc,
    nutrition_store,
    ref_ema,
    ref_ema_old,
    report_energy,
)
from webworld import TZ_A, TZ_B, D

from garmin_recovery.storage.db import Store

KCAL_PER_KG = 7700


def E() -> Any:
    return energy_mod()


def R() -> Any:
    return report_energy()


# ================================================================ 辅助


class Simple:
    """只有称重数据的库：A（上海）、B（伦敦）。"""

    def __init__(self) -> None:
        self.store = Store(":memory:")
        self.a = int(self.store.add_account("me", "cn", TZ_A))
        self.b = int(self.store.add_account("family", "global", TZ_B))
        self.ns = nutrition_store(self.store)

    def weigh(self, acc: int, day: date, kg: float, tz: str = TZ_A, h: int = 7) -> None:
        self.ns.add_weight(acc, morning_utc(day, tz, h), kg)

    def trend(self, start: date, end: date = D, acc: int | None = None) -> dict[str, Any]:
        out = R().weight_trend(self.store, self.a if acc is None else acc, start, end)
        assert isinstance(out, dict), out
        return out

    def summary(self, days: int, acc: int | None = None) -> dict[str, Any]:
        s = self.trend(D - timedelta(days=days - 1), D, acc)["summary"]
        assert isinstance(s, dict), s
        return s


def lsq_slope(points: Sequence[tuple[date, float]]) -> float:
    """最小二乘斜率（kg/天），x = 日期。"""
    x0 = points[0][0]
    xs = [(d - x0).days for d, _ in points]
    ys = [kg for _, kg in points]
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True)) / sum(
        (x - mx) ** 2 for x in xs
    )


def progress(w: Any, acc: int | None = None, today: date = D) -> dict[str, Any]:
    wp = R().weight_progress(w.store, w.a if acc is None else acc, today)
    assert isinstance(wp, dict), wp
    return wp


def energy(w: Any, day: date = D, today: date | None = D, acc: int | None = None) -> Any:
    return R().energy_day(w.store, w.a if acc is None else acc, day, today=today)


def gf(obj: Any, key: str) -> Any:
    """读 EnergyDay / dict 的字段；字段不存在时让测试失败（而不是报错退出）。"""
    try:
        return g(obj, key)
    except (KeyError, AttributeError):
        pytest.fail(f"缺少字段 {key}")


# ================================================================ 2 趋势线 ema


def test_ema_signature() -> None:
    """规格 2：签名 ema(values: Sequence[float | None], alpha: float = 0.25)。"""
    params = inspect.signature(E().ema).parameters
    assert list(params)[:2] == ["values", "alpha"]
    assert params["alpha"].default == 0.25


def test_ema_docstring_formula_and_reference() -> None:
    """规格 2：docstring 写明公式和参考（指数平滑；The Hacker's Diet）。"""
    doc = inspect.getdoc(E().ema) or ""
    assert "Hacker" in doc
    assert "Δd" in doc or "间隔" in doc


@pytest.mark.parametrize(
    "vals",
    [
        [80.0, 79.0, 81.5, 78.0, 80.2, 79.9, 79.1],
        [None, None, 70.0, 71.0, 69.5, 72.0],
        [65.0] * 20,
        [100.0 - 0.1 * i for i in range(40)],
    ],
)
def test_ema_daily_same_as_old(vals: list[float | None]) -> None:
    """验收：每天称重时结果与旧 ema 完全相同（Δd = 1）。"""
    assert E().ema(vals) == pytest.approx(ref_ema_old(vals))
    assert E().ema(vals, alpha=0.5) == pytest.approx(ref_ema_old(vals, 0.5))


def test_ema_two_day_gap_alpha() -> None:
    """验收：隔 2 天称一次，第二次称重后 α_i = 1 − 0.75² = 0.4375。"""
    out = E().ema([70.0, None, 74.0])
    assert out[0] == pytest.approx(70.0)
    assert out[1] == pytest.approx(70.0)
    assert out[2] == pytest.approx(70.0 + 0.4375 * 4.0)  # 71.75


@pytest.mark.parametrize("gap", [1, 2, 3, 5, 10])
def test_ema_gap_alpha_general(gap: int) -> None:
    """α_i = 1 − (1 − α)^Δd，Δd = 本次与上一次称重相隔的天数；alpha 参数同样生效。"""
    vals: list[float | None] = [60.0] + [None] * (gap - 1) + [62.0]
    assert E().ema(vals)[-1] == pytest.approx(60.0 + (1 - 0.75**gap) * 2.0)
    assert E().ema(vals, alpha=0.5)[-1] == pytest.approx(60.0 + (1 - 0.5**gap) * 2.0)


def test_ema_gap_counted_from_previous_weighing_not_series_start() -> None:
    """Δd 从上一次称重算起：开头的 None 不算间隔。"""
    out = E().ema([None, None, None, 70.0, 72.0])
    assert out[4] == pytest.approx(70.5)  # Δd = 1 → α = 0.25


def test_ema_every_other_day_linear_lag_halved() -> None:
    """验收：线性下降、隔一天称一次、共 10 次称重：第 10 次后新趋势与最新称重之差
    小于旧算法的一半。"""
    vals: list[float | None] = []
    for k in range(10):
        vals.append(80.0 - 0.2 * k)
        if k < 9:
            vals.append(None)
    assert sum(v is not None for v in vals) == 10
    latest = vals[-1]
    assert latest is not None
    new, old = E().ema(vals)[-1], ref_ema_old(vals)[-1]
    assert new is not None and old is not None
    assert abs(new - latest) < 0.5 * abs(old - latest)
    assert new == pytest.approx(ref_ema(vals)[-1])


def test_ema_none_before_first_and_carry_forward() -> None:
    """验收：第一次称重之前为 None；没称重的天沿用前值（不变）。"""
    vals: list[float | None] = [None, None, 70.0, None, None, 73.0, None, None]
    out = E().ema(vals)
    assert out[:2] == [None, None]
    assert out[2] == pytest.approx(70.0)
    assert out[3] == out[4] == pytest.approx(70.0)
    t5 = 70.0 + (1 - 0.75**3) * 3.0
    assert out[5] == pytest.approx(t5)
    assert out[6] == out[7] == pytest.approx(t5)
    assert len(out) == len(vals)


def test_ema_edge_cases() -> None:
    """边界：空序列、全为 None、极长间隔（α → 1，趋势几乎等于新称重）、极端体重。"""
    assert E().ema([]) == []
    assert E().ema([None, None]) == [None, None]
    long_gap: list[float | None] = [80.0] + [None] * 199 + [60.0]
    assert E().ema(long_gap)[-1] == pytest.approx(60.0, abs=1e-6)
    extreme: list[float | None] = [20.0, None, 300.0]
    assert E().ema(extreme)[-1] == pytest.approx(20.0 + 0.4375 * 280.0)


def test_weight_series_trend_uses_gap_corrected_ema() -> None:
    """规格 2：所有用到趋势的地方自动跟着变——weight_trend 的 trend 点按新 ema 计算。"""
    s = Simple()
    weights = {ago(9): 80.0, ago(6): 79.0, ago(5): 79.4, ago(1): 78.0}
    for d, kg in weights.items():
        s.weigh(s.a, d, kg)
    days = [ago(i) for i in range(9, -1, -1)]
    exp = dict(zip(days, ref_ema([weights.get(d) for d in days]), strict=True))
    pts = s.trend(ago(9))["points"]
    for p in pts:
        d = date.fromisoformat(p["day"])
        assert p["trend"] == pytest.approx(exp[d], abs=1e-3), d


# ================================================================ 4 每周速度


@pytest.mark.parametrize("window", [30, 90, 14])
def test_weekly_rate_regression_not_diluted_by_window(window: int) -> None:
    """验收：30 天窗口、只有最近 12 天有称重且线性下降 1 kg/周 → weekly_rate_kg ≈ −1.0
    （误差 0.01 内），不随窗口长度变化。"""
    s = Simple()
    for k in range(12):
        s.weigh(s.a, ago(11 - k), 80.0 - k / 7)
    summ = s.summary(window)
    assert summ["weekly_rate_kg"] == pytest.approx(-1.0, abs=0.01)


def test_weekly_rate_every_other_day() -> None:
    """隔天称重时仍按日期回归：−1 kg/周。"""
    s = Simple()
    for k in range(0, 13, 2):
        s.weigh(s.a, ago(12 - k), 80.0 - k / 7)
    assert s.summary(30)["weekly_rate_kg"] == pytest.approx(-1.0, abs=0.01)


def test_weekly_rate_least_squares_with_noise() -> None:
    """weekly_rate_kg = 窗口内被选用称重对日期的最小二乘斜率 × 7。"""
    s = Simple()
    data = [(ago(20), 81.0), (ago(17), 80.1), (ago(13), 80.6), (ago(9), 79.2), (ago(2), 79.5),
            (ago(0), 78.4)]  # fmt: skip
    for d, kg in data:
        s.weigh(s.a, d, kg)
    assert s.summary(30)["weekly_rate_kg"] == pytest.approx(lsq_slope(data) * 7, abs=0.01)


def test_weekly_rate_one_weighing_none() -> None:
    """验收：窗口内 1 次称重 → None（change_kg 仍可算：窗口内有称重）。"""
    s = Simple()
    s.weigh(s.a, ago(40), 82.0)  # 窗口之外
    s.weigh(s.a, ago(3), 80.0)
    summ = s.summary(30)
    assert summ["weekly_rate_kg"] is None
    assert summ["change_kg"] is not None
    assert summ["latest_kg"] == pytest.approx(80.0)
    assert summ["span_days"] in (0, None)


@pytest.mark.parametrize(("first", "expected"), [(3, None), (4, -0.7)])
def test_weekly_rate_span_threshold(first: int, expected: float | None) -> None:
    """验收：首末称重相隔 3 天 → None；相隔 4 天 → 按斜率（−0.1 kg/天 × 7 = −0.7）。"""
    s = Simple()
    s.weigh(s.a, ago(first), 70.0)
    s.weigh(s.a, D, 70.0 - 0.1 * first)
    summ = s.summary(30)
    if expected is None:
        assert summ["weekly_rate_kg"] is None
    else:
        assert summ["weekly_rate_kg"] == pytest.approx(expected, abs=0.01)
    assert summ["span_days"] == first


def test_weekly_rate_uses_only_selected_weighing() -> None:
    """只用"被选用"的称重（当天本地时间最早一条）：同一天晚些的称重不影响速度。"""
    base, extra = Simple(), Simple()
    for w in (base, extra):
        for k in range(0, 15, 3):
            w.weigh(w.a, ago(14 - k), 80.0 - 0.1 * k)
    extra.weigh(extra.a, ago(5), 95.0, h=21)  # 同一天 21:00，不被选用
    assert extra.summary(30)["weekly_rate_kg"] == pytest.approx(
        base.summary(30)["weekly_rate_kg"], abs=1e-9
    )
    assert base.summary(30)["weekly_rate_kg"] == pytest.approx(-0.7, abs=0.01)


def test_change_kg_from_first_weighing_in_window() -> None:
    """验收：change_kg = 窗口最后一天的趋势 − 窗口内第一次称重那天的趋势
    （不是窗口第一天沿用的旧趋势）。"""
    s = Simple()
    weights = {ago(40): 80.0, ago(20): 78.0, ago(10): 77.5, D: 77.0}
    for d, kg in weights.items():
        s.weigh(s.a, d, kg)
    days = [ago(i) for i in range(40, -1, -1)]
    tr = dict(zip(days, ref_ema([weights.get(d) for d in days]), strict=True))
    t_end, t_first, t_start = tr[D], tr[ago(20)], tr[ago(29)]
    assert t_end is not None and t_first is not None and t_start is not None
    summ = s.summary(30)
    assert summ["change_kg"] == pytest.approx(t_end - t_first, abs=1e-3)
    assert abs((t_end - t_start) - (t_end - t_first)) > 0.1  # 两种口径确实不同
    assert summ["current_trend"] == pytest.approx(t_end, abs=1e-3)


def test_span_days_and_latest_kg() -> None:
    """验收：span_days = 首末称重相隔天数，latest_kg = 窗口内最后一次称重（不是趋势）。"""
    s = Simple()
    s.weigh(s.a, ago(45), 85.0)  # 窗口外
    s.weigh(s.a, ago(25), 82.0)
    s.weigh(s.a, ago(12), 81.0)
    s.weigh(s.a, ago(2), 80.3)
    summ = s.summary(30)
    assert summ["span_days"] == 23
    assert summ["latest_kg"] == pytest.approx(80.3)
    summ7 = s.summary(7)
    assert summ7["latest_kg"] == pytest.approx(80.3)
    assert summ7["weekly_rate_kg"] is None  # 7 天窗口内只有 1 次


def test_weight_window_without_weighings() -> None:
    """验收：窗口内没有称重 → change_kg、weekly_rate_kg、span_days、latest_kg 都为 None；
    趋势值仍沿用窗口之前的称重。"""
    s = Simple()
    s.weigh(s.a, ago(40), 82.0)
    summ = s.summary(30)
    assert summ["change_kg"] is None
    assert summ["weekly_rate_kg"] is None
    assert summ["span_days"] is None
    assert summ["latest_kg"] is None
    assert summ["current_trend"] == pytest.approx(82.0)


def test_weight_trend_no_weights_at_all() -> None:
    """边界：没有任何称重的账号：各字段为 None，不报错。"""
    s = Simple()
    for days in (7, 30, 90):
        summ = s.summary(days)
        for key in ("current_trend", "change_kg", "weekly_rate_kg", "span_days", "latest_kg"):
            assert summ[key] is None, (days, key)


def test_weight_trend_local_day_for_span() -> None:
    """边界（时区）：按账号时区划分"当天"。上海 D 00:30 = UTC D−1 16:30：
    本地首末相隔 4 天 → 有速度；按 UTC 日期只有 3 天会变成 None。"""
    s = Simple()
    s.weigh(s.a, ago(4), 70.0)  # 上海 D−4 07:00
    s.ns.add_weight(s.a, "2026-11-19T16:30:00Z", 69.6)  # 上海 2026-11-20 00:30
    summ = s.summary(30)
    assert summ["span_days"] == 4
    assert summ["weekly_rate_kg"] == pytest.approx(-0.7, abs=0.01)
    pts = {p["day"]: p["value"] for p in s.trend(ago(29))["points"]}
    assert pts[D.isoformat()] == pytest.approx(69.6)


def test_weight_trend_garmin_and_manual_both_used() -> None:
    """Garmin 称重和手动称重都参与回归（按 daily_weights 的选用规则）。"""
    s = Simple()
    garmin_weigh_in(s.store, s.a, morning_utc(ago(8)), 80.0)
    s.weigh(s.a, ago(4), 79.6)
    garmin_weigh_in(s.store, s.a, morning_utc(D), 79.2)
    assert s.summary(30)["weekly_rate_kg"] == pytest.approx(-0.7, abs=0.01)
    assert s.summary(30)["span_days"] == 8


def test_weight_trend_account_isolation() -> None:
    """边界（多账号）：B 的称重不影响 A 的趋势、速度、span、latest。"""
    s = Simple()
    for k in range(0, 13, 2):
        s.weigh(s.a, ago(12 - k), 80.0 - k / 7)
    before = s.summary(30)
    for k in range(20):
        s.weigh(s.b, ago(19 - k), 60.0 + 0.3 * k, TZ_B)
    s.weigh(s.b, D, 120.0, TZ_B, h=6)
    after = s.summary(30)
    assert after == before
    sb = s.summary(30, s.b)
    assert sb["latest_kg"] == pytest.approx(120.0)


# ======================================================== 5 / 6.1（已被 energy-simple 取代）
#
# docs/specs/energy-simple.md 3 / 4.2 删除了 latest_kg 以外的第 5 节字段（weight_rate_kg、
# weight_eta_days 并入主天数，bmr_gap_pct 删除）和 6.1 的加权平均缺口（avg_deficit、
# complete_days、ETA_HALF_LIFE_DAYS）。原来这两节的用例删除；按称重的主天数（28 天窗口、
# 速度 ≥ 0、无目标、已达成、称重不足、多账号）见 tests/test_energy_simple_report.py。


# ================================================================ 6.2 每日反馈


FEEDBACK_KEYS = ("fat_g_today", "eta_gain_days")


def feedback_world(
    past_intake: float | None = 2115.0,
    today_deficit: float | None = 770.0,
    *,
    energy_data: bool = True,
    per_day: float | None = None,
) -> DeficitWorld:
    """A：目标 70.3、每周 0.35 kg；D−30 … D−1 中 i % 3 ≠ 0 的日子摄入 past_intake（不影响速度）；
    今天摄入 = Ĉ − today_deficit（projected_burn）。

    energy-simple 重写（2.3）：eta_gain_days = round(今天缺口 ÷ (7700 × 每天速度), 1)。
    per_day 为 None：只称 3 次（D−20、D−10、今天，75 kg）→ 计划模式，每天速度 = 0.35 ÷ 7 = 0.05
    → 7700 × 0.05 = 385（与原来 A = 385 的数值相同）；per_day 给出：D−60 … D 每天称重、
    每天变化 per_day → 实际模式。"""
    w = DeficitWorld(energy=energy_data)
    ns = w.ns
    if per_day is None:
        for i in (20, 10, 0):
            ns.add_weight(w.a, morning_utc(ago(i)), TREND)
    else:
        for k in range(61):
            ns.add_weight(w.a, morning_utc(ago(60 - k)), TREND + 3 + per_day * k)
    ns.set_goal(w.a, TARGET, 0.35)
    if past_intake is not None:
        log_intakes(ns, w.a, {i: past_intake for i in range(1, 31) if i % 3})
    if today_deficit is not None:
        p = gf(energy(w), "projected_burn")
        assert p is not None
        ns.add_log(w.a, D, "lunch", "today-meal", p - today_deficit)
    return w


def test_feedback_basic_770_385() -> None:
    """验收：今天预计缺口 770 → fat_g_today = 100；energy-simple 重写：计划模式每天速度 0.05 kg
    → eta_gain_days = 770 ÷ (7700 × 0.05) = 2.0（原 ÷ A = 385）。"""
    w = feedback_world()
    e = energy(w)
    assert gf(e, "deficit_today") == pytest.approx(770.0)
    assert progress(w)["mode"] == "plan"
    assert gf(e, "fat_g_today") == 100
    assert gf(e, "eta_gain_days") == pytest.approx(2.0)


def test_feedback_rounding() -> None:
    """fat_g_today = round(缺口 ÷ 7.7)；eta_gain_days = round(缺口 ÷ (7700 × 0.05), 1)。
    缺口 500 → 64.94 → 65；500 ÷ 385 = 1.2987 → 1.3。"""
    w = feedback_world(today_deficit=500.0)
    e = energy(w)
    assert gf(e, "fat_g_today") == 65
    assert gf(e, "eta_gain_days") == pytest.approx(1.3)


def test_feedback_large_deficit() -> None:
    """极端数值：今天什么都没吃（缺口 = Ĉ）。
    deficit-unify 重写：Ĉ = 1900 + (800 ÷ 1900) × 6600 ÷ 13 + 500 ≈ 2613.77（原 P = 2700）。"""
    w = feedback_world(today_deficit=None)
    e = energy(w)
    p = gf(e, "deficit_today")
    assert p == pytest.approx(1900 + (800 / 1900) * (6600 / 13) + 500)
    assert gf(e, "fat_g_today") == round(p / 7.7)
    assert gf(e, "eta_gain_days") == pytest.approx(round(p / 385.0, 1))


@pytest.mark.parametrize("today_deficit", [0.0, -300.0])
def test_feedback_zero_or_negative_deficit(today_deficit: float) -> None:
    """验收：预计缺口为 0 / 负数 → 两个字段都为 null。"""
    e = energy(feedback_world(today_deficit=today_deficit))
    assert gf(e, "deficit_today") == pytest.approx(today_deficit)
    for key in FEEDBACK_KEYS:
        assert gf(e, key) is None, key


def test_feedback_null_deficit() -> None:
    """验收：预计缺口为 null（没有任何消耗数据）→ 两个字段都为 null。"""
    w = DeficitWorld(energy=False)
    w.ns.add_log(w.a, D, "lunch", "meal", 500.0)
    e = energy(w)
    assert gf(e, "deficit_today") is None
    for key in FEEDBACK_KEYS:
        assert gf(e, key) is None, key


@pytest.mark.parametrize("per_day", [0.0, 0.05])
def test_feedback_speed_not_positive(per_day: float) -> None:
    """energy-simple 重写（2.3，取代「A 为 null / ≤ 0」）：实际模式速度 ≤ 0（体重不变或在涨）→
    eta_gain_days 为 null，fat_g_today 照常。"""
    w = feedback_world(per_day=per_day)
    assert progress(w)["mode"] == "actual"
    e = energy(w)
    assert gf(e, "fat_g_today") == 100
    assert gf(e, "eta_gain_days") is None


def test_feedback_uses_actual_speed() -> None:
    """energy-simple 重写（原 test_feedback_uses_weighted_a）：实际模式每天速度 = −v ÷ 7。
    每天 −0.08 kg → eta_gain_days = round(770 ÷ (7700 × 0.08), 1) = 1.3（原按加权平均 A）。"""
    w = feedback_world(per_day=-0.08)
    wp = progress(w)
    assert wp["mode"] == "actual"
    assert wp["rate_kg_per_week"] == pytest.approx(-0.56, abs=1e-6)
    e = energy(w)
    assert gf(e, "eta_gain_days") == pytest.approx(round(770 / (KCAL_PER_KG * 0.08), 1))


def test_feedback_past_days_null() -> None:
    """验收：过去的日子两个字段都为 null（即使那天有正的缺口）；today 为 None 也当作过去。"""
    w = feedback_world()
    past = energy(w, ago(1), today=D)
    assert gf(past, "deficit_today") is not None and gf(past, "deficit_today") > 0
    for key in FEEDBACK_KEYS:
        assert gf(past, key) is None, key
    as_past = energy(w, D, today=None)
    for key in FEEDBACK_KEYS:
        assert gf(as_past, key) is None, key


def test_feedback_isolation() -> None:
    """多账号：B 的饮食不影响 A 的每日反馈。"""
    w = feedback_world()
    before = [gf(energy(w), k) for k in FEEDBACK_KEYS]
    for i in range(1, 31):
        w.ns.add_log(w.b, ago(i), "lunch", f"b-{i}", 500.0)
    w.ns.add_log(w.b, D, "lunch", "b-today", 3000.0)
    assert [gf(energy(w), k) for k in FEEDBACK_KEYS] == before
