"""规格「审查修复第 2 轮」（Codex 复审 PR #3 提出）的回归测试。

1. 按日期范围拉取的数据（kind=activities / weigh_ins，key=<s>_<e>）是该范围的权威版本：
   写入时先删除本账号在 [s, e] 内的已有记录（按账号时区判断日期），再写入这次解析出的记录
2. rebuild 按 fetched_at 升序逐条重放，每条套用第 1 条规则 → 在线结果 == rebuild 结果
3. activity_hr_zone 不受影响

本地日期（Asia/Shanghai）：fixture 运动 RUN startTimeGMT 11-19 23:30 → 11-20；
WALK startTimeGMT 11-18 17:00 → 11-19。
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from fakes import FakeSleep, FakeSource, load, source_and_sleep
from test_review_round1 import RUN_ID, WALK_ID, assert_matches_rebuild, snapshot

from garmin_recovery.storage.db import Store
from garmin_recovery.sync import backfill_account, sync_account

TODAY = date(2026, 11, 20)
SHANGHAI = ZoneInfo("Asia/Shanghai")


# ---------------------------------------------------------------- 辅助


def make_activity(aid: int, start_gmt: str, avg_hr: int = 140) -> dict[str, Any]:
    """以 fixture 第一条运动为模板生成一条运动（startTimeGMT 为 "YYYY-MM-DD HH:MM:SS"）。"""
    a = copy.deepcopy(load("activities")[0])
    a["activityId"] = aid
    a["startTimeGMT"] = start_gmt
    a["averageHR"] = avg_hr
    return a


def with_hr(a: dict[str, Any], avg_hr: int) -> dict[str, Any]:
    b = copy.deepcopy(a)
    b["averageHR"] = avg_hr
    return b


def acts(store: Store, account_id: int) -> dict[str, int]:
    """activity 表：{运动 ID: avg_hr}。"""
    return {str(r["id"]): r["avg_hr"] for r in store.query(account_id, "activity")}


def local_day(start_gmt: str) -> date:
    utc = datetime.strptime(start_gmt, "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC)
    return utc.astimezone(SHANGHAI).date()


def apply_range_rule(
    expected: dict[str, int], s: date, e: date, returned: list[dict[str, Any]]
) -> dict[str, int]:
    """规格第 2 轮第 1 条的参照模型：删除 day ∈ [s, e] 的记录，再写入这次返回的记录。"""
    out = {aid: hr for aid, hr in expected.items() if not (s <= local_day(POOL_START[aid]) <= e)}
    for a in returned:
        out[str(a["activityId"])] = a["averageHR"]
    return out


def fake_returned(activities: list[dict[str, Any]], s: date, e: date) -> list[dict[str, Any]]:
    """与 FakeSource.fetch_activities 相同的过滤（按 startTimeGMT 的日期）。"""
    return [a for a in activities if s <= date.fromisoformat(a["startTimeGMT"][:10]) <= e]


# 运动池（本地日期为上海时间）
A1 = make_activity(1001, "2026-11-12 02:00:00", 120)  # 11-12
A2 = make_activity(1002, "2026-11-19 23:30:00", 145)  # 11-20
A3 = make_activity(1003, "2026-11-18 17:00:00", 128)  # 11-19（GMT 11-18）
A4 = make_activity(1004, "2026-11-17 16:30:00", 135)  # 11-18 00:30（GMT 11-17）
A5 = make_activity(1005, "2026-11-19 02:00:00", 150)  # 11-19
POOL_START = {str(a["activityId"]): a["startTimeGMT"] for a in (A1, A2, A3, A4, A5)}


@dataclass
class Step:
    op: str  # "backfill" | "sync"
    today: date
    activities: list[dict[str, Any]]
    expected_range: tuple[date, date]  # 预期这一步唯一的一次 fetch_activities 范围
    days: int = 0


def D(day: int) -> date:  # noqa: N802
    return date(2026, 11, day)


SCENARIOS = {
    "backfill10-backfill3-sync-sync": [
        Step("backfill", D(20), [A1, A2, A3, A4], (D(11), D(20)), days=10),
        Step("backfill", D(20), [with_hr(A2, 150), A3, A5], (D(18), D(20)), days=3),
        # ingest-refetch 澄清 2：库非空时 sync 的范围从 max(today−13, first_day=11-11) 开始
        Step("sync", D(20), [with_hr(A2, 160)], (D(11), D(20))),
        Step("sync", D(21), [], (D(11), D(21))),
    ],
    "sync-backfill10-backfill3": [
        Step("sync", D(20), [A2, A3, A4], (D(14), D(20))),
        Step("backfill", D(20), [A1, with_hr(A2, 170)], (D(11), D(20)), days=10),
        Step("backfill", D(20), [A1, A2, A3, A4, A5], (D(18), D(20)), days=3),
    ],
    "backfill3-backfill10-sync": [
        Step("backfill", D(20), [A2, A3], (D(18), D(20)), days=3),
        Step("backfill", D(20), [A1, with_hr(A3, 99)], (D(11), D(20)), days=10),
        Step("sync", D(22), [A1, A2, A3, with_hr(A5, 155)], (D(11), D(22))),  # 同上
    ],
}


def run_step(store: Store, account_id: int, step: Step) -> FakeSource:
    src, slp = source_and_sleep(activities=step.activities)
    if step.op == "backfill":
        r = backfill_account(store, account_id, src, step.today, step.days, sleep=slp)
    else:
        r = sync_account(store, account_id, src, step.today, sleep=slp)
    assert r.error is None and r.days_failed == 0
    return src


def weigh_entry(ts_gmt: str, grams: float) -> dict[str, Any]:
    utc = datetime.strptime(ts_gmt, "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC)
    return {
        "calendarDate": utc.astimezone(SHANGHAI).date().isoformat(),
        "timestampGMT": int(utc.timestamp() * 1000),
        "weight": grams,
        "bodyFat": None,
        "sourceType": "MANUAL",
    }


def weigh_payload(entries: list[dict[str, Any]]) -> dict[str, Any]:
    """按 calendarDate 分组成 get_weigh_ins 的响应结构（dailyWeightSummaries）。"""
    by_day: dict[str, list[dict[str, Any]]] = {}
    for e in entries:
        by_day.setdefault(e["calendarDate"], []).append(copy.deepcopy(e))
    return {
        "dailyWeightSummaries": [
            {"summaryDate": d, "numOfWeightEntries": len(ms), "allWeightMetrics": ms}
            for d, ms in sorted(by_day.items(), reverse=True)
        ],
        "previousDateWeight": None,
        "nextDateWeight": None,
    }


class WeighSource(FakeSource):
    """体重按 calendarDate（本地日期）落在请求范围内返回；其余同 FakeSource。"""

    def __init__(self, weigh_ins: list[dict[str, Any]], **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.weigh_entries = weigh_ins

    def fetch_weigh_ins(self, start: date, end: date) -> Any:
        self._call("fetch_weigh_ins", start, end)
        return weigh_payload(
            [e for e in self.weigh_entries if start <= date.fromisoformat(e["calendarDate"]) <= end]
        )


def weights(store: Store, account_id: int) -> dict[str, float]:
    return {r["ts_utc"]: r["weight_kg"] for r in store.query(account_id, "weigh_in")}


# ---------------------------------------------------------------- 第 1、2 条：Codex 复现


def test_codex_repro_backfill10_backfill3_empty_sync(store: Store, account_id: int) -> None:
    """审查修复第 2 轮 第 1、2 条：Codex 的复现。

    backfill 20 天（raw key 11-01_11-20，含 RUN、WALK）→ backfill 3 天（11-18_11-20）
    → 运动列表为空的当天 sync（11-07_11-20）。在线 activity 为 0 行，rebuild 后也为 0 行
    （修复前 rebuild 从 11-01_11-20 的旧 raw 里恢复出 2 行）。

    ingest-refetch 澄清 2 之后 sync 的范围从 max(today−13, first_day) 开始；把第一次 backfill
    改为 20 天，保持"sync 的范围比最早那份 raw 窄、且与它重叠"这一复现条件。
    """
    for days in (20, 3):
        src, slp = source_and_sleep()
        r = backfill_account(store, account_id, src, TODAY, days, sleep=slp)
        assert r.error is None
    assert set(acts(store, account_id)) == {RUN_ID, WALK_ID}

    src, slp = source_and_sleep(activities=[])
    r = sync_account(store, account_id, src, TODAY, sleep=slp)
    assert r.error is None
    assert src.calls_of("fetch_activities") == [(D(7), TODAY)]

    assert store.query(account_id, "activity") == []
    store.rebuild(account_id)
    assert store.query(account_id, "activity") == []


# ---------------------------------------------------------------- 第 1、2 条：任意顺序一致


@pytest.mark.parametrize("name", list(SCENARIOS))
def test_online_equals_rebuild_after_every_step(store: Store, account_id: int, name: str) -> None:
    """审查修复第 2 轮 第 1、2 条：不同顺序的同步、补拉组合，每次运动列表不同（新增、删除、

    averageHR 修改）。每一步之后：activity 表 == 按"范围权威"规则推出的预期；
    在线所有结构化表 == rebuild 后的结果。
    """
    expected: dict[str, int] = {}
    for i, step in enumerate(SCENARIOS[name]):
        src = run_step(store, account_id, step)
        assert src.calls_of("fetch_activities") == [step.expected_range], f"step {i}"
        s, e = step.expected_range
        expected = apply_range_rule(expected, s, e, fake_returned(step.activities, s, e))
        assert acts(store, account_id) == expected, f"step {i} online"
        assert_matches_rebuild(store, account_id)
        assert acts(store, account_id) == expected, f"step {i} rebuild"


# ---------------------------------------------------------------- 第 1 条：范围之外保留


def test_range_fetch_keeps_records_outside_range(store: Store, account_id: int) -> None:
    """审查修复第 2 轮 第 1 条：范围 [s, e] 包含两端；s-1 和 e+1 当天的运动保留，

    s 和 e 当天的运动删除。在线与 rebuild 一致。
    """
    before_s = make_activity(2001, "2026-11-16 08:00:00")  # 上海 11-16
    on_s = make_activity(2002, "2026-11-16 16:30:00")  # 上海 11-17 00:30
    on_e = make_activity(2003, "2026-11-18 15:30:00")  # 上海 11-18 23:30
    after_e = make_activity(2004, "2026-11-18 16:30:00")  # 上海 11-19 00:30
    wide = [before_s, on_s, on_e, after_e]
    store.apply_raw(account_id, "activities", "2026-11-11_2026-11-20", wide)
    assert set(acts(store, account_id)) == {"2001", "2002", "2003", "2004"}

    store.apply_raw(account_id, "activities", "2026-11-17_2026-11-18", [])
    assert set(acts(store, account_id)) == {"2001", "2004"}
    store.rebuild(account_id)
    assert set(acts(store, account_id)) == {"2001", "2004"}


def test_sync_keeps_older_activity_outside_range(store: Store, account_id: int) -> None:
    """审查修复第 2 轮 第 1 条：backfill 20 天含 11-03 的运动，之后空列表 sync（11-07~11-20）

    不覆盖 11-03，这条运动在线和 rebuild 后都保留。

    ingest-refetch 澄清 2 之后 sync 的范围从 max(today−13, first_day) 开始，原来 11-12 的运动
    会落在范围内；改为 backfill 20 天、运动放在 11-03，保持"运动在 sync 范围之外"。
    """
    old = make_activity(1000, "2026-11-03 02:00:00", 118)  # 上海 11-03
    src, slp = source_and_sleep(activities=[old, A2])
    backfill_account(store, account_id, src, TODAY, 20, sleep=slp)
    assert "1000" in acts(store, account_id)
    src, slp = source_and_sleep(activities=[])
    sync_account(store, account_id, src, TODAY, sleep=slp)
    assert src.calls_of("fetch_activities") == [(D(7), TODAY)]
    assert "1000" in acts(store, account_id)
    store.rebuild(account_id)
    assert "1000" in acts(store, account_id)


# ---------------------------------------------------------------- 第 1 条：按账号时区


def test_range_uses_account_timezone_for_activity_day(store: Store) -> None:
    """审查修复第 2 轮 第 1 条：日期按账号时区判断（activity.day）。

    WALK：GMT 11-18 17:00 = 上海 11-19 01:00；RUN：GMT 11-19 23:30 = 上海 11-20。
    [11-19, 11-19] 的空范围拉取：上海账号删除 WALK、保留 RUN；
    UTC 账号（WALK.day=11-18，RUN.day=11-19）删除 RUN、保留 WALK。rebuild 后相同。
    """
    sh = store.add_account("me", "cn", "Asia/Shanghai")
    utc = store.add_account("abroad", "global", "UTC")
    for acc in (sh, utc):
        store.apply_raw(acc, "activities", "2026-11-11_2026-11-20", load("activities"))
        assert set(acts(store, acc)) == {RUN_ID, WALK_ID}
        store.apply_raw(acc, "activities", "2026-11-19_2026-11-19", [])
    assert set(acts(store, sh)) == {RUN_ID}
    assert set(acts(store, utc)) == {WALK_ID}
    store.rebuild(sh)
    store.rebuild(utc)
    assert set(acts(store, sh)) == {RUN_ID}
    assert set(acts(store, utc)) == {WALK_ID}


def test_range_uses_account_timezone_for_weigh_in(store: Store) -> None:
    """审查修复第 2 轮 第 1 条：weigh_in 用 ts_utc 换算到账号时区后的日期。

    fixture 体重：GMT 11-18 23:40（上海 11-19 07:40）、GMT 11-19 15:30（上海 11-19 23:30）。
    [11-19, 11-19] 的空范围拉取：上海账号两条都删；UTC 账号只删 11-19 15:30 那条。
    """
    sh = store.add_account("me", "cn", "Asia/Shanghai")
    utc = store.add_account("abroad", "global", "UTC")
    for acc in (sh, utc):
        store.apply_raw(acc, "weigh_ins", "2026-11-11_2026-11-20", load("weigh_ins"))
        assert set(weights(store, acc)) == {"2026-11-18T23:40:00Z", "2026-11-19T15:30:00Z"}
        store.apply_raw(acc, "weigh_ins", "2026-11-19_2026-11-19", weigh_payload([]))
    assert weights(store, sh) == {}
    assert set(weights(store, utc)) == {"2026-11-18T23:40:00Z"}
    store.rebuild(sh)
    store.rebuild(utc)
    assert weights(store, sh) == {}
    assert set(weights(store, utc)) == {"2026-11-18T23:40:00Z"}


# ---------------------------------------------------------------- 第 1、2 条：weigh_ins


def test_weigh_in_missing_from_newer_range_is_deleted(store: Store, account_id: int) -> None:
    """审查修复第 2 轮 第 1、2 条：weigh_ins 同理。

    backfill 20 天体重 W1(11-03)、W2(GMT 11-18 23:40 = 上海 11-19)、W3(11-20)；
    backfill 3 天只返回 W3 且体重改了 → W2 删除、W3 更新、W1 保留；
    空体重 sync（11-07~11-20）→ 只剩 W1。每一步在线 == rebuild。

    ingest-refetch 澄清 2 之后 sync 的范围从 max(today−13, first_day) 开始；原来 W1 在 11-12
    会落进 sync 范围，改为 backfill 20 天、W1 放在 11-03，保持"W1 在 sync 范围之外"。
    """
    w1 = weigh_entry("2026-11-03 00:00:00", 66000.0)
    w2 = weigh_entry("2026-11-18 23:40:00", 65400.0)
    w3 = weigh_entry("2026-11-20 01:00:00", 65000.0)
    assert w2["calendarDate"] == "2026-11-19"
    k1, k2, k3 = "2026-11-03T00:00:00Z", "2026-11-18T23:40:00Z", "2026-11-20T01:00:00Z"

    def run(op: str, entries: list[dict[str, Any]], days: int = 0) -> None:
        slp = FakeSleep()
        src = WeighSource(entries, activities=[])
        if op == "backfill":
            r = backfill_account(store, account_id, src, TODAY, days, sleep=slp)
        else:
            r = sync_account(store, account_id, src, TODAY, sleep=slp)
        assert r.error is None

    run("backfill", [w1, w2, w3], days=20)
    assert weights(store, account_id) == {k1: 66.0, k2: 65.4, k3: 65.0}
    assert_matches_rebuild(store, account_id)

    run("backfill", [dict(w3, weight=64000.0)], days=3)
    assert weights(store, account_id) == {k1: 66.0, k3: 64.0}
    assert_matches_rebuild(store, account_id)
    assert weights(store, account_id) == {k1: 66.0, k3: 64.0}

    run("sync", [])
    assert weights(store, account_id) == {k1: 66.0}
    assert_matches_rebuild(store, account_id)
    assert weights(store, account_id) == {k1: 66.0}


# ---------------------------------------------------------------- 第 1 条：多账号隔离


def test_range_deletion_only_touches_own_account(store: Store) -> None:
    """审查修复第 2 轮 第 1 条：只删除本账号 [s, e] 内的记录。

    两个账号先有相同的运动和体重；a 做空范围拉取后，b 的运动、体重（同 ID、同时间戳）全部保留，
    b rebuild 后也不变。
    """
    a = store.add_account("me", "cn", "Asia/Shanghai")
    b = store.add_account("wife", "cn", "Asia/Shanghai")
    for acc in (a, b):
        src, slp = source_and_sleep()
        backfill_account(store, acc, src, TODAY, 10, sleep=slp)
    b_before = snapshot(store, b)
    assert set(acts(store, b)) == {RUN_ID, WALK_ID} and len(weights(store, b)) == 2

    store.apply_raw(a, "activities", "2026-11-11_2026-11-20", [])
    store.apply_raw(a, "weigh_ins", "2026-11-11_2026-11-20", weigh_payload([]))
    assert acts(store, a) == {} and weights(store, a) == {}
    assert snapshot(store, b) == b_before
    store.rebuild(b)
    assert snapshot(store, b) == b_before
    store.rebuild(a)
    assert acts(store, a) == {} and weights(store, a) == {}


# ---------------------------------------------------------------- 第 3 条：activity_hr_zone


def test_range_deletion_keeps_activity_hr_zones(store: Store, account_id: int) -> None:
    """审查修复第 2 轮 第 3 条：范围删除运动时，activity_hr_zone 不受影响（在线和 rebuild 后）。

    Codex 的复现流程（backfill 10 → backfill 3 → 空列表 sync）。
    """
    for days in (10, 3):
        src, slp = source_and_sleep()
        backfill_account(store, account_id, src, TODAY, days, sleep=slp)
    zones_before = snapshot(store, account_id, ("activity_hr_zone",))
    zone_ids = {str(r["activity_id"]) for r in store.query(account_id, "activity_hr_zone")}
    assert zone_ids == {RUN_ID, WALK_ID}

    src, slp = source_and_sleep(activities=[])
    sync_account(store, account_id, src, TODAY, sleep=slp)
    assert snapshot(store, account_id, ("activity_hr_zone",)) == zones_before
    store.rebuild(account_id)
    assert snapshot(store, account_id, ("activity_hr_zone",)) == zones_before

    store.apply_raw(account_id, "activities", "2026-11-01_2026-11-28", [])
    assert snapshot(store, account_id, ("activity_hr_zone",)) == zones_before
    store.rebuild(account_id)
    assert snapshot(store, account_id, ("activity_hr_zone",)) == zones_before
