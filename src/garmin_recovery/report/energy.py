"""热量和体重的组装（读 Store + NutritionStore，调用 metrics.energy 纯函数）。"""

from __future__ import annotations

import calendar as _calendar
import statistics
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from garmin_recovery.metrics.energy import (
    adjusted_burn,
    best_streak,
    bmr_mifflin,
    calibration,
    daily_budget,
    day_fraction,
    deficit_met,
    ema,
    eta_days,
    projected_burn,
    streak,
    target_deficit,
    walk_equivalent,
)
from garmin_recovery.nutrition.store import MEALS, NutritionStore
from garmin_recovery.storage.db import Store

BURN_DAYS = 14
CAL_DAYS = 28
ETA_DAYS = 30  # 预计天数用"今天之前 30 天"的平均缺口
HISTORY_DAYS = 30
BEST_DAYS = 365  # 历史最长连续只看今天之前 365 天
NEAR_RATIO = 0.7  # 月历"接近达标"：预计缺口 ≥ 0.7 × D
EPS = 1e-9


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
    # deficit-streak：当天使用的基础代谢与来源、连续达成（以 day 为"今天"）
    bmr_kcal: int | None = None
    bmr_source: str = "garmin"
    streak: dict[str, Any] | None = None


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
    """一次加载，供 energy_day、ETA、kcal 趋势和月历逐日计算。

    全天消耗一律用修正后消耗 S'（docs/specs/deficit-streak.md 0.3）：
        b_ref = 当天之前 14 天里步数不为空的日子的 Garmin bmr 中位数（没有时用当天的值）
        f     = min(1, 当天 Garmin bmr ÷ b_ref)
        S'    = active_kcal + bmr × f，bmr = 公式基础代谢 F（资料和趋势体重齐全时），否则 b_ref
    """

    def __init__(self, store: Store, account_id: int, start: date, end: date) -> None:
        self.store, self.account_id = store, account_id
        self.ns = NutritionStore(store)
        # S' 需要往前 14 天求 b_ref；校准需要往前 28 天的 S'
        lo = start - timedelta(days=CAL_DAYS + BURN_DAYS + 1)
        self.stats = {
            date.fromisoformat(r["day"]): r
            for r in store.query(account_id, "daily_stats", start=lo, end=end)
        }
        self.steps = {
            d: (r["steps"], r["active_kcal"])
            for d, r in self.stats.items()
            if r["steps"] is not None and r["active_kcal"] is not None
        }
        self.exercise: dict[date, float] = {}
        for r in store.query(account_id, "activity", start=lo, end=end):
            d = date.fromisoformat(r["day"])
            self.exercise[d] = self.exercise.get(d, 0.0) + float(r["kcal"] or 0)
        self._k: dict[date, tuple[float, str | None]] = {}
        self._sp: dict[tuple[date, bool], float | None] = {}
        self._bref: dict[date, float | None] = {}
        self.logs: dict[date, list[dict[str, Any]]] = {}
        for r in self.ns.logs_between(account_id, lo, end):
            self.logs.setdefault(date.fromisoformat(r["day"]), []).append(r)
        self.flagged = {date.fromisoformat(d) for d in self.ns.incomplete_days(account_id)}
        prof = store.query(account_id, "profile")
        p = prof[0] if prof else {}
        self.sex = p.get("sex")
        self.birth_year = p.get("birth_year")
        self.height_cm = p.get("height_cm")
        self.goal = self.ns.get_goal(account_id)
        self.weights = weight_series(store, account_id, lo, end)
        self.trend = {wp.day: wp.trend_kg for wp in self.weights}

    @property
    def rate(self) -> float:
        return float(self.goal["weekly_rate_kg"])

    @property
    def pct(self) -> int:
        return int(self.goal.get("eat_back_pct", 0))

    def intake(self, d: date) -> float | None:
        logs = self.logs.get(d)
        return None if not logs else float(sum(x["kcal"] for x in logs))

    def complete(self, d: date) -> bool:
        return bool(self.logs.get(d)) and d not in self.flagged

    def _past(self, day: date, n: int) -> list[date]:
        return [day - timedelta(days=k) for k in range(n, 0, -1)]

    # ------------------------------------------------------------ 消耗口径（0.2、0.3）
    def b_ref(self, day: date) -> float | None:
        if day not in self._bref:
            vals = [
                float(r["bmr_kcal"])
                for d in self._past(day, BURN_DAYS)
                if (r := self.stats.get(d)) is not None
                and r["steps"] is not None
                and r["bmr_kcal"] is not None
            ]
            own = self.stats.get(day, {}).get("bmr_kcal")
            self._bref[day] = (
                statistics.median(vals) if vals else None if own is None else float(own)
            )
        return self._bref[day]

    def bmr(self, day: date) -> tuple[float | None, str]:
        """当天使用的基础代谢和来源：公式 F（体重用当天趋势值，年龄 = 当年 − 出生年份），
        缺资料或体重时退回 Garmin 参考值 b_ref（澄清 1）。"""
        age = None if self.birth_year is None else day.year - int(self.birth_year)
        f = bmr_mifflin(self.trend.get(day), self.height_cm, age, self.sex)
        return (f, "formula") if f is not None else (self.b_ref(day), "garmin")

    def s_prime(self, day: date, is_today: bool) -> float | None:
        key = (day, is_today)
        if key not in self._sp:
            r = self.stats.get(day)
            if r is None:
                self._sp[key] = None
            else:
                frac = day_fraction(r["bmr_kcal"], self.b_ref(day))
                self._sp[key] = adjusted_burn(
                    r["active_kcal"], r["steps"], self.bmr(day)[0], frac, is_today=is_today
                )
        return self._sp[key]

    def _burn_days(self, day: date) -> list[date]:
        """过去 14 天（不含当天）里有消耗数据（S' 不为 None）的日子。"""
        return [d for d in self._past(day, BURN_DAYS) if self.s_prime(d, False) is not None]

    def avg_burn(self, day: date) -> float | None:
        """B = 过去 14 天有消耗数据的日子的 S' 平均。"""
        vals = [self.s_prime(d, False) or 0.0 for d in self._burn_days(day)]
        return sum(vals) / len(vals) if vals else None

    def calibration_for(self, day: date) -> tuple[float, str | None]:
        if day not in self._k:
            win = self._past(day, CAL_DAYS)
            # 没有修正消耗（S' 为 None）的日子整天不进入校准区间（澄清 7）
            comp = [self.complete(d) and self.s_prime(d, False) is not None for d in win]
            self._k[day] = calibration(
                [self.intake(d) if c else None for d, c in zip(win, comp, strict=True)],
                [self.s_prime(d, False) if c else None for d, c in zip(win, comp, strict=True)],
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
        """E − Ē（可为负；Ē 为 None 时 None）。"""
        usual = self.usual_exercise(day)
        return None if usual is None else self.exercise.get(day, 0.0) - usual

    def projected(self, day: date, today: date | None, k: float) -> float | None:
        """预计全天消耗 P（见 metrics.energy.projected_burn）；day == today 时按今天估算。"""
        is_today = day == today
        return projected_burn(
            self.s_prime(day, is_today),
            self.avg_burn(day),
            self.usual_exercise(day),
            self.exercise.get(day, 0.0),
            k,
            self.pct,
            is_today=is_today,
        )

    def past_projected(self, day: date) -> float | None:
        return self.projected(day, None, self.calibration_for(day)[0])

    # ------------------------------------------------------------ 达标与连续（1.4、3.2）
    def met(self, day: date) -> bool | None:
        """过去某天是否达标：记录不完整 → False；记录完整但 P 为 None → None（跳过）。"""
        if not self.complete(day):
            return False
        proj = self.past_projected(day)
        if proj is None:
            return None
        return deficit_met(proj, self.intake(day), True, self.rate)

    def streak_info(self, today: date) -> dict[str, Any]:
        """以 today 为"今天"（3.2）：current 从昨天往前数（从第一条饮食记录起）；
        best = 今天之前 365 天里的最长连续。"""
        first = min((d for d in self.logs if d < today), default=None)
        if first is None:
            return {"current": 0, "yesterday_met": False, "best": 0}
        days = [first + timedelta(days=i) for i in range((today - first).days)]
        met = [self.met(d) for d in days]
        best_from = today - timedelta(days=BEST_DAYS)
        return {
            "current": streak(met),
            "yesterday_met": met[-1] is True and days[-1] == today - timedelta(days=1),
            "best": best_streak([m for d, m in zip(days, met, strict=True) if d >= best_from]),
        }

    # ------------------------------------------------------------ ETA
    def day_deficit(self, day: date) -> float | None:
        """完整的过去一天的实际缺口 = k × S' − 摄入；不完整或没有消耗数据时 None。"""
        burn = self.s_prime(day, False)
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

    # ------------------------------------------------------------ 某一天（1.2、1.3、2.1）
    def day(self, d: date, today: date | None = None) -> EnergyDay:
        intake = self.intake(d) or 0.0
        complete = self.complete(d)
        is_today = d == today
        sp = self.s_prime(d, is_today)
        burn = None if sp is None else round(sp)
        k, reason = self.calibration_for(d)
        proj = self.projected(d, today, k)
        suggested, floor = daily_budget(proj, self.rate, self.sex)
        target = target_deficit(self.rate)
        extra = self.extra_exercise(d)
        remaining = None if suggested is None else suggested - intake
        deficit = None if proj is None else proj - intake
        steps, minutes = (
            walk_equivalent(-remaining, self.kcal_per_step(d)) if remaining is not None else (0, 0)
        )
        bmr, source = self.bmr(d)
        meals = {m: {"kcal": 0.0, "count": 0} for m in MEALS}
        for x in self.logs.get(d, []):
            meals[x["meal"]]["kcal"] += x["kcal"]
            meals[x["meal"]]["count"] += 1
        return EnergyDay(
            day=d,
            intake_kcal=intake,
            burn_kcal=burn,
            suggested_kcal=suggested,
            remaining_kcal=remaining,
            deficit_kcal=intake - sp if complete and sp is not None else None,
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
            remaining_deficit=None if deficit is None else max(0.0, target - deficit),
            extra_exercise_kcal=extra,
            eat_back_kcal=None if extra is None else self.pct / 100 * extra,
            steps_equiv=steps,
            walk_minutes=minutes,
            bmr_kcal=None if bmr is None else round(bmr),
            bmr_source=source,
            streak=self.streak_info(d),
        )

    # ------------------------------------------------------------ 月历（2.2）
    def calendar_day(self, d: date, today: date) -> dict[str, Any]:
        out: dict[str, Any] = {"day": d.isoformat(), "intake": None, "projected_burn": None,
                               "deficit": None}  # fmt: skip
        if d >= today:
            out["status"] = "today" if d == today else "future"
            return out
        proj = self.past_projected(d)
        intake = self.intake(d)
        out["intake"], out["projected_burn"] = intake, proj
        if not self.complete(d):
            out["status"] = "incomplete"
        elif proj is None or intake is None:
            out["status"] = "no_data"
        else:
            deficit = proj - intake
            target = target_deficit(self.rate)
            out["deficit"] = deficit
            out["status"] = (
                "met"
                if deficit_met(proj, intake, True, self.rate)
                else "near"
                if deficit >= NEAR_RATIO * target - EPS
                else "missed"
            )
        return out


def _first_log_day(store: Store, account_id: int, before: date) -> date | None:
    rows = NutritionStore(store).logs_between(account_id, date(1, 1, 1), before)
    return min((date.fromisoformat(r["day"]) for r in rows), default=None)


def energy_day(store: Store, account_id: int, day: date, *, today: date | None = None) -> EnergyDay:
    """某天的摄入、消耗、缺口、建议摄入、是否完整、各餐合计，以及每日缺口目标相关字段。

    day == today 时按"今天"估算全天消耗；today 为 None 时当作过去的日子。
    streak 以 day 为"今天"（从第一条饮食记录算起）。"""
    first = _first_log_day(store, account_id, day)
    start = day if first is None else min(first, day)
    return _Energy(store, account_id, start, day).day(day, today)


def deficit_calendar(store: Store, account_id: int, month: date, today: date) -> dict[str, Any]:
    """缺口月历（docs/specs/deficit-streak.md 2.2）：month 为该月任意一天，today 为账号时区今天。

    status：met（达标）/ near（完整，预计缺口 ≥ 0.7 × D 但 < D）/ missed（完整，< 0.7 × D）/
    incomplete（没有记录或标了没记全）/ no_data（完整但 P 为 None）/ today / future。
    summary：met_days、complete_days = met + near + missed、best_streak（本月内，no_data 跳过）、
    total_deficit_kcal = 完整日子的预计缺口之和。
    """
    first = month.replace(day=1)
    n = _calendar.monthrange(first.year, first.month)[1]
    last = first + timedelta(days=n - 1)
    data = _Energy(store, account_id, first, min(last, today))
    days = [data.calendar_day(first + timedelta(days=i), today) for i in range(n)]
    complete = [d for d in days if d["status"] in ("met", "near", "missed")]
    seq: list[bool | None] = [
        None if d["status"] == "no_data" else d["status"] == "met"
        for d in days
        if d["status"] not in ("today", "future")
    ]
    return {
        "month": first.strftime("%Y-%m"),
        "target_deficit": target_deficit(data.rate),
        "days": days,
        "summary": {
            "met_days": sum(d["status"] == "met" for d in days),
            "complete_days": len(complete),
            "best_streak": best_streak(seq),
            "total_deficit_kcal": float(sum(d["deficit"] for d in complete)),
        },
    }


def weight_progress(store: Store, account_id: int, today: date) -> dict[str, Any]:
    """减重进度：预计达成天数（见 metrics.energy.eta_days）、比昨天、最近 30 天走势。

    平均缺口 = 今天之前 30 天里记录完整且有消耗数据的日子的 (k × S' − 摄入) 的平均，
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
        sp = data.s_prime(d, d == today)
        burn = None if sp is None else round(sp)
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
