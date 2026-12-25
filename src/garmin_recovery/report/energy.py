"""热量和体重的组装（读 Store + NutritionStore，调用 metrics.energy 纯函数）。"""

from __future__ import annotations

import calendar as _calendar
import statistics
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from garmin_recovery.metrics.energy import (
    KCAL_PER_KG,
    MIN_DAY_FRACTION,
    NEED_LOGGED,
    NEED_SPAN,
    NEED_WEIGH_INS,
    best_streak,
    budget,
    correction,
    day_fraction,
    deficit,
    ema,
    eta_by_weight,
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
ETA_DAYS = 30  # 诊断脚本兼容：往前多加载的天数
WEIGHT_RATE_DAYS = 28  # 预计达成的称重速度：最近 28 天（含今天）
WATER_DAYS = 14  # 校正跳过开始日后头 14 天的水分期（energy-simple 1.1）
EARLY_DAYS = 42  # 开始日后 42 天内的实际模式加"前几周含较多水分"提示（2.1）
KCAL_PER_G = 7.7  # 7700 kcal/kg
HISTORY_DAYS = 30
BEST_DAYS = 365  # 历史最长连续只看今天之前 365 天
NEAR_RATIO = 0.7  # 月历"接近达标"：预计缺口 ≥ 0.7 × D
EPS = 1e-9
PENDING_DAYS = 2  # 昨天、前天的手表数据可能还没同步完 → 待确认（deficit-unify 3.2）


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
    # energy-simple 4.2：本周的手表校正
    correction: dict[str, Any] | None = None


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
    """一次加载，供 energy_day、ETA、kcal 趋势和月历逐日计算（docs/specs/energy-simple.md）。

    手表消耗 W（0.1、0.2）：
        b_ref = 当天之前 14 天里步数不为空的日子的 Garmin bmr 中位数（没有时用当天的值）
        f     = min(1, 当天 Garmin bmr ÷ b_ref)
        W     = active_kcal + Garmin bmr（过去的日子 f < 0.9 → None：数据还没同步完）
    校正系数 c（第 1 节）每周一算一次；校准后消耗 C = c × W，今天 Ĉ = c × Ŵ（0.3）。
    """

    def __init__(self, store: Store, account_id: int, start: date, end: date) -> None:
        self.store, self.account_id = store, account_id
        self.ns = NutritionStore(store)
        # c 的窗口最早到"所在周一 − 28"，窗口里每天的 W 还要往前 14 天求 b_ref
        lo = start - timedelta(days=CAL_DAYS + BURN_DAYS + 7 + 1)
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
        self._c: dict[date, dict[str, Any]] = {}
        self._w: dict[tuple[date, bool], float | None] = {}
        self._bref: dict[date, float | None] = {}
        self.logs: dict[date, list[dict[str, Any]]] = {}
        for r in self.ns.logs_between(account_id, lo, end):
            self.logs.setdefault(date.fromisoformat(r["day"]), []).append(r)
        self.flagged = {date.fromisoformat(d) for d in self.ns.incomplete_days(account_id)}
        fins = self.ns.finishes_between(account_id, lo, end)
        self.finishes = {date.fromisoformat(d): f for d, f in fins.items()}
        first = store.db.execute(
            "SELECT MIN(day) FROM food_log WHERE account_id = ?", (account_id,)
        ).fetchone()[0]
        self.start_day = None if first is None else date.fromisoformat(first)
        self.goal = self.ns.get_goal(account_id)
        self.sex = (store.query(account_id, "profile") or [{}])[0].get("sex")
        self.daily_weights = daily_weights(store, account_id)
        self.weights = weight_series(store, account_id, lo, end)
        self.trend = {wp.day: wp.trend_kg for wp in self.weights}
        self.trend.update(_trend_by_day(self.daily_weights, end))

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

    # ------------------------------------------------------------ 手表消耗（energy-simple 0）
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
        """当天使用的全天基础代谢 = Garmin 参考值 b_ref（不再用公式，energy-simple 3）。"""
        return self.b_ref(day), "garmin"

    def fraction(self, day: date) -> float | None:
        r = self.stats.get(day)
        return None if r is None else day_fraction(r["bmr_kcal"], self.b_ref(day))

    def watch(self, day: date, is_today: bool) -> float | None:
        """手表消耗 W = active_kcal + Garmin bmr（原值）。步数为空、任一字段为空 → None；
        过去的日子 f < 0.9（还没同步完）→ None；今天为截至目前。"""
        key = (day, is_today)
        if key not in self._w:
            r = self.stats.get(day)
            val = None
            if r is not None and r["steps"] is not None and r["active_kcal"] is not None:
                bmr, frac = r["bmr_kcal"], self.fraction(day)
                if bmr is not None and frac is not None:
                    if is_today or frac >= MIN_DAY_FRACTION - EPS:
                        val = float(r["active_kcal"]) + float(bmr)
            self._w[key] = val
        return self._w[key]

    def s_prime(self, day: date, is_today: bool) -> float | None:
        """兼容旧调用：过去的日子 = W。"""
        return self.watch(day, is_today)

    def _burn_days(self, day: date) -> list[date]:
        """过去 14 天（不含当天）里有手表消耗（W 不为 None）的日子。"""
        return [d for d in self._past(day, BURN_DAYS) if self.watch(d, False) is not None]

    def usual_exercise(self, day: date) -> float | None:
        """平时运动消耗 Ē：过去 14 天有 W 的日子，每天运动合计的平均。"""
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

    def avg_nonex_active(self, day: date) -> float | None:
        """平时非运动活动 Ā：过去 14 天有 W 的日子 max(0, active_kcal − E) 的平均（0.3）。"""
        vals = [
            max(0.0, float(self.stats[d]["active_kcal"]) - self.exercise.get(d, 0.0))
            for d in self._burn_days(day)
        ]
        return sum(vals) / len(vals) if vals else None

    def watch_today(self, day: date) -> float | None:
        """今天的预计手表消耗 Ŵ = b_ref + a + (1 − f) × Ā + E（0.3，c 之前）。"""
        r = self.stats.get(day)
        m, e = self.b_ref(day), self.exercise.get(day, 0.0)
        frac = self.fraction(day)
        so_far = None
        if r is not None and r["steps"] is not None and r["active_kcal"] is not None:
            if m is not None:
                f = 1.0 if frac is None else frac
                so_far = float(r["active_kcal"]) + m * f  # a = max(0, so_far − M × f − E)
        return projected_burn_today(so_far, m, frac, e, self.avg_nonex_active(day), 1.0)

    # ------------------------------------------------------------ 校正系数 c（energy-simple 1）
    def correction_for(self, day: date) -> dict[str, Any]:
        """day 所在周周一算出的校正（一周内相同）。"""
        monday = day - timedelta(days=day.weekday())
        if monday not in self._c:
            self._c[monday] = self._correction(monday)
        return self._c[monday]

    def _correction(self, monday: date) -> dict[str, Any]:
        start = self.start_day
        out: dict[str, Any] = {
            "week_start": monday.isoformat(), "need_logged": NEED_LOGGED,
            "need_weigh_ins": NEED_WEIGH_INS, "need_span": NEED_SPAN,
        }  # fmt: skip
        if start is None:
            c, reason, detail = correction([], [], [])
            out.update(window_start=None, window_end=(monday - timedelta(days=1)).isoformat(),
                       earliest_window_start=None,
                       logged_days=0, weigh_ins=0, span_days=0)  # fmt: skip
        else:
            earliest = start + timedelta(days=WATER_DAYS)
            lo = max(monday - timedelta(days=CAL_DAYS), earliest)
            hi = monday - timedelta(days=1)
            win = [lo + timedelta(days=i) for i in range((hi - lo).days + 1)]
            intakes = [float(self.intake(d) or 0.0) for d in win if self.complete(d)]
            burns = [w for d in win if (w := self.watch(d, False)) is not None]
            pts = [((d - lo).days, kg) for d, kg in self.valid_weighs(lo, hi)]
            c, reason, detail = correction(intakes, burns, pts)
            xs = [x for x, _ in pts]
            out.update(window_start=lo.isoformat(), window_end=hi.isoformat(),
                       earliest_window_start=earliest.isoformat(), logged_days=len(intakes),
                       weigh_ins=len(pts), span_days=max(xs) - min(xs) if xs else 0)  # fmt: skip
        b = detail["rate_kg_per_day"]
        out.update(
            c=c, reason=reason, avg_intake=detail["avg_intake"],
            rate_kg_per_week=None if b is None else b * 7, implied_burn=detail["implied_burn"],
            avg_watch=detail["avg_watch"], raw_ratio=detail["raw_ratio"],
            clamped=detail["clamped"],
        )  # fmt: skip
        out["sentence"] = self._sentence(out, monday)
        return out

    def _sentence(self, cor: dict[str, Any], monday: date) -> str:
        """1.3 的一句话；未启用时为进度句（澄清 4、11）。"""
        if cor["reason"] is None:
            c = cor["c"]
            if c < 0.97 or c > 1.03:
                x = round(abs(c - 1) * 100)
                word, adj = ("高", "低") if c < 1 else ("低", "高")
                text = (f"按你最近 4 周吃的和体重变化，手表对你的消耗估{word}了约 {x}%，"
                        f"额度已相应调{adj}")  # fmt: skip
            else:
                text = "手表对你的消耗估得基本准"
            if cor["clamped"]:
                text += "（已到调整上限 30%，请检查 Garmin 资料里的体重、身高、年龄）"
            return text
        if self.start_day is None:
            return "开始记录饮食后，满 4 周会用你的实际体重校正手表"
        parts = []
        if (n := NEED_LOGGED - cor["logged_days"]) > 0:
            parts.append(f"再记 {n} 天饮食")
        if (n := NEED_WEIGH_INS - cor["weigh_ins"]) > 0:
            parts.append(f"称 {n} 次体重")
        if parts:
            return "、".join(parts) + "后，会用你的实际体重校正手表"
        if cor["reason"] == "no_watch_data":
            return "手表数据不足，暂时无法校正"
        # 只差时间：窗口还没满 14 天跨度
        ready = self.start_day + timedelta(days=WATER_DAYS + NEED_SPAN + 1)
        lo = date.fromisoformat(cor["window_start"]) if cor["window_start"] else ready
        weighs = self.valid_weighs(lo, monday - timedelta(days=1))
        if weighs:
            ready = max(ready, weighs[0][0] + timedelta(days=NEED_SPAN + 1))
        first = max(ready, monday + timedelta(days=7))
        first += timedelta(days=(7 - first.weekday()) % 7)
        return f"{first.month} 月 {first.day} 日起开始校正，期间请继续记录和称重"

    def valid_weighs(self, lo: date, hi: date) -> list[tuple[date, float]]:
        """[lo, hi] 内每天选用的称重，排除可疑称重（与前一天趋势相差 ≥ 2 kg）。"""
        return [(d, kg) for d, kg in sorted(self.daily_weights.items())
                if lo <= d <= hi and not self.suspect(d)]  # fmt: skip

    def suspect(self, d: date) -> bool:
        prev = self.trend.get(d - timedelta(days=1))
        kg = self.daily_weights.get(d)
        return kg is not None and prev is not None and abs(kg - prev) >= SUSPECT_KG - EPS

    def k(self, day: date) -> float:
        """当天使用的校正系数 c（沿用 k 的名字，供 deficit-unify 的公式使用）。"""
        return float(self.correction_for(day)["c"])

    # ------------------------------------------------------------ 统一口径（deficit-unify 1、2）
    def burn(self, day: date, today: date | None) -> float | None:
        """校准后全天消耗：过去的日子 C = c × W；今天 Ĉ = c × Ŵ。"""
        w = self.watch_today(day) if day == today else self.watch(day, False)
        return None if w is None else self.k(day) * w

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
        """计入额度的吃回 = r × c × X⁺（X⁺ = max(0, E − Ē)）。"""
        x = extra_exercise(self.exercise.get(day, 0.0), self.usual_exercise(day))
        return self.pct / 100 * self.k(day) * x

    def breakdown(self, day: date, today: date | None) -> dict[str, Any] | None:
        """全天消耗的拆分（今日卡片 ⓘ 用，energy-simple 4.2）。"""
        total = self.burn(day, today)
        if total is None:
            return None
        c, e = self.k(day), self.exercise.get(day, 0.0)
        r = self.stats.get(day)
        if day == today:
            m = self.b_ref(day)
            has = r is not None and r["steps"] is not None and r["active_kcal"] is not None
            frac = self.fraction(day)
            f = (1.0 if frac is None else frac) if has else 0.0
            a = max(0.0, float(r["active_kcal"]) - e) if has and r is not None else 0.0
            return {"kind": "today", "bmr": m, "fraction": f, "active_so_far": a,
                    "rest_fill": (1 - f) * (self.avg_nonex_active(day) or 0.0), "exercise": e,
                    "c": c, "total": total}  # fmt: skip
        assert r is not None
        return {"kind": "past", "garmin_active": float(r["active_kcal"]),
                "garmin_bmr": float(r["bmr_kcal"]), "c": c, "total": total}  # fmt: skip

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

    def day_deficit(self, day: date) -> float | None:
        """完整的过去一天的统一缺口 = c × W − 摄入；不完整或没有消耗数据时 None。"""
        if not self.complete(day):
            return None
        return self.deficit(day, None)

    # ------------------------------------------------------------ 预计达成（energy-simple 2）
    def latest_weight(self, today: date) -> float | None:
        """最近一次被选用的称重（今天及以前）。"""
        days = [d for d in self.daily_weights if d <= today]
        return self.daily_weights[max(days)] if days else None

    def eta(self, today: date) -> dict[str, Any]:
        """以 today 为"今天"的预计达成（剩余 ÷ 最近 28 天有效称重的下降速度；称重不够时按计划）。"""
        target = self.goal.get("target_kg")
        trend = self.trend.get(today)
        remaining = None if trend is None or target is None else trend - target
        lo = today - timedelta(days=WEIGHT_RATE_DAYS - 1)
        valid = self.valid_weighs(lo, today)
        pts = [((d - lo).days, kg) for d, kg in valid]
        days, reason, mode = eta_by_weight(remaining, pts, self.rate)
        slope = weekly_rate(pts) if mode == "actual" else None
        early = (
            mode == "actual" and self.start_day is not None
            and (today - self.start_day).days < EARLY_DAYS
        )  # fmt: skip
        return {
            "target_kg": target,
            "trend_kg": trend,
            "remaining_kg": remaining,
            "latest_kg": self.latest_weight(today),
            "days": days,
            "eta": _eta_date(today, days),
            "reason": reason,
            "mode": mode,
            "note": "early" if early else None,
            "rate_kg_per_week": None if slope is None else round(slope, 3),
            "plan_rate_kg": self.rate,
        }

    def explain(self, today: date) -> dict[str, Any]:
        """预计达成的计算过程（energy-simple 4.2，澄清 1–3），只对 today 生成。"""
        eta = self.eta(today)
        lo = today - timedelta(days=WEIGHT_RATE_DAYS - 1)
        rows = [
            {
                "day": d.isoformat(),
                "kg": kg,
                "used": not self.suspect(d),
                "suspect": self.suspect(d),
            }
            for d, kg in sorted(self.daily_weights.items())
            if lo <= d <= today
        ]
        used = [d for d, _ in self.valid_weighs(lo, today)]
        return {
            "mode": eta["mode"],
            "reason": eta["reason"],
            "trend_kg": eta["trend_kg"],
            "latest_kg": eta["latest_kg"],
            "target_kg": eta["target_kg"],
            "remaining_kg": eta["remaining_kg"],
            "rate_kg_per_week": eta["rate_kg_per_week"],
            "plan_rate_kg": eta["plan_rate_kg"],
            "days": eta["days"],
            "note": eta["note"],
            "window_start": lo.isoformat(),
            "window_end": today.isoformat(),
            "weigh_ins": rows,
            "need_weigh_ins": NEED_WEIGH_INS,
            "need_span": NEED_SPAN,
            "span_days": (max(used) - min(used)).days if used else 0,
        }

    def speed_per_day(self, today: date) -> float | None:
        """每天下降速度（kg/天，正数 = 在降）：实际模式 −v ÷ 7，计划模式 每周目标 ÷ 7；
        没有目标或已达成 → None（不显示「目标近了几天」）。"""
        eta = self.eta(today)
        if eta["reason"] in ("no_goal", "goal_reached"):
            return None
        if eta["mode"] == "actual":
            v = eta["rate_kg_per_week"]
            return None if v is None else -v / 7
        return self.rate / 7

    # ------------------------------------------------------------ 某一天（deficit-unify 1–3）
    def day(self, d: date, today: date | None = None) -> EnergyDay:
        intake = self.intake(d) or 0.0
        complete = self.complete(d)
        is_today = d == today
        sp = self.s_prime(d, is_today)
        cor = self.correction_for(d)
        k, reason = float(cor["c"]), cor["reason"]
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
            burn_kcal=None if sp is None else round(sp),  # W（今天为截至目前）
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
            correction=dict(cor),
        )

    def feedback(self, deficit: float | None, today: date) -> dict[str, Any]:
        """每日反馈（energy-simple 2.3）：fat_g_today = round(缺口 ÷ 7.7)，
        eta_gain_days = round(缺口 ÷ (7700 × 每天速度), 1)。缺口为 None 或 ≤ 0 → 都为 None；
        速度 ≤ 0 → eta_gain_days 为 None。"""
        if deficit is None or deficit <= 0:
            return {"fat_g_today": None, "eta_gain_days": None}
        v = self.speed_per_day(today)
        gain = None if v is None or v <= 0 else round(deficit / (KCAL_PER_KG * v), 1)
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
    if day == today:  # 每日反馈要用最近 28 天的称重速度
        start = min(start, day - timedelta(days=WEIGHT_RATE_DAYS))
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
    """减重进度（energy-simple 第 2 节）：预计达成天数（metrics.energy.eta_by_weight）、
    比昨天、最近 30 天走势、计算过程 explain。"""
    first = today - timedelta(days=HISTORY_DAYS - 1)
    data = _Energy(store, account_id, first, today)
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
    """[start, end] 每天的预计达成天数；progress = 以 end 为今天的 explain（energy-simple 4.2）。"""
    data = _Energy(store, account_id, start, end)
    points = []
    d = start
    while d <= end:
        points.append({"day": d.isoformat(), "value": data.eta(d)["days"]})
        d += timedelta(days=1)
    return {"points": points, "progress": data.explain(end)}


def _avg(xs: list[float]) -> float | None:
    return round(sum(xs) / len(xs), 2) if xs else None


def kcal_trend(
    store: Store, account_id: int, start: date, end: date, today: date
) -> dict[str, Any]:
    """kcal 趋势：points 和 summary（缺口决议 4、5、11：今天不计入汇总）。

    消耗 burn = 校准后消耗 c × W（今天为截至目前）；value = 统一缺口 c × W − 摄入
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
