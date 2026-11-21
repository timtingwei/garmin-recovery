"""report/daily.py（daily_summary、series）的验收测试（docs/specs/metrics.md）。

用 Store(":memory:") + upsert 构造 40 天的虚构数据，断言各字段与单独调用 metrics 纯函数的结果一致。

对应验收标准：
- daily_summary：各字段与纯函数结果一致；只读该账号的数据；基线不包含当天、窗口 30 天
- 负荷："当天"按账号时区划分（UTC 16:00 前后的采样点分属上海时区的两天）
- 最大心率优先级（profile → 过去 365 天运动最大值 → Tanaka）；静息心率缺失时用 30 天基线均值
- series：[start, end] 每天一项，没有数据的天为 None

数据设计上避开规格未定义的细节（见各 helper 的注释）：
- 所有晚上的睡眠都是 7.0 小时，所以无论"过去 3 晚"取哪 3 晚，睡眠债都是 0.5 小时
- 昨天的负荷 ≤ 10，所以昨晚的睡眠需求没有负荷加成 -> 昨晚需求 8.0，睡眠表现 0.875
- 每个本地日最后一个采样点低于阈值，所以"最后一个点的时长"如何取不影响结果
- 运动最大心率：今天的运动 183、10 天前 185、400 天前 200 -> 无论是否含当天，结果都是 185
"""

from __future__ import annotations

import importlib
import math
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from garmin_recovery.ingest.parse import (
    ActivityRow,
    HrSample,
    HrvRow,
    ProfileRow,
    SleepRow,
    StatsRow,
)
from garmin_recovery.storage.db import Store

TZ = "Asia/Shanghai"
ZONE = ZoneInfo(TZ)
D = date(2026, 11, 20)
FMT = "%Y-%m-%dT%H:%M:%SZ"
SLEEP_S = 7 * 3600
DEEP, LIGHT, REM, AWAKE = 5000, 15000, 5200, 1300


def metrics(name: str) -> Any:
    return importlib.import_module(f"garmin_recovery.metrics.{name}")


def daily() -> Any:
    return importlib.import_module("garmin_recovery.report.daily")


def local_dt(day: date, h: int = 0, m: int = 0) -> datetime:
    return datetime.combine(day, time(h, m), tzinfo=ZONE).astimezone(UTC)


def utc_str(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime(FMT)


def day_samples(
    day: date, blocks: list[tuple[int, int, int, int, int]]
) -> list[tuple[datetime, int]]:
    """本地日 day 的 0:00–23:58，每 2 分钟一个点，默认 60 bpm（低于阈值）。

    blocks: (开始时, 开始分, 结束时, 结束分, bpm)，[开始, 结束) 内的点改成 bpm。
    最后一个点 23:58 总是 60 bpm。
    """
    out: list[tuple[datetime, int]] = []
    start = local_dt(day)
    for i in range(720):
        ts = start + timedelta(minutes=2 * i)
        loc = ts.astimezone(ZONE)
        mins = loc.hour * 60 + loc.minute
        bpm = 60
        for h1, m1, h2, m2, b in blocks:
            if h1 * 60 + m1 <= mins < h2 * 60 + m2 and i < 719:
                bpm = b
        out.append((ts, bpm))
    return out


# ---------------------------------------------------------------- 数据集


def hrv_value(i: int, shift: float) -> float | None:
    """day = D - i 的 HRV。i=12 缺失；31 天以前是离群值（检验 30 天窗口）。"""
    if i == 0:
        return 58.0 + shift
    if i == 12:
        return None
    if i > 30:
        return 90.0 + shift
    return 50.0 + (i % 7) - 3 + shift


def rhr_value(i: int, shift: int) -> int:
    if i == 0:
        return 54 + shift
    if i > 30:
        return 70 + shift
    return 52 + (i % 3) - 1 + shift


def resp_value(i: int) -> float:
    return 16.5 if i == 0 else 15.0 + (i % 2) * 0.2


class Dataset:
    def __init__(self, store: Store, name: str, *, variant: int = 0) -> None:
        self.store = store
        self.id = int(store.add_account(name, "cn", TZ))
        self.variant = variant
        hrv_shift = 20.0 * variant
        rhr_shift = 8 * variant
        rows: list[Any] = []
        self.hrv: dict[date, float | None] = {}
        self.rhr: dict[date, int | None] = {}
        self.resp: dict[date, float | None] = {}
        self.sleep_score: dict[date, int | None] = {}
        for i in range(41):
            day = D - timedelta(days=i)
            h = hrv_value(i, hrv_shift)
            self.hrv[day] = h
            if h is not None:
                rows.append(HrvRow(day, h, h, "BALANCED", 40.0, 70.0))
            r = rhr_value(i, rhr_shift)
            self.rhr[day] = r
            rows.append(StatsRow(day, r, 30, 90, 20, 8000, 2400 - 300 * variant + i, 600, 1700))
            if i == 20:
                self.resp[day] = None
                self.sleep_score[day] = None
                continue
            score = 80 - (i % 5) - 20 * variant
            self.resp[day] = resp_value(i)
            self.sleep_score[day] = score
            start = local_dt(day - timedelta(days=1), 23, 0)
            end = start + timedelta(seconds=SLEEP_S + AWAKE)
            rows.append(
                SleepRow(day, utc_str(start), utc_str(end), SLEEP_S, DEEP, LIGHT, REM, AWAKE,
                         score, resp_value(i))
            )  # fmt: skip

        # 运动：今天 08:00–09:00（本地），10 天前，400 天前（超出 365 天）
        self.act_start = local_dt(D, 8, 0)
        rows += [
            ActivityRow("act-today", D, "running", utc_str(self.act_start), 3600.0, 140, 183,
                        500, 3.0, 1.0, "dev"),
            ActivityRow("act-10", D - timedelta(days=10), "running",
                        utc_str(local_dt(D - timedelta(days=10), 7, 0)), 1800.0, 135, 185,
                        300, 2.5, 0.5, "dev"),
            ActivityRow("act-old", D - timedelta(days=400), "running",
                        utc_str(local_dt(D - timedelta(days=400), 7, 0)), 1800.0, 150, 200,
                        300, 2.5, 0.5, "dev"),
        ]  # fmt: skip
        rows.append(ProfileRow("FEMALE" if variant else "MALE", 1990, 175.0, None,
                               "2026-11-20T00:00:00Z"))  # fmt: skip

        # 心率点：昨天、今天（本地日）
        if variant:
            self.samples = {
                D - timedelta(days=1): day_samples(D - timedelta(days=1), [(0, 0, 23, 0, 150)]),
                D: day_samples(D, [(0, 0, 23, 0, 140)]),
            }
        else:
            self.samples = {
                # 昨天 23:30–23:50（= UTC 15:30–15:50，紧挨 UTC 16:00）有一段轻度活动，负荷 < 10
                # （110 bpm：HRr = 58/133 ≈ 0.44，高于 0.40 阈值，所以负荷 > 0）
                D - timedelta(days=1): day_samples(D - timedelta(days=1), [(23, 30, 23, 50, 110)]),
                # 今天：运动 08:00–09:00 150 bpm；傍晚 18:00–18:32 散步 120 bpm
                # （HRr 均 ≥ 0.40，负荷 > 10）
                D: day_samples(D, [(8, 0, 9, 0, 150), (18, 0, 18, 32, 120)]),
            }
        for smp in self.samples.values():
            rows += [HrSample(utc_str(ts), bpm) for ts, bpm in smp]
        store.upsert(self.id, rows)

    def history(self, d: dict[date, Any], day: date) -> list[Any]:
        """day 之前 30 天（不含 day）。"""
        return [d.get(day - timedelta(days=k)) for k in range(1, 31)]

    def expected_strain(self, day: date = D, max_hr: int | None = None) -> Any:
        mx = max_hr if max_hr is not None else metrics("strain").max_hr(None, [185], 1990, day)
        acts = [("act-today", self.act_start, 3600.0)] if day == D else []
        return metrics("strain").strain(self.samples[day], float(self.rhr[day]), mx, "MALE", acts)


@pytest.fixture
def ds() -> tuple[Store, Dataset, Dataset]:
    store = Store(":memory:")
    a = Dataset(store, "me")
    b = Dataset(store, "family", variant=1)
    return store, a, b


# ---------------------------------------------------------------- daily_summary


def test_daily_summary_basic_fields(ds: tuple[Store, Dataset, Dataset]) -> None:
    store, a, _ = ds
    s = daily().daily_summary(store, a.id, D)
    assert s.day == D
    assert s.sleep_score == a.sleep_score[D]
    assert s.sleep_hours == pytest.approx(7.0)
    assert s.burn_kcal == 2400
    assert len(s.activities) == 1


def test_daily_summary_sleep_stages_and_times(ds: tuple[Store, Dataset, Dataset]) -> None:
    store, a, _ = ds
    s = daily().daily_summary(store, a.id, D)
    stages = s.sleep_stages
    vals = list(stages.values()) if isinstance(stages, dict) else list(stages)
    assert sorted(vals) == sorted([DEEP, LIGHT, REM, AWAKE])
    start = local_dt(D - timedelta(days=1), 23, 0)
    end = start + timedelta(seconds=SLEEP_S + AWAKE)
    # 类型规格未定义：接受 UTC 字符串或带时区的 datetime
    assert s.sleep_start_utc in (utc_str(start), start)
    assert s.sleep_end_utc in (utc_str(end), end)


def test_daily_summary_strain_matches_pure_function(ds: tuple[Store, Dataset, Dataset]) -> None:
    store, a, _ = ds
    s = daily().daily_summary(store, a.id, D)
    exp = a.expected_strain()
    assert exp.score is not None and exp.score > 10  # 数据设计：今天有负荷加成
    assert s.strain.score == pytest.approx(exp.score)
    assert s.strain.trimp == pytest.approx(exp.trimp)
    assert s.strain.reason is None
    assert s.strain.activity_scores == pytest.approx(exp.activity_scores)
    assert s.strain.other_score == pytest.approx(exp.other_score)


def test_daily_summary_recovery_matches_pure_function(ds: tuple[Store, Dataset, Dataset]) -> None:
    store, a, _ = ds
    s = daily().daily_summary(store, a.id, D)
    # 昨晚需求 = 7.5 + 0（昨天负荷 ≤ 10）+ 0.5（3 晚各欠 0.5 小时 / 3）= 8.0
    perf = metrics("sleep").sleep_performance(7.0, 8.0)
    exp = metrics("recovery").recovery(
        hrv=a.hrv[D],
        rhr=float(a.rhr[D]),
        sleep_performance=perf,
        resp=a.resp[D],
        hrv_history=a.history(a.hrv, D),
        rhr_history=[float(x) for x in a.history(a.rhr, D)],
        resp_history=a.history(a.resp, D),
    )
    assert exp.score is not None
    assert s.recovery.score == exp.score
    assert s.recovery.zone == exp.zone
    assert s.recovery.reason is None
    assert s.recovery.z_hrv == pytest.approx(exp.z_hrv)
    assert s.recovery.z_rhr == pytest.approx(exp.z_rhr)
    assert s.recovery.sleep_term == pytest.approx(exp.sleep_term)
    assert s.recovery.hrv_range == pytest.approx(exp.hrv_range)
    assert s.recovery.rhr_range == pytest.approx(exp.rhr_range)
    assert s.recovery.alerts == exp.alerts
    assert "resp_elevated" in s.recovery.alerts  # 今天 16.5，均值约 15.1


def test_daily_summary_strain_target_and_sleep_need(ds: tuple[Store, Dataset, Dataset]) -> None:
    store, a, _ = ds
    s = daily().daily_summary(store, a.id, D)
    assert s.strain_target == metrics("recovery").strain_target(s.recovery.score)
    exp_need = metrics("sleep").sleep_need_hours(7.5, a.expected_strain().score, [7.0, 7.0, 7.0])
    assert s.sleep_need_hours == pytest.approx(exp_need)


def test_daily_summary_base_sleep_hours_parameter(ds: tuple[Store, Dataset, Dataset]) -> None:
    store, a, _ = ds
    s = daily().daily_summary(store, a.id, D, base_sleep_hours=8.0)
    exp_need = metrics("sleep").sleep_need_hours(8.0, a.expected_strain().score, [7.0, 7.0, 7.0])
    assert s.sleep_need_hours == pytest.approx(exp_need)
    # 昨晚需求 = 8.0 + 0 + 1.0（3 晚各欠 1 小时 / 3）= 9.0
    perf = metrics("sleep").sleep_performance(7.0, 9.0)
    exp = metrics("recovery").recovery(
        a.hrv[D], float(a.rhr[D]), perf, a.resp[D], a.history(a.hrv, D),
        [float(x) for x in a.history(a.rhr, D)], a.history(a.resp, D),
    )  # fmt: skip
    assert s.recovery.score == exp.score
    assert s.recovery.sleep_term == pytest.approx(exp.sleep_term)


def test_daily_summary_baseline_excludes_today_and_older_than_30_days(
    ds: tuple[Store, Dataset, Dataset],
) -> None:
    store, a, _ = ds
    s = daily().daily_summary(store, a.id, D)
    window = metrics("baseline").baseline(a.history(a.hrv, D), log=True, sd_floor=0.05)
    assert window is not None
    assert s.recovery.z_hrv == pytest.approx((math.log(a.hrv[D]) - window.mean) / window.sd)
    with_today = metrics("baseline").baseline(
        [a.hrv[D], *a.history(a.hrv, D)], log=True, sd_floor=0.05
    )
    with_old = metrics("baseline").baseline(
        [a.hrv.get(D - timedelta(days=k)) for k in range(1, 41)], log=True, sd_floor=0.05
    )
    for other in (with_today, with_old):
        assert other is not None
        assert s.recovery.z_hrv != pytest.approx((math.log(a.hrv[D]) - other.mean) / other.sd)


def test_daily_summary_only_reads_own_account(ds: tuple[Store, Dataset, Dataset]) -> None:
    store, a, b = ds
    sa = daily().daily_summary(store, a.id, D)
    sb = daily().daily_summary(store, b.id, D)
    assert sa.burn_kcal == 2400
    assert sb.burn_kcal == 2100
    assert sa.sleep_score == a.sleep_score[D]
    assert sb.sleep_score == b.sleep_score[D]
    assert sa.strain.trimp == pytest.approx(a.expected_strain().trimp)
    assert sb.strain.trimp > sa.strain.trimp
    assert sa.recovery.z_hrv != pytest.approx(sb.recovery.z_hrv)
    assert len(sb.activities) == 1


def test_daily_summary_isolation_against_empty_account() -> None:
    store = Store(":memory:")
    empty = int(store.add_account("empty", "cn", TZ))
    a = Dataset(store, "me")
    s = daily().daily_summary(store, empty, D)
    assert s.sleep_score is None
    assert s.burn_kcal is None
    assert s.recovery.score is None
    assert s.recovery.reason == "no_hrv"
    assert s.strain.score is None
    assert len(s.activities) == 0
    assert daily().daily_summary(store, a.id, D).sleep_score == a.sleep_score[D]


def test_daily_summary_no_hrv_today() -> None:
    store = Store(":memory:")
    a = Dataset(store, "me")
    # 只删掉今天的 HRV：再建一个没有今天 HRV 的账号更直接
    store2 = Store(":memory:")
    acc = int(store2.add_account("me", "cn", TZ))
    rows = [r for r in _rows_of(store, a.id) if not (isinstance(r, HrvRow) and r.day == D)]
    store2.upsert(acc, rows)
    s = daily().daily_summary(store2, acc, D)
    assert s.recovery.score is None
    assert s.recovery.reason == "no_hrv"
    assert s.strain_target is None


def test_daily_summary_no_hr_samples_day(ds: tuple[Store, Dataset, Dataset]) -> None:
    store, a, _ = ds
    s = daily().daily_summary(store, a.id, D - timedelta(days=5))
    assert s.strain.score is None
    assert s.strain.reason == "no_hr_samples"


# ---------------------------------------------------------------- 时区划分


def test_strain_day_split_by_account_timezone() -> None:
    """UTC 16:00 = 上海 0:00。UTC D 15:00–15:50 属于上海 D 日，UTC D 16:00–16:50 属于 D+1 日。"""
    store = Store(":memory:")
    acc = int(store.add_account("me", "cn", TZ))
    d1 = D + timedelta(days=1)
    base = datetime(D.year, D.month, D.day, tzinfo=UTC)
    before = [(base + timedelta(hours=15, minutes=2 * i), 150) for i in range(26)]  # 15:00–15:50
    before += [(base + timedelta(hours=15, minutes=52 + 2 * i), 60) for i in range(4)]  # –15:58
    after = [(base + timedelta(hours=16, minutes=2 * i), 130) for i in range(26)]  # 16:00–16:50
    after += [(base + timedelta(hours=16, minutes=52 + 2 * i), 60) for i in range(4)]
    rows: list[Any] = [
        StatsRow(D, 55, None, None, None, None, None, None, None),
        StatsRow(d1, 55, None, None, None, None, None, None, None),
        ProfileRow("MALE", 1990, 175.0, 190, "2026-11-20T00:00:00Z"),
    ]
    rows += [HrSample(utc_str(ts), bpm) for ts, bpm in before + after]
    store.upsert(acc, rows)

    st = metrics("strain").strain
    exp_d = st(before, 55.0, 190, "MALE", [])
    exp_d1 = st(after, 55.0, 190, "MALE", [])
    utc_day = st(before + after, 55.0, 190, "MALE", [])

    s_d = daily().daily_summary(store, acc, D)
    s_d1 = daily().daily_summary(store, acc, d1)
    assert s_d.strain.trimp == pytest.approx(exp_d.trimp)
    assert s_d.strain.score == pytest.approx(exp_d.score)
    assert s_d1.strain.trimp == pytest.approx(exp_d1.trimp)
    assert s_d1.strain.score == pytest.approx(exp_d1.score)
    assert s_d.strain.trimp != pytest.approx(utc_day.trimp)
    # 上海 D-1 日 = UTC D-2 16:00 至 D-1 16:00，没有任何点
    s_prev = daily().daily_summary(store, acc, D - timedelta(days=1))
    assert s_prev.strain.reason == "no_hr_samples"


def test_daily_summary_late_evening_samples_belong_to_local_day(
    ds: tuple[Store, Dataset, Dataset],
) -> None:
    """主数据集：昨天本地 23:30–23:50（UTC 15:30–15:50）的活动只计入昨天。"""
    store, a, _ = ds
    s_today = daily().daily_summary(store, a.id, D)
    s_yday = daily().daily_summary(store, a.id, D - timedelta(days=1))
    assert s_today.strain.trimp == pytest.approx(a.expected_strain().trimp)
    assert s_yday.strain.score is not None and 0 < s_yday.strain.score <= 10


# ---------------------------------------------------------------- 最大心率 / 静息心率回退


def _rows_of(store: Store, acc: int) -> list[Any]:
    """把一个账号的结构化表读回行对象（用于复制数据集再做小修改）。"""
    rows: list[Any] = []
    for r in store.query(acc, "daily_hrv"):
        rows.append(HrvRow(date.fromisoformat(r["day"]), r["last_night_avg"], r["weekly_avg"],
                           r["status"], r["baseline_low"], r["baseline_high"]))  # fmt: skip
    for r in store.query(acc, "daily_stats"):
        rows.append(StatsRow(date.fromisoformat(r["day"]), r["resting_hr"], r["avg_stress"],
                             r["body_battery_max"], r["body_battery_min"], r["steps"],
                             r["total_kcal"], r["active_kcal"], r["bmr_kcal"]))  # fmt: skip
    for r in store.query(acc, "daily_sleep"):
        rows.append(SleepRow(date.fromisoformat(r["day"]), r["start_utc"], r["end_utc"],
                             r["total_s"], r["deep_s"], r["light_s"], r["rem_s"], r["awake_s"],
                             r["score"], r["avg_resp"]))  # fmt: skip
    for r in store.query(acc, "hr_sample"):
        rows.append(HrSample(r["ts_utc"], r["bpm"]))
    for r in store.query(acc, "activity"):
        rows.append(ActivityRow(r["id"], date.fromisoformat(r["day"]), r["type"], r["start_utc"],
                                r["duration_s"], r["avg_hr"], r["max_hr"], r["kcal"],
                                r["aerobic_te"], r["anaerobic_te"], r["device_id"]))  # fmt: skip
    for r in store.query(acc, "profile"):
        rows.append(ProfileRow(r["sex"], r["birth_year"], r["height_cm"], r["max_hr"],
                               r["updated_at"]))  # fmt: skip
    return rows


def test_daily_summary_max_hr_from_activities_within_365_days(
    ds: tuple[Store, Dataset, Dataset],
) -> None:
    store, a, _ = ds
    s = daily().daily_summary(store, a.id, D)
    assert s.strain.trimp == pytest.approx(a.expected_strain(max_hr=185).trimp)
    # 400 天前的 200 不应被使用
    assert s.strain.trimp != pytest.approx(a.expected_strain(max_hr=200).trimp)


def test_daily_summary_max_hr_profile_first(ds: tuple[Store, Dataset, Dataset]) -> None:
    store, a, _ = ds
    store.upsert(a.id, [ProfileRow("MALE", 1990, 175.0, 192, "2026-11-21T00:00:00Z")])
    s = daily().daily_summary(store, a.id, D)
    assert s.strain.trimp == pytest.approx(a.expected_strain(max_hr=192).trimp)


def test_daily_summary_max_hr_tanaka_without_activities() -> None:
    src = Store(":memory:")
    a = Dataset(src, "me")
    store = Store(":memory:")
    acc = int(store.add_account("me", "cn", TZ))
    store.upsert(acc, [r for r in _rows_of(src, a.id) if not isinstance(r, ActivityRow)])
    s = daily().daily_summary(store, acc, D)
    mx = metrics("strain").max_hr(None, [], 1990, D)
    exp = metrics("strain").strain(a.samples[D], float(a.rhr[D]), mx, "MALE", [])
    assert s.strain.trimp == pytest.approx(exp.trimp)
    assert s.strain.score == pytest.approx(exp.score)


def test_daily_summary_no_max_hr() -> None:
    src = Store(":memory:")
    a = Dataset(src, "me")
    store = Store(":memory:")
    acc = int(store.add_account("me", "cn", TZ))
    store.upsert(
        acc,
        [r for r in _rows_of(src, a.id) if not isinstance(r, ActivityRow | ProfileRow)],
    )
    s = daily().daily_summary(store, acc, D)
    assert s.strain.score is None
    assert s.strain.reason == "no_max_hr"


def test_daily_summary_resting_hr_falls_back_to_baseline_mean() -> None:
    src = Store(":memory:")
    a = Dataset(src, "me")
    store = Store(":memory:")
    acc = int(store.add_account("me", "cn", TZ))
    rows = []
    for r in _rows_of(src, a.id):
        if isinstance(r, StatsRow) and r.day == D:
            r = StatsRow(D, None, *[getattr(r, f) for f in (
                "avg_stress", "body_battery_max", "body_battery_min", "steps", "total_kcal",
                "active_kcal", "bmr_kcal")])  # fmt: skip
        rows.append(r)
    store.upsert(acc, rows)
    s = daily().daily_summary(store, acc, D)
    bl = metrics("baseline").baseline([float(x) for x in a.history(a.rhr, D)], sd_floor=1.0)
    assert bl is not None
    mx = metrics("strain").max_hr(None, [185], 1990, D)
    exp = metrics("strain").strain(
        a.samples[D], bl.mean, mx, "MALE", [("act-today", a.act_start, 3600.0)]
    )
    assert s.strain.trimp == pytest.approx(exp.trimp)
    assert s.strain.score == pytest.approx(exp.score)
    assert s.recovery.z_rhr == 0


def test_daily_summary_no_resting_hr_at_all() -> None:
    store = Store(":memory:")
    acc = int(store.add_account("me", "cn", TZ))
    smp = day_samples(D, [(8, 0, 9, 0, 150)])
    store.upsert(
        acc,
        [ProfileRow("MALE", 1990, 175.0, 190, "2026-11-20T00:00:00Z")]
        + [HrSample(utc_str(ts), bpm) for ts, bpm in smp],
    )
    s = daily().daily_summary(store, acc, D)
    assert s.strain.score is None
    assert s.strain.reason == "no_resting_hr"


# ---------------------------------------------------------------- series


def _dates(start: date, end: date) -> list[date]:
    return [start + timedelta(days=k) for k in range((end - start).days + 1)]


def test_series_one_item_per_day(ds: tuple[Store, Dataset, Dataset]) -> None:
    store, a, _ = ds
    start, end = D - timedelta(days=29), D
    for metric in ("recovery", "hrv", "rhr", "sleep_hours", "sleep_score", "strain"):
        out = daily().series(store, a.id, metric, start, end)
        assert [d for d, _ in out] == _dates(start, end), metric


def test_series_single_day(ds: tuple[Store, Dataset, Dataset]) -> None:
    store, a, _ = ds
    out = daily().series(store, a.id, "hrv", D, D)
    assert out == [(D, pytest.approx(a.hrv[D]))]


def test_series_hrv_missing_day_is_none(ds: tuple[Store, Dataset, Dataset]) -> None:
    store, a, _ = ds
    start, end = D - timedelta(days=14), D
    out = dict(daily().series(store, a.id, "hrv", start, end))
    assert out[D - timedelta(days=12)] is None
    for d in _dates(start, end):
        if a.hrv[d] is not None:
            assert out[d] == pytest.approx(a.hrv[d])


def test_series_rhr(ds: tuple[Store, Dataset, Dataset]) -> None:
    store, a, _ = ds
    start, end = D - timedelta(days=10), D
    out = dict(daily().series(store, a.id, "rhr", start, end))
    for d in _dates(start, end):
        assert out[d] == pytest.approx(a.rhr[d])


def test_series_sleep_missing_day_is_none(ds: tuple[Store, Dataset, Dataset]) -> None:
    store, a, _ = ds
    start, end = D - timedelta(days=25), D
    hours = dict(daily().series(store, a.id, "sleep_hours", start, end))
    scores = dict(daily().series(store, a.id, "sleep_score", start, end))
    missing = D - timedelta(days=20)
    assert hours[missing] is None
    assert scores[missing] is None
    for d in _dates(start, end):
        if d != missing:
            assert hours[d] == pytest.approx(7.0)
            assert scores[d] == pytest.approx(a.sleep_score[d])


def test_series_days_outside_data_are_none(ds: tuple[Store, Dataset, Dataset]) -> None:
    store, a, _ = ds
    start, end = D + timedelta(days=1), D + timedelta(days=3)
    for metric in ("recovery", "hrv", "rhr", "sleep_hours", "sleep_score", "strain"):
        out = daily().series(store, a.id, metric, start, end)
        assert out == [(d, None) for d in _dates(start, end)], metric


def test_series_strain_and_recovery_match_daily_summary(
    ds: tuple[Store, Dataset, Dataset],
) -> None:
    store, a, _ = ds
    start, end = D - timedelta(days=3), D
    strain_s = dict(daily().series(store, a.id, "strain", start, end))
    rec_s = dict(daily().series(store, a.id, "recovery", start, end))
    for d in _dates(start, end):
        summ = daily().daily_summary(store, a.id, d)
        if summ.strain.score is None:
            assert strain_s[d] is None
        else:
            assert strain_s[d] == pytest.approx(summ.strain.score)
        if summ.recovery.score is None:
            assert rec_s[d] is None
        else:
            assert rec_s[d] == pytest.approx(summ.recovery.score)
    # 只有昨天、今天有心率点
    assert strain_s[D - timedelta(days=3)] is None
    assert strain_s[D] is not None
    assert rec_s[D] is not None


def test_series_only_reads_own_account(ds: tuple[Store, Dataset, Dataset]) -> None:
    store, a, b = ds
    start, end = D - timedelta(days=5), D
    ha = dict(daily().series(store, a.id, "hrv", start, end))
    hb = dict(daily().series(store, b.id, "hrv", start, end))
    for d in _dates(start, end):
        assert ha[d] == pytest.approx(a.hrv[d])
        assert hb[d] == pytest.approx(b.hrv[d])
