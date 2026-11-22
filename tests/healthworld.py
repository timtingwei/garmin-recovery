"""deficit-health PR B 测试用的虚构数据集和参考实现（docs/specs/deficit-health.md「PR B」）。

接口依据「PR B 实现约定（2026-11-23）」：
- garmin_recovery.metrics.health：sleep_enough_score、sleep_regular_score、strain_fit、
  strain_fit_score、equivalent_minutes、volume_score、health_score、load_ratio
- garmin_recovery.report.health：week_health(store, account_id, days, *, base_sleep_hours=7.5)、
  health_trend(store, account_id, start, end, today, *, base_sleep_hours=7.5)、
  load_ratio_for(store, account_id, today)

参考实现里，每天的负荷、建议区间和睡眠需求直接取自已合并的 report.daily.daily_summary
（规格明确要求与它一致），健康分公式则在本文件里独立重写，不调用 metrics.health。

数据集（全部虚构，D = 2026-11-20 周五，时钟 = 上海 12:00 / 伦敦 04:00）：

账号 A "me"（上海，MALE，网页用户 alice）
- D−80 … D：HRV（D−5、D−9 缺失 → 那天没有恢复分、没有建议区间）、静息心率、消耗
- 睡眠：D−40 … D 每晚一条，入睡时间按 ONSETS_A 轮换（有跨午夜的 23:30 / 00:40 等），
  D−4、D−13 没有睡眠；今天 D 的入睡时间是 15:00（若被计入会明显改变规律分）
- 心率采样：D−35 … D−1 里 STRAIN_A 列出的日子（有低、中、高负荷，最近 7 天加量），
  D−2 全天 60 bpm（负荷 0）；今天 D 一整天 180 bpm（若被计入负荷比会明显改变）
- 运动和心率区间：见 acts_a()；D−7 … D−1 按 activity.day 合计等效分钟 137（不到 150，
  volume 不封顶）；其中 "a-edge-in" 的 activity.day 在窗口内，但开始时间
  是窗口前一天的本地晚上；"a-edge-out" 相反；"shared-1" 和 B 同 ID

账号 B "family"（伦敦，FEMALE，网页用户 bob）
- D−80 … D 的 HRV / 静息心率；睡眠只有 D−1、D−2、D−3（< 4 天）；
  心率采样 D−1 … D−6 每天 1 小时 170 bpm（28 天里 < 14 天有负荷 → 负荷比 None）
- 运动 "shared-1"（和 A 同 ID，心率区间数值不同）
"""

from __future__ import annotations

import importlib
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient
from webworld import (
    PW_ALICE,
    PW_BOB,
    TZ_A,
    TZ_B,
    Clock,
    D,
    add_users,
    day_samples,
    local_dt,
    utc_str,
    web_app_module,
)

from garmin_recovery.ingest.parse import (
    ActivityRow,
    HrvRow,
    HrZoneRow,
    ProfileRow,
    SleepRow,
    StatsRow,
)
from garmin_recovery.report.daily import daily_summary
from garmin_recovery.storage.db import Store

BASE = 7.5


def health_mod() -> Any:
    return importlib.import_module("garmin_recovery.metrics.health")


def report_health() -> Any:
    return importlib.import_module("garmin_recovery.report.health")


def ago(i: int) -> date:
    return D - timedelta(days=i)


# ---------------------------------------------------------------- A 的数据

# 入睡时间（本地，醒来那天 d 的前一晚；时 ≥ 12 表示 d−1，时 < 12 表示 d 当天凌晨）
ONSETS_A = [(23, 30), (0, 40), (22, 50), (1, 10), (23, 0), (0, 0), (22, 20)]
SLEEP_H_A = [7.0, 6.0, 8.5, 5.5, 7.5, 6.5, 9.0]
NO_SLEEP_A = {4, 13}
NO_HRV_A = {5, 9}
TODAY_ONSET_A = (15, 0)

# i → 心率块（本地时间）：(开始时, 开始分, 结束时, 结束分, bpm)
STRAIN_A: dict[int, list[tuple[int, int, int, int, int]]] = {
    1: [(7, 0, 9, 0, 175)],
    2: [],  # 全天 60 bpm → 负荷 0
    3: [(7, 0, 8, 40, 172)],
    5: [(7, 0, 8, 30, 170)],
    6: [(7, 0, 8, 30, 170)],
    7: [(6, 0, 10, 0, 180)],
    8: [(7, 0, 7, 50, 160)],
    9: [(7, 0, 8, 0, 165)],
    10: [(7, 0, 7, 30, 140)],
    11: [(18, 0, 19, 0, 155)],
    12: [(7, 0, 7, 20, 150)],
    14: [(7, 0, 7, 40, 145)],
    15: [(7, 0, 8, 0, 150)],
    16: [(18, 0, 18, 30, 140)],
    18: [(7, 0, 7, 30, 150)],
    19: [(7, 0, 8, 0, 160)],
    21: [(7, 0, 7, 30, 135)],
    22: [(7, 0, 7, 45, 150)],
    25: [(7, 0, 7, 30, 140)],
    27: [(18, 0, 19, 0, 150)],
    30: [(7, 0, 8, 0, 170)],  # 超出 28 天窗口
    35: [(7, 0, 9, 0, 175)],
}
TODAY_STRAIN_A = [(0, 0, 23, 58, 180)]


def hrv_a(i: int) -> float | None:
    if i in NO_HRV_A:
        return None
    return float(55 + ((i * 7) % 11) - 5)


def sleep_row(tz: str, wake_day: date, onset: tuple[int, int], hours: float) -> SleepRow:
    h, m = onset
    onset_day = wake_day - timedelta(days=1) if h >= 12 else wake_day
    start = local_dt(tz, onset_day, h, m)
    total = int(round(hours * 3600))
    awake = 600
    end = start + timedelta(seconds=total + awake)
    deep = rem = total // 5
    return SleepRow(wake_day, utc_str(start), utc_str(end), total, deep, total - 2 * deep, rem,
                    awake, 75, 15.0)  # fmt: skip


@dataclass
class ActZ:
    id: str
    day: date  # activity.day
    start_local_day: date  # 开始时间所在的本地日期
    hour: int
    zones: dict[int, float]  # 区 → 秒


def acts_a() -> list[ActZ]:
    return [
        ActZ("a-d1", ago(1), ago(1), 7, {1: 300.0, 2: 600.0, 3: 300.0, 4: 300.0, 5: 60.0}),
        ActZ("a-d3", ago(3), ago(3), 7, {2: 600.0, 3: 1200.0, 4: 300.0}),
        ActZ("a-d5", ago(5), ago(5), 7, {3: 600.0, 4: 300.0}),
        ActZ("shared-1", ago(6), ago(6), 18, {2: 1200.0}),
        # activity.day = D−7（在"最近 7 天"窗口内），开始时间是 D−8 本地 23:00
        ActZ("a-edge-in", ago(7), ago(8), 23, {4: 900.0}),
        # activity.day = D−8（窗口外），开始时间是 D−7 本地 01:00
        ActZ("a-edge-out", ago(8), ago(7), 1, {2: 3600.0, 5: 3600.0}),
        ActZ("a-d10", ago(10), ago(10), 7, {2: 900.0, 3: 900.0}),
        ActZ("a-d12", ago(12), ago(12), 7, {4: 1200.0, 5: 1200.0}),
        ActZ("a-d15", ago(15), ago(15), 7, {2: 2400.0, 3: 1200.0}),
        ActZ("a-today", D, D, 7, {4: 3600.0, 5: 3600.0}),  # 今天：不应计入任何过去的窗口
    ]


def acts_b() -> list[ActZ]:
    return [ActZ("shared-1", ago(2), ago(2), 9, {2: 60.0, 5: 7200.0})]


def activity_rows(tz: str, acts: Sequence[ActZ]) -> list[Any]:
    rows: list[Any] = []
    for a in acts:
        start = local_dt(tz, a.start_local_day, a.hour)
        dur = sum(a.zones.values())
        rows.append(ActivityRow(a.id, a.day, "running", utc_str(start), dur, 140, 175, 300,
                                3.0, 1.0, "dev"))  # fmt: skip
        rows += [HrZoneRow(a.id, z, sec, 100 + 15 * z) for z, sec in a.zones.items()]
    return rows


def build_a(store: Store, account_id: int) -> None:
    rows: list[Any] = []
    for i in range(0, 81):
        day = ago(i)
        h = hrv_a(i)
        if h is not None:
            rows.append(HrvRow(day, h, h, "BALANCED", 45.0, 65.0))
        rows.append(StatsRow(day, 50 + (i * 3) % 5, 30, 90, 20, 8000, 2400, 600, 1800))
    for i in range(1, 41):
        if i in NO_SLEEP_A:
            continue
        rows.append(sleep_row(TZ_A, ago(i), ONSETS_A[i % 7], SLEEP_H_A[i % 7]))
    rows.append(sleep_row(TZ_A, D, TODAY_ONSET_A, 3.0))
    for i, blocks in STRAIN_A.items():
        rows += day_samples(TZ_A, ago(i), blocks)
    rows += day_samples(TZ_A, D, TODAY_STRAIN_A)
    rows += activity_rows(TZ_A, acts_a())
    rows.append(ProfileRow("MALE", 1990, 175.0, 190, "2026-11-01T00:00:00Z"))
    store.upsert(account_id, rows)


def build_b(store: Store, account_id: int) -> None:
    rows: list[Any] = []
    for i in range(0, 81):
        day = ago(i)
        rows.append(HrvRow(day, 90.0 + i % 4, 90.0, "BALANCED", 80.0, 100.0))
        rows.append(StatsRow(day, 62, 40, 80, 10, 5000, 2000, 400, 1600))
    for i in (1, 2, 3):
        rows.append(sleep_row(TZ_B, ago(i), (21, 0), 9.5))
    for i in range(1, 7):
        rows += day_samples(TZ_B, ago(i), [(9, 0, 10, 0, 170)])
    rows += activity_rows(TZ_B, acts_b())
    rows.append(ProfileRow("FEMALE", 1980, 165.0, 185, "2026-11-01T00:00:00Z"))
    store.upsert(account_id, rows)


class HealthWorld:
    """数据集 + 应用（应用在第一次使用时才创建，未实现时是测试失败而不是 fixture 错误）。"""

    def __init__(self, clock: Clock | None = None) -> None:
        self.store = Store(":memory:")
        self.a = int(self.store.add_account("me", "cn", TZ_A))
        self.b = int(self.store.add_account("family", "global", TZ_B))
        build_a(self.store, self.a)
        build_b(self.store, self.b)
        self.clock = clock or Clock()
        self._app: Any = None

    @property
    def app(self) -> Any:
        if self._app is None:
            add_users(self.store)
            self._app = web_app_module().create_app(self.store, now=self.clock)
        return self._app

    def client(self) -> TestClient:
        return TestClient(self.app)

    def login(self, username: str, password: str) -> TestClient:
        c = TestClient(self.app)
        r = c.post("/api/login", json={"username": username, "password": password})
        assert r.status_code == 200, r.text
        return c

    def alice(self) -> TestClient:
        return self.login("alice", PW_ALICE)

    def bob(self) -> TestClient:
        return self.login("bob", PW_BOB)

    def tz(self, account_id: int) -> str:
        return TZ_A if account_id == self.a else TZ_B


# ---------------------------------------------------------------- 独立参考实现


def ref_sleep_enough(pairs: Sequence[tuple[float | None, float | None]]) -> float | None:
    vals = [min(1.0, s / n) for s, n in pairs if s is not None and n is not None]
    if len(vals) < 4:
        return None
    return 30 * sum(vals) / len(vals)


def ref_sleep_regular(onsets: Sequence[float | None]) -> float | None:
    vals = [v for v in onsets if v is not None]
    if len(vals) < 4:
        return None
    sd = statistics.pstdev(vals)
    if sd <= 30:
        return 20.0
    if sd >= 90:
        return 0.0
    return 20 * (90 - sd) / 60


def ref_fit(strain: float | None, target: tuple[float, float] | None) -> float | None:
    if strain is None or target is None:
        return None
    lo, hi = target
    if lo <= strain <= hi:
        return 1.0
    if strain < lo:
        return max(0.0, strain / lo)
    return max(0.5, 1 - (strain - hi) / 6)


def ref_fit_score(fits: Sequence[float | None]) -> float | None:
    vals = [f for f in fits if f is not None]
    return 30 * sum(vals) / len(vals) if vals else None


def ref_equiv_minutes(zone_seconds: Mapping[int, float]) -> float:
    mod = sum(zone_seconds.get(z, 0.0) for z in (2, 3))
    vig = sum(zone_seconds.get(z, 0.0) for z in (4, 5))
    return (mod + 2 * vig) / 60


def ref_volume(minutes: float) -> float:
    return 20 * min(1.0, minutes / 150)


def onset_minutes(start_utc: str, tz: str) -> float:
    """入睡时间 → 距当地 12:00 的分钟数（23:00 → 660，次日 01:00 → 780）。"""
    from datetime import datetime

    loc = datetime.fromisoformat(start_utc.replace("Z", "+00:00")).astimezone(ZoneInfo(tz))
    return float((loc.hour * 60 + loc.minute - 720) % 1440)


@dataclass
class DayRef:
    day: date
    sleep_h: float | None
    need_h: float
    onset: float | None
    strain: float | None
    target: tuple[float, float] | None


def day_ref(store: Store, account_id: int, tz: str, d: date, base: float = BASE) -> DayRef:
    s = daily_summary(store, account_id, d, base_sleep_hours=base)
    prev = daily_summary(store, account_id, d - timedelta(days=1), base_sleep_hours=base)
    onset = None if s.sleep_start_utc is None else onset_minutes(s.sleep_start_utc, tz)
    return DayRef(d, s.sleep_hours, prev.sleep_need_hours, onset, s.strain.score, s.strain_target)


def zone_totals(store: Store, account_id: int, days: Sequence[date]) -> dict[int, float]:
    keys = {d.isoformat() for d in days}
    ids = {a["id"] for a in store.query(account_id, "activity") if a["day"] in keys}
    out: dict[int, float] = {}
    for z in store.query(account_id, "activity_hr_zone"):
        if z["activity_id"] in ids and z["seconds"] is not None:
            out[z["zone"]] = out.get(z["zone"], 0.0) + float(z["seconds"])
    return out


def ref_week(
    store: Store, account_id: int, tz: str, days: Sequence[date], base: float = BASE
) -> dict[str, Any]:
    """未取整的参考值：{sleep_enough, sleep_regular, strain_fit, volume, days_with_sleep,
    days_with_strain}，按规格的数据不足规则置 None。"""
    refs = [day_ref(store, account_id, tz, d, base) for d in days]
    with_sleep = sum(1 for r in refs if r.sleep_h is not None)
    with_strain = sum(1 for r in refs if r.strain is not None)
    out: dict[str, Any] = {"days_with_sleep": with_sleep, "days_with_strain": with_strain}
    if with_sleep < 4:
        out["sleep_enough"] = out["sleep_regular"] = None
    else:
        out["sleep_enough"] = ref_sleep_enough([(r.sleep_h, r.need_h) for r in refs])
        out["sleep_regular"] = ref_sleep_regular([r.onset for r in refs])
    if with_strain < 4:
        out["strain_fit"] = out["volume"] = None
    else:
        out["strain_fit"] = ref_fit_score([ref_fit(r.strain, r.target) for r in refs])
        out["volume"] = ref_volume(ref_equiv_minutes(zone_totals(store, account_id, days)))
    return out


def ref_load_ratio(store: Store, account_id: int, today: date) -> float | None:
    strains = [daily_summary(store, account_id, today - timedelta(days=k)).strain.score
               for k in range(1, 29)]  # fmt: skip
    v7 = [s for s in strains[:7] if s is not None]
    v28 = [s for s in strains if s is not None]
    if len(v28) < 14 or not v7:
        return None
    avg28 = sum(v28) / len(v28)
    if avg28 == 0:
        return None
    return round((sum(v7) / len(v7)) / avg28, 2)
