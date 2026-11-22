"""网页后续第 2 轮 PR A 的验收测试（docs/specs/web-followup-2.md「PR A」，Issue #23）。

覆盖：A1 安全区（静态检查）、A2 SyncManager 与 /api/sync、A3 Store 并发参数与 import_raw_dir
的进度回调 / 批量提交、日志不含凭据。

接口约定（规格「PR A 实现约定」）：
- garmin_recovery.jobs.SyncManager(db_path, source_factory, *, times, tz, cooldown_s=600,
  now=<callable>, executor=<callable>, sleep=<callable>)
  - status(account_id) -> dict：schedule、timezone、last、next_at、running、cooldown_until
  - start_manual(account_id) -> "started" | "running" | "cooldown"
  - run_scheduled() -> dict[str, SyncResult]（键为账号名）
  - try_lock(account_id) -> bool / unlock(account_id)
- create_app(store, *, ..., sync_manager=None)
- import_raw_dir(store, account_id, path, *, progress=None, batch=200) -> int

测试手段：executor=lambda fn: fn() 同步执行，或 Deferred 延后执行（观察"同步进行中"）；
source_factory 返回 FakeSource；数据库是 tmp_path 下的文件；时钟用 webworld.Clock。
sleep 注入 FakeSleep（规格缺口决议 1），不真的等待。
决议 2/4/6/7：next_at 按同步计划时区；running 优先于 cooldown；factory 非认证异常 →
sync_log error="source_error"、释放锁、不外抛；定时跳过时 warning 日志含 "busy"。
"""

from __future__ import annotations

import importlib
import json
import logging
import math
import re
import sqlite3
import threading
import time as _time
from collections.abc import Callable
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from fakes import FakeSleep, FakeSource
from fastapi.testclient import TestClient
from test_sync import snapshot, write_raw_dir
from webworld import PW_ALICE, PW_BOB, Clock, users_module, web_app_module

from garmin_recovery import sync as sync_mod
from garmin_recovery.ingest.source import AuthExpired
from garmin_recovery.storage.db import Store

SH = "Asia/Shanghai"
LDN = "Europe/London"
TIMES = [time(9, 0), time(21, 0)]
COOLDOWN = 600
# 上海 2026-11-20 12:00
NOON_SH = datetime(2026, 11, 20, 4, 0, tzinfo=UTC)
SECRET_PW = "garmin-PASSWORD-s3cr3t-91ab"  # noqa: S105 (fictional)
SECRET_TOKEN = "oauth2-TOKEN-eyJhbGciOi-77cd"  # noqa: S105 (fictional)
STATIC = Path(__file__).parents[1] / "src" / "garmin_recovery" / "web" / "static"
STATUS_KEYS = {"schedule", "timezone", "last", "next_at", "running", "cooldown_until"}
LAST_KEYS = {"finished_at", "days_ok", "days_failed", "error"}


def jobs() -> ModuleType:
    return importlib.import_module("garmin_recovery.jobs")


def parse_utc(s: str) -> datetime:
    dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    assert dt.tzinfo is not None, s
    return dt.astimezone(UTC)


# ---------------------------------------------------------------- 辅助


class Factory:
    """source_factory：按账号名返回 FakeSource，记录被请求的账号；raise_for 里的账号抛异常。"""

    def __init__(self, **fake_kwargs: Any) -> None:
        self.accounts: list[str] = []
        self.sources: dict[str, list[FakeSource]] = {}
        self.raise_for: dict[str, BaseException] = {}
        self.fake_kwargs = fake_kwargs

    def __call__(self, acc: Any) -> FakeSource:
        self.accounts.append(acc.name)
        if acc.name in self.raise_for:
            raise self.raise_for[acc.name]
        src = FakeSource(**self.fake_kwargs)
        self.sources.setdefault(acc.name, []).append(src)
        return src

    def synced(self, name: str) -> bool:
        return any(src.calls for src in self.sources.get(name, []))


class Deferred:
    """executor：先把任务存起来，测试调用 run_all() 时才执行（用来观察"同步进行中"）。"""

    def __init__(self) -> None:
        self.pending: list[Callable[[], None]] = []

    def __call__(self, fn: Callable[[], None]) -> None:
        self.pending.append(fn)

    def run_all(self) -> None:
        while self.pending:
            self.pending.pop(0)()


def run_now(fn: Callable[[], None]) -> None:
    fn()


def mark_bound(store: Store) -> None:
    """PR B 起"已绑定" = bound_at 非空，未绑定的账号 POST /api/sync 返回 409 not_bound。
    本文件的账号都视为已绑定（终端时代的账号）；PR B 之前没有 bound_at 列时什么都不做。"""
    try:
        with store.db:
            store.db.execute(
                "UPDATE garmin_account SET bound_at = created_at WHERE bound_at IS NULL"
            )
    except sqlite3.OperationalError:
        pass


class Env:
    """文件数据库 + 两个账号（me / family）+ SyncManager。"""

    def __init__(
        self,
        tmp_path: Path,
        *,
        executor: Callable[[Callable[[], None]], None] = run_now,
        clock: Clock | None = None,
        factory: Factory | None = None,
        me_tz: str = SH,
        family_tz: str = LDN,
    ) -> None:
        self.db_path = tmp_path / "garmin.db"
        self.store = Store(self.db_path)
        self.me = int(self.store.add_account("me", "cn", me_tz))
        self.family = int(self.store.add_account("family", "global", family_tz))
        mark_bound(self.store)
        self.clock = clock or Clock(NOON_SH)
        self.factory = factory or Factory()
        self.sleep = FakeSleep()
        self.mgr = jobs().SyncManager(
            self.db_path,
            self.factory,
            times=TIMES,
            tz=SH,
            cooldown_s=COOLDOWN,
            now=self.clock,
            executor=executor,
            sleep=self.sleep,
        )

    def logs(self, account_id: int) -> list[dict[str, Any]]:
        return Store(self.db_path).query(account_id, "sync_log")


class WebEnv(Env):
    """在 Env 基础上创建网页用户 alice → me、bob → family，并用 sync_manager 创建应用。"""

    def __init__(self, tmp_path: Path, *, with_manager: bool = True, **kw: Any) -> None:
        super().__init__(tmp_path, **kw)
        us = users_module().UserStore(self.store)
        us.add_user("alice", PW_ALICE, "me", display_name="Alice", is_admin=True)
        us.add_user("bob", PW_BOB, "family")
        extra = {"sync_manager": self.mgr} if with_manager else {}
        self.app = web_app_module().create_app(self.store, now=self.clock, **extra)

    def login(self, username: str, password: str) -> TestClient:
        c = TestClient(self.app)
        r = c.post("/api/login", json={"username": username, "password": password})
        assert r.status_code == 200, r.text
        return c

    def alice(self) -> TestClient:
        return self.login("alice", PW_ALICE)

    def bob(self) -> TestClient:
        return self.login("bob", PW_BOB)


def find_key(obj: Any, key: str) -> Any:
    """在响应 JSON（顶层或 detail 里）找 key。"""
    if isinstance(obj, dict):
        if key in obj:
            return obj[key]
        for v in obj.values():
            found = find_key(v, key)
            if found is not None:
                return found
    return None


# ================================================================ A2：SyncManager


def test_manager_public_interface() -> None:
    mgr_cls = jobs().SyncManager
    for name in ("status", "start_manual", "run_scheduled", "try_lock", "unlock"):
        assert callable(getattr(mgr_cls, name, None)), name


def test_start_manual_first_time_started_and_writes_sync_log(tmp_path: Path) -> None:
    env = Env(tmp_path)
    assert env.mgr.start_manual(env.me) == "started"
    assert env.factory.accounts == ["me"]
    assert env.factory.synced("me")
    logs = env.logs(env.me)
    assert len(logs) == 1
    assert logs[0]["error"] is None
    assert logs[0]["days_ok"] == 7  # 空数据库：拉最近 7 天
    assert env.logs(env.family) == []


def test_injected_sleep_is_used(tmp_path: Path) -> None:
    """决议 1：SyncManager 把 sleep 传给同步（每次请求前的最小间隔走注入的 sleep）。"""
    env = Env(tmp_path)
    env.mgr.start_manual(env.me)
    env.mgr.run_scheduled()
    assert env.sleep.calls
    assert all(s == 1.0 for s in env.sleep.calls)


def test_start_manual_cooldown_600s_then_started_again(tmp_path: Path) -> None:
    env = Env(tmp_path)
    assert env.mgr.start_manual(env.me) == "started"
    env.clock.advance(seconds=COOLDOWN - 1)
    assert env.mgr.start_manual(env.me) == "cooldown"
    assert env.factory.accounts == ["me"]  # 冷却期内不同步
    assert len(env.logs(env.me)) == 1
    env.clock.advance(seconds=2)
    assert env.mgr.start_manual(env.me) == "started"
    assert env.factory.accounts == ["me", "me"]
    assert len(env.logs(env.me)) == 2


def test_cooldown_is_per_account(tmp_path: Path) -> None:
    env = Env(tmp_path)
    assert env.mgr.start_manual(env.me) == "started"
    assert env.mgr.start_manual(env.family) == "started"


def test_start_manual_when_locked_returns_running(tmp_path: Path) -> None:
    env = Env(tmp_path)
    assert env.mgr.try_lock(env.me) is True
    assert env.mgr.try_lock(env.me) is False  # 同一账号一把锁
    assert env.mgr.start_manual(env.me) == "running"
    assert env.factory.accounts == []
    assert env.mgr.status(env.me)["running"] is True
    env.mgr.unlock(env.me)
    assert env.mgr.status(env.me)["running"] is False
    assert env.mgr.start_manual(env.me) == "started"


def test_running_true_while_manual_job_pending_and_lock_released_after(tmp_path: Path) -> None:
    ex = Deferred()
    env = Env(tmp_path, executor=ex)
    assert env.mgr.start_manual(env.me) == "started"
    assert env.mgr.status(env.me)["running"] is True
    assert env.mgr.try_lock(env.me) is False  # 后台任务持有锁
    assert env.mgr.status(env.family)["running"] is False
    ex.run_all()
    assert env.mgr.status(env.me)["running"] is False
    assert len(env.logs(env.me)) == 1


def test_running_takes_priority_over_cooldown(tmp_path: Path) -> None:
    """决议 4：同时"同步中"和"冷却中"时返回 running。"""
    ex = Deferred()
    env = Env(tmp_path, executor=ex)
    assert env.mgr.start_manual(env.me) == "started"
    env.clock.advance(seconds=1)
    assert env.mgr.start_manual(env.me) == "running"
    ex.run_all()
    assert env.mgr.start_manual(env.me) == "cooldown"


def test_scheduled_not_blocked_by_manual_cooldown(tmp_path: Path) -> None:
    env = Env(tmp_path)
    assert env.mgr.start_manual(env.me) == "started"
    results = env.mgr.run_scheduled()
    assert set(results) == {"me", "family"}
    assert env.factory.accounts.count("me") == 2
    assert len(env.logs(env.me)) == 2


def test_scheduled_does_not_trigger_cooldown(tmp_path: Path) -> None:
    env = Env(tmp_path)
    env.mgr.run_scheduled()
    assert env.mgr.status(env.me)["cooldown_until"] is None
    assert env.mgr.start_manual(env.me) == "started"


def test_run_scheduled_syncs_every_account(tmp_path: Path) -> None:
    env = Env(tmp_path)
    results = env.mgr.run_scheduled()
    assert set(results) == {"me", "family"}
    assert all(r.error is None for r in results.values())
    assert env.factory.synced("me") and env.factory.synced("family")
    assert len(env.logs(env.me)) == 1 and len(env.logs(env.family)) == 1
    assert env.mgr.status(env.me)["running"] is False


def test_run_scheduled_skips_locked_account(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """互斥：持锁期间定时任务跳过该账号（不同步、不写 sync_log），并写日志；其他账号照常。"""
    caplog.set_level(logging.DEBUG)
    env = Env(tmp_path)
    assert env.mgr.try_lock(env.me)
    results = env.mgr.run_scheduled()
    assert "me" not in env.factory.accounts
    assert not env.factory.synced("me")
    assert env.logs(env.me) == []
    r = results.get("me")
    assert r is None or (r.days_ok == 0 and r.days_failed == 0)
    assert env.factory.synced("family")
    busy = [
        rec
        for rec in caplog.records
        if rec.levelno == logging.WARNING and "busy" in rec.getMessage()
    ]
    assert busy, "expected warning 'sync skipped: account <name> busy'"  # 决议 7
    assert any("me" in rec.getMessage() for rec in busy)
    assert env.mgr.try_lock(env.me) is False  # 定时任务没有释放别人持有的锁
    env.mgr.unlock(env.me)


def test_run_scheduled_while_manual_pending_skips_that_account(tmp_path: Path) -> None:
    ex = Deferred()
    env = Env(tmp_path, executor=ex)
    assert env.mgr.start_manual(env.me) == "started"
    env.mgr.run_scheduled()
    assert env.factory.accounts == ["family"]
    ex.run_all()
    assert env.factory.accounts == ["family", "me"]
    assert len(env.logs(env.me)) == 1


def test_status_fields_before_any_sync(tmp_path: Path) -> None:
    env = Env(tmp_path)
    st = env.mgr.status(env.me)
    assert STATUS_KEYS <= set(st)
    assert st["schedule"] == ["09:00", "21:00"]
    assert st["timezone"] == SH
    assert st["last"] is None
    assert st["running"] is False
    assert st["cooldown_until"] is None
    json.dumps(st)  # 可直接作为 API 响应


@pytest.mark.parametrize(
    ("now", "expected"),
    [
        (datetime(2026, 11, 20, 0, 30, tzinfo=UTC), datetime(2026, 11, 20, 1, 0, tzinfo=UTC)),
        (NOON_SH, datetime(2026, 11, 20, 13, 0, tzinfo=UTC)),
        (datetime(2026, 11, 20, 14, 0, tzinfo=UTC), datetime(2026, 11, 21, 1, 0, tzinfo=UTC)),
        # UTC 仍是 11-20，上海已是 11-21 00:30 → 上海 11-21 09:00
        (datetime(2026, 11, 20, 16, 30, tzinfo=UTC), datetime(2026, 11, 21, 1, 0, tzinfo=UTC)),
    ],
    ids=["sh-0830-today-09", "sh-1200-today-21", "sh-2200-tomorrow-09", "sh-0030-next-day"],
)
def test_status_next_at(tmp_path: Path, now: datetime, expected: datetime) -> None:
    env = Env(tmp_path, clock=Clock(now))
    assert parse_utc(env.mgr.status(env.me)["next_at"]) == expected


def test_status_next_at_uses_schedule_tz_not_account_tz(tmp_path: Path) -> None:
    """决议 2：next_at 按同步计划时区（manager 的 tz），与账号时区无关。
    UTC 11-20 17:00 = 上海 11-21 01:00 = 洛杉矶 11-20 09:00
    → 上海 11-21 09:00 = UTC 11-21 01:00。"""
    clock = Clock(datetime(2026, 11, 20, 17, 0, tzinfo=UTC))
    env = Env(tmp_path, clock=clock, me_tz="America/Los_Angeles", family_tz="UTC")
    for acc in (env.me, env.family):
        st = env.mgr.status(acc)
        assert st["timezone"] == SH
        assert parse_utc(st["next_at"]) == datetime(2026, 11, 21, 1, 0, tzinfo=UTC)


def test_status_last_from_own_sync_log(tmp_path: Path) -> None:
    env = Env(tmp_path)
    env.mgr.start_manual(env.family)
    assert env.mgr.status(env.me)["last"] is None  # 别人的同步不算
    env.mgr.start_manual(env.me)
    last = env.mgr.status(env.me)["last"]
    assert LAST_KEYS <= set(last)
    row = env.logs(env.me)[-1]
    for k in LAST_KEYS:
        assert last[k] == row[k], k
    assert last["error"] is None


def test_status_cooldown_until_after_manual(tmp_path: Path) -> None:
    env = Env(tmp_path)
    env.mgr.start_manual(env.me)
    until = env.mgr.status(env.me)["cooldown_until"]
    assert until is not None
    assert parse_utc(until) == NOON_SH + timedelta(seconds=COOLDOWN)
    assert env.mgr.status(env.family)["cooldown_until"] is None
    env.clock.advance(seconds=COOLDOWN + 1)
    assert env.mgr.status(env.me)["cooldown_until"] is None


def test_auth_expired_from_factory_writes_sync_log(tmp_path: Path) -> None:
    env = Env(tmp_path)
    env.factory.raise_for["me"] = AuthExpired("expired")
    assert env.mgr.start_manual(env.me) == "started"
    assert [r["error"] for r in env.logs(env.me)] == ["auth_expired"]
    st = env.mgr.status(env.me)
    assert st["last"]["error"] == "auth_expired"
    assert st["running"] is False  # 失败后锁已释放


def test_auth_expired_midway_writes_sync_log(tmp_path: Path) -> None:
    factory = Factory(fail=lambda name, args: AuthExpired("expired"))
    env = Env(tmp_path, factory=factory)
    env.mgr.start_manual(env.me)
    assert env.mgr.status(env.me)["last"]["error"] == "auth_expired"


def test_run_scheduled_auth_failure_does_not_block_others(tmp_path: Path) -> None:
    env = Env(tmp_path)
    env.factory.raise_for["me"] = AuthExpired("expired")
    results = env.mgr.run_scheduled()
    assert results["me"].error == "auth_expired"
    assert results["family"].error is None
    assert [r["error"] for r in env.logs(env.me)] == ["auth_expired"]


def test_manual_sync_uses_account_local_today(tmp_path: Path) -> None:
    """按账号时区算"今天"：UTC 11-20 23:30 = 伦敦 11-20、上海 11-21。"""
    clock = Clock(datetime(2026, 11, 20, 23, 30, tzinfo=UTC))
    env = Env(tmp_path, clock=clock)
    env.mgr.start_manual(env.me)
    env.mgr.start_manual(env.family)
    me_days = {d for _, d in env.factory.sources["me"][0].daily_requests()}
    fam_days = {d for _, d in env.factory.sources["family"][0].daily_requests()}
    assert max(me_days).isoformat() == "2026-11-21"
    assert max(fam_days).isoformat() == "2026-11-20"


# ================================================================ A2：/api/sync


def test_api_sync_requires_login(tmp_path: Path) -> None:
    env = WebEnv(tmp_path)
    c = TestClient(env.app)
    assert c.get("/api/sync").status_code == 401
    assert c.post("/api/sync").status_code == 401
    assert env.factory.accounts == []


def test_api_get_sync_fields(tmp_path: Path) -> None:
    env = WebEnv(tmp_path)
    r = env.alice().get("/api/sync")
    assert r.status_code == 200, r.text
    body = r.json()
    assert STATUS_KEYS <= set(body)
    assert body["schedule"] == ["09:00", "21:00"]
    assert body["timezone"] == SH
    assert body["last"] is None
    assert body["running"] is False
    assert body["cooldown_until"] is None
    assert parse_utc(body["next_at"]) == datetime(2026, 11, 20, 13, 0, tzinfo=UTC)


def test_api_get_sync_next_at_tomorrow(tmp_path: Path) -> None:
    env = WebEnv(tmp_path, clock=Clock(datetime(2026, 11, 20, 14, 0, tzinfo=UTC)))
    body = env.alice().get("/api/sync").json()
    assert parse_utc(body["next_at"]) == datetime(2026, 11, 21, 1, 0, tzinfo=UTC)


def test_api_get_sync_last_only_own_account(tmp_path: Path) -> None:
    env = WebEnv(tmp_path)
    env.mgr.start_manual(env.family)
    assert env.alice().get("/api/sync").json()["last"] is None
    last = env.bob().get("/api/sync").json()["last"]
    assert LAST_KEYS <= set(last)
    assert last["days_ok"] == env.logs(env.family)[-1]["days_ok"]


def test_api_post_sync_202_then_429_then_202(tmp_path: Path) -> None:
    env = WebEnv(tmp_path)
    c = env.alice()
    r = c.post("/api/sync")
    assert r.status_code == 202, r.text
    assert r.json()["running"] is True
    assert len(env.logs(env.me)) == 1

    env.clock.advance(seconds=COOLDOWN - 1)
    r = c.post("/api/sync")
    assert r.status_code == 429, r.text
    until = find_key(r.json(), "cooldown_until")
    assert until is not None
    assert parse_utc(until) == NOON_SH + timedelta(seconds=COOLDOWN)
    assert len(env.logs(env.me)) == 1

    body = c.get("/api/sync").json()
    assert body["cooldown_until"] is not None
    assert body["last"]["finished_at"] == env.logs(env.me)[-1]["finished_at"]

    env.clock.advance(seconds=2)
    assert c.post("/api/sync").status_code == 202
    assert len(env.logs(env.me)) == 2


def test_api_post_sync_409_when_running(tmp_path: Path) -> None:
    env = WebEnv(tmp_path)
    c = env.alice()
    assert env.mgr.try_lock(env.me)
    r = c.post("/api/sync")
    assert r.status_code == 409, r.text
    assert c.get("/api/sync").json()["running"] is True
    assert env.factory.accounts == []
    env.mgr.unlock(env.me)
    assert c.post("/api/sync").status_code == 202


def test_api_post_sync_409_beats_429_while_running(tmp_path: Path) -> None:
    """决议 4：手动同步进行中（同时也在冷却期）再次 POST → 409。"""
    ex = Deferred()
    env = WebEnv(tmp_path, executor=ex)
    c = env.alice()
    assert c.post("/api/sync").status_code == 202
    assert c.post("/api/sync").status_code == 409
    ex.run_all()
    assert c.post("/api/sync").status_code == 429


def test_api_post_sync_running_visible_while_pending(tmp_path: Path) -> None:
    ex = Deferred()
    env = WebEnv(tmp_path, executor=ex)
    c = env.alice()
    assert c.post("/api/sync").status_code == 202
    assert c.get("/api/sync").json()["running"] is True
    assert env.bob().get("/api/sync").json()["running"] is False
    ex.run_all()
    body = c.get("/api/sync").json()
    assert body["running"] is False
    assert body["last"] is not None


def test_api_post_sync_only_own_account(tmp_path: Path) -> None:
    env = WebEnv(tmp_path)
    assert env.alice().post("/api/sync").status_code == 202
    assert env.factory.accounts == ["me"]
    assert env.logs(env.family) == []
    assert env.bob().get("/api/sync").json()["last"] is None
    # bob 不受 alice 冷却影响
    assert env.bob().post("/api/sync").status_code == 202
    assert env.factory.accounts == ["me", "family"]


def test_api_auth_expired_reflected(tmp_path: Path) -> None:
    env = WebEnv(tmp_path)
    env.factory.raise_for["me"] = AuthExpired("expired")
    c = env.alice()
    assert c.post("/api/sync").status_code == 202
    assert [r["error"] for r in env.logs(env.me)] == ["auth_expired"]
    assert c.get("/api/sync").json()["last"]["error"] == "auth_expired"


def test_api_without_manager_get_schedule_from_env_post_503(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SYNC_TIMES", "08:30, 20:15")
    monkeypatch.setenv("TZ", SH)
    env = WebEnv(tmp_path, with_manager=False)
    c = env.alice()
    r = c.get("/api/sync")
    assert r.status_code == 200, r.text
    body = r.json()
    assert STATUS_KEYS <= set(body)
    assert body["schedule"] == ["08:30", "20:15"]
    assert body["timezone"] == SH
    assert body["running"] is False
    # 上海 12:00 → 当天 20:15 = 12:15Z
    assert parse_utc(body["next_at"]) == datetime(2026, 11, 20, 12, 15, tzinfo=UTC)
    r = c.post("/api/sync")
    assert r.status_code == 503
    assert "sync_unavailable" in r.text


# ================================================================ 日志不含凭据


@pytest.mark.parametrize(
    "exc_type", [AuthExpired, RuntimeError, ValueError], ids=["auth", "runtime", "value"]
)
def test_sync_manager_logs_no_secrets(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, exc_type: type[Exception]
) -> None:
    caplog.set_level(logging.DEBUG)
    msg = f"login failed user=me password={SECRET_PW} token={SECRET_TOKEN}"
    factory = Factory(fail=lambda name, args: exc_type(msg) if name == "fetch_daily" else None)
    env = Env(tmp_path, factory=factory)
    env.mgr.start_manual(env.me)
    env.mgr.run_scheduled()
    texts = [caplog.text, json.dumps(env.mgr.status(env.me), default=str)]
    texts += [json.dumps(env.logs(a), default=str) for a in (env.me, env.family)]
    for secret in (SECRET_PW, SECRET_TOKEN):
        for t in texts:
            assert secret not in t
        for rec in caplog.records:
            assert secret not in rec.getMessage()


@pytest.mark.parametrize("exc_type", [AuthExpired, RuntimeError], ids=["auth", "runtime"])
def test_sync_manager_factory_error_no_secrets_and_lock_released(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, exc_type: type[Exception]
) -> None:
    """source_factory 本身抛出带凭据的异常：不向外抛（决议 6），写 sync_log，锁被释放，
    日志、状态里都没有凭据。非认证异常的 error 为 source_error。"""
    caplog.set_level(logging.DEBUG)
    env = Env(tmp_path)
    env.factory.raise_for["me"] = exc_type(f"password={SECRET_PW} token={SECRET_TOKEN}")
    expected = "auth_expired" if exc_type is AuthExpired else "source_error"
    assert env.mgr.start_manual(env.me) == "started"
    assert [r["error"] for r in env.logs(env.me)] == [expected]
    st = env.mgr.status(env.me)
    assert st["running"] is False
    assert st["last"]["error"] == expected
    results = env.mgr.run_scheduled()
    assert results["me"].error == expected
    assert results["family"].error is None
    assert [r["error"] for r in env.logs(env.me)] == [expected, expected]
    assert env.mgr.try_lock(env.me) is True  # 锁已释放
    env.mgr.unlock(env.me)
    st = env.mgr.status(env.me)
    for secret in (SECRET_PW, SECRET_TOKEN):
        assert secret not in caplog.text
        assert secret not in json.dumps(st, default=str)
        assert secret not in json.dumps(env.logs(env.me), default=str)


def test_api_sync_logs_no_secrets(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    factory = Factory(fail=lambda name, args: RuntimeError(f"pw={SECRET_PW} tk={SECRET_TOKEN}"))
    env = WebEnv(tmp_path, factory=factory)
    c = env.alice()
    c.post("/api/sync")
    body = c.get("/api/sync").text
    for secret in (SECRET_PW, SECRET_TOKEN):
        assert secret not in caplog.text
        assert secret not in body


# ================================================================ A3：Store 并发参数


def test_store_file_db_uses_wal_busy_timeout_and_synchronous_normal(tmp_path: Path) -> None:
    store = Store(tmp_path / "x.db")
    assert str(store.db.execute("PRAGMA journal_mode").fetchone()[0]).lower() == "wal"
    assert int(store.db.execute("PRAGMA busy_timeout").fetchone()[0]) >= 30000
    assert int(store.db.execute("PRAGMA synchronous").fetchone()[0]) == 1  # NORMAL


def test_store_wal_persists_for_other_connections(tmp_path: Path) -> None:
    Store(tmp_path / "x.db")
    raw = sqlite3.connect(tmp_path / "x.db")
    try:
        assert str(raw.execute("PRAGMA journal_mode").fetchone()[0]).lower() == "wal"
    finally:
        raw.close()


def test_store_memory_db_still_works() -> None:
    store = Store(":memory:")
    assert store.add_account("me", "cn", SH) > 0
    assert int(store.db.execute("PRAGMA busy_timeout").fetchone()[0]) >= 30000


def test_second_writer_waits_instead_of_database_locked(tmp_path: Path) -> None:
    """连接 1 持有写事务约 0.5 秒；连接 2 同时写入应等待后成功，而不是立即报 database is locked。"""
    path = tmp_path / "x.db"
    s1, s2 = Store(path), Store(path)
    began, release_err = threading.Event(), []

    def hold_write_lock() -> None:
        try:
            s1.db.execute("BEGIN IMMEDIATE")
            s1.db.execute(
                "INSERT INTO sync_log (account_id, started_at, finished_at, days_ok, "
                "days_failed, error) VALUES (1, 'a', 'b', 0, 0, NULL)"
            )
            began.set()
            threading.Event().wait(0.5)
            s1.db.commit()
        except Exception as e:  # noqa: BLE001
            release_err.append(e)
            began.set()

    t = threading.Thread(target=hold_write_lock)
    t.start()
    assert began.wait(2)
    t0 = _time.monotonic()
    acc = s2.add_account("waiter", "cn", SH)
    waited = _time.monotonic() - t0
    t.join(2)
    assert not release_err, release_err
    assert acc > 0
    assert waited >= 0.2  # 确实等到了连接 1 提交
    assert s2.get_account("waiter") is not None
    assert len(s2.query(1, "sync_log")) == 1


# ================================================================ A3：import_raw_dir


def _import(tmp_path: Path, name: str, src: Path, **kw: Any) -> tuple[Store, int, int]:
    store = Store(tmp_path / f"{name}.db")
    a = int(store.add_account("me", "cn", SH))
    n = sync_mod.import_raw_dir(store, a, src, **kw)
    return store, a, n


def _days(n: int) -> list[Any]:
    from test_sync import days_back

    return days_back(n)


def test_import_raw_dir_progress_called_last_is_total(tmp_path: Path) -> None:
    n_files = write_raw_dir(tmp_path / "raw", _days(3))
    calls: list[tuple[int, int]] = []
    _, _, n = _import(tmp_path, "p", tmp_path / "raw", progress=lambda d, t: calls.append((d, t)))
    assert n == n_files
    assert calls, "progress was never called"
    assert calls[-1] == (n_files, n_files)
    assert all(t == n_files for _, t in calls)
    done = [d for d, _ in calls]
    assert done == sorted(done)


def test_import_raw_dir_progress_at_each_batch_end(tmp_path: Path) -> None:
    n_files = write_raw_dir(tmp_path / "raw", _days(3))
    calls: list[tuple[int, int]] = []
    _import(tmp_path, "p", tmp_path / "raw", progress=lambda d, t: calls.append((d, t)), batch=5)
    done = {d for d, _ in calls}
    assert set(range(5, n_files + 1, 5)) | {n_files} <= done


@pytest.mark.parametrize("batch", [2, 7, 200])
def test_import_raw_dir_batch_does_not_change_result(tmp_path: Path, batch: int) -> None:
    write_raw_dir(tmp_path / "raw", _days(4))
    one, a1, n1 = _import(tmp_path, "one", tmp_path / "raw", batch=1)
    many, a2, n2 = _import(tmp_path, f"b{batch}", tmp_path / "raw", batch=batch)
    assert n1 == n2
    want = snapshot(one, a1)
    assert want["daily_hrv"] and want["activity"] and want["hr_sample"]
    assert snapshot(many, a2) == want


def test_import_raw_dir_default_matches_batch_1(tmp_path: Path) -> None:
    write_raw_dir(tmp_path / "raw", _days(3))
    one, a1, _ = _import(tmp_path, "one", tmp_path / "raw", batch=1)
    dflt, a2, _ = _import(tmp_path, "dflt", tmp_path / "raw")
    assert snapshot(dflt, a2) == snapshot(one, a1)


def test_import_raw_dir_commits_in_batches(tmp_path: Path) -> None:
    """事务批量提交：batch=200 时整个目录只需很少几次 COMMIT（而不是每个文件一次）。"""
    n_files = write_raw_dir(tmp_path / "raw", _days(3))
    assert n_files > 10
    store = Store(tmp_path / "c.db")
    a = int(store.add_account("me", "cn", SH))
    stmts: list[str] = []
    store.db.set_trace_callback(stmts.append)
    try:
        sync_mod.import_raw_dir(store, a, tmp_path / "raw", batch=200)
    finally:
        store.db.set_trace_callback(None)
    commits = [s for s in stmts if re.match(r"\s*(COMMIT|END)\b", s, re.IGNORECASE)]
    assert 1 <= len(commits) <= math.ceil(n_files / 200) + 2, len(commits)


# ================================================================ A1：iPhone 安全区（静态检查）


def _rules(css: str, selector_pat: str) -> list[str]:
    """返回选择器匹配 selector_pat 的所有规则体（不区分是否在 @media 内）。"""
    out = []
    for m in re.finditer(r"([^{}]+)\{([^{}]*)\}", css):
        selectors = [s.strip() for s in m.group(1).split(",")]
        if any(re.fullmatch(selector_pat, s) for s in selectors):
            out.append(m.group(2))
    return out


def test_css_main_top_padding_uses_safe_area_inset_top() -> None:
    css = (STATIC / "app.css").read_text(encoding="utf-8")
    bodies = _rules(css, r"\.main")
    assert bodies, ".main rule not found"
    assert any("safe-area-inset-top" in b for b in bodies)


def test_css_login_page_uses_safe_area_inset_top() -> None:
    css = (STATIC / "app.css").read_text(encoding="utf-8")
    bodies = _rules(css, r"[^\s]*login[^\s]*")
    assert bodies, "login rule not found"
    assert any("safe-area-inset-top" in b for b in bodies)
