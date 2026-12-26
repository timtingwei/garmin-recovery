"""energy-simple：metrics/energy.py 的纯函数（docs/specs/energy-simple.md 1.2、1.3、2、3、4.1）。

- correction(intakes, burns, weigh_ins) -> (c, 原因, 明细)
  原因按顺序：insufficient_logs → insufficient_weigh_ins → insufficient_span → no_watch_data
- eta_by_weight(remaining_kg, weigh_ins, plan_rate_kg) -> (天数, 原因, 模式)
- 删除 calibration、eta_days；bmr_mifflin 保留；projected_burn_today 签名不变

数据全部虚构。
"""

from __future__ import annotations

import inspect
import math
from typing import Any

import pytest
from simpleworld import DETAIL_KEYS, KCAL_PER_KG, lsq_slope, metrics


def M() -> Any:
    return metrics()


def line(
    n: int, step: int = 1, kg0: float = 90.0, per_day: float = -0.05
) -> list[tuple[int, float]]:
    """n 次称重，每 step 天一次，体重每天变化 per_day。"""
    return [(j * step, kg0 + per_day * j * step) for j in range(n)]


def corr(intakes: list[float], burns: list[float], weigh_ins: list[tuple[int, float]]) -> Any:
    out = M().correction(intakes, burns, weigh_ins)
    assert isinstance(out, tuple) and len(out) == 3, out
    c, reason, detail = out
    assert isinstance(detail, dict), detail
    assert set(detail) >= DETAIL_KEYS, set(detail)
    return c, reason, detail


OK_INTAKES = [1800.0] * 20
OK_BURNS = [2000.0] * 20
OK_WEIGH = line(10, 2)  # 10 次，相隔 18 天，每天 −0.05


# ================================================================ correction：接口


def test_correction_signature() -> None:
    params = list(inspect.signature(M().correction).parameters)
    assert params == ["intakes", "burns", "weigh_ins"]


def test_old_functions_removed_and_kept() -> None:
    """规格 3 / 4.1：calibration、eta_days 删除；bmr_mifflin 保留（不再被调用）；
    projected_burn_today 签名不变。"""
    m = M()
    assert not hasattr(m, "calibration")
    assert not hasattr(m, "eta_days")
    assert callable(m.bmr_mifflin)
    params = list(inspect.signature(m.projected_burn_today).parameters)
    assert params == ["s_prime", "bmr", "fraction", "exercise", "avg_nonex_active", "k"]


@pytest.mark.parametrize("name", ["correction", "eta_by_weight"])
def test_docstrings_document_formulas(name: str) -> None:
    """AGENTS.md：指标算法在 docstring 写明公式。"""
    doc = inspect.getdoc(getattr(M(), name)) or ""
    assert len(doc) >= 20 and "=" in doc, name


def test_correction_docstring_constants() -> None:
    doc = (inspect.getdoc(M().correction) or "").replace(",", "")
    assert "7700" in doc
    assert "0.7" in doc and "1.3" in doc


# ================================================================ correction：公式（1.3）


def test_correction_spec_example() -> None:
    """验收例（虚构）：Ī = 1800，b = −0.05 kg/天（每周 −0.35），W̄ = 2000 → T = 2185，c = 1.0925。"""
    c, reason, d = corr(OK_INTAKES, OK_BURNS, OK_WEIGH)
    assert reason is None
    assert c == pytest.approx(1.0925, abs=1e-6)
    assert d["avg_intake"] == pytest.approx(1800.0)
    assert d["intake_days"] == 20
    assert d["rate_kg_per_day"] == pytest.approx(-0.05, abs=1e-9)
    assert d["implied_burn"] == pytest.approx(2185.0, abs=1e-6)
    assert d["avg_watch"] == pytest.approx(2000.0)
    assert d["watch_days"] == 20
    assert d["raw_ratio"] == pytest.approx(1.0925, abs=1e-6)
    assert d["clamped"] is False


def test_correction_uses_regression_not_endpoints() -> None:
    """1.3：b 是有效称重对日期的最小二乘斜率，不是首末相减。"""
    # 最后一次称重明显回弹：回归 −0.036 kg/天，首末相减只有 −0.030（#64：原数据两者只差 0.0005）
    weigh = [(0, 90.0), (5, 89.0), (10, 88.6), (15, 88.4), (20, 89.4)]
    b = lsq_slope(weigh)
    endpoints = (89.4 - 90.0) / 20
    assert abs(b - endpoints) > 0.005  # 数据集确实能区分两种做法
    c, reason, d = corr(OK_INTAKES, OK_BURNS, weigh)
    assert reason is None
    assert d["rate_kg_per_day"] == pytest.approx(b, abs=1e-9)
    assert d["implied_burn"] == pytest.approx(1800 - b * KCAL_PER_KG, abs=1e-6)
    assert c == pytest.approx((1800 - b * KCAL_PER_KG) / 2000, abs=1e-9)


def test_correction_averages_are_plain_means() -> None:
    """Ī、W̄ 是各自列表的平均（列表长度可以不同：W 为 None 的日子不进 burns）。"""
    intakes = [1500.0, 2100.0] * 8  # 16 天，平均 1800
    burns = [1900.0, 2100.0, 2000.0] * 5  # 15 天，平均 2000
    c, reason, d = corr(intakes, burns, OK_WEIGH)
    assert reason is None
    assert (d["intake_days"], d["watch_days"]) == (16, 15)
    assert d["avg_intake"] == pytest.approx(1800.0)
    assert d["avg_watch"] == pytest.approx(2000.0)
    assert c == pytest.approx(1.0925, abs=1e-6)


def test_correction_weight_gain_lowers_c() -> None:
    """体重在涨：b > 0 → T < Ī。Ī = 2000、b = +0.02 → T = 1846，W̄ = 2000 → c = 0.923。"""
    c, reason, d = corr([2000.0] * 14, [2000.0] * 14, line(5, 5, 80.0, 0.02))
    assert reason is None
    assert d["implied_burn"] == pytest.approx(2000 - 0.02 * KCAL_PER_KG, abs=1e-6)
    assert c == pytest.approx(0.923, abs=1e-6)


@pytest.mark.parametrize(
    ("intake", "expected", "clamped"),
    [(3000.0, 1.30, True), (1000.0, 0.70, True), (2600.0, 1.30, False), (1400.0, 0.70, False)],
)
def test_correction_clamp(intake: float, expected: float, clamped: bool) -> None:
    """验收「T ÷ W̄ = 1.5 → c = 1.30，clamped = true；0.5 → 0.70」。体重不变（b = 0）→ T = Ī。
    正好 1.30 / 0.70 时 c 等于该值（是否算 clamped 规格没写，见汇报，这里不判断）。"""
    c, reason, d = corr([intake] * 14, [2000.0] * 14, line(4, 5, 80.0, 0.0))
    assert reason is None
    assert c == pytest.approx(expected, abs=1e-9)
    assert d["raw_ratio"] == pytest.approx(intake / 2000, abs=1e-9)
    if clamped:
        assert d["clamped"] is True


def test_correction_extreme_values_clamped() -> None:
    """极端数值：W̄ 很小、Ī 很大 → 1.30；Ī 为 0 且体重在涨 → T 为负 → 0.70。"""
    c, reason, d = corr([20000.0] * 14, [50.0] * 14, line(4, 5, 80.0, 0.0))
    assert (c, reason, d["clamped"]) == (pytest.approx(1.30), None, True)
    c, reason, d = corr([0.0] * 14, [2000.0] * 14, line(4, 5, 80.0, 0.1))
    assert (c, reason, d["clamped"]) == (pytest.approx(0.70), None, True)
    assert d["implied_burn"] < 0


# ================================================================ correction：启用条件（1.2）


@pytest.mark.parametrize(("n", "reason"), [(13, "insufficient_logs"), (14, None)])
def test_correction_logged_days_threshold(n: int, reason: str | None) -> None:
    """验收「记全 13 天 → insufficient_logs；14 天 → 可启用」。"""
    c, got, d = corr([1800.0] * n, OK_BURNS, OK_WEIGH)
    assert got == reason
    assert d["intake_days"] == n
    if reason:
        assert c == 1.0
    else:
        assert c == pytest.approx(1.0925, abs=1e-6)


@pytest.mark.parametrize(
    ("weigh", "reason"),
    [
        (line(3, 7), "insufficient_weigh_ins"),  # 3 次，相隔 14 天
        ([(0, 90.0), (4, 89.8), (9, 89.55), (13, 89.35)], "insufficient_span"),  # 4 次，相隔 13 天
        ([(0, 90.0), (4, 89.8), (9, 89.55), (14, 89.3)], None),  # 4 次，相隔 14 天
    ],
)
def test_correction_weigh_in_thresholds(weigh: list[tuple[int, float]], reason: str | None) -> None:
    """验收「有效称重 3 次 → insufficient_weigh_ins；首末相隔 13 天 → insufficient_span」。"""
    c, got, _ = corr(OK_INTAKES, OK_BURNS, weigh)
    assert got == reason
    if reason:
        assert c == 1.0
    else:
        assert c == pytest.approx((1800 - lsq_slope(weigh) * KCAL_PER_KG) / 2000, abs=1e-9)


@pytest.mark.parametrize(
    ("intakes", "burns", "weigh", "reason"),
    [
        ([1800.0] * 5, [], [(0, 90.0)], "insufficient_logs"),
        (OK_INTAKES, [], line(3, 2), "insufficient_weigh_ins"),
        (OK_INTAKES, [], line(4, 2), "insufficient_span"),
        (OK_INTAKES, [], OK_WEIGH, "no_watch_data"),
    ],
)
def test_correction_reason_order(
    intakes: list[float], burns: list[float], weigh: list[tuple[int, float]], reason: str
) -> None:
    """4.1：原因按 insufficient_logs → insufficient_weigh_ins → insufficient_span → no_watch_data
    的顺序判断（同时不满足多条时报最前面的一条）。"""
    c, got, _ = corr(intakes, burns, weigh)
    assert (c, got) == (1.0, reason)


@pytest.mark.parametrize("burns", [[], [0.0] * 14, [100.0, -300.0] * 7])
def test_correction_no_watch_data(burns: list[float]) -> None:
    """验收「W̄ 没有数据 → c = 1，no_watch_data」；W̄ ≤ 0 同样（1.3）。"""
    c, reason, d = corr(OK_INTAKES, burns, OK_WEIGH)
    assert (c, reason) == (1.0, "no_watch_data")
    assert d["watch_days"] == len(burns)
    if not burns:
        assert d["avg_watch"] is None
        assert d["raw_ratio"] is None


def test_correction_empty_input() -> None:
    """边界（空数据）：三个列表都为空 → c = 1、insufficient_logs；不可算的项为 None。"""
    c, reason, d = corr([], [], [])
    assert (c, reason) == (1.0, "insufficient_logs")
    assert d["intake_days"] == 0
    assert d["watch_days"] == 0
    for key in ("avg_intake", "avg_watch", "raw_ratio"):
        assert d[key] is None, key


def test_correction_c_is_float() -> None:
    c, _, _ = corr(OK_INTAKES, OK_BURNS, OK_WEIGH)
    assert isinstance(c, float)
    c, _, _ = corr([], [], [])
    assert isinstance(c, (int, float)) and c == 1


# ================================================================ eta_by_weight（2.1、2.2、2.3）


def eta(remaining: float | None, weigh: list[tuple[int, float]], plan: float = 0.5) -> Any:
    out = M().eta_by_weight(remaining, weigh, plan)
    assert isinstance(out, tuple) and len(out) == 3, out
    return out


def test_eta_by_weight_signature() -> None:
    params = list(inspect.signature(M().eta_by_weight).parameters)
    assert params == ["remaining_kg", "weigh_ins", "plan_rate_kg"]


def test_eta_actual_mode() -> None:
    """验收「称重 ≥ 4 次且相隔 ≥ 14 天 → mode = actual，天数 = ceil(R ÷ (−v ÷ 7))」：
    每天 −0.1 kg（v = −0.7 kg/周），R = 4.03 → ceil(40.3) = 41。"""
    days, reason, mode = eta(4.03, line(5, 5, 80.0, -0.1))
    assert (days, reason, mode) == (41, None, "actual")
    assert isinstance(days, int)


def test_eta_actual_uses_regression() -> None:
    """2.1：v 是回归速度（不是首末相减）。"""
    weigh = [(0, 80.4), (4, 79.7), (9, 79.9), (15, 79.0), (20, 79.3)]
    b = lsq_slope(weigh)
    days, reason, mode = eta(3.3, weigh)
    assert (reason, mode) == (None, "actual")
    assert days == math.ceil(round(3.3 / -b, 9))


@pytest.mark.parametrize(
    "weigh",
    [[], [(0, 80.0)], line(3, 7, 80.0, -0.1), [(0, 80.0), (4, 79.6), (9, 79.1), (13, 78.7)]],
)
def test_eta_plan_mode(weigh: list[tuple[int, float]]) -> None:
    """验收「否则 mode = plan，天数 = ceil(R ÷ (每周目标 ÷ 7))，reason = plan」：
    没有称重 / 1 次 / 3 次 / 4 次但相隔 13 天。R = 4.03、每周 0.5 → ceil(56.42) = 57。"""
    assert eta(4.03, weigh, 0.5) == (57, "plan", "plan")


def test_eta_span_14_is_actual() -> None:
    weigh = [(0, 80.0), (4, 79.6), (9, 79.1), (14, 78.6)]  # 每天 −0.1
    days, reason, mode = eta(4.03, weigh)
    assert (reason, mode) == (None, "actual")
    assert days == math.ceil(round(4.03 / -lsq_slope(weigh), 9))


@pytest.mark.parametrize("per_day", [0.0, 0.05])
def test_eta_not_losing(per_day: float) -> None:
    """验收「v ≥ 0 → days = None，reason = not_losing」（实际模式）。"""
    assert eta(4.0, line(5, 5, 80.0, per_day)) == (None, "not_losing", "actual")


def test_eta_no_goal() -> None:
    """2.3：没有目标（remaining 为 None）→ no_goal（同现在），天数 None。"""
    days, reason, _ = eta(None, line(5, 5, 80.0, -0.1))
    assert (days, reason) == (None, "no_goal")
    days, reason, _ = eta(None, [])
    assert (days, reason) == (None, "no_goal")


@pytest.mark.parametrize("remaining", [0.0, -1.5])
def test_eta_goal_reached(remaining: float) -> None:
    """2.3：R ≤ 0 → goal_reached，天数 0（同现在），两种模式都一样。"""
    for weigh in (line(5, 5, 80.0, -0.1), [], line(5, 5, 80.0, 0.1)):
        days, reason, _ = eta(remaining, weigh)
        assert (days, reason) == (0, "goal_reached")


def test_eta_extreme_slow_loss_still_int() -> None:
    """极端数值：每天只降 0.0001 kg → 天数很大但仍是 int（日期是否超范围由 report 层处理）。"""
    days, reason, mode = eta(10.03, line(5, 5, 80.0, -0.0001))
    assert (reason, mode) == (None, "actual")
    assert isinstance(days, int)
    assert days == pytest.approx(10.03 / 0.0001, rel=1e-3)


def test_eta_extreme_fast_loss_one_day() -> None:
    days, _, mode = eta(0.01, line(5, 5, 80.0, -0.5))
    assert (days, mode) == (1, "actual")


def test_eta_plan_rate_other_values() -> None:
    """每周 0.25 kg：R = 2.03 → ceil(2.03 × 28) = ceil(56.84) = 57。"""
    assert eta(2.03, [], 0.25) == (57, "plan", "plan")
