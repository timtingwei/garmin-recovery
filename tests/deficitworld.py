"""deficit-health PR A 测试用的虚构数据集和参考实现（docs/specs/deficit-health.md「PR A」）。

接口依据「PR A 实现约定（2026-11-22）」：
- metrics.energy：target_deficit、walk_equivalent、eta_days（suggested_intake、projected_burn 已被
  deficit-unify 删除）
- report.energy：EnergyDay 新字段、weight_progress(store, account_id, today)、
  eta_trend(store, account_id, start, end)
- NutritionStore.get_goal / set_goal(…, eat_back_pct=None)

数据集（全部虚构，D = 2026-11-20，时钟 = 上海 12:00 / 伦敦 04:00）：

账号 A "me"（上海，MALE，网页用户 alice）
- daily_stats：D−130 … D−1 全天消耗 2500，步数 8000、活动消耗 600（Garmin bmr 1900）；
  D−10 步数为空（deficit-streak 0.3：没有消耗数据；每步消耗也跳过这天，活动消耗写成 9999
  以便发现没跳过）；D−15 步数 1（超出 14 天窗口）；今天截至目前消耗 1200、步数 2000、活动 100
- 资料没有身高（deficit-streak 0.2：退回用 Garmin 基础代谢，S' = 活动 + Garmin bmr = 全天消耗，
  这样本文件的减重进度 / 吃回用例不受公式基础代谢影响；公式基础代谢见 tests/streakworld.py）
- 运动：D−1 两条（400 + 200）、D−5 一条 700、D−10 一条 300（这天没有消耗数据，不计入 Ē）、
  D−15 一条 5000（超出窗口）；今天三条：本地 07:00（UTC 前一天 23:00）300、18:00 200、
  一条 kcal 为空
  → B = 2500，Ē = 1300 ÷ 13 = 100，E = 500，E − Ē = 400，每步消耗 = 7800 ÷ 104000 = 0.075
  → deficit-unify 1.1 / 2：今天 Ĉ = 1900 + 0 + (800 ÷ 1900) × 6600 ÷ 13 + 500 ≈ 2613.77，
    额度 round(Ĉ − 550 − 0.5 × 400) = 1864（见 tests/unifyworld.py）
- 没有饮食记录时校准系数 k = 1

账号 B "family"（伦敦，FEMALE，网页用户 bob）
- daily_stats：D−130 … D−1 消耗 2000、步数 5000、活动 450；今天 500；资料没有身高
- 运动：今天一条和 A 同 ID 的 "x-today-1"（900 kcal）；过去没有运动
  → B = 2000，Ē = 0，E = 900，每步消耗 0.09；今天 Ĉ = 1550 + (1100 ÷ 1550) × 450 + 900 ≈ 2769.35
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from datetime import date, timedelta
from typing import Any

from fastapi.testclient import TestClient
from nutritionworld import linear_weights, morning_utc, nutrition_store
from webworld import (
    PW_ALICE,
    PW_BOB,
    TZ_A,
    TZ_B,
    Clock,
    D,
    add_users,
    local_dt,
    utc_str,
    web_app_module,
)

from garmin_recovery.ingest.parse import ActivityRow, ProfileRow, StatsRow
from garmin_recovery.storage.db import Store

KCAL_PER_KG = 7700
TARGET_D = 550.0  # 0.5 kg/周

# A 的能量数据
A_B = 2500.0
A_EBAR = 100.0
A_E = 500.0
A_X = 400.0
A_PER_STEP = 0.075
A_BURN_TODAY = 1200
A_NO_BURN_DAY = D - timedelta(days=10)
# B 的能量数据
B_B = 2000.0
B_E = 900.0
B_PER_STEP = 0.09
B_BURN_TODAY = 500


def stats(
    day: date, total: int | None, steps: int | None = 8000, active: int | None = 600
) -> StatsRow:
    bmr = None if total is None or active is None else total - active
    return StatsRow(day, 55, 30, 90, 20, steps, total, active, bmr)


def act(act_id: str, day: date, tz: str, h: int, kcal: int | None) -> ActivityRow:
    return ActivityRow(act_id, day, "running", utc_str(local_dt(tz, day, h)), 1800.0, 140, 160,
                       kcal, 3.0, 1.0, "dev")  # fmt: skip


def ago(i: int) -> date:
    return D - timedelta(days=i)


def build_energy_a(store: Store, a: int) -> None:
    rows: list[Any] = [stats(ago(i), 2500) for i in range(1, 131) if i != 10]
    rows.append(stats(ago(10), 2500, steps=None, active=9999))
    rows.append(stats(ago(15), 2500, steps=1, active=600))
    rows.append(stats(D, A_BURN_TODAY, steps=2000, active=100))
    rows += [
        act("a-d1-am", ago(1), TZ_A, 7, 400),
        act("a-d1-pm", ago(1), TZ_A, 18, 200),
        act("a-d5", ago(5), TZ_A, 7, 700),
        act("a-d10", ago(10), TZ_A, 7, 300),
        act("a-d15", ago(15), TZ_A, 7, 5000),
        act("x-today-1", D, TZ_A, 7, 300),  # 上海 07:00 = UTC 前一天 23:00
        act("a-today-2", D, TZ_A, 18, 200),
        act("a-today-3", D, TZ_A, 11, None),
        ProfileRow("MALE", 1990, None, 190, "2026-11-01T00:00:00Z"),
    ]
    store.upsert(a, rows)


def build_energy_b(store: Store, b: int) -> None:
    rows: list[Any] = [stats(ago(i), 2000, steps=5000, active=450) for i in range(1, 131)]
    rows.append(stats(D, B_BURN_TODAY, steps=1000, active=50))
    rows.append(act("x-today-1", D, TZ_B, 3, 900))
    rows.append(ProfileRow("FEMALE", 1980, None, 185, "2026-11-01T00:00:00Z"))
    store.upsert(b, rows)


class DeficitWorld:
    """数据集 + 应用（应用在第一次使用时才创建，未实现时是测试失败而不是 fixture 错误）。"""

    def __init__(self, clock: Clock | None = None, *, energy: bool = True) -> None:
        self.store = Store(":memory:")
        self.a = int(self.store.add_account("me", "cn", TZ_A))
        self.b = int(self.store.add_account("family", "global", TZ_B))
        if energy:
            build_energy_a(self.store, self.a)
            build_energy_b(self.store, self.b)
        self.clock = clock or Clock()
        self._app: Any = None

    @property
    def ns(self) -> Any:
        return nutrition_store(self.store)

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


# ---------------------------------------------------------------- 减重进度数据


# 账号 A 的完整日：i（D − i）→ 摄入；消耗 2500 → 缺口合计 5000，平均 500
PROGRESS_INTAKES: dict[int, float] = {
    2: 2100.0, 3: 1900.0, 5: 2200.0, 6: 1800.0, 8: 2000.0,
    9: 2300.0, 11: 1700.0, 14: 2000.0, 20: 2100.0, 25: 1900.0,
}  # fmt: skip
TREND = 75.0
TARGET = 70.3


def flat_weights(ns: Any, account_id: int, tz: str, first: int = 60, kg: float = TREND) -> None:
    """D − first … D 每天本地 07:00 称重 kg（趋势恒为 kg）。"""
    for i in range(first, -1, -1):
        ns.add_weight(account_id, morning_utc(ago(i), tz), kg)


def log_intakes(ns: Any, account_id: int, intakes: dict[int, float]) -> None:
    for i, kcal in intakes.items():
        ns.add_log(account_id, ago(i), "lunch", f"meal-{i}", kcal)


def setup_progress(dw: DeficitWorld, intakes: dict[int, float] | None = None) -> dict[int, float]:
    """A：目标 70.3 kg、0.5 kg/周，体重恒 75，完整日见 PROGRESS_INTAKES。

    另外加入不应计入的干扰：今天摄入 100（今天不计入）；D−10 摄入 0（没有消耗数据）；
    D−12 摄入 500 但标记"没记全"。返回参与计算的完整日 {i: 摄入}。
    """
    ns = dw.ns
    complete = dict(PROGRESS_INTAKES if intakes is None else intakes)
    flat_weights(ns, dw.a, TZ_A)
    log_intakes(ns, dw.a, complete)
    log_intakes(ns, dw.a, {0: 100.0, 10: 0.0, 12: 500.0})
    ns.set_incomplete(dw.a, ago(12), True)
    ns.set_goal(dw.a, TARGET, 0.5)
    return complete


ETA_HALF_LIFE = 7  # docs/specs/weight-fix.md 6.1


def eta_weight(age: int) -> float:
    """加权平均缺口的权重 w(d) = 0.5 ^ (age / 7)，age = today − d（昨天 age = 1）。"""
    return float(0.5 ** (age / ETA_HALF_LIFE))


def ref_avg(
    complete: dict[int, float],
    today_i: int,
    burn: float = A_B,
    no_burn: Iterable[int] = (10,),
) -> float | None:
    """参考实现（k = 1，weight-fix 6.1）：today = D − today_i，窗口 today−30 … today−1 里有消耗
    数据的完整日的加权平均缺口 A = Σ w × 缺口 ÷ Σ w；没有这样的日子 → None。"""
    skip = set(no_burn)
    pairs = [
        (i - today_i, burn - kcal)
        for i, kcal in complete.items()
        if today_i + 1 <= i <= today_i + 30 and i not in skip
    ]
    if not pairs:
        return None
    total = sum(eta_weight(age) for age, _ in pairs)
    return sum(eta_weight(age) * d for age, d in pairs) / total


def ref_days(
    complete: dict[int, float],
    today_i: int,
    burn: float = A_B,
    no_burn: Iterable[int] = (10,),
    remaining: float = TREND - TARGET,
) -> int | None:
    """参考实现（k = 1）：today = D − today_i，天数 = ceil(剩余 × 7700 ÷ A)，A 见 ref_avg。

    weight-fix 6.1 起 A 由 30 天等权平均改为半衰期 7 天的加权平均。"""
    skip = set(no_burn)
    n = sum(1 for i in complete if today_i + 1 <= i <= today_i + 30 and i not in skip)
    if remaining <= 0:
        return 0
    if n < 7:
        return None
    avg = ref_avg(complete, today_i, burn, no_burn)
    if avg is None or avg <= 0:
        return None
    return math.ceil(round(remaining * KCAL_PER_KG / avg, 9))


def linear_burn_world() -> DeficitWorld:
    """校准系数 k ≠ 1 的数据集（只有 A）：Garmin 消耗每天 2400，D−80 … D−1 每天摄入 2000，
    体重每天下降 500 ÷ 7700 kg → 实际消耗 2500，k ≈ 2500 ÷ 2400 ≈ 1.042。今天截至目前 1000。
    资料没有身高：S' = Garmin 全天消耗 2400（见 deficit-streak 0.2）。"""
    w = DeficitWorld(energy=False)
    rows: list[Any] = [stats(ago(i), 2400) for i in range(1, 101)]
    rows.append(stats(D, 1000))
    rows.append(ProfileRow("MALE", 1990, None, 190, "2026-11-01T00:00:00Z"))
    w.store.upsert(w.a, rows)
    ns = w.ns
    linear_weights(ns, w.a, ago(80), D, 90.0, -500 / KCAL_PER_KG)
    log_intakes(ns, w.a, {i: 2000.0 for i in range(1, 81)})
    return w
