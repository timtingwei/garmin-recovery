"""热量和体重的组装（读 Store + NutritionStore，调用 metrics.energy 纯函数）。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from garmin_recovery.metrics.energy import (
    calibration,
    ema,
    eta_days,
    projected_burn,
    suggested_intake,
    target_deficit,
    walk_equivalent,
)
from garmin_recovery.nutrition.store import MEALS, NutritionStore
from garmin_recovery.storage.db import Store

BURN_DAYS = 14
CAL_DAYS = 28
ETA_DAYS = 30  # 预计天数用"今天之前 30 天"的平均缺口
HISTORY_DAYS = 30


@dataclass(frozen=True)
class EnergyDay:
    day: date
    intake_kcal: float
    burn_kcal: int | None
    suggested_kcal: int | None
    remaining_kcal: float | None
    deficit_kcal: float | None
    ratio: float | None
    status: str  # under（≤ 100%）/ over（> 100%）
    floor_applied: bool
    complete: bool
    meals: dict[str, dict[str, float]]
    calibration_k: float
    calibration_reason: str | None
    # deficit-health PR A：每日缺口（正数 = 有缺口）
    target_deficit: float
    deficit_today: float | None
    projected_burn: float | None
    remaining_deficit: float | None
    extra_exercise_kcal: float | None
    eat_back_kcal: float | None
    steps_equiv: int | None
    walk_minutes: int | None


@dataclass(frozen=True)
class WeightPoint:
    day: date
    weight_kg: float | None
    trend_kg: float | None


def _tz(store: Store, account_id: int) -> ZoneInfo:
    acc = store.get_account_by_id(account_id)
    if acc is None:
        raise ValueError(f"account {account_id} does not exist")
    return ZoneInfo(acc.timezone)


def _parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(UTC)


def daily_weights(store: Store, account_id: int) -> dict[date, float]:
    """每天（账号本地日期）本地时间最早的一次称重；同一时刻 Garmin 和手动都有时以手动为准。"""
    zone = _tz(store, account_id)
    best: dict[date, tuple[datetime, int, float]] = {}  # (时间, 优先级 0=手动 1=Garmin, 体重)
    entries = [(r["ts_utc"], 1, r["weight_kg"]) for r in store.query(account_id, "weigh_in")]
    entries += [
        (r["ts_utc"], 0, r["weight_kg"]) for r in NutritionStore(store).manual_weights(account_id)
    ]
    for ts, prio, kg in entries:
        if kg is None:
            continue
        t = _parse(ts)
        d = t.astimezone(zone).date()
        cand = (t, prio, kg)
        if d not in best or cand[:2] < best[d][:2]:
            best[d] = cand
    return {d: v[2] for d, v in best.items()}


def weight_series(store: Store, account_id: int, start: date, end: date) -> list[WeightPoint]:
    """[start, end] 每天：当天称重（或 None）和趋势值（EMA，包含区间开始之前的称重）。"""
    weights = daily_weights(store, account_id)
    first = min([*weights.keys(), start])
    days = [first + timedelta(days=i) for i in range((end - first).days + 1)]
    trend = dict(zip(days, ema([weights.get(d) for d in days]), strict=True))
    out = []
    d = start
    while d <= end:
        out.append(WeightPoint(d, weights.get(d), trend.get(d)))
        d += timedelta(days=1)
    return out


def _eta_date(today: date, days: int | None) -> str | None:
    """预计日期；平均缺口极小导致天数超出日期范围时为 None（Codex PR 29），天数照常返回。"""
    if days is None:
        return None
    try:
        return (today + timedelta(days=days)).isoformat()
    except OverflowError:
        return None


class _Energy:
    """一次加载，供 energy_day 和 kcal 趋势逐日计算。"""

    def __init__(self, store: Store, account_id: int, start: date, end: date) -> None:
        self.store, self.account_id = store, account_id
        self.ns = NutritionStore(store)
        lo = start - timedelta(days=CAL_DAYS + 1)
        stats = store.query(account_id, "daily_stats", start=lo, end=end)
        self.burn = {date.fromisoformat(r["day"]): r["total_kcal"] for r in stats}
        self.steps = {
            date.fromisoformat(r["day"]): (r["steps"], r["active_kcal"])
            for r in stats
            if r["steps"] is not None and r["active_kcal"] is not None
        }
        self.exercise: dict[date, float] = {}
        for r in store.query(account_id, "activity", start=lo, end=end):
            d = date.fromisoformat(r["day"])
            self.exercise[d] = self.exercise.get(d, 0.0) + float(r["kcal"] or 0)
        self._k: dict[date, tuple[float, str | None]] = {}
        self.logs: dict[date, list[dict[str, Any]]] = {}
        for r in self.ns.logs_between(account_id, lo, end):
            self.logs.setdefault(date.fromisoformat(r["day"]), []).append(r)
        self.flagged = {date.fromisoformat(d) for d in self.ns.incomplete_days(account_id)}
        prof = store.query(account_id, "profile")
        self.sex = prof[0]["sex"] if prof else None
        self.goal = self.ns.get_goal(account_id)
        self.weights = weight_series(store, account_id, lo, end)
        self.trend = {p.day: p.trend_kg for p in self.weights}

    def intake(self, d: date) -> float | None:
        logs = self.logs.get(d)
        return None if not logs else float(sum(x["kcal"] for x in logs))

    def complete(self, d: date) -> bool:
        return bool(self.logs.get(d)) and d not in self.flagged

    def _past(self, day: date, n: int) -> list[date]:
        return [day - timedelta(days=k) for k in range(n, 0, -1)]

    def _burn_days(self, day: date) -> list[date]:
        """过去 14 天（不含当天）里有消耗数据的日子。"""
        return [
            d
            for d in self._past(day, BURN_DAYS)
            if self.burn.get(d) is not None and self.burn[d] > 0
        ]

    def calibration_for(self, day: date) -> tuple[float, str | None]:
        if day not in self._k:
            win = self._past(day, CAL_DAYS)
            comp = [self.complete(d) for d in win]
            self._k[day] = calibration(
                [self.intake(d) if c else None for d, c in zip(win, comp, strict=True)],
                [self.burn.get(d) if c else None for d, c in zip(win, comp, strict=True)],
                [self.trend.get(win[0] - timedelta(days=1)), *[self.trend.get(d) for d in win]],
                comp,
            )
        return self._k[day]

    def usual_exercise(self, day: date) -> float | None:
        """平时运动消耗 Ē：过去 14 天有消耗数据的日子，每天运动合计的平均。"""
        days = self._burn_days(day)
        return sum(self.exercise.get(d, 0.0) for d in days) / len(days) if days else None

    def kcal_per_step(self, day: date) -> float | None:
        """每步消耗 = 过去 14 天活动消耗合计 / 步数合计（任一为空的日子跳过）。"""
        pairs = [self.steps[d] for d in self._past(day, BURN_DAYS) if d in self.steps]
        total_steps = sum(p[0] for p in pairs)
        return sum(p[1] for p in pairs) / total_steps if total_steps > 0 else None

    def extra_exercise(self, day: date) -> float | None:
        usual = self.usual_exercise(day)
        return None if usual is None else max(0.0, self.exercise.get(day, 0.0) - usual)

    def suggestion(self, day: date) -> tuple[int | None, bool, float, str | None]:
        burns = [float(self.burn[d]) for d in self._burn_days(day)]
        k, reason = self.calibration_for(day)
        if not burns:
            return None, False, k, reason
        kcal, floor = suggested_intake(
            sum(burns) / len(burns), k, self.goal["weekly_rate_kg"], self.sex,
            extra_exercise_kcal=self.extra_exercise(day) or 0.0,
            eat_back_pct=int(self.goal.get("eat_back_pct", 0)),
        )  # fmt: skip
        return kcal, floor, k, reason

    def projected(self, day: date, today: date | None, k: float) -> float | None:
        """预计全天消耗：今天按估算（见 projected_burn），过去的日子 = k × 当天全天消耗。"""
        burn = self.burn.get(day)
        if day != today:
            return None if burn is None else k * burn
        days = self._burn_days(day)
        if not days:
            return None if burn is None else float(burn)
        avg_burn = sum(float(self.burn[d]) for d in days) / len(days)
        usual = self.usual_exercise(day) or 0.0
        return projected_burn(burn, avg_burn, usual, self.exercise.get(day, 0.0), k)

    def day_deficit(self, day: date) -> float | None:
        """完整的过去一天的实际缺口 = k × 全天消耗 − 摄入；不完整或没有消耗数据时 None。"""
        burn = self.burn.get(day)
        intake = self.intake(day)
        if not self.complete(day) or burn is None or intake is None:
            return None
        return float(self.calibration_for(day)[0] * burn - intake)

    def eta(self, today: date) -> dict[str, Any]:
        """以 today 为"今天"的预计达成天数（平均缺口不含今天）。"""
        target = self.goal.get("target_kg")
        trend = self.trend.get(today)
        defs = [v for d in self._past(today, ETA_DAYS) if (v := self.day_deficit(d)) is not None]
        avg = sum(defs) / len(defs) if defs else None
        days, reason = eta_days(trend, target, avg, len(defs))
        return {
            "target_kg": target,
            "trend_kg": trend,
            "remaining_kg": None if trend is None or target is None else trend - target,
            "avg_deficit": avg,
            "complete_days": len(defs),
            "days": days,
            "eta": _eta_date(today, days),
            "reason": reason,
        }

    def day(self, d: date, today: date | None = None) -> EnergyDay:
        intake = self.intake(d) or 0.0
        complete = self.complete(d)
        burn = self.burn.get(d)
        suggested, floor, k, reason = self.suggestion(d)
        target = target_deficit(self.goal["weekly_rate_kg"])
        extra = self.extra_exercise(d)
        pct = int(self.goal.get("eat_back_pct", 0))
        proj = self.projected(d, today, k)
        deficit = None if proj is None else proj - intake
        remaining = None if deficit is None else max(0.0, target - deficit)
        walk = None if remaining is None else walk_equivalent(remaining, self.kcal_per_step(d))
        meals = {m: {"kcal": 0.0, "count": 0} for m in MEALS}
        for x in self.logs.get(d, []):
            meals[x["meal"]]["kcal"] += x["kcal"]
            meals[x["meal"]]["count"] += 1
        return EnergyDay(
            day=d,
            intake_kcal=intake,
            burn_kcal=burn,
            suggested_kcal=suggested,
            remaining_kcal=None if suggested is None else suggested - intake,
            deficit_kcal=intake - burn if complete and burn is not None else None,
            ratio=None if not suggested else intake / suggested,
            status="over" if suggested is not None and intake > suggested else "under",
            floor_applied=floor,
            complete=complete,
            meals=meals,
            calibration_k=k,
            calibration_reason=reason,
            target_deficit=target,
            deficit_today=deficit,
            projected_burn=proj,
            remaining_deficit=remaining,
            extra_exercise_kcal=extra,
            eat_back_kcal=None if extra is None else pct / 100 * extra,
            steps_equiv=None if walk is None else walk[0],
            walk_minutes=None if walk is None else walk[1],
        )


def energy_day(store: Store, account_id: int, day: date, *, today: date | None = None) -> EnergyDay:
    """某天的摄入、消耗、缺口、建议摄入、是否完整、各餐合计，以及每日缺口目标相关字段。

    day == today 时按"今天"估算全天消耗；today 为 None 时当作过去的日子。"""
    return _Energy(store, account_id, day, day).day(day, today)


def weight_progress(store: Store, account_id: int, today: date) -> dict[str, Any]:
    """减重进度：预计达成天数（见 metrics.energy.eta_days）、比昨天、最近 30 天走势。

    平均缺口 = 今天之前 30 天里记录完整且有消耗数据的日子的 (k × 全天消耗 − 摄入) 的平均，
    k 用当天的校准系数。"""
    first = today - timedelta(days=HISTORY_DAYS - 1)
    data = _Energy(store, account_id, first - timedelta(days=ETA_DAYS), today)
    history = []
    d = first
    while d <= today:
        history.append({"day": d.isoformat(), "days": data.eta(d)["days"]})
        d += timedelta(days=1)
    out = data.eta(today)
    yesterday = history[-2]["days"] if len(history) >= 2 else None
    out["delta_vs_yesterday"] = (
        None if yesterday is None or out["days"] is None else yesterday - out["days"]
    )
    out["history"] = history
    return out


def eta_trend(store: Store, account_id: int, start: date, end: date) -> dict[str, Any]:
    """[start, end] 每天的预计达成天数。"""
    data = _Energy(store, account_id, start - timedelta(days=ETA_DAYS), end)
    points = []
    d = start
    while d <= end:
        points.append({"day": d.isoformat(), "value": data.eta(d)["days"]})
        d += timedelta(days=1)
    return {"points": points}


def _avg(xs: list[float]) -> float | None:
    return round(sum(xs) / len(xs), 2) if xs else None


def kcal_trend(
    store: Store, account_id: int, start: date, end: date, today: date
) -> dict[str, Any]:
    """kcal 趋势：points 和 summary（缺口决议 4、5、11：今天不计入汇总）。"""
    data = _Energy(store, account_id, start, end)
    points = []
    intakes, deficits, burns, missing = [], [], [], 0
    d = start
    while d <= end:
        burn = data.burn.get(d)
        complete = data.complete(d) and d != today
        intake = data.intake(d)
        value = intake - burn if complete and burn is not None and intake is not None else None
        points.append(
            {"day": d.isoformat(), "value": value, "intake": intake, "burn": burn,
             "complete": complete}
        )  # fmt: skip
        if burn is not None:
            burns.append(float(burn))
        if d != today:
            if complete and intake is not None and burn is not None:
                intakes.append(intake)
                deficits.append(intake - burn)
            else:
                missing += 1
        d += timedelta(days=1)
    summary = {
        "avg_intake": _avg(intakes),
        "avg_burn": _avg(burns),
        "avg_deficit": _avg(deficits),
        "theoretical_kg": round(sum(deficits) / 7700, 3) if deficits else None,
        "missing_days": missing,
    }
    return {"points": points, "summary": summary}


def weight_trend(store: Store, account_id: int, start: date, end: date) -> dict[str, Any]:
    pts = weight_series(store, account_id, start, end)
    days = len(pts)
    trends = [p.trend_kg for p in pts]
    first = next((t for t in trends if t is not None), None)
    last = trends[-1] if trends else None
    change = None if first is None or last is None else round(last - first, 3)
    return {
        "points": [
            {"day": p.day.isoformat(), "value": p.weight_kg, "trend": p.trend_kg} for p in pts
        ],
        "summary": {
            "current_trend": None if last is None else round(last, 3),
            "change_kg": change,
            "weekly_rate_kg": None if change is None else round(change / days * 7, 3),
        },
    }
