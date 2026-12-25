"""metrics/energy.py 纯函数的验收测试（docs/specs/nutrition-weight.md「减重分析」）。

- ema(values, alpha=0.25)：trend_t = trend_{t−1} + α_t (w_t − trend_{t−1})；None 沿用前值；
  第一次称重之前为 None。weight-fix（docs/specs/weight-fix.md 第 2 节）起
  α_t = 1 − (1 − α)^Δd，Δd = 与上一次称重相隔的天数（每天都称时 α_t = α）
- calibration 已被 energy-simple 的 correction 取代并删除（docs/specs/energy-simple.md 3、4.1），
  新用例见 tests/test_energy_simple_metrics.py
- budget(burn, exercise, usual_exercise, k, weekly_rate_kg, eat_back_pct, sex)
  -> (Q, Q₀, floor_applied)；sex 使用 profile 表里 Garmin 的取值 "MALE" / "FEMALE"
  （docs/specs/deficit-unify.md 第 2 节取代了 suggested_intake；burn = 校准后全天消耗 C = k × 消耗，
  下面的用例把原来的 k × avg_burn 直接作为 C 传入，运动为 0）
"""

from __future__ import annotations

import inspect
from typing import Any

import pytest
from nutritionworld import energy_mod, ref_ema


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
    assert {"ema", "correction", "budget", "deficit", "projected_burn_today"} <= names
    assert "suggested_intake" not in names  # deficit-unify：已删除
    assert "calibration" not in names  # energy-simple 3：已删除


def test_energy_docstrings_document_formulas() -> None:
    """验收：所有 metrics/energy.py 的函数在 docstring 写明公式。"""
    for f in _public_functions():
        doc = inspect.getdoc(f) or ""
        assert len(doc) >= 20, f"{f.__name__} has no docstring"
        assert "=" in doc, f"{f.__name__}: docstring should contain a formula"
    assert any(s in (inspect.getdoc(E().ema) or "") for s in ("α", "alpha"))
    assert "7700" in (inspect.getdoc(E().correction) or "").replace(",", "")  # energy-simple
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
