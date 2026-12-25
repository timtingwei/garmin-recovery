"""weight-fix 的验收测试：趋势线、每周速度、预计达成补充、加权平均缺口、每日反馈
（docs/specs/weight-fix.md 第 2、4、5、6 节，Issue #55）。

只用规格里的公开接口：
- garmin_recovery.metrics.energy.ema(values, alpha=0.25)
- garmin_recovery.report.energy：weight_trend、weight_progress、energy_day、eta_trend、
  常量 ETA_HALF_LIFE_DAYS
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
import math
from collections.abc import Sequence
from datetime import date, timedelta
from typing import Any

import pytest
from deficitworld import (
    PROGRESS_INTAKES,
    TARGET,
    TREND,
    DeficitWorld,
    ago,
    eta_weight,
    log_intakes,
    ref_avg,
    ref_days,
    setup_progress,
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
from streakworld import StreakWorld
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


# ================================================================ 5 预计达成补充


NEW_PROGRESS_KEYS = ("latest_kg", "weight_rate_kg", "weight_eta_days", "bmr_gap_pct")


def linear_world(target: float | None = 70.25, start: float = 80.0, per_day: float = -0.1,
                 first: int = 60) -> DeficitWorld:  # fmt: skip
    """A：D − first … D 每天本地 07:00 称重，从 start 每天变化 per_day；目标 target、0.5 kg/周。"""
    w = DeficitWorld()
    for k in range(first + 1):
        w.ns.add_weight(w.a, morning_utc(ago(first - k)), start + per_day * k)
    w.ns.set_goal(w.a, target, 0.5)
    return w


def test_progress_new_keys_present() -> None:
    w = linear_world()
    wp = progress(w)
    assert set(wp) >= set(NEW_PROGRESS_KEYS)


def test_progress_latest_rate_and_weight_eta() -> None:
    """验收：weight_rate_kg = 最近 28 天被选用称重的回归斜率 × 7；
    weight_eta_days = ceil((latest_kg − 目标) ÷ (−weight_rate_kg / 7))。
    每天 −0.1 kg → −0.7 kg/周；latest = 74.0，目标 70.25 → ceil(37.5) = 38。"""
    w = linear_world()
    wp = progress(w)
    assert wp["latest_kg"] == pytest.approx(74.0)
    assert wp["weight_rate_kg"] == pytest.approx(-0.7, abs=0.01)
    assert wp["weight_eta_days"] == 38
    # 主数字仍按热量缺口口径（这里没有饮食记录）
    assert wp["days"] is None


def test_progress_weight_rate_ignores_older_than_28_days() -> None:
    """weight_rate_kg 只看最近 28 天：更早的称重（这里高 10 kg）不影响斜率。"""
    w = DeficitWorld()
    for i in range(60, 34, -1):
        w.ns.add_weight(w.a, morning_utc(ago(i)), 90.0)
    for k in range(26):
        w.ns.add_weight(w.a, morning_utc(ago(25 - k)), 80.0 - 0.1 * k)
    w.ns.set_goal(w.a, 70.0, 0.5)
    wp = progress(w)
    assert wp["weight_rate_kg"] == pytest.approx(-0.7, abs=0.01)
    assert wp["latest_kg"] == pytest.approx(77.5)


def test_progress_latest_is_selected_weighing() -> None:
    """latest_kg = 最近一次被选用的称重：今天晚些的称重不被选用。"""
    w = linear_world()
    w.ns.add_weight(w.a, morning_utc(D, h=20), 90.0)
    assert progress(w)["latest_kg"] == pytest.approx(74.0)


@pytest.mark.parametrize("per_day", [0.0, 0.1])
def test_progress_weight_eta_null_when_not_losing(per_day: float) -> None:
    """验收：速度 ≥ 0 → weight_eta_days = null。"""
    w = linear_world(start=74.0, per_day=per_day)
    wp = progress(w)
    assert wp["weight_rate_kg"] == pytest.approx(per_day * 7, abs=0.01)
    assert wp["weight_eta_days"] is None


def test_progress_weight_eta_null_without_target() -> None:
    """验收：无目标 → weight_eta_days = null（速度仍然计算）。"""
    w = linear_world(target=None)
    wp = progress(w)
    assert wp["weight_rate_kg"] == pytest.approx(-0.7, abs=0.01)
    assert wp["weight_eta_days"] is None


@pytest.mark.parametrize("target", [74.0, 73.5])
def test_progress_weight_eta_null_when_reached(target: float) -> None:
    """验收：已达成 → weight_eta_days = null。体重每天 −0.1 kg 到 73.0（趋势 ≈ 73.3），
    目标高于最新称重和趋势。"""
    w = linear_world(target=target, start=79.0)
    wp = progress(w)
    assert wp["latest_kg"] == pytest.approx(73.0)
    assert wp["trend_kg"] < target
    assert wp["weight_rate_kg"] == pytest.approx(-0.7, abs=0.01)
    assert wp["weight_eta_days"] is None


def test_progress_weight_rate_null_with_too_few_weighings() -> None:
    """规则同第 4 节：28 天内少于 2 次或首末相隔 < 4 天 →
    weight_rate_kg、weight_eta_days 为 null。"""
    w = DeficitWorld()
    w.ns.add_weight(w.a, morning_utc(ago(50)), 80.0)
    w.ns.add_weight(w.a, morning_utc(ago(3)), 79.0)
    w.ns.add_weight(w.a, morning_utc(D), 78.0)
    w.ns.set_goal(w.a, 70.0, 0.5)
    wp = progress(w)
    assert wp["latest_kg"] == pytest.approx(78.0)
    assert wp["weight_rate_kg"] is None
    assert wp["weight_eta_days"] is None


def test_progress_no_weights_new_fields_null() -> None:
    """边界：没有任何称重的账号：各新字段为 null，不报错（DeficitWorld 的 B 没有称重）。"""
    w = DeficitWorld()
    w.ns.set_goal(w.b, 55.0, 0.5)
    wp = progress(w, w.b)
    for key in NEW_PROGRESS_KEYS:
        assert wp[key] is None, key


def test_progress_new_fields_isolated() -> None:
    """边界（多账号）：B 的称重不影响 A 的 latest / 速度 / 预计天数。"""
    w = linear_world()
    before = {k: progress(w)[k] for k in NEW_PROGRESS_KEYS}
    for k in range(30):
        w.ns.add_weight(w.b, morning_utc(ago(29 - k), TZ_B), 60.0 + 0.2 * k)
    w.ns.add_weight(w.b, morning_utc(D, TZ_B, h=6), 150.0)
    after = {k: progress(w)[k] for k in NEW_PROGRESS_KEYS}
    assert after == before
    assert progress(w, w.b)["latest_kg"] == pytest.approx(150.0)


# ---------------------------------------------------------------- bmr_gap_pct


def test_bmr_gap_pct_formula_lower_than_garmin() -> None:
    """验收：bmr_gap_pct = 最近 14 天平均 (F − b_ref) ÷ b_ref × 100，四舍五入取整。
    A：175 cm、1990 年生、男，60 kg → F = 1518.75；Garmin bmr 1800 →
    (1518.75 − 1800) ÷ 1800 × 100 = −15.625 → −16。"""
    w = StreakWorld()
    w.weights(w.a, TZ_A, 60, 0, 60.0)
    assert progress(w)["bmr_gap_pct"] == -16


def test_bmr_gap_pct_small_gap() -> None:
    """80 kg → F = 1718.75 → −4.51 → −5（B：60 kg 女 → F = 1240.25，Garmin 1300 → −4.60 → −5）。"""
    w = StreakWorld()
    w.a_formula()
    assert progress(w)["bmr_gap_pct"] == -5
    assert progress(w, w.b)["bmr_gap_pct"] == -5


def test_bmr_gap_pct_skips_days_without_formula() -> None:
    """验收：缺资料（公式不可算）的日子不计入：只有最近 6 天有称重（有趋势），
    更早的日子没有公式值，结果仍是 −16（而不是被稀释）。"""
    w = StreakWorld()
    w.weights(w.a, TZ_A, 5, 0, 60.0)
    assert progress(w)["bmr_gap_pct"] == -16


def test_bmr_gap_pct_null_without_profile_or_weight() -> None:
    """验收：无法计算为 null。没有称重（StreakWorld A 默认没有称重）→ null；
    资料没有身高（DeficitWorld A）→ 公式不可算 → null。"""
    w = StreakWorld()
    assert progress(w)["bmr_gap_pct"] is None
    dw = DeficitWorld()
    for i in range(30, -1, -1):
        dw.ns.add_weight(dw.a, morning_utc(ago(i)), 75.0)
    assert progress(dw)["bmr_gap_pct"] is None


def test_bmr_gap_pct_isolation() -> None:
    """多账号：B 的称重不影响 A 的 bmr_gap_pct（A 没有称重 → null）。"""
    w = StreakWorld()
    assert progress(w, w.b)["bmr_gap_pct"] == -5
    assert progress(w)["bmr_gap_pct"] is None


# ================================================================ 6.1 加权平均缺口


# 缺口都是 500。每 7 天空一天（并且 D−10 没有消耗数据、D−12 没记全），连续完整日都 < 14 天，
# 校准不启用（k = 1），这样缺口只取决于摄入。
EVEN = {i: 2000.0 for i in range(1, 31) if i % 7 and i not in (10, 12)}


def test_half_life_constant() -> None:
    """规格 6.1：常量 ETA_HALF_LIFE_DAYS = 7 放在 report/energy.py。"""
    assert R().ETA_HALF_LIFE_DAYS == 7


def test_weighted_avg_all_equal() -> None:
    """验收：30 天缺口全部相同时 A 等于该值；主 days = ceil((趋势 − 目标) × 7700 ÷ A)。"""
    dw = DeficitWorld()
    setup_progress(dw, EVEN)
    wp = progress(dw)
    assert wp["complete_days"] == len(EVEN)
    assert wp["avg_deficit"] == pytest.approx(500.0)
    assert wp["days"] == math.ceil((TREND - TARGET) * KCAL_PER_KG / 500.0) == 73


def test_weighted_avg_yesterday_shift() -> None:
    """验收：只有昨天缺口不同时，A 偏向昨天的幅度 = w(1) ÷ Σw（Σ 只含计入的日子）。"""
    dw = DeficitWorld()
    setup_progress(dw, {**EVEN, 1: 1000.0})  # 昨天缺口 1500，其余 500
    wp = progress(dw)
    total = sum(eta_weight(i) for i in EVEN)
    assert wp["avg_deficit"] == pytest.approx(500.0 + 1000.0 * eta_weight(1) / total)
    assert wp["days"] == math.ceil((TREND - TARGET) * KCAL_PER_KG / wp["avg_deficit"])


def test_weighted_avg_main_days_formula() -> None:
    """验收：主 days = ceil((趋势 − 目标) × 7700 ÷ A)，A 为 6.1 的加权平均（缺口各不相同）。"""
    dw = DeficitWorld()
    setup_progress(dw)
    wp = progress(dw)
    a = ref_avg(PROGRESS_INTAKES, 0)
    assert a is not None
    assert wp["avg_deficit"] == pytest.approx(a)
    assert wp["avg_deficit"] != pytest.approx(500.0)  # 等权平均是 500
    assert (
        wp["days"] == math.ceil((TREND - TARGET) * KCAL_PER_KG / a) == ref_days(PROGRESS_INTAKES, 0)
    )
    assert wp["eta"] == (D + timedelta(days=wp["days"])).isoformat()


def test_weighted_avg_recent_week_dominates() -> None:
    """规格 6.1：半衰期 7 天，最近 7 天的权重合计约占一半（30 天全完整时约 53%）。
    这里最近 7 天（计入的 6 天）缺口 1000、更早 0 → A ÷ 1000 = Σ_{近 7 天} w ÷ Σ w。"""
    dw = DeficitWorld()
    intakes = {i: (1500.0 if i <= 7 else 2500.0) for i in EVEN}
    setup_progress(dw, intakes)
    ratio = sum(eta_weight(i) for i in EVEN if i <= 7) / sum(eta_weight(i) for i in EVEN)
    assert 0.5 < ratio < 0.6
    assert progress(dw)["avg_deficit"] == pytest.approx(1000.0 * ratio)


def test_weighted_avg_overeat_between_7_and_30_day_equal() -> None:
    """验收：同样一天"吃超"，加权平均下预计天数的增加小于 7 天等权平均、大于 30 天等权平均。"""
    base_w = DeficitWorld()
    setup_progress(base_w, EVEN)
    base = progress(base_w)["days"]
    over = {**EVEN, 1: 4000.0}  # 昨天缺口 −1500
    w = DeficitWorld()
    setup_progress(w, over)
    days = progress(w)["days"]
    rem = (TREND - TARGET) * KCAL_PER_KG
    defs = {i: 2500.0 - kcal for i, kcal in over.items()}
    eq7 = sum(v for i, v in defs.items() if i <= 7) / sum(1 for i in defs if i <= 7)
    eq30 = sum(defs.values()) / len(defs)
    inc7 = math.ceil(rem / eq7) - base
    inc30 = math.ceil(rem / eq30) - base
    assert base == 73
    assert inc30 < days - base < inc7
    assert (
        days - base
        == math.ceil(rem / (500.0 - 2000.0 * eta_weight(1) / sum(eta_weight(i) for i in EVEN)))
        - base
    )


def test_weighted_avg_excludes_incomplete_and_no_burn_days() -> None:
    """验收：不完整或没有消耗数据的日子不计入分子也不计入分母。
    setup_progress 带了 D−10（没有消耗数据，摄入 0）和 D−12（标了没记全，摄入 500）：
    结果应与完全没有这两天记录的数据集相同。"""
    with_noise = DeficitWorld()
    setup_progress(with_noise)
    clean = DeficitWorld()
    ns = clean.ns
    for i in range(60, -1, -1):
        ns.add_weight(clean.a, morning_utc(ago(i)), TREND)
    log_intakes(ns, clean.a, PROGRESS_INTAKES)
    ns.set_goal(clean.a, TARGET, 0.5)
    a, b = progress(with_noise), progress(clean)
    assert a["complete_days"] == b["complete_days"] == 10
    assert a["avg_deficit"] == pytest.approx(b["avg_deficit"])
    assert a["days"] == b["days"]


@pytest.mark.parametrize(("n", "reason"), [(6, "insufficient_days"), (7, None)])
def test_weighted_avg_min_complete_days(n: int, reason: str | None) -> None:
    """验收：complete_days < 7 → insufficient_days（规则不变）。"""
    intakes = dict(list(PROGRESS_INTAKES.items())[:n])
    dw = DeficitWorld()
    setup_progress(dw, intakes)
    wp = progress(dw)
    assert wp["complete_days"] == n
    assert wp["reason"] == reason
    assert wp["days"] == ref_days(intakes, 0)


def test_weighted_avg_history_delta_and_eta_trend_share_a() -> None:
    """验收：history、delta_vs_yesterday、eta_trend 用同一个 A（每天以那天为"今天"加权）。"""
    intakes = {**PROGRESS_INTAKES, 1: 1000.0, 31: 0.0, 35: 2000.0, 40: 1800.0}
    dw = DeficitWorld()
    setup_progress(dw, intakes)
    wp = progress(dw)
    expected = [ref_days(intakes, i) for i in range(29, -1, -1)]
    assert [h["days"] for h in wp["history"]] == expected
    assert wp["days"] == expected[-1]
    assert expected[-2] is not None and expected[-1] is not None
    assert wp["delta_vs_yesterday"] == expected[-2] - expected[-1]
    pts = R().eta_trend(dw.store, dw.a, ago(29), D)["points"]
    assert [p["value"] for p in pts] == expected


# ================================================================ 6.2 每日反馈


FEEDBACK_KEYS = ("fat_g_today", "eta_gain_days")


def feedback_world(past_intake: float | None = 2115.0, today_deficit: float | None = 770.0,
                   *, energy_data: bool = True) -> DeficitWorld:  # fmt: skip
    """A：体重恒 75、目标 70.3；D−30 … D−1 中 i % 3 ≠ 0 的日子摄入 past_intake（消耗 2500 →
    缺口 2500 − past_intake；不连续，校准 k = 1）；
    今天摄入 = Ĉ − today_deficit（projected_burn）。"""
    w = DeficitWorld(energy=energy_data)
    ns = w.ns
    for i in range(60, -1, -1):
        ns.add_weight(w.a, morning_utc(ago(i)), TREND)
    ns.set_goal(w.a, TARGET, 0.5)
    if past_intake is not None:
        log_intakes(ns, w.a, {i: past_intake for i in range(1, 31) if i % 3})
    if today_deficit is not None:
        p = gf(energy(w), "projected_burn")
        assert p is not None
        ns.add_log(w.a, D, "lunch", "today-meal", p - today_deficit)
    return w


def test_feedback_basic_770_385() -> None:
    """验收：今天预计缺口 770 → fat_g_today = 100；A = 385 → eta_gain_days = 2.0。"""
    w = feedback_world()
    e = energy(w)
    assert gf(e, "deficit_today") == pytest.approx(770.0)
    assert progress(w)["avg_deficit"] == pytest.approx(385.0)
    assert gf(e, "fat_g_today") == 100
    assert gf(e, "eta_gain_days") == pytest.approx(2.0)


def test_feedback_rounding() -> None:
    """fat_g_today = round(缺口 ÷ 7.7)；eta_gain_days = round(缺口 ÷ A, 1)。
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


def test_feedback_a_null() -> None:
    """验收：A 为 null（过去没有完整日）→ eta_gain_days 为 null，fat_g_today 照常。"""
    w = feedback_world(past_intake=None)
    assert progress(w)["avg_deficit"] is None
    e = energy(w)
    assert gf(e, "fat_g_today") == 100
    assert gf(e, "eta_gain_days") is None


@pytest.mark.parametrize("past_intake", [2500.0, 2600.0])
def test_feedback_a_not_positive(past_intake: float) -> None:
    """验收：A ≤ 0（过去平均没有缺口）→ eta_gain_days 为 null，fat_g_today 照常。"""
    w = feedback_world(past_intake=past_intake)
    assert progress(w)["avg_deficit"] == pytest.approx(2500.0 - past_intake)
    e = energy(w)
    assert gf(e, "fat_g_today") == 100
    assert gf(e, "eta_gain_days") is None


def test_feedback_uses_weighted_a() -> None:
    """eta_gain_days 的 A 与 avg_deficit 相同（加权平均）：缺口各不相同的数据集。"""
    w = DeficitWorld()
    setup_progress(w)  # 今天摄入 100
    e = energy(w)
    a = ref_avg(PROGRESS_INTAKES, 0)
    dt = gf(e, "deficit_today")
    assert a is not None and dt is not None and dt > 0
    assert gf(e, "eta_gain_days") == pytest.approx(round(dt / a, 1))
    assert gf(e, "fat_g_today") == round(dt / 7.7)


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
