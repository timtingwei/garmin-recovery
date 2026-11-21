"""原始 Garmin JSON -> 结构化行。全部是纯函数：不访问网络和数据库，不修改输入。

时间一律取 *GMT 字段（中国区的 *Local 字段可能被时区偏移两次），输出 UTC 字符串
"YYYY-MM-DDTHH:MM:SSZ"。字段缺失时为 None，无数据时返回 None 或 []。
字段映射见 docs/specs/ingest-garmin.md 的"接口细节"。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any
from zoneinfo import ZoneInfo

log = logging.getLogger(__name__)

UTC_FMT = "%Y-%m-%dT%H:%M:%SZ"


# ---------------------------------------------------------------- 行类型（字段 = 表字段）


@dataclass(frozen=True)
class HrvRow:
    day: date
    last_night_avg: float | None
    weekly_avg: float | None
    status: str | None
    baseline_low: float | None
    baseline_high: float | None


@dataclass(frozen=True)
class SleepRow:
    day: date
    start_utc: str | None
    end_utc: str | None
    total_s: int | None
    deep_s: int | None
    light_s: int | None
    rem_s: int | None
    awake_s: int | None
    score: int | None
    avg_resp: float | None


@dataclass(frozen=True)
class StatsRow:
    day: date
    resting_hr: int | None
    avg_stress: int | None
    body_battery_max: int | None
    body_battery_min: int | None
    steps: int | None
    total_kcal: int | None
    active_kcal: int | None
    bmr_kcal: int | None


@dataclass(frozen=True)
class HrSample:
    ts_utc: str
    bpm: int


@dataclass(frozen=True)
class ActivityRow:
    id: str
    day: date
    type: str | None
    start_utc: str
    duration_s: float | None
    avg_hr: int | None
    max_hr: int | None
    kcal: int | None
    aerobic_te: float | None
    anaerobic_te: float | None
    device_id: str | None


@dataclass(frozen=True)
class HrZoneRow:
    activity_id: str
    zone: int
    seconds: float | None
    low_bpm: int | None


@dataclass(frozen=True)
class WeighInRow:
    ts_utc: str
    weight_kg: float
    body_fat_pct: float | None
    source: str


@dataclass(frozen=True)
class ProfileRow:
    sex: str | None
    birth_year: int | None
    height_cm: float | None
    max_hr: int | None
    updated_at: str


Row = (
    HrvRow | SleepRow | StatsRow | HrSample | ActivityRow | HrZoneRow | WeighInRow | ProfileRow
)


# ---------------------------------------------------------------- 工具


def _get(obj: Any, *keys: str) -> Any:
    for k in keys:
        if not isinstance(obj, dict):
            return None
        obj = obj.get(k)
    return obj


def _int(v: Any) -> int | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return int(v)


def _float(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v)


def _ms_to_utc(ms: Any) -> str | None:
    if isinstance(ms, bool) or not isinstance(ms, (int, float)):
        return None
    return datetime.fromtimestamp(ms / 1000, tz=UTC).strftime(UTC_FMT)


def _gmt_str_to_dt(s: Any) -> datetime | None:
    """Garmin 的 "YYYY-MM-DD HH:MM:SS"（UTC）-> 带时区的 datetime。"""
    if not isinstance(s, str):
        return None
    try:
        return datetime.fromisoformat(s.replace(" ", "T")).replace(tzinfo=UTC)
    except ValueError:
        return None


# ---------------------------------------------------------------- 每日数据


def parse_hrv(day: date, raw: Any) -> HrvRow | None:
    s = _get(raw, "hrvSummary")
    if not isinstance(s, dict):
        return None
    status = s.get("status")
    return HrvRow(
        day=day,
        last_night_avg=_float(s.get("lastNightAvg")),
        weekly_avg=_float(s.get("weeklyAvg")),
        status=status if isinstance(status, str) else None,
        baseline_low=_float(_get(s, "baseline", "balancedLow")),
        baseline_high=_float(_get(s, "baseline", "balancedUpper")),
    )


def parse_sleep(day: date, raw: Any) -> SleepRow | None:
    dto = _get(raw, "dailySleepDTO")
    if not isinstance(dto, dict) or _int(dto.get("sleepTimeSeconds")) is None:
        return None
    return SleepRow(
        day=day,
        start_utc=_ms_to_utc(dto.get("sleepStartTimestampGMT")),
        end_utc=_ms_to_utc(dto.get("sleepEndTimestampGMT")),
        total_s=_int(dto.get("sleepTimeSeconds")),
        deep_s=_int(dto.get("deepSleepSeconds")),
        light_s=_int(dto.get("lightSleepSeconds")),
        rem_s=_int(dto.get("remSleepSeconds")),
        awake_s=_int(dto.get("awakeSleepSeconds")),
        score=_int(_get(dto, "sleepScores", "overall", "value")),
        avg_resp=_float(dto.get("averageRespirationValue")),
    )


def parse_stats(day: date, raw: Any) -> StatsRow | None:
    if not isinstance(raw, dict) or not raw:
        return None
    stress = _int(raw.get("averageStressLevel"))
    return StatsRow(
        day=day,
        resting_hr=_int(raw.get("restingHeartRate")),
        avg_stress=stress if stress is not None and stress >= 0 else None,  # -1/-2 = 无数据
        body_battery_max=_int(raw.get("bodyBatteryHighestValue")),
        body_battery_min=_int(raw.get("bodyBatteryLowestValue")),
        steps=_int(raw.get("totalSteps")),
        total_kcal=_int(raw.get("totalKilocalories")),
        active_kcal=_int(raw.get("activeKilocalories")),
        bmr_kcal=_int(raw.get("bmrKilocalories")),
    )


def parse_heart_rates(raw: Any) -> list[HrSample]:
    values = _get(raw, "heartRateValues")
    if not isinstance(values, list):
        return []
    out: list[HrSample] = []
    for point in values:
        if not isinstance(point, (list, tuple)) or len(point) < 2:
            continue
        ts, bpm = _ms_to_utc(point[0]), _int(point[1])
        if ts is None or bpm is None:  # null = 没戴表，跳过，不存 0
            continue
        out.append(HrSample(ts_utc=ts, bpm=bpm))
    return out


# ---------------------------------------------------------------- 运动、体重、资料


def parse_activities(raw: Any, tz: str) -> list[ActivityRow]:
    if not isinstance(raw, list):
        return []
    zone = ZoneInfo(tz)
    out: list[ActivityRow] = []
    for a in raw:
        if not isinstance(a, dict) or a.get("activityId") is None:
            continue
        start = _gmt_str_to_dt(a.get("startTimeGMT"))
        if start is None:
            continue
        device = a.get("deviceId")
        type_key = _get(a, "activityType", "typeKey")
        out.append(
            ActivityRow(
                id=str(a["activityId"]),
                day=start.astimezone(zone).date(),
                type=type_key if isinstance(type_key, str) else None,
                start_utc=start.strftime(UTC_FMT),
                duration_s=_float(a.get("duration")),
                avg_hr=_int(a.get("averageHR")),
                max_hr=_int(a.get("maxHR")),
                kcal=_int(a.get("calories")),
                aerobic_te=_float(a.get("aerobicTrainingEffect")),
                anaerobic_te=_float(a.get("anaerobicTrainingEffect")),
                device_id=None if device is None else str(device),
            )
        )
    return out


def parse_hr_zones(activity_id: str, raw: Any) -> list[HrZoneRow]:
    if not isinstance(raw, list):
        return []
    out: list[HrZoneRow] = []
    for z in raw:
        num = _int(_get(z, "zoneNumber"))
        if num is None:
            continue
        out.append(
            HrZoneRow(
                activity_id=str(activity_id),
                zone=num,
                seconds=_float(z.get("secsInZone")),
                low_bpm=_int(z.get("zoneLowBoundary")),
            )
        )
    return out


def parse_weigh_ins(raw: Any) -> list[WeighInRow]:
    summaries = _get(raw, "dailyWeightSummaries")
    if not isinstance(summaries, list):
        return []
    out: list[WeighInRow] = []
    skipped = 0
    for s in summaries:
        metrics = _get(s, "allWeightMetrics")
        if not isinstance(metrics, list):
            continue
        for m in metrics:
            ts = _ms_to_utc(_get(m, "timestampGMT"))
            grams = _float(_get(m, "weight"))
            if ts is None or grams is None:
                skipped += 1
                continue
            out.append(
                WeighInRow(
                    ts_utc=ts,
                    weight_kg=round(grams / 1000, 3),
                    body_fat_pct=_float(m.get("bodyFat")),
                    source="garmin",
                )
            )
    if skipped:
        log.warning("weigh_ins: skipped %d unparseable entries", skipped)
    return out


def parse_profile(raw: Any) -> ProfileRow | None:
    user = _get(raw, "userData")
    if not isinstance(user, dict):
        return None
    gender = user.get("gender")
    birth = user.get("birthDate")
    birth_year: int | None = None
    if isinstance(birth, str) and len(birth) >= 4 and birth[:4].isdigit():
        birth_year = int(birth[:4])
    return ProfileRow(
        sex=gender if isinstance(gender, str) else None,
        birth_year=birth_year,
        height_cm=_float(user.get("height")),
        max_hr=None,  # Garmin 原始资料里没有最大心率，由 metrics 阶段估算
        updated_at=datetime.now(UTC).strftime(UTC_FMT),
    )
