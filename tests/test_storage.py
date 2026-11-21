"""storage/db.py（Store）的验收测试。

对应验收标准：
- 幂等：同一天写两次，各表行数不变，内容更新为最新值；心率点按时间戳去重
- 原始数据：原始 JSON 存进 raw_payload，并能单独从 raw_payload 重建结构化表
- 区域：每个账号保存自己的 region
- 多账号隔离：两个账号写入同一天的数据互不覆盖；存储层的每个查询函数都必须传 account_id
- 安全：数据库路径在 .gitignore 范围内
"""

from __future__ import annotations

import inspect
import shutil
import subprocess
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from fakes import DAILY_KINDS, daily_payload, load
from garmin_recovery.storage.db import Store

from garmin_recovery.ingest import parse

DAY = date(2026, 11, 20)
TZ = "Asia/Shanghai"
REPO = Path(__file__).resolve().parent.parent


def daily_rows(day: date, bump: int = 0) -> list[Any]:
    """用 parse_* 从 fixture 生成某天的全部每日结构化行（hrv/sleep/stats/心率点）。"""
    rows: list[Any] = [
        parse.parse_hrv(day, daily_payload("hrv", day, bump)),
        parse.parse_sleep(day, daily_payload("sleep", day, bump)),
        parse.parse_stats(day, daily_payload("stats", day, bump)),
    ]
    rows += parse.parse_heart_rates(daily_payload("heart_rates", day, bump))
    return [r for r in rows if r is not None]


def other_rows() -> list[Any]:
    """运动、心率区间、体重、资料行。"""
    rows: list[Any] = list(parse.parse_activities(load("activities"), TZ))
    rows += parse.parse_hr_zones("1234567890", load("activity_hr_zones"))
    rows += parse.parse_weigh_ins(load("weigh_ins"))
    profile = parse.parse_profile(load("profile"))
    assert profile is not None
    rows.append(profile)
    return rows


ALL_TABLES = (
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


def counts(store: Store, account_id: int) -> dict[str, int]:
    return {t: len(store.query(account_id, t)) for t in ALL_TABLES}


# ---------------------------------------------------------------- 账号


def test_add_get_list_accounts_with_region() -> None:
    """区域：每个账号保存自己的 region/timezone；cn 和 global 账号可以共存。"""
    store = Store(":memory:")
    a = store.add_account("me", "cn", "Asia/Shanghai")
    b = store.add_account("wife", "global", "Europe/Berlin", tokenstore="/tmp/x-token")  # noqa: S108
    assert isinstance(a, int) and isinstance(b, int) and a != b
    me = store.get_account("me")
    wife = store.get_account("wife")
    assert me is not None and wife is not None
    assert (me.id, me.name, me.region, me.timezone) == (a, "me", "cn", "Asia/Shanghai")
    assert (wife.id, wife.region, wife.timezone) == (b, "global", "Europe/Berlin")
    assert store.get_account("nobody") is None
    assert sorted(acc.name for acc in store.list_accounts()) == ["me", "wife"]


def test_store_file_path(tmp_path: Path) -> None:
    """Store 可以用文件路径打开，重新打开后数据仍在。"""
    path = tmp_path / "garmin.db"
    s1 = Store(path)
    aid = s1.add_account("me", "cn", "Asia/Shanghai")
    s1.upsert(aid, daily_rows(DAY))
    del s1
    s2 = Store(str(path))
    acc = s2.get_account("me")
    assert acc is not None
    assert len(s2.query(acc.id, "daily_hrv")) == 1


# ---------------------------------------------------------------- 写入与查询


def test_upsert_writes_each_row_type_to_its_table(store: Store, account_id: int) -> None:
    """upsert 按行类型写入对应表，query 返回表字段。"""
    store.upsert(account_id, daily_rows(DAY) + other_rows())
    c = counts(store, account_id)
    assert c["daily_hrv"] == 1
    assert c["daily_sleep"] == 1
    assert c["daily_stats"] == 1
    assert c["hr_sample"] == 3
    assert c["activity"] == 2
    assert c["activity_hr_zone"] == 5
    assert c["weigh_in"] == 2
    assert c["profile"] == 1
    assert c["daily_nutrition"] == 0

    hrv = store.query(account_id, "daily_hrv")[0]
    assert str(hrv["day"]) == "2026-11-20"
    assert hrv["last_night_avg"] == 50
    assert hrv["status"] == "BALANCED"
    sleep = store.query(account_id, "daily_sleep")[0]
    assert sleep["start_utc"] == "2026-11-19T14:05:00Z"
    assert sleep["total_s"] == 25200
    stats = store.query(account_id, "daily_stats")[0]
    assert stats["resting_hr"] == 52
    profile = store.query(account_id, "profile")[0]
    assert profile["max_hr"] is None
    assert profile["birth_year"] == 1990


def test_null_values_stored_as_null(store: Store, account_id: int) -> None:
    """解析：字段缺失时存 NULL（写库后仍为 NULL，不变成 0）。"""
    raw = load("hrv")
    raw["hrvSummary"]["lastNightAvg"] = None
    row = parse.parse_hrv(DAY, raw)
    stats_raw = load("stats")
    stats_raw["averageStressLevel"] = -1
    stats = parse.parse_stats(DAY, stats_raw)
    store.upsert(account_id, [row, stats])
    assert store.query(account_id, "daily_hrv")[0]["last_night_avg"] is None
    assert store.query(account_id, "daily_hrv")[0]["status"] == "BALANCED"
    assert store.query(account_id, "daily_stats")[0]["avg_stress"] is None


def test_query_date_range(store: Store, account_id: int) -> None:
    """query 的 start/end 按 day 过滤（包含两端）。"""
    for d in (date(2026, 11, 18), date(2026, 11, 19), date(2026, 11, 20)):
        store.upsert(account_id, daily_rows(d))
    rows = store.query(account_id, "daily_hrv", start=date(2026, 11, 19), end=date(2026, 11, 20))
    assert sorted(str(r["day"]) for r in rows) == ["2026-11-19", "2026-11-20"]
    rows = store.query(account_id, "daily_hrv", start=date(2026, 11, 20))
    assert [str(r["day"]) for r in rows] == ["2026-11-20"]
    rows = store.query(account_id, "daily_hrv", end=date(2026, 11, 18))
    assert [str(r["day"]) for r in rows] == ["2026-11-18"]


# ---------------------------------------------------------------- 幂等


def test_idempotent_upsert_same_day_updates_values(store: Store, account_id: int) -> None:
    """幂等：同一天写两次，各表行数不变，内容更新为最新值。"""
    store.upsert(account_id, daily_rows(DAY) + other_rows())
    before = counts(store, account_id)
    store.upsert(account_id, daily_rows(DAY, bump=5) + other_rows())
    assert counts(store, account_id) == before
    assert store.query(account_id, "daily_hrv")[0]["last_night_avg"] == 55
    assert store.query(account_id, "daily_stats")[0]["resting_hr"] == 57
    assert store.query(account_id, "daily_sleep")[0]["score"] == 87


def test_idempotent_hr_samples_dedup_by_timestamp(store: Store, account_id: int) -> None:
    """幂等：心率点按时间戳去重，重复写入时 bpm 更新为最新值。"""
    store.upsert(account_id, parse.parse_heart_rates(daily_payload("heart_rates", DAY)))
    store.upsert(account_id, parse.parse_heart_rates(daily_payload("heart_rates", DAY, bump=2)))
    rows = store.query(account_id, "hr_sample")
    assert len(rows) == 3
    assert len({r["ts_utc"] for r in rows}) == 3
    assert sorted(r["bpm"] for r in rows) == [60, 62, 63]


def test_idempotent_activity_and_zones(store: Store, account_id: int) -> None:
    """幂等：运动和心率区间重复写入不产生重复行，内容更新。"""
    store.upsert(account_id, other_rows())
    acts = load("activities")
    acts[0]["averageHR"] = 150
    store.upsert(account_id, parse.parse_activities(acts, TZ))
    store.upsert(account_id, parse.parse_hr_zones("1234567890", load("activity_hr_zones")))
    store.upsert(account_id, [parse.parse_profile(load("profile"))])
    assert len(store.query(account_id, "activity")) == 2
    assert len(store.query(account_id, "activity_hr_zone")) == 5
    assert len(store.query(account_id, "profile")) == 1
    run = next(r for r in store.query(account_id, "activity") if str(r["id"]) == "1234567890")
    assert run["avg_hr"] == 150


# ---------------------------------------------------------------- 原始数据


def test_save_raw_iter_raw_has_raw(store: Store, account_id: int) -> None:
    """原始数据：save_raw 存进 raw_payload，has_raw/iter_raw 能读回；同 key 重存只保留最新。"""
    payload = daily_payload("hrv", DAY)
    assert not store.has_raw(account_id, "hrv", "2026-11-20")
    store.save_raw(account_id, "hrv", "2026-11-20", payload)
    assert store.has_raw(account_id, "hrv", "2026-11-20")
    assert not store.has_raw(account_id, "stats", "2026-11-20")
    newer = daily_payload("hrv", DAY, bump=3)
    store.save_raw(account_id, "hrv", "2026-11-20", newer)
    items = list(store.iter_raw(account_id))
    assert items == [("hrv", "2026-11-20", newer)]


def test_latest_day(store: Store, account_id: int) -> None:
    """增量的基础：latest_day 返回有原始每日数据的最后一天；没有数据时为 None。"""
    assert store.latest_day(account_id) is None
    store.save_raw(account_id, "hrv", "2026-11-15", daily_payload("hrv", date(2026, 11, 15)))
    store.save_raw(account_id, "stats", "2026-11-17", daily_payload("stats", date(2026, 11, 17)))
    assert store.latest_day(account_id) == date(2026, 11, 17)


def test_rebuild_daily_tables_from_raw(store: Store, account_id: int) -> None:
    """原始数据：只有 raw_payload 时，rebuild 能重建每日结构化表。"""
    for kind in DAILY_KINDS:
        store.save_raw(account_id, kind, DAY.isoformat(), daily_payload(kind, DAY))
    store.rebuild(account_id)
    c = counts(store, account_id)
    assert c["daily_hrv"] == 1
    assert c["daily_sleep"] == 1
    assert c["daily_stats"] == 1
    assert c["hr_sample"] == 3
    assert c["daily_nutrition"] == 0  # 饮食本期只存原始 JSON，不解析
    assert store.query(account_id, "daily_hrv")[0]["last_night_avg"] == 50


def test_rebuild_clears_rows_not_backed_by_raw(store: Store, account_id: int) -> None:
    """原始数据：rebuild 先清空该账号的结构化表，再从 raw 重建（不残留旧行）。"""
    store.upsert(account_id, daily_rows(date(2026, 11, 10)))
    store.save_raw(account_id, "hrv", DAY.isoformat(), daily_payload("hrv", DAY))
    store.rebuild(account_id)
    assert [str(r["day"]) for r in store.query(account_id, "daily_hrv")] == ["2026-11-20"]
    assert store.query(account_id, "hr_sample") == []


def test_log_sync_written(store: Store, account_id: int) -> None:
    """限流/认证：log_sync 写入 sync_log，可按账号查询。"""
    store.log_sync(account_id, "2026-11-20T01:00:00Z", "2026-11-20T01:05:00Z", 3, 1, "rate_limited")
    rows = store.query(account_id, "sync_log")
    assert len(rows) == 1
    assert rows[0]["days_ok"] == 3
    assert rows[0]["days_failed"] == 1
    assert rows[0]["error"] == "rate_limited"


# ---------------------------------------------------------------- 多账号隔离


def test_multi_account_same_day_isolated(store: Store) -> None:
    """多账号隔离：两个账号写入同一天的数据互不覆盖。"""
    a = store.add_account("me", "cn", "Asia/Shanghai")
    b = store.add_account("wife", "cn", "Asia/Shanghai")
    store.upsert(a, daily_rows(DAY) + other_rows())
    store.upsert(b, daily_rows(DAY, bump=10) + other_rows())
    assert store.query(a, "daily_hrv")[0]["last_night_avg"] == 50
    assert store.query(b, "daily_hrv")[0]["last_night_avg"] == 60
    # 同样的时间戳、同样的运动 ID 在两个账号下各自一份
    assert counts(store, a) == counts(store, b)
    assert sorted(r["bpm"] for r in store.query(a, "hr_sample")) == [58, 60, 61]
    assert sorted(r["bpm"] for r in store.query(b, "hr_sample")) == [68, 70, 71]


def test_multi_account_raw_isolated(store: Store) -> None:
    """多账号隔离：原始数据、latest_day、has_raw 按账号区分。"""
    a = store.add_account("me", "cn", "Asia/Shanghai")
    b = store.add_account("wife", "global", "Asia/Shanghai")
    store.save_raw(a, "hrv", "2026-11-20", daily_payload("hrv", DAY))
    assert store.has_raw(a, "hrv", "2026-11-20")
    assert not store.has_raw(b, "hrv", "2026-11-20")
    assert store.latest_day(b) is None
    assert list(store.iter_raw(b)) == []


def test_multi_account_rebuild_does_not_touch_other_account(store: Store) -> None:
    """多账号隔离：rebuild 一个账号不影响另一个账号的结构化表。"""
    a = store.add_account("me", "cn", "Asia/Shanghai")
    b = store.add_account("wife", "cn", "Asia/Shanghai")
    store.save_raw(a, "hrv", DAY.isoformat(), daily_payload("hrv", DAY))
    store.upsert(b, daily_rows(DAY, bump=10))
    store.rebuild(a)
    assert store.query(b, "daily_hrv")[0]["last_night_avg"] == 60
    assert len(store.query(b, "hr_sample")) == 3


@pytest.mark.parametrize(
    "method",
    ["save_raw", "iter_raw", "upsert", "query", "latest_day", "has_raw", "log_sync", "rebuild"],
)
def test_every_storage_function_requires_account_id(method: str) -> None:
    """多账号隔离：存储层每个按账号读写的函数第一个参数都是必填的 account_id。"""
    params = list(inspect.signature(getattr(Store, method)).parameters.values())
    assert params[0].name == "self"
    first = params[1]
    assert first.name == "account_id"
    assert first.default is inspect.Parameter.empty


# ---------------------------------------------------------------- 安全


@pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")
@pytest.mark.parametrize("path", ["data/garmin.db", "data/raw/me/hrv/2026-11-20.json", "x.db"])
def test_db_path_is_gitignored(path: str) -> None:
    """安全：默认数据库路径（GARMIN_DB_PATH=data/garmin.db）和原始数据在 .gitignore 范围内。"""
    res = subprocess.run(  # noqa: S603
        ["git", "check-ignore", "-q", "--no-index", path],  # noqa: S607
        cwd=REPO,
        check=False,
    )
    assert res.returncode == 0, f"{path} is not ignored by .gitignore"
