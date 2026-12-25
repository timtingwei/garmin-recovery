"""deficit-streak PR A：metrics/energy.py 纯函数（docs/specs/deficit-streak.md 0.2–0.4、1.2–1.5）。

函数签名按规格 0.4 / 1.5：
- bmr_mifflin(weight_kg, height_cm, age, sex) -> float | None
- day_fraction(garmin_bmr, ref_bmr) -> float | None
- adjusted_burn(active_kcal, steps, bmr, fraction, *, is_today) -> float | None
- streak(met) / best_streak(met) -> int

docs/specs/deficit-unify.md 取代了 1.2（projected_burn）、1.3（daily_budget）、1.4（deficit_met），
这三个函数和 suggested_intake 被删除；对应用例已删除，新公式的用例见
tests/test_deficit_unify_metrics.py。
"""

from __future__ import annotations

import inspect
from typing import Any

import pytest
from streakworld import metrics


def M() -> Any:
    return metrics()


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


@pytest.mark.parametrize("name", ["bmr_mifflin", "day_fraction", "adjusted_burn"])
def test_new_functions_document_formulas(name: str) -> None:
    """规格 1.5 / AGENTS.md：所有公式写进 docstring。"""
    doc = inspect.getdoc(getattr(M(), name)) or ""
    assert len(doc) >= 20 and "=" in doc, name


def test_bmr_docstring_cites_reference() -> None:
    doc = inspect.getdoc(M().bmr_mifflin) or ""
    assert "Mifflin" in doc
    assert "161" in doc
    assert "1200" in (inspect.getdoc(M().budget) or "")  # deficit-unify：daily_budget → budget


def test_docstrings_contain_spec_formulas() -> None:
    """规格 1.5 / AGENTS.md：docstring 写明公式（核对关键片段，不只是有 "="）。"""
    m = M()
    doc = {n: (inspect.getdoc(getattr(m, n)) or "").replace(" ", "")
           for n in ("adjusted_burn", "day_fraction", "streak", "best_streak")}  # fmt: skip
    assert "0.9" in doc["adjusted_burn"] and "×f" in doc["adjusted_burn"]
    assert "min(1" in doc["day_fraction"]
    assert "None" in doc["streak"] and "None" in doc["best_streak"]
