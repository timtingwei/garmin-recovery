"""energy-simple 测试用的虚构数据集和参考实现（docs/specs/energy-simple.md）。

公开接口（规格第 4 节）：
- metrics.energy：correction(intakes, burns, weigh_ins) -> (c, 原因, 明细)、
  eta_by_weight(remaining_kg, weigh_ins, plan_rate_kg) -> (天数, 原因, 模式)；
  calibration、eta_days 删除；projected_burn_today 签名不变
- report.energy：EnergyDay.calibration_k = c、calibration_reason、correction（4.2）、
  burn_breakdown（k 改名为 c）、weight_progress()（4.2）、eta_trend()
- /api/today：energy.correction、energy.burn_breakdown、weight_progress

数据集（全部虚构，D = 2026-11-20 周五，本周周一 MON = 11-16 = D − 4，上周一 PREV_MON = D − 11；
时钟默认 = 上海 12:00 / 伦敦 04:00，见 tests/webworld.py）。

账号 A "me"（上海，MALE，1990 年生，175 cm —— 资料齐全，旧口径会用公式基础代谢；网页用户 alice）
- D−130 … D−1：步数 8000、活动 400、Garmin bmr 1600 → W = 2000；没有运动（Ē = 0）
- 今天 D：步数 3000、活动 200、Garmin bmr 800 → b_ref = 1600、f = 0.5、a = 200、Ā = 400
  → Ŵ = 1600 + 200 + 0.5 × 400 + 0 = 2000

账号 B "family"（伦敦，FEMALE，1980 年生，165 cm，网页用户 bob）
- D−130 … D−1：步数 6000、活动 300、Garmin bmr 1300 → W = 1600
- 今天 D：步数 500、活动 20、Garmin bmr 100

enable()：从 D − start 起每天摄入 1800（记全），每天本地 07:00 称重，体重 90 kg 起每天 −0.05 kg。
A 本周窗口 = [MON − 28, MON − 1] = [D − 32, D − 5]：Ī = 1800、b = −0.05 kg/天、W̄ = 2000
→ T = 1800 + 0.05 × 7700 = 2185，c = 2185 ÷ 2000 = 1.0925（规格验收的虚构例子）。
B 同样的数据：W̄ = 1600 → 2185 ÷ 1600 ≈ 1.366 → c = 1.30（clamped）。
"""

from __future__ import annotations

import importlib
import math
import re
from collections.abc import Iterable, Sequence
from datetime import date, timedelta
from html import unescape
from typing import Any

from deficitworld import act
from fastapi.testclient import TestClient
from nutritionworld import morning_utc, nutrition_store, ref_ema
from streakworld import profile, srow
from webworld import PW_ALICE, PW_BOB, TZ_A, TZ_B, Clock, D, add_users, web_app_module

from garmin_recovery.storage.db import Store

KCAL_PER_KG = 7700
MON = D - timedelta(days=4)  # 2026-11-16
PREV_MON = MON - timedelta(days=7)  # 2026-11-09
assert MON.weekday() == 0

# A
A_ACTIVE, A_BMR = 400, 1600
A_W = float(A_ACTIVE + A_BMR)  # 2000
A_TODAY = (3000, 200, 800)  # 步数、活动、Garmin bmr
A_W_TODAY = 1600 + 200 + 0.5 * 400  # 2000
# B
B_ACTIVE, B_BMR = 300, 1300
B_W = float(B_ACTIVE + B_BMR)  # 1600
B_TODAY = (500, 20, 100)

# enable() 的默认值
INTAKE = 1800.0
KG0 = 90.0
PER_DAY = -0.05
C_EXAMPLE = (INTAKE - PER_DAY * KCAL_PER_KG) / A_W  # 1.0925

NEED_LOGGED = 14
NEED_WEIGH_INS = 4
NEED_SPAN = 14

CORRECTION_KEYS = {
    "c", "reason", "week_start", "window_start", "window_end", "logged_days", "need_logged",
    "weigh_ins", "need_weigh_ins", "span_days", "need_span", "earliest_window_start",
    "avg_intake", "rate_kg_per_week", "implied_burn", "avg_watch", "raw_ratio", "clamped",
    "sentence",
}  # fmt: skip
DETAIL_KEYS = {
    "avg_intake", "intake_days", "rate_kg_per_day", "implied_burn", "avg_watch", "watch_days",
    "raw_ratio", "clamped",
}  # fmt: skip
TODAY_BREAKDOWN_KEYS = {
    "kind", "bmr", "fraction", "active_so_far", "rest_fill", "exercise", "c", "total"
}  # fmt: skip
PAST_BREAKDOWN_KEYS = {"kind", "garmin_active", "garmin_bmr", "c", "total"}
PROGRESS_KEYS = {
    "target_kg", "trend_kg", "remaining_kg", "days", "eta", "reason", "mode", "note",
    "rate_kg_per_week", "plan_rate_kg", "delta_vs_yesterday", "history", "explain",
}  # fmt: skip
REMOVED_PROGRESS_KEYS = {
    "avg_deficit", "complete_days", "weight_eta_days", "weight_rate_kg", "bmr_gap_pct"
}  # fmt: skip
EXPLAIN_KEYS = {
    "mode", "trend_kg", "target_kg", "remaining_kg", "days", "window_start", "window_end",
    "weigh_ins", "need_weigh_ins", "need_span", "span_days",
}  # fmt: skip
REMOVED_EXPLAIN_KEYS = {
    "used", "excluded", "calibration", "by_weight", "half_life_days", "kcal_needed",
    "avg_deficit", "bmr",
}  # fmt: skip


def metrics() -> Any:
    return importlib.import_module("garmin_recovery.metrics.energy")


def report() -> Any:
    return importlib.import_module("garmin_recovery.report.energy")


def ago(i: int) -> date:
    return D - timedelta(days=i)


def gf(obj: Any, key: str) -> Any:
    return obj[key] if isinstance(obj, dict) else getattr(obj, key)


def ds(value: Any) -> str:
    return value.isoformat() if isinstance(value, date) else str(value)


def text_of(s: str) -> str:
    """去掉标签并解码实体（句子可能带 HTML）。"""
    return unescape(re.sub(r"<[^>]+>", "", s))


# ---------------------------------------------------------------- 参考实现


def lsq_slope(points: Sequence[tuple[float, float]]) -> float:
    """最小二乘斜率（x = 天序号，y = kg）。"""
    n = len(points)
    mx = sum(x for x, _ in points) / n
    my = sum(y for _, y in points) / n
    sxx = sum((x - mx) ** 2 for x, _ in points)
    sxy = sum((x - mx) * (y - my) for x, y in points)
    return sxy / sxx


def ref_c(avg_intake: float, slope: float, avg_watch: float) -> float:
    """规格 1.3：c = clamp((Ī − b × 7700) ÷ W̄, 0.70, 1.30)。"""
    return min(1.30, max(0.70, (avg_intake - slope * KCAL_PER_KG) / avg_watch))


def ref_days_actual(remaining: float, slope_per_day: float) -> int:
    """规格 2.1：ceil(R ÷ (−v ÷ 7))，v = 斜率 × 7。"""
    return math.ceil(round(remaining / -slope_per_day, 9))


def ref_days_plan(remaining: float, plan_rate: float) -> int:
    """规格 2.2：ceil(R ÷ (每周目标 ÷ 7))。"""
    return math.ceil(round(remaining / (plan_rate / 7), 9))


def ref_trend(weights: dict[date, float], end: date) -> float | None:
    """end 那天的趋势体重（weight-fix 2 的 EMA，参考实现 nutritionworld.ref_ema）。"""
    if not weights:
        return None
    first = min(weights)
    days = [first + timedelta(days=k) for k in range((end - first).days + 1)]
    return ref_ema([weights.get(d) for d in days])[-1]


def kg_on(j: int, kg0: float = KG0, per_day: float = PER_DAY) -> float:
    return kg0 + per_day * j


# ---------------------------------------------------------------- 数据集


class SimpleWorld:
    """数据集 + 应用（应用在第一次使用时才创建，未实现时是测试失败而不是 fixture 错误）。"""

    def __init__(
        self,
        clock: Clock | None = None,
        *,
        history: bool = True,
        today: bool = True,
        full_profile: bool = True,
    ) -> None:
        self.store = Store(":memory:")
        self.a = int(self.store.add_account("me", "cn", TZ_A))
        self.b = int(self.store.add_account("family", "global", TZ_B))
        rows_a: list[Any] = []
        rows_b: list[Any] = []
        if history:
            for i in range(1, 131):
                rows_a.append(srow(ago(i), 8000, A_ACTIVE, A_BMR))
                rows_b.append(srow(ago(i), 6000, B_ACTIVE, B_BMR))
        if today:
            rows_a.append(srow(D, *A_TODAY))
            rows_b.append(srow(D, *B_TODAY))
        rows_a.append(profile("MALE", 1990, 175.0 if full_profile else None))
        rows_b.append(profile("FEMALE", 1980, 165.0 if full_profile else None))
        self.store.upsert(self.a, rows_a)
        self.store.upsert(self.b, rows_b)
        self.clock = clock or Clock()
        self._app: Any = None
        self._weighs: dict[int, dict[date, tuple[int, float]]] = {self.a: {}, self.b: {}}

    # ------------------------------------------------------------ 数据
    @property
    def ns(self) -> Any:
        return nutrition_store(self.store)

    def tz(self, acc: int) -> str:
        return TZ_A if acc == self.a else TZ_B

    def stats(self, acc: int, day: date, steps: int | None, active: int | None,
              bmr: int | None) -> None:  # fmt: skip
        self.store.upsert(acc, [srow(day, steps, active, bmr)])

    def exercise(self, acc: int, day: date, kcal: int, name: str = "ex") -> None:
        self.store.upsert(acc, [act(f"{name}-{acc}-{day.isoformat()}", day, self.tz(acc), 9, kcal)])

    def log(self, acc: int, day: date, kcal: float, meal: str = "lunch") -> None:
        self.ns.add_log(acc, day, meal, f"{meal}-{day.isoformat()}", kcal)

    def flag(self, acc: int, day: date) -> None:
        self.ns.set_incomplete(acc, day, True)

    def weigh(self, acc: int, day: date, kg: float, h: int = 7) -> None:
        self.ns.add_weight(acc, morning_utc(day, self.tz(acc), h), kg)
        old = self._weighs[acc].get(day)
        if old is None or h < old[0]:
            self._weighs[acc][day] = (h, kg)

    def selected(self, acc: int | None = None) -> dict[date, float]:
        """每天被选用的称重（当天本地时间最早一条）。"""
        return {d: kg for d, (_, kg) in self._weighs[self.a if acc is None else acc].items()}

    def goal(self, acc: int, target: float | None, rate: float = 0.5, eat_back: int = 50) -> None:
        self.ns.set_goal(acc, target, rate, eat_back_pct=eat_back)

    def enable(
        self,
        acc: int | None = None,
        *,
        start: int = 70,
        end: int = 1,
        intake: float = INTAKE,
        log_days: Iterable[int] | None = None,
        weigh_days: Iterable[int] | None = None,
        weigh_until: int = 0,
        kg0: float = KG0,
        per_day: float = PER_DAY,
    ) -> None:
        """饮食：D − start … D − end 每天 intake（log_days 给出时只记这些 i，外加 D − start）。
        称重：D − start … D − weigh_until 每天（weigh_days 给出时只称这些 i），
        体重 = kg0 + per_day × (start − i)。"""
        acc = self.a if acc is None else acc
        logs = set(range(end, start + 1)) if log_days is None else {start, *log_days}
        for i in sorted(logs, reverse=True):
            self.log(acc, ago(i), intake)
        weighs = range(weigh_until, start + 1) if weigh_days is None else weigh_days
        for i in sorted(set(weighs), reverse=True):
            self.weigh(acc, ago(i), kg0 + per_day * (start - i))

    # ------------------------------------------------------------ 应用
    @property
    def app(self) -> Any:
        if self._app is None:
            add_users(self.store)
            self._app = web_app_module().create_app(self.store, now=self.clock)
        return self._app

    def login(self, username: str, password: str) -> TestClient:
        c = TestClient(self.app)
        r = c.post("/api/login", json={"username": username, "password": password})
        assert r.status_code == 200, r.text
        return c

    def alice(self) -> TestClient:
        return self.login("alice", PW_ALICE)

    def bob(self) -> TestClient:
        return self.login("bob", PW_BOB)


# ---------------------------------------------------------------- report 层读取


def eday(w: SimpleWorld, day: date = D, acc: int | None = None, today: date | None = D) -> Any:
    return report().energy_day(w.store, w.a if acc is None else acc, day, today=today)


def corr(w: SimpleWorld, day: date = D, acc: int | None = None, today: date | None = D) -> dict:
    c = gf(eday(w, day, acc, today), "correction")
    assert isinstance(c, dict), c
    return c


def c_of(w: SimpleWorld, day: date, acc: int | None = None) -> float:
    return float(gf(eday(w, day, acc), "calibration_k"))


def progress(w: SimpleWorld, today: date = D, acc: int | None = None) -> dict[str, Any]:
    wp = report().weight_progress(w.store, w.a if acc is None else acc, today)
    assert isinstance(wp, dict), wp
    return wp


def cal_days(w: SimpleWorld, acc: int | None = None, today: date = D) -> dict[str, dict]:
    """today 所在月和上个月的月历，按日期索引。"""
    out: dict[str, dict] = {}
    first = today.replace(day=1)
    for month in (first - timedelta(days=1), first):
        body = report().deficit_calendar(w.store, w.a if acc is None else acc, month, today)
        out.update({d["day"]: d for d in body["days"]})
    return out


def kcal_points(w: SimpleWorld, start: date, end: date = D, acc: int | None = None) -> dict:
    body = report().kcal_trend(w.store, w.a if acc is None else acc, start, end, D)
    return {p["day"]: p for p in body["points"]}


# ---------------------------------------------------------------- API


def today_body(c: TestClient, day: date | None = None) -> dict[str, Any]:
    r = c.get("/api/today", params={"date": day.isoformat()} if day else {})
    assert r.status_code == 200, r.text
    return dict(r.json())


def api_energy(c: TestClient, day: date | None = None) -> dict[str, Any]:
    e = today_body(c, day)["energy"]
    assert isinstance(e, dict), e
    return e
