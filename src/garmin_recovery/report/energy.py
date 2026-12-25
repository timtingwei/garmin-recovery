"""热量和体重的组装（读 Store + NutritionStore，调用 metrics.energy 纯函数）。"""

from __future__ import annotations

import calendar as _calendar
import math
import statistics
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from garmin_recovery.metrics.energy import (
    KCAL_PER_KG,
    adjusted_burn,
    best_streak,
    bmr_mifflin,
    budget,
    calibration,
    day_fraction,
    deficit,
    ema,
    eta_days,
    extra_exercise,
    projected_burn_today,
    streak,
    target_deficit,
    walk_equivalent,
    weekly_rate,
)
from garmin_recovery.nutrition.store import MEALS, NutritionStore
from garmin_recovery.storage.db import Store

BURN_DAYS = 14
CAL_DAYS = 28
ETA_DAYS = 30  # 预计天数用"今天之前 30 天"的平均缺口
ETA_HALF_LIFE_DAYS = 7  # 加权平均缺口的半衰期（weight-fix 6.1）
WEIGHT_RATE_DAYS = 28  # 按称重速度的预计：最近 28 天（含今天）
BMR_GAP_DAYS = 14  # 基础代谢口径差异：今天之前 14 天
KCAL_PER_G = 7.7  # 7700 kcal/kg
HISTORY_DAYS = 30
BEST_DAYS = 365  # 历史最长连续只看今天之前 365 天
NEAR_RATIO = 0.7  # 月历"接近达标"：预计缺口 ≥ 0.7 × D
EPS = 1e-9
PENDING_DAYS = 2  # 昨天、前天的手表数据可能还没同步完 → 待确认（deficit-unify 3.2）
CAL_NEED_DAYS = 14  # 校准需要的连续记全天数（metrics.energy.calibration 的 min_days）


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
    # weight-fix 6.2：每日反馈（只对今天计算）
    fat_g_today: int | None = None
    eta_gain_days: float | None = None
    # deficit-unify：原始额度 Q₀、"今天吃完了"锁定、全天消耗拆分
    budget_raw_kcal: int | None = None
    finish: dict[str, Any] | None = None
    burn_breakdown: dict[str, Any] | None = None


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


SUSPECT_KG = 2.0  # 可疑称重：与前一天趋势相差 ≥ 2.0 kg（weight-fix 3）


def _weigh_ins(store: Store, account_id: int) -> tuple[list[dict[str, Any]], dict[date, int]]:
    """所有称重（Garmin + 手动，按时间升序）和每天（账号本地日期）被选用的那条的下标。

    每天选本地时间最早的一次；同一时刻 Garmin 和手动都有时以手动为准。"""
    zone = _tz(store, account_id)
    rows: list[dict[str, Any]] = [
        {"id": None, "source": "garmin", "prio": 1, **r}
        for r in store.query(account_id, "weigh_in")
    ]
    rows += [
        {"source": "manual", "prio": 0, **r}
        for r in NutritionStore(store).manual_weights(account_id)
    ]
    rows = [r for r in rows if r["weight_kg"] is not None]
    for r in rows:
        r["t"] = _parse(r["ts_utc"])
        r["day"] = r["t"].astimezone(zone).date()
    rows.sort(key=lambda r: (r["t"], r["prio"]))
    used: dict[date, int] = {}
    for k, r in enumerate(rows):
        used.setdefault(r["day"], k)
    return rows, used


def daily_weights(store: Store, account_id: int) -> dict[date, float]:
    """每天（账号本地日期）本地时间最早的一次称重；同一时刻 Garmin 和手动都有时以手动为准。"""
    rows, used = _weigh_ins(store, account_id)
    return {d: float(rows[k]["weight_kg"]) for d, k in used.items()}


def _trend_by_day(weights: dict[date, float], end: date) -> dict[date, float | None]:
    if not weights:
        return {}
    first = min(weights)
    days = [first + timedelta(days=i) for i in range((max(end, first) - first).days + 1)]
    return dict(zip(days, ema([weights.get(d) for d in days]), strict=True))


def weight_entries(store: Store, account_id: int, start: date, end: date) -> list[dict[str, Any]]:
    """[start, end]（账号本地日期）内的所有称重，时间倒序（docs/specs/weight-fix.md 1、3）。

    used：是否当天被选用；suspect：被选用的称重与前一天趋势相差 ≥ 2.0 kg（第一次称重不判断）。"""
    rows, used = _weigh_ins(store, account_id)
    weights = {d: float(rows[k]["weight_kg"]) for d, k in used.items()}
    trend = _trend_by_day(weights, end)
    chosen = set(used.values())
    out = []
    for k, r in enumerate(rows):
        if not start <= r["day"] <= end:
            continue
        prev = trend.get(r["day"] - timedelta(days=1))
        is_used = k in chosen
        out.append(
            {
                "id": r["id"],
                "source": r["source"],
                "ts_utc": r["ts_utc"],
                "weight_kg": r["weight_kg"],
                "body_fat_pct": r.get("body_fat_pct"),
                "used": is_used,
                "trend_diff_kg": (
                    None if not is_used or prev is None else round(r["weight_kg"] - prev, 2)
                ),
                "suspect": is_used
                and prev is not None
                and abs(r["weight_kg"] - prev) >= SUSPECT_KG - 1e-9,
            }
        )
    out.sort(key=lambda x: (_parse(x["ts_utc"]), x["source"] == "manual"), reverse=True)
    return out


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
        fins = self.ns.finishes_between(account_id, lo, end)
        self.finishes = {date.fromisoformat(d): f for d, f in fins.items()}
        prof = store.query(account_id, "profile")
        p = prof[0] if prof else {}
        self.sex = p.get("sex")
        self.birth_year = p.get("birth_year")
        self.height_cm = p.get("height_cm")
        self.goal = self.ns.get_goal(account_id)
        self.daily_weights = daily_weights(store, account_id)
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

    def fraction(self, day: date) -> float | None:
        r = self.stats.get(day)
        return None if r is None else day_fraction(r["bmr_kcal"], self.b_ref(day))

    def k(self, day: date) -> float:
        return self.calibration_for(day)[0]

    def avg_nonex_active(self, day: date) -> float | None:
        """平时非运动活动消耗 Ā：过去 14 天有消耗数据的日子 max(0, S' − M − E) 的平均。"""
        vals = []
        for d in self._burn_days(day):
            sp, m = self.s_prime(d, False), self.bmr(d)[0]
            if sp is not None and m is not None:
                vals.append(max(0.0, sp - m - self.exercise.get(d, 0.0)))
        return sum(vals) / len(vals) if vals else None

    # ------------------------------------------------------------ 统一口径（deficit-unify 1、2）
    def burn(self, day: date, today: date | None) -> float | None:
        """校准后全天消耗：过去的日子 C = k × S'；
        今天为预计 Ĉ（metrics.energy.projected_burn_today）。"""
        k = self.k(day)
        if day == today:
            return projected_burn_today(
                self.s_prime(day, True),
                self.bmr(day)[0],
                self.fraction(day),
                self.exercise.get(day, 0.0),
                self.avg_nonex_active(day),
                k,
            )
        sp = self.s_prime(day, False)
        return None if sp is None else k * sp

    def deficit(self, day: date, today: date | None) -> float | None:
        """统一缺口 = C − 已吃（没有饮食记录按 0），见 metrics.energy.deficit。"""
        return deficit(self.burn(day, today), self.intake(day) or 0.0)

    def budget(self, day: date, today: date | None) -> tuple[int | None, int | None, bool]:
        """(额度 Q, 原始额度 Q₀, 是否触发安全下限)，见 metrics.energy.budget。"""
        return budget(
            self.burn(day, today),
            self.exercise.get(day, 0.0),
            self.usual_exercise(day),
            self.k(day),
            self.rate,
            self.pct,
            self.sex,
        )

    def eat_back(self, day: date) -> float:
        """计入额度的吃回 = r × k × X⁺（X⁺ = max(0, E − Ē)）。"""
        x = extra_exercise(self.exercise.get(day, 0.0), self.usual_exercise(day))
        return self.pct / 100 * self.k(day) * x

    def breakdown(self, day: date, today: date | None) -> dict[str, Any] | None:
        """全天消耗的拆分（今日卡片 ⓘ 用，deficit-unify 接口定义）。"""
        total = self.burn(day, today)
        if total is None:
            return None
        m, source = self.bmr(day)
        k, e = self.k(day), self.exercise.get(day, 0.0)
        if day == today:
            sp = self.s_prime(day, True)
            abar = self.avg_nonex_active(day) or 0.0
            frac = self.fraction(day)
            f = 0.0 if sp is None else 1.0 if frac is None else frac
            a = 0.0 if sp is None or m is None else max(0.0, sp - m * f - e)
            return {"kind": "today", "bmr": m, "bmr_source": source, "fraction": f,
                    "active_so_far": a, "rest_fill": (1 - f) * abar, "exercise": e, "k": k,
                    "total": total}  # fmt: skip
        pf = self.fraction(day)
        r = self.stats[day]
        return {"kind": "past", "garmin_active": float(r["active_kcal"]), "bmr": m,
                "bmr_source": source, "fraction": pf,
                "bmr_part": None if m is None or pf is None else m * pf, "k": k,
                "total": total}  # fmt: skip

    # ------------------------------------------------------------ 达标与连续（deficit-unify 3.2）
    def met(self, day: date, today: date) -> bool | str | None:
        """过去某天是否达标（以 today 为"今天"）：
        1. 有锁定 → 锁定时的结果；2. 记录不完整 → False；
        3. 没有消耗数据且是昨天或前天 → "pending"；4. 更早 → None（跳过）；
        5. 否则 统一缺口 ≥ D（等于也算）。"""
        fin = self.finishes.get(day)
        if fin is not None:
            return bool(fin["met"])
        if not self.complete(day):
            return False
        dft = self.deficit(day, None)
        if dft is None:
            return "pending" if 1 <= (today - day).days <= PENDING_DAYS else None
        return dft >= target_deficit(self.rate) - EPS

    def streak_info(self, today: date) -> dict[str, Any]:
        """以 today 为"今天"（3.2）：current 从昨天往前数（从第一条饮食记录起，pending 按达成）；
        best = 今天之前 365 天里的最长连续；yesterday_status = met / pending / missed / skipped。"""
        first = min((d for d in self.logs if d < today), default=None)
        if first is None:
            return {"current": 0, "yesterday_met": False, "yesterday_status": "skipped", "best": 0}
        days = [first + timedelta(days=i) for i in range((today - first).days)]
        met = [self.met(d, today) for d in days]
        last = met[-1]
        status = (
            "pending" if last == "pending" else "skipped" if last is None
            else "met" if last else "missed"
        )  # fmt: skip
        best_from = today - timedelta(days=BEST_DAYS)
        return {
            "current": streak(met),
            "yesterday_met": status == "met",
            "yesterday_status": status,
            "best": best_streak([m for d, m in zip(days, met, strict=True) if d >= best_from]),
        }

    # ------------------------------------------------------------ ETA
    def day_deficit(self, day: date) -> float | None:
        """完整的过去一天的统一缺口 = k × S' − 摄入；不完整或没有消耗数据时 None。"""
        if not self.complete(day):
            return None
        return self.deficit(day, None)

    def weighted_deficit(self, today: date) -> tuple[float | None, int]:
        """加权平均缺口 A 和计入天数（docs/specs/weight-fix.md 6.1）。

        窗口：今天之前 30 天里记录完整且有消耗数据的日子，缺口(d) = k × S' − 摄入
        权重：w(d) = 0.5 ^ (age / 7)，age = today − d（昨天 age = 1）
        A = Σ w(d) × 缺口(d) ÷ Σ w(d)；没有计入的日子 → None
        """
        pairs = [
            (0.5 ** ((today - d).days / ETA_HALF_LIFE_DAYS), v)
            for d in self._past(today, ETA_DAYS)
            if (v := self.day_deficit(d)) is not None
        ]
        if not pairs:
            return None, 0
        return sum(w * v for w, v in pairs) / sum(w for w, _ in pairs), len(pairs)

    def latest_weight(self, today: date) -> float | None:
        """最近一次被选用的称重（今天及以前）。"""
        days = [d for d in self.daily_weights if d <= today]
        return self.daily_weights[max(days)] if days else None

    def weight_rate(self, today: date) -> float | None:
        """最近 28 天（含今天）被选用称重的回归每周速度（规则同 weight_trend）。"""
        return _rate_in(self.daily_weights, today - timedelta(days=WEIGHT_RATE_DAYS - 1), today)

    def bmr_gap_pct(self, today: date) -> int | None:
        """今天之前 14 天里公式值 F 和 Garmin 参考值 b_ref 都有的日子，
        平均 (F − b_ref) ÷ b_ref × 100，四舍五入取整（weight-fix 5）。"""
        gaps = []
        for d in self._past(today, BMR_GAP_DAYS):
            f, source = self.bmr(d)
            ref = self.b_ref(d)
            if source == "formula" and f is not None and ref is not None and ref > 0:
                gaps.append((f - ref) / ref * 100)
        return round(sum(gaps) / len(gaps)) if gaps else None

    def eta(self, today: date) -> dict[str, Any]:
        """以 today 为"今天"的预计达成天数（加权平均缺口，不含今天），以及按称重速度的参照。

        weight_eta_days = ceil((latest_kg − 目标) ÷ (−weight_rate_kg / 7))，
        仅在速度 < 0、有目标且 latest_kg > 目标时计算。"""
        target = self.goal.get("target_kg")
        trend = self.trend.get(today)
        avg, n = self.weighted_deficit(today)
        days, reason = eta_days(trend, target, avg, n)
        latest = self.latest_weight(today)
        rate = self.weight_rate(today)
        weight_eta = None
        if rate is not None and rate < 0 and target is not None and latest is not None:
            if latest > target:
                weight_eta = math.ceil(round((latest - target) / (-rate / 7), 9))
        return {
            "target_kg": target,
            "trend_kg": trend,
            "remaining_kg": None if trend is None or target is None else trend - target,
            "avg_deficit": avg,
            "complete_days": n,
            "days": days,
            "eta": _eta_date(today, days),
            "reason": reason,
            "latest_kg": latest,
            "weight_rate_kg": None if rate is None else round(rate, 3),
            "weight_eta_days": weight_eta,
            "bmr_gap_pct": self.bmr_gap_pct(today),
        }

    # ------------------------------------------------------------ 某一天（1.2、1.3、2.1）
    def explain(self, today: date) -> dict[str, Any]:
        """预计达成的计算过程（deficit-unify 4.1、4.4），只对 today 生成。"""
        eta = self.eta(today)
        used, excluded = [], []
        win = self._past(today, ETA_DAYS)
        for d in win:
            v = self.day_deficit(d)
            if v is None:
                reason = "incomplete" if not self.complete(d) else "no_watch_data"
                excluded.append({"day": d.isoformat(), "reason": reason})
                continue
            age = (today - d).days
            used.append({"day": d.isoformat(), "intake": self.intake(d), "burn": self.burn(d, None),
                         "k": self.k(d), "deficit": v, "age": age,
                         "weight": 0.5 ** (age / ETA_HALF_LIFE_DAYS)})  # fmt: skip
        total_w = sum(u["weight"] for u in used)
        for u in used:
            u["share"] = u["weight"] / total_w
        k, k_reason = self.calibration_for(today)
        m, source = self.bmr(today)
        rate_start = today - timedelta(days=WEIGHT_RATE_DAYS - 1)
        weighed = sorted(d for d in self.daily_weights if rate_start <= d <= today)
        remaining, avg = eta["remaining_kg"], eta["avg_deficit"]
        return {
            "trend_kg": eta["trend_kg"],
            "latest_kg": eta["latest_kg"],
            "target_kg": eta["target_kg"],
            "remaining_kg": remaining,
            "kcal_needed": None if remaining is None else remaining * KCAL_PER_KG,
            "avg_deficit": avg,
            "days": eta["days"],
            "reason": eta["reason"],
            "window_start": win[0].isoformat(),
            "window_end": win[-1].isoformat(),
            "half_life_days": ETA_HALF_LIFE_DAYS,
            "used": used,
            "excluded": excluded,
            "bmr": {"source": source, "kcal": m, "gap_pct": eta["bmr_gap_pct"]},
            "calibration": {
                "k": k,
                "reason": k_reason,
                "longest_run": self.longest_run(today),
                "need": CAL_NEED_DAYS,
            },  # fmt: skip
            "by_weight": {
                "latest_kg": eta["latest_kg"],
                "rate_kg_per_week": eta["weight_rate_kg"],
                "days": eta["weight_eta_days"],
                "points": len(weighed),
                "span_days": (weighed[-1] - weighed[0]).days if weighed else 0,
            },
        }

    def longest_run(self, today: date) -> int:
        """今天之前 28 天里最长的连续记全天数（记全 = 记录完整且有消耗数据，与校准相同）。"""
        best = cur = 0
        for d in self._past(today, CAL_DAYS):
            cur = cur + 1 if self.complete(d) and self.s_prime(d, False) is not None else 0
            best = max(best, cur)
        return best

    # ------------------------------------------------------------ 某一天（deficit-unify 1–3）
    def day(self, d: date, today: date | None = None) -> EnergyDay:
        intake = self.intake(d) or 0.0
        complete = self.complete(d)
        is_today = d == today
        sp = self.s_prime(d, is_today)
        k, reason = self.calibration_for(d)
        burn = self.burn(d, today)
        suggested, raw, floor = self.budget(d, today)
        target = target_deficit(self.rate)
        extra = self.extra_exercise(d)
        remaining = None if suggested is None else suggested - intake
        dft = deficit(burn, intake)
        steps, minutes = (
            walk_equivalent(-remaining, self.kcal_per_step(d)) if remaining is not None else (0, 0)
        )
        bmr, source = self.bmr(d)
        meals = {m: {"kcal": 0.0, "count": 0} for m in MEALS}
        for x in self.logs.get(d, []):
            meals[x["meal"]]["kcal"] += x["kcal"]
            meals[x["meal"]]["count"] += 1
        fin = self.finishes.get(d) if is_today else None
        return EnergyDay(
            day=d,
            intake_kcal=intake,
            burn_kcal=None if sp is None else round(sp),
            suggested_kcal=suggested,
            remaining_kcal=remaining,
            deficit_kcal=dft,
            ratio=None if not suggested else intake / suggested,
            status="over" if suggested is not None and intake > suggested else "under",
            floor_applied=floor,
            complete=complete,
            meals=meals,
            calibration_k=k,
            calibration_reason=reason,
            target_deficit=target,
            deficit_today=dft,
            projected_burn=burn,
            remaining_deficit=None if dft is None else max(0.0, target - dft),
            extra_exercise_kcal=extra,
            eat_back_kcal=self.eat_back(d),
            steps_equiv=steps,
            walk_minutes=minutes,
            bmr_kcal=None if bmr is None else round(bmr),
            bmr_source=source,
            streak=self.streak_info(d),
            **self.feedback(dft if is_today else None, d),
            budget_raw_kcal=raw,
            finish=None if fin is None else dict(fin),
            burn_breakdown=self.breakdown(d, today),
        )

    def feedback(self, deficit: float | None, today: date) -> dict[str, Any]:
        """每日反馈（weight-fix 6.2）：fat_g_today = round(缺口 ÷ 7.7)，
        eta_gain_days = round(缺口 ÷ A, 1)，A 为加权平均缺口。缺口为 None 或 ≤ 0 → 都为 None。"""
        if deficit is None or deficit <= 0:
            return {"fat_g_today": None, "eta_gain_days": None}
        avg, _ = self.weighted_deficit(today)
        gain = None if avg is None or avg <= 0 else round(deficit / avg, 1)
        return {"fat_g_today": round(deficit / KCAL_PER_G), "eta_gain_days": gain}

    # ------------------------------------------------------------ 月历（deficit-unify 3.4）
    def calendar_day(self, d: date, today: date) -> dict[str, Any]:
        out: dict[str, Any] = {"day": d.isoformat(), "intake": None, "projected_burn": None,
                               "deficit": None, "locked": d in self.finishes}  # fmt: skip
        if d >= today:
            out["status"] = "today" if d == today else "future"
            return out
        burn = self.burn(d, None)
        intake = self.intake(d)
        out["intake"], out["projected_burn"] = intake, burn
        dft = None if intake is None else deficit(burn, intake)
        target = target_deficit(self.rate)
        fin = self.finishes.get(d)
        if fin is not None and fin["met"]:
            out["deficit"], out["status"] = dft, "met"
        elif fin is None and not self.complete(d):
            out["status"] = "incomplete"
        elif dft is None:
            if fin is not None:
                out["status"] = "missed"
            else:
                pending = 1 <= (today - d).days <= PENDING_DAYS
                out["status"] = "pending" if pending else "no_data"
        else:
            out["deficit"] = dft
            out["status"] = (
                "met" if fin is None and dft >= target - EPS
                else "near" if dft >= NEAR_RATIO * target - EPS
                else "missed"
            )  # fmt: skip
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
    if day == today:  # 每日反馈要用今天之前 30 天的加权平均缺口
        start = min(start, day - timedelta(days=ETA_DAYS))
    return _Energy(store, account_id, start, day).day(day, today)


def deficit_calendar(store: Store, account_id: int, month: date, today: date) -> dict[str, Any]:
    """缺口月历（docs/specs/deficit-streak.md 2.2）：month 为该月任意一天，today 为账号时区今天。

    status：met（达标）/ near（完整，预计缺口 ≥ 0.7 × D 但 < D）/ missed（完整，< 0.7 × D）/
    incomplete（没有记录或标了没记全）/ pending（完整但没有消耗数据，且是昨天或前天）/
    no_data（完整但没有消耗数据，更早）/ today / future。锁定为达成的日子（locked）一律 met。
    summary：met_days、complete_days = met + near + missed、best_streak（本月内，no_data 跳过）、
    total_deficit_kcal = 完整日子的预计缺口之和。
    """
    first = month.replace(day=1)
    n = _calendar.monthrange(first.year, first.month)[1]
    last = first + timedelta(days=n - 1)
    data = _Energy(store, account_id, first, min(last, today))
    days = [data.calendar_day(first + timedelta(days=i), today) for i in range(n)]
    complete = [d for d in days if d["status"] in ("met", "near", "missed")]
    seq: list[bool | str | None] = [
        None if d["status"] == "no_data"
        else "pending" if d["status"] == "pending"
        else d["status"] == "met"
        for d in days
        if d["status"] not in ("today", "future")
    ]  # fmt: skip
    return {
        "month": first.strftime("%Y-%m"),
        "target_deficit": target_deficit(data.rate),
        "days": days,
        "summary": {
            "met_days": sum(d["status"] == "met" for d in days),
            "complete_days": len(complete),
            "best_streak": best_streak(seq),
            "total_deficit_kcal": float(sum(d["deficit"] or 0.0 for d in complete)),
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
    out["explain"] = data.explain(today)
    yesterday = history[-2]["days"] if len(history) >= 2 else None
    out["delta_vs_yesterday"] = (
        None if yesterday is None or out["days"] is None else yesterday - out["days"]
    )
    out["history"] = history
    return out


def eta_trend(store: Store, account_id: int, start: date, end: date) -> dict[str, Any]:
    """[start, end] 每天的预计达成天数；progress = end 那天按称重速度的参照和基础代谢口径差异
    （weight-fix 5，趋势页"预计达成"用）。"""
    data = _Energy(store, account_id, start - timedelta(days=ETA_DAYS), end)
    points = []
    d = start
    while d <= end:
        points.append({"day": d.isoformat(), "value": data.eta(d)["days"]})
        d += timedelta(days=1)
    last = data.eta(end)
    progress = {
        k: last[k] for k in ("latest_kg", "weight_rate_kg", "weight_eta_days", "bmr_gap_pct")
    }
    progress["explain"] = data.explain(end)
    return {"points": points, "progress": progress}


def _avg(xs: list[float]) -> float | None:
    return round(sum(xs) / len(xs), 2) if xs else None


def kcal_trend(
    store: Store, account_id: int, start: date, end: date, today: date
) -> dict[str, Any]:
    """kcal 趋势：points 和 summary（缺口决议 4、5、11：今天不计入汇总）。

    消耗 burn = 校准后消耗 k × S'（今天为截至目前）；value = 统一缺口 k × S' − 摄入
    （deficit-unify 1.2，正数 = 缺口；今天、记录不完整或没有消耗数据的日子为 None）；
    theoretical_kg = Σ缺口 ÷ 7700。"""
    data = _Energy(store, account_id, start, end)
    points = []
    intakes, deficits, burns, missing = [], [], [], 0
    d = start
    while d <= end:
        sp = data.s_prime(d, d == today)
        burn = None if sp is None else round(data.k(d) * sp)
        complete = data.complete(d) and d != today
        intake = data.intake(d)
        value = data.day_deficit(d) if complete else None
        points.append(
            {"day": d.isoformat(), "value": value, "intake": intake, "burn": burn,
             "complete": complete}
        )  # fmt: skip
        if burn is not None:
            burns.append(float(burn))
        if d != today:
            if value is not None and intake is not None:
                intakes.append(intake)
                deficits.append(value)
            else:
                missing += 1
        d += timedelta(days=1)
    summary = {
        "avg_intake": _avg(intakes),
        "avg_burn": _avg(burns),
        "avg_deficit": _avg(deficits),
        "theoretical_kg": round(sum(deficits) / KCAL_PER_KG, 3) if deficits else None,
        "missing_days": missing,
    }
    return {"points": points, "summary": summary}


def _rate_in(weights: dict[date, float], start: date, end: date) -> float | None:
    """[start, end] 内被选用称重的回归每周速度（见 metrics.energy.weekly_rate）。"""
    pts = [((d - start).days, kg) for d, kg in sorted(weights.items()) if start <= d <= end]
    return weekly_rate(pts)


def weight_trend(store: Store, account_id: int, start: date, end: date) -> dict[str, Any]:
    """体重页：每天称重与趋势；summary 见 docs/specs/weight-fix.md 第 4 节。

    change_kg      = 窗口最后一天的趋势 − 窗口内第一次称重那天的趋势
    weekly_rate_kg = 窗口内被选用称重对日期的最小二乘斜率 × 7（少于 2 次或相隔 < 4 天为 None）
    """
    pts = weight_series(store, account_id, start, end)
    weights = daily_weights(store, account_id)
    weighed = sorted(d for d in weights if start <= d <= end)
    trend = {p.day: p.trend_kg for p in pts}
    last = pts[-1].trend_kg if pts else None
    first = trend.get(weighed[0]) if weighed else None
    change = None if first is None or last is None else round(last - first, 3)
    rate = _rate_in(weights, start, end)
    return {
        "points": [
            {"day": p.day.isoformat(), "value": p.weight_kg, "trend": p.trend_kg} for p in pts
        ],
        "summary": {
            "current_trend": None if last is None else round(last, 3),
            "change_kg": change,
            "weekly_rate_kg": None if rate is None else round(rate, 3),
            "span_days": (weighed[-1] - weighed[0]).days if weighed else None,
            "latest_kg": weights[weighed[-1]] if weighed else None,
        },
    }
