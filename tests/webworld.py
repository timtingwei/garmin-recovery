"""web 测试共用的虚构数据集和辅助函数（docs/specs/web.md）。

接口约定（Lead 确认，Implementer 照此实现）：
- create_app(store, *, cookie_secure=False, now=None) -> FastAPI（garmin_recovery.web.app）
- UserStore(store).add_user(username, password, account_name, *, display_name=None,
  is_admin=False) -> int / set_password(username, password) / list_users()
- 会话 cookie 名 `session`

数据集（全部虚构）：
- 账号 A "me"（Asia/Shanghai）：D−99 … D 共 100 天日数据，HRV 在 40 天前有一次水平变化
  （旧 ≈ 42，新 ≈ 60），所以区间内每天的滚动基线不同；部分天缺 HRV / 静息心率 / 睡眠；
  6 天有心率采样（其中 D−10 是高负荷日），其他天负荷为 None；约 45 条运动
- 账号 B "family"（Europe/London）：只有 D−9 … D 共 10 天数据（HRV 基线建立中），没有心率采样，
  数值与 A 明显不同；有一条和 A 同 ID 的运动 "shared-1"（kcal 不同）
- 网页用户：alice → A（管理员），bob → B
"""

from __future__ import annotations

import importlib
import math
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from garmin_recovery.ingest.parse import (
    ActivityRow,
    HrSample,
    HrvRow,
    HrZoneRow,
    ProfileRow,
    SleepRow,
    StatsRow,
)
from garmin_recovery.metrics.baseline import baseline
from garmin_recovery.storage.db import Store

TZ_A = "Asia/Shanghai"
TZ_B = "Europe/London"
D = date(2026, 11, 20)
# 上海时间 2026-11-20 12:00，伦敦时间 2026-11-20 04:00
NOW = datetime(2026, 11, 20, 4, 0, tzinfo=UTC)
FMT = "%Y-%m-%dT%H:%M:%SZ"
DAYS_A = 100
DAYS_B = 10

PW_ALICE = "alice-PW-correct-7f3a9c"  # noqa: S105 (fictional)
PW_BOB = "bob-PW-correct-2b8e1d"  # noqa: S105 (fictional)
HRV_SD_FLOOR = 0.05


def web_app_module() -> Any:
    return importlib.import_module("garmin_recovery.web.app")


def users_module() -> Any:
    return importlib.import_module("garmin_recovery.web.users")


def report() -> Any:
    return importlib.import_module("garmin_recovery.report.daily")


def local_dt(tz: str, day: date, h: int = 0, m: int = 0) -> datetime:
    return datetime.combine(day, time(h, m), tzinfo=ZoneInfo(tz)).astimezone(UTC)


def utc_str(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime(FMT)


class Clock:
    """可推进的当前时间（UTC，带时区），注入 create_app(now=...)。"""

    def __init__(self, t: datetime = NOW) -> None:
        self.t = t

    def __call__(self) -> datetime:
        return self.t

    def advance(self, **kw: float) -> None:
        self.t = self.t + timedelta(**kw)


# ---------------------------------------------------------------- A 的数值


def a_hrv(i: int) -> float | None:
    """day = D − i。i % 13 == 6 缺失；i > 40 时水平 ≈ 42，否则 ≈ 60；i=3 很高、i=8 很低。"""
    if i % 13 == 6:
        return None
    if i == 3:
        return 85.0
    if i == 8:
        return 33.0
    wobble = ((i * 7) % 11) - 5
    return float((42 if i > 40 else 60) + wobble)


def a_rhr(i: int) -> int | None:
    if i % 17 == 9:
        return None
    return 50 + (i * 3) % 7


def a_sleep_h(i: int) -> float | None:
    if i % 11 == 5:
        return None
    return [6.0, 6.5, 7.0, 7.5, 8.0][i % 5]


# 心率采样：i -> [(开始时, 开始分, 结束时, 结束分, bpm)]（本地时间），其余时间 60 bpm
A_HR_DAYS: dict[int, list[tuple[int, int, int, int, int]]] = {
    1: [(7, 0, 8, 0, 165)],
    2: [(7, 0, 7, 30, 140)],
    4: [(7, 0, 7, 30, 160), (18, 0, 19, 0, 160)],
    10: [(6, 0, 12, 0, 178)],
    20: [(7, 0, 8, 0, 150)],
    40: [(9, 0, 9, 40, 130)],
}


@dataclass
class Act:
    id: str
    i: int  # day = D − i
    start: datetime
    duration_s: float
    avg_hr: int
    max_hr: int
    kcal: int
    type: str = "running"

    @property
    def day(self) -> date:
        return D - timedelta(days=self.i)


def a_activities() -> list[Act]:
    def at(i: int, h: int, m: int = 0) -> datetime:
        return local_dt(TZ_A, D - timedelta(days=i), h, m)

    acts = [
        Act("a-1", 1, at(1, 7), 3600.0, 155, 175, 600),
        Act("shared-1", 2, at(2, 7), 1800.0, 135, 150, 250),
        Act("a-4am", 4, at(4, 7), 1800.0, 150, 168, 300),
        Act("a-4pm", 4, at(4, 18), 3600.0, 152, 170, 550, "cycling"),
        Act("a-20", 20, at(20, 7), 3600.0, 145, 160, 480),
        Act("a-95", 95, at(95, 7), 1800.0, 140, 158, 280),  # 超出 90 天区间
    ]
    # 30 … 64 天前每天一条短跑（没有心率采样，负荷贡献为 None）
    acts += [Act(f"a-easy-{i}", i, at(i, 6, 30), 1200.0, 130, 145, 150 + i) for i in range(30, 65)]
    return acts


A_ZONES = {"a-1": [(1, 300.0, 98), (2, 900.0, 117), (3, 1200.0, 136), (4, 900.0, 155),
                   (5, 300.0, 174)]}  # fmt: skip


def day_samples(tz: str, day: date, blocks: list[tuple[int, int, int, int, int]]) -> list[Any]:
    """本地日 0:00–23:58 每 2 分钟一个点；最后一个点总是 60 bpm。"""
    out = []
    start = local_dt(tz, day)
    for k in range(720):
        ts = start + timedelta(minutes=2 * k)
        loc = ts.astimezone(ZoneInfo(tz))
        mins = loc.hour * 60 + loc.minute
        bpm = 60
        for h1, m1, h2, m2, b in blocks:
            if h1 * 60 + m1 <= mins < h2 * 60 + m2 and k < 719:
                bpm = b
        out.append(HrSample(utc_str(ts), bpm))
    return out


def sleep_row(tz: str, day: date, hours: float, score: int, resp: float) -> SleepRow:
    total = int(round(hours * 3600))
    start = local_dt(tz, day - timedelta(days=1), 23, 0)
    awake = 600
    end = start + timedelta(seconds=total + awake)
    deep, rem = total // 5, total // 5
    light = total - deep - rem
    return SleepRow(day, utc_str(start), utc_str(end), total, deep, light, rem, awake, score, resp)


@dataclass
class Account:
    id: int
    name: str
    tz: str
    hrv: dict[date, float | None] = field(default_factory=dict)
    rhr: dict[date, int | None] = field(default_factory=dict)
    sleep_h: dict[date, float | None] = field(default_factory=dict)
    kcal: dict[date, int] = field(default_factory=dict)
    acts: list[Act] = field(default_factory=list)


def build_a(store: Store) -> Account:
    acc = Account(int(store.add_account("me", "cn", TZ_A)), "me", TZ_A)
    rows: list[Any] = []
    for i in range(DAYS_A):
        day = D - timedelta(days=i)
        h = a_hrv(i)
        acc.hrv[day] = h
        if h is not None:
            rows.append(HrvRow(day, h, h, "BALANCED", 40.0, 70.0))
        r = a_rhr(i)
        acc.rhr[day] = r
        acc.kcal[day] = 2000 + i
        rows.append(StatsRow(day, r, 30, 90, 20, 8000, 2000 + i, 600, 1400))
        s = a_sleep_h(i)
        acc.sleep_h[day] = s
        if s is not None:
            rows.append(sleep_row(TZ_A, day, s, 70 + i % 20, 15.0 + (i % 2) * 0.2))
    for i, blocks in A_HR_DAYS.items():
        rows += day_samples(TZ_A, D - timedelta(days=i), blocks)
    acc.acts = a_activities()
    for a in acc.acts:
        rows.append(ActivityRow(a.id, a.day, a.type, utc_str(a.start), a.duration_s, a.avg_hr,
                                a.max_hr, a.kcal, 3.2, 1.1, "dev-a"))  # fmt: skip
    for act_id, zones in A_ZONES.items():
        rows += [HrZoneRow(act_id, z, sec, low) for z, sec, low in zones]
    rows.append(ProfileRow("MALE", 1990, 175.0, 190, "2026-11-01T00:00:00Z"))
    store.upsert(acc.id, rows)
    return acc


def build_b(store: Store) -> Account:
    acc = Account(int(store.add_account("family", "global", TZ_B)), "family", TZ_B)
    rows: list[Any] = []
    for i in range(DAYS_B):
        day = D - timedelta(days=i)
        acc.hrv[day] = 95.0 + i
        acc.rhr[day] = 70 + i % 3
        acc.sleep_h[day] = 5.0
        acc.kcal[day] = 3000 + i
        rows.append(HrvRow(day, 95.0 + i, 95.0, "BALANCED", 80.0, 110.0))
        rows.append(StatsRow(day, 70 + i % 3, 40, 80, 10, 5000, 3000 + i, 700, 1500))
        rows.append(sleep_row(TZ_B, day, 5.0, 40, 18.0))
    acc.acts = [
        Act("b-run-1", 1, local_dt(TZ_B, D - timedelta(days=1), 9), 2400.0, 160, 182, 777),
        Act("shared-1", 2, local_dt(TZ_B, D - timedelta(days=2), 9), 1800.0, 165, 185, 999),
    ]
    for a in acc.acts:
        rows.append(ActivityRow(a.id, a.day, "running", utc_str(a.start), a.duration_s, a.avg_hr,
                                a.max_hr, a.kcal, 4.0, 2.0, "dev-b"))  # fmt: skip
    rows.append(HrZoneRow("b-run-1", 5, 2400.0, 175))
    rows.append(ProfileRow("FEMALE", 1980, 165.0, 185, "2026-11-01T00:00:00Z"))
    store.upsert(acc.id, rows)
    return acc


class World:
    """数据集 + 应用。

    用户和应用在第一次使用时才创建：web 模块未实现时测试是失败，而不是 fixture 错误。
    """

    def __init__(self, *, cookie_secure: bool = False, clock: Clock | None = None) -> None:
        self.store, self.a, self.b = make_store()
        self.clock = clock or Clock()
        self.cookie_secure = cookie_secure
        self._app: Any = None

    def ensure(self) -> None:
        """创建网页用户 alice、bob 和应用。"""
        if self._app is None:
            add_users(self.store)
            self._app = web_app_module().create_app(
                self.store, cookie_secure=self.cookie_secure, now=self.clock
            )

    @property
    def app(self) -> Any:
        self.ensure()
        return self._app

    def client(self) -> TestClient:
        return TestClient(self.app)

    def login(self, username: str, password: str) -> TestClient:
        c = self.client()
        r = c.post("/api/login", json={"username": username, "password": password})
        assert r.status_code == 200, r.text
        assert c.cookies.get("session")
        return c

    def alice(self) -> TestClient:
        return self.login("alice", PW_ALICE)

    def bob(self) -> TestClient:
        return self.login("bob", PW_BOB)


def make_store() -> tuple[Store, Account, Account]:
    store = Store(":memory:")
    return store, build_a(store), build_b(store)


def add_users(store: Store) -> None:
    us = users_module().UserStore(store)
    us.add_user("alice", PW_ALICE, "me", display_name="Alice", is_admin=True)
    us.add_user("bob", PW_BOB, "family")


def make_world(*, cookie_secure: bool = False, clock: Clock | None = None) -> World:
    return World(cookie_secure=cookie_secure, clock=clock)


# ---------------------------------------------------------------- 期望值


def window(today: date, days: int) -> list[date]:
    return [today - timedelta(days=k) for k in range(days - 1, -1, -1)]


def hrv_baseline(acc: Account, day: date) -> Any:
    """day 自己的滚动基线：之前 30 天（不含当天）的 ln HRV，样本标准差，下限 0.05，≥ 14 天。"""
    hist = [acc.hrv.get(day - timedelta(days=k)) for k in range(1, 31)]
    return baseline(hist, log=True, sd_floor=HRV_SD_FLOOR)


def below_baseline(acc: Account, days: list[date]) -> tuple[int, int]:
    """(低于基线天数, 参与判断天数)：逐日用当天自己的基线；HRV 或基线为 None 的天不计入。"""
    below = judged = 0
    for d in days:
        v, bl = acc.hrv.get(d), hrv_baseline(acc, d)
        if v is None or bl is None:
            continue
        judged += 1
        if v < math.exp(bl.mean - bl.sd):
            below += 1
    return below, judged


def present(values: list[Any]) -> list[Any]:
    return [v for v in values if v is not None]


def mean(values: list[Any]) -> float | None:
    vs = present(values)
    return sum(vs) / len(vs) if vs else None
