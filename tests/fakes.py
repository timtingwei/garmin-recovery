"""测试用的假 DataSource 和假 sleep（不访问网络）。

本文件不导入 garmin_recovery，任何异常都由测试通过 `fail` 钩子注入。
"""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

FIXTURES = Path(__file__).parent / "fixtures"
FIXTURE_DAY = date(2026, 11, 20)  # fixture JSON 对应的 calendarDate
DAY_MS = 86_400_000
DAILY_KINDS = ("hrv", "stats", "sleep", "heart_rates", "nutrition")


def load(name: str) -> Any:
    """读取 tests/fixtures/<name>.json（返回新的副本，可以随意修改）。"""
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def daily_payload(kind: str, day: date, bump: int = 0) -> Any:
    """生成某一天的原始每日 JSON：以 fixture 为模板，把日期和毫秒时间戳平移到 `day`。

    bump 会加到几个关键数值上，用来模拟"Garmin 补数据/数值更新"。
    """
    raw = load(kind)
    shift = (day - FIXTURE_DAY).days * DAY_MS
    iso = day.isoformat()
    if kind == "hrv":
        raw["hrvSummary"]["calendarDate"] = iso
        raw["hrvSummary"]["lastNightAvg"] += bump
    elif kind == "stats":
        raw["calendarDate"] = iso
        raw["restingHeartRate"] += bump
        raw["totalSteps"] += bump * 100
    elif kind == "sleep":
        dto = raw["dailySleepDTO"]
        dto["calendarDate"] = iso
        for k in (
            "sleepStartTimestampGMT",
            "sleepEndTimestampGMT",
            "sleepStartTimestampLocal",
            "sleepEndTimestampLocal",
        ):
            dto[k] += shift
        dto["sleepScores"]["overall"]["value"] += bump
    elif kind == "heart_rates":
        raw["calendarDate"] = iso
        raw["heartRateValues"] = [
            [ts + shift, None if bpm is None else bpm + bump] for ts, bpm in raw["heartRateValues"]
        ]
    elif kind == "nutrition":
        raw["mealDate"] = iso
    return raw


class FakeSource:
    """实现规格里的 DataSource 协议，记录每一次调用。

    - calls: [(方法名, 参数元组), ...]
    - events: 与 FakeSleep 共享的事件序列，元素是 ("call", 方法名, 参数) 或 ("sleep", 秒)
    - fail(method, args) 返回一个异常实例时，该次调用抛出它（在记录调用之后）
    - daily(kind, day) 返回当天原始 JSON；默认 daily_payload(kind, day, bump)
    """

    def __init__(
        self,
        *,
        bump: int = 0,
        events: list[tuple[Any, ...]] | None = None,
        fail: Callable[[str, tuple[Any, ...]], BaseException | None] | None = None,
        daily: Callable[[str, date], Any] | None = None,
        activities: list[dict[str, Any]] | None = None,
    ) -> None:
        self.bump = bump
        self.events: list[tuple[Any, ...]] = events if events is not None else []
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.fail = fail
        self.daily = daily or (lambda kind, day: daily_payload(kind, day, self.bump))
        self.activities = activities if activities is not None else load("activities")

    def _call(self, name: str, *args: Any) -> None:
        self.calls.append((name, args))
        self.events.append(("call", name, args))
        if self.fail is not None:
            err = self.fail(name, args)
            if err is not None:
                raise err

    # --- DataSource 协议 ---
    def fetch_daily(self, kind: str, day: date) -> Any:
        self._call("fetch_daily", kind, day)
        return self.daily(kind, day)

    def fetch_activities(self, start: date, end: date) -> list[dict[str, Any]]:
        self._call("fetch_activities", start, end)
        return [
            copy.deepcopy(a)
            for a in self.activities
            if start <= date.fromisoformat(a["startTimeGMT"][:10]) <= end
        ]

    def fetch_activity_zones(self, activity_id: str) -> Any:
        self._call("fetch_activity_zones", activity_id)
        return load("activity_hr_zones")

    def fetch_weigh_ins(self, start: date, end: date) -> Any:
        self._call("fetch_weigh_ins", start, end)
        return load("weigh_ins")

    def fetch_profile(self) -> Any:
        self._call("fetch_profile")
        return load("profile")

    def fetch_devices(self) -> Any:
        self._call("fetch_devices")
        return load("devices")

    # --- 便于断言的辅助方法 ---
    def calls_of(self, name: str) -> list[tuple[Any, ...]]:
        return [args for n, args in self.calls if n == name]

    def daily_requests(self) -> set[tuple[str, date]]:
        return {(kind, day) for kind, day in self.calls_of("fetch_daily")}


class FakeSleep:
    """可注入 sync 的假 sleep：只记录秒数，不真的等待。"""

    def __init__(self, events: list[tuple[Any, ...]] | None = None) -> None:
        self.events: list[tuple[Any, ...]] = events if events is not None else []
        self.calls: list[float] = []

    def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)
        self.events.append(("sleep", seconds))


def source_and_sleep(**kwargs: Any) -> tuple[FakeSource, FakeSleep]:
    """创建共享同一事件序列的 FakeSource 和 FakeSleep。"""
    events: list[tuple[Any, ...]] = []
    return FakeSource(events=events, **kwargs), FakeSleep(events)
