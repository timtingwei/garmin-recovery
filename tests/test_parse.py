"""ingest/parse.py 的验收测试（纯函数，输入 fixture JSON）。

对应验收标准：
- 解析：给定 fixture JSON，正确解析出上表所有字段；字段缺失时存 NULL，不报错
- 解析：HRV 的 status 有值但 lastNightAvg 为空时，均值记为 NULL，status 照常保存
- 解析：全天心率中值为 null 的点跳过，不存 0
- 时区：睡眠和运动时间只取 *GMT 字段；Local 字段故意偏差 16 小时，结果不受影响
- 饮食：营养接口返回空时不写入行（解析层面见 test_sync.py）
"""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime
from typing import Any

import pytest
from fakes import FIXTURE_DAY, load

from garmin_recovery.ingest import parse

DAY = FIXTURE_DAY
TZ = "Asia/Shanghai"


def as_utc(value: Any) -> datetime:
    """把 *_utc 字段（ISO 8601 字符串或 datetime）转成带时区的 datetime，便于比较。"""
    if isinstance(value, datetime):
        dt = value
    else:
        assert isinstance(value, str), f"unexpected type {type(value)!r}"
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    assert dt.tzinfo is not None, f"UTC timestamp must carry a zone: {value!r}"
    return dt.astimezone(UTC)


def utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)  # type: ignore[misc]


def field_names(row: Any) -> set[str]:
    assert dataclasses.is_dataclass(row), "parse 输出应为 dataclass"
    return {f.name for f in dataclasses.fields(row)}


# ---------------------------------------------------------------- 字段完整解析


def test_parse_hrv_all_fields() -> None:
    """解析：HRV fixture 的所有字段正确映射到 daily_hrv。"""
    row = parse.parse_hrv(DAY, load("hrv"))
    assert row is not None
    assert field_names(row) == {
        "day",
        "last_night_avg",
        "weekly_avg",
        "status",
        "baseline_low",
        "baseline_high",
    }
    assert str(row.day) == "2026-11-20"
    assert row.last_night_avg == 50
    assert row.weekly_avg == 48
    assert row.status == "BALANCED"
    assert row.baseline_low == 42
    assert row.baseline_high == 58


def test_parse_sleep_all_fields() -> None:
    """解析：睡眠 fixture 的所有字段正确映射到 daily_sleep，时间为 UTC ISO 8601（...Z）。"""
    row = parse.parse_sleep(DAY, load("sleep"))
    assert row is not None
    assert field_names(row) == {
        "day",
        "start_utc",
        "end_utc",
        "total_s",
        "deep_s",
        "light_s",
        "rem_s",
        "awake_s",
        "score",
        "avg_resp",
    }
    assert str(row.day) == "2026-11-20"
    assert row.start_utc == "2026-11-19T14:05:00Z"
    assert row.end_utc == "2026-11-19T21:25:00Z"
    assert row.total_s == 25200  # 7 小时
    assert row.deep_s == 5400
    assert row.light_s == 12600
    assert row.rem_s == 7200
    assert row.awake_s == 1200
    assert row.score == 82
    assert row.avg_resp == pytest.approx(14.5)


def test_parse_stats_all_fields() -> None:
    """解析：每日统计 fixture 的所有字段正确映射到 daily_stats。"""
    row = parse.parse_stats(DAY, load("stats"))
    assert row is not None
    assert field_names(row) == {
        "day",
        "resting_hr",
        "avg_stress",
        "body_battery_max",
        "body_battery_min",
        "steps",
        "total_kcal",
        "active_kcal",
        "bmr_kcal",
    }
    assert str(row.day) == "2026-11-20"
    assert row.resting_hr == 52
    assert row.avg_stress == 28
    assert row.body_battery_max == 85
    assert row.body_battery_min == 20
    assert row.steps == 8500
    assert row.total_kcal == 2300
    assert row.active_kcal == 500
    assert row.bmr_kcal == 1800


def test_parse_heart_rates_fields() -> None:
    """解析：全天心率每个非 null 点映射为 hr_sample(ts_utc, bpm)。"""
    rows = parse.parse_heart_rates(load("heart_rates"))
    assert rows
    assert field_names(rows[0]) == {"ts_utc", "bpm"}
    got = sorted((as_utc(r.ts_utc), r.bpm) for r in rows)
    assert got == [
        (utc(2026, 11, 19, 16, 0), 58),
        (utc(2026, 11, 19, 16, 4), 61),
        (utc(2026, 11, 19, 16, 8), 60),
    ]


def test_parse_activities_all_fields() -> None:
    """解析：运动记录 fixture 的所有字段正确映射到 activity。"""
    rows = parse.parse_activities(load("activities"), TZ)
    assert len(rows) == 2
    assert field_names(rows[0]) == {
        "id",
        "day",
        "type",
        "start_utc",
        "duration_s",
        "avg_hr",
        "max_hr",
        "kcal",
        "aerobic_te",
        "anaerobic_te",
        "device_id",
    }
    run = next(r for r in rows if str(r.id) == "1234567890")
    assert run.type == "running"
    assert as_utc(run.start_utc) == utc(2026, 11, 19, 23, 30)
    assert run.duration_s == pytest.approx(3600.5)
    assert run.avg_hr == 145
    assert run.max_hr == 172
    assert run.kcal == 650
    assert run.aerobic_te == pytest.approx(3.2)
    assert run.anaerobic_te == pytest.approx(1.1)
    assert str(run.device_id) == "3456789012"


def test_parse_hr_zones_all_fields() -> None:
    """解析：运动心率区间映射为 activity_hr_zone(activity_id, zone, seconds, low_bpm)。"""
    rows = parse.parse_hr_zones("1234567890", load("activity_hr_zones"))
    assert len(rows) == 5
    assert field_names(rows[0]) == {"activity_id", "zone", "seconds", "low_bpm"}
    assert {str(r.activity_id) for r in rows} == {"1234567890"}
    got = sorted((r.zone, r.seconds, r.low_bpm) for r in rows)
    assert got == [
        (1, 300.0, 98),
        (2, 900.5, 117),
        (3, 1500.0, 137),
        (4, 700.0, 156),
        (5, 200.0, 176),
    ]


def test_parse_weigh_ins_fields_grams_to_kg() -> None:
    """解析：体重从克换算成 kg，timestampGMT 毫秒转 UTC，bodyFat 缺失为 NULL。"""
    rows = parse.parse_weigh_ins(load("weigh_ins"))
    assert field_names(rows[0]) == {"ts_utc", "weight_kg", "body_fat_pct", "source"}
    got = sorted((as_utc(r.ts_utc), r.weight_kg, r.body_fat_pct) for r in rows)
    assert got == [
        (utc(2026, 11, 18, 23, 40), pytest.approx(65.4), None),
        (utc(2026, 11, 19, 15, 30), pytest.approx(65.0), pytest.approx(22.5)),
    ]


def test_parse_weigh_ins_skips_unparseable_entries() -> None:
    """解析：体重里解析不了的条目（非 dict、缺 weight/timestampGMT）跳过，不报错。"""
    rows = parse.parse_weigh_ins(load("weigh_ins"))
    # fixture 有 4 个条目，其中 "garbage-entry" 和缺 weight/timestampGMT 的条目应被跳过
    assert len(rows) == 2


def test_parse_profile_all_fields_max_hr_null() -> None:
    """解析：用户资料映射 sex/birth_year/height_cm；原始数据没有最大心率，max_hr 为 NULL。"""
    row = parse.parse_profile(load("profile"))
    assert row is not None
    assert field_names(row) == {"sex", "birth_year", "height_cm", "max_hr", "updated_at"}
    assert row.sex == "MALE"
    assert row.birth_year == 1990
    assert row.height_cm == pytest.approx(178.0)
    assert row.max_hr is None


# ---------------------------------------------------------------- 字段缺失 -> NULL


def test_parse_hrv_missing_fields_are_null() -> None:
    """解析：字段缺失时存 NULL，不报错（HRV 缺 baseline、weeklyAvg）。"""
    raw = load("hrv")
    del raw["hrvSummary"]["baseline"]
    del raw["hrvSummary"]["weeklyAvg"]
    row = parse.parse_hrv(DAY, raw)
    assert row is not None
    assert row.last_night_avg == 50
    assert row.weekly_avg is None
    assert row.baseline_low is None
    assert row.baseline_high is None


def test_parse_sleep_missing_fields_are_null() -> None:
    """解析：字段缺失时存 NULL，不报错（睡眠缺 sleepScores、呼吸、REM）。"""
    raw = load("sleep")
    dto = raw["dailySleepDTO"]
    del dto["sleepScores"]
    del dto["averageRespirationValue"]
    del dto["remSleepSeconds"]
    row = parse.parse_sleep(DAY, raw)
    assert row is not None
    assert row.total_s == 25200
    assert row.score is None
    assert row.avg_resp is None
    assert row.rem_s is None


def test_parse_stats_missing_fields_are_null() -> None:
    """解析：字段缺失时存 NULL，不报错（统计缺 Body Battery、步数）。"""
    raw = load("stats")
    del raw["bodyBatteryHighestValue"]
    del raw["bodyBatteryLowestValue"]
    raw["totalSteps"] = None
    row = parse.parse_stats(DAY, raw)
    assert row is not None
    assert row.resting_hr == 52
    assert row.body_battery_max is None
    assert row.body_battery_min is None
    assert row.steps is None


def test_parse_activities_missing_fields_are_null() -> None:
    """解析：字段缺失时存 NULL，不报错（运动缺心率、训练效果、设备）。"""
    raw = load("activities")
    for k in ("averageHR", "maxHR", "aerobicTrainingEffect", "anaerobicTrainingEffect", "deviceId"):
        del raw[0][k]
    rows = parse.parse_activities(raw, TZ)
    run = next(r for r in rows if str(r.id) == "1234567890")
    assert run.avg_hr is None
    assert run.max_hr is None
    assert run.aerobic_te is None
    assert run.anaerobic_te is None
    assert run.device_id is None
    assert run.type == "running"


def test_parse_profile_missing_fields_are_null() -> None:
    """解析：字段缺失时存 NULL，不报错（资料缺身高、生日）。"""
    raw = load("profile")
    del raw["userData"]["height"]
    raw["userData"]["birthDate"] = None
    row = parse.parse_profile(raw)
    assert row is not None
    assert row.sex == "MALE"
    assert row.height_cm is None
    assert row.birth_year is None


@pytest.mark.parametrize("stress", [-1, -2])
def test_parse_stats_negative_stress_is_null(stress: int) -> None:
    """解析：averageStressLevel 为 -1/-2（无数据）时 avg_stress 存 NULL，不当成数值。"""
    raw = load("stats")
    raw["averageStressLevel"] = stress
    row = parse.parse_stats(DAY, raw)
    assert row is not None
    assert row.avg_stress is None


# ---------------------------------------------------------------- 无数据


@pytest.mark.parametrize("func", ["parse_hrv", "parse_sleep", "parse_stats"])
def test_parse_daily_none_payload_returns_none(func: str) -> None:
    """解析：整个响应为 null 时不写行（返回 None）。"""
    assert getattr(parse, func)(DAY, None) is None


def test_parse_sleep_without_sleep_time_returns_none() -> None:
    """解析：sleepTimeSeconds 为 null 时不写行。"""
    raw = load("sleep")
    raw["dailySleepDTO"]["sleepTimeSeconds"] = None
    assert parse.parse_sleep(DAY, raw) is None


@pytest.mark.parametrize(
    ("func", "args"),
    [
        ("parse_heart_rates", (None,)),
        ("parse_activities", (None, TZ)),
        ("parse_activities", ([], TZ)),
        ("parse_hr_zones", ("1234567890", None)),
        ("parse_hr_zones", ("1234567890", [])),
        ("parse_weigh_ins", (None,)),
        ("parse_weigh_ins", ({"dailyWeightSummaries": []},)),
    ],
)
def test_parse_list_empty_payload_returns_empty_list(func: str, args: tuple[Any, ...]) -> None:
    """解析：无数据返回 []，不报错。"""
    assert getattr(parse, func)(*args) == []


def test_parse_profile_none_returns_none() -> None:
    """解析：无资料时返回 None。"""
    assert parse.parse_profile(None) is None


# ---------------------------------------------------------------- HRV 特殊情况


def test_parse_hrv_status_without_last_night_avg() -> None:
    """解析：HRV status 有值但 lastNightAvg 为空时，均值为 NULL，status 照常保存。"""
    raw = load("hrv")
    raw["hrvSummary"]["lastNightAvg"] = None
    row = parse.parse_hrv(DAY, raw)
    assert row is not None
    assert row.last_night_avg is None
    assert row.status == "BALANCED"
    assert row.weekly_avg == 48


# ---------------------------------------------------------------- 心率 null 点


def test_parse_heart_rates_skips_null_points_not_zero() -> None:
    """解析：全天心率中值为 null 的点（没戴表）跳过，不存 0。"""
    rows = parse.parse_heart_rates(load("heart_rates"))
    assert len(rows) == 3  # fixture 5 个点，其中 2 个为 null
    assert all(r.bpm is not None and r.bpm > 0 for r in rows)
    skipped = {utc(2026, 11, 19, 16, 2), utc(2026, 11, 19, 16, 6)}
    assert not skipped & {as_utc(r.ts_utc) for r in rows}


def test_parse_heart_rates_all_null_returns_empty() -> None:
    """解析：全天心率全部为 null 时返回 []。"""
    raw = load("heart_rates")
    raw["heartRateValues"] = [[ts, None] for ts, _ in raw["heartRateValues"]]
    assert parse.parse_heart_rates(raw) == []


# ---------------------------------------------------------------- 时区


def test_timezone_sleep_uses_gmt_fields_only() -> None:
    """时区：睡眠时间只取 *GMT 字段；fixture 的 Local 字段偏差 16 小时，结果不受影响。"""
    raw = load("sleep")
    row = parse.parse_sleep(DAY, raw)
    assert row is not None
    assert row.start_utc == "2026-11-19T14:05:00Z"
    assert row.end_utc == "2026-11-19T21:25:00Z"
    # 再把 Local 字段改成任意值，结果仍然不变
    raw["dailySleepDTO"]["sleepStartTimestampLocal"] += 5 * 3_600_000
    raw["dailySleepDTO"]["sleepEndTimestampLocal"] -= 7 * 3_600_000
    row2 = parse.parse_sleep(DAY, raw)
    assert row2 is not None
    assert (row2.start_utc, row2.end_utc) == (row.start_utc, row.end_utc)


def test_timezone_activity_uses_gmt_and_account_tz_for_day() -> None:
    """时区：运动开始时间只取 startTimeGMT；day 由 GMT 换算到账号时区得到，忽略 startTimeLocal。"""
    rows = {str(r.id): r for r in parse.parse_activities(load("activities"), TZ)}
    run = rows["1234567890"]  # GMT 2026-11-19 23:30 -> 上海 2026-11-20 07:30
    assert as_utc(run.start_utc) == utc(2026, 11, 19, 23, 30)
    assert str(run.day) == "2026-11-20"
    ride = rows["1234567891"]  # GMT 2026-11-18 17:00 -> 上海 2026-11-19 01:00
    assert as_utc(ride.start_utc) == utc(2026, 11, 18, 17, 0)
    assert str(ride.day) == "2026-11-19"


def test_timezone_activity_day_follows_account_timezone() -> None:
    """时区：同一条运动在不同账号时区下 day 不同（UTC 账号按 GMT 日期）。"""
    rows = {str(r.id): r for r in parse.parse_activities(load("activities"), "UTC")}
    assert str(rows["1234567890"].day) == "2026-11-19"
    assert str(rows["1234567891"].day) == "2026-11-18"


def test_parse_functions_are_deterministic() -> None:
    """解析是纯函数：同样输入两次结果相同，且不修改输入。"""
    raw = load("sleep")
    before = repr(raw)
    assert parse.parse_sleep(DAY, raw) == parse.parse_sleep(DAY, raw)
    assert repr(raw) == before
