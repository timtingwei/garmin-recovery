"""规格 docs/specs/metrics.md「审查修复第 1 轮」（Codex 在 PR #7 提出）的回归测试。

1. 跨午夜的运动：某天负荷的拆分使用与该天（账号时区 0:00–24:00）有时间重叠的所有运动；
   daily_summary.activities 仍只列出当天开始的运动。

数据设计（上海和 UTC 两种账号时区各跑一遍）：
- D−1..D+2 每个本地日 0:00–23:58 每 2 分钟一个点，默认 60 bpm（低于阈值），最后一个点 23:58 总是 60
- 静息心率 50，profile 最大心率 190 -> 150 bpm 的 HRr ≈ 0.71，120 bpm 的 HRr = 0.50，都高于阈值
- 跨午夜运动 act-x：D 日 23:30 开始，持续 2 小时（到 D+1 日 01:30），期间 150 bpm
- D+1 日 18:00–18:30 有一段 120 bpm 的非运动活动，让日常部分 > 0
- 不相关的运动：D−1 日 10:00–11:00、D+2 日 10:00–11:00，期间 150 bpm
"""

from __future__ import annotations

import importlib
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from garmin_recovery.ingest.parse import ActivityRow, HrSample, ProfileRow, StatsRow
from garmin_recovery.storage.db import Store

D = date(2026, 11, 20)
D1 = D + timedelta(days=1)
FMT = "%Y-%m-%dT%H:%M:%SZ"
REST, MAX_HR = 50, 190
CROSS_ID, PREV_ID, NEXT_ID = "act-x", "act-prev", "act-next"


def daily() -> Any:
    return importlib.import_module("garmin_recovery.report.daily")


def strain_fn() -> Any:
    return importlib.import_module("garmin_recovery.metrics.strain").strain


def local_dt(zone: ZoneInfo, day: date, h: int = 0, m: int = 0) -> datetime:
    return datetime.combine(day, time(h, m), tzinfo=zone).astimezone(UTC)


def utc_str(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime(FMT)


def day_samples(
    zone: ZoneInfo, day: date, blocks: list[tuple[int, int, int, int, int]]
) -> list[tuple[datetime, int]]:
    """与 test_report_daily.day_samples 相同，但时区可选。最后一个点 23:58 总是 60 bpm。"""
    out: list[tuple[datetime, int]] = []
    start = local_dt(zone, day)
    for i in range(720):
        ts = start + timedelta(minutes=2 * i)
        loc = ts.astimezone(zone)
        mins = loc.hour * 60 + loc.minute
        bpm = 60
        for h1, m1, h2, m2, b in blocks:
            if h1 * 60 + m1 <= mins < h2 * 60 + m2 and i < 719:
                bpm = b
        out.append((ts, bpm))
    return out


class CrossMidnight:
    def __init__(self, tz: str) -> None:
        self.zone = ZoneInfo(tz)
        self.store = Store(":memory:")
        self.id = int(self.store.add_account("me", "cn", tz))
        z = self.zone
        self.cross_start = local_dt(z, D, 23, 30)
        self.prev_start = local_dt(z, D - timedelta(days=1), 10, 0)
        self.next_start = local_dt(z, D + timedelta(days=2), 10, 0)
        self.samples = {
            D - timedelta(days=1): day_samples(z, D - timedelta(days=1), [(10, 0, 11, 0, 150)]),
            D: day_samples(z, D, [(23, 30, 24, 0, 150)]),
            D1: day_samples(z, D1, [(0, 0, 1, 30, 150), (18, 0, 18, 30, 120)]),
            D + timedelta(days=2): day_samples(z, D + timedelta(days=2), [(10, 0, 11, 0, 150)]),
        }
        rows: list[Any] = [ProfileRow("MALE", 1990, 175.0, MAX_HR, "2026-11-20T00:00:00Z")]
        for day, smp in self.samples.items():
            rows.append(StatsRow(day, REST, None, None, None, None, None, None, None))
            rows += [HrSample(utc_str(ts), bpm) for ts, bpm in smp]
        rows += [
            ActivityRow(CROSS_ID, D, "running", utc_str(self.cross_start), 7200.0, 150, 160,
                        800, 3.5, 1.0, "dev"),
            ActivityRow(PREV_ID, D - timedelta(days=1), "running", utc_str(self.prev_start),
                        3600.0, 150, 160, 400, 3.0, 0.5, "dev"),
            ActivityRow(NEXT_ID, D + timedelta(days=2), "running", utc_str(self.next_start),
                        3600.0, 150, 160, 400, 3.0, 0.5, "dev"),
        ]  # fmt: skip
        self.store.upsert(self.id, rows)

    def summary(self, day: date) -> Any:
        return daily().daily_summary(self.store, self.id, day)

    def expected(self, day: date, acts: list[tuple[str, datetime, float]]) -> Any:
        return strain_fn()(self.samples[day], float(REST), MAX_HR, "MALE", acts)


@pytest.fixture(params=["Asia/Shanghai", "UTC"])
def cm(request: pytest.FixtureRequest) -> CrossMidnight:
    return CrossMidnight(request.param)


def test_cross_midnight_activity_counts_on_next_day(cm: CrossMidnight) -> None:
    s = cm.summary(D1).strain
    assert s.score is not None and s.score > 0
    assert CROSS_ID in s.activity_scores
    assert s.activity_scores[CROSS_ID] > 0
    assert s.other_score is not None and s.other_score > 0  # 18:00 的 120 bpm
    assert abs(sum(s.activity_scores.values()) + s.other_score - s.score) <= 0.1


def test_cross_midnight_next_day_matches_pure_function(cm: CrossMidnight) -> None:
    s = cm.summary(D1).strain
    exp = cm.expected(D1, [(CROSS_ID, cm.cross_start, 7200.0)])
    assert s.score == pytest.approx(exp.score)
    assert s.trimp == pytest.approx(exp.trimp)
    assert s.activity_scores[CROSS_ID] == pytest.approx(exp.activity_scores[CROSS_ID])
    assert s.other_score == pytest.approx(exp.other_score)


def test_cross_midnight_activity_counts_on_start_day(cm: CrossMidnight) -> None:
    s = cm.summary(D).strain
    assert s.activity_scores.get(CROSS_ID, 0) > 0
    assert s.other_score is not None
    assert abs(sum(s.activity_scores.values()) + s.other_score - s.score) <= 0.1


def test_cross_midnight_activity_listed_only_on_start_day(cm: CrossMidnight) -> None:
    ids_d = [a.id for a in cm.summary(D).activities]
    ids_d1 = [a.id for a in cm.summary(D1).activities]
    assert CROSS_ID in ids_d
    assert CROSS_ID not in ids_d1
    assert ids_d1 == []


def test_unrelated_activities_not_in_next_day_scores(cm: CrossMidnight) -> None:
    s = cm.summary(D1).strain
    assert PREV_ID not in s.activity_scores
    assert NEXT_ID not in s.activity_scores
    # 对照：它们在自己那天有贡献
    assert cm.summary(D - timedelta(days=1)).strain.activity_scores.get(PREV_ID, 0) > 0
    assert cm.summary(D + timedelta(days=2)).strain.activity_scores.get(NEXT_ID, 0) > 0
