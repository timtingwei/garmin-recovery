"""同步管理：定时同步、手动同步（以及 PR B 的补拉历史）共用每个账号一把锁，不会同时运行。

规格：docs/specs/web-followup-2.md「PR A」。每个后台任务使用自己的数据库连接。
日志只记录异常类型和内部账号名，不记录异常消息（可能带凭据）。
"""

from __future__ import annotations

import logging
import threading
import time as _time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from typing import Any, Literal

from garmin_recovery.ingest.source import AuthExpired, DataSource
from garmin_recovery.scheduler import next_run
from garmin_recovery.storage.db import Account, Store
from garmin_recovery.sync import (
    SyncResult,
    backfill_account,
    local_today,
    log_auth_failure,
    sync_account,
)

log = logging.getLogger(__name__)
ManualResult = Literal["started", "running", "cooldown"]
BackfillResult = Literal["started", "running"]
EMPTY_BACKFILL: dict[str, Any] = {
    "running": False, "done_days": None, "total_days": None,
    "started_at": None, "finished_at": None, "error": None,
}  # fmt: skip


def _thread(fn: Callable[[], None]) -> None:
    threading.Thread(target=fn, daemon=True, name="manual-sync").start()


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class SyncManager:
    def __init__(
        self,
        db_path: Path | str,
        source_factory: Callable[[Account], DataSource],
        *,
        times: Sequence[time],
        tz: str,
        cooldown_s: int = 600,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        executor: Callable[[Callable[[], None]], None] = _thread,
        sleep: Callable[[float], None] = _time.sleep,
    ) -> None:
        self.db_path = str(db_path)
        self.source_factory = source_factory
        self.times = sorted(times)
        self.tz = tz
        self.cooldown = timedelta(seconds=cooldown_s)
        self.now = now
        self.executor = executor
        self.sleep = sleep
        self._guard = threading.Lock()
        self._busy: set[int] = set()
        self._manual_started: dict[int, datetime] = {}
        self._backfill: dict[int, dict[str, Any]] = {}  # 只在内存里，重启后为空

    # ------------------------------------------------------------ 锁
    def try_lock(self, account_id: int) -> bool:
        with self._guard:
            if account_id in self._busy:
                return False
            self._busy.add(account_id)
            return True

    def unlock(self, account_id: int) -> None:
        with self._guard:
            self._busy.discard(account_id)

    def is_running(self, account_id: int) -> bool:
        with self._guard:
            return account_id in self._busy

    # ------------------------------------------------------------ 状态
    def _cooldown_until(self, account_id: int) -> datetime | None:
        started = self._manual_started.get(account_id)
        if started is None:
            return None
        until = started + self.cooldown
        return until if self.now() < until else None

    def status(self, account_id: int) -> dict[str, Any]:
        store = Store(self.db_path)
        try:
            logs = store.query(account_id, "sync_log")
        finally:
            store.db.close()
        last = logs[-1] if logs else None
        until = self._cooldown_until(account_id)
        return {
            "schedule": [t.strftime("%H:%M") for t in self.times],
            "timezone": self.tz,
            "last": None
            if last is None
            else {k: last[k] for k in ("finished_at", "days_ok", "days_failed", "error")},
            "next_at": _iso(next_run(self.now(), self.times, self.tz)),
            "running": self.is_running(account_id),
            "cooldown_until": None if until is None else _iso(until),
        }

    # ------------------------------------------------------------ 同步
    def _sync_one(self, account_id: int, backfill_days: int | None = None) -> SyncResult | None:
        """同步一个账号（调用方已持有锁）；backfill_days 不为空时补拉这么多天。
        错误只写 sync_log 和日志，不向外抛。"""
        store = Store(self.db_path)
        try:
            acc = store.get_account_by_id(account_id)
            if acc is None:
                return None
            try:
                source = self.source_factory(acc)
            except AuthExpired:
                return log_auth_failure(store, account_id)
            except Exception as e:  # noqa: BLE001
                log.warning("sync source for account %s failed: %s", acc.name, type(e).__name__)
                now = _iso(self.now())
                store.log_sync(account_id, now, now, 0, 0, "source_error")
                return SyncResult(days_ok=0, days_failed=0, failed_days=[], error="source_error")
            today = local_today(acc.timezone, self.now())
            if backfill_days is not None:

                def progress(done: int, total: int) -> None:
                    with self._guard:
                        self._backfill[account_id].update(done_days=done, total_days=total)

                return backfill_account(
                    store, account_id, source, today, backfill_days,
                    sleep=self.sleep, progress=progress,
                )  # fmt: skip
            return sync_account(store, account_id, source, today, sleep=self.sleep)
        finally:
            store.db.close()

    def start_manual(self, account_id: int) -> ManualResult:
        """手动同步：同步中 → running；手动开始后冷却期内 → cooldown；否则在后台启动。"""
        if self.is_running(account_id):
            return "running"
        if self._cooldown_until(account_id) is not None:
            return "cooldown"
        if not self.try_lock(account_id):
            return "running"
        self._manual_started[account_id] = self.now()

        def job() -> None:
            try:
                self._sync_one(account_id)
            except Exception as e:  # noqa: BLE001
                log.warning("manual sync failed: %s", type(e).__name__)
            finally:
                self.unlock(account_id)

        try:
            self.executor(job)
        except Exception:
            self.unlock(account_id)
            raise
        return "started"

    # ------------------------------------------------------------ 补拉
    def backfill_status(self, account_id: int) -> dict[str, Any]:
        with self._guard:
            return dict(self._backfill.get(account_id, EMPTY_BACKFILL))

    def start_backfill(self, account_id: int, days: int) -> BackfillResult:
        """在后台补拉 days 天；与同步共用锁，冲突时返回 "running"。"""
        if not self.try_lock(account_id):
            return "running"
        with self._guard:
            self._backfill[account_id] = {
                **EMPTY_BACKFILL, "running": True, "done_days": 0, "total_days": days,
                "started_at": _iso(self.now()),
            }  # fmt: skip

        def job() -> None:
            error: str | None = None
            try:
                result = self._sync_one(account_id, backfill_days=days)
                error = None if result is None else result.error
            except Exception as e:  # noqa: BLE001
                log.warning("backfill failed: %s", type(e).__name__)
                error = "internal_error"
            finally:
                with self._guard:
                    self._backfill[account_id].update(
                        running=False, finished_at=_iso(self.now()), error=error
                    )
                self.unlock(account_id)

        try:
            self.executor(job)
        except Exception:
            with self._guard:
                self._backfill.pop(account_id, None)
            self.unlock(account_id)
            raise
        return "started"

    # ------------------------------------------------------------ 定时
    def run_scheduled(self) -> dict[str, SyncResult]:
        """定时任务：逐个账号同步；未绑定的账号、正在同步（手动或补拉）的账号跳过。
        不受手动冷却影响。"""
        store = Store(self.db_path)
        try:
            accounts = store.list_accounts()
        finally:
            store.db.close()
        results: dict[str, SyncResult] = {}
        for acc in accounts:
            if acc.bound_at is None:
                log.debug("sync skipped: account %s not bound", acc.name)
                continue
            if not self.try_lock(acc.id):
                log.warning("sync skipped: account %s busy", acc.name)
                continue
            try:
                result = self._sync_one(acc.id)
                if result is not None:
                    results[acc.name] = result
            except Exception as e:  # noqa: BLE001
                log.warning("scheduled sync failed for %s: %s", acc.name, type(e).__name__)
            finally:
                self.unlock(acc.id)
        return results
