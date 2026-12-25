"""deficit-streak PR A 测试用的虚构数据集（docs/specs/deficit-streak.md 第 0–2 节）。

公开接口（规格 0.4、1.5、2.1、2.2）：
- garmin_recovery.metrics.energy：bmr_mifflin、day_fraction、adjusted_burn、
  streak、best_streak（接受 "pending"）、walk_equivalent；deficit-unify 起 projected_burn、
  daily_budget、
  deficit_met 被 projected_burn_today、budget、deficit 取代（见 tests/unifyworld.py）
- /api/today：energy 新增 bmr_kcal、bmr_source、streak{current, yesterday_met, best}；
  recovery 新增 hrv_nights
- GET /api/deficit/calendar?month=YYYY-MM

数据集（全部虚构，D = 2026-11-20，时钟 = 上海 12:00 / 伦敦 04:00）。
澄清 1（2026-12-20）：退回 Garmin 基础代谢时 S' = active + b_ref × f，bmr_kcal = round(b_ref)；
澄清 2：energy.burn_kcal 与 kcal 趋势的消耗 = round(S')。

账号 A "me"（上海，MALE，1990 年生，175 cm，网页用户 alice）
- D−130 … D−1：步数 8000、活动消耗 500、Garmin bmr 1800（全天 2300）；每天一条 200 kcal 的运动
- 今天 D：步数 3000、活动 100、Garmin bmr 900（f = 0.5）；今天没有运动
- 默认没有称重 → bmr_source = garmin，过去 S' = 2300
  → B = 2300、Ē = 200、E = 0、k = 1、r = 0.5；每步消耗 = 500 ÷ 8000 = 0.0625
  → deficit-unify（docs/specs/deficit-unify.md 1.1、2）：今天 S' = 1000、M = 1800、f = 0.5，
    Ā = 2300 − 1800 − 200 = 300，a = 100 → Ĉ = 1800 + 100 + 150 = 2050；
    E ≤ Ē → 额度 round(2050 − 550)
    = 1500（= 男性下限，不算触发）
  → 过去的日子 C = k × S' = 2300（与 r 无关）
- a_formula()：D−60 … D 每天称重 80 kg → F = 800 + 1093.75 − 180 + 5 = 1718.75，
  过去 S' = 2218.75，今天 Ĉ = 1718.75 + 100 + 150 = 1968.75，bmr_kcal = 1719

账号 B "family"（伦敦，FEMALE，1980 年生，165 cm，网页用户 bob）
- D−130 … D−1：步数 6000、活动 300、Garmin bmr 1300；没有运动（Ē = E = 0）
- 今天 D：步数 500、活动 20、Garmin bmr 100
- D−60 … D−1 每天称重 60 kg → F = 600 + 1031.25 − 230 − 161 = 1240.25，过去 S' = 1540.25，
  bmr_source = formula，bmr_kcal = 1240
"""

from __future__ import annotations

import importlib
from collections.abc import Iterable
from datetime import date, timedelta
from typing import Any

from deficitworld import act
from fastapi.testclient import TestClient
from nutritionworld import morning_utc, nutrition_store
from webworld import (
    PW_ALICE,
    PW_BOB,
    TZ_A,
    TZ_B,
    Clock,
    D,
    add_users,
    web_app_module,
)

from garmin_recovery.ingest.parse import HrvRow, ProfileRow, StatsRow
from garmin_recovery.storage.db import Store

TARGET_D = 550.0  # 0.5 kg/周

# A
A_S = 2300.0  # 过去日子的 S'（Garmin 口径）
A_EBAR = 200.0
A_C_TODAY = 2050.0  # deficit-unify：今天的 Ĉ（原 P = 2200）
A_BUDGET = 1500  # round(2050 − 550)（原 1650）
A_PER_STEP = 0.0625
A_F = 1718.75  # 称重 80 kg 时的公式基础代谢
A_S_FORMULA = 500 + A_F  # 2218.75
A_C_TODAY_FORMULA = A_F + 100 + 0.5 * 300  # 1968.75（原 P = 2118.75）
# B
B_F = 1240.25
B_S = 300 + B_F  # 1540.25


def metrics() -> Any:
    return importlib.import_module("garmin_recovery.metrics.energy")


def ago(i: int) -> date:
    return D - timedelta(days=i)


def srow(
    day: date, steps: int | None, active: int | None, bmr: int | None, total: int | None = None
) -> StatsRow:
    """daily_stats 一行；total 缺省为 active + bmr（任一为 None 时为 None）。"""
    if total is None and active is not None and bmr is not None:
        total = active + bmr
    return StatsRow(day, 55, 30, 90, 20, steps, total, active, bmr)


def profile(sex: str, birth: int | None, height: float | None) -> ProfileRow:
    return ProfileRow(sex, birth, height, 190, "2026-11-01T00:00:00Z")


def build_a(store: Store, a: int, *, history: bool = True, today: bool = True) -> None:
    rows: list[Any] = []
    if history:
        for i in range(1, 131):
            rows.append(srow(ago(i), 8000, 500, 1800))
            rows.append(act(f"a-ex-{i}", ago(i), TZ_A, 7, 200))
    if today:
        rows.append(srow(D, 3000, 100, 900))
    rows.append(profile("MALE", 1990, 175.0))
    store.upsert(a, rows)


def build_b(store: Store, b: int) -> None:
    rows: list[Any] = [srow(ago(i), 6000, 300, 1300) for i in range(1, 131)]
    rows.append(srow(D, 500, 20, 100))
    rows.append(profile("FEMALE", 1980, 165.0))
    store.upsert(b, rows)
    ns = nutrition_store(store)
    for i in range(60, 0, -1):
        ns.add_weight(b, morning_utc(ago(i), TZ_B), 60.0)


class StreakWorld:
    """数据集 + 应用（应用在第一次使用时才创建，未实现时是测试失败而不是 fixture 错误）。"""

    def __init__(
        self, clock: Clock | None = None, *, a_history: bool = True, a_today: bool = True
    ) -> None:
        self.store = Store(":memory:")
        self.a = int(self.store.add_account("me", "cn", TZ_A))
        self.b = int(self.store.add_account("family", "global", TZ_B))
        build_a(self.store, self.a, history=a_history, today=a_today)
        build_b(self.store, self.b)
        self.clock = clock or Clock()
        self._app: Any = None

    # ------------------------------------------------------------ 数据
    @property
    def ns(self) -> Any:
        return nutrition_store(self.store)

    def stats(self, acc: int, day: date, steps: int | None, active: int | None,
              bmr: int | None, total: int | None = None) -> None:  # fmt: skip
        self.store.upsert(acc, [srow(day, steps, active, bmr, total)])

    def logs(self, acc: int, intakes: dict[int, float]) -> None:
        """i（D − i）→ 当天一条午餐。"""
        for i, kcal in intakes.items():
            self.ns.add_log(acc, ago(i), "lunch", f"meal-{i}", kcal)

    def flag(self, acc: int, days: Iterable[int]) -> None:
        for i in days:
            self.ns.set_incomplete(acc, ago(i), True)

    def weights(self, acc: int, tz: str, first: int, last: int, kg: float) -> None:
        """D − first … D − last 每天本地 07:00 称重 kg。"""
        for i in range(first, last - 1, -1):
            self.ns.add_weight(acc, morning_utc(ago(i), tz), kg)

    def a_formula(self) -> None:
        """A：D−60 … D 每天称重 80 kg → 公式基础代谢 1718.75。"""
        self.weights(self.a, TZ_A, 60, 0, 80.0)

    def hrv(self, acc: int, values: dict[int, float]) -> None:
        self.store.upsert(
            acc, [HrvRow(ago(i), v, v, "BALANCED", 40.0, 70.0) for i, v in values.items()]
        )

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


def today_body(c: TestClient, day: date | None = None) -> dict[str, Any]:
    r = c.get("/api/today", params={"date": day.isoformat()} if day else {})
    assert r.status_code == 200, r.text
    return dict(r.json())


def energy(c: TestClient, day: date | None = None) -> dict[str, Any]:
    e = today_body(c, day)["energy"]
    assert isinstance(e, dict), e
    return e


def calendar(c: TestClient, month: str | None = None) -> dict[str, Any]:
    r = c.get("/api/deficit/calendar", params={"month": month} if month else {})
    assert r.status_code == 200, r.text
    return dict(r.json())


# ---------------------------------------------------------------- 连续达成 / 月历数据（A）

# i（D − i）→ 摄入；A 过去日子 C = 2300，D = 550，0.7 × D = 385
STREAK_A: dict[int, float] = {
    1: 1700.0,   # 11-19 缺口 600 met
    2: 1750.0,   # 11-18 缺口 550 met（正好等于 D）
    3: 1000.0,   # 11-17 步数为空 → P None → no_data（跳过）
    4: 1600.0,   # 11-16 缺口 700 met
    5: 1900.0,   # 11-15 缺口 400 near
    6: 1500.0, 7: 1500.0, 8: 1500.0, 9: 1500.0, 10: 1500.0,  # 11-14 … 11-10 met ×5
    11: 1000.0,  # 11-09 标了没记全 → incomplete
    12: 1500.0, 13: 1500.0, 14: 1500.0,  # 11-08 … 11-06 met ×3
    # 15（11-05）没有饮食记录 → incomplete
    16: 1916.0,  # 11-04 缺口 384 missed（< 385）
    17: 1915.0,  # 11-03 缺口 385 near（正好 0.7 × D）
    # 18、19（11-02、11-01）没有饮食记录
    0: 500.0,    # 今天
}  # fmt: skip
NO_STEPS_A = 3
FLAGGED_A = 11


def setup_streak_a(w: StreakWorld) -> None:
    w.ns.set_goal(w.a, None, 0.5)
    w.stats(w.a, ago(NO_STEPS_A), None, 500, 1800)
    w.logs(w.a, STREAK_A)
    w.flag(w.a, [FLAGGED_A])


# B：过去 C = 1540.25，目标 0.25 kg/周 → D = 275，0.7 × D = 192.5
STREAK_B: dict[int, float] = {1: 1200.0, 2: 1300.0, 3: 1200.0, 4: 1200.0}
B_TARGET_D = 275.0


def setup_streak_b(w: StreakWorld) -> None:
    w.ns.set_goal(w.b, None, 0.25)
    w.logs(w.b, STREAK_B)
