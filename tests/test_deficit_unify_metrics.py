"""deficit-unify PR A：metrics/energy.py 纯函数（docs/specs/deficit-unify.md 第 1、2 节和
「接口定义 / metrics/energy.py」）。

- projected_burn_today(s_prime, bmr, fraction, exercise, avg_nonex_active, k) -> float | None
- deficit(burn, intake) -> float | None
- budget(burn, exercise, usual_exercise, k, weekly_rate_kg, eat_back_pct, sex)
  -> (Q, Q₀, floor_applied)；burn 是校准后的全天消耗 C（今天为 Ĉ）
- streak() / best_streak() 接受 "pending"（按 True 计）
- 删除 projected_burn、daily_budget、suggested_intake、deficit_met
"""

from __future__ import annotations

import inspect
import itertools
from typing import Any

import pytest
from unifyworld import metrics

D550 = 550.0
D275 = 275.0


def M() -> Any:
    return metrics()


def C(
    s: float | None, bmr: float | None, f: float | None, e: float, abar: float | None, k: float
) -> float | None:
    out = M().projected_burn_today(s, bmr, f, e, abar, k)
    return None if out is None else float(out)


def old_projected_today(s: float, b: float, ebar: float, e: float, k: float, r: float) -> float:
    """被取代的 deficit-streak 1.2 公式（只用来做回归对比）：
    k × max(B − Ē, S − E) + Ē + r × (E − Ē)。"""
    return k * max(b - ebar, s - e) + ebar + r * (e - ebar)


# ================================================================ 1.1 projected_burn_today


def test_projected_burn_today_signature() -> None:
    params = list(inspect.signature(M().projected_burn_today).parameters)
    assert params == ["s_prime", "bmr", "fraction", "exercise", "avg_nonex_active", "k"]


@pytest.mark.parametrize(
    ("s", "bmr", "e", "k"),
    [(2500.0, 1800.0, 200.0, 1.0), (2500.0, 1800.0, 200.0, 1.1), (2000.0, 1800.0, 200.0, 0.8),
     (3900.0, 1900.0, 500.0, 1.0), (1800.0, 1800.0, 0.0, 1.2)],
)  # fmt: skip
def test_full_day_equals_k_times_s_prime(s: float, bmr: float, e: float, k: float) -> None:
    """验收「今天 f = 1 且 S' ≥ M + E 时 Ĉ = k × S'」（Ā 不参与）。"""
    for abar in (None, 0.0, 300.0, 5000.0):
        assert C(s, bmr, 1.0, e, abar, k) == pytest.approx(k * s)


@pytest.mark.parametrize(
    ("s", "bmr", "e", "abar", "k", "expected"),
    [
        # a = max(0, 1000 − 900 − 0) = 100 → 1800 + 100 + 0.5 × 300 + 0
        (1000.0, 1800.0, 0.0, 300.0, 1.0, 2050.0),
        # a = 1200 − 900 − 100 = 200 → 1.2 × (1800 + 200 + 150 + 100)
        (1200.0, 1800.0, 100.0, 300.0, 1.2, 2700.0),
        # a = 2000 → 1718.75 + 2000 + 150
        (2859.375, 1718.75, 0.0, 300.0, 1.0, 3868.75),
        # a = 0（1000 − 900 − 500 < 0）→ 0.9 × (1800 + 0 + 200 + 500)
        (1000.0, 1800.0, 500.0, 400.0, 0.9, 2250.0),
    ],
)
def test_half_day(s: float, bmr: float, e: float, abar: float, k: float, expected: float) -> None:
    """验收「f = 0.5 时 Ĉ = k × (M + a + 0.5 × Ā + E)」，a = max(0, S' − M × f − E)。"""
    assert C(s, bmr, 0.5, e, abar, k) == pytest.approx(expected)


def test_general_fraction() -> None:
    """f = 0.25：a = 600 − 450 − 100 = 50 → 1.05 × (1800 + 50 + 0.75 × 400 + 100) = 2362.5。"""
    assert C(600.0, 1800.0, 0.25, 100.0, 400.0, 1.05) == pytest.approx(2362.5)


def test_fraction_none_counts_as_one() -> None:
    """接口定义：fraction 为 None 按 1：a = max(0, 2500 − 1800 − 200) = 500 → 2500。"""
    assert C(2500.0, 1800.0, None, 200.0, 300.0, 1.0) == pytest.approx(2500.0)
    assert C(2500.0, 1800.0, None, 200.0, 300.0, 1.0) == C(2500.0, 1800.0, 1.0, 200.0, 300.0, 1.0)


@pytest.mark.parametrize(("s", "bmr", "f", "e", "expected"), [
    (1000.0, 1800.0, 0.5, 0.0, 1900.0),  # 1800 + 100 + 0（Ā 按 0）
    (1200.0, 1900.0, 1100 / 1900, 500.0, 2400.0),  # a = 0 → 1900 + 0 + 0 + 500
])  # fmt: skip
def test_abar_none_counts_as_zero(
    s: float, bmr: float, f: float, e: float, expected: float
) -> None:
    """验收「Ā 为 None（没有 14 天数据）时按 0」。"""
    assert C(s, bmr, f, e, None, 1.0) == pytest.approx(expected)
    assert C(s, bmr, f, e, None, 1.0) == C(s, bmr, f, e, 0.0, 1.0)


@pytest.mark.parametrize(
    ("s", "bmr", "f", "e"),
    [(1200.0, 1900.0, 1100 / 1900, 500.0), (100.0, 1800.0, 0.5, 0.0), (0.0, 1800.0, 1.0, 300.0),
     (1000.0, 1800.0, 1.0, 0.0)],
)  # fmt: skip
def test_active_so_far_never_negative(s: float, bmr: float, f: float, e: float) -> None:
    """验收「a 不出现负数（S' − M × f − E < 0 时 a = 0）」：Ĉ = k × (M + 0 + (1 − f) × Ā + E)。"""
    assert s - bmr * f - e < 0
    abar = 300.0
    assert C(s, bmr, f, e, abar, 1.1) == pytest.approx(1.1 * (bmr + (1 - f) * abar + e))


def test_deficitworld_a_today() -> None:
    """DeficitWorld A 今天：S' = 1200、M = 1900、f = 1100 ÷ 1900、E = 500、Ā = 6600 ÷ 13。"""
    abar = 6600 / 13
    expected = 1900 + (800 / 1900) * abar + 500
    assert C(1200.0, 1900.0, 1100 / 1900, 500.0, abar, 1.0) == pytest.approx(expected)


@pytest.mark.parametrize(("abar", "e", "k", "expected"), [
    (300.0, 300.0, 1.1, 1.1 * 2400.0),  # k × (M + Ā + E)
    (None, 300.0, 1.1, 1.1 * 2100.0),  # Ā 为 None 按 0
    (450.0, 0.0, 1.0, 2250.0),
])  # fmt: skip
def test_no_s_prime_today(abar: float | None, e: float, k: float, expected: float) -> None:
    """1.1：今天 S' 为 None（步数为空）时 Ĉ = k × (M + Ā + E)；fraction 不参与。"""
    for f in (None, 0.3, 1.0):
        assert C(None, 1800.0, f, e, abar, k) == pytest.approx(expected)


@pytest.mark.parametrize("s", [None, 1000.0, 0.0])
def test_bmr_none_is_none(s: float | None) -> None:
    """验收「M 为 None 且 S' 为 None → Ĉ = None」；接口定义：
    s_prime 不为 None 时 bmr 为 None 也 → None。"""
    assert C(s, None, 0.5, 300.0, 300.0, 1.0) is None
    assert C(s, None, None, 0.0, None, 1.0) is None


@pytest.mark.parametrize("r", [0.0, 0.25, 0.5, 0.75, 1.0])
def test_regression_lower_than_old_max(r: float) -> None:
    """验收「今天截至目前的活动低于平时（a < f × Ā）时，Ĉ < 现在的 max() 算法（回归：
    不再取较大值）」。

    StreakWorld A：B = 2300、Ē = 200、E = 0、S = 1000、M = 1800、f = 0.5、Ā = 300 → a = 100 < 150。
    新 Ĉ = 2050；旧 P = max(2100, 1000) + 200 − r × 200 ≥ 2100。"""
    new = C(1000.0, 1800.0, 0.5, 0.0, 300.0, 1.0)
    old = old_projected_today(1000.0, 2300.0, 200.0, 0.0, 1.0, r)
    assert new == pytest.approx(2050.0)
    assert new is not None and new < old


def test_regression_matches_actual_when_active_is_usual() -> None:
    """a = f × Ā（截至目前和平时一样活跃）时，Ĉ = k × (M + Ā + E) = 平时一整天的量。"""
    assert C(1050.0, 1800.0, 0.5, 0.0, 300.0, 1.0) == pytest.approx(1800 + 150 + 150)


@pytest.mark.parametrize(
    ("s", "bmr", "f", "e", "abar", "k"),
    [(1e6, 1800.0, 1.0, 0.0, 300.0, 1.0), (0.0, 0.0, 0.0, 0.0, 0.0, 1.0),
     (50000.0, 1800.0, 0.5, 20000.0, 2000.0, 1.2), (900.0, 1800.0, 0.0, 0.0, 300.0, 0.8)],
)  # fmt: skip
def test_extreme_values(s: float, bmr: float, f: float, e: float, abar: float, k: float) -> None:
    """极端数值：结果按公式计算，不出现负数，不抛异常。"""
    a = max(0.0, s - bmr * f - e)
    expected = k * (bmr + a + (1 - f) * abar + e)
    assert C(s, bmr, f, e, abar, k) == pytest.approx(expected)
    assert expected >= 0


def test_fraction_zero_whole_day_filled() -> None:
    """f = 0（刚过零点）：a = max(0, S' − E)，剩下全天按平时补 → k × (M + a + Ā + E)。"""
    assert C(50.0, 1800.0, 0.0, 0.0, 300.0, 1.0) == pytest.approx(1800 + 50 + 300)


# ================================================================ 1.2 deficit


@pytest.mark.parametrize(
    ("burn", "intake", "expected"),
    [(1500.0, 1350.0, 150.0), (2050.0, 1500.0, 550.0), (2000.0, 2600.0, -600.0), (0.0, 0.0, 0.0),
     (2300.0, 0.0, 2300.0)],
)  # fmt: skip
def test_deficit(burn: float, intake: float, expected: float) -> None:
    """1.2：缺口 = C − 摄入（正数 = 有缺口）；文首例子 1500 − 1350 = 150。"""
    assert M().deficit(burn, intake) == pytest.approx(expected)


@pytest.mark.parametrize(("burn", "intake"), [(None, 1000.0), (2000.0, None), (None, None)])
def test_deficit_none(burn: float | None, intake: float | None) -> None:
    """接口定义：任一为 None → None（缺失数据不当 0）。"""
    assert M().deficit(burn, intake) is None


# ================================================================ 2 budget


def B(
    burn: float | None, e: float, ebar: float | None, k: float, rate: float, pct: int,
    sex: str | None,
) -> tuple[Any, Any, Any]:  # fmt: skip
    out = M().budget(burn, e, ebar, k, rate, pct, sex)
    return tuple(out)  # type: ignore[return-value]


def test_budget_signature() -> None:
    params = list(inspect.signature(M().budget).parameters)
    assert params == [
        "burn", "exercise", "usual_exercise", "k", "weekly_rate_kg", "eat_back_pct", "sex",
    ]  # fmt: skip


@pytest.mark.parametrize(
    ("burn", "e", "ebar", "pct", "expected"),
    [
        (2300.0, 0.0, 200.0, 50, 1750),  # 运动比平时少
        (2300.0, 200.0, 200.0, 50, 1750),  # E = Ē
        (2300.0, 0.0, 200.0, 0, 1750),  # r 不影响
        (2300.0, 0.0, 200.0, 100, 1750),
        (2300.6, 0.0, 200.0, 50, 1751),  # round(1750.6)
        (2300.4, 50.0, 300.0, 25, 1750),
        (1500.0, 0.0, 300.0, 50, 950),  # 文首例子 D = 550 时
    ],
)
def test_budget_rest_day(burn: float, e: float, ebar: float, pct: int, expected: int) -> None:
    """验收「E ≤ Ē：Q₀ = round(C − D)」：休息日额度按实际消耗算，不再按平时运动量计。"""
    q, q0, _ = B(burn, e, ebar, 1.0, 0.5, pct, "MALE")
    assert q0 == expected
    assert isinstance(q0, int) and isinstance(q, int)


@pytest.mark.parametrize(
    ("burn", "e", "ebar", "k", "pct", "expected"),
    [
        (2450.0, 500.0, 200.0, 1.0, 50, 1750),  # round(2450 − 550 − 0.5 × 300)
        (2450.0, 500.0, 200.0, 1.0, 0, 1600),  # 全部留作缺口
        (2450.0, 500.0, 200.0, 1.0, 100, 1900),  # r = 100%：round(C − D)
        (2450.0, 500.0, 200.0, 1.0, 25, 1675),  # 0.75 × 300 = 225
        (3000.0, 500.0, 200.0, 1.2, 0, 2090),  # round(3000 − 550 − 1.2 × 300)
        (3000.0, 500.0, 200.0, 1.2, 75, 2360),  # round(2450 − 0.25 × 360)
        (2613.765, 500.0, 100.0, 1.0, 50, 1864),  # DeficitWorld A 今天
        (2769.355, 900.0, 0.0, 1.0, 50, 1769),  # DeficitWorld B 今天
    ],
)
def test_budget_more_exercise(
    burn: float, e: float, ebar: float, k: float, pct: int, expected: int
) -> None:
    """验收「E > Ē：Q₀ = round(C − D − (1 − r) × k × (E − Ē))；r = 100% 时 Q₀ = round(C − D)」。"""
    _, q0, _ = B(burn, e, ebar, k, 0.5, pct, "MALE")
    assert q0 == expected


@pytest.mark.parametrize("pct", [0, 50, 100])
def test_budget_usual_exercise_none(pct: int) -> None:
    """第 2 节：Ē 为 None → X⁺ = 0 → Q₀ = round(C − D)。"""
    assert B(2300.0, 500.0, None, 1.0, 0.5, pct, "MALE")[1] == 1750


@pytest.mark.parametrize(
    ("burn", "rate", "sex", "expected"),
    [
        (1600.0, 1.0, "FEMALE", (1200, 500, True)),
        (1600.0, 1.0, "female", (1200, 500, True)),
        (1600.0, 1.0, "MALE", (1500, 500, True)),
        (1600.0, 1.0, None, (1500, 500, True)),
        (1600.0, 1.0, "unknown", (1500, 500, True)),
        (1750.0, 0.5, "FEMALE", (1200, 1200, False)),  # Q₀ = 下限：不算触发
        (2050.0, 0.5, "MALE", (1500, 1500, False)),
        (2050.0, 0.5, None, (1500, 1500, False)),
        (1749.0, 0.5, "FEMALE", (1200, 1199, True)),
        (1850.0, 0.5, "MALE", (1500, 1300, True)),
        (1850.0, 0.5, "FEMALE", (1300, 1300, False)),
    ],
)
def test_budget_safety_floor(
    burn: float, rate: float, sex: str | None, expected: tuple[int, int, bool]
) -> None:
    """验收「安全下限：Q₀ < 下限 → Q = 下限、floor_applied = True；Q₀ = 下限不算触发」。
    下限：女性 1200（不区分大小写），其他 1500。"""
    assert B(burn, 0.0, 0.0, 1.0, rate, 50, sex) == expected


def test_budget_floor_after_exercise_term() -> None:
    """下限在扣掉多做运动的部分之后再兜底：round(2000 − 550 − 1 × 300) = 1150 < 1200。"""
    assert B(2000.0, 500.0, 200.0, 1.0, 0.5, 0, "FEMALE") == (1200, 1150, True)


@pytest.mark.parametrize("sex", ["MALE", "FEMALE", None])
def test_budget_none_burn(sex: str | None) -> None:
    """接口定义：burn 为 None → (None, None, False)。"""
    assert B(None, 500.0, 200.0, 1.0, 0.5, 50, sex) == (None, None, False)
    assert B(None, 0.0, None, 1.0, 0.5, 50, sex) == (None, None, False)


def test_budget_extreme_values() -> None:
    """极端数值：消耗很大、运动很多、k 在上下限。"""
    assert B(1e6, 0.0, 0.0, 1.0, 0.5, 50, "MALE") == (999450, 999450, False)
    assert B(5000.0, 20000.0, 0.0, 1.2, 0.5, 0, "MALE") == (1500, round(5000 - 550 - 24000), True)
    assert B(0.0, 0.0, 0.0, 0.8, 0.5, 50, "FEMALE") == (1200, -550, True)


GRID = list(
    itertools.product(
        (1500.0, 2613.77, 3333.3),  # C
        (0.0, 500.0, 1200.0),  # E
        (None, 0.0, 200.0, 800.0),  # Ē
        (0, 25, 50, 75, 100),  # r
        (0.8, 1.137, 1.2),  # k
    )
)


@pytest.mark.parametrize(("burn", "e", "ebar", "pct", "k"), GRID)
def test_eat_budget_keeps_target(
    burn: float, e: float, ebar: float | None, pct: int, k: float
) -> None:
    """验收「摄入 = Q₀ 时缺口 ≥ D（任意 E、Ē、r、k）」；第 2 节：缺口 ≥ D + (1 − r) × k × X⁺。
    Q₀ 取整，允许 0.5 kcal 的取整误差。"""
    _, q0, _ = B(burn, e, ebar, k, 0.5, pct, "MALE")
    gap = M().deficit(burn, float(q0))
    x_plus = 0.0 if ebar is None else max(0.0, e - ebar)
    assert gap >= D550 + (1 - pct / 100) * k * x_plus - 0.5
    assert gap >= D550 - 0.5


@pytest.mark.parametrize(("intake", "met"), [(1749.0, True), (1750.0, True), (1751.0, False)])
def test_eat_up_to_budget_iff_target(intake: float, met: bool) -> None:
    """第 2 节：摄入 ≤ Q₀ ⇔ 缺口 ≥ D（休息日，C = 2300，Q₀ = 1750）。"""
    _, q0, _ = B(2300.0, 0.0, 200.0, 1.0, 0.5, 50, "MALE")
    assert (intake <= q0) is met
    assert (M().deficit(2300.0, intake) >= D550) is met


def test_regression_example_rest_day() -> None:
    """文首例子：Ē = 300，E = 0，C = 1500，摄入 1350，r = 50%，k = 1，D = 275 →
    Q₀ = round(1500 − 275) = 1225，缺口 150 < 275（不再是旧口径的 300）。"""
    _, q0, _ = B(1500.0, 0.0, 300.0, 1.0, 0.25, 50, "FEMALE")
    assert q0 == 1225
    assert M().deficit(1500.0, 1350.0) == pytest.approx(150.0)


# ================================================================ streak / best_streak 接受 pending

T, F, P = True, False, "pending"


@pytest.mark.parametrize(
    ("met", "expected"),
    [
        ([P], 1),
        ([T, T, P], 3),
        ([T, P, P], 3),
        ([F, P], 1),
        ([P, None, T], 2),
        ([T, F, P, None, P], 2),
        ([P, F], 0),
        ([T, None, P, None], 2),
    ],
)
def test_streak_pending_counts(met: list[Any], expected: int) -> None:
    """3.2：pending 在连续计算里按「暂时算达成」处理：不中断，也计入 current。"""
    assert M().streak(met) == expected


@pytest.mark.parametrize(
    ("met", "expected"),
    [([T, P, F, P, P, P], 3), ([P], 1), ([F, P, None, T, F], 2), ([P, P, F, T], 2)],
)
def test_best_streak_pending_counts(met: list[Any], expected: int) -> None:
    """接口定义：best_streak() 的输入允许 pending，按 True 计。"""
    assert M().best_streak(met) == expected


@pytest.mark.parametrize(
    ("met", "expected"), [([T, T, F, T, T], 2), ([T, None, T], 2), ([], 0), ([F, F], 0)]
)
def test_streak_old_inputs_unchanged(met: list[Any], expected: int) -> None:
    """签名不变：原来的 bool / None 序列结果不变。"""
    assert M().streak(met) == expected


# ================================================================ 删除的函数、docstring


@pytest.mark.parametrize(
    "name", ["projected_burn", "daily_budget", "suggested_intake", "deficit_met"]
)
def test_replaced_functions_removed(name: str) -> None:
    """接口定义：删除 projected_burn、daily_budget、suggested_intake、
    deficit_met（无其他调用方）。"""
    assert not hasattr(M(), name), name


@pytest.mark.parametrize(
    "name",
    # energy-simple 3：calibration、eta_days 删除（见 tests/test_energy_simple_metrics.py）
    ["ema", "streak", "best_streak", "adjusted_burn", "day_fraction",
     "bmr_mifflin", "walk_equivalent", "target_deficit"],
)  # fmt: skip
def test_other_functions_kept(name: str) -> None:
    assert callable(getattr(M(), name))


@pytest.mark.parametrize("name", ["projected_burn_today", "deficit", "budget"])
def test_new_functions_document_formulas(name: str) -> None:
    """AGENTS.md：指标算法在 docstring 写明公式。"""
    doc = inspect.getdoc(getattr(M(), name)) or ""
    assert len(doc) >= 20 and "=" in doc, name


def test_budget_docstring_mentions_floor() -> None:
    doc = inspect.getdoc(M().budget) or ""
    assert "1200" in doc and "1500" in doc
