"""metrics/energy.py 纯函数的验收测试（docs/specs/nutrition-weight.md「减重分析」）。

- ema(values, alpha=0.25)：trend_t = trend_{t−1} + α_t (w_t − trend_{t−1})；None 沿用前值；
  第一次称重之前为 None。weight-fix（docs/specs/weight-fix.md 第 2 节）起
  α_t = 1 − (1 − α)^Δd，Δd = 与上一次称重相隔的天数（每天都称时 α_t = α）
- calibration(intakes, burns, trend_kg, complete, min_days=14) -> (k, reason)：
  intakes/burns/complete 共 28 项，trend_kg 29 项（trend_kg[0] = 窗口开始前一天）
- budget(burn, exercise, usual_exercise, k, weekly_rate_kg, eat_back_pct, sex)
  -> (Q, Q₀, floor_applied)；sex 使用 profile 表里 Garmin 的取值 "MALE" / "FEMALE"
  （docs/specs/deficit-unify.md 第 2 节取代了 suggested_intake；burn = 校准后全天消耗 C = k × 消耗，
  下面的用例把原来的 k × avg_burn 直接作为 C 传入，运动为 0）
"""

from __future__ import annotations

import inspect
from typing import Any

import pytest
from nutritionworld import KCAL_PER_KG, energy_mod, ref_ema

N = 28
LOSS = 500 / KCAL_PER_KG  # 每天 500 kcal 缺口对应的体重下降


def E() -> Any:
    return energy_mod()


# ================================================================ ema


def test_ema_first_value_and_none_carry_forward() -> None:
    out = E().ema([None, None, 70.0, None, 72.0, None])
    assert out[0] is None and out[1] is None
    assert out[2] == pytest.approx(70.0)
    assert out[3] == pytest.approx(70.0)  # 没有称重：沿用前一天的趋势值
    # weight-fix：隔 2 天称重，α = 1 − 0.75² = 0.4375 → 70 + 0.4375 × (72 − 70)
    assert out[4] == pytest.approx(70.875)
    assert out[5] == pytest.approx(70.875)
    assert len(out) == 6


def test_ema_default_alpha_is_025() -> None:
    vals = [80.0, 79.0, 81.5, None, 78.0, 80.2, 79.9]
    assert E().ema(vals) == pytest.approx(ref_ema(vals, 0.25))
    assert E().ema(vals, alpha=0.5) == pytest.approx(ref_ema(vals, 0.5))


@pytest.mark.parametrize("spike", [1.5, -1.5])
def test_ema_single_day_spike_moves_trend_at_most_04(spike: float) -> None:
    """验收：单日 ±1.5 kg 的波动让趋势线变化 ≤ 0.4 kg。"""
    vals: list[float | None] = [70.0] * 14 + [70.0 + spike] + [70.0] * 7
    out = E().ema(vals)
    assert all(v is not None for v in out)
    assert max(abs(v - 70.0) for v in out) <= 0.4
    assert out[14] == pytest.approx(70.0 + 0.25 * spike)


def test_ema_empty() -> None:
    assert E().ema([]) == []


# ================================================================ calibration


def linear_trend(start: float = 80.0, per_day: float = -LOSS) -> list[float | None]:
    return [start + j * per_day for j in range(N + 1)]


def implied_k(
    intakes: list[float | None],
    burns: list[float | None],
    trend: list[float | None],
    first: int,
    last: int,
) -> float:
    """区间 [first, last]（含）的 k，按规格公式，不加限制。"""
    n = last - first + 1
    change = trend[last + 1] - trend[first]  # type: ignore[operator]
    implied = (sum(intakes[first : last + 1]) - change * KCAL_PER_KG) / n  # type: ignore[arg-type]
    return implied / (sum(burns[first : last + 1]) / n)  # type: ignore[arg-type]


def test_calibration_spec_case_gap_days_8_to_14() -> None:
    """验收数值用例：真实日均消耗 2500、Garmin 2500、每天摄入 2000、体重每天降 500/7700 kg，
    第 8–14 天漏记 → 使用第 15–28 天（14 天）的区间，k = 1.00 ± 0.02。"""
    complete = [not (7 <= i <= 13) for i in range(N)]
    intakes: list[float | None] = [2000.0 if c else None for c in complete]
    burns: list[float | None] = [2500.0] * N
    k, reason = E().calibration(intakes, burns, linear_trend(), complete)
    assert k == pytest.approx(1.0, abs=0.02)
    assert reason is None


def test_calibration_gap_uses_trend_before_interval_start() -> None:
    """区间是第 15–28 天（下标 14–27）：体重变化 = trend_kg[28] − trend_kg[14]（第 14 天的趋势）。
    漏记的天里体重变化很大，不能被计入。"""
    complete = [not (7 <= i <= 13) for i in range(N)]
    intakes: list[float | None] = [2000.0 if c else 4000.0 for c in complete]
    burns: list[float | None] = [2500.0] * N
    trend = linear_trend()
    for j in range(8, 15):  # 漏记期间体重上涨 3 kg，之后保持原来的下降速度
        trend[j] = trend[j] + 3.0 * (j - 7) / 7  # type: ignore[operator]
    for j in range(15, N + 1):
        trend[j] = trend[j] + 3.0  # type: ignore[operator]
    k, reason = E().calibration(intakes, burns, trend, complete)
    assert reason is None
    assert k == pytest.approx(implied_k(intakes, burns, trend, 14, 27), abs=1e-6)
    assert k == pytest.approx(1.0, abs=1e-6)


def test_calibration_full_window_spec_case() -> None:
    """验收：28 天全部完整时，同样的数据 k = 1.00 ± 0.02。"""
    k, reason = E().calibration([2000.0] * N, [2500.0] * N, linear_trend(), [True] * N)
    assert k == pytest.approx(1.0, abs=0.02)
    assert reason is None


def test_calibration_full_window_starts_from_trend_kg0() -> None:
    """28 天全部完整：体重变化以 trend_kg[0]（窗口前一天）为起点，不是 trend_kg[1]。"""
    trend = linear_trend()
    trend[0] = 80.5  # 窗口前一天到第一天降了 0.5 kg
    intakes: list[float | None] = [2000.0] * N
    burns: list[float | None] = [2500.0] * N
    k, reason = E().calibration(intakes, burns, trend, [True] * N)
    assert reason is None
    expected = implied_k(intakes, burns, trend, 0, N - 1)  # ≈ 1.0255
    assert k == pytest.approx(expected, abs=1e-6)
    # 错误做法：从 trend_kg[1] 起算、27 天的变化除以 28 天（≈ 0.993）
    wrong = (sum(intakes) - (trend[N] - trend[1]) * KCAL_PER_KG) / N / 2500  # type: ignore[arg-type,operator]
    assert abs(k - wrong) > 0.05


@pytest.mark.parametrize("trend_len", [N, N + 2, 0])
def test_calibration_trend_length_must_be_n_plus_1(trend_len: int) -> None:
    trend = [80.0] * trend_len
    with pytest.raises(ValueError):
        E().calibration([2000.0] * N, [2500.0] * N, trend, [True] * N)


def test_calibration_insufficient_days() -> None:
    """最长连续完整区间 < 14 天 → k = 1，原因 calibration_insufficient_days。"""
    complete = [i % 10 != 9 for i in range(N)]  # 最长 9 天
    intakes: list[float | None] = [1000.0 if c else None for c in complete]
    k, reason = E().calibration(intakes, [2500.0] * N, linear_trend(), complete)
    assert k == 1.0
    assert reason == "calibration_insufficient_days"


def test_calibration_13_days_insufficient_14_enough() -> None:
    complete13 = [i >= N - 13 for i in range(N)]
    k, reason = E().calibration([2000.0] * N, [2500.0] * N, linear_trend(), complete13)
    assert (k, reason) == (1.0, "calibration_insufficient_days")
    complete14 = [i >= N - 14 for i in range(N)]
    k, reason = E().calibration([2000.0] * N, [2500.0] * N, linear_trend(), complete14)
    assert reason is None
    assert k == pytest.approx(1.0, abs=1e-6)


def test_calibration_min_days_parameter() -> None:
    complete = [i >= N - 10 for i in range(N)]
    _, reason = E().calibration([2000.0] * N, [2500.0] * N, linear_trend(), complete)
    assert reason == "calibration_insufficient_days"
    k, reason = E().calibration([2000.0] * N, [2500.0] * N, linear_trend(), complete, min_days=10)
    assert reason is None
    assert k == pytest.approx(1.0, abs=1e-6)


def test_calibration_no_days_complete() -> None:
    k, reason = E().calibration([None] * N, [2500.0] * N, linear_trend(), [False] * N)
    assert (k, reason) == (1.0, "calibration_insufficient_days")


def test_calibration_uses_longest_interval_not_latest() -> None:
    """第 1–20 天完整（体重数据对应 k = 1），第 21 天漏记，第 22–28 天完整但隐含消耗高很多：
    使用最长的第 1–20 天。"""
    complete = [i != 20 for i in range(N)]
    intakes: list[float | None] = [2000.0] * 20 + [None] + [3000.0] * 7
    trend = linear_trend()
    for j in range(21, N + 1):
        trend[j] = trend[20]  # 后段体重不变：隐含消耗 3000
    k, reason = E().calibration(intakes, [2500.0] * N, trend, complete)
    assert reason is None
    assert k == pytest.approx(1.0, abs=1e-6)


@pytest.mark.parametrize(
    ("garmin", "expected"),
    [(2400.0, 2500 / 2400), (2000.0, 1.20), (3500.0, 0.80), (2100.0, 1.19047619)],
)
def test_calibration_k_value_and_clamp(garmin: float, expected: float) -> None:
    """k = 实际隐含消耗（2500）/ Garmin 平均消耗，限制在 0.80–1.20。"""
    k, reason = E().calibration([2000.0] * N, [garmin] * N, linear_trend(), [True] * N)
    assert reason is None
    assert k == pytest.approx(expected, abs=1e-6)
    assert 0.80 <= k <= 1.20


def test_calibration_no_trend_before_interval() -> None:
    """区间开始前一天的趋势值为 None → k = 1，原因 calibration_no_trend。"""
    trend = linear_trend()
    trend[0] = None
    k, reason = E().calibration([2000.0] * N, [2500.0] * N, trend, [True] * N)
    assert (k, reason) == (1.0, "calibration_no_trend")


def test_calibration_no_trend_before_gap_interval() -> None:
    """区间是下标 14–27，起点趋势 trend_kg[14] 为 None（之前还没有称重）。"""
    complete = [not (7 <= i <= 13) for i in range(N)]
    trend: list[float | None] = [None] * 15 + linear_trend()[15:]
    k, reason = E().calibration([2000.0] * N, [2500.0] * N, trend, complete)
    assert (k, reason) == (1.0, "calibration_no_trend")


def test_calibration_incomplete_day_values_ignored() -> None:
    """漏记天的摄入、消耗都不参与：即使数值很离谱，结果也和 None 一样。"""
    complete = [not (7 <= i <= 13) for i in range(N)]
    a = E().calibration(
        [2000.0 if c else None for c in complete],
        [2500.0 if c else None for c in complete],
        linear_trend(),
        complete,
    )
    b = E().calibration(
        [2000.0 if c else 9000.0 for c in complete],
        [2500.0 if c else 100.0 for c in complete],
        linear_trend(),
        complete,
    )
    assert a[1] is None and b[1] is None
    assert a[0] == pytest.approx(b[0], abs=1e-9)


# ================================================================ budget（原 suggested_intake）


def Q(burn: float, rate: float, sex: str | None) -> tuple[int, bool]:
    """deficit-unify：没有运动时 budget 的 (Q, floor_applied)。"""
    q, _, floor = E().budget(burn, 0.0, 0.0, 1.0, rate, 50, sex)
    return q, floor


@pytest.mark.parametrize(
    ("burn", "k", "rate", "sex", "expected"),
    [
        (2500.0, 1.0, 0.5, "MALE", 1950),  # 2500 − 0.5 × 7700 / 7
        (2500.0, 0.9, 0.5, "FEMALE", 1700),  # 2250 − 550
        (2400.0, 1.1, 0.25, "FEMALE", 2365),  # 2640 − 275
        (3000.0, 1.0, 0.0, "MALE", 3000),
    ],
)
def test_budget_formula(burn: float, k: float, rate: float, sex: str, expected: int) -> None:
    """deficit-unify 重写：budget 的 burn 已经是 C = k × 消耗。"""
    kcal, floor = Q(k * burn, rate, sex)
    assert isinstance(kcal, int)
    assert abs(kcal - expected) <= 1
    assert floor is False


@pytest.mark.parametrize(("sex", "floor_kcal"), [("FEMALE", 1200), ("MALE", 1500)])
def test_budget_safety_floor(sex: str, floor_kcal: int) -> None:
    """低于安全下限时返回下限（女 1200 / 男 1500），并标记触发了下限。"""
    assert Q(1600.0, 1.0, sex) == (floor_kcal, True)  # 1600 − 1100 = 500


def test_budget_floor_boundaries() -> None:
    # 女：1750 − 550 = 1200，正好等于下限：不算触发
    assert Q(1750.0, 0.5, "FEMALE") == (1200, False)
    # 男：1300 + 550 = 1850 → 1300 > 1200（女的下限）但 < 1500
    assert Q(1850.0, 0.5, "MALE") == (1500, True)
    assert Q(1850.0, 0.5, "FEMALE") == (1300, False)


# ================================================================ docstring


def _public_functions() -> list[Any]:
    mod = E()
    return [
        f
        for name, f in inspect.getmembers(mod, inspect.isfunction)
        if not name.startswith("_") and f.__module__ == mod.__name__
    ]


def test_energy_public_functions_exist() -> None:
    names = {f.__name__ for f in _public_functions()}
    assert {"ema", "calibration", "budget", "deficit", "projected_burn_today"} <= names
    assert "suggested_intake" not in names  # deficit-unify：已删除


def test_energy_docstrings_document_formulas() -> None:
    """验收：所有 metrics/energy.py 的函数在 docstring 写明公式。"""
    for f in _public_functions():
        doc = inspect.getdoc(f) or ""
        assert len(doc) >= 20, f"{f.__name__} has no docstring"
        assert "=" in doc, f"{f.__name__}: docstring should contain a formula"
    assert any(s in (inspect.getdoc(E().ema) or "") for s in ("α", "alpha"))
    assert "7700" in (inspect.getdoc(E().calibration) or "").replace(",", "")
    doc = (inspect.getdoc(E().budget) or "").replace(",", "")
    assert "1200" in doc and "1500" in doc


@pytest.mark.parametrize(
    ("sex", "floor_kcal"),
    [("female", 1200), ("Female", 1200), ("male", 1500), (None, 1500), ("UNKNOWN", 1500)],
)
def test_budget_floor_by_sex_case_insensitive(sex: str | None, floor_kcal: int) -> None:
    """决议 3：不区分大小写；FEMALE 用 1200，其他（MALE、None、未知）用 1500。"""
    assert Q(1600.0, 1.0, sex) == (floor_kcal, True)


@pytest.mark.parametrize("sex", ["MALE", None, "unknown"])
def test_budget_equal_to_1500_floor_not_applied(sex: str | None) -> None:
    """决议 3：结果正好等于下限时 floor_applied = False（2050 − 550 = 1500）。"""
    assert Q(2050.0, 0.5, sex) == (1500, False)


def test_budget_none_sex_between_floors() -> None:
    """None 用 1500：1300 低于 1500 → 触发。"""
    assert Q(1850.0, 0.5, None) == (1500, True)
