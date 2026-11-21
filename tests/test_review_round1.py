"""规格「审查修复第 1 轮」（Codex 在 PR #3 提出）的回归测试。

1. 重新拉取时撤销失效记录
2. rebuild 按抓取先后重放
3. 认证失败也写 sync_log：sync.log_auth_failure
4. 按账号时区计算"今天"：sync.local_today
"""

from __future__ import annotations

import copy
import json
from datetime import UTC, date, datetime, timedelta, timezone
from typing import Any

import pytest
from fakes import daily_payload, load, source_and_sleep

from garmin_recovery import sync
from garmin_recovery.storage.db import Store
from garmin_recovery.sync import SyncResult, backfill_account, sync_account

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
RUN_ID = "1234567890"  # fixture 运动：startTimeGMT 2026-11-19 23:30
WALK_ID = "1234567891"  # fixture 运动：startTimeGMT 2026-11-18 17:00


# ---------------------------------------------------------------- 辅助


def snapshot(store: Store, account_id: int, tables: tuple[str, ...] = TABLES) -> dict[str, Any]:
    """结构化表内容（去掉 account_id 和时间戳类易变字段），用于比较。"""
    out: dict[str, list[str]] = {}
    for t in tables:
        out[t] = sorted(
            json.dumps(
                {k: v for k, v in r.items() if k not in VOLATILE}, sort_keys=True, default=str
            )
            for r in store.query(account_id, t)
        )
    return out


def assert_matches_rebuild(
    store: Store, account_id: int, tables: tuple[str, ...] = TABLES
) -> dict[str, Any]:
    """在线同步后的结构化表 == 对该账号 rebuild 之后的结果。返回 rebuild 前的快照。"""
    online = snapshot(store, account_id, tables)
    store.rebuild(account_id)
    assert snapshot(store, account_id, tables) == online
    return online


def ms_to_utc(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def override_daily(target_kind: str, target_day: date, payload: Any) -> Any:
    """返回一个 daily 回调：(target_kind, target_day) 返回 payload，其余用默认 fixture。"""

    def daily(kind: str, day: date) -> Any:
        if kind == target_kind and day == target_day:
            return copy.deepcopy(payload)
        return daily_payload(kind, day)

    return daily


@pytest.fixture
def two_accounts(store: Store) -> tuple[int, int]:
    """账号 a（被测）和账号 b（对照），都先补拉 3 天（today-2 ~ today）。"""
    a = store.add_account("me", "cn", "Asia/Shanghai")
    b = store.add_account("wife", "cn", "Asia/Shanghai")
    for acc in (a, b):
        src, slp = source_and_sleep()
        r = backfill_account(store, acc, src, TODAY, 3, sleep=slp)
        assert r.error is None and r.days_failed == 0
    return a, b


# ---------------------------------------------------------------- 第 1 条：撤销失效记录


def test_resync_hr_point_becomes_null_is_removed(
    store: Store, two_accounts: tuple[int, int]
) -> None:
    """审查修复第 1 轮 第 1 条：某天第一个心率点变成 null 后重新同步，该点从 hr_sample 消失。

    另一个账号不受影响；在线结果 == rebuild 结果。
    """
    a, b = two_accounts
    other_before = snapshot(store, b)
    hr = daily_payload("heart_rates", TODAY)
    first_ts, first_bpm = hr["heartRateValues"][0]
    assert first_bpm is not None
    gone = ms_to_utc(first_ts)
    before = store.query(a, "hr_sample")
    assert gone in {r["ts_utc"] for r in before}

    hr["heartRateValues"][0][1] = None
    src, slp = source_and_sleep(daily=override_daily("heart_rates", TODAY, hr))
    result = sync_account(store, a, src, TODAY, sleep=slp)
    assert result.error is None
    assert ("heart_rates", TODAY) in src.daily_requests()

    after = store.query(a, "hr_sample")
    assert gone not in {r["ts_utc"] for r in after}
    assert len(after) == len(before) - 1
    assert_matches_rebuild(store, a)
    assert snapshot(store, b) == other_before


@pytest.mark.parametrize("kind,table", [("sleep", "daily_sleep"), ("hrv", "daily_hrv")])
def test_resync_daily_response_becomes_none_removes_row(
    store: Store, two_accounts: tuple[int, int], kind: str, table: str
) -> None:
    """审查修复第 1 轮 第 1 条：某天睡眠（或 HRV）响应变成 None 后重新同步，该天的行消失。

    其他天、另一个账号不受影响；在线结果 == rebuild 结果。
    """
    a, b = two_accounts
    other_before = snapshot(store, b)
    days_before = {str(r["day"]) for r in store.query(a, table)}
    assert TODAY.isoformat() in days_before

    src, slp = source_and_sleep(daily=override_daily(kind, TODAY, None))
    result = sync_account(store, a, src, TODAY, sleep=slp)
    assert result.error is None
    assert (kind, TODAY) in src.daily_requests()

    days_after = {str(r["day"]) for r in store.query(a, table)}
    assert days_after == days_before - {TODAY.isoformat()}
    assert_matches_rebuild(store, a)
    assert snapshot(store, b) == other_before


def test_resync_activity_removed_from_same_range_disappears(
    store: Store, two_accounts: tuple[int, int]
) -> None:
    """审查修复第 1 轮 第 1 条：同一日期范围重新拉取运动列表，其中一个运动消失 → activity 行消失。

    补拉 3 天与随后的增量 sync 都是 today-2 ~ today（不足 28 天，一块），raw key 相同
    （规格缺口决议第 8 条：key=<开始日期>_<结束日期>），因此新列表覆盖旧列表。
    心率区间的 raw 按运动 ID 单独保存且没有被覆盖，规格未规定是否删除，这里不比较 activity_hr_zone。
    """
    a, b = two_accounts
    other_before = snapshot(store, b)
    key = f"{TODAY - timedelta(days=2)}_{TODAY}"
    assert store.has_raw(a, "activities", key)
    assert {str(r["id"]) for r in store.query(a, "activity")} == {RUN_ID, WALK_ID}

    remaining = [x for x in load("activities") if str(x["activityId"]) == RUN_ID]
    src, slp = source_and_sleep(activities=remaining)
    result = sync_account(store, a, src, TODAY, sleep=slp)
    assert result.error is None
    assert (TODAY - timedelta(days=2), TODAY) in src.calls_of("fetch_activities")

    assert {str(r["id"]) for r in store.query(a, "activity")} == {RUN_ID}
    assert_matches_rebuild(store, a, tuple(t for t in TABLES if t != "activity_hr_zone"))
    assert snapshot(store, b) == other_before


def test_resync_revocation_only_touches_own_account(store: Store) -> None:
    """审查修复第 1 轮 第 1 条：只影响本账号——两个账号同一天、同一时间戳的数据，

    a 重新同步后心率点/睡眠/运动被撤销，b 的同名行（同时间戳、同运动 ID）全部保留。
    """
    a = store.add_account("me", "cn", "Asia/Shanghai")
    b = store.add_account("wife", "cn", "Asia/Shanghai")
    for acc in (a, b):
        src, slp = source_and_sleep()
        backfill_account(store, acc, src, TODAY, 3, sleep=slp)
    b_before = snapshot(store, b)

    hr = daily_payload("heart_rates", TODAY)
    hr["heartRateValues"][0][1] = None

    def daily(kind: str, day: date) -> Any:
        if day == TODAY and kind == "heart_rates":
            return copy.deepcopy(hr)
        if day == TODAY and kind == "sleep":
            return None
        return daily_payload(kind, day)

    src, slp = source_and_sleep(daily=daily, activities=[])
    sync_account(store, a, src, TODAY, sleep=slp)

    assert len(store.query(a, "hr_sample")) == len(store.query(b, "hr_sample")) - 1
    assert len(store.query(a, "daily_sleep")) == len(store.query(b, "daily_sleep")) - 1
    assert store.query(a, "activity") == []
    assert snapshot(store, b) == b_before
    store.rebuild(b)
    assert snapshot(store, b) == b_before


# ---------------------------------------------------------------- 第 2 条：rebuild 按抓取先后重放


def test_rebuild_replays_by_fetch_order_after_two_backfills(store: Store, account_id: int) -> None:
    """审查修复第 1 轮 第 2 条：先补拉 3 天，再补拉 10 天，第二次运动 averageHR 改成 199。

    两次的运动 raw key 不同（11-18_11-20 与 11-11_11-20），都包含同一运动；后抓取的胜出：
    在线表是 199，rebuild 后仍是 199。两次补拉可能在同一秒内完成，测试不 sleep。
    """
    src1, slp1 = source_and_sleep()
    backfill_account(store, account_id, src1, TODAY, 3, sleep=slp1)
    hr_by_id = {str(r["id"]): r["avg_hr"] for r in store.query(account_id, "activity")}
    assert hr_by_id[RUN_ID] == 145

    acts = load("activities")
    for x in acts:
        if str(x["activityId"]) == RUN_ID:
            x["averageHR"] = 199
    src2, slp2 = source_and_sleep(activities=acts)
    r = backfill_account(store, account_id, src2, TODAY, 10, sleep=slp2)
    assert r.error is None

    hr_by_id = {str(r["id"]): r["avg_hr"] for r in store.query(account_id, "activity")}
    assert hr_by_id[RUN_ID] == 199
    store.rebuild(account_id)
    hr_by_id = {str(r["id"]): r["avg_hr"] for r in store.query(account_id, "activity")}
    assert hr_by_id[RUN_ID] == 199
    assert_matches_rebuild(store, account_id)


@pytest.mark.parametrize(
    "keys",
    [
        ("2026-11-18_2026-11-20", "2026-11-11_2026-11-20"),
        ("2026-11-11_2026-11-20", "2026-11-18_2026-11-20"),
    ],
    ids=["later-key-first", "earlier-key-first"],
)
def test_rebuild_last_saved_raw_wins_regardless_of_key_order(
    store: Store, account_id: int, keys: tuple[str, str]
) -> None:
    """审查修复第 1 轮 第 2 条：rebuild 按 fetched_at 升序重放，与 key 的字典序无关。

    两份 raw 先后 save_raw（中间不等待），都含同一运动；rebuild 后是后保存的那份的值。
    """
    for key, hr in zip(keys, (150, 199), strict=True):
        acts = load("activities")
        for x in acts:
            if str(x["activityId"]) == RUN_ID:
                x["averageHR"] = hr
        store.save_raw(account_id, "activities", key, acts)
    store.rebuild(account_id)
    hr_by_id = {str(r["id"]): r["avg_hr"] for r in store.query(account_id, "activity")}
    assert hr_by_id[RUN_ID] == 199


# ---------------------------------------------------------------- 第 3 条：log_auth_failure


def test_log_auth_failure_writes_sync_log_and_returns_result(store: Store) -> None:
    """审查修复第 1 轮 第 3 条：log_auth_failure 写一行 error="auth_expired"、days_ok=0、

    days_failed=0 的 sync_log，返回对应的 SyncResult；只影响该账号。
    """
    a = store.add_account("me", "cn", "Asia/Shanghai")
    b = store.add_account("wife", "cn", "Asia/Shanghai")
    result = sync.log_auth_failure(store, a)
    assert isinstance(result, SyncResult)
    assert (result.days_ok, result.days_failed, result.failed_days, result.error) == (
        0,
        0,
        [],
        "auth_expired",
    )
    logs = store.query(a, "sync_log")
    assert len(logs) == 1
    assert logs[0]["error"] == "auth_expired"
    assert logs[0]["days_ok"] == 0
    assert logs[0]["days_failed"] == 0
    assert store.query(b, "sync_log") == []

    sync.log_auth_failure(store, a)
    assert [r["error"] for r in store.query(a, "sync_log")] == ["auth_expired", "auth_expired"]
    assert store.query(b, "sync_log") == []


# ---------------------------------------------------------------- 第 4 条：local_today

NOW_UTC = datetime(2026, 11, 20, 23, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    "tz,expected",
    [
        ("Asia/Shanghai", date(2026, 11, 21)),
        ("UTC", date(2026, 11, 20)),
        ("America/Los_Angeles", date(2026, 11, 20)),
    ],
)
def test_local_today_from_utc_now(tz: str, expected: date) -> None:
    """审查修复第 1 轮 第 4 条：now = 2026-11-20 23:00 UTC 时按账号时区计算"今天"。"""
    assert sync.local_today(tz, NOW_UTC) == expected


@pytest.mark.parametrize(
    "tz,expected",
    [
        ("Asia/Shanghai", date(2026, 11, 21)),
        ("UTC", date(2026, 11, 20)),
        ("America/Los_Angeles", date(2026, 11, 20)),
    ],
)
def test_local_today_from_other_timezone_now(tz: str, expected: date) -> None:
    """审查修复第 1 轮 第 4 条：now 是其他时区的带时区 datetime（同一时刻），结果相同。

    2026-11-20 23:00 UTC == 2026-11-21 08:00 +09:00 == 2026-11-20 13:00 -10:00。
    """
    tokyo = NOW_UTC.astimezone(timezone(timedelta(hours=9)))
    hawaii = NOW_UTC.astimezone(timezone(timedelta(hours=-10)))
    assert tokyo.date() == date(2026, 11, 21) and hawaii.date() == date(2026, 11, 20)
    assert sync.local_today(tz, tokyo) == expected
    assert sync.local_today(tz, hawaii) == expected


def test_local_today_default_now() -> None:
    """审查修复第 1 轮 第 4 条：now 为 None 时返回当前日期（只检查类型和 ±1 天的合理范围）。"""
    lo = datetime.now(UTC).date() - timedelta(days=1)
    result = sync.local_today("Asia/Shanghai")
    hi = datetime.now(UTC).date() + timedelta(days=1)
    assert type(result) is date
    assert lo <= result <= hi
    assert type(sync.local_today("UTC", None)) is date
