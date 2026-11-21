"""sync.py 的验收测试：全部使用假 DataSource（tests/fakes.py）和假 sleep，不访问网络。

对应验收标准：原始数据、增量、补拉、运动心率区间、限流、认证、安全、区域、
多账号隔离、多账号容错、导入、饮食、测试不访问网络、幂等。
"""

from __future__ import annotations

import json
import logging
import socket
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest
from fakes import DAILY_KINDS, FakeSleep, FakeSource, daily_payload, load, source_and_sleep

from garmin_recovery import sync
from garmin_recovery.ingest import source as source_mod
from garmin_recovery.ingest.source import AuthExpired, RateLimited
from garmin_recovery.storage.db import Store
from garmin_recovery.sync import SyncResult, backfill_account, import_raw_dir, sync_account

TODAY = date(2026, 11, 20)
TABLES = (
    "daily_hrv",
    "daily_sleep",
    "daily_stats",
    "daily_nutrition",
    "weigh_in",
    "hr_sample",
    "activity",
    "activity_hr_zone",
    "profile",
)
VOLATILE = {"account_id", "updated_at", "fetched_at"}
ACTIVITY_IDS = {"1234567890", "1234567891"}


# ---------------------------------------------------------------- 辅助


def days_back(n: int, today: date = TODAY) -> list[date]:
    """today 往前共 n 天（含 today）。"""
    return [today - timedelta(days=i) for i in range(n)]


def date_range(start: date, end: date) -> list[date]:
    return [start + timedelta(days=i) for i in range((end - start).days + 1)]


def seed_latest_day(store: Store, account_id: int, day: date) -> None:
    """通过 save_raw 让 latest_day == day（增量同步的起点）。"""
    for kind in DAILY_KINDS:
        store.save_raw(account_id, kind, day.isoformat(), daily_payload(kind, day))
    assert store.latest_day(account_id) == day


def snapshot(store: Store, account_id: int) -> dict[str, list[str]]:
    """所有结构化表的内容（去掉 account_id 和时间戳类易变字段），用于比较。"""
    out: dict[str, list[str]] = {}
    for t in TABLES:
        rows = store.query(account_id, t)
        out[t] = sorted(
            json.dumps(
                {k: v for k, v in r.items() if k not in VOLATILE}, sort_keys=True, default=str
            )
            for r in rows
        )
    return out


def row_counts(store: Store, account_id: int) -> dict[str, int]:
    return {t: len(store.query(account_id, t)) for t in TABLES}


def assert_min_interval(events: list[tuple[Any, ...]], seconds: float = 1.0) -> None:
    """每次调用 source 之前（自上一次调用以来）累计 sleep 至少 seconds 秒。"""
    pending = 0.0
    n_calls = 0
    for ev in events:
        if ev[0] == "sleep":
            pending += ev[1]
        else:
            n_calls += 1
            assert pending >= seconds, f"call #{n_calls} {ev[1:]} preceded by only {pending}s sleep"
            pending = 0.0
    assert n_calls > 0


def backoff_sleeps(sleep: FakeSleep) -> list[float]:
    return [s for s in sleep.calls if s != 1.0]


@pytest.fixture
def store() -> Store:
    return Store(":memory:")


@pytest.fixture
def acc(store: Store) -> int:
    return store.add_account("me", "cn", "Asia/Shanghai")


# ---------------------------------------------------------------- 公开接口


def test_public_interface_exists() -> None:
    """接口：DAILY_KINDS、AuthExpired、RateLimited、SyncResult 按规格定义。"""
    assert source_mod.DAILY_KINDS == ("hrv", "stats", "sleep", "heart_rates", "nutrition")
    assert issubclass(AuthExpired, Exception)
    assert issubclass(RateLimited, Exception)
    r = SyncResult(days_ok=1, days_failed=0, failed_days=[], error=None)
    assert (r.days_ok, r.days_failed, r.failed_days, r.error) == (1, 0, [], None)
    assert callable(sync.sync_account) and callable(sync.backfill_account)


# ---------------------------------------------------------------- 原始数据


def test_raw_payload_saved_for_every_fetch(store: Store, acc: int) -> None:
    """原始数据：每次拉取的原始 JSON 都存进 raw_payload。"""
    src, slp = source_and_sleep()
    backfill_account(store, acc, src, TODAY, 3, sleep=slp)
    for day in days_back(3):
        for kind in DAILY_KINDS:
            assert store.has_raw(acc, kind, day.isoformat()), (kind, day)
    stored = {(kind, key): payload for kind, key, payload in store.iter_raw(acc)}
    assert stored[("hrv", "2026-11-20")] == daily_payload("hrv", TODAY)
    # 运动、心率区间、资料、设备、体重的原始 JSON 也都在
    payloads = [json.dumps(p, sort_keys=True) for p in stored.values()]
    for name in ("activity_hr_zones", "profile", "devices", "weigh_ins"):
        assert json.dumps(load(name), sort_keys=True) in payloads, name


def test_rebuild_from_raw_payload_matches_synced_tables(store: Store, acc: int) -> None:
    """原始数据：能单独从 raw_payload 重建所有结构化表（同库 rebuild 和另一个只有 raw 的库）。"""
    src, slp = source_and_sleep()
    backfill_account(store, acc, src, TODAY, 3, sleep=slp)
    expected = snapshot(store, acc)
    assert expected["daily_hrv"] and expected["activity"] and expected["activity_hr_zone"]
    assert expected["hr_sample"] and expected["profile"] and expected["weigh_in"]

    store.rebuild(acc)
    assert snapshot(store, acc) == expected

    other = Store(":memory:")
    oid = other.add_account("me", "cn", "Asia/Shanghai")
    for kind, key, payload in store.iter_raw(acc):
        other.save_raw(oid, kind, key, payload)
    assert row_counts(other, oid)["daily_hrv"] == 0
    other.rebuild(oid)
    assert snapshot(other, oid) == expected


# ---------------------------------------------------------------- 增量


def test_incremental_sync_requests_from_latest_minus_2_to_today(store: Store, acc: int) -> None:
    """增量：sync 只请求"最后一天往前 2 天"到今天。"""
    seed_latest_day(store, acc, date(2026, 11, 15))
    src, slp = source_and_sleep()
    result = sync_account(store, acc, src, TODAY, sleep=slp)
    window = date_range(date(2026, 11, 13), TODAY)
    assert src.daily_requests() == {(k, d) for k in DAILY_KINDS for d in window}
    for name in ("fetch_activities", "fetch_weigh_ins"):
        for start, end in src.calls_of(name):
            assert date(2026, 11, 13) <= start <= end <= TODAY, (name, start, end)
    covered = {d for s, e in src.calls_of("fetch_activities") for d in date_range(s, e)}
    assert set(window) <= covered
    assert result.error is None
    assert result.days_failed == 0
    assert result.days_ok == len(window)


def test_incremental_sync_after_backfill_only_last_3_days(store: Store, acc: int) -> None:
    """增量：补拉到今天后再 sync，只重拉 today-2 ~ today。"""
    src, slp = source_and_sleep()
    backfill_account(store, acc, src, TODAY, 10, sleep=slp)
    src2, slp2 = source_and_sleep()
    sync_account(store, acc, src2, TODAY, sleep=slp2)
    assert {d for _, d in src2.daily_requests()} == set(date_range(TODAY - timedelta(2), TODAY))


# ---------------------------------------------------------------- 幂等


def test_idempotent_sync_twice_same_counts_latest_values(store: Store, acc: int) -> None:
    """幂等：同一天同步两次，各表行数不变，内容更新为最新值；心率点按时间戳去重。"""
    src, slp = source_and_sleep()
    backfill_account(store, acc, src, TODAY, 3, sleep=slp)
    before = row_counts(store, acc)
    assert before["hr_sample"] == 9  # 3 天 x 3 个非 null 点

    src2, slp2 = source_and_sleep(bump=5)  # Garmin 补数据：数值变了，时间戳不变
    sync_account(store, acc, src2, TODAY, sleep=slp2)
    assert row_counts(store, acc) == before
    hrv = {str(r["day"]): r for r in store.query(acc, "daily_hrv")}
    assert hrv["2026-11-20"]["last_night_avg"] == 55
    assert all(r["bpm"] >= 63 for r in store.query(acc, "hr_sample"))

    src3, slp3 = source_and_sleep(bump=5)
    sync_account(store, acc, src3, TODAY, sleep=slp3)
    assert row_counts(store, acc) == before


# ---------------------------------------------------------------- 补拉


def test_backfill_requests_n_days_ending_today(store: Store, acc: int) -> None:
    """补拉：backfill --days N 请求 today-(N-1) ~ today 每一天的每类每日数据，最后汇总。"""
    src, slp = source_and_sleep()
    result = backfill_account(store, acc, src, TODAY, 5, sleep=slp)
    assert src.daily_requests() == {(k, d) for k in DAILY_KINDS for d in days_back(5)}
    assert result == SyncResult(days_ok=5, days_failed=0, failed_days=[], error=None)
    assert len(store.query(acc, "daily_hrv")) == 5


def test_backfill_single_day_failure_recorded_and_continues(store: Store, acc: int) -> None:
    """补拉：单天失败时记录下来并继续下一天，最后汇总到 SyncResult。"""
    bad = date(2026, 11, 18)

    def fail(name: str, args: tuple[Any, ...]) -> BaseException | None:
        if name == "fetch_daily" and args == ("stats", bad):
            return RuntimeError("server error 500")
        return None

    src, slp = source_and_sleep(fail=fail)
    result = backfill_account(store, acc, src, TODAY, 5, sleep=slp)
    assert result.days_failed == 1
    assert result.failed_days == [bad]
    assert result.days_ok == 4
    # 失败之后的其他天照常请求和保存
    assert {d for _, d in src.daily_requests()} == set(days_back(5))
    days = {str(r["day"]) for r in store.query(acc, "daily_hrv")}
    assert {d.isoformat() for d in days_back(5) if d != bad} <= days


def test_backfill_resume_skips_already_fetched_days(store: Store, acc: int) -> None:
    """补拉：中断后继续——第二次运行不重复请求已拉过的天（最近 3 天允许重拉），并补齐剩余的天。"""
    n_daily = 0

    def fail(name: str, args: tuple[Any, ...]) -> BaseException | None:
        nonlocal n_daily
        if name == "fetch_daily":
            n_daily += 1
            if n_daily > 20:  # 拉了 4 天左右之后"中断"
                return AuthExpired("interrupted")
        return None

    src1, slp1 = source_and_sleep(fail=fail)
    r1 = backfill_account(store, acc, src1, TODAY, 10, sleep=slp1)
    assert r1.error == "auth_expired"
    done_days = {
        d for d in days_back(10) if all(store.has_raw(acc, k, d.isoformat()) for k in DAILY_KINDS)
    }
    assert done_days, "第一次运行应该已完整保存部分天"
    assert len(done_days) < 10

    src2, slp2 = source_and_sleep()
    r2 = backfill_account(store, acc, src2, TODAY, 10, sleep=slp2)
    assert r2.error is None
    recent = set(date_range(TODAY - timedelta(2), TODAY))
    refetched = {d for _, d in src2.daily_requests() if d not in recent}
    assert not (refetched & done_days), "已完整拉过的旧日期不应重复请求"
    for k in DAILY_KINDS:
        for d in days_back(10):
            assert store.has_raw(acc, k, d.isoformat()), (k, d)


def test_backfill_twice_does_not_refetch_old_days(store: Store, acc: int) -> None:
    """补拉：完整跑完后再跑一次，只重拉最近 3 天（today-2 ~ today）。"""
    src, slp = source_and_sleep()
    backfill_account(store, acc, src, TODAY, 10, sleep=slp)
    src2, slp2 = source_and_sleep()
    backfill_account(store, acc, src2, TODAY, 10, sleep=slp2)
    assert {d for _, d in src2.daily_requests()} <= set(date_range(TODAY - timedelta(2), TODAY))


def test_activities_fetched_in_28_day_chunks(store: Store, acc: int) -> None:
    """补拉：运动记录按 28 天一块拉取，块之间不重叠、不遗漏。"""
    src, slp = source_and_sleep()
    backfill_account(store, acc, src, TODAY, 60, sleep=slp)
    chunks = sorted(src.calls_of("fetch_activities"))
    assert len(chunks) == 3  # 60 天 = 28 + 28 + 4
    for start, end in chunks:
        assert start <= end
        assert (end - start).days + 1 <= 28
    assert chunks[0][0] == TODAY - timedelta(days=59)
    assert chunks[-1][1] == TODAY
    for (_, e1), (s2, _) in zip(chunks, chunks[1:], strict=False):
        assert s2 == e1 + timedelta(days=1)


# ---------------------------------------------------------------- 运动心率区间


def test_activity_zones_not_requested_twice(store: Store, acc: int) -> None:
    """运动心率区间：已经拉过的运动不重复请求（第二次补拉和增量同步都不再请求）。"""
    src, slp = source_and_sleep()
    backfill_account(store, acc, src, TODAY, 5, sleep=slp)
    assert sorted(str(a) for (a,) in src.calls_of("fetch_activity_zones")) == sorted(ACTIVITY_IDS)
    assert len(store.query(acc, "activity_hr_zone")) == 10

    src2, slp2 = source_and_sleep()
    backfill_account(store, acc, src2, TODAY, 5, sleep=slp2)
    src3, slp3 = source_and_sleep()
    sync_account(store, acc, src3, TODAY, sleep=slp3)
    assert src2.calls_of("fetch_activity_zones") == []
    assert src3.calls_of("fetch_activity_zones") == []
    assert len(store.query(acc, "activity_hr_zone")) == 10


# ---------------------------------------------------------------- 限流


def test_rate_limit_min_interval_between_requests(store: Store, acc: int) -> None:
    """限流：请求之间至少间隔 1 秒（每次调用 source 之前 sleep(1.0)）。"""
    seed_latest_day(store, acc, TODAY)
    src, slp = source_and_sleep()
    sync_account(store, acc, src, TODAY, sleep=slp)
    assert_min_interval(src.events)
    assert slp.calls.count(1.0) >= len(src.calls)

    src2, slp2 = source_and_sleep()
    store2 = Store(":memory:")
    a2 = store2.add_account("me", "cn", "Asia/Shanghai")
    backfill_account(store2, a2, src2, TODAY, 3, sleep=slp2)
    assert_min_interval(src2.events)


def test_rate_limit_exponential_backoff_then_success(store: Store, acc: int) -> None:
    """限流：遇到 429 依次 sleep(60)、sleep(120) 后重试成功，同步正常完成。"""
    seed_latest_day(store, acc, TODAY)
    n = 0

    def fail(name: str, args: tuple[Any, ...]) -> BaseException | None:
        nonlocal n
        n += 1
        return RateLimited("429") if n <= 2 else None

    src, slp = source_and_sleep(fail=fail)
    result = sync_account(store, acc, src, TODAY, sleep=slp)
    assert backoff_sleeps(slp) == [60, 120]
    assert src.calls[0] == src.calls[1] == src.calls[2]  # 同一个请求重试
    assert result.error is None
    assert result.days_failed == 0
    assert_min_interval(src.events)
    assert len(store.query(acc, "daily_hrv")) == 3


def test_rate_limit_gives_up_after_3_retries_and_logs(store: Store, acc: int) -> None:
    """限流：429 指数退避 60/120/240 秒重试 3 次仍失败，停止本次同步并写 sync_log。"""
    seed_latest_day(store, acc, TODAY)
    src, slp = source_and_sleep(fail=lambda name, args: RateLimited("429"))
    result = sync_account(store, acc, src, TODAY, sleep=slp)
    assert backoff_sleeps(slp) == [60, 120, 240]
    assert len(src.calls) == 4  # 1 次 + 3 次重试，然后停止，不再请求别的
    assert len(set(src.calls)) == 1
    assert result.error is not None
    logs = store.query(acc, "sync_log")
    assert len(logs) == 1
    assert logs[0]["error"] is not None


def test_rate_limit_in_backfill_stops_whole_run(store: Store, acc: int) -> None:
    """限流：补拉时持续 429 也停止整次补拉，不继续下一天，并写 sync_log。"""
    src, slp = source_and_sleep(fail=lambda name, args: RateLimited("429"))
    result = backfill_account(store, acc, src, TODAY, 10, sleep=slp)
    assert len(src.calls) == 4
    assert backoff_sleeps(slp) == [60, 120, 240]
    assert result.error is not None
    assert len(store.query(acc, "sync_log")) == 1


def test_successful_sync_writes_sync_log(store: Store, acc: int) -> None:
    """status 依赖 sync_log：成功同步也写一行，days_ok 与结果一致、error 为空。"""
    seed_latest_day(store, acc, TODAY)
    src, slp = source_and_sleep()
    result = sync_account(store, acc, src, TODAY, sleep=slp)
    logs = store.query(acc, "sync_log")
    assert len(logs) == 1
    assert logs[0]["days_ok"] == result.days_ok == 3
    assert logs[0]["days_failed"] == 0
    assert logs[0]["error"] is None


# ---------------------------------------------------------------- 认证


def test_auth_expired_stops_sync_with_error(store: Store, acc: int) -> None:
    """认证：token 失效（AuthExpired）时立即停止该账号同步，返回 error="auth_expired"，不重试。"""
    seed_latest_day(store, acc, TODAY)
    src, slp = source_and_sleep(fail=lambda name, args: AuthExpired("expired"))
    result = sync_account(store, acc, src, TODAY, sleep=slp)
    assert result.error == "auth_expired"
    assert len(src.calls) == 1
    assert backoff_sleeps(slp) == []


def test_auth_expired_midway_in_backfill_stops(store: Store, acc: int) -> None:
    """认证：补拉中途 token 失效，之后不再发任何请求，返回 error="auth_expired"。"""
    n = 0

    def fail(name: str, args: tuple[Any, ...]) -> BaseException | None:
        nonlocal n
        n += 1
        return AuthExpired("expired") if n == 8 else None

    src, slp = source_and_sleep(fail=fail)
    result = backfill_account(store, acc, src, TODAY, 10, sleep=slp)
    assert result.error == "auth_expired"
    assert len(src.calls) == 8


# ---------------------------------------------------------------- 安全

PASSWORD = "hunter2-PASSWORD-9f8e7d"  # noqa: S105  (fictional)
TOKEN = "oauth-TOKEN-a1b2c3d4e5"  # noqa: S105  (fictional)
SECRET_MSG = f"login failed for password={PASSWORD} oauth_token={TOKEN}"


@pytest.mark.parametrize(
    "exc",
    [AuthExpired(SECRET_MSG), RateLimited(SECRET_MSG), RuntimeError(SECRET_MSG)],
    ids=["auth_expired", "rate_limited", "other_error"],
)
def test_secrets_not_in_error_or_logs(
    store: Store, acc: int, caplog: pytest.LogCaptureFixture, exc: BaseException
) -> None:
    """安全：source 抛出的异常里带的密码/token 不出现在 SyncResult.error、日志和 sync_log 中。"""
    caplog.set_level(logging.DEBUG)
    seed_latest_day(store, acc, TODAY)

    def fail(name: str, args: tuple[Any, ...]) -> BaseException | None:
        if name == "fetch_daily" and args[1] == TODAY and args[0] == "hrv":
            return exc
        return None

    src, slp = source_and_sleep(fail=fail)
    result = sync_account(store, acc, src, TODAY, sleep=slp)
    r2 = backfill_account(store, acc, FakeSource(fail=fail), TODAY, 5, sleep=FakeSleep())
    for secret in (PASSWORD, TOKEN):
        for r in (result, r2):
            assert secret not in str(r.error)
            assert secret not in repr(r)
        assert secret not in caplog.text
        for rec in caplog.records:
            assert secret not in rec.getMessage()
        assert secret not in json.dumps(store.query(acc, "sync_log"), default=str)


# ---------------------------------------------------------------- 区域 / 多账号


def test_cn_and_global_accounts_sync_side_by_side(store: Store) -> None:
    """区域：一个 cn 账号和一个 global 账号可以同时同步（各自的 source、数据互不影响）。"""
    cn = store.add_account("me", "cn", "Asia/Shanghai")
    gl = store.add_account("friend", "global", "UTC")
    src_cn, slp_cn = source_and_sleep()
    src_gl, slp_gl = source_and_sleep(bump=10)
    r_cn = backfill_account(store, cn, src_cn, TODAY, 3, sleep=slp_cn)
    r_gl = backfill_account(store, gl, src_gl, TODAY, 3, sleep=slp_gl)
    assert r_cn.error is None and r_gl.error is None
    assert store.get_account("me").region == "cn"  # type: ignore[union-attr]
    assert store.get_account("friend").region == "global"  # type: ignore[union-attr]
    hrv_cn = {str(r["day"]): r["last_night_avg"] for r in store.query(cn, "daily_hrv")}
    hrv_gl = {str(r["day"]): r["last_night_avg"] for r in store.query(gl, "daily_hrv")}
    assert hrv_cn["2026-11-20"] == 50
    assert hrv_gl["2026-11-20"] == 60
    # 运动的 day 按各自账号时区计算
    day_cn = {str(r["id"]): str(r["day"]) for r in store.query(cn, "activity")}
    day_gl = {str(r["id"]): str(r["day"]) for r in store.query(gl, "activity")}
    assert day_cn["1234567890"] == "2026-11-20"
    assert day_gl["1234567890"] == "2026-11-19"


def test_multi_account_same_day_not_overwritten(store: Store) -> None:
    """多账号隔离：两个账号同步同一天的数据互不覆盖（包括心率点、运动、区间、资料）。"""
    a = store.add_account("me", "cn", "Asia/Shanghai")
    b = store.add_account("wife", "cn", "Asia/Shanghai")
    sa, la = source_and_sleep()
    sb, lb = source_and_sleep(bump=10)
    backfill_account(store, a, sa, TODAY, 3, sleep=la)
    backfill_account(store, b, sb, TODAY, 3, sleep=lb)
    assert row_counts(store, a) == row_counts(store, b)
    assert {r["last_night_avg"] for r in store.query(a, "daily_hrv")} == {50}
    assert {r["last_night_avg"] for r in store.query(b, "daily_hrv")} == {60}
    assert max(r["bpm"] for r in store.query(a, "hr_sample")) == 61
    assert min(r["bpm"] for r in store.query(b, "hr_sample")) == 68
    # b 的运动心率区间也照常请求（has_raw 按账号区分）
    assert sorted(str(x) for (x,) in sb.calls_of("fetch_activity_zones")) == sorted(ACTIVITY_IDS)


def test_multi_account_auth_failure_does_not_block_others(store: Store) -> None:
    """多账号容错：一个账号 token 失效，其他账号照常同步；sync_log 标出失效的账号。"""
    a = store.add_account("me", "cn", "Asia/Shanghai")
    b = store.add_account("wife", "cn", "Asia/Shanghai")
    seed_latest_day(store, a, TODAY)
    seed_latest_day(store, b, TODAY)
    sa, la = source_and_sleep(fail=lambda name, args: AuthExpired("expired"))
    sb, lb = source_and_sleep()
    ra = sync_account(store, a, sa, TODAY, sleep=la)
    rb = sync_account(store, b, sb, TODAY, sleep=lb)
    assert ra.error == "auth_expired"
    assert rb.error is None
    assert rb.days_ok == 3
    assert len(store.query(b, "daily_hrv")) == 3
    assert len(store.query(a, "daily_hrv")) == 0
    assert [r["error"] for r in store.query(a, "sync_log")] == ["auth_expired"]
    assert [r["error"] for r in store.query(b, "sync_log")] == [None]


# ---------------------------------------------------------------- 导入


def write_raw_dir(root: Path, days: list[date]) -> int:
    """按 scripts/backfill_raw.py 的目录结构写原始 JSON，返回 .json 文件数。"""
    n = 0

    def put(kind: str, key: str, payload: Any) -> None:
        nonlocal n
        d = root / kind
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{key}.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        n += 1

    put("meta", "profile", load("profile"))
    put("meta", "devices", load("devices"))
    start, end = min(days), max(days)
    key = f"{start}_{end}"
    acts = [a for a in load("activities") if start <= date.fromisoformat(a["startTimeGMT"][:10])]
    put("activities", key, acts)
    put("weigh_ins", key, load("weigh_ins"))
    for a in acts:
        put("activity_hr_zones", str(a["activityId"]), load("activity_hr_zones"))
    for day in days:
        for kind in DAILY_KINDS:
            put(kind, day.isoformat(), daily_payload(kind, day))
    (root / "backfill.log").write_text("INFO 完成：有数据 0 项\n", encoding="utf-8")
    return n


def test_import_raw_dir_matches_online_sync(tmp_path: Path) -> None:
    """导入：import-raw 能导入 backfill_raw.py 保存的目录，结果与在线同步相同。"""
    days = days_back(3)
    n_files = write_raw_dir(tmp_path / "me", days)

    imported = Store(tmp_path / "imported.db")
    ia = imported.add_account("me", "cn", "Asia/Shanghai")
    assert import_raw_dir(imported, ia, tmp_path / "me") == n_files

    online = Store(":memory:")
    oa = online.add_account("me", "cn", "Asia/Shanghai")
    src, slp = source_and_sleep()
    backfill_account(online, oa, src, TODAY, 3, sleep=slp)

    got, want = snapshot(imported, ia), snapshot(online, oa)
    assert want["daily_hrv"] and want["activity"] and want["hr_sample"]
    assert got == want
    for day in days:
        for kind in DAILY_KINDS:
            assert imported.has_raw(ia, kind, day.isoformat()), (kind, day)
    assert imported.latest_day(ia) == TODAY


def test_import_raw_dir_twice_is_idempotent(tmp_path: Path) -> None:
    """导入 + 幂等：同一目录导入两次，行数不变。"""
    write_raw_dir(tmp_path / "me", days_back(3))
    store = Store(":memory:")
    a = store.add_account("me", "cn", "Asia/Shanghai")
    import_raw_dir(store, a, tmp_path / "me")
    before = row_counts(store, a)
    import_raw_dir(store, a, tmp_path / "me")
    assert row_counts(store, a) == before


# ---------------------------------------------------------------- 饮食


@pytest.mark.parametrize(
    "nutrition", [None, {}, "fixture"], ids=["none", "empty_dict", "empty_meal_lists"]
)
def test_nutrition_empty_writes_no_row(store: Store, acc: int, nutrition: Any) -> None:
    """饮食：营养接口返回空时 daily_nutrition 不写入行，不影响其他数据。"""

    def daily(kind: str, day: date) -> Any:
        if kind == "nutrition":
            return daily_payload("nutrition", day) if nutrition == "fixture" else nutrition
        return daily_payload(kind, day)

    src = FakeSource(daily=daily)
    result = backfill_account(store, acc, src, TODAY, 3, sleep=FakeSleep())
    assert store.query(acc, "daily_nutrition") == []
    assert len(store.query(acc, "daily_hrv")) == 3
    assert len(store.query(acc, "daily_sleep")) == 3
    assert len(store.query(acc, "daily_stats")) == 3
    assert result.days_failed == 0
    assert result.error is None


def test_nutrition_error_does_not_affect_other_data(store: Store, acc: int) -> None:
    """饮食：营养接口报错时 daily_nutrition 不写入行，同一天的其他数据照常保存。"""

    def fail(name: str, args: tuple[Any, ...]) -> BaseException | None:
        if name == "fetch_daily" and args[0] == "nutrition":
            return RuntimeError("nutrition endpoint 403 (no Connect+ subscription)")
        return None

    src = FakeSource(fail=fail)
    result = backfill_account(store, acc, src, TODAY, 3, sleep=FakeSleep())
    assert store.query(acc, "daily_nutrition") == []
    assert len(store.query(acc, "daily_hrv")) == 3
    assert len(store.query(acc, "daily_sleep")) == 3
    assert len(store.query(acc, "daily_stats")) == 3
    assert len(store.query(acc, "hr_sample")) == 9
    assert result.error is None


# ---------------------------------------------------------------- 不访问网络


def test_no_network_guard_active() -> None:
    """测试不访问网络：conftest 的 autouse 守卫会让任何联网尝试失败。"""
    with pytest.raises(RuntimeError, match="network"):
        socket.create_connection(("example.com", 443), timeout=1)
    with pytest.raises(RuntimeError, match="network"):
        socket.getaddrinfo("example.com", 443)


def test_fake_source_satisfies_protocol() -> None:
    """测试不访问网络：假 DataSource 实现了规格里 DataSource 协议的全部方法。"""
    for name in (
        "fetch_daily",
        "fetch_activities",
        "fetch_activity_zones",
        "fetch_weigh_ins",
        "fetch_profile",
        "fetch_devices",
    ):
        assert hasattr(source_mod.DataSource, name), name
        assert callable(getattr(FakeSource(), name))
