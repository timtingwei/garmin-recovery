"""趋势页数据：每天的值 + 区间汇总。汇总定义见 docs/specs/web.md「趋势页汇总的定义」。"""

from __future__ import annotations

import math
from datetime import date, timedelta
from typing import Any

from garmin_recovery.metrics.baseline import baseline
from garmin_recovery.metrics.recovery import HRV_SD_FLOOR
from garmin_recovery.report.daily import series
from garmin_recovery.storage.db import Store

METRICS = ("recovery", "hrv", "rhr", "sleep", "strain", "activity_days")
NOT_YET = ("kcal", "weight")  # nutrition-weight PR 中提供
DAYS = (7, 30, 90)
BASELINE_DAYS = 30


def _avg(vals: list[float]) -> float | None:
    return round(sum(vals) / len(vals), 2) if vals else None


def _present(points: list[tuple[date, Any]]) -> list[Any]:
    return [v for _, v in points if v is not None]


def _hrv_baseline_for(hrv: dict[date, float | None], day: date) -> Any:
    hist = [hrv.get(day - timedelta(days=k)) for k in range(1, BASELINE_DAYS + 1)]
    return baseline(hist, log=True, sd_floor=HRV_SD_FLOOR)


def trend(
    store: Store, account_id: int, metric: str, days: int, today: date, base_sleep_hours: float
) -> dict[str, Any]:
    start = today - timedelta(days=days - 1)
    summary: dict[str, Any]
    points: list[dict[str, Any]]

    if metric == "activity_days":
        dur: dict[str, float] = {}
        kcal: dict[str, int] = {}
        for a in store.query(account_id, "activity", start=start, end=today):
            dur[a["day"]] = dur.get(a["day"], 0.0) + float(a["duration_s"] or 0)
            kcal[a["day"]] = kcal.get(a["day"], 0) + int(a["kcal"] or 0)
        points = []
        d = start
        while d <= today:
            k = d.isoformat()
            points.append({"day": k, "value": dur.get(k, 0.0), "kcal": kcal.get(k, 0)})
            d += timedelta(days=1)
        summary = {
            "active_days": len(dur),
            "total_duration_s": sum(dur.values()),
            "total_kcal": sum(kcal.values()),
            "avg_active_days_per_week": round(len(dur) / days * 7, 2),
        }
        return {"metric": metric, "days": days, "points": points, "summary": summary}

    name = {"sleep": "sleep_hours"}.get(metric, metric)
    pts = series(store, account_id, name, start, today, base_sleep_hours=base_sleep_hours)
    vals = _present(pts)
    if metric == "recovery":
        summary = {
            "avg": _avg(vals),
            "green_days": sum(v >= 67 for v in vals),
            "red_days": sum(v <= 33 for v in vals),
        }
    elif metric == "hrv":
        rows = store.query(
            account_id, "daily_hrv", start=start - timedelta(days=BASELINE_DAYS), end=today
        )
        hrv = {date.fromisoformat(r["day"]): r["last_night_avg"] for r in rows}
        bl = _hrv_baseline_for(hrv, today)
        below = judged = 0
        for d, v in pts:
            day_bl = _hrv_baseline_for(hrv, d)
            if v is None or day_bl is None:
                continue
            judged += 1
            below += v < math.exp(day_bl.mean - day_bl.sd)
        summary = {
            "avg": _avg(vals),
            "baseline_range": [math.exp(bl.mean - bl.sd), math.exp(bl.mean + bl.sd)]
            if bl
            else None,
            "below_baseline_days": below,
            "judged_days": judged,
        }
    elif metric == "rhr":
        summary = {
            "avg": _avg(vals),
            "min": min(vals, default=None),
            "max": max(vals, default=None),
        }
    elif metric == "sleep":
        summary = {
            "avg": _avg(vals),
            "short_days": sum(v < 7 for v in vals),
            "sleep_debt_hours": round(sum(max(0.0, base_sleep_hours - v) for v in vals), 2),
        }
    else:  # strain
        summary = {
            "avg": _avg(vals),
            "high_days": sum(v >= 14 for v in vals),
            "max": max(vals, default=None),
        }
    points = [{"day": d.isoformat(), "value": v} for d, v in pts]
    return {"metric": metric, "days": days, "points": points, "summary": summary}
