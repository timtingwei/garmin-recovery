"""energy-simple：report/energy.py（docs/specs/energy-simple.md 第 0、1、2、4.2、6 节和验收标准）。

数据集见 tests/simpleworld.py，全部虚构。D = 2026-11-20（周五），本周一 MON = D − 4，
上周一 PREV_MON = D − 11。只用规格里的公开接口：energy_day、deficit_calendar、kcal_trend、
weight_progress、eta_trend。
"""

from __future__ import annotations

import math
import re
from datetime import date, timedelta
from typing import Any

import pytest
from simpleworld import (
    A_W,
    A_W_TODAY,
    B_W,
    C_EXAMPLE,
    CORRECTION_KEYS,
    EXPLAIN_KEYS,
    KCAL_PER_KG,
    MON,
    NEED_LOGGED,
    NEED_SPAN,
    NEED_WEIGH_INS,
    PAST_BREAKDOWN_KEYS,
    PER_DAY,
    PREV_MON,
    PROGRESS_KEYS,
    REMOVED_EXPLAIN_KEYS,
    REMOVED_PROGRESS_KEYS,
    TODAY_BREAKDOWN_KEYS,
    SimpleWorld,
    ago,
    c_of,
    cal_days,
    corr,
    ds,
    eday,
    gf,
    kcal_points,
    lsq_slope,
    progress,
    ref_days_actual,
    ref_days_plan,
    ref_trend,
    report,
    text_of,
)
from webworld import D

TARGET = 80.02  # enable() 默认数据：今天趋势 ≈ 86.65 → R ≈ 6.63


def R() -> Any:
    return report()


def enabled(**kw: Any) -> SimpleWorld:
    w = SimpleWorld()
    w.enable(**kw)
    return w


def sentence(c: dict[str, Any]) -> str:
    s = c["sentence"]
    assert isinstance(s, str) and s, c
    return text_of(s)


# ================================================================ 0 手表消耗 W


def test_past_w_is_active_plus_garmin_bmr() -> None:
    """验收「过去的日子 W = active + Garmin bmr」（c = 1：没有饮食记录）；
    burn_breakdown 过去 {kind: past, garmin_active, garmin_bmr, c, total}（k 改名为 c）。"""
    w = SimpleWorld()
    e = eday(w, ago(3))
    assert gf(e, "calibration_k") == pytest.approx(1.0)
    assert gf(e, "projected_burn") == pytest.approx(A_W)
    bd = gf(e, "burn_breakdown")
    assert set(bd) >= PAST_BREAKDOWN_KEYS
    assert "k" not in bd
    assert bd["kind"] == "past"
    assert bd["garmin_active"] == pytest.approx(400.0)
    assert bd["garmin_bmr"] == pytest.approx(1600.0)
    assert bd["c"] == pytest.approx(1.0)
    assert bd["total"] == pytest.approx(A_W)


def test_past_w_uses_raw_bmr_above_b_ref() -> None:
    """0.1：W 用当天的原值，Garmin bmr 高于 b_ref 也不截断（旧口径 f = 1 → active + b_ref）。"""
    w = SimpleWorld()
    w.stats(w.a, ago(3), 8000, 400, 2500)
    e = eday(w, ago(3))
    assert gf(e, "projected_burn") == pytest.approx(2900.0)
    assert gf(e, "burn_breakdown")["garmin_bmr"] == pytest.approx(2500.0)


@pytest.mark.parametrize(("bmr", "expected"), [(1439, None), (1440, 1840.0), (1441, 1841.0)])
def test_past_w_sync_threshold(bmr: int, expected: float | None) -> None:
    """验收「Garmin bmr < 0.9 × b_ref → None；= 0.9 × b_ref → 有值」：b_ref = 1600 → 1440。"""
    w = SimpleWorld()
    w.stats(w.a, ago(5), 8000, 400, bmr)
    e = eday(w, ago(5))
    if expected is None:
        assert gf(e, "projected_burn") is None
        assert gf(e, "burn_breakdown") is None
        assert gf(e, "deficit_kcal") is None
    else:
        assert gf(e, "projected_burn") == pytest.approx(expected)


@pytest.mark.parametrize(
    "row",
    [(None, 400, 1600), (8000, None, 1600), (8000, 400, None)],
    ids=["steps", "active", "bmr"],
)
def test_past_w_none_when_field_missing(row: tuple[Any, Any, Any]) -> None:
    """0.2：步数为空、active 或 bmr 为空 → W = None（缺失数据不当 0）。"""
    w = SimpleWorld()
    w.stats(w.a, ago(5), *row)
    w.log(w.a, ago(5), 1500.0)
    e = eday(w, ago(5))
    for key in ("projected_burn", "deficit_kcal", "deficit_today", "burn_breakdown"):
        assert gf(e, key) is None, key


def test_w_independent_of_profile() -> None:
    """验收「资料齐全（有身高、出生年、性别、体重）时也不使用公式基础代谢：W 与资料无关」。
    A：175 cm、1990 年生、男，每天称重 80 kg（旧口径 F = 1718.75 ≠ Garmin 1600）。"""
    full, bare = SimpleWorld(full_profile=True), SimpleWorld(full_profile=False)
    for w in (full, bare):
        for i in range(60, -1, -1):
            w.weigh(w.a, ago(i), 80.0)
    for day in (ago(1), ago(3), ago(20)):
        assert gf(eday(full, day), "projected_burn") == pytest.approx(A_W)
        assert gf(eday(bare, day), "projected_burn") == pytest.approx(A_W)
    assert gf(eday(full), "projected_burn") == pytest.approx(gf(eday(bare), "projected_burn"))
    assert gf(eday(full), "projected_burn") == pytest.approx(A_W_TODAY)
    for w in (full, bare):
        assert gf(eday(w), "bmr_source") == "garmin"
        assert gf(eday(w, ago(1)), "bmr_source") == "garmin"


def test_today_w_hat_half_day() -> None:
    """验收「今天 Ŵ 按 0.3」：b_ref = 1600、f = 0.5、a = 200、Ā = 400、E = 0 →
    Ŵ = 1600 + 200 + 0.5 × 400 = 2000；burn_breakdown 今天的字段（k 改名为 c）。"""
    w = SimpleWorld()
    e = eday(w)
    assert gf(e, "projected_burn") == pytest.approx(A_W_TODAY)
    bd = gf(e, "burn_breakdown")
    assert set(bd) >= TODAY_BREAKDOWN_KEYS
    assert "k" not in bd
    assert bd["kind"] == "today"
    assert bd["bmr"] == pytest.approx(1600.0)
    assert bd["fraction"] == pytest.approx(0.5)
    assert bd["active_so_far"] == pytest.approx(200.0)
    assert bd["rest_fill"] == pytest.approx(200.0)
    assert bd["exercise"] == pytest.approx(0.0)
    assert bd["c"] == pytest.approx(1.0)
    assert bd["total"] == pytest.approx(A_W_TODAY)


def test_today_full_day_equals_active_plus_bmr() -> None:
    """验收「f = 1 且 active ≥ E 时 Ŵ = active + Garmin bmr」：今天活动 700、Garmin bmr 1600
    （= b_ref）、运动 300 → a = 400，Ŵ = 1600 + 400 + 0 + 300 = 2300 = 700 + 1600。"""
    w = SimpleWorld()
    w.stats(w.a, D, 9000, 700, 1600)
    w.exercise(w.a, D, 300)
    assert gf(eday(w), "projected_burn") == pytest.approx(2300.0)


def test_today_exercise_above_active_clipped() -> None:
    """0.3：a = max(0, active − E) 不为负：活动 200、运动 500 → a = 0，
    Ŵ = 1600 + 0 + 0.5 × 400 + 500 = 2300。"""
    w = SimpleWorld()
    w.exercise(w.a, D, 500)
    e = eday(w)
    assert gf(e, "projected_burn") == pytest.approx(2300.0)
    assert gf(e, "burn_breakdown")["active_so_far"] == pytest.approx(0.0)


def test_today_no_steps() -> None:
    """0.3：今天步数为空 → Ŵ = b_ref + Ā + E = 1600 + 400 + 0。"""
    w = SimpleWorld()
    w.stats(w.a, D, None, 5000, 800)
    assert gf(eday(w), "projected_burn") == pytest.approx(2000.0)


def test_today_abar_skips_days_without_w() -> None:
    """缺失数据不当 0：Ā 只用过去 14 天有 W 的日子（W 为 None 的日子活动 9999 也不影响）。"""
    w = SimpleWorld()
    for i in (2, 6, 9):
        w.stats(w.a, ago(i), None, 9999, 1600)
    w.stats(w.a, ago(4), 8000, 9999, 1000)  # bmr < 0.9 × b_ref → W = None
    assert gf(eday(w), "projected_burn") == pytest.approx(A_W_TODAY)


# ================================================================ 1 校正系数 c


def test_correction_enabled_fields() -> None:
    """4.2：correction 字段；验收例 c = 1.0925（Ī = 1800，b = −0.05，W̄ = 2000，T = 2185）。
    开始日 D − 70 → earliest_window_start = D − 56；窗口 [MON − 28, MON − 1]。"""
    w = enabled()
    e = eday(w)
    c = gf(e, "correction")
    assert set(c) >= CORRECTION_KEYS
    assert c["c"] == pytest.approx(C_EXAMPLE, abs=1e-6)
    assert gf(e, "calibration_k") == pytest.approx(C_EXAMPLE, abs=1e-6)
    assert c["reason"] is None and gf(e, "calibration_reason") is None
    assert ds(c["week_start"]) == MON.isoformat()
    assert ds(c["window_start"]) == (MON - timedelta(days=28)).isoformat()
    assert ds(c["window_end"]) == (MON - timedelta(days=1)).isoformat()
    assert ds(c["earliest_window_start"]) == ago(70 - 14).isoformat()
    assert (c["logged_days"], c["need_logged"]) == (28, NEED_LOGGED)
    assert (c["weigh_ins"], c["need_weigh_ins"]) == (28, NEED_WEIGH_INS)
    assert (c["span_days"], c["need_span"]) == (27, NEED_SPAN)
    assert c["avg_intake"] == pytest.approx(1800.0)
    assert c["rate_kg_per_week"] == pytest.approx(PER_DAY * 7, abs=1e-6)
    assert c["implied_burn"] == pytest.approx(2185.0, abs=1e-3)
    assert c["avg_watch"] == pytest.approx(A_W)
    assert c["raw_ratio"] == pytest.approx(C_EXAMPLE, abs=1e-6)
    assert c["clamped"] is False


def test_correction_sentence_underestimate() -> None:
    """1.3 一句话：c > 1.03 → 「……估低了约 X%，额度已相应调高」，X = round(9.25) = 9。"""
    s = sentence(corr(enabled()))
    assert "估低了约 9%" in s
    assert "额度已相应调高" in s
    assert "调整上限" not in s


def test_correction_sentence_overestimate_and_clamp() -> None:
    """1.3：c < 0.97 → 「估高了约 X%，额度已相应调低」；被截断时加「已到调整上限 30%」。
    体重不变（b = 0）、Ī = 1200 → T ÷ W̄ = 0.6 → c = 0.70，X = 30。"""
    w = enabled(intake=1200.0, per_day=0.0)
    c = corr(w)
    assert c["c"] == pytest.approx(0.70)
    assert c["raw_ratio"] == pytest.approx(0.6, abs=1e-6)
    assert c["clamped"] is True
    s = sentence(c)
    assert "估高了约 30%" in s
    assert "额度已相应调低" in s
    assert "已到调整上限 30%" in s
    assert "请检查 Garmin 资料里的体重、身高、年龄" in s


def test_correction_sentence_accurate() -> None:
    """1.3：0.97 ≤ c ≤ 1.03 → 「手表对你的消耗估得基本准」。Ī = 1600 → T = 1985 → c = 0.9925。"""
    c = corr(enabled(intake=1600.0))
    assert c["c"] == pytest.approx(0.9925, abs=1e-6)
    s = sentence(c)
    assert "手表对你的消耗估得基本准" in s
    assert "估高" not in s and "估低" not in s


def test_correction_clamp_upper_in_report() -> None:
    """验收「T ÷ W̄ = 1.5 → c = 1.30，clamped = true」（report 层）：B 的 W = 1600，
    同样的饮食和体重 → 2185 ÷ 1600 ≈ 1.366 → 1.30。"""
    w = SimpleWorld()
    w.enable(w.b)
    c = corr(w, acc=w.b)
    assert c["c"] == pytest.approx(1.30)
    assert c["raw_ratio"] == pytest.approx(2185 / B_W, abs=1e-4)
    assert c["clamped"] is True
    assert gf(eday(w, acc=w.b), "calibration_k") == pytest.approx(1.30)
    assert "已到调整上限 30%" in sentence(c)


def test_c_same_within_week_changes_across_monday() -> None:
    """验收「同一周（周一到周日）内每天 c 相同；跨周一可能变化」。

    上周（D−11 … D−5）摄入 2200：只进本周的窗口 [D−32, D−5] → 本周 Ī = 1900，T = 2285，
    c = 1.1425；上周的窗口 [D−39, D−12] 不含这几天 → c = 1.0925。
    本周（D−4 … D−1）摄入 3000：在本周窗口之外，按天滚动的实现会让本周各天的 c 不同。"""
    w = enabled()
    for i in range(5, 12):
        w.log(w.a, ago(i), 400.0, meal="dinner")
    for i in range(1, 5):
        w.log(w.a, ago(i), 1200.0, meal="dinner")
    this_week = [c_of(w, MON + timedelta(days=k)) for k in range(5)]  # MON … D
    last_week = [c_of(w, PREV_MON + timedelta(days=k)) for k in range(7)]
    assert this_week == pytest.approx([(1900 + 385) / 2000] * 5, abs=1e-6)
    assert last_week == pytest.approx([C_EXAMPLE] * 7, abs=1e-6)
    assert ds(corr(w)["week_start"]) == MON.isoformat()


def test_past_day_c_equals_its_monday_c() -> None:
    """验收「过去某天的 c 等于它所在那周周一算出的 c」：D−8（周四）的 c = 上周一的 c。"""
    w = enabled()
    for i in range(5, 12):
        w.log(w.a, ago(i), 400.0, meal="dinner")
    monday = gf(eday(w, PREV_MON, today=PREV_MON), "calibration_k")
    assert c_of(w, ago(8)) == pytest.approx(monday, abs=1e-9)
    assert c_of(w, ago(8)) != pytest.approx(c_of(w, D), abs=1e-3)


def test_window_start_after_water_period() -> None:
    """验收「窗口起点 = max(周一 − 28, 开始日 + 14)；开始日之后头 14 天的数据不参与」。

    开始日 D − 40 → 窗口 [D − 26, D − 5]（22 天）。头 14 天（D−40 … D−27）摄入多记 3000、
    手表活动 3000，都不进入计算：c 仍为 1.0925。"""
    w = enabled(start=40)
    for i in range(27, 41):
        w.log(w.a, ago(i), 3000.0, meal="dinner")
        w.stats(w.a, ago(i), 8000, 3000, 1600)
    c = corr(w)
    assert ds(c["window_start"]) == ago(26).isoformat()
    assert ds(c["earliest_window_start"]) == ago(26).isoformat()
    assert ds(c["window_end"]) == ago(5).isoformat()
    assert c["logged_days"] == 22
    assert c["avg_intake"] == pytest.approx(1800.0)
    assert c["avg_watch"] == pytest.approx(A_W)
    assert c["c"] == pytest.approx(C_EXAMPLE, abs=1e-6)


def test_window_start_is_monday_minus_28_when_started_long_ago() -> None:
    w = enabled(start=120)
    c = corr(w)
    assert ds(c["window_start"]) == (MON - timedelta(days=28)).isoformat()
    assert ds(c["earliest_window_start"]) == ago(106).isoformat()


# 窗口 [D−32, D−5] 里每隔一天记全：D−6、D−8 … D−32（14 天，不连续）
EVERY_OTHER = list(range(6, 33, 2))


@pytest.mark.parametrize(("days", "reason"), [(EVERY_OTHER[:13], "insufficient_logs"),
                                              (EVERY_OTHER, None)])  # fmt: skip
def test_logged_days_threshold_not_contiguous(days: list[int], reason: str | None) -> None:
    """验收「记全 13 天 → insufficient_logs；14 天（不连续）→ 可启用」。开始日 D − 70。"""
    w = enabled(log_days=days)
    c = corr(w)
    assert c["logged_days"] == len(days)
    assert c["reason"] == reason
    if reason:
        assert c["c"] == 1.0
        assert c_of(w, D) == 1.0
    else:
        assert c["c"] == pytest.approx(C_EXAMPLE, abs=1e-6)


def test_logged_days_exclude_flagged_and_unlogged() -> None:
    """1.2：记全 = 有饮食记录且没标「没记全」；缺失数据不当 0：没记全的日子不进 Ī。
    窗口里 3 天标了没记全并多记 9000、2 天没有任何记录（视为没记，不是 0）。"""
    w = SimpleWorld()
    w.enable(log_days=[i for i in range(5, 33) if i not in (7, 8)])
    for i in (10, 15, 20):
        w.log(w.a, ago(i), 9000.0, meal="dinner")
        w.flag(w.a, ago(i))
    c = corr(w)
    assert c["logged_days"] == 28 - 2 - 3
    assert c["avg_intake"] == pytest.approx(1800.0)
    assert c["c"] == pytest.approx(C_EXAMPLE, abs=1e-6)


@pytest.mark.parametrize(
    ("days", "reason", "count", "span"),
    [
        ([30, 20, 10], "insufficient_weigh_ins", 3, 20),
        ([19, 15, 10, 6], "insufficient_span", 4, 13),
        ([20, 15, 10, 6], None, 4, 14),
    ],
)
def test_weigh_in_thresholds(days: list[int], reason: str | None, count: int, span: int) -> None:
    """验收「有效称重 3 次 → insufficient_weigh_ins；首末相隔 13 天 → insufficient_span」。
    窗口外的称重（D − 60、D − 3、今天）不计入。"""
    w = enabled(weigh_days=[60, 40, *days, 3, 0])
    c = corr(w)
    assert (c["weigh_ins"], c["span_days"], c["reason"]) == (count, span, reason)
    if reason:
        assert c["c"] == 1.0
    else:
        assert c["c"] == pytest.approx(C_EXAMPLE, abs=1e-6)


def test_suspect_weigh_in_excluded_from_c() -> None:
    """验收「可疑称重被排除，不计入次数，也不参与回归」：D − 10 早上 06:00 多称一次、比趋势高 3 kg
    （成为当天被选用的称重，可疑）→ 那天没有有效称重：27 次，c 不变。"""
    w = enabled()
    j = 70 - 10
    w.weigh(w.a, ago(10), 90.0 + PER_DAY * j + 3.0, h=6)
    c = corr(w)
    assert c["weigh_ins"] == 27
    assert c["rate_kg_per_week"] == pytest.approx(PER_DAY * 7, abs=1e-6)
    assert c["c"] == pytest.approx(C_EXAMPLE, abs=1e-6)


def test_suspect_weigh_in_count_matters() -> None:
    """可疑称重不计入次数：窗口里 4 次（D−20 … D−6，相隔 14 天），最后一次可疑 → 只剩 3 次 →
    insufficient_weigh_ins。"""
    w = enabled(weigh_days=[60, 40, 20, 15, 8])
    w.weigh(w.a, ago(6), 99.0)  # 比趋势高 ≥ 2 kg
    c = corr(w)
    assert c["reason"] == "insufficient_weigh_ins"
    assert c["weigh_ins"] == 3


def test_watch_none_days_not_in_avg_watch() -> None:
    """验收「缺失数据不当 0：W 为 None 的日子不进 W̄」：窗口里 5 天步数为空（活动 9999）。"""
    w = enabled()
    for i in (6, 9, 12, 18, 25):
        w.stats(w.a, ago(i), None, 9999, 1600)
    c = corr(w)
    assert c["avg_watch"] == pytest.approx(A_W)
    assert c["c"] == pytest.approx(C_EXAMPLE, abs=1e-6)
    assert c["logged_days"] == 28  # 记全不要求有手表数据


def test_no_watch_data_report() -> None:
    """验收「W̄ 没有数据 → c = 1，no_watch_data」：窗口里每天步数都为空。"""
    w = enabled()
    for i in range(5, 33):
        w.stats(w.a, ago(i), None, 400, 1600)
    c = corr(w)
    assert (c["c"], c["reason"]) == (1.0, "no_watch_data")
    assert c["avg_watch"] is None
    assert gf(eday(w), "calibration_reason") == "no_watch_data"


# ---------------------------------------------------------------- 进度句（4.2）


def test_progress_sentence_logs_and_weigh_ins() -> None:
    """验收「不满足条件时 sentence 是进度句，写出还差几天、几次」：
    窗口里记全 10 天（差 4）、称重 2 次（差 2）。"""
    w = enabled(log_days=list(range(5, 15)), weigh_days=[20, 10])
    c = corr(w)
    assert c["reason"] == "insufficient_logs"
    s = sentence(c)
    assert re.search(r"再记\s*4\s*天饮食", s), s
    assert re.search(r"称\s*2\s*次体重", s), s
    assert "会用你的实际体重校正手表" in s


def test_progress_sentence_only_weigh_ins_missing() -> None:
    """还差的数 ≤ 0 的那项不写：饮食够了、只差 3 次称重。"""
    w = enabled(weigh_days=[10])
    c = corr(w)
    assert c["reason"] == "insufficient_weigh_ins"
    s = sentence(c)
    assert re.search(r"3\s*次体重", s), s
    assert "天饮食" not in s


def test_progress_sentence_only_logs_missing() -> None:
    w = enabled(log_days=list(range(5, 17)))
    c = corr(w)
    assert c["reason"] == "insufficient_logs"
    s = sentence(c)
    assert re.search(r"再记\s*2\s*天饮食", s), s
    assert "次体重" not in s


def test_progress_sentence_only_time_missing() -> None:
    """验收「只差时间时写日期」：饮食 14 天以上、称重 4 次，但首末只隔 13 天 →
    「X 月 X 日起开始校正」，不写「再记」。具体是哪一天见汇报（[给 Lead]）。"""
    w = enabled(weigh_days=[19, 15, 10, 6])
    c = corr(w)
    assert c["reason"] == "insufficient_span"
    s = sentence(c)
    assert re.search(r"\d{1,2}\s*月\s*\d{1,2}\s*日起开始校正", s), s
    assert "再记" not in s


# ================================================================ 1.4 c 用到的地方


def test_c_applies_to_burn_deficit_calendar_trend() -> None:
    """验收「c 作用到 C、Ĉ、缺口、额度、月历、趋势页，各处一致」：过去 C = c × W，
    缺口 = c × W − 摄入，在当天卡片、月历、热量趋势页完全相同；今天 Ĉ = c × Ŵ。"""
    w = enabled()
    w.goal(w.a, None, 0.25)
    w.log(w.a, D, 500.0)
    c = C_EXAMPLE
    days = cal_days(w)
    pts = kcal_points(w, ago(29))
    for i in range(1, 30):
        d = ago(i)
        e = eday(w, d)
        ck = gf(e, "calibration_k")
        assert ck == pytest.approx(c, abs=1e-6), d
        expected = ck * A_W - 1800
        assert gf(e, "projected_burn") == pytest.approx(ck * A_W), d
        assert gf(e, "deficit_kcal") == pytest.approx(expected), d
        assert gf(e, "deficit_today") == pytest.approx(expected), d
        assert gf(e, "burn_breakdown")["c"] == pytest.approx(ck), d
        assert gf(e, "burn_breakdown")["total"] == pytest.approx(ck * A_W), d
        assert days[d.isoformat()]["deficit"] == pytest.approx(expected), d
        assert days[d.isoformat()]["projected_burn"] == pytest.approx(ck * A_W), d
        assert pts[d.isoformat()]["value"] == pytest.approx(expected), d
    e = eday(w)
    assert gf(e, "projected_burn") == pytest.approx(c * A_W_TODAY, abs=1e-3)
    assert gf(e, "burn_breakdown")["c"] == pytest.approx(c, abs=1e-6)
    assert gf(e, "burn_breakdown")["total"] == pytest.approx(c * A_W_TODAY, abs=1e-3)
    assert gf(e, "deficit_today") == pytest.approx(c * A_W_TODAY - 500, abs=1e-3)
    # E = 0 ≤ Ē = 0 → Q₀ = round(Ĉ − D)，D = 0.25 × 7700 ÷ 7 = 275
    assert gf(e, "budget_raw_kcal") == round(c * A_W_TODAY - 275)


def test_calendar_status_uses_c() -> None:
    """月历用 c × W 判定：D = 275，c × 2000 − 1800 = 385 → met；c = 1 时只有 200（near）。
    没有锁定的过去日子按实际缺口判定（locked = false）。"""
    w = enabled()
    w.goal(w.a, None, 0.25)
    days = cal_days(w)
    for i in range(3, 20):
        day = days[ago(i).isoformat()]
        assert day["locked"] is False
        assert day["status"] == "met", ago(i)
    flat = SimpleWorld()  # 同样的饮食，没有称重 → c = 1
    flat.enable(weigh_days=[])
    flat.goal(flat.a, None, 0.25)
    assert cal_days(flat)[ago(6).isoformat()]["status"] == "near"
    assert gf(eday(w), "streak")["current"] >= 17


# ================================================================ 6 历史数据


def test_history_c_frozen_when_this_week_c_changes() -> None:
    """验收「之后新增数据让本周的 c 变了，上周及更早日子的达成判定不变」。

    后补 D−11 … D−5（上周）每天 06:00 的称重，比原来轻 0.6 kg（成为当天被选用的称重，不可疑）：
    只进本周的窗口 [D−32, D−5] → 本周 c 变大；上周的 c（窗口 [D−39, D−12]）和上周每天的
    月历状态、缺口都不变。"""
    w = enabled()
    w.goal(w.a, None, 0.5)
    before_c = {i: c_of(w, ago(i)) for i in range(5, 40)}
    before_days = cal_days(w)
    this_before = c_of(w, D)
    for i in range(5, 12):
        w.weigh(w.a, ago(i), 90.0 + PER_DAY * (70 - i) - 0.6, h=6)
    assert c_of(w, D) - this_before > 0.01
    after_days = cal_days(w)
    for i in range(5, 40):
        d = ago(i).isoformat()
        assert c_of(w, ago(i)) == pytest.approx(before_c[i], abs=1e-12), d
        assert after_days[d]["status"] == before_days[d]["status"], d
        assert after_days[d]["deficit"] == pytest.approx(before_days[d]["deficit"]), d


def test_old_data_new_rules_without_migration() -> None:
    """验收「部署前已有的饮食和称重数据：不运行任何迁移，过去日子的月历状态、连续天数、
    预计达成历史都按新口径返回」：资料齐全 + 有称重（旧口径用公式基础代谢），
    直接读取：缺口 = c × (active + Garmin bmr) − 摄入；预计达成按称重。"""
    w = enabled()
    w.goal(w.a, TARGET, 0.25)
    days = cal_days(w)
    for i in (6, 13, 20):
        assert days[ago(i).isoformat()]["deficit"] == pytest.approx(C_EXAMPLE * A_W - 1800)
    wp = progress(w)
    assert wp["mode"] == "actual"
    assert all(h["days"] is not None for h in wp["history"])
    assert gf(eday(w), "streak")["current"] > 0


def test_unlocked_past_day_judged_by_actual_deficit() -> None:
    """验收「没有锁定的过去日子按实际缺口判定」：同一天摄入加到 c × W − 274 → 缺口 274 < 275。"""
    w = enabled()
    w.goal(w.a, None, 0.25)
    extra = (C_EXAMPLE * A_W - 274) - 1800
    w.log(w.a, ago(6), extra, meal="dinner")
    day = cal_days(w)[ago(6).isoformat()]
    assert day["locked"] is False
    assert day["deficit"] == pytest.approx(274.0, abs=1e-3)
    assert day["status"] == "near"


# ================================================================ 2 预计达成


def eta_world(**kw: Any) -> SimpleWorld:
    w = enabled(**kw)
    w.goal(w.a, TARGET, 0.5)
    return w


def test_eta_actual_mode() -> None:
    """验收「称重 ≥ 4 次且相隔 ≥ 14 天 → mode = actual，天数 = ceil(R ÷ (−v ÷ 7))」：
    每天称重、每天 −0.05 kg → v = −0.35 kg/周。"""
    w = eta_world()
    wp = progress(w)
    assert set(wp) >= PROGRESS_KEYS
    trend = ref_trend(w.selected(), D)
    assert trend is not None
    assert wp["trend_kg"] == pytest.approx(trend, abs=1e-6)
    assert wp["target_kg"] == pytest.approx(TARGET)
    assert wp["remaining_kg"] == pytest.approx(trend - TARGET, abs=1e-6)
    assert wp["mode"] == "actual"
    assert wp["reason"] is None
    assert wp["note"] is None  # 开始日 D − 70，≥ 42 天
    assert wp["rate_kg_per_week"] == pytest.approx(-0.35, abs=1e-6)
    assert wp["plan_rate_kg"] == pytest.approx(0.5)
    assert wp["days"] == ref_days_actual(wp["remaining_kg"], PER_DAY)
    assert ds(wp["eta"]) == (D + timedelta(days=wp["days"])).isoformat()


def test_eta_independent_of_intake() -> None:
    """2.1：天数只看称重（取代加权平均缺口）：今天之前多吃很多，天数不变。"""
    w = eta_world()
    before = progress(w)["days"]
    for i in range(1, 20):
        w.log(w.a, ago(i), 3000.0, meal="dinner")
    assert progress(w)["days"] == before


def test_eta_explain_actual() -> None:
    """4.2 explain：{mode, trend_kg, target_kg, remaining_kg, rate_kg_per_week, days, window_start,
    window_end, weigh_ins[{day, kg, used, suspect}]（日期升序）, need_weigh_ins, need_span,
    span_days}；窗口 = 最近 28 天（含今天）。"""
    w = eta_world()
    wp = progress(w)
    ex = wp["explain"]
    assert set(ex) >= EXPLAIN_KEYS
    assert ex["mode"] == "actual"
    assert ex["days"] == wp["days"]
    assert ex["trend_kg"] == pytest.approx(wp["trend_kg"])
    assert ex["target_kg"] == pytest.approx(TARGET)
    assert ex["remaining_kg"] == pytest.approx(wp["remaining_kg"])
    assert ex["rate_kg_per_week"] == pytest.approx(wp["rate_kg_per_week"])
    assert ds(ex["window_start"]) == ago(27).isoformat()
    assert ds(ex["window_end"]) == D.isoformat()
    assert (ex["need_weigh_ins"], ex["need_span"], ex["span_days"]) == (4, 14, 27)
    rows = ex["weigh_ins"]
    assert [ds(r["day"]) for r in rows] == [ago(i).isoformat() for i in range(27, -1, -1)]
    for r in rows:
        i = (D - date.fromisoformat(ds(r["day"]))).days
        assert r["kg"] == pytest.approx(90.0 + PER_DAY * (70 - i))
        assert (r["used"], r["suspect"]) == (True, False)
    # 手算核对：R ÷ (−v ÷ 7) 向上取整 = 天数
    assert math.ceil(round(ex["remaining_kg"] / (-ex["rate_kg_per_week"] / 7), 9)) == ex["days"]


def test_eta_window_28_days_including_today() -> None:
    """2.1：最近 28 天（含今天）：D − 28 的称重不在窗口里（只剩 3 次 → 计划模式）；
    换成 D − 27 → 4 次、相隔 20 天 → 实际模式。"""
    w28 = SimpleWorld()
    w28.log(w28.a, ago(60), 1800.0)
    for i in (28, 21, 14, 7):
        w28.weigh(w28.a, ago(i), 85.0 - 0.1 * (28 - i))
    w28.goal(w28.a, TARGET, 0.5)
    wp = progress(w28)
    assert (wp["mode"], wp["reason"]) == ("plan", "plan")
    assert ago(28).isoformat() not in [ds(r["day"]) for r in wp["explain"]["weigh_ins"]]
    w27 = SimpleWorld()
    w27.log(w27.a, ago(60), 1800.0)
    for i in (27, 21, 14, 7):
        w27.weigh(w27.a, ago(i), 85.0 - 0.1 * (27 - i))
    w27.goal(w27.a, TARGET, 0.5)
    wp = progress(w27)
    assert (wp["mode"], wp["reason"]) == ("actual", None)
    assert wp["explain"]["span_days"] == 20
    pts = [(27 - i, 85.0 - 0.1 * (27 - i)) for i in (27, 21, 14, 7)]
    assert wp["rate_kg_per_week"] == pytest.approx(lsq_slope(pts) * 7, abs=1e-6)


@pytest.mark.parametrize(
    "days", [[20, 10, 0], [13, 9, 4, 0]], ids=["3_weigh_ins", "span_13"]
)  # fmt: skip
def test_eta_plan_mode(days: list[int]) -> None:
    """验收「否则 mode = plan，天数 = ceil(R ÷ (每周目标 ÷ 7))，reason = plan」；
    explain 带 plan_rate_kg。"""
    w = SimpleWorld()
    w.log(w.a, ago(60), 1800.0)
    for i in days:
        w.weigh(w.a, ago(i), 84.0 - 0.1 * (20 - i))
    w.goal(w.a, TARGET, 0.5)
    wp = progress(w)
    assert (wp["mode"], wp["reason"]) == ("plan", "plan")
    assert wp["plan_rate_kg"] == pytest.approx(0.5)
    assert wp["days"] == ref_days_plan(wp["remaining_kg"], 0.5)
    ex = wp["explain"]
    assert ex["mode"] == "plan"
    assert ex["plan_rate_kg"] == pytest.approx(0.5)
    assert ex["days"] == wp["days"]


@pytest.mark.parametrize("per_day", [0.0, 0.05])
def test_eta_not_losing(per_day: float) -> None:
    """验收「v ≥ 0 → days = None，reason = not_losing」（eta 也为 None）。"""
    w = eta_world(per_day=per_day, kg0=86.0)
    wp = progress(w)
    assert (wp["days"], wp["reason"], wp["mode"], wp["eta"]) == (None, "not_losing", "actual",
                                                                   None)  # fmt: skip


@pytest.mark.parametrize(("start", "note"), [(41, "early"), (42, None)])
def test_eta_note_early(start: int, note: str | None) -> None:
    """验收「开始日后 < 42 天且 actual → note = early」。开始日 = 第一条饮食记录。"""
    w = SimpleWorld()
    w.enable(start=start)
    w.goal(w.a, 70.03, 0.5)
    wp = progress(w)
    assert wp["mode"] == "actual"
    assert wp["note"] == note


def test_eta_suspect_excluded_from_speed() -> None:
    """验收「可疑称重不参与速度；explain.weigh_ins 里 used = false、suspect = true」：
    D − 10 那天的称重比趋势高 3 kg。"""
    clean, bad = eta_world(), eta_world(weigh_days=[i for i in range(0, 71) if i != 10])
    bad.weigh(bad.a, ago(10), 90.0 + PER_DAY * 60 + 3.0)
    wc, wb = progress(clean), progress(bad)
    assert wb["rate_kg_per_week"] == pytest.approx(wc["rate_kg_per_week"], abs=1e-6)
    rows = {ds(r["day"]): r for r in wb["explain"]["weigh_ins"]}
    r10 = rows[ago(10).isoformat()]
    assert (r10["used"], r10["suspect"]) == (False, True)
    assert rows[ago(10).isoformat()]["kg"] == pytest.approx(90.0 + PER_DAY * 60 + 3.0)
    assert sum(r["used"] for r in rows.values()) == 27
    # 剩余仍按趋势（weight-fix 3：可疑称重仍计入趋势）
    assert wb["days"] == ref_days_actual(wb["remaining_kg"], PER_DAY)


@pytest.mark.parametrize(("valid", "mode"), [([25, 20, 15, 10], "actual"), ([25, 20, 10], "plan")])
def test_eta_suspect_not_counted(valid: list[int], mode: str) -> None:
    """可疑称重不计入次数：4 次有效 + 1 次可疑 → actual；3 次有效 + 1 次可疑 → plan。"""
    w = SimpleWorld()
    w.log(w.a, ago(60), 1800.0)
    for i in valid:
        w.weigh(w.a, ago(i), 84.0 - 0.1 * (25 - i))
    w.weigh(w.a, ago(3), 95.0)  # 可疑
    w.goal(w.a, TARGET, 0.5)
    wp = progress(w)
    assert wp["mode"] == mode
    rows = {ds(r["day"]): r for r in wp["explain"]["weigh_ins"]}
    assert (rows[ago(3).isoformat()]["used"], rows[ago(3).isoformat()]["suspect"]) == (False, True)


def test_eta_goal_reached_and_no_goal() -> None:
    """2.3：R ≤ 0 → goal_reached（天数 0）；没有目标 → no_goal（同现在）。"""
    w = eta_world()
    w.goal(w.a, 90.0, 0.5)
    wp = progress(w)
    assert (wp["reason"], wp["days"]) == ("goal_reached", 0)
    assert ds(wp["eta"]) == D.isoformat()
    w.goal(w.a, None, 0.5)
    wp = progress(w)
    assert (wp["reason"], wp["days"], wp["eta"]) == ("no_goal", None, None)
    assert wp["target_kg"] is None


def test_eta_no_weigh_ins_no_goal() -> None:
    """验收「没有任何称重：remaining 按目标为 None → no_goal 的处理不变」。"""
    w = SimpleWorld()
    w.enable(weigh_days=[])
    w.goal(w.a, 70.0, 0.5)
    wp = progress(w)
    assert wp["trend_kg"] is None
    assert wp["remaining_kg"] is None
    assert (wp["days"], wp["reason"], wp["eta"]) == (None, "no_goal", None)


def test_eta_old_fields_removed() -> None:
    """4.2：删除 avg_deficit、complete_days、weight_eta_days、weight_rate_kg、bmr_gap_pct
    和旧 explain 字段（used、excluded、calibration、by_weight …）。"""
    wp = progress(eta_world())
    assert not (set(wp) & REMOVED_PROGRESS_KEYS), set(wp) & REMOVED_PROGRESS_KEYS
    assert not (set(wp["explain"]) & REMOVED_EXPLAIN_KEYS), set(wp["explain"])


def test_history_same_rules_each_day() -> None:
    """验收「history 每天按同样规则」：history 最近 30 天，每天的 days 等于以那天为今天的
    weight_progress；eta_trend 的 points 相同。D − 25 之前只有 3 次称重 → 前几天是计划模式。"""
    w = SimpleWorld()
    w.enable(start=70, weigh_days=[60, 55, 50, *range(0, 26)])
    w.goal(w.a, TARGET, 0.5)
    wp = progress(w)
    hist = wp["history"]
    assert [ds(h["day"]) for h in hist] == [ago(i).isoformat() for i in range(29, -1, -1)]
    assert all("explain" not in h for h in hist)
    for i in (29, 20, 12, 5, 1, 0):
        assert hist[29 - i]["days"] == progress(w, ago(i))["days"], ago(i)
    assert progress(w, ago(29))["mode"] == "plan"
    assert wp["mode"] == "actual"
    pts = R().eta_trend(w.store, w.a, ago(29), D)["points"]
    assert [p["value"] for p in pts] == [h["days"] for h in hist]


def test_delta_vs_yesterday_unchanged_rule() -> None:
    """验收「delta_vs_yesterday 不变」：= 昨天的天数 − 今天的天数。"""
    w = eta_world()
    wp = progress(w)
    yesterday = progress(w, ago(1))["days"]
    assert wp["delta_vs_yesterday"] == yesterday - wp["days"]
    assert wp["history"][-2]["days"] == yesterday


def test_eta_trend_progress_is_explain_of_end() -> None:
    """4.2：eta_trend() 的 progress = 以 end 为今天的 weight_progress 的 explain。"""
    w = eta_world()
    out = R().eta_trend(w.store, w.a, ago(9), ago(2))
    assert out["progress"] == progress(w, ago(2))["explain"]


def test_eta_tiny_speed_eta_none_but_days_int() -> None:
    """极端数值：速度极慢 → 天数超出日期范围，eta 为 None，接口不报错（沿用 Codex PR 29）。"""
    w = eta_world(per_day=-0.000001)
    wp = progress(w)
    assert wp["mode"] == "actual"
    assert isinstance(wp["days"], int)
    assert wp["days"] > (date.max - D).days
    assert wp["eta"] is None
    assert len(wp["history"]) == 30


# ---------------------------------------------------------------- 每日反馈（2.3）


def test_eta_gain_days_actual() -> None:
    """验收「eta_gain_days 按 2.3」：实际模式每天速度 = −v ÷ 7 = 0.05 kg →
    round(今天缺口 ÷ (7700 × 0.05), 1)；fat_g_today 不变。"""
    w = eta_world()
    w.log(w.a, D, 300.0)
    e = eday(w)
    dt = gf(e, "deficit_today")
    assert dt is not None and dt > 0
    assert gf(e, "fat_g_today") == round(dt / 7.7)
    assert gf(e, "eta_gain_days") == pytest.approx(round(dt / (KCAL_PER_KG * 0.05), 1))


def test_eta_gain_days_plan() -> None:
    """计划模式每天速度 = 每周目标 ÷ 7。"""
    w = SimpleWorld()
    w.weigh(w.a, D, 85.0)
    w.goal(w.a, 70.3, 0.35)
    w.log(w.a, D, 300.0)
    assert progress(w)["mode"] == "plan"
    e = eday(w)
    dt = gf(e, "deficit_today")
    assert gf(e, "eta_gain_days") == pytest.approx(round(dt / (KCAL_PER_KG * 0.05), 1))


def test_eta_gain_days_none_when_not_losing() -> None:
    """2.3：速度 ≤ 0 → eta_gain_days = None，fat_g_today 照常。"""
    w = eta_world(per_day=0.0, kg0=86.0)
    w.log(w.a, D, 300.0)
    e = eday(w)
    assert gf(e, "eta_gain_days") is None
    assert gf(e, "fat_g_today") == round(gf(e, "deficit_today") / 7.7)


def test_eta_gain_days_none_without_goal() -> None:
    """澄清 12：没有目标（no_goal）→ eta_gain_days = None，fat_g_today 照常（即使体重在降）。"""
    w = eta_world()
    w.goal(w.a, None, 0.5)
    w.log(w.a, D, 300.0)
    assert progress(w)["reason"] == "no_goal"
    e = eday(w)
    dt = gf(e, "deficit_today")
    assert dt is not None and dt > 0
    assert gf(e, "eta_gain_days") is None
    assert gf(e, "fat_g_today") == round(dt / 7.7)


@pytest.mark.parametrize("mode", ["actual", "plan"])
def test_eta_gain_days_none_when_goal_reached(mode: str) -> None:
    """澄清 12：已达成（goal_reached）→ eta_gain_days = None，fat_g_today 照常；两种模式都一样。"""
    if mode == "actual":
        w = eta_world()
    else:
        w = SimpleWorld()
        w.weigh(w.a, D, 80.0)
    w.goal(w.a, 95.0, 0.5)
    w.log(w.a, D, 300.0)
    assert progress(w)["reason"] == "goal_reached"
    e = eday(w)
    dt = gf(e, "deficit_today")
    assert dt is not None and dt > 0
    assert gf(e, "eta_gain_days") is None
    assert gf(e, "fat_g_today") == round(dt / 7.7)


# ================================================================ 新用户 / 边界


def test_new_user_first_day() -> None:
    """验收「全新账号：第一天有手表数据就有额度（c = 1，进度句提示还差多少），
    预计达成为计划模式」。"""
    w = SimpleWorld(history=False)
    w.weigh(w.a, D, 80.0)
    w.goal(w.a, 70.3, 0.5)
    w.log(w.a, D, 300.0)
    e = eday(w)
    assert gf(e, "projected_burn") is not None
    assert gf(e, "suggested_kcal") is not None
    assert gf(e, "calibration_k") == 1.0
    c = gf(e, "correction")
    assert (c["c"], c["reason"]) == (1.0, "insufficient_logs")
    assert c["logged_days"] == 0 and c["weigh_ins"] == 0
    s = sentence(c)
    assert re.search(r"14\s*天饮食", s), s
    assert re.search(r"4\s*次体重", s), s
    wp = progress(w)
    assert (wp["mode"], wp["reason"]) == ("plan", "plan")
    assert wp["days"] == ref_days_plan(80.0 - 70.3, 0.5)  # ceil(135.8) = 136


def test_correction_isolation_between_accounts() -> None:
    """验收「多账号：c、称重、饮食只取本账号」：B 有足够的饮食和称重，A 没有 → A 仍是 c = 1；
    A 启用后，B 的数据变化不影响 A。"""
    w = SimpleWorld()
    w.enable(w.b)
    a = corr(w)
    assert (a["c"], a["reason"], a["logged_days"], a["weigh_ins"]) == (1.0, "insufficient_logs",
                                                                       0, 0)  # fmt: skip
    assert corr(w, acc=w.b)["reason"] is None
    w.enable(w.a)
    before = corr(w)
    for i in range(5, 33):
        w.log(w.b, ago(i), 5000.0, meal="dinner")
        w.weigh(w.b, ago(i), 60.0, h=5)
    after = corr(w)
    assert after == before
    assert after["c"] == pytest.approx(C_EXAMPLE, abs=1e-6)
    wb = progress(w, acc=w.b)
    assert progress(w)["explain"]["weigh_ins"] != wb["explain"]["weigh_ins"]


def test_weigh_in_day_by_account_timezone() -> None:
    """验收「时区」：称重按账号时区归到当天。UTC 11-19 22:00 = 上海 11-20 06:00（A 的 D），
    = 伦敦 11-19 22:00（B 的 D − 1）。"""
    w = SimpleWorld()
    for acc in (w.a, w.b):
        w.ns.add_weight(acc, "2026-11-19T22:00:00Z", 80.0)
        w.goal(acc, 70.3, 0.5)
    rows_a = progress(w)["explain"]["weigh_ins"]
    rows_b = progress(w, acc=w.b)["explain"]["weigh_ins"]
    assert [ds(r["day"]) for r in rows_a] == [D.isoformat()]
    assert [ds(r["day"]) for r in rows_b] == [ago(1).isoformat()]


def test_start_day_is_first_log_day() -> None:
    """1.1：开始日 = 第一条饮食记录的日期（不是第一次称重）：称重从 D − 100 开始、饮食从 D − 40
    开始 → earliest_window_start = D − 26。"""
    w = SimpleWorld()
    for i in range(100, 40, -1):
        w.weigh(w.a, ago(i), 91.0)
    w.enable(start=40)
    assert ds(corr(w)["earliest_window_start"]) == ago(26).isoformat()


def test_no_data_account_correction() -> None:
    """边界（空数据）：没有任何饮食、称重、手表数据 → c = 1，接口不报错。"""
    w = SimpleWorld(history=False, today=False)
    e = eday(w)
    assert gf(e, "calibration_k") == 1.0
    c = gf(e, "correction")
    assert set(c) >= CORRECTION_KEYS
    assert c["c"] == 1.0
    assert c["reason"] == "insufficient_logs"
    assert c["avg_intake"] is None and c["avg_watch"] is None
