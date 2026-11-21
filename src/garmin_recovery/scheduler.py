"""定时同步：每天在固定的本地时刻运行任务（默认 09:00 和 21:00）。见 docs/specs/deploy-nas.md。"""

from __future__ import annotations

import logging
import time as _time
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from garmin_recovery.storage.db import Store

log = logging.getLogger(__name__)
DEFAULT_TIMES = "09:00,21:00"


def parse_times(text: str) -> list[time]:
    """解析 "09:00,21:00"（允许空格、"9:00"）。非法值抛 ValueError。"""
    out = []
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        h, sep, m = part.partition(":")
        if not sep or not h.isdigit() or not m.isdigit():
            raise ValueError(f"invalid time {part!r}, expected HH:MM")
        out.append(time(int(h), int(m)))  # 越界时 time() 抛 ValueError
    if not out:
        raise ValueError("no sync times given")
    return sorted(set(out))


def next_run(now: datetime, times: Sequence[time], tz: str) -> datetime:
    """now 之后（严格晚于）最近的一个本地时刻，返回 UTC 时间。"""
    if not times:
        raise ValueError("times must not be empty")
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    zone = ZoneInfo(tz)
    local_day = now.astimezone(zone).date()
    candidates = [
        datetime.combine(local_day + timedelta(days=offset), t, tzinfo=zone).astimezone(UTC)
        for offset in (0, 1, 2)
        for t in times
    ]
    return min(c for c in candidates if c > now)


def run_forever(
    job: Callable[[], Any],
    times: Sequence[time],
    tz: str,
    *,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    sleep: Callable[[float], None] = _time.sleep,
    max_runs: int | None = None,
) -> None:
    """循环：等到下一个时刻 → 执行 job。job 出错只记日志（只记异常类型，不记消息），继续下一次。"""
    runs = 0
    while max_runs is None or runs < max_runs:
        target = next_run(now(), times, tz)
        while (delay := (target - now()).total_seconds()) > 0:
            sleep(delay)
        try:
            job()
        except Exception as e:  # noqa: BLE001
            log.warning("scheduled job failed: %s", type(e).__name__)
        runs += 1


def scheduled_job(
    store: Store, db_path: Path, source_factory: Callable[[Any], Any], today: date | None = None
) -> None:
    """一次定时任务：同步所有账号，然后备份数据库（同步出错也照样备份）。"""
    from garmin_recovery.backup import backup
    from garmin_recovery.sync import sync_all

    try:
        sync_all(store, source_factory)
    finally:
        backup(db_path, db_path.parent / "backups", today or date.today())
