"""deploy-nas 的 Python 逻辑验收测试（docs/specs/deploy-nas.md「实现约定」）。

覆盖：scheduler.next_run / run_forever / SYNC_TIMES 解析、backup.backup、sync.sync_all、
GARMIN_TOKEN_DIR 下的默认 tokenstore、`garmin-recovery run --help`。
全部注入假时钟和假 sleep，不真的等待、不访问网络、不启动服务。

接口约定（规格 + Lead 补充）：
- scheduler.next_run(now, times, tz) -> datetime（严格晚于 now，带时区，UTC）
- scheduler.run_forever(job, times, tz, *, now=<callable>, sleep=<callable>, max_runs=None)
- scheduler.parse_times(text) -> list[time]（SYNC_TIMES 的解析函数；规格未命名，暂定此名）
- backup.backup(db_path, dest_dir, today, keep=14) -> Path
- sync.sync_all(store, source_factory, *, now=None, sleep=...)；source_factory(account) 返回
  DataSource 或抛 AuthExpired
"""

from __future__ import annotations

import importlib
import logging
import os
import sqlite3
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from fakes import FakeSleep, FakeSource
from typer.testing import CliRunner

from garmin_recovery.ingest.source import AuthExpired
from garmin_recovery.storage.db import Account, Store

SH = "Asia/Shanghai"
NINE_TWENTYONE = [time(9, 0), time(21, 0)]
SECRET = "hunter2-SECRET-token-7f3e"  # noqa: S105 (fictional)


def scheduler() -> ModuleType:
    return importlib.import_module("garmin_recovery.scheduler")


def backup_mod() -> ModuleType:
    return importlib.import_module("garmin_recovery.backup")


def utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)  # type: ignore[misc]


# ================================================================ scheduler.next_run


@pytest.mark.parametrize(
    ("now", "expected"),
    [
        # 上海 08:30 → 当天 09:00（= 01:00Z）
        (utc(2026, 11, 20, 0, 30), utc(2026, 11, 20, 1, 0)),
        # 上海 12:00 → 当天 21:00（= 13:00Z）
        (utc(2026, 11, 20, 4, 0), utc(2026, 11, 20, 13, 0)),
        # 上海 22:00 → 第二天 09:00
        (utc(2026, 11, 20, 14, 0), utc(2026, 11, 21, 1, 0)),
        # UTC 日期仍是 11-20 但上海已是 11-21 00:30 → 上海 11-21 09:00
        (utc(2026, 11, 20, 16, 30), utc(2026, 11, 21, 1, 0)),
    ],
)
def test_next_run_picks_nearest_local_time(now: datetime, expected: datetime) -> None:
    got = scheduler().next_run(now, NINE_TWENTYONE, SH)
    assert got == expected


def test_next_run_is_strictly_after_now() -> None:
    # 正好在 09:00 → 不是现在，而是 21:00
    now = utc(2026, 11, 20, 1, 0)
    assert scheduler().next_run(now, NINE_TWENTYONE, SH) == utc(2026, 11, 20, 13, 0)
    # 正好在 21:00 → 第二天 09:00
    now = utc(2026, 11, 20, 13, 0)
    assert scheduler().next_run(now, NINE_TWENTYONE, SH) == utc(2026, 11, 21, 1, 0)


def test_next_run_result_is_utc_aware() -> None:
    got = scheduler().next_run(utc(2026, 11, 20, 0, 30), NINE_TWENTYONE, SH)
    assert got.tzinfo is not None
    assert got.utcoffset() == timedelta(0)


def test_next_run_unsorted_times() -> None:
    times = [time(21, 0), time(9, 0)]
    assert scheduler().next_run(utc(2026, 11, 20, 0, 30), times, SH) == utc(2026, 11, 20, 1, 0)
    assert scheduler().next_run(utc(2026, 11, 20, 14, 0), times, SH) == utc(2026, 11, 21, 1, 0)


def test_next_run_accepts_non_utc_now() -> None:
    now = datetime(2026, 11, 20, 8, 30, tzinfo=_zone(SH))  # 上海 08:30
    assert scheduler().next_run(now, NINE_TWENTYONE, SH) == utc(2026, 11, 20, 1, 0)


def test_next_run_dst_transition() -> None:
    # 纽约 2026-03-08 开始夏令时：前一天 09:00 是 EST(-5)，当天 09:00 是 EDT(-4)
    now = utc(2026, 3, 7, 15, 0)  # 纽约 3-7 10:00 EST
    got = scheduler().next_run(now, [time(9, 0)], "America/New_York")
    assert got == utc(2026, 3, 8, 13, 0)


def _zone(name: str) -> Any:
    from zoneinfo import ZoneInfo

    return ZoneInfo(name)


# ================================================================ scheduler.run_forever


class Clock:
    """假时钟：sleep(s) 让时间前进 s 秒。"""

    def __init__(self, start: datetime) -> None:
        self.t = start
        self.sleeps: list[float] = []

    def now(self) -> datetime:
        return self.t

    def sleep(self, seconds: float) -> None:
        assert seconds >= 0
        self.sleeps.append(seconds)
        self.t += timedelta(seconds=seconds)


def test_run_forever_runs_job_at_each_time() -> None:
    clock = Clock(utc(2026, 11, 20, 0, 30))  # 上海 08:30
    ran: list[datetime] = []
    scheduler().run_forever(
        lambda: ran.append(clock.t),
        NINE_TWENTYONE,
        SH,
        now=clock.now,
        sleep=clock.sleep,
        max_runs=3,
    )
    assert ran == [utc(2026, 11, 20, 1, 0), utc(2026, 11, 20, 13, 0), utc(2026, 11, 21, 1, 0)]


def test_run_forever_sleeps_until_next_time() -> None:
    clock = Clock(utc(2026, 11, 20, 0, 30))
    marks: list[int] = []  # 每次 job 执行时已经发生过的 sleep 次数
    scheduler().run_forever(
        lambda: marks.append(len(clock.sleeps)),
        NINE_TWENTYONE,
        SH,
        now=clock.now,
        sleep=clock.sleep,
        max_runs=2,
    )
    first = sum(clock.sleeps[: marks[0]])
    second = sum(clock.sleeps[marks[0] : marks[1]])
    assert first == pytest.approx(30 * 60)  # 08:30 → 09:00
    assert second == pytest.approx(12 * 3600)  # 09:00 → 21:00
    assert len(clock.sleeps) == marks[1]  # 达到 max_runs 后不再 sleep


def test_run_forever_does_not_run_immediately_on_start() -> None:
    clock = Clock(utc(2026, 11, 20, 4, 0))  # 上海 12:00，不在任何时刻
    ran: list[datetime] = []
    scheduler().run_forever(
        lambda: ran.append(clock.t),
        NINE_TWENTYONE,
        SH,
        now=clock.now,
        sleep=clock.sleep,
        max_runs=1,
    )
    assert ran == [utc(2026, 11, 20, 13, 0)]


def test_run_forever_continues_after_job_error(caplog: pytest.LogCaptureFixture) -> None:
    clock = Clock(utc(2026, 11, 20, 0, 30))
    ran: list[datetime] = []

    def job() -> None:
        ran.append(clock.t)
        if len(ran) == 1:
            raise RuntimeError(f"login failed password={SECRET}")

    caplog.set_level(logging.DEBUG)
    scheduler().run_forever(job, NINE_TWENTYONE, SH, now=clock.now, sleep=clock.sleep, max_runs=3)
    assert ran == [utc(2026, 11, 20, 1, 0), utc(2026, 11, 20, 13, 0), utc(2026, 11, 21, 1, 0)]
    assert any(r.levelno >= logging.WARNING for r in caplog.records), "任务异常要记日志"
    assert SECRET not in caplog.text
    for r in caplog.records:
        assert SECRET not in r.getMessage()
        assert r.exc_info is None or SECRET not in str(r.exc_info[1])


def test_run_forever_job_taking_time_does_not_skip_or_repeat() -> None:
    clock = Clock(utc(2026, 11, 20, 0, 30))
    ran: list[datetime] = []

    def job() -> None:
        ran.append(clock.t)
        clock.t += timedelta(minutes=20)  # 一次同步耗时 20 分钟

    scheduler().run_forever(job, NINE_TWENTYONE, SH, now=clock.now, sleep=clock.sleep, max_runs=3)
    assert ran == [utc(2026, 11, 20, 1, 0), utc(2026, 11, 20, 13, 0), utc(2026, 11, 21, 1, 0)]


# ================================================================ SYNC_TIMES 解析（函数名暂定）


@pytest.mark.parametrize(
    "text",
    ["09:00,21:00", " 09:00 , 21:00 ", "9:00,21:00"],
)
def test_parse_sync_times(text: str) -> None:
    got = scheduler().parse_times(text)
    assert sorted(got) == [time(9, 0), time(21, 0)]


@pytest.mark.parametrize("text", ["", "25:00", "09:60", "nine", "09:00,abc"])
def test_parse_sync_times_invalid_raises(text: str) -> None:
    with pytest.raises(ValueError):
        scheduler().parse_times(text)


# ================================================================ backup


@pytest.fixture
def src_db(tmp_path: Path) -> tuple[Path, Store]:
    path = tmp_path / "garmin.db"
    store = Store(path)
    store.add_account("me", "cn", SH)
    return path, store


def _accounts_in(path: Path) -> set[str]:
    con = sqlite3.connect(path)
    try:
        return {r[0] for r in con.execute("SELECT name FROM garmin_account")}
    finally:
        con.close()


def test_backup_creates_openable_copy(src_db: tuple[Path, Store], tmp_path: Path) -> None:
    path, _store = src_db  # 源库连接保持打开（在线备份）
    dest = tmp_path / "backups"
    out = backup_mod().backup(path, dest, date(2026, 11, 21), keep=14)
    assert Path(out) == dest / "garmin-2026-11-21.db"
    assert Path(out).is_file()
    con = sqlite3.connect(out)
    try:
        assert con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        con.close()
    assert _accounts_in(Path(out)) == {"me"}


def test_backup_default_keep_is_14(src_db: tuple[Path, Store], tmp_path: Path) -> None:
    path, _ = src_db
    dest = tmp_path / "backups"
    for i in range(20):
        backup_mod().backup(path, dest, date(2026, 11, 1) + timedelta(days=i))
    assert len(list(dest.glob("garmin-*.db"))) == 14


def test_backup_same_day_overwrites(src_db: tuple[Path, Store], tmp_path: Path) -> None:
    path, store = src_db
    dest = tmp_path / "backups"
    backup_mod().backup(path, dest, date(2026, 11, 21), keep=14)
    store.add_account("wife", "cn", SH)
    out = backup_mod().backup(path, dest, date(2026, 11, 21), keep=14)
    assert sorted(p.name for p in dest.iterdir()) == ["garmin-2026-11-21.db"]
    assert _accounts_in(Path(out)) == {"me", "wife"}


def test_backup_prunes_oldest_by_filename_date(src_db: tuple[Path, Store], tmp_path: Path) -> None:
    path, _ = src_db
    dest = tmp_path / "backups"
    dest.mkdir()
    old_days = [date(2026, 11, 1) + timedelta(days=i) for i in range(15)]  # 11-01 .. 11-15
    for n, d in enumerate(old_days):
        f = dest / f"garmin-{d.isoformat()}.db"
        f.write_bytes(b"")
        # mtime 与日期顺序相反：按 mtime 删除会删错
        ts = 2_000_000_000 - n * 86_400
        os.utime(f, (ts, ts))
    backup_mod().backup(path, dest, date(2026, 11, 21), keep=14)
    names = sorted(p.name for p in dest.glob("garmin-*.db"))
    expected = [f"garmin-{d.isoformat()}.db" for d in old_days[2:]] + ["garmin-2026-11-21.db"]
    assert names == expected


def test_backup_creates_missing_dir(src_db: tuple[Path, Store], tmp_path: Path) -> None:
    path, _ = src_db
    dest = tmp_path / "a" / "b" / "backups"
    out = backup_mod().backup(path, dest, date(2026, 11, 21), keep=14)
    assert Path(out).is_file()


def test_backup_keeps_unrelated_files(src_db: tuple[Path, Store], tmp_path: Path) -> None:
    path, _ = src_db
    dest = tmp_path / "backups"
    dest.mkdir()
    others = ["notes.txt", "garmin-latest.db", "garmin-2026-01-01.db.bak", "other-2026-01-01.db"]
    for name in others:
        (dest / name).write_text("x")
    for i in range(3):
        backup_mod().backup(path, dest, date(2026, 11, 1) + timedelta(days=i), keep=1)
    names = {p.name for p in dest.iterdir()}
    assert names == {*others, "garmin-2026-11-03.db"}


# ================================================================ sync_all


def test_sync_all_syncs_every_account_with_local_today(store: Store) -> None:
    from garmin_recovery.sync import sync_all

    store.add_account("me", "cn", SH)
    store.add_account("la", "global", "America/Los_Angeles")
    now = utc(2026, 11, 20, 20, 0)  # 上海 11-21 04:00；洛杉矶 11-20 12:00
    sources: dict[str, FakeSource] = {}
    order: list[str] = []

    def factory(acc: Account) -> FakeSource:
        order.append(acc.name)
        sources[acc.name] = FakeSource()
        return sources[acc.name]

    sleep = FakeSleep()
    sync_all(store, factory, now=now, sleep=sleep)
    assert order == ["me", "la"]
    assert max(d for _, d in sources["me"].daily_requests()) == date(2026, 11, 21)
    assert max(d for _, d in sources["la"].daily_requests()) == date(2026, 11, 20)
    for name in ("me", "la"):
        acc = store.get_account(name)
        assert acc is not None
        assert store.latest_day(acc.id) is not None
    assert sleep.calls, "必须使用注入的 sleep"


def _sync_log(store: Store, account_id: int) -> list[Any]:
    return store.db.execute(
        "SELECT error FROM sync_log WHERE account_id = ? ORDER BY id", (account_id,)
    ).fetchall()


def test_sync_all_auth_expired_logs_and_continues(store: Store) -> None:
    from garmin_recovery.sync import sync_all

    a = store.add_account("me", "cn", SH)
    b = store.add_account("wife", "cn", SH)
    wife_src = FakeSource()

    def factory(acc: Account) -> FakeSource:
        if acc.name == "me":
            raise AuthExpired("token expired")
        return wife_src

    sync_all(store, factory, now=utc(2026, 11, 20, 4, 0), sleep=FakeSleep())
    assert [r[0] for r in _sync_log(store, int(a))] == ["auth_expired"]
    assert [r[0] for r in _sync_log(store, int(b))] == [None]
    assert wife_src.calls_of("fetch_daily")


def test_sync_all_auth_expired_during_sync_continues(store: Store) -> None:
    from garmin_recovery.sync import sync_all

    a = store.add_account("me", "cn", SH)
    b = store.add_account("wife", "cn", SH)

    def boom(name: str, args: tuple[Any, ...]) -> BaseException | None:
        return AuthExpired("expired") if name == "fetch_daily" else None

    srcs = {"me": FakeSource(fail=boom), "wife": FakeSource()}
    sync_all(store, lambda acc: srcs[acc.name], now=utc(2026, 11, 20, 4, 0), sleep=FakeSleep())
    assert [r[0] for r in _sync_log(store, int(a))] == ["auth_expired"]
    assert [r[0] for r in _sync_log(store, int(b))] == [None]


def test_sync_all_no_accounts(store: Store) -> None:
    from garmin_recovery.sync import sync_all

    def factory(acc: Account) -> FakeSource:
        raise AssertionError("no accounts")

    sync_all(store, factory, now=utc(2026, 11, 20, 4, 0), sleep=FakeSleep())


# ================================================================ token 目录


def test_default_tokenstore_uses_token_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from garmin_recovery.ingest.garmin import default_tokenstore

    monkeypatch.setenv("GARMIN_TOKEN_DIR", str(tmp_path / "tokens"))
    assert Path(default_tokenstore("wife")) == tmp_path / "tokens" / "wife"
    assert Path(default_tokenstore("me")) == tmp_path / "tokens" / "me"


def test_default_tokenstore_without_token_dir(monkeypatch: pytest.MonkeyPatch) -> None:
    from garmin_recovery.ingest.garmin import default_tokenstore

    monkeypatch.delenv("GARMIN_TOKEN_DIR", raising=False)
    assert default_tokenstore("wife") == str(Path("~/.garminconnect-wife").expanduser())


# ================================================================ CLI


def test_cli_run_help() -> None:
    from garmin_recovery import cli

    r = CliRunner().invoke(cli.app, ["run", "--help"])
    assert r.exit_code == 0, r.output
    assert "--host" in r.output
    assert "--port" in r.output
