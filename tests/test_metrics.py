"""metrics/ 纯函数的验收测试（docs/specs/metrics.md）。

只使用规格「Python 接口」里定义的名字和字段。模块在测试函数内部延迟导入，
这样功能未实现时只有本文件的测试失败，不影响其他测试的收集。

对应验收标准：
- 基线：13 天 None / 14 天有值；None 被忽略；标准差下限
- 恢复分：中点 = 50；单调性；1–99；分档边界 33/34、66/67；no_hrv / baseline_building；
  无静息心率 z_rhr = 0；resp_elevated 不改变分数
- 负荷：no_hr_samples 与"全部低于阈值 → 0"分别验收；单调性、上限 21；间隔 > 5 分钟按 5 分钟；
  低于静息心率 HRr = 0；男女系数；拆分之和 = 总负荷；总 TRIMP 为 0 时贡献为 0
- 最大心率优先级；no_max_hr
- 建议负荷区间三档边界；恢复分 None → None
- 睡眠需求：负荷 ≤ 10 无加成、负荷 21 加成 0.75 小时、睡眠债上限 1 小时
- 睡眠表现：上限 1.0；无睡眠数据 None
- metrics/ 不访问数据库和网络
- docstring 写明公式和参考来源
"""

from __future__ import annotations

import ast
import importlib
import inspect
import math
import sqlite3
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from statistics import NormalDist, mean, pstdev, stdev
from types import ModuleType
from typing import Any

import pytest

PHI = NormalDist()
TODAY = date(2026, 11, 21)
T0 = datetime(2026, 11, 20, 0, 0, tzinfo=UTC)
REST = 50
MAXHR = 190  # 心率储备 140


def M(name: str) -> ModuleType:
    """延迟导入 garmin_recovery.metrics.<name>。"""
    return importlib.import_module(f"garmin_recovery.metrics.{name}")


# ================================================================ 基线


def test_baseline_13_valid_days_is_none() -> None:
    b = M("baseline").baseline([50.0] * 13 + [None] * 17, sd_floor=1.0)
    assert b is None


def test_baseline_14_valid_days_returns_value() -> None:
    b = M("baseline").baseline([50.0] * 14, sd_floor=1.0)
    assert b is not None
    assert b.n == 14
    assert b.mean == pytest.approx(50.0)


def test_baseline_ignores_none_values() -> None:
    vals: list[float | None] = []
    for i in range(20):
        vals.append(float(40 + i))
        vals.append(None)
    b = M("baseline").baseline(vals, sd_floor=0.01)
    assert b is not None
    assert b.n == 20
    assert b.mean == pytest.approx(mean(40 + i for i in range(20)))


def test_baseline_none_values_do_not_count_towards_min_days() -> None:
    # 30 个位置，只有 13 个有值 -> 仍然是"建立中"
    vals: list[float | None] = [None] * 30
    for i in range(13):
        vals[i * 2] = 50.0
    assert M("baseline").baseline(vals, sd_floor=1.0) is None


def test_baseline_min_days_parameter() -> None:
    bl = M("baseline").baseline
    assert bl([50.0] * 5, sd_floor=1.0, min_days=5) is not None
    assert bl([50.0] * 4, sd_floor=1.0, min_days=5) is None


def test_baseline_log_uses_natural_log() -> None:
    vals = [40.0, 60.0] * 10
    b = M("baseline").baseline(vals, log=True, sd_floor=0.05)
    assert b is not None
    logs = [math.log(v) for v in vals]
    assert b.mean == pytest.approx(mean(logs))
    # 总体或样本标准差规格未规定，两者之间都接受
    assert pstdev(logs) - 1e-9 <= b.sd <= stdev(logs) + 1e-9


def test_baseline_sd_floor_applied_when_constant() -> None:
    b = M("baseline").baseline([52.0] * 30, sd_floor=1.0)
    assert b is not None
    assert b.sd == pytest.approx(1.0)


def test_baseline_sd_floor_applied_when_small_variation() -> None:
    vals = [52.0, 52.2] * 15  # 标准差约 0.1 < 1.0
    b = M("baseline").baseline(vals, sd_floor=1.0)
    assert b is not None
    assert b.sd == pytest.approx(1.0)


def test_baseline_log_sd_floor() -> None:
    b = M("baseline").baseline([50.0, 50.5] * 15, log=True, sd_floor=0.05)
    assert b is not None  # ln 标准差约 0.005 < 0.05
    assert b.sd == pytest.approx(0.05)


def test_baseline_sd_above_floor_kept() -> None:
    vals = [48.0, 56.0] * 15  # 标准差约 4
    b = M("baseline").baseline(vals, sd_floor=1.0)
    assert b is not None
    assert b.sd > 1.0
    assert pstdev(vals) - 1e-9 <= b.sd <= stdev(vals) + 1e-9


# ================================================================ 恢复分

HRV_FLAT = [50.0] * 30
RHR_FLAT = [52.0] * 30
RESP_FLAT = [15.0] * 30


def rec(
    hrv: float | None = 50.0,
    rhr: float | None = 52.0,
    sleep: float | None = 0.85,
    resp: float | None = None,
    hrv_history: Any = None,
    rhr_history: Any = None,
    resp_history: Any = None,
) -> Any:
    return M("recovery").recovery(
        hrv=hrv,
        rhr=rhr,
        sleep_performance=sleep,
        resp=resp,
        hrv_history=HRV_FLAT if hrv_history is None else hrv_history,
        rhr_history=RHR_FLAT if rhr_history is None else rhr_history,
        resp_history=RESP_FLAT if resp_history is None else resp_history,
    )


def test_recovery_midpoint_example_is_50() -> None:
    """规格例子：30 天 HRV 全 50、静息心率全 52；今日 50 / 52、睡眠表现 0.85 -> 50 分。"""
    r = rec()
    assert r.score == 50
    assert r.zone == "yellow"
    assert r.reason is None
    assert r.z_hrv == pytest.approx(0.0, abs=1e-9)
    assert r.z_rhr == pytest.approx(0.0, abs=1e-9)
    assert r.sleep_term == pytest.approx(0.0, abs=1e-9)


def test_recovery_midpoint_with_varied_history() -> None:
    hrv_hist = [40.0, 60.0] * 15
    rhr_hist = [50.0, 54.0] * 15
    hrv_today = math.exp(mean(math.log(v) for v in hrv_hist))
    r = rec(hrv=hrv_today, rhr=52.0, hrv_history=hrv_hist, rhr_history=rhr_hist)
    assert r.score == 50


def test_recovery_exact_formula() -> None:
    # 基线恒定 -> 标准差取下限：ln HRV 0.05，静息心率 1.0
    r = rec(hrv=52.0, rhr=53.0, sleep=0.95)
    z_hrv = math.log(52 / 50) / 0.05
    z_rhr = 1.0
    s = 1.0
    assert r.z_hrv == pytest.approx(z_hrv)
    assert r.z_rhr == pytest.approx(z_rhr)
    assert r.sleep_term == pytest.approx(s)
    expected = round(100 * PHI.cdf(0.60 * z_hrv - 0.25 * z_rhr + 0.15 * s))
    assert r.score == expected


@pytest.mark.parametrize(
    ("perf", "term"),
    [(0.85, 0.0), (0.95, 1.0), (1.0, 1.5), (0.75, -1.0), (0.65, -2.0), (0.3, -2.0)],
)
def test_recovery_sleep_term_clamped(perf: float, term: float) -> None:
    assert rec(sleep=perf).sleep_term == pytest.approx(term)


def test_recovery_no_sleep_data_sleep_term_zero() -> None:
    r = rec(sleep=None)
    assert r.sleep_term == pytest.approx(0.0)
    assert r.score == 50


def test_recovery_monotonic_in_hrv() -> None:
    hrv_hist = [40.0, 60.0] * 15
    scores = [rec(hrv=h, hrv_history=hrv_hist).score for h in (30, 40, 45, 50, 55, 60, 75)]
    assert scores == sorted(scores)
    assert scores[0] < scores[-1]


def test_recovery_monotonic_in_rhr_decreasing() -> None:
    rhr_hist = [48.0, 56.0] * 15
    scores = [rec(rhr=x, rhr_history=rhr_hist).score for x in (44, 48, 52, 56, 60)]
    assert scores == sorted(scores, reverse=True)
    assert scores[0] > scores[-1]


def test_recovery_monotonic_in_sleep() -> None:
    hrv_hist = [40.0, 60.0] * 15
    rhr_hist = [48.0, 56.0] * 15
    scores = [
        rec(sleep=p, hrv_history=hrv_hist, rhr_history=rhr_hist).score
        for p in (0.5, 0.7, 0.8, 0.85, 0.9, 1.0)
    ]
    assert scores == sorted(scores)
    assert scores[0] < scores[-1]


def test_recovery_always_between_1_and_99() -> None:
    hi = rec(hrv=500.0, rhr=30.0, sleep=1.0)
    lo = rec(hrv=5.0, rhr=100.0, sleep=0.1)
    assert hi.score == 99
    assert hi.zone == "green"
    assert lo.score == 1
    assert lo.zone == "red"
    for h in (5, 20, 35, 45, 50, 55, 70, 120, 500):
        s = rec(hrv=float(h)).score
        assert 1 <= s <= 99


def _hrv_for_score(k: int) -> float:
    """HRV 基线恒定 50（标准差下限 0.05）、静息心率 = 基线、睡眠项 0 时，得到 k 分的 HRV。"""
    c = PHI.inv_cdf(k / 100)
    return 50.0 * math.exp(0.05 * c / 0.60)


@pytest.mark.parametrize(
    ("k", "zone"),
    [(1, "red"), (33, "red"), (34, "yellow"), (50, "yellow"), (66, "yellow"), (67, "green"),
     (99, "green")],
)  # fmt: skip
def test_recovery_zone_boundaries(k: int, zone: str) -> None:
    r = rec(hrv=_hrv_for_score(k))
    assert r.score == k
    assert r.zone == zone


def test_recovery_zone_consistent_with_score() -> None:
    for h in range(30, 80):
        r = rec(hrv=float(h), hrv_history=[40.0, 60.0] * 15)
        expected = "red" if r.score <= 33 else "yellow" if r.score <= 66 else "green"
        assert r.zone == expected


def test_recovery_no_hrv_today() -> None:
    r = rec(hrv=None)
    assert r.score is None
    assert r.zone is None
    assert r.reason == "no_hrv"


def test_recovery_baseline_building_13_days() -> None:
    r = rec(hrv_history=[50.0] * 13 + [None] * 17)
    assert r.score is None
    assert r.zone is None
    assert r.reason == "baseline_building"


def test_recovery_baseline_ready_14_days() -> None:
    r = rec(hrv_history=[50.0] * 14 + [None] * 16)
    assert r.score == 50
    assert r.reason is None


def test_recovery_no_rhr_today_z_rhr_zero() -> None:
    hrv_hist = [40.0, 60.0] * 15
    r = rec(hrv=55.0, rhr=None, hrv_history=hrv_hist)
    assert r.z_rhr == 0
    assert r.score is not None
    # 与"静息心率正好等于基线均值"相同
    assert r.score == rec(hrv=55.0, rhr=52.0, hrv_history=hrv_hist).score


def test_recovery_ranges() -> None:
    r = rec()
    assert r.hrv_range is not None and r.rhr_range is not None
    lo, hi = r.hrv_range
    assert lo == pytest.approx(50 * math.exp(-0.05))
    assert hi == pytest.approx(50 * math.exp(0.05))
    assert r.rhr_range == pytest.approx((51.0, 53.0))


def test_recovery_resp_elevated_alert_does_not_change_score() -> None:
    base = rec(hrv=53.0, resp=None)
    up = rec(hrv=53.0, resp=16.0)  # 比 30 天均值 15.0 高 1.0
    much = rec(hrv=53.0, resp=18.5)
    assert "resp_elevated" in up.alerts
    assert "resp_elevated" in much.alerts
    assert up.score == base.score == much.score


def test_recovery_resp_below_threshold_no_alert() -> None:
    assert "resp_elevated" not in rec(resp=15.9).alerts
    assert "resp_elevated" not in rec(resp=14.0).alerts
    assert "resp_elevated" not in rec(resp=None).alerts


def test_recovery_alerts_is_tuple() -> None:
    assert isinstance(rec(resp=17.0).alerts, tuple)


# ================================================================ 建议负荷区间


@pytest.mark.parametrize(
    ("score", "target"),
    [(99, (14, 18)), (67, (14, 18)), (66, (10, 14)), (50, (10, 14)), (34, (10, 14)),
     (33, (5, 10)), (1, (5, 10))],
)  # fmt: skip
def test_strain_target_zones(score: int, target: tuple[float, float]) -> None:
    assert M("recovery").strain_target(score) == pytest.approx(target)


def test_strain_target_none() -> None:
    assert M("recovery").strain_target(None) is None


# ================================================================ 最大心率


def test_max_hr_profile_first() -> None:
    assert M("strain").max_hr(195, [182, 176], 1990, TODAY) == 195


def test_max_hr_activity_max_second() -> None:
    assert M("strain").max_hr(None, [170, None, 182, 176], 1990, TODAY) == 182


def test_max_hr_tanaka_third() -> None:
    mh = M("strain").max_hr
    assert mh(None, [], 1996, TODAY) == 187  # 208 - 0.7 * 30
    assert mh(None, [None, None], 1986, TODAY) == 180  # 208 - 0.7 * 40


def test_max_hr_none_when_nothing() -> None:
    mh = M("strain").max_hr
    assert mh(None, [], None, TODAY) is None
    assert mh(None, [None], None, TODAY) is None


# ================================================================ 负荷

A_MALE, B_MALE = 0.64, 1.92
A_FEMALE, B_FEMALE = 0.86, 1.67


def per_min(hrr: float, female: bool = False) -> float:
    a, b = (A_FEMALE, B_FEMALE) if female else (A_MALE, B_MALE)
    return hrr * a * math.exp(b * hrr)


def score_of(trimp: float) -> float:
    return min(21.0, round(21 * math.log(1 + trimp) / math.log(1 + 1900), 1))


def samples(bpms: list[int], step_min: float = 1.0, start: datetime = T0) -> list[Any]:
    return [(start + timedelta(minutes=i * step_min), b) for i, b in enumerate(bpms)]


LOW = 55  # HRr = 5/140 < 0.40；放在序列末尾，使最后一个点（没有"下一个点"）不贡献 TRIMP


def strain(
    smp: list[Any],
    rest: float | None = REST,
    mx: int | None = MAXHR,
    sex: str | None = "MALE",
    acts: list[Any] | None = None,
) -> Any:
    return M("strain").strain(smp, rest, mx, sex, acts or [])


def test_strain_no_samples_is_none() -> None:
    s = strain([])
    assert s.score is None
    assert s.reason == "no_hr_samples"


def test_strain_all_below_threshold_is_zero() -> None:
    # 包含 HRr 0.2–0.4 的日常走动（旧阈值 0.20 下会计入），最高 HRr = 55/140 ≈ 0.393 < 0.40
    s = strain(samples([60, 80, 90, 100, 105, 60] * 20))
    assert s.score == 0
    assert s.score is not None
    assert s.reason is None
    assert s.trimp == pytest.approx(0.0)


def test_strain_exact_trimp_male() -> None:
    s = strain(samples([120] * 60 + [LOW]))  # HRr = 0.5，60 分钟
    trimp = 60 * per_min(0.5)
    assert s.trimp == pytest.approx(trimp)
    assert s.score == pytest.approx(score_of(trimp))
    assert s.reason is None


def test_strain_threshold_inclusive_at_040() -> None:
    s = strain(samples([106] * 10 + [LOW]))  # HRr = 56/140 = 0.40，计入
    assert s.trimp == pytest.approx(10 * per_min(0.4))


def test_strain_just_below_threshold_excluded() -> None:
    s = strain(samples([105] * 10 + [LOW]))  # HRr = 55/140 ≈ 0.393 < 0.40，不计入
    assert s.trimp == pytest.approx(0.0)
    assert s.score == 0


def test_strain_threshold_behaviour_039_vs_040() -> None:
    # 静息 50、最大 150（储备 100）：89 bpm → HRr 0.39，90 bpm → HRr 0.40
    below = strain(samples([89] * 30 + [LOW]), rest=50, mx=150)
    at = strain(samples([90] * 30 + [LOW]), rest=50, mx=150)
    assert below.trimp == pytest.approx(0.0)
    assert below.score == 0
    assert at.trimp == pytest.approx(30 * per_min(0.4))
    assert at.score is not None and at.score > 0


def _samples_with_trimp(target: float) -> list[Any]:
    """HRr = 1.0（190 bpm）的连续采样，最后一个间隔取小数分钟，使 TRIMP 恰好为 target。"""
    minutes = target / per_min(1.0)
    n = int(minutes)
    smp = samples([MAXHR] * (n + 1))
    smp.append((T0 + timedelta(minutes=minutes), LOW))
    return smp


def test_strain_trimp_ref_is_1900() -> None:
    at_ref = strain(_samples_with_trimp(1900.0))
    assert at_ref.trimp == pytest.approx(1900.0, rel=1e-6)
    assert at_ref.score == pytest.approx(21.0)  # 21 × ln(1901) / ln(1901)
    # 低于基准时负荷 < 21，并且按 ln(1 + 1900) 归一化（旧基准 1500 会得到 21.0 / 19.8）
    below = strain(_samples_with_trimp(1700.0))
    assert below.score == pytest.approx(20.7)
    mid = strain(_samples_with_trimp(1000.0))
    assert mid.score == pytest.approx(19.2)


def test_strain_below_resting_hrr_zero() -> None:
    s = strain(samples([40, 30, 45, 49] * 10))
    assert s.trimp == pytest.approx(0.0)
    assert s.score == 0


def test_strain_hrr_clamped_at_1() -> None:
    s = strain(samples([210] * 10 + [LOW]))
    assert s.trimp == pytest.approx(10 * per_min(1.0))


def test_strain_gap_over_5_minutes_counts_as_5() -> None:
    gap20 = strain(samples([120, LOW], step_min=20))
    gap5 = strain(samples([120, LOW], step_min=5))
    gap3 = strain(samples([120, LOW], step_min=3))
    assert gap20.trimp == pytest.approx(5 * per_min(0.5))
    assert gap5.trimp == pytest.approx(5 * per_min(0.5))
    assert gap3.trimp == pytest.approx(3 * per_min(0.5))


def test_strain_irregular_intervals() -> None:
    smp = [
        (T0, 120),
        (T0 + timedelta(minutes=2), 120),
        (T0 + timedelta(minutes=3), 120),
        (T0 + timedelta(minutes=63), 120),  # 前一个间隔 60 分钟 -> 按 5 分钟
        (T0 + timedelta(minutes=65), LOW),
    ]
    s = strain(smp)
    assert s.trimp == pytest.approx((2 + 1 + 5 + 2) * per_min(0.5))


def test_strain_monotonic_in_heart_rate() -> None:
    scores = [strain(samples([hr] * 60 + [LOW])).score for hr in (110, 120, 130, 150, 170, 190)]
    assert all(a < b for a, b in zip(scores, scores[1:], strict=False))


def test_strain_monotonic_in_duration() -> None:
    scores = [strain(samples([130] * n + [LOW])).score for n in (5, 15, 30, 60, 120, 240)]
    assert all(a < b for a, b in zip(scores, scores[1:], strict=False))


def test_strain_capped_at_21() -> None:
    s = strain(samples([190] * 1440 + [LOW]))  # TRIMP ≈ 6285，远大于 1900
    assert s.trimp > 3 * 1900
    assert s.score == pytest.approx(21.0)


def test_strain_female_coefficients() -> None:
    smp = samples([120] * 60 + [LOW])
    f = strain(smp, sex="FEMALE")
    m = strain(smp, sex="MALE")
    assert f.trimp == pytest.approx(60 * per_min(0.5, female=True))
    assert m.trimp == pytest.approx(60 * per_min(0.5))
    assert f.trimp != pytest.approx(m.trimp)


def test_strain_unknown_sex_as_male() -> None:
    smp = samples([140] * 45 + [LOW])
    assert strain(smp, sex=None).trimp == pytest.approx(strain(smp, sex="MALE").trimp)
    assert strain(smp, sex=None).score == strain(smp, sex="MALE").score


def test_strain_no_resting_hr() -> None:
    s = strain(samples([120] * 30 + [LOW]), rest=None)
    assert s.score is None
    assert s.reason == "no_resting_hr"


def test_strain_no_max_hr() -> None:
    s = strain(samples([120] * 30 + [LOW]), mx=None)
    assert s.score is None
    assert s.reason == "no_max_hr"


def _split_case() -> tuple[list[Any], list[Any], float, float]:
    # 0–19 分钟 115 bpm，20–39 分钟 160 bpm（运动 a1 期间），40–59 分钟 115 bpm
    # 115 bpm：HRr = 65/140 ≈ 0.46 ≥ 0.40，使日常部分 TRIMP 不为 0
    bpms = [115] * 20 + [160] * 20 + [115] * 20 + [LOW]
    smp = samples(bpms)
    act = [("a1", T0 + timedelta(minutes=20), 19.5 * 60)]  # [20:00, 39:30]
    act_trimp = 20 * per_min(110 / 140)
    other_trimp = 40 * per_min(65 / 140)
    return smp, act, act_trimp, other_trimp


def test_strain_split_sums_to_total() -> None:
    smp, act, act_trimp, other_trimp = _split_case()
    s = strain(smp, acts=act)
    assert s.trimp == pytest.approx(act_trimp + other_trimp)
    assert s.score == pytest.approx(score_of(act_trimp + other_trimp))
    assert set(s.activity_scores) == {"a1"}
    assert s.other_score is not None
    assert abs(sum(s.activity_scores.values()) + s.other_score - s.score) <= 0.1


def test_strain_split_proportional_to_trimp() -> None:
    smp, act, act_trimp, other_trimp = _split_case()
    s = strain(smp, acts=act)
    total = act_trimp + other_trimp
    assert s.activity_scores["a1"] == pytest.approx(s.score * act_trimp / total, abs=0.051)
    assert s.other_score == pytest.approx(s.score * other_trimp / total, abs=0.051)
    assert s.activity_scores["a1"] > s.other_score


def test_strain_split_multiple_activities() -> None:
    bpms = [150] * 30 + [115] * 30 + [170] * 30 + [115] * 30 + [LOW]  # 115 bpm 高于阈值
    smp = samples(bpms)
    acts = [
        ("run", T0, 29.5 * 60),
        ("ride", T0 + timedelta(minutes=60), 29.5 * 60),
    ]
    s = strain(smp, acts=acts)
    assert set(s.activity_scores) == {"run", "ride"}
    assert s.activity_scores["ride"] > s.activity_scores["run"] > 0
    assert abs(sum(s.activity_scores.values()) + s.other_score - s.score) <= 0.1


def test_strain_split_zero_trimp_with_activity() -> None:
    smp = samples([60, 70, 75] * 20)
    s = strain(smp, acts=[("a1", T0 + timedelta(minutes=10), 1200.0)])
    assert s.score == 0
    assert s.activity_scores.get("a1", 0.0) == 0
    assert all(v == 0 for v in s.activity_scores.values())
    assert s.other_score == 0


def test_strain_no_activity_all_other() -> None:
    s = strain(samples([130] * 40 + [LOW]))
    assert s.activity_scores == {}
    assert s.other_score == pytest.approx(s.score, abs=0.1)


# ================================================================ 睡眠需求 / 睡眠表现


def need(base: float, strain_today: float | None, nights: list[float | None]) -> float:
    return float(M("sleep").sleep_need_hours(base, strain_today, nights))


@pytest.mark.parametrize("st", [0.0, 5.0, 9.9, 10.0])
def test_sleep_need_no_bonus_when_strain_le_10(st: float) -> None:
    assert need(7.5, st, [7.5, 7.5, 7.5]) == pytest.approx(7.5)


def test_sleep_need_bonus_at_21_is_075() -> None:
    assert need(7.5, 21.0, [7.5, 7.5, 7.5]) == pytest.approx(8.25)


def test_sleep_need_bonus_linear() -> None:
    assert need(7.5, 15.5, [8.0, 8.0, 8.0]) == pytest.approx(7.5 + 5.5 / 11 * 0.75)


def test_sleep_need_debt_one_third() -> None:
    assert need(7.5, 0.0, [6.5, 7.5, 8.5]) == pytest.approx(7.5 + 1 / 3)
    assert need(7.5, 0.0, [7.0, 7.0, 7.0]) == pytest.approx(8.0)


def test_sleep_need_oversleep_does_not_offset_debt() -> None:
    assert need(7.5, 0.0, [9.5, 6.5, 7.5]) == pytest.approx(7.5 + 1 / 3)


def test_sleep_need_debt_capped_at_1_hour() -> None:
    assert need(7.5, 0.0, [6.0, 6.0, 6.0]) == pytest.approx(8.5)  # 1.5 -> 1
    assert need(7.5, 0.0, [3.0, 3.0, 3.0]) == pytest.approx(8.5)


def test_sleep_need_bonus_plus_debt() -> None:
    assert need(7.5, 21.0, [4.0, 4.0, 4.0]) == pytest.approx(7.5 + 0.75 + 1.0)


def test_sleep_need_uses_base_hours() -> None:
    assert need(8.0, 0.0, [8.0, 8.0, 8.0]) == pytest.approx(8.0)
    assert need(8.0, 0.0, [7.0, 7.0, 7.0]) == pytest.approx(9.0)


def test_sleep_performance_ratio() -> None:
    assert M("sleep").sleep_performance(6.0, 7.5) == pytest.approx(0.8)
    assert M("sleep").sleep_performance(7.0, 8.0) == pytest.approx(0.875)


def test_sleep_performance_capped_at_1() -> None:
    assert M("sleep").sleep_performance(7.5, 7.5) == pytest.approx(1.0)
    assert M("sleep").sleep_performance(10.0, 7.5) == pytest.approx(1.0)


def test_sleep_performance_none_without_sleep() -> None:
    assert M("sleep").sleep_performance(None, 7.5) is None


# ================================================================ 架构约束

METRIC_MODULES = ("baseline", "recovery", "strain", "sleep")


def _imported_names(mod: ModuleType) -> set[str]:
    src = Path(inspect.getfile(mod)).read_text(encoding="utf-8")
    names: set[str] = set()
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.Import):
            names.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


@pytest.mark.parametrize("name", METRIC_MODULES)
def test_metrics_modules_do_not_import_db_or_network(name: str) -> None:
    names = _imported_names(M(name))
    forbidden = (
        "sqlite3", "garmin_recovery.storage", "garmin_recovery.ingest", "garmin_recovery.report",
        "garmin_recovery.sync", "socket", "requests", "httpx", "urllib", "garminconnect",
    )  # fmt: skip
    for n in names:
        assert not any(n == f or n.startswith(f + ".") for f in forbidden), n
    # 相对导入 storage（from ..storage import ...）也不允许
    src = Path(inspect.getfile(M(name))).read_text(encoding="utf-8")
    assert "storage" not in {
        node.module
        for node in ast.walk(ast.parse(src))
        if isinstance(node, ast.ImportFrom) and node.level > 0 and node.module
    }


def test_metrics_callable_without_store_or_db(monkeypatch: pytest.MonkeyPatch) -> None:
    def _no_db(*a: Any, **k: Any) -> Any:
        raise AssertionError("metrics must not open a database")

    mods = {n: M(n) for n in METRIC_MODULES}
    monkeypatch.setattr(sqlite3, "connect", _no_db)
    mods["baseline"].baseline([50.0] * 20, sd_floor=1.0)
    mods["recovery"].recovery(55.0, 50.0, 0.9, 15.0, HRV_FLAT, RHR_FLAT, RESP_FLAT)
    mods["recovery"].strain_target(70)
    mods["strain"].max_hr(None, [180], 1990, TODAY)
    mods["strain"].strain(samples([130] * 10 + [LOW]), 50, 190, None, [])
    mods["sleep"].sleep_need_hours(7.5, 12.0, [7.0, 7.0, 7.0])
    mods["sleep"].sleep_performance(7.0, 8.0)


# ================================================================ docstring


@pytest.mark.parametrize(
    ("module", "func", "keywords"),
    [
        ("baseline", "baseline", ("Plews",)),
        ("recovery", "recovery", ("Plews",)),
        ("strain", "strain", ("Banister", "TRIMP")),
        ("strain", "max_hr", ("Tanaka",)),
        ("sleep", "sleep_need_hours", ()),
        ("sleep", "sleep_performance", ()),
    ],
)
def test_formula_docstrings(module: str, func: str, keywords: tuple[str, ...]) -> None:
    doc = inspect.getdoc(getattr(M(module), func))
    assert doc and doc.strip(), f"{module}.{func} has no docstring"
    for kw in keywords:
        assert kw in doc, f"{module}.{func} docstring should cite {kw}"
