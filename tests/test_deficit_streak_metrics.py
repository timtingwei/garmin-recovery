"""deficit-streak PR A：metrics/energy.py 纯函数（docs/specs/deficit-streak.md 0.2–0.4、1.2–1.5）。

函数签名按规格 0.4 / 1.5：
- bmr_mifflin(weight_kg, height_cm, age, sex) -> float | None
- day_fraction(garmin_bmr, ref_bmr) -> float | None
- adjusted_burn(active_kcal, steps, bmr, fraction, *, is_today) -> float | None
- projected_burn(burn_so_far, avg_burn, avg_exercise, exercise_today, k, eat_back_pct, *, is_today)
- daily_budget(projected, weekly_rate_kg, sex) -> (额度 | None, 是否触发安全下限)
- deficit_met(projected, intake, complete, weekly_rate_kg) -> bool
- streak(met) / best_streak(met) -> int
"""

from __future__ import annotations

import inspect
from typing import Any

import pytest
from streakworld import metrics

D550 = 550.0


def M() -> Any:
    return metrics()


def P(
    so_far: float | None,
    b: float | None,
    ebar: float | None,
    e: float,
    k: float,
    pct: int,
    *,
    today: bool,
) -> float | None:
    out = M().projected_burn(so_far, b, ebar, e, k, pct, is_today=today)
    return None if out is None else float(out)


# ================================================================ 0.2 bmr_mifflin


@pytest.mark.parametrize(
    ("sex", "expected"),
    [
        ("FEMALE", 1495.25),  # 800 + 1031.25 − 175 − 161
        ("female", 1495.25),
        ("MALE", 1661.25),  # +5
        ("Male", 1661.25),
        (None, 1578.25),  # −78（男女平均）
        ("OTHER", 1578.25),
        ("unknown", 1578.25),
    ],
)
def test_bmr_mifflin_spec_case(sex: str | None, expected: float) -> None:
    """验收「bmr_mifflin：女 80 kg、165 cm、35 岁 → 1495.25；男 +5；未知 −78」；
    sex 不区分大小写。"""
    assert M().bmr_mifflin(80.0, 165.0, 35, sex) == pytest.approx(expected)


@pytest.mark.parametrize(
    ("w", "h", "age"),
    [(None, 165.0, 35), (80.0, None, 35), (80.0, 165.0, None), (None, None, None)],
)
def test_bmr_mifflin_missing_input_none(w: float | None, h: float | None, age: int | None) -> None:
    """验收「bmr_mifflin：任一缺失 → None」（sex 缺失不算，见上一条的 −78）。"""
    assert M().bmr_mifflin(w, h, age, "FEMALE") is None
    assert M().bmr_mifflin(w, h, age, None) is None


def test_bmr_mifflin_other_values() -> None:
    """男 80 kg、175 cm、36 岁 → 800 + 1093.75 − 180 + 5 = 1718.75（数据集 A 用到的值）。"""
    assert M().bmr_mifflin(80.0, 175.0, 36, "MALE") == pytest.approx(1718.75)
    assert M().bmr_mifflin(60.0, 165.0, 46, "FEMALE") == pytest.approx(1240.25)


# ================================================================ 0.3 day_fraction


@pytest.mark.parametrize(
    ("bmr", "ref", "expected"),
    [
        (1100.0, 2000.0, 0.55),
        (1800.0, 2000.0, 0.9),
        (2000.0, 2000.0, 1.0),
        (2500.0, 2000.0, 1.0),  # min(1, …)
        (0.0, 2000.0, 0.0),
    ],
)
def test_day_fraction(bmr: float, ref: float, expected: float) -> None:
    """验收「day_fraction：bmr 1100、ref 2000 → 0.55；bmr ≥ ref → 1」。"""
    assert M().day_fraction(bmr, ref) == pytest.approx(expected)


@pytest.mark.parametrize(
    ("bmr", "ref"), [(1800.0, 0.0), (1800.0, None), (None, 2000.0), (None, None), (1800.0, -5.0)]
)
def test_day_fraction_none(bmr: float | None, ref: float | None) -> None:
    """验收「day_fraction：ref 为 0 或 None → None」；规格 0.4：任一为 None 或 ref ≤ 0 → None。"""
    assert M().day_fraction(bmr, ref) is None


# ================================================================ 0.3 adjusted_burn


@pytest.mark.parametrize(
    ("fraction", "expected"),
    [(1.0, 2300.0), (0.95, 2210.0), (0.9, 2120.0)],  # S' = 500 + 1800 × f
)
def test_adjusted_burn_past_day(fraction: float, expected: float) -> None:
    """验收「过去的日子：f = 0.9 → 有数据」；S' = active + bmr × f。"""
    out = M().adjusted_burn(500.0, 8000, 1800.0, fraction, is_today=False)
    assert out == pytest.approx(expected)


@pytest.mark.parametrize("fraction", [0.89, 0.8994, 0.55, 0.0])
def test_adjusted_burn_past_day_partial_is_none(fraction: float) -> None:
    """验收「过去的日子：f < 0.9 → None（半天数据的回归用例）」。"""
    assert M().adjusted_burn(500.0, 8000, 1800.0, fraction, is_today=False) is None


def test_adjusted_burn_past_day_no_steps_is_none() -> None:
    """验收「过去的日子：步数为空 → S' = None（回归用例：步数空、活动 0、bmr = ref）」。"""
    assert M().adjusted_burn(0.0, None, 1800.0, 1.0, is_today=False) is None
    assert M().adjusted_burn(500.0, None, 1800.0, 1.0, is_today=False) is None


@pytest.mark.parametrize(
    ("active", "bmr", "fraction"),
    [(None, 1800.0, 1.0), (500.0, None, 1.0), (500.0, 1800.0, None)],
)
def test_adjusted_burn_past_day_missing_fields_none(
    active: float | None, bmr: float | None, fraction: float | None
) -> None:
    """规格 0.3：过去的日子 bmr_kcal / active_kcal 为空 → 没有消耗数据
    （bmr 为空时 f 也为 None）。"""
    assert M().adjusted_burn(active, 8000, bmr, fraction, is_today=False) is None


def test_adjusted_burn_zero_steps_is_not_empty() -> None:
    """规格写的是"步数为空"：0 步不是空，照常计算（按字面理解，见汇报）。"""
    assert M().adjusted_burn(0.0, 0, 1800.0, 1.0, is_today=False) == pytest.approx(1800.0)


@pytest.mark.parametrize(
    ("fraction", "expected"),
    [(0.5, 1000.0), (0.3, 640.0), (0.89, 1702.0), (1.0, 1900.0)],  # 100 + 1800 × f
)
def test_adjusted_burn_today_partial_fraction_computed(fraction: float, expected: float) -> None:
    """验收「今天：步数不为空时 S' = active + F × f，f < 0.9 也照常计算」。"""
    out = M().adjusted_burn(100.0, 3000, 1800.0, fraction, is_today=True)
    assert out == pytest.approx(expected)


def test_adjusted_burn_today_no_steps_none() -> None:
    """规格 0.3：今天步数为空 → S' = None。"""
    assert M().adjusted_burn(100.0, None, 1800.0, 0.5, is_today=True) is None


def test_adjusted_burn_is_today_keyword_only() -> None:
    p = inspect.signature(M().adjusted_burn).parameters["is_today"]
    assert p.kind is inspect.Parameter.KEYWORD_ONLY


# ================================================================ 1.2 projected_burn


@pytest.mark.parametrize(
    ("so_far", "k", "pct", "expected"),
    [
        # B = 2500、Ē = 100、E = 500
        (1200.0, 1.0, 50, 2700.0),  # max(2400, 700) + 100 + 0.5 × 400
        (3100.0, 1.0, 50, 2900.0),  # max(2400, 2600) + 300
        (2900.0, 1.0, 50, 2700.0),  # max(2400, 2400) + 300
        (1200.0, 1.1, 50, 2940.0),  # 1.1 × 2400 + 300（k 不乘计入的运动）
        (3100.0, 0.9, 50, 2640.0),  # 0.9 × 2600 + 300
        (1200.0, 1.0, 100, 2900.0),  # X = E
        (1200.0, 1.0, 0, 2500.0),  # X = Ē
        (1200.0, 1.0, 25, 2600.0),  # X = 100 + 0.25 × 400
    ],
)
def test_projected_burn_today(so_far: float, k: float, pct: int, expected: float) -> None:
    """验收「今天：P = k × max(B − Ē, S − E) + Ē + r × (E − Ē)，与手算一致」。"""
    assert P(so_far, 2500.0, 100.0, 500.0, k, pct, today=True) == pytest.approx(expected)


@pytest.mark.parametrize(("k", "expected"), [(1.0, 2700.0), (1.1, 2940.0), (0.8, 2220.0)])
def test_projected_burn_today_no_burn_so_far(k: float, expected: float) -> None:
    """验收「今天 S 为 None：P = k × (B − Ē) + Ē + r × (E − Ē)」。"""
    assert P(None, 2500.0, 100.0, 500.0, k, 50, today=True) == pytest.approx(expected)


@pytest.mark.parametrize(
    ("s", "e", "ebar", "k", "pct", "expected"),
    [
        (2500.0, 600.0, 200.0, 1.0, 50, 2300.0),  # 1900 + 200 + 0.5 × 400
        (2500.0, 600.0, 200.0, 0.9, 50, 2110.0),  # 0.9 × 1900 + 400
        (2500.0, 600.0, 200.0, 1.0, 0, 2100.0),  # 1900 + 200
        (2500.0, 600.0, 200.0, 1.0, 100, 2500.0),  # 1900 + 600
        (2300.0, 0.0, 200.0, 1.0, 50, 2400.0),  # 2300 + 200 − 100（运动比平时少）
        (2300.0, 200.0, 200.0, 1.2, 75, 2720.0),  # 1.2 × 2100 + 200
    ],
)
def test_projected_burn_past(
    s: float, e: float, ebar: float, k: float, pct: int, expected: float
) -> None:
    """验收「过去的日子：P = k × (S − E) + Ē + r × (E − Ē)」（B 不参与）。"""
    assert P(s, 2222.0, ebar, e, k, pct, today=False) == pytest.approx(expected)
    assert P(s, 9999.0, ebar, e, k, pct, today=False) == pytest.approx(expected)


@pytest.mark.parametrize("pct", [0, 50, 100])
def test_projected_burn_past_no_burn_is_none(pct: int) -> None:
    """验收「过去的日子：S 为 None → P 为 None」。"""
    assert P(None, 2500.0, 200.0, 600.0, 1.0, pct, today=False) is None


@pytest.mark.parametrize(
    ("b", "ebar"), [(None, None), (None, 100.0), (2500.0, None)]
)  # fmt: skip
def test_projected_burn_today_without_history(b: float | None, ebar: float | None) -> None:
    """验收「没有 14 天消耗数据：今天 P = k × S + E」；1.5：avg_burn 或 avg_exercise 为 None
    都按没有 14 天消耗数据处理。"""
    assert P(1300.0, b, ebar, 400.0, 1.0, 50, today=True) == pytest.approx(1700.0)
    assert P(1300.0, b, ebar, 400.0, 1.1, 0, today=True) == pytest.approx(1830.0)  # 1430 + 400


def test_projected_burn_today_without_history_and_burn_none() -> None:
    """验收「没有 14 天消耗数据 … S 也为 None → None」。"""
    assert P(None, None, None, 400.0, 1.0, 50, today=True) is None


def test_projected_burn_past_without_history() -> None:
    """规格 1.2：没有 14 天消耗数据时 X = E，过去的日子 N 不受影响：P = k × (S − E) + E。"""
    assert P(2500.0, None, None, 600.0, 0.9, 50, today=False) == pytest.approx(2310.0)


@pytest.mark.parametrize(
    ("pct", "x"), [(100, 100.0), (0, 300.0), (50, 200.0), (25, 250.0), (75, 150.0)]
)
def test_eat_back_two_way(pct: int, x: float) -> None:
    """验收「r = 1 时 X = E；r = 0 时 X = Ē；E < Ē 时 X < Ē（双向生效）」。

    今天 S 为 None、B = 2500、Ē = 300、E = 100、k = 1 → N = 2200，X = P − N。"""
    p = P(None, 2500.0, 300.0, 100.0, 1.0, pct, today=True)
    assert p is not None
    assert p - 2200.0 == pytest.approx(x)
    if pct > 0:
        assert p - 2200.0 < 300.0


def test_eat_back_more_exercise_adds() -> None:
    """E > Ē：X > Ē；r 越大加得越多。"""
    xs = [P(None, 2500.0, 100.0, 500.0, 1.0, pct, today=True) for pct in (0, 25, 50, 75, 100)]
    assert xs == pytest.approx([2500.0, 2600.0, 2700.0, 2800.0, 2900.0])


def test_projected_burn_signature() -> None:
    """规格 1.5：新签名，is_today 只能用关键字。"""
    params = inspect.signature(M().projected_burn).parameters
    assert list(params)[:6] == [
        "burn_so_far", "avg_burn", "avg_exercise", "exercise_today", "k", "eat_back_pct",
    ]  # fmt: skip
    assert params["is_today"].kind is inspect.Parameter.KEYWORD_ONLY


# ================================================================ 1.2 daily_budget


@pytest.mark.parametrize(
    ("p", "rate", "sex", "expected"),
    [
        (2200.0, 0.5, "MALE", (1650, False)),
        (2200.6, 0.5, "MALE", (1651, False)),  # round(1650.6)
        (2200.4, 0.5, "MALE", (1650, False)),
        (2500.0, 0.25, "FEMALE", (2225, False)),
        (1540.25, 0.25, "FEMALE", (1265, False)),
        (1750.0, 0.5, "FEMALE", (1200, False)),  # 正好等于下限：不算触发
        (2050.0, 0.5, None, (1500, False)),
    ],
)
def test_daily_budget(p: float, rate: float, sex: str | None, expected: tuple[int, bool]) -> None:
    """验收「额度 = round(P − D)」。"""
    out = M().daily_budget(p, rate, sex)
    assert tuple(out) == expected
    assert isinstance(out[0], int)


@pytest.mark.parametrize(
    ("sex", "floor"), [("FEMALE", 1200), ("female", 1200), ("MALE", 1500), (None, 1500),
                       ("unknown", 1500)],
)  # fmt: skip
def test_daily_budget_safety_floor(sex: str | None, floor: int) -> None:
    """验收「低于安全下限时取下限并标记」：1600 − 1100 = 500。"""
    assert tuple(M().daily_budget(1600.0, 1.0, sex)) == (floor, True)


def test_daily_budget_none() -> None:
    """验收「P 为 None → (None, False)」。"""
    assert tuple(M().daily_budget(None, 0.5, "MALE")) == (None, False)
    assert tuple(M().daily_budget(None, 1.0, "FEMALE")) == (None, False)


@pytest.mark.parametrize(
    ("p", "intake"),
    [(2200.0, 0.0), (2200.0, 1650.0), (2200.0, 1700.0), (2700.0, 2600.0), (3100.0, 400.0),
     (2459.0, 2000.0)],
)  # fmt: skip
def test_remaining_and_deficit_consistent(p: float, intake: float) -> None:
    """验收「还可以吃 + D = P − 已吃（未触发下限时恒成立）」，所以"还可以吃 ≥ 0"与
    "预计缺口 ≥ D"同时成立或同时不成立。"""
    budget, floor = M().daily_budget(p, 0.5, "MALE")
    assert floor is False
    remaining = budget - intake
    deficit = p - intake
    assert remaining + D550 == pytest.approx(deficit, abs=0.5)
    assert (remaining >= 0) == (deficit >= D550)


# ================================================================ 1.3 步行建议


@pytest.mark.parametrize(
    ("remaining", "per_step", "expected"),
    [
        (-50.0, 0.0625, (800, 8)),
        (-450.0, 0.075, (6000, 60)),
        (-200.0, None, (5000, 50)),  # 每步消耗缺失：0.04
        (-1.0, None, (25, 1)),
    ],
)
def test_walk_only_when_over(
    remaining: float, per_step: float | None, expected: tuple[int, int]
) -> None:
    """验收「步行建议只在还可以吃 < 0 时非 0；kcal_per_step 缺失时用 0.04」：
    步数、分钟 = walk_equivalent(−还可以吃, 每步消耗)。"""
    assert tuple(M().walk_equivalent(-remaining, per_step)) == expected


@pytest.mark.parametrize("remaining", [0.0, 1.0, 500.0])
def test_walk_zero_when_not_over(remaining: float) -> None:
    """还可以吃 ≥ 0 → 步数和分钟为 0。"""
    assert tuple(M().walk_equivalent(-remaining, 0.0625)) == (0, 0)


# ================================================================ 回归用例


def test_regression_no_both_remaining_and_short() -> None:
    """验收「回归用例：Ē = 200、E = 0、r = 0.5、已吃接近旧建议摄入 → 显示超出，不同时出现
    '还可以吃'和'还差'」。

    B = 2300、S = 1000、k = 1：旧建议 = 2300 − 550 = 1750；新 P = 2100 + 100 = 2200，额度 1650。
    已吃 1720（比旧建议少 30）：旧版同时显示"还可以吃 30"和"还差 70"；新版只显示超出 70。"""
    m = M()
    old, _ = m.suggested_intake(2300.0, 1.0, 0.5, "MALE", extra_exercise_kcal=0.0, eat_back_pct=50)
    assert old == 1750
    p = P(1000.0, 2300.0, 200.0, 0.0, 1.0, 50, today=True)
    assert p == pytest.approx(2200.0)
    budget, floor = m.daily_budget(p, 0.5, "MALE")
    assert (budget, floor) == (1650, False)
    intake = 1720.0
    remaining = budget - intake
    deficit = p - intake
    assert remaining == pytest.approx(-70.0)  # 超出
    assert deficit == pytest.approx(480.0)
    assert not (remaining >= 0 and deficit < D550)  # 不会同时"还可以吃"和"还差"
    assert tuple(m.walk_equivalent(-remaining, None)) == (1750, 18)


# ================================================================ 1.4 deficit_met


@pytest.mark.parametrize(
    ("p", "intake", "complete", "expected"),
    [
        (2300.0, 1750.0, True, True),  # 正好等于 D
        (2300.0, 1700.0, True, True),
        (2300.0, 1751.0, True, False),
        (2300.0, 1000.0, False, False),  # 标了没记全 / 没有记录
        (None, 1000.0, True, False),  # P 为 None
        (2300.0, None, True, False),  # 没有饮食记录
        (2300.0, None, False, False),
    ],
)
def test_deficit_met(p: float | None, intake: float | None, complete: bool, expected: bool) -> None:
    """验收「达标需要：记录完整 且 P 非 None 且 预计缺口 ≥ D；正好等于 D 算达标」和
    「标了'没记全'、没有饮食记录、P 为 None 的日子都不达标」。"""
    assert M().deficit_met(p, intake, complete, 0.5) is expected


def test_deficit_met_uses_weekly_rate() -> None:
    """D = 0.25 × 7700 ÷ 7 = 275。"""
    assert M().deficit_met(1540.25, 1265.25, True, 0.25) is True
    assert M().deficit_met(1540.25, 1300.0, True, 0.25) is False


# ================================================================ 1.5 streak / best_streak

T, F = True, False


@pytest.mark.parametrize(
    ("met", "expected"),
    [
        ([T, T, F, T, T], 2),
        ([T, None, T], 2),
        ([F, F, F], 0),
        ([], 0),
        ([None, None], 0),
        ([T, T, None], 2),  # 昨天 P 为 None：跳过
        ([F, None], 0),
        ([T, T, T], 3),
        ([T, F, None, T, None, None, T], 2),
    ],
)
def test_streak(met: list[bool | None], expected: int) -> None:
    """验收「streak：[T, T, F, T, T] → 2；[T, None, T] → 2；全 F → 0；空序列 → 0」。"""
    assert M().streak(met) == expected


@pytest.mark.parametrize(
    ("met", "expected"),
    [
        ([T, T, F, T, T, T, F, T], 3),
        ([T, None, T, F, T], 2),
        ([T, T, T, T, F, T], 4),
        ([], 0),
        ([F, F], 0),
        ([None], 0),
        ([T, None, None, T, T, F], 3),
    ],
)
def test_best_streak(met: list[bool | None], expected: int) -> None:
    """验收「best_streak 正确」：None 跳过，False 中断。"""
    assert M().best_streak(met) == expected


# ================================================================ docstring


@pytest.mark.parametrize(
    "name",
    ["bmr_mifflin", "day_fraction", "adjusted_burn", "projected_burn", "daily_budget",
     "deficit_met"],
)  # fmt: skip
def test_new_functions_document_formulas(name: str) -> None:
    """规格 1.5 / AGENTS.md：所有公式写进 docstring。"""
    doc = inspect.getdoc(getattr(M(), name)) or ""
    assert len(doc) >= 20 and "=" in doc, name


def test_bmr_docstring_cites_reference() -> None:
    doc = inspect.getdoc(M().bmr_mifflin) or ""
    assert "Mifflin" in doc
    assert "161" in doc
    assert "1200" in (inspect.getdoc(M().daily_budget) or "")


def test_docstrings_contain_spec_formulas() -> None:
    """规格 1.5 / AGENTS.md：docstring 写明公式（核对关键片段，不只是有 "="）。"""
    m = M()
    doc = {n: (inspect.getdoc(getattr(m, n)) or "").replace(" ", "")
           for n in ("projected_burn", "adjusted_burn", "day_fraction", "daily_budget",
                     "deficit_met", "streak", "best_streak")}  # fmt: skip
    assert "max(B−Ē,S−E)" in doc["projected_burn"]
    assert "Ē+r×(E−Ē)" in doc["projected_burn"]
    assert "0.9" in doc["adjusted_burn"] and "×f" in doc["adjusted_burn"]
    assert "min(1" in doc["day_fraction"]
    assert "round(P−D)" in doc["daily_budget"]
    assert "7700" in doc["deficit_met"]
    assert "None" in doc["streak"] and "None" in doc["best_streak"]
