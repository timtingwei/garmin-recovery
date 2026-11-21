"""Tester 验收补充测试（PR #7，docs/specs/metrics.md）。

覆盖原测试未直接验证的规格缺口决议（1–17）、审查修复第 1 轮第 2 条，以及 series 的一次加载。
"""

from __future__ import annotations

import dataclasses
import importlib
import math
from datetime import UTC, date, datetime, time, timedelta
from statistics import stdev
from typing import Any

import pytest

from garmin_recovery.ingest.parse import (
    ActivityRow,
    HrSample,
    ProfileRow,
    SleepRow,
    StatsRow,
)
from garmin_recovery.storage.db import Store

D = date(2026, 11, 20)
T0 = datetime(2026, 11, 20, 0, 0, tzinfo=UTC)
FMT = "%Y-%m-%dT%H:%M:%SZ"
REST, MAXHR = 50, 190
LOW = 55


def M(name: str) -> Any:
    return importlib.import_module(f"garmin_recovery.metrics.{name}")


def daily() -> Any:
    return importlib.import_module("garmin_recovery.report.daily")


def utc_str(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime(FMT)


def samples(bpms: list[int], start: datetime = T0, step_min: float = 1.0) -> list[Any]:
    return [(start + timedelta(minutes=i * step_min), b) for i, b in enumerate(bpms)]


def strain(smp: list[Any], sex: str | None = "MALE", acts: list[Any] | None = None) -> Any:
    return M("strain").strain(smp, float(REST), MAXHR, sex, acts or [])


def utc_day_samples(day: date, minutes_high: range, bpm: int) -> list[tuple[datetime, int]]:
    """UTC 账号的 day 0:00–23:59 每分钟一个点；minutes_high 内为 bpm，其余 60。"""
    start = datetime.combine(day, time(0), tzinfo=UTC)
    return [(start + timedelta(minutes=i), bpm if i in minutes_high else 60) for i in range(1440)]


# ================================================================ 纯函数：缺口决议


def test_gap1_sex_case_insensitive() -> None:
    smp = samples([150] * 30 + [LOW])
    female = strain(smp, sex="FEMALE")
    assert strain(smp, sex="female").trimp == pytest.approx(female.trimp)
    assert strain(smp, sex="Female").trimp == pytest.approx(female.trimp)
    assert strain(smp, sex="male").trimp != pytest.approx(female.trimp)
    assert strain(smp, sex="OTHER").trimp == pytest.approx(strain(smp, sex="MALE").trimp)


def test_gap2_samples_sorted_internally() -> None:
    smp = samples([150] * 20 + [120] * 10 + [LOW])
    shuffled = smp[::2] + smp[1::2]
    assert strain(shuffled).trimp == pytest.approx(strain(smp).trimp)


def test_gap2_last_point_has_zero_duration() -> None:
    # 只有最后一个点高于阈值：Δt = 0，不贡献 TRIMP
    s = strain(samples([60] * 10 + [180]))
    assert s.trimp == pytest.approx(0.0)
    assert s.score == 0


def test_gap3_baseline_sd_is_sample_sd() -> None:
    vals = [48.0, 56.0] * 15
    b = M("baseline").baseline(vals, sd_floor=1.0)
    assert b is not None
    assert b.sd == pytest.approx(stdev(vals))
    lb = M("baseline").baseline([40.0, 60.0] * 10, log=True, sd_floor=0.05)
    assert lb is not None
    assert lb.sd == pytest.approx(stdev([math.log(40.0), math.log(60.0)] * 10))


def _hist(n: int, base: float, amp: float) -> list[float]:
    return [base + amp * ((i % 5) - 2) for i in range(n)]


def test_gap4_recovery_independent_of_history_order() -> None:
    h, r, p = _hist(30, 50, 3), _hist(30, 52, 1.5), _hist(30, 15, 0.2)
    a = M("recovery").recovery(55.0, 51.0, 0.9, 15.1, h, r, p)
    b = M("recovery").recovery(55.0, 51.0, 0.9, 15.1, h[::-1], r[::-1], p[::-1])
    assert a == b


def test_gap5_only_rhr_baseline_short_still_scores() -> None:
    rec = M("recovery").recovery(55.0, 60.0, 0.85, None, _hist(30, 50, 3), [52.0] * 13, [])
    assert rec.score is not None
    assert rec.reason is None
    assert rec.z_rhr == 0
    assert rec.rhr_range is None


def test_gap6_reason_priority() -> None:
    rec = M("recovery").recovery(None, 52.0, 0.85, None, [50.0] * 5, [52.0] * 30, [])
    assert rec.reason == "no_hrv"
    st = M("strain").strain
    assert st([], None, None, "MALE", []).reason == "no_hr_samples"
    assert st(samples([150, LOW]), None, None, "MALE", []).reason == "no_resting_hr"


def test_gap7_resp_baseline_needs_14_days_and_inclusive_threshold() -> None:
    h, r = _hist(30, 50, 3), _hist(30, 52, 1.5)
    rec = M("recovery").recovery
    assert rec(50.0, 52.0, 0.85, 20.0, h, r, [15.0] * 13).alerts == ()
    assert rec(50.0, 52.0, 0.85, 20.0, h, r, []).alerts == ()
    assert rec(50.0, 52.0, 0.85, 16.0, h, r, [15.0] * 14).alerts == ("resp_elevated",)
    assert rec(50.0, 52.0, 0.85, 15.9, h, r, [15.0] * 14).alerts == ()


@pytest.mark.parametrize(("age", "expected"), [(25, 191), (35, 184), (45, 177), (30, 187)])
def test_gap8_tanaka_rounds_half_up(age: int, expected: int) -> None:
    """决议 8：Tanaka 结果"四舍五入"为整数（x.5 进位，不是银行家舍入）。"""
    assert M("strain").max_hr(None, [], D.year - age, D) == expected


def test_gap10_sleep_need_none_handling() -> None:
    need = M("sleep").sleep_need_hours
    assert need(7.5, None, [7.5, 7.5, 7.5]) == pytest.approx(7.5)
    assert need(7.5, 0.0, [None, 6.5, None]) == pytest.approx(7.5 + 1 / 3)
    assert need(7.5, 0.0, [6.5, 6.5]) == pytest.approx(7.5 + 2 / 3)  # 按传入的晚数
    assert need(7.5, 0.0, []) == pytest.approx(7.5)


def test_gap12_strain_none_fields() -> None:
    s = strain([], acts=[("a1", T0, 600.0)])
    assert s.score is None
    assert s.trimp == 0
    assert s.activity_scores == {}
    assert s.other_score is None


def test_gap12_13_half_open_and_earliest_activity() -> None:
    smp = samples([150] * 31 + [LOW])  # 0..30 分钟 150 bpm，每点 Δt = 1
    acts = [
        ("b", T0 + timedelta(minutes=15), 600.0),  # [15, 25) 完全落在 a 内
        ("a", T0 + timedelta(minutes=10), 600.0),  # [10, 20)
    ]
    s = strain(smp, acts=acts)
    assert s.score is not None
    # a：10..19（第 20 分钟是结束点，不属于 a）；b：20..24（15..19 归属更早的 a）
    assert s.activity_scores["a"] == round(s.score * 10 / 31, 1)
    assert s.activity_scores["b"] == round(s.score * 5 / 31, 1)
    assert s.other_score == round(s.score - s.activity_scores["a"] - s.activity_scores["b"], 1)
    for v in [*s.activity_scores.values(), s.other_score]:
        assert v == round(v, 1)


def test_gap12_zero_contribution_activity_included() -> None:
    smp = samples([150] * 20 + [60] * 20 + [LOW])
    s = strain(smp, acts=[("rest", T0 + timedelta(minutes=25), 600.0)])
    assert s.activity_scores == {"rest": 0.0}
    assert s.other_score == s.score


def test_gap17_sleep_need_docstring_says_heuristic() -> None:
    doc = M("sleep").sleep_need_hours.__doc__ or ""
    assert "启发式" in doc


# ================================================================ report：缺口决议 9 / 11 / 14–16


def _base_rows(day: date, sleep_hours: dict[date, float]) -> list[Any]:
    rows: list[Any] = [ProfileRow("MALE", 1990, 175.0, MAXHR, "2026-11-20T00:00:00Z")]
    for k in range(35):
        d = day - timedelta(days=k)
        rows.append(StatsRow(d, REST, None, None, None, None, 2000, None, None))
    for d, h in sleep_hours.items():
        s = datetime.combine(d - timedelta(days=1), time(23), tzinfo=UTC)
        tot = int(h * 3600)
        rows.append(
            SleepRow(d, utc_str(s), utc_str(s + timedelta(seconds=tot)), tot, 1, 2, 3, 4, 80, 15.0)
        )
    return rows


def _store(rows: list[Any], tz: str = "UTC") -> tuple[Store, int]:
    store = Store(":memory:")
    acc = int(store.add_account("me", "cn", tz))
    store.upsert(acc, rows)
    return store, acc


def test_gap11_sleep_need_nights_and_strain_days() -> None:
    hours = {
        D: 7.0,
        D - timedelta(days=1): 7.5,
        D - timedelta(days=2): 7.0,
        D - timedelta(days=3): 6.5,
        D - timedelta(days=4): 6.0,
    }
    yday = D - timedelta(days=1)
    smp_y = utc_day_samples(yday, range(600, 780), 165)  # 昨天高负荷
    smp_d = utc_day_samples(D, range(600, 640), 130)  # 今天较低
    rows = _base_rows(D, hours) + [HrSample(utc_str(t), b) for t, b in smp_y + smp_d]
    store, acc = _store(rows)
    s = daily().daily_summary(store, acc, D)

    st_y = M("strain").strain(smp_y, float(REST), MAXHR, "MALE", []).score
    st_d = M("strain").strain(smp_d, float(REST), MAXHR, "MALE", []).score
    assert st_y is not None and st_d is not None and st_y > 10 and st_y != st_d
    need = M("sleep").sleep_need_hours
    tonight = need(7.5, st_d, [hours[D - timedelta(days=k)] for k in range(3)])
    assert s.sleep_need_hours == pytest.approx(tonight)
    last = need(7.5, st_y, [hours[D - timedelta(days=k)] for k in (1, 2, 3)])
    perf = M("sleep").sleep_performance(7.0, last)
    assert s.recovery.sleep_term == pytest.approx(M("recovery").sleep_term(perf))
    # 对照：错用今天负荷或 day..day-2 的结果不同
    wrong = need(7.5, st_d, [hours[D - timedelta(days=k)] for k in range(3)])
    assert M("sleep").sleep_performance(7.0, wrong) != pytest.approx(perf)


def test_gap2_report_last_point_does_not_use_next_day() -> None:
    yday = D - timedelta(days=1)
    smp_y = utc_day_samples(yday, range(1380, 1440), 170)  # 23:00–23:59 高心率，最后一点也高
    smp_d = utc_day_samples(D, range(0, 10), 170)
    rows = _base_rows(D, {}) + [HrSample(utc_str(t), b) for t, b in smp_y + smp_d]
    store, acc = _store(rows)
    exp = M("strain").strain(smp_y, float(REST), MAXHR, "MALE", [])
    got = daily().daily_summary(store, acc, yday).strain
    assert got.trimp == pytest.approx(exp.trimp)


@pytest.mark.parametrize(("days_ago", "used"), [(364, True), (365, False)])
def test_gap9_max_hr_window_inclusive_364_days(days_ago: int, used: bool) -> None:
    old = D - timedelta(days=days_ago)
    smp = utc_day_samples(D, range(600, 660), 150)
    rows = [r for r in _base_rows(D, {}) if not isinstance(r, ProfileRow)]
    rows += [ProfileRow("MALE", 1990, 175.0, None, "2026-11-20T00:00:00Z")]
    rows += [HrSample(utc_str(t), b) for t, b in smp]
    start = datetime.combine(old, time(7), tzinfo=UTC)
    rows.append(ActivityRow("old", old, "running", utc_str(start), 600.0, 150, 200, 1, 1, 1, "x"))
    store, acc = _store(rows)
    mx = 200 if used else M("strain").max_hr(None, [], 1990, D)
    exp = M("strain").strain(smp, float(REST), mx, "MALE", [])
    assert daily().daily_summary(store, acc, D).strain.trimp == pytest.approx(exp.trimp)


def test_gap14_daily_summary_structure() -> None:
    smp = utc_day_samples(D, range(600, 660), 150)
    start = datetime.combine(D, time(10), tzinfo=UTC)
    rows = _base_rows(D, {D: 7.0}) + [HrSample(utc_str(t), b) for t, b in smp]
    rows.append(ActivityRow("r1", D, "running", utc_str(start), 3600.0, 150, 160, 500, 3, 1, "x"))
    store, acc = _store(rows)
    s = daily().daily_summary(store, acc, D)
    assert dataclasses.is_dataclass(s)
    assert s.sleep_stages == {"deep": 1, "light": 2, "rem": 3, "awake": 4}
    assert isinstance(s.sleep_start_utc, str) and isinstance(s.sleep_end_utc, str)
    (a,) = s.activities
    assert type(a).__name__ == "ActivitySummary"
    assert (a.id, a.type, a.start_utc, a.duration_s, a.avg_hr, a.max_hr, a.kcal) == (
        "r1", "running", utc_str(start), 3600.0, 150, 160, 500,
    )  # fmt: skip
    assert a.strain == s.strain.activity_scores["r1"]
    assert a.strain is not None and a.strain > 0


def test_gap15_series_invalid_metric() -> None:
    store, acc = _store(_base_rows(D, {}))
    with pytest.raises(ValueError):
        daily().series(store, acc, "calories", D, D)


def test_gap16_unknown_account() -> None:
    store, acc = _store(_base_rows(D, {}))
    with pytest.raises(ValueError):
        daily().daily_summary(store, acc + 99, D)
    with pytest.raises(ValueError):
        daily().series(store, acc + 99, "hrv", D, D)


# ================================================================ 审查修复第 1 轮第 2 条


def test_round1_activity_longer_than_24h_counts_on_each_day() -> None:
    d0 = D - timedelta(days=1)
    start = datetime.combine(d0, time(12), tzinfo=UTC)  # d0 12:00 起 60 小时 -> D+2 00:00
    days = [d0, D, D + timedelta(days=1), D + timedelta(days=2)]
    smp: list[tuple[datetime, int]] = []
    for d in days:
        smp += utc_day_samples(d, range(0, 1430), 150)
    rows = _base_rows(D + timedelta(days=2), {}) + [HrSample(utc_str(t), b) for t, b in smp]
    rows.append(ActivityRow("ultra", d0, "hiking", utc_str(start), 60 * 3600.0, 150, 170, 1, 1, 1,
                            "x"))  # fmt: skip
    store, acc = _store(rows)
    sums = {d: daily().daily_summary(store, acc, d) for d in days}
    for d in days[:3]:
        assert sums[d].strain.activity_scores.get("ultra", 0) > 0, d
    # D+2 00:00 是结束点（半开区间），当天不再计入
    assert sums[days[3]].strain.activity_scores.get("ultra", 0) == 0
    (a,) = sums[d0].activities
    assert a.strain == sums[d0].strain.activity_scores["ultra"]
    for d in days[1:]:
        assert sums[d].activities == []


# ================================================================ 性能：series 一次加载


def test_series_loads_hr_once(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = _base_rows(D, {D - timedelta(days=k): 7.0 for k in range(35)})
    for k in range(30):
        day_smp = utc_day_samples(D - timedelta(days=k), range(600, 620), 150)[::5]
        rows += [HrSample(utc_str(t), b) for t, b in day_smp]
    store, acc = _store(rows)
    calls = {"hr": 0, "query": 0}
    orig_hr, orig_q = Store.query_hr, Store.query

    def hr(self: Store, *a: Any, **k: Any) -> Any:
        calls["hr"] += 1
        return orig_hr(self, *a, **k)

    def q(self: Store, *a: Any, **k: Any) -> Any:
        calls["query"] += 1
        return orig_q(self, *a, **k)

    monkeypatch.setattr(Store, "query_hr", hr)
    monkeypatch.setattr(Store, "query", q)
    daily().series(store, acc, "recovery", D - timedelta(days=4), D)
    short = dict(calls)
    calls.update(hr=0, query=0)
    daily().series(store, acc, "recovery", D - timedelta(days=29), D)
    assert calls["hr"] == 1
    assert calls == short  # 查询次数与天数无关
