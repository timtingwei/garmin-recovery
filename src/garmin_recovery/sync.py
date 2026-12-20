"""同步：从 DataSource 拉取原始数据 -> 存 raw_payload -> 解析写入结构化表。

- 每次调用 source 之前 sleep(1.0)；429 依次退避 60/120/240 秒，仍失败就停止本次同步
- AuthExpired 立即停止该账号的同步
- 单天的其他错误只让这一天失败，继续下一天；营养数据报错不算失败
- 日志和返回值里只出现异常类型名，绝不包含异常消息（里面可能带凭据）
"""

from __future__ import annotations

import json
import logging
import statistics
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from garmin_recovery.ingest.source import DAILY_KINDS, AuthExpired, DataSource, RateLimited
from garmin_recovery.storage.db import Store

log = logging.getLogger(__name__)

MIN_INTERVAL_S = 1.0
BACKOFF_S = (60, 120, 240)
CHUNK_DAYS = 28
RECENT_DAYS = 3  # today、today-1、today-2 总是重拉（Garmin 会补数据）
EMPTY_DB_DAYS = 7
REFETCH_DAYS = 14  # 最近 14 天里不完整的日子会被重拉（见 docs/specs/ingest-refetch.md）
LOW_BMR_RATIO = 0.9
OPTIONAL_KINDS = {"nutrition"}

Sleep = Callable[[float], None]


@dataclass
class SyncResult:
    days_ok: int
    days_failed: int
    failed_days: list[date] = field(default_factory=list)
    error: str | None = None


class _Stop(Exception):
    """停止整次同步（认证失效或持续限流）。args[0] 是写入 SyncResult.error 的代码。"""


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class _Runner:
    def __init__(self, store: Store, account_id: int, source: DataSource, sleep: Sleep) -> None:
        self.store = store
        self.account_id = account_id
        self.source = source
        self.sleep = sleep
        acc = store.get_account_by_id(account_id)
        self.tz = acc.timezone if acc else "UTC"

    def call[T](self, label: str, fn: Callable[..., T], *args: Any) -> T:
        """带最小间隔和 429 退避的调用。只在日志里记录 label 和异常类型。"""
        attempt = 0
        while True:
            self.sleep(MIN_INTERVAL_S)
            try:
                return fn(*args)
            except AuthExpired:
                log.error("%s: token expired, run `garmin-recovery login`", label)
                raise _Stop("auth_expired") from None
            except RateLimited:
                if attempt >= len(BACKOFF_S):
                    log.error("%s: still rate limited after %d retries", label, attempt)
                    raise _Stop("rate_limited") from None
                wait = BACKOFF_S[attempt]
                log.warning("%s: rate limited, retry in %ss", label, wait)
                self.sleep(wait)
                attempt += 1

    def store_raw(self, kind: str, key: str, payload: Any) -> None:
        self.store.apply_raw(self.account_id, kind, key, payload)

    def optional(self, label: str, kind: str, key: str, fn: Callable[..., Any], *args: Any) -> Any:
        """非每日数据（资料、设备、运动、体重、区间）：普通错误只记日志，不中断。"""
        try:
            payload = self.call(label, fn, *args)
        except _Stop:
            raise
        except Exception as e:  # noqa: BLE001
            log.warning("%s failed: %s", label, type(e).__name__)
            return None
        self.store_raw(kind, key, payload)
        return payload

    def run(
        self,
        start: date,
        end: date,
        skip_existing_before: date | None,
        progress: Callable[[int, int], None] | None = None,
        range_start: date | None = None,
        extra_days: Callable[[], Sequence[date]] | None = None,
    ) -> SyncResult:
        """拉取 [start, end] 的全部数据。skip_existing_before 之前已有 raw 的每日数据不重复请求。

        range_start：运动/体重范围拉取的起点（默认 start）。
        extra_days：主循环完成后调用，返回需要整天重拉的日子（不完整日子）；
        [start, end] 内的日子已拉过，会被排除。
        """
        started = _now()
        result = SyncResult(days_ok=0, days_failed=0)
        try:
            self._fetch_meta()
            self._fetch_ranges(range_start if range_start is not None else start, end)
            days = [end - timedelta(days=i) for i in range((end - start).days + 1)]
            total = len(days)
            # 从新到旧，先拿到最有用的近期数据
            for done, day in enumerate(days, start=1):
                self._count(result, day, self._fetch_day(day, skip_existing_before))
                if progress:
                    progress(done, total)
            # 常规同步完成后再判断不完整日子（近期数据补全会改变 bmr 参考值）
            if extra_days is not None:
                extras = sorted({d for d in extra_days() if not start <= d <= end}, reverse=True)
                for day in extras:
                    self._count(result, day, self._fetch_day(day, None))
        except _Stop as stop:
            result.error = str(stop.args[0])
        result.failed_days.sort()
        self.store.log_sync(
            self.account_id, started, _now(), result.days_ok, result.days_failed, result.error
        )
        return result

    @staticmethod
    def _count(result: SyncResult, day: date, ok: bool) -> None:
        if ok:
            result.days_ok += 1
        else:
            result.days_failed += 1
            result.failed_days.append(day)

    def _fetch_meta(self) -> None:
        self.optional("profile", "profile", "latest", self.source.fetch_profile)
        self.optional("devices", "devices", "latest", self.source.fetch_devices)

    def _fetch_ranges(self, start: date, end: date) -> None:
        s = start
        while s <= end:
            e = min(s + timedelta(days=CHUNK_DAYS - 1), end)
            key = f"{s.isoformat()}_{e.isoformat()}"
            acts = self.optional(
                f"activities {key}", "activities", key, self.source.fetch_activities, s, e
            )
            for a in acts if isinstance(acts, list) else []:
                aid = str(a.get("activityId")) if isinstance(a, dict) else None
                if (
                    aid
                    and aid != "None"
                    and not self.store.has_raw(self.account_id, "activity_hr_zones", aid)
                ):
                    self.optional(
                        f"zones {aid}",
                        "activity_hr_zones",
                        aid,
                        self.source.fetch_activity_zones,
                        aid,
                    )
            self.optional(f"weigh_ins {key}", "weigh_ins", key, self.source.fetch_weigh_ins, s, e)
            s = e + timedelta(days=1)

    def _fetch_day(self, day: date, skip_existing_before: date | None) -> bool:
        key = day.isoformat()
        ok = True
        for kind in DAILY_KINDS:
            if (
                skip_existing_before is not None
                and day < skip_existing_before
                and self.store.has_raw(self.account_id, kind, key)
            ):
                continue
            try:
                payload = self.call(f"{kind} {key}", self.source.fetch_daily, kind, day)
            except _Stop:
                raise
            except Exception as e:  # noqa: BLE001
                log.warning("%s %s failed: %s", kind, key, type(e).__name__)
                if kind not in OPTIONAL_KINDS:
                    ok = False
                continue
            self.store_raw(kind, key, payload)
        return ok


def sync_account(
    store: Store,
    account_id: int,
    source: DataSource,
    today: date,
    sleep: Sleep = time.sleep,
) -> SyncResult:
    """增量同步：从"最后一天往前 2 天"到 today；数据库为空时拉最近 7 天。

    库非空时另外整天重拉 incomplete_days() 给出的不完整日子，运动/体重范围拉取从
    min(start, max(today − 13, first_day)) 开始，让手表晚同步的数据最终进库。
    """
    runner = _Runner(store, account_id, source, sleep)
    latest = store.latest_day(account_id)
    if latest is None:
        start = today - timedelta(days=EMPTY_DB_DAYS - 1)
        return runner.run(start, today, skip_existing_before=None)
    start = min(latest - timedelta(days=RECENT_DAYS - 1), today)
    first = _first_stats_day(store, account_id)
    if first is None:
        return runner.run(start, today, skip_existing_before=None)
    range_start = min(start, max(today - timedelta(days=REFETCH_DAYS - 1), first))
    return runner.run(
        start,
        today,
        skip_existing_before=None,
        range_start=range_start,
        extra_days=lambda: incomplete_days(store, account_id, today),
    )


def _first_stats_day(store: Store, account_id: int) -> date | None:
    rows = store.query(account_id, "daily_stats")
    return date.fromisoformat(rows[0]["day"]) if rows else None


def incomplete_days(store: Store, account_id: int, today: date) -> list[date]:
    """[max(today − 13, first_day), today − 3] 里看起来不完整的日子，升序。

    某天不完整，当且仅当满足任一条件（docs/specs/ingest-refetch.md）：
    1. 没有 stats 原始数据，或 daily_stats 没有这一天 / steps 为 None（steps = 0 不算空）
    2. bmr_kcal < 0.9 × 参考值；参考值 = [today − 13, today] 里 steps 与 bmr_kcal 都不为
       None 的日子的 bmr_kcal 中位数（没有这样的日子、或当天 bmr_kcal 为 None 时不判断）
    3. 没有 sleep 原始数据，或 daily_sleep 没有这一天
    first_day 为本账号最早有 daily_stats 行的日期；没有任何行时返回 []。
    """
    first = _first_stats_day(store, account_id)
    if first is None:
        return []
    window_start = today - timedelta(days=REFETCH_DAYS - 1)
    lo = max(window_start, first)
    hi = today - timedelta(days=RECENT_DAYS)
    if lo > hi:
        return []
    stats = {r["day"]: r for r in store.query(account_id, "daily_stats", window_start, today)}
    sleep_days = {r["day"] for r in store.query(account_id, "daily_sleep", lo, hi)}
    bmrs = [
        r["bmr_kcal"]
        for r in stats.values()
        if r["steps"] is not None and r["bmr_kcal"] is not None
    ]
    ref = statistics.median(bmrs) if bmrs else None
    out: list[date] = []
    for i in range((hi - lo).days + 1):
        day = lo + timedelta(days=i)
        key = day.isoformat()
        row = stats.get(key)
        if not store.has_raw(account_id, "stats", key) or row is None or row["steps"] is None:
            out.append(day)
        elif (
            ref is not None
            and row["bmr_kcal"] is not None
            and row["bmr_kcal"] < LOW_BMR_RATIO * ref
        ):
            out.append(day)
        elif not store.has_raw(account_id, "sleep", key) or key not in sleep_days:
            out.append(day)
    return out


def backfill_account(
    store: Store,
    account_id: int,
    source: DataSource,
    today: date,
    days: int,
    sleep: Sleep = time.sleep,
    progress: Callable[[int, int], None] | None = None,
) -> SyncResult:
    """补拉 today-(days-1) ~ today。已有 raw 的旧日期跳过（最近 3 天总是重拉），可中断续跑。
    progress(已完成天数, 总天数) 在每处理完一天时调用。"""
    if days < 1:
        raise ValueError("days must be >= 1")
    start = today - timedelta(days=days - 1)
    recent = today - timedelta(days=RECENT_DAYS - 1)
    return _Runner(store, account_id, source, sleep).run(
        start, today, skip_existing_before=recent, progress=progress
    )


def import_raw_dir(
    store: Store,
    account_id: int,
    path: Path,
    *,
    progress: Callable[[int, int], None] | None = None,
    batch: int = 200,
) -> int:
    """导入 scripts/backfill_raw.py 保存的目录（<kind>/<key>.json，meta/profile.json 等）。

    按文件 mtime（相同时按相对路径）的先后导入；每 batch 个文件合并为一个事务，
    progress(已导入数, 总数) 在每批结束和全部完成时调用。返回导入的文件数。"""
    root = Path(path)
    files = sorted(
        root.glob("*/*.json"),
        key=lambda f: (f.stat().st_mtime_ns, f.relative_to(root).as_posix()),
    )
    total, done = len(files), 0
    for start in range(0, total, max(1, batch)):
        with store.transaction():
            for f in files[start : start + max(1, batch)]:
                kind, key = f.parent.name, f.stem
                if kind == "meta":
                    kind, key = key, "latest"
                store.apply_raw(account_id, kind, key, json.loads(f.read_text(encoding="utf-8")))
                done += 1
        if progress:
            progress(done, total)
    if progress and total == 0:
        progress(0, 0)
    return done


def log_auth_failure(store: Store, account_id: int) -> SyncResult:
    """数据源初始化时认证就失败（还没进入同步）：也写一行 sync_log，让 status 能标出失效账号。"""
    now = _now()
    store.log_sync(account_id, now, now, 0, 0, "auth_expired")
    return SyncResult(days_ok=0, days_failed=0, failed_days=[], error="auth_expired")


def local_today(timezone: str, now: datetime | None = None) -> date:
    """账号所在时区的"今天"。now 必须带时区，默认当前时间。"""
    if now is None:
        now = datetime.now(UTC)
    elif now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    return now.astimezone(ZoneInfo(timezone)).date()


def sync_all(
    store: Store,
    source_factory: Callable[[Any], DataSource],
    *,
    now: datetime | None = None,
    sleep: Sleep = time.sleep,
) -> dict[str, SyncResult]:
    """依次同步所有账号。每个账号按自己的时区计算"今天"；
    数据源初始化时认证失败则写 sync_log 并继续下一个账号。"""
    results: dict[str, SyncResult] = {}
    for acc in store.list_accounts():
        try:
            source = source_factory(acc)
        except AuthExpired:
            results[acc.name] = log_auth_failure(store, acc.id)
            continue
        today = local_today(acc.timezone, now)
        results[acc.name] = sync_account(store, acc.id, source, today, sleep=sleep)
    return results
