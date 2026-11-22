"""deficit-health PR B 的验收测试（docs/specs/deficit-health.md「PR B」）。

依据「PR B 实现约定（2026-11-23）」的公开接口，数据集和独立参考实现见 tests/healthworld.py。
界面（趋势页"健康分"图表、负荷比 > 1.5 提醒）由 Lead 用 Playwright 冒烟测试，不在这里测。

规格没写清、测试暂用的假设（见 PR 描述的"规格缺口"）：
- 数值"保留 1 位小数"：parts 各自 round(x, 1)；sleep / exercise / total 允许与
  "先求和再取整"或"取整后求和"任一做法相差 ≤ 0.1
- 负荷为 0 的日子算"有负荷"（days_with_strain 计入，负荷比的 28 天也计入）
- 有负荷但没有建议区间的日子：计入 days_with_strain，但不计入 strain_fit
- 锻炼部分不为 None 但窗口里没有运动记录时 volume = 0（不是 None）
- 心率区间只统计 2–5 区（1 区、0 区不计入）
- health_trend 的周：end 之后、today 之后的日子都不用；整周都 ≥ today 时该周各值为 None
- /api/trends?metric=health 用 start = 今天 − (days − 1)、end = today = 账号时区的今天，
  并使用用户设置里的 base_sleep_hours
- /api/today 的 strain.load_ratio 对应 load_ratio_for(store, account_id, 账号时区的今天)
"""

from __future__ import annotations

import ast
import inspect
import math
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest
from healthworld import (
    BASE,
    HealthWorld,
    acts_a,
    ago,
    day_ref,
    health_mod,
    onset_minutes,
    ref_load_ratio,
    ref_week,
    report_health,
    sleep_row,
)
from webworld import TZ_A, TZ_B, D

from garmin_recovery.storage.db import Store

PART_KEYS = {"sleep_enough", "sleep_regular", "strain_fit", "volume"}
SCORE_KEYS = {"total", "sleep", "exercise", "parts"}
POINT_KEYS = {"week_start", "total", "sleep", "exercise", "parts"}
LAST7 = [ago(i) for i in range(7, 0, -1)]  # D−7 … D−1


def H() -> Any:
    return health_mod()


def RH() -> Any:
    return report_health()


@pytest.fixture(scope="module")
def hw() -> HealthWorld:
    return HealthWorld()


def approx1(v: float | None) -> Any:
    return None if v is None else pytest.approx(round(v, 1), abs=1e-9)


def is_1dp(v: float) -> bool:
    return abs(v * 10 - round(v * 10)) < 1e-6


def sum_or_none(a: float | None, b: float | None) -> float | None:
    return None if a is None or b is None else a + b


def assert_score_matches(got: dict[str, Any], ref: dict[str, Any]) -> None:
    """got 是 health_score 形状的 dict，ref 是 ref_week 的未取整参考值。"""
    assert SCORE_KEYS <= set(got), got
    parts = got["parts"]
    assert set(parts) == PART_KEYS
    for k in PART_KEYS:
        if ref[k] is None:
            assert parts[k] is None, (k, parts)
        else:
            assert parts[k] == approx1(ref[k]), (k, parts[k], ref[k])
    sleep = sum_or_none(ref["sleep_enough"], ref["sleep_regular"])
    exercise = sum_or_none(ref["strain_fit"], ref["volume"])
    total = sum_or_none(sleep, exercise)
    for key, exp in (("sleep", sleep), ("exercise", exercise), ("total", total)):
        if exp is None:
            assert got[key] is None, (key, got)
        else:
            assert got[key] == pytest.approx(exp, abs=0.1 + 1e-9), (key, got[key], exp)
            assert is_1dp(got[key]), (key, got[key])


# ================================================================ 纯函数：睡够了（30）


def test_sleep_enough_full_score() -> None:
    assert H().sleep_enough_score([8.0] * 4, [8.0] * 4) == pytest.approx(30.0)


def test_sleep_enough_oversleep_capped_at_1() -> None:
    """min(1, 睡眠 ÷ 需求)：睡多了不加分。"""
    got = H().sleep_enough_score([12.0, 12.0, 6.0, 6.0], [8.0] * 4)
    assert got == pytest.approx(30 * (1 + 1 + 0.75 + 0.75) / 4)


def test_sleep_enough_linear_middle() -> None:
    assert H().sleep_enough_score([6.0] * 5, [8.0] * 5) == pytest.approx(22.5)
    assert H().sleep_enough_score([4.0, 8.0, 6.0, 7.0], [8.0, 8.0, 8.0, 7.0]) == pytest.approx(
        30 * (0.5 + 1 + 0.75 + 1) / 4
    )


def test_sleep_enough_zero_sleep() -> None:
    assert H().sleep_enough_score([0.0] * 4, [8.0] * 4) == pytest.approx(0.0)


def test_sleep_enough_only_nights_with_both_values() -> None:
    slept = [6.0, None, 8.0, 4.0, 8.0, 7.0]
    need = [8.0, 8.0, None, 8.0, 8.0, 7.0]
    # 有效：6/8、4/8、8/8、7/7
    assert H().sleep_enough_score(slept, need) == pytest.approx(30 * (0.75 + 0.5 + 1 + 1) / 4)


def test_sleep_enough_fewer_than_4_nights_is_none() -> None:
    assert H().sleep_enough_score([8.0, 8.0, 8.0], [8.0] * 3) is None
    assert H().sleep_enough_score([8.0, 8.0, 8.0, None, 8.0], [8.0, 8.0, 8.0, 8.0, None]) is None
    assert H().sleep_enough_score([], []) is None


# ================================================================ 纯函数：规律（20）


def test_sleep_regular_constant_full() -> None:
    assert H().sleep_regular_score([660.0] * 5) == pytest.approx(20.0)


@pytest.mark.parametrize(
    ("onsets", "expected"),
    [
        ([630.0, 690.0, 630.0, 690.0], 20.0),  # 总体标准差 = 30 → 满分
        ([640.0, 680.0, 640.0, 680.0], 20.0),  # 20 < 30
        ([570.0, 750.0, 570.0, 750.0], 0.0),  # = 90 → 0 分
        ([480.0, 840.0, 480.0, 840.0], 0.0),  # 180 > 90
        ([600.0, 720.0, 600.0, 720.0], 10.0),  # 60 → 中间线性
        ([615.0, 705.0, 615.0, 705.0], 20 * (90 - 45) / 60),  # 45 → 15
        ([585.0, 735.0, 585.0, 735.0], 20 * (90 - 75) / 60),  # 75 → 5
    ],
)
def test_sleep_regular_linear(onsets: list[float], expected: float) -> None:
    assert H().sleep_regular_score(onsets) == pytest.approx(expected)


def test_sleep_regular_uses_population_sd() -> None:
    """总体标准差：[660, 780] × 2 → 60 → 10 分（样本标准差 69.3 会得 6.9）。"""
    assert H().sleep_regular_score([660.0, 780.0, 660.0, 780.0]) == pytest.approx(10.0)


def test_sleep_regular_cross_midnight_23_and_01() -> None:
    """23:00 → 660，次日 01:00 → 780：差 120 分钟，标准差 60 → 10 分。"""
    m23 = onset_minutes("2026-11-10T15:00:00Z", TZ_A)  # 上海 23:00
    m01 = onset_minutes("2026-11-10T17:00:00Z", TZ_A)  # 上海次日 01:00
    assert (m23, m01) == (660.0, 780.0)
    assert H().sleep_regular_score([m23, m01, m23, m01]) == pytest.approx(10.0)


def test_sleep_regular_ignores_none_and_needs_4() -> None:
    assert H().sleep_regular_score([600.0, None, 720.0, 600.0, None, 720.0]) == pytest.approx(10.0)
    assert H().sleep_regular_score([660.0, 660.0, 660.0, None]) is None
    assert H().sleep_regular_score([]) is None


# ================================================================ 纯函数：负荷达标（30）


@pytest.mark.parametrize(
    ("strain", "target", "expected"),
    [
        (12.0, (10.0, 14.0), 1.0),  # 区间内
        (10.0, (10.0, 14.0), 1.0),  # 等于下限
        (14.0, (10.0, 14.0), 1.0),  # 等于上限
        (5.0, (10.0, 14.0), 0.5),  # 低于下限：按比例
        (7.0, (14.0, 18.0), 0.5),
        (9.0, (10.0, 14.0), 0.9),
        (0.0, (10.0, 14.0), 0.0),  # 0 负荷 → 0
        (15.5, (10.0, 14.0), 0.75),  # 高于上限：1 − 1.5 ÷ 6
        (17.0, (10.0, 14.0), 0.5),  # 1 − 3 ÷ 6 = 0.5
        (19.0, (10.0, 14.0), 0.5),  # 1 − 5 ÷ 6 < 0.5 → 0.5
        (21.0, (5.0, 10.0), 0.5),  # 最低 0.5
        (11.0, (5.0, 10.0), 1 - 1 / 6),
    ],
)
def test_strain_fit(strain: float, target: tuple[float, float], expected: float) -> None:
    assert H().strain_fit(strain, target) == pytest.approx(expected)


def test_strain_fit_none() -> None:
    assert H().strain_fit(None, (10.0, 14.0)) is None
    assert H().strain_fit(12.0, None) is None
    assert H().strain_fit(None, None) is None


def test_strain_fit_score() -> None:
    sfs = H().strain_fit_score
    assert sfs([1.0, 1.0, 1.0]) == pytest.approx(30.0)
    assert sfs([1.0, 0.5, None, 0.0]) == pytest.approx(30 * 1.5 / 3)  # None 不计入
    assert sfs([0.0]) == pytest.approx(0.0)
    assert sfs([None, 0.75]) == pytest.approx(22.5)
    assert sfs([None, None]) is None
    assert sfs([]) is None


# ================================================================ 纯函数：运动量（20）


def test_equivalent_minutes_vigorous_counts_double() -> None:
    em = H().equivalent_minutes
    assert em({2: 600.0, 3: 600.0}) == pytest.approx(20.0)
    assert em({4: 600.0, 5: 600.0}) == pytest.approx(40.0)
    assert em({2: 600.0, 3: 600.0, 4: 600.0, 5: 600.0}) == pytest.approx(60.0)
    assert em({4: 90.0}) == pytest.approx(3.0)


def test_equivalent_minutes_ignores_zone_1_and_empty() -> None:
    em = H().equivalent_minutes
    assert em({1: 3600.0, 2: 60.0}) == pytest.approx(1.0)
    assert em({}) == pytest.approx(0.0)


@pytest.mark.parametrize(
    ("minutes", "expected"),
    [(0.0, 0.0), (75.0, 10.0), (30.0, 4.0), (149.0, 20 * 149 / 150), (150.0, 20.0), (400.0, 20.0)],
)
def test_volume_score(minutes: float, expected: float) -> None:
    assert H().volume_score(minutes) == pytest.approx(expected)


# ================================================================ 纯函数：health_score


def test_health_score_shape_and_sums() -> None:
    got = H().health_score(25.0, 10.0, 22.5, 18.0)
    assert set(got) == SCORE_KEYS
    assert got["parts"] == {
        "sleep_enough": 25.0, "sleep_regular": 10.0, "strain_fit": 22.5, "volume": 18.0,
    }  # fmt: skip
    assert got["sleep"] == pytest.approx(35.0)
    assert got["exercise"] == pytest.approx(40.5)
    assert got["total"] == pytest.approx(75.5)


def test_health_score_full_and_zero() -> None:
    assert H().health_score(30.0, 20.0, 30.0, 20.0)["total"] == pytest.approx(100.0)
    zero = H().health_score(0.0, 0.0, 0.0, 0.0)
    assert (zero["total"], zero["sleep"], zero["exercise"]) == (0.0, 0.0, 0.0)


def test_health_score_rounds_to_1_decimal() -> None:
    got = H().health_score(24.96, 10.3033, 14.3857, 18.2667)
    assert got["parts"] == {
        "sleep_enough": pytest.approx(25.0), "sleep_regular": pytest.approx(10.3),
        "strain_fit": pytest.approx(14.4), "volume": pytest.approx(18.3),
    }  # fmt: skip
    # 先求和再取整与取整后求和相差不超过 0.1
    assert got["sleep"] == pytest.approx(35.3, abs=0.1 + 1e-9)
    assert got["exercise"] == pytest.approx(32.7, abs=0.1 + 1e-9)
    assert got["total"] == pytest.approx(67.9, abs=0.1 + 1e-9)
    for key in ("sleep", "exercise", "total"):
        assert is_1dp(got[key]), got


@pytest.mark.parametrize(
    ("args", "sleep", "exercise"),
    [
        ((None, 10.0, 20.0, 15.0), None, 35.0),
        ((25.0, None, 20.0, 15.0), None, 35.0),
        ((25.0, 10.0, None, 15.0), 35.0, None),
        ((25.0, 10.0, 20.0, None), 35.0, None),
        ((None, None, None, None), None, None),
    ],
)
def test_health_score_none_propagation(
    args: tuple[float | None, ...], sleep: float | None, exercise: float | None
) -> None:
    """任一小项 None → 该部分 None → 总分 None；另一部分照常给出。"""
    got = H().health_score(*args)
    assert got["sleep"] == (None if sleep is None else pytest.approx(sleep))
    assert got["exercise"] == (None if exercise is None else pytest.approx(exercise))
    assert got["total"] is None
    for k, v in zip(("sleep_enough", "sleep_regular", "strain_fit", "volume"), args, strict=True):
        assert got["parts"][k] == (None if v is None else pytest.approx(v))


# ================================================================ 纯函数：load_ratio


def test_load_ratio_basic_and_rounding() -> None:
    last28: list[float | None] = [10.0] * 28
    assert H().load_ratio([15.0] * 7, last28) == pytest.approx(1.5)
    # 7 天平均 12，28 天平均 174 ÷ 25 = 6.96 → 1.724… → 1.72
    got = H().load_ratio([12.0] * 7, [12.0] * 7 + [None] * 3 + [5.0] * 18)
    assert got == pytest.approx(1.72)


def test_load_ratio_ignores_none() -> None:
    last7: list[float | None] = [16.0, None, 16.0, None, None, 16.0, None]
    last28: list[float | None] = [8.0] * 14 + [None] * 14
    assert H().load_ratio(last7, last28) == pytest.approx(2.0)


def test_load_ratio_28_days_fewer_than_14_is_none() -> None:
    assert H().load_ratio([10.0] * 7, [10.0] * 13 + [None] * 15) is None
    assert H().load_ratio([10.0] * 7, [10.0] * 14 + [None] * 14) == pytest.approx(1.0)


def test_load_ratio_no_value_in_7_days_is_none() -> None:
    assert H().load_ratio([None] * 7, [10.0] * 28) is None
    assert H().load_ratio([], [10.0] * 28) is None


def test_load_ratio_28_day_average_zero_is_none() -> None:
    assert H().load_ratio([0.0] * 7, [0.0] * 28) is None


def test_load_ratio_zero_in_7_days_counts() -> None:
    """负荷 0 是有值的（不是 None）：7 天全 0 → 0.0。"""
    assert H().load_ratio([0.0] * 7, [0.0] * 7 + [10.0] * 21) == pytest.approx(0.0)


# ================================================================ metrics.health 是纯函数


def test_health_module_is_pure_and_documented() -> None:
    mod = H()
    tree = ast.parse(Path(inspect.getfile(mod)).read_text(encoding="utf-8"))
    banned = {"sqlite3", "socket", "requests", "httpx", "urllib", "garminconnect"}
    for node in ast.walk(tree):
        names: list[str] = []
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            names = [node.module]
        for n in names:
            assert n.split(".")[0] not in banned, n
            assert "storage" not in n and "report" not in n, n
    for name in ("sleep_enough_score", "sleep_regular_score", "strain_fit", "strain_fit_score",
                 "equivalent_minutes", "volume_score", "health_score", "load_ratio"):  # fmt: skip
        assert inspect.getdoc(getattr(mod, name)), name


# ================================================================ 数据集自检


def test_dataset_covers_cases(hw: HealthWorld) -> None:
    """D−7 … D−1 里同时有：区间内、低于下限、高于上限、有负荷没区间、负荷 0、没有睡眠的日子。"""
    refs = [day_ref(hw.store, hw.a, TZ_A, d) for d in LAST7]
    kinds = set()
    for r in refs:
        if r.strain is None:
            kinds.add("no_strain")
        elif r.target is None:
            kinds.add("no_target")
        elif r.strain < r.target[0]:
            kinds.add("below")
        elif r.strain > r.target[1]:
            kinds.add("above")
        else:
            kinds.add("in")
        if r.strain == 0:
            kinds.add("zero")
        if r.sleep_h is None:
            kinds.add("no_sleep")
    assert kinds >= {"no_strain", "no_target", "below", "above", "in", "zero", "no_sleep"}


# ================================================================ report：week_health


def test_week_health_last7_matches_reference(hw: HealthWorld) -> None:
    got = RH().week_health(hw.store, hw.a, LAST7)
    ref = ref_week(hw.store, hw.a, TZ_A, LAST7)
    assert got["days_with_sleep"] == ref["days_with_sleep"] == 6
    assert got["days_with_strain"] == ref["days_with_strain"] == 6
    assert ref["volume"] < 20  # 不封顶，能区分运动量算法
    assert_score_matches(got, ref)


def test_week_health_sleep_need_is_previous_day_need(hw: HealthWorld) -> None:
    """d 的需求 = daily_summary(d − 1).sleep_need_hours（不是 d 自己的需求、也不是基础需求）。"""
    got = RH().week_health(hw.store, hw.a, LAST7)["parts"]["sleep_enough"]
    ref = ref_week(hw.store, hw.a, TZ_A, LAST7)["sleep_enough"]
    assert got == approx1(ref)
    # 反例：用 d 自己的需求或基础 7.5 小时会得到不同的值
    from garmin_recovery.report.daily import daily_summary

    own: list[float] = []
    base: list[float] = []
    for d in LAST7:
        s = daily_summary(hw.store, hw.a, d)
        if s.sleep_hours is not None:
            own.append(min(1.0, s.sleep_hours / s.sleep_need_hours))
            base.append(min(1.0, s.sleep_hours / BASE))
    assert round(30 * sum(own) / len(own), 1) != round(ref, 1)
    assert round(30 * sum(base) / len(base), 1) != round(ref, 1)


def test_week_health_base_sleep_hours(hw: HealthWorld) -> None:
    got = RH().week_health(hw.store, hw.a, LAST7, base_sleep_hours=9.0)
    ref = ref_week(hw.store, hw.a, TZ_A, LAST7, base=9.0)
    assert_score_matches(got, ref)
    assert (
        got["parts"]["sleep_enough"]
        != RH().week_health(hw.store, hw.a, LAST7)["parts"]["sleep_enough"]
    )


def test_week_health_strain_and_target_from_daily_summary(hw: HealthWorld) -> None:
    """负荷与建议区间来自 daily_summary；D−5 有负荷没有建议区间，不计入 strain_fit。"""
    got = RH().week_health(hw.store, hw.a, LAST7)["parts"]["strain_fit"]
    ref = ref_week(hw.store, hw.a, TZ_A, LAST7)["strain_fit"]
    assert got == approx1(ref)
    # 把没有建议区间的日子当 0 分会得到不同的值
    refs = [day_ref(hw.store, hw.a, TZ_A, d) for d in LAST7]
    assert any(r.strain is not None and r.target is None for r in refs)
    assert round(ref, 1) != round(ref * 5 / 6, 1)


def test_week_health_volume_by_activity_day(hw: HealthWorld) -> None:
    """按 activity.day 汇总：a-edge-in（day 在窗口内，开始时间在前一天）计入，
    a-edge-out（day 在窗口外）不计入；今天的运动不在窗口里。"""
    got = RH().week_health(hw.store, hw.a, LAST7)["parts"]["volume"]
    minutes = 0.0
    keys = {d.isoformat() for d in LAST7}
    for a in acts_a():
        if a.day.isoformat() in keys:
            minutes += (sum(a.zones.get(z, 0.0) for z in (2, 3))
                        + 2 * sum(a.zones.get(z, 0.0) for z in (4, 5))) / 60  # fmt: skip
    assert minutes == pytest.approx(137.0)
    assert got == approx1(20 * minutes / 150)


def test_week_health_cross_midnight_onsets(store: Store) -> None:
    """入睡时间按账号时区换算：23:00 与 01:00 轮换 → 标准差 60 分钟 → 规律分 10。"""
    acc = int(store.add_account("solo", "cn", TZ_A))
    days = [D - timedelta(days=k) for k in range(6, 0, -1)]
    rows = [sleep_row(TZ_A, d, (23, 0) if k % 2 else (1, 0), 8.0) for k, d in enumerate(days)]
    store.upsert(acc, rows)
    got = RH().week_health(store, acc, days)
    assert got["days_with_sleep"] == 6
    assert got["parts"]["sleep_regular"] == pytest.approx(10.0)
    # 没有心率数据：锻炼部分 None，总分 None
    assert got["days_with_strain"] == 0
    assert got["exercise"] is None and got["total"] is None
    assert got["parts"]["strain_fit"] is None and got["parts"]["volume"] is None


def test_week_health_timezone_of_account(store: Store) -> None:
    """同样的 UTC 入睡时间，伦敦账号按伦敦时间算（这里所有晚上都是当地 23:00 → 满分）。"""
    acc = int(store.add_account("ldn", "global", TZ_B))
    days = [D - timedelta(days=k) for k in range(5, 0, -1)]
    store.upsert(acc, [sleep_row(TZ_B, d, (23, 0), 8.0) for d in days])
    assert RH().week_health(store, acc, days)["parts"]["sleep_regular"] == pytest.approx(20.0)


def test_week_health_insufficient_sleep(hw: HealthWorld) -> None:
    """B：D−7 … D−1 只有 3 晚睡眠 → 睡眠两项 None、总分 None；锻炼照常。"""
    got = RH().week_health(hw.store, hw.b, LAST7)
    ref = ref_week(hw.store, hw.b, TZ_B, LAST7)
    assert got["days_with_sleep"] == 3
    assert got["parts"]["sleep_enough"] is None and got["parts"]["sleep_regular"] is None
    assert got["sleep"] is None and got["total"] is None
    assert got["exercise"] is not None
    assert_score_matches(got, ref)


def test_week_health_insufficient_strain(hw: HealthWorld) -> None:
    """A：这 7 天都没有心率采样 → 锻炼两项 None、总分 None；睡眠照常。"""
    days = sorted(ago(i) for i in (31, 29, 28, 26, 24, 23, 20))
    got = RH().week_health(hw.store, hw.a, days)
    ref = ref_week(hw.store, hw.a, TZ_A, days)
    assert got["days_with_strain"] == 0
    assert got["parts"]["strain_fit"] is None and got["parts"]["volume"] is None
    assert got["exercise"] is None and got["total"] is None
    assert got["sleep"] is not None
    assert_score_matches(got, ref)


def test_week_health_exactly_4_days_is_enough(hw: HealthWorld) -> None:
    """D−3 … D−1 加 D−5：睡眠 4 晚、负荷 4 天 → 两部分都有值。"""
    days = [ago(5), ago(3), ago(2), ago(1)]
    got = RH().week_health(hw.store, hw.a, days)
    ref = ref_week(hw.store, hw.a, TZ_A, days)
    assert (got["days_with_sleep"], got["days_with_strain"]) == (4, 4)
    assert_score_matches(got, ref)
    assert got["total"] is not None


def test_week_health_3_days_strain_is_not_enough(hw: HealthWorld) -> None:
    days = [ago(4), ago(3), ago(2), ago(1)]  # D−4 没有睡眠也没有心率
    got = RH().week_health(hw.store, hw.a, days)
    assert (got["days_with_sleep"], got["days_with_strain"]) == (3, 3)
    assert got["sleep"] is None and got["exercise"] is None and got["total"] is None


def test_week_health_empty_days(hw: HealthWorld) -> None:
    got = RH().week_health(hw.store, hw.a, [])
    assert got["total"] is None and got["sleep"] is None and got["exercise"] is None
    assert (got["days_with_sleep"], got["days_with_strain"]) == (0, 0)


def test_week_health_account_isolation(hw: HealthWorld) -> None:
    """B 的 shared-1（同 ID）心率区间不进入 A 的运动量；反之亦然。"""
    a = RH().week_health(hw.store, hw.a, LAST7)
    b = RH().week_health(hw.store, hw.b, LAST7)
    assert_score_matches(a, ref_week(hw.store, hw.a, TZ_A, LAST7))
    assert_score_matches(b, ref_week(hw.store, hw.b, TZ_B, LAST7))
    assert a["parts"] != b["parts"]


# ================================================================ report：health_trend


def week_days(monday: date, today: date, end: date | None = None) -> list[date]:
    last = monday + timedelta(days=6)
    if end is not None:
        last = min(last, end)
    return [monday + timedelta(days=k) for k in range(7) if monday + timedelta(days=k) < today
            and monday + timedelta(days=k) <= last]  # fmt: skip


def test_health_trend_natural_weeks(hw: HealthWorld) -> None:
    start = date(2026, 10, 26)  # 周一
    got = RH().health_trend(hw.store, hw.a, start, D, D)
    pts = got["points"]
    mondays = [date(2026, 10, 26), date(2026, 11, 2), date(2026, 11, 9), date(2026, 11, 16)]
    assert [str(p["week_start"]) for p in pts] == [m.isoformat() for m in mondays]
    for p, monday in zip(pts, mondays, strict=True):
        assert set(p) >= POINT_KEYS
        assert_score_matches(p, ref_week(hw.store, hw.a, TZ_A, week_days(monday, D)))


def test_health_trend_full_past_week_has_score(hw: HealthWorld) -> None:
    """11-09 … 11-15 整周都在今天之前：两部分都有值。"""
    pts = RH().health_trend(hw.store, hw.a, date(2026, 11, 9), date(2026, 11, 15), D)["points"]
    assert len(pts) == 1 and str(pts[0]["week_start"]) == "2026-11-09"
    assert pts[0]["total"] is not None
    assert_score_matches(pts[0], ref_week(hw.store, hw.a, TZ_A, week_days(date(2026, 11, 9), D)))


def test_health_trend_only_days_before_today(hw: HealthWorld) -> None:
    """本周（11-16 起）只用 11-16 … 11-19：睡眠 3 晚、负荷 3 天 → 都是 None。
    今天（11-20）有睡眠和高负荷，若被计入两部分都会有值。"""
    pts = RH().health_trend(hw.store, hw.a, date(2026, 11, 16), D, D)["points"]
    assert len(pts) == 1
    p = pts[0]
    assert p["sleep"] is None and p["exercise"] is None and p["total"] is None
    with_today = ref_week(hw.store, hw.a, TZ_A, [ago(i) for i in range(4, -1, -1)])
    assert with_today["sleep_enough"] is not None and with_today["strain_fit"] is not None


def test_health_trend_today_in_past_week(hw: HealthWorld) -> None:
    """today = 11-12（周四）：11-09 那周只用 11-09 … 11-11。"""
    today = date(2026, 11, 12)
    pts = RH().health_trend(hw.store, hw.a, date(2026, 11, 2), today, today)["points"]
    assert [str(p["week_start"]) for p in pts] == ["2026-11-02", "2026-11-09"]
    for p, monday in zip(pts, (date(2026, 11, 2), date(2026, 11, 9)), strict=True):
        assert_score_matches(p, ref_week(hw.store, hw.a, TZ_A, week_days(monday, today)))


def test_health_trend_start_midweek_includes_its_week(hw: HealthWorld) -> None:
    """start、end 都不是周一/周日：仍然从 start 所在的周排到 end 所在的周。"""
    pts = RH().health_trend(hw.store, hw.a, date(2026, 10, 29), date(2026, 11, 11), D)["points"]
    assert [str(p["week_start"]) for p in pts] == ["2026-10-26", "2026-11-02", "2026-11-09"]
    for p in pts:
        assert date.fromisoformat(str(p["week_start"])).weekday() == 0


def test_health_trend_future_week_is_none(hw: HealthWorld) -> None:
    pts = RH().health_trend(hw.store, hw.a, date(2026, 11, 16), date(2026, 11, 25), D)["points"]
    assert [str(p["week_start"]) for p in pts] == ["2026-11-16", "2026-11-23"]
    assert pts[1]["total"] is None and pts[1]["sleep"] is None and pts[1]["exercise"] is None


def test_health_trend_base_sleep_hours(hw: HealthWorld) -> None:
    monday = date(2026, 11, 9)
    pts = RH().health_trend(hw.store, hw.a, monday, monday, D, base_sleep_hours=9.0)["points"]
    assert_score_matches(pts[0], ref_week(hw.store, hw.a, TZ_A, week_days(monday, D), base=9.0))


def test_health_trend_account_isolation(hw: HealthWorld) -> None:
    monday = date(2026, 11, 9)
    pb = RH().health_trend(hw.store, hw.b, monday, monday, D)["points"][0]
    assert_score_matches(pb, ref_week(hw.store, hw.b, TZ_B, week_days(monday, D)))


# ================================================================ report：load_ratio_for


def test_load_ratio_for_matches_reference(hw: HealthWorld) -> None:
    got = RH().load_ratio_for(hw.store, hw.a, D)
    ref = ref_load_ratio(hw.store, hw.a, D)
    assert ref is not None
    assert got == pytest.approx(ref, abs=1e-9)


def test_load_ratio_for_excludes_today(hw: HealthWorld) -> None:
    """今天负荷 21：若计入（7 天 = D−6 … D 或 D … D−6），结果会不同。"""
    from garmin_recovery.report.daily import daily_summary

    got = RH().load_ratio_for(hw.store, hw.a, D)
    s = [daily_summary(hw.store, hw.a, D - timedelta(days=k)).strain.score for k in range(0, 29)]
    assert s[0] == pytest.approx(21.0)
    v7 = [x for x in s[0:7] if x is not None]
    v28 = [x for x in s[0:28] if x is not None]
    with_today = round((sum(v7) / len(v7)) / (sum(v28) / len(v28)), 2)
    assert with_today != got


def test_load_ratio_for_other_day(hw: HealthWorld) -> None:
    today = ago(3)
    assert RH().load_ratio_for(hw.store, hw.a, today) == pytest.approx(
        ref_load_ratio(hw.store, hw.a, today), abs=1e-9
    )


def test_load_ratio_for_insufficient_is_none(hw: HealthWorld) -> None:
    """B 只有 6 天心率 → 28 天里有负荷的 < 14 → None。"""
    assert RH().load_ratio_for(hw.store, hw.b, D) is None


def test_load_ratio_for_no_data(store: Store) -> None:
    acc = int(store.add_account("empty", "cn", TZ_A))
    assert RH().load_ratio_for(store, acc, D) is None


# ================================================================ API：/api/trends?metric=health


@pytest.fixture(scope="module")
def alice(hw: HealthWorld) -> Any:
    return hw.alice()


@pytest.fixture(scope="module")
def bob(hw: HealthWorld) -> Any:
    return hw.bob()


def mondays_between(start: date, end: date) -> list[str]:
    m = start - timedelta(days=start.weekday())
    out = []
    while m <= end:
        out.append(m.isoformat())
        m += timedelta(days=7)
    return out


@pytest.mark.parametrize("days", [7, 30, 90])
def test_api_trends_health_shape(hw: HealthWorld, alice: Any, days: int) -> None:
    r = alice.get("/api/trends", params={"metric": "health", "days": str(days)})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["metric"] == "health"
    assert body["days"] == days
    start = D - timedelta(days=days - 1)
    assert [p["week_start"] for p in body["points"]] == mondays_between(start, D)
    for p in body["points"]:
        assert set(p) >= POINT_KEYS
        assert set(p["parts"]) == PART_KEYS
    expected = RH().health_trend(hw.store, hw.a, start, D, D)["points"]
    for p, e in zip(body["points"], expected, strict=True):
        for k in ("total", "sleep", "exercise"):
            assert p[k] == (None if e[k] is None else pytest.approx(e[k], abs=1e-9))
        for k in PART_KEYS:
            ev = e["parts"][k]
            assert p["parts"][k] == (None if ev is None else pytest.approx(ev, abs=1e-9))


def test_api_trends_health_values(alice: Any, hw: HealthWorld) -> None:
    """30 天：11-09 那周是完整的过去一周，和参考值一致。"""
    body = alice.get("/api/trends", params={"metric": "health", "days": "30"}).json()
    p = next(p for p in body["points"] if p["week_start"] == "2026-11-09")
    assert p["total"] is not None
    assert_score_matches(p, ref_week(hw.store, hw.a, TZ_A, week_days(date(2026, 11, 9), D)))
    cur = next(p for p in body["points"] if p["week_start"] == "2026-11-16")
    assert cur["total"] is None  # 本周只到昨天，数据不足


@pytest.mark.parametrize("days", ["14", "0", "abc", "-7", "", None])
def test_api_trends_health_invalid_days(alice: Any, days: str | None) -> None:
    params = {"metric": "health"}
    if days is not None:
        params["days"] = days
    r = alice.get("/api/trends", params=params)
    assert r.status_code == 422, r.text


def test_api_trends_health_requires_login(hw: HealthWorld) -> None:
    r = hw.client().get("/api/trends", params={"metric": "health", "days": "30"})
    assert r.status_code == 401


def test_api_trends_health_isolation(bob: Any, hw: HealthWorld) -> None:
    body = bob.get("/api/trends", params={"metric": "health", "days": "30"}).json()
    p = next(p for p in body["points"] if p["week_start"] == "2026-11-09")
    assert_score_matches(p, ref_week(hw.store, hw.b, TZ_B, week_days(date(2026, 11, 9), D)))
    a = RH().health_trend(hw.store, hw.a, date(2026, 11, 9), date(2026, 11, 9), D)["points"][0]
    assert p["parts"] != a["parts"]


def test_api_trends_health_uses_user_base_sleep_hours() -> None:
    w = HealthWorld()
    c = w.alice()
    r = c.patch("/api/me/settings", json={"base_sleep_hours": 9.0})
    assert r.status_code == 200, r.text
    body = c.get("/api/trends", params={"metric": "health", "days": "30"}).json()
    p = next(p for p in body["points"] if p["week_start"] == "2026-11-09")
    assert_score_matches(p, ref_week(w.store, w.a, TZ_A, week_days(date(2026, 11, 9), D), base=9.0))


def test_api_trends_other_metrics_unchanged(alice: Any) -> None:
    assert alice.get("/api/trends", params={"metric": "strain", "days": "7"}).status_code == 200
    assert alice.get("/api/trends", params={"metric": "nope", "days": "7"}).status_code == 422


# ================================================================ API：/api/today 的 load_ratio


def test_api_today_strain_load_ratio(alice: Any, hw: HealthWorld) -> None:
    r = alice.get("/api/today")
    assert r.status_code == 200, r.text
    strain = r.json()["strain"]
    assert "load_ratio" in strain
    ref = ref_load_ratio(hw.store, hw.a, D)
    assert strain["load_ratio"] == pytest.approx(ref, abs=1e-9)
    assert strain["load_ratio"] == pytest.approx(RH().load_ratio_for(hw.store, hw.a, D), abs=1e-9)
    assert "score" in strain  # 原有字段保留


def test_api_today_load_ratio_null_when_insufficient(bob: Any) -> None:
    strain = bob.get("/api/today").json()["strain"]
    assert "load_ratio" in strain
    assert strain["load_ratio"] is None


def test_api_today_load_ratio_above_threshold() -> None:
    """最近 7 天加量（D−1 … D−7 每天 3 小时 178 bpm，更早的日子只有 20 分钟 120 bpm）
    → 负荷比 > 1.5，数值与参考一致。"""
    from healthworld import STRAIN_A
    from webworld import day_samples

    w = HealthWorld()
    extra: list[Any] = []
    for i in range(1, 8):
        extra += day_samples(TZ_A, ago(i), [(6, 0, 9, 0, 178)])
    for i in STRAIN_A:
        if i > 7:
            extra += day_samples(TZ_A, ago(i), [(7, 0, 7, 20, 120)])
    w.store.upsert(w.a, extra)
    ref = ref_load_ratio(w.store, w.a, D)
    assert ref is not None and ref > 1.5
    strain = w.alice().get("/api/today").json()["strain"]
    assert strain["load_ratio"] == pytest.approx(ref, abs=1e-9)


def test_api_today_requires_login(hw: HealthWorld) -> None:
    assert hw.client().get("/api/today").status_code == 401


def test_load_ratio_precision(hw: HealthWorld) -> None:
    got = RH().load_ratio_for(hw.store, hw.a, D)
    assert got is not None and math.isclose(got, round(got, 2), abs_tol=1e-9)
