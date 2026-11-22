"""每周健康习惯分与训练负荷比的组装（读 Store，调用 metrics.health 纯函数）。

规格：docs/specs/deficit-health.md「PR B」。每天的负荷、建议区间、睡眠需求与 daily_summary 一致。
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from garmin_recovery.metrics.health import (
    MIN_DAYS,
    equivalent_minutes,
    health_score,
    load_ratio,
    sleep_enough_score,
    sleep_regular_score,
    strain_fit,
    strain_fit_score,
    volume_score,
)
from garmin_recovery.report.daily import _Data
from garmin_recovery.storage.db import Store

LOAD_DAYS_SHORT, LOAD_DAYS_LONG = 7, 28


def _onset_minutes(start_utc: str | None, zone: ZoneInfo) -> float | None:
    """入睡时间 → 距当地 12:00 的分钟数 = (时 × 60 + 分 − 720) mod 1440。"""
    if not start_utc:
        return None
    loc = datetime.fromisoformat(start_utc.replace("Z", "+00:00")).astimezone(UTC).astimezone(zone)
    return float((loc.hour * 60 + loc.minute - 720) % 1440)


def _zone_seconds(store: Store, account_id: int, days: Sequence[date]) -> dict[int, float]:
    """这些日子（按 activity.day）所有运动的心率区间秒数合计。"""
    keys = {d.isoformat() for d in days}
    ids = {a["id"] for a in store.query(account_id, "activity") if a["day"] in keys}
    out: dict[int, float] = {}
    for z in store.query(account_id, "activity_hr_zone"):
        if z["activity_id"] in ids and z["seconds"] is not None:
            out[z["zone"]] = out.get(z["zone"], 0.0) + float(z["seconds"])
    return out


def _week(
    store: Store, account_id: int, data: _Data | None, days: Sequence[date], base: float
) -> dict[str, Any]:
    if not days:
        out = health_score(None, None, None, None)
        out.update(days_with_sleep=0, days_with_strain=0)
        return out
    if data is None:
        data = _Data(store, account_id, min(days) - timedelta(days=1), max(days))
    slept, need, onset, fits = [], [], [], []
    with_strain = 0
    for d in days:
        s = data.summary(d, base)
        prev = data.summary(d - timedelta(days=1), base)
        slept.append(s.sleep_hours)
        need.append(prev.sleep_need_hours)
        onset.append(_onset_minutes(s.sleep_start_utc, data.zone))
        if s.strain.score is not None:
            with_strain += 1
        fits.append(strain_fit(s.strain.score, s.strain_target))
    with_sleep = sum(1 for v in slept if v is not None)
    enough = regular = None
    if with_sleep >= MIN_DAYS:
        enough, regular = sleep_enough_score(slept, need), sleep_regular_score(onset)
    fit = volume = None
    if with_strain >= MIN_DAYS:
        fit = strain_fit_score(fits)
        volume = volume_score(equivalent_minutes(_zone_seconds(store, account_id, days)))
    out = health_score(enough, regular, fit, volume)
    out.update(days_with_sleep=with_sleep, days_with_strain=with_strain)
    return out


def week_health(
    store: Store, account_id: int, days: Sequence[date], *, base_sleep_hours: float = 7.5
) -> dict[str, Any]:
    """给定日子的健康习惯分：{total, sleep, exercise, parts, days_with_sleep, days_with_strain}。

    某天 d：睡眠 = d 的 daily_sleep；需求 = 以 d−1 为"今天"算的睡眠需求；入睡按账号时区；
    负荷与建议区间 = daily_summary(d)。运动量按 activity.day 汇总心率区间。
    有睡眠的日子 < 4 → 睡眠两项 None；有负荷的日子 < 4 → 锻炼两项 None。
    """
    return _week(store, account_id, None, list(days), base_sleep_hours)


def health_trend(
    store: Store,
    account_id: int,
    start: date,
    end: date,
    today: date,
    *,
    base_sleep_hours: float = 7.5,
) -> dict[str, Any]:
    """按自然周（周一开始）：start 所在周 … end 所在周，每周用周一到周日中 < today 的日子。"""
    first = start - timedelta(days=start.weekday())
    data = _Data(store, account_id, first - timedelta(days=1), max(end, today))
    points = []
    week = first
    while week <= end:
        days = [d for d in (week + timedelta(days=i) for i in range(7)) if d < today]
        score = _week(store, account_id, data, days, base_sleep_hours)
        points.append({
            "week_start": week.isoformat(),
            **{k: score[k] for k in ("total", "sleep", "exercise", "parts")},
        })  # fmt: skip
        week += timedelta(days=7)
    return {"points": points}


def load_ratio_for(store: Store, account_id: int, today: date) -> float | None:
    """today 之前 7 天平均负荷 ÷ today 之前 28 天平均负荷（见 metrics.health.load_ratio）。"""
    data = _Data(store, account_id, today - timedelta(days=LOAD_DAYS_LONG), today)
    strains = [data.strain(today - timedelta(days=k)).score for k in range(1, LOAD_DAYS_LONG + 1)]
    return load_ratio(strains[:LOAD_DAYS_SHORT], strains)
