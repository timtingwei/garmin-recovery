"""组装某一天的全部指标（读 Store，调用 metrics 纯函数）。口径见 docs/specs/metrics.md。"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from garmin_recovery.metrics.baseline import baseline
from garmin_recovery.metrics.recovery import RHR_SD_FLOOR, Recovery, recovery, strain_target
from garmin_recovery.metrics.sleep import sleep_need_hours, sleep_performance
from garmin_recovery.metrics.strain import Strain, max_hr, strain
from garmin_recovery.storage.db import Store

BASELINE_DAYS = 30
MAX_HR_DAYS = 365
NIGHTS = 3
UTC_FMT = "%Y-%m-%dT%H:%M:%SZ"
SERIES_METRICS = ("recovery", "hrv", "rhr", "sleep_hours", "sleep_score", "strain")


@dataclass(frozen=True)
class ActivitySummary:
    id: str
    type: str | None
    start_utc: str
    duration_s: float | None
    avg_hr: int | None
    max_hr: int | None
    kcal: int | None
    strain: float | None  # 该运动的负荷贡献


@dataclass(frozen=True)
class DailySummary:
    day: date
    recovery: Recovery
    strain: Strain
    strain_target: tuple[float, float] | None
    sleep_score: int | None
    sleep_hours: float | None
    sleep_need_hours: float  # 今晚需要的睡眠
    sleep_stages: dict[str, int | None]
    sleep_start_utc: str | None
    sleep_end_utc: str | None
    activities: list[ActivitySummary]
    burn_kcal: int | None


def _parse_utc(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


class _Data:
    """一次性加载 [start − 365 天, end] 的数据，供逐日计算复用。"""

    def __init__(self, store: Store, account_id: int, start: date, end: date) -> None:
        acc = store.get_account_by_id(account_id)
        if acc is None:
            raise ValueError(f"account {account_id} does not exist")
        self.store, self.account_id = store, account_id
        self.zone = ZoneInfo(acc.timezone)
        lo = start - timedelta(days=max(BASELINE_DAYS, NIGHTS) + 1)

        def by_day(table: str) -> dict[date, dict[str, Any]]:
            rows = store.query(account_id, table, start=lo, end=end)
            return {date.fromisoformat(r["day"]): r for r in rows}

        self.hrv = by_day("daily_hrv")
        self.stats = by_day("daily_stats")
        self.sleep = by_day("daily_sleep")
        self.acts = store.query(
            account_id, "activity", start=start - timedelta(days=MAX_HR_DAYS), end=end
        )
        prof = store.query(account_id, "profile")
        self.profile = prof[0] if prof else {}
        s0, _ = self._utc_bounds(start - timedelta(days=1))
        _, e1 = self._utc_bounds(end)
        self.hr: dict[date, list[tuple[datetime, int]]] = {}
        for ts, bpm in store.query_hr(account_id, s0, e1):
            dt = _parse_utc(ts)
            self.hr.setdefault(dt.astimezone(self.zone).date(), []).append((dt, bpm))
        self._strain_cache: dict[date, Strain] = {}

    def _utc_bounds(self, day: date) -> tuple[str, str]:
        """账号时区的 day 0:00–24:00，换算成 UTC 字符串。"""
        start = datetime.combine(day, time(0), tzinfo=self.zone).astimezone(UTC)
        end = datetime.combine(day + timedelta(days=1), time(0), tzinfo=self.zone).astimezone(UTC)
        return start.strftime(UTC_FMT), end.strftime(UTC_FMT)

    def value(self, table: dict[date, dict[str, Any]], day: date, col: str) -> Any:
        row = table.get(day)
        return None if row is None else row.get(col)

    def history(self, table: dict[date, dict[str, Any]], day: date, col: str) -> list[Any]:
        return [
            self.value(table, day - timedelta(days=k), col) for k in range(1, BASELINE_DAYS + 1)
        ]

    def sleep_hours(self, day: date) -> float | None:
        total = self.value(self.sleep, day, "total_s")
        return None if total is None else total / 3600

    def activities_on(self, day: date) -> list[dict[str, Any]]:
        return sorted(
            (a for a in self.acts if a["day"] == day.isoformat()), key=lambda a: a["start_utc"]
        )

    def activities_overlapping(self, day: date) -> list[tuple[str, datetime, float]]:
        """与账号时区的 day 0:00–24:00 有时间重叠的运动（含跨午夜、跨多天的运动），用于负荷拆分。"""
        lo, hi = (_parse_utc(x) for x in self._utc_bounds(day))
        out = []
        for a in self.acts:
            start, dur = _parse_utc(a["start_utc"]), float(a["duration_s"] or 0)
            if start < hi and start + timedelta(seconds=dur) > lo:
                out.append((a["id"], start, dur))
        return sorted(out, key=lambda x: x[1])

    def strain(self, day: date) -> Strain:
        if day in self._strain_cache:
            return self._strain_cache[day]
        rest = self.value(self.stats, day, "resting_hr")
        if rest is None:
            bl = baseline(self.history(self.stats, day, "resting_hr"), sd_floor=RHR_SD_FLOOR)
            rest = None if bl is None else bl.mean
        lo = (day - timedelta(days=MAX_HR_DAYS - 1)).isoformat()
        maxes = [a["max_hr"] for a in self.acts if lo <= a["day"] <= day.isoformat()]
        mx = max_hr(self.profile.get("max_hr"), maxes, self.profile.get("birth_year"), day)
        acts = self.activities_overlapping(day)
        result = strain(
            self.hr.get(day, []),
            None if rest is None else float(rest),
            mx,
            self.profile.get("sex"),
            acts,
        )
        self._strain_cache[day] = result
        return result

    def nights(self, day: date) -> list[float | None]:
        """以 day 为最后一晚（醒来那天）的最近 3 晚睡眠小时数。"""
        return [self.sleep_hours(day - timedelta(days=k)) for k in range(NIGHTS)]

    def summary(self, day: date, base_sleep_hours: float) -> DailySummary:
        yday = day - timedelta(days=1)
        last_need = sleep_need_hours(base_sleep_hours, self.strain(yday).score, self.nights(yday))
        perf = sleep_performance(self.sleep_hours(day), last_need)
        rhr = self.value(self.stats, day, "resting_hr")
        rec = recovery(
            hrv=self.value(self.hrv, day, "last_night_avg"),
            rhr=None if rhr is None else float(rhr),
            sleep_performance=perf,
            resp=self.value(self.sleep, day, "avg_resp"),
            hrv_history=self.history(self.hrv, day, "last_night_avg"),
            rhr_history=[
                None if v is None else float(v) for v in self.history(self.stats, day, "resting_hr")
            ],
            resp_history=self.history(self.sleep, day, "avg_resp"),
        )
        hrv_history = self.history(self.hrv, day, "last_night_avg")
        rec = replace(rec, hrv_nights=sum(1 for v in hrv_history if v is not None and v > 0))
        st = self.strain(day)
        sl = self.sleep.get(day) or {}
        activities = [
            ActivitySummary(
                id=a["id"], type=a["type"], start_utc=a["start_utc"], duration_s=a["duration_s"],
                avg_hr=a["avg_hr"], max_hr=a["max_hr"], kcal=a["kcal"],
                strain=st.activity_scores.get(a["id"]),
            )
            for a in self.activities_on(day)
        ]  # fmt: skip
        return DailySummary(
            day=day,
            recovery=rec,
            strain=st,
            strain_target=strain_target(rec.score),
            sleep_score=sl.get("score"),
            sleep_hours=self.sleep_hours(day),
            sleep_need_hours=sleep_need_hours(base_sleep_hours, st.score, self.nights(day)),
            sleep_stages={k: sl.get(f"{k}_s") for k in ("deep", "light", "rem", "awake")},
            sleep_start_utc=sl.get("start_utc"),
            sleep_end_utc=sl.get("end_utc"),
            activities=activities,
            burn_kcal=self.value(self.stats, day, "total_kcal"),
        )


def daily_summary(
    store: Store, account_id: int, day: date, *, base_sleep_hours: float = 7.5
) -> DailySummary:
    """某一天（账号时区）的全部指标。只读取该账号的数据；账号不存在时抛 ValueError。"""
    return _Data(store, account_id, day, day).summary(day, base_sleep_hours)


def series(
    store: Store,
    account_id: int,
    metric: str,
    start: date,
    end: date,
    *,
    base_sleep_hours: float = 7.5,
) -> list[tuple[date, float | None]]:
    """[start, end] 每天一项 (日期, 数值)；没有数据的天为 None。metric 不合法时抛 ValueError。"""
    if metric not in SERIES_METRICS:
        raise ValueError(f"unknown metric {metric!r}")
    data = _Data(store, account_id, start, end)
    out: list[tuple[date, float | None]] = []
    day = start
    while day <= end:
        v: Any
        if metric == "hrv":
            v = data.value(data.hrv, day, "last_night_avg")
        elif metric == "rhr":
            v = data.value(data.stats, day, "resting_hr")
        elif metric == "sleep_hours":
            v = data.sleep_hours(day)
        elif metric == "sleep_score":
            v = data.value(data.sleep, day, "score")
        elif metric == "strain":
            v = data.strain(day).score
        else:
            v = data.summary(day, base_sleep_hours).recovery.score
        out.append((day, v))
        day += timedelta(days=1)
    return out
