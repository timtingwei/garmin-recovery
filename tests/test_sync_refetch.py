"""ingest-refetch 的验收测试（docs/specs/ingest-refetch.md，Issue #43）。

全部使用假 DataSource（tests/fakes.py）和假 sleep，数据由虚构 fixture 平移日期生成，不访问网络。
只依赖规格里的公开接口：sync.REFETCH_DAYS、sync.incomplete_days、sync.sync_account、
SyncResult，以及 Store 的公开读写方法；"是否重拉"通过假 DataSource 收到的请求来判断。

约定：TODAY 是账号本地的"今天"；ago(n) = TODAY − n 天。
规格"澄清（2026-12-20）"：候选窗口是 [max(today−13, first_day), today−3]，first_day 是本账号
最早有 daily_stats 行的日期；第一次同步不重拉，范围拉取仍从 start 开始。
种子数据默认覆盖 ago(19) ~ ago(0) 的完整每日数据，因此 latest_day == TODAY，
常规同步窗口为 [ago(2), TODAY]，重拉候选窗口为 [ago(13), ago(3)]。
"""

from __future__ import annotations

import copy
import json
from collections import Counter
from collections.abc import Callable, Iterable
from datetime import date, timedelta
from typing import Any

import pytest
from fakes import DAILY_KINDS, FakeSleep, FakeSource, daily_payload, load, source_and_sleep

from garmin_recovery import sync
from garmin_recovery.ingest.source import AuthExpired, RateLimited
from garmin_recovery.storage.db import Store
from garmin_recovery.sync import backfill_account, sync_account

TODAY = date(2026, 11, 20)
BMR = 1800  # fixture stats.json 的 bmrKilocalories
SEED_DAYS = range(20)  # ago(19) ~ ago(0)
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

MISSING = object()  # override：这一类原始数据不存在
Override = Any  # MISSING | Callable[[payload], payload] | payload


# ---------------------------------------------------------------- 辅助


def ago(n: int) -> date:
    return TODAY - timedelta(days=n)


def span(a: int, b: int) -> set[date]:
    """ago(a) ~ ago(b)（a >= b，含两端）。"""
    return {ago(n) for n in range(b, a + 1)}


RECENT = span(2, 0)


def no_steps(p: dict[str, Any]) -> dict[str, Any]:
    p["totalSteps"] = None
    return p


def zero_steps(p: dict[str, Any]) -> dict[str, Any]:
    p["totalSteps"] = 0
    return p


def with_bmr(value: float | None) -> Callable[[dict[str, Any]], dict[str, Any]]:
    def f(p: dict[str, Any]) -> dict[str, Any]:
        p["bmrKilocalories"] = value
        return p

    return f


def no_sleep_record(p: dict[str, Any]) -> dict[str, Any]:
    """睡眠原始数据存在，但解析不出 daily_sleep 行（手表还没同步睡眠）。"""
    p["dailySleepDTO"]["sleepTimeSeconds"] = None
    return p


def seed(
    store: Store,
    acc: int,
    days: Iterable[int] = SEED_DAYS,
    overrides: dict[int, dict[str, Override]] | None = None,
    bmr: float = BMR,
) -> None:
    """用公开的 Store.apply_raw 写入 ago(n) 的每日原始数据（同时生成结构化行）。

    overrides[n][kind]：MISSING 表示不写这一类；函数表示在默认 payload 上修改；其他值直接替换。
    """
    overrides = overrides or {}
    for n in days:
        day = ago(n)
        for kind in DAILY_KINDS:
            payload = daily_payload(kind, day)
            if kind == "stats":
                payload["bmrKilocalories"] = bmr
            ov = overrides.get(n, {}).get(kind)
            if ov is MISSING:
                continue
            if callable(ov):
                payload = ov(payload)
            elif ov is not None:
                payload = ov
            store.apply_raw(acc, kind, day.isoformat(), payload)


def requested_days(src: FakeSource) -> set[date]:
    return {d for _, d in src.daily_requests()}


def refetched_days(src: FakeSource) -> set[date]:
    """常规窗口 [ago(2), TODAY] 以外被请求的日子。"""
    return requested_days(src) - RECENT


def assert_all_kinds_requested(src: FakeSource, days: Iterable[date]) -> None:
    """重拉的日子每类每日数据都要重新请求（skip_existing_before=None）。"""
    req = src.daily_requests()
    for d in days:
        for k in DAILY_KINDS:
            assert (k, d) in req, (k, d)


def assert_no_duplicate_daily_requests(src: FakeSource) -> None:
    counts = Counter(src.calls_of("fetch_daily"))
    dup = {k: v for k, v in counts.items() if v > 1}
    assert not dup, f"同一天同一类被重复请求: {dup}"


def backoff_sleeps(sleep: FakeSleep) -> list[float]:
    return [s for s in sleep.calls if s != 1.0]


def snapshot(store: Store, account_id: int) -> dict[str, list[str]]:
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


def stats_row(store: Store, acc: int, day: date) -> list[dict[str, Any]]:
    return store.query(acc, "daily_stats", day, day)


def late_activity(day: date, activity_id: int = 1234567999) -> dict[str, Any]:
    """以 fixture 第一条运动为模板，平移到 day 的 UTC 06:00（Asia/Shanghai 14:00，同一天）。"""
    a = copy.deepcopy(load("activities")[0])
    a["activityId"] = activity_id
    a["startTimeGMT"] = f"{day.isoformat()} 06:00:00"
    a["startTimeLocal"] = f"{day.isoformat()} 14:00:00"
    return a


@pytest.fixture
def store() -> Store:
    return Store(":memory:")


@pytest.fixture
def acc(store: Store) -> int:
    return store.add_account("me", "cn", "Asia/Shanghai")


# ---------------------------------------------------------------- 接口定义


def test_interface_refetch_days_constant() -> None:
    """接口定义：REFETCH_DAYS = 14，incomplete_days 可调用。"""
    assert sync.REFETCH_DAYS == 14
    assert callable(sync.incomplete_days)


def test_interface_complete_history_has_no_incomplete_days(store: Store, acc: int) -> None:
    """接口定义：数据完整时 incomplete_days 返回空列表，sync 只请求最近 3 天。"""
    seed(store, acc)
    assert sync.incomplete_days(store, acc, TODAY) == []
    src, slp = source_and_sleep()
    result = sync_account(store, acc, src, TODAY, sleep=slp)
    assert requested_days(src) == RECENT
    assert result.error is None
    assert result.days_ok == 3


def test_interface_incomplete_days_window_and_ascending(store: Store, acc: int) -> None:
    """接口定义：只返回 [today−13, today−3] 内的不完整日子，按日期升序。"""
    bad = (16, 14, 13, 11, 7, 3, 2, 0)
    seed(store, acc, overrides={n: {"stats": no_steps} for n in bad})
    assert sync.incomplete_days(store, acc, TODAY) == [ago(13), ago(11), ago(7), ago(3)]


def test_interface_at_most_11_days_refetched(store: Store, acc: int) -> None:
    """接口定义：每次最多重拉 11 天（[today−13, today−3] 全部不完整时正好 11 天），
    days_ok 把重拉的日子算进去。"""
    seed(store, acc, overrides={n: {"stats": no_steps} for n in SEED_DAYS})
    expected = span(13, 3)
    assert sync.incomplete_days(store, acc, TODAY) == sorted(expected)
    src, slp = source_and_sleep()
    result = sync_account(store, acc, src, TODAY, sleep=slp)
    assert refetched_days(src) == expected
    assert len(refetched_days(src)) <= 11
    assert_no_duplicate_daily_requests(src)
    assert result.error is None
    assert (result.days_ok, result.days_failed) == (14, 0)


# ---------------------------------------------------------------- 验收 1：步数为空


def test_ac1_empty_steps_days_refetched_complete_days_not(store: Store, acc: int) -> None:
    """验收 1：最近 14 天里步数为空的日子会被重拉（steps 为 null、没有 stats 原始数据、
    stats 解析不出行三种情况）；有完整数据的日子不重拉。重拉日子的每类数据都重新请求，
    SyncResult.days_ok 计入重拉日。"""
    seed(
        store,
        acc,
        overrides={
            5: {"stats": no_steps},
            8: {k: MISSING for k in DAILY_KINDS},  # 这一天什么都没有
            10: {"stats": {}},  # 有原始数据但解析不出 daily_stats 行
        },
    )
    assert sync.incomplete_days(store, acc, TODAY) == [ago(10), ago(8), ago(5)]
    src, slp = source_and_sleep()
    result = sync_account(store, acc, src, TODAY, sleep=slp)
    assert refetched_days(src) == {ago(10), ago(8), ago(5)}
    assert_all_kinds_requested(src, {ago(10), ago(8), ago(5)})
    assert result.error is None
    assert (result.days_ok, result.days_failed) == (6, 0)
    logs = store.query(acc, "sync_log")
    assert [(r["days_ok"], r["days_failed"]) for r in logs] == [(6, 0)]


def test_ac1_zero_steps_is_not_empty(store: Store, acc: int) -> None:
    """验收 1 边界：步数为 0 不等于"为空"（缺失 ≠ 0），这一天不按第 1 条重拉。"""
    seed(store, acc, overrides={6: {"stats": zero_steps}})
    assert stats_row(store, acc, ago(6))[0]["steps"] == 0
    assert sync.incomplete_days(store, acc, TODAY) == []


# ---------------------------------------------------------------- 验收 2：bmr 偏低


def test_ac2_low_bmr_refetched_threshold_not(store: Store, acc: int) -> None:
    """验收 2：bmr_kcal 为参考值 0.6 倍的日子会被重拉；正好 0.9 倍的不重拉（条件是 < 0.9×）。"""
    seed(store, acc, overrides={6: {"stats": with_bmr(BMR * 0.6)}, 7: {"stats": with_bmr(1620)}})
    assert stats_row(store, acc, ago(6))[0]["bmr_kcal"] == 1080
    assert stats_row(store, acc, ago(7))[0]["bmr_kcal"] == 1620
    assert sync.incomplete_days(store, acc, TODAY) == [ago(6)]
    src, slp = source_and_sleep()
    sync_account(store, acc, src, TODAY, sleep=slp)
    assert refetched_days(src) == {ago(6)}


def test_ac2_reference_is_median_robust_to_extreme_value(store: Store, acc: int) -> None:
    """验收 2 边界（极端数值）：参考值是中位数——一天异常大的 bmr 不会把正常日子判为不完整；
    异常大的那天本身也不算不完整。"""
    seed(store, acc, overrides={9: {"stats": with_bmr(50_000)}, 4: {"stats": with_bmr(900)}})
    # 若用平均值，参考值会被 50000 拉高，正常的 1800 也会低于 0.9×参考值
    assert sync.incomplete_days(store, acc, TODAY) == [ago(4)]


def test_ac2_missing_bmr_not_judged_by_rule_2(store: Store, acc: int) -> None:
    """验收 2 边界（缺失字段）/ 澄清 4：被判断的日子 bmr_kcal 为空时不按条件 2 判断
    （步数和睡眠都有，所以不算不完整）；它也不进参考值，其他日子照常判断。"""
    seed(store, acc, overrides={8: {"stats": with_bmr(None)}, 5: {"stats": no_steps}})
    assert stats_row(store, acc, ago(8))[0]["bmr_kcal"] is None
    assert sync.incomplete_days(store, acc, TODAY) == [ago(5)]


def test_ac2_reference_includes_judged_day(store: Store, acc: int) -> None:
    """验收 2 / 澄清 4：参考值是 [today−13, today] 里 steps 和 bmr 都不为空的日子的 bmr 中位数，
    包含被判断的日子本身。只有 ago(3)~ago(1) 三天：bmr 1000、1050、1800。
    含自身：中位数 1050，1000 ≥ 945 → 不算不完整（不含自身时中位数 1425，会被误判）。"""
    seed(
        store,
        acc,
        days=range(1, 4),
        overrides={3: {"stats": with_bmr(1000)}, 2: {"stats": with_bmr(1050)}},
    )
    assert sync.incomplete_days(store, acc, TODAY) == []


def test_ac2_steps_none_days_excluded_from_reference(store: Store, acc: int) -> None:
    """验收 2 / 澄清 4：steps 为空的日子不进参考值。[today−13, today] 里 8 天 steps 为空、
    bmr 只有 900；参考值只按其余 6 天（1500 和 5×1800）算，中位数 1800，于是 bmr 1500 的
    ago(6)（< 1620）算不完整。若误把 steps 为空的日子算进去，中位数会变成 900，ago(6) 漏判。"""
    empty = (13, 12, 11, 10, 9, 8, 7, 5)
    ov: dict[int, dict[str, Override]] = {
        n: {"stats": lambda p: with_bmr(900)(no_steps(p))} for n in empty
    }
    ov[6] = {"stats": with_bmr(1500)}
    seed(store, acc, overrides=ov)
    assert sync.incomplete_days(store, acc, TODAY) == sorted(ago(n) for n in (*empty, 6))


# ---------------------------------------------------------------- 验收 3：缺睡眠


def test_ac3_stats_without_sleep_refetched(store: Store, acc: int) -> None:
    """验收 3：有 stats 但没有睡眠记录的日子会被重拉
    （没有 sleep 原始数据，或有原始数据但 daily_sleep 没有这一天）。"""
    seed(store, acc, overrides={4: {"sleep": MISSING}, 9: {"sleep": no_sleep_record}})
    assert store.query(acc, "daily_sleep", ago(9), ago(9)) == []
    assert sync.incomplete_days(store, acc, TODAY) == [ago(9), ago(4)]
    src, slp = source_and_sleep()
    result = sync_account(store, acc, src, TODAY, sleep=slp)
    assert refetched_days(src) == {ago(9), ago(4)}
    assert_all_kinds_requested(src, {ago(9), ago(4)})
    assert result.days_ok == 5


# ---------------------------------------------------------------- 验收 4：最近 3 天


def test_ac4_recent_days_always_fetched_once(store: Store, acc: int) -> None:
    """验收 4：最近 3 天照旧总是重拉（即使完整或不完整），同一天同一类只请求一次。"""
    seed(store, acc, overrides={1: {"stats": no_steps}, 4: {"stats": no_steps}})
    src, slp = source_and_sleep()
    result = sync_account(store, acc, src, TODAY, sleep=slp)
    assert_all_kinds_requested(src, RECENT)
    assert requested_days(src) == RECENT | {ago(4)}
    assert_no_duplicate_daily_requests(src)
    assert result.days_ok == 4


def test_ac4_incomplete_day_inside_sync_window_not_requested_twice(store: Store, acc: int) -> None:
    """验收 4：常规窗口 [start, today] 比 3 天长时（latest_day = today−5 → start = today−7），
    窗口内的不完整日子不再额外重拉；窗口外的照常重拉；没有重复请求。"""
    seed(store, acc, days=range(5, 20), overrides={6: {"stats": no_steps}, 9: {"stats": no_steps}})
    assert store.latest_day(acc) == ago(5)
    src, slp = source_and_sleep()
    result = sync_account(store, acc, src, TODAY, sleep=slp)
    assert requested_days(src) == span(7, 0) | {ago(9)}
    assert_no_duplicate_daily_requests(src)
    assert result.error is None
    assert (result.days_ok, result.days_failed) == (9, 0)


# ---------------------------------------------------------------- 验收 5：14 天以前


def test_ac5_incomplete_days_older_than_14_not_refetched(store: Store, acc: int) -> None:
    """验收 5：14 天以前（早于 today−13）的不完整日子不重拉；today−13 恰好在范围内。"""
    seed(
        store,
        acc,
        overrides={
            13: {"stats": no_steps},
            14: {"stats": no_steps},
            16: {"sleep": MISSING},
            19: {k: MISSING for k in DAILY_KINDS},
        },
    )
    assert sync.incomplete_days(store, acc, TODAY) == [ago(13)]
    src, slp = source_and_sleep()
    sync_account(store, acc, src, TODAY, sleep=slp)
    assert refetched_days(src) == {ago(13)}
    assert min(requested_days(src)) == ago(13)


# ---------------------------------------------------------------- 验收 6：更新、无重复行


def test_ac6_refetch_updates_rows_without_duplicates(store: Store, acc: int) -> None:
    """验收 6：重拉后 Garmin 返回完整数据 → 库里该天的行被更新，没有重复行；
    补全之后下一次同步不再重拉这一天。"""
    seed(store, acc, overrides={5: {"stats": no_steps, "sleep": MISSING}})
    assert stats_row(store, acc, ago(5))[0]["steps"] is None
    n_stats = len(store.query(acc, "daily_stats"))
    n_hr = len(store.query(acc, "hr_sample"))
    n_hrv = len(store.query(acc, "daily_hrv"))

    src, slp = source_and_sleep(bump=3)  # Garmin 补齐的数据（数值有变化，时间戳不变）
    sync_account(store, acc, src, TODAY, sleep=slp)
    assert ago(5) in refetched_days(src)

    rows = stats_row(store, acc, ago(5))
    assert len(rows) == 1
    assert rows[0]["steps"] == 8500 + 300
    sleep_rows = store.query(acc, "daily_sleep", ago(5), ago(5))
    assert len(sleep_rows) == 1
    assert sleep_rows[0]["score"] == 82 + 3
    assert len(store.query(acc, "daily_stats")) == n_stats
    assert len(store.query(acc, "daily_hrv")) == n_hrv
    assert len(store.query(acc, "hr_sample")) == n_hr
    assert store.query(acc, "daily_hrv", ago(5), ago(5))[0]["last_night_avg"] == 50 + 3

    # 结果与从 raw_payload 重建一致（走的是"先撤销旧行再写入"路径）
    before = snapshot(store, acc)
    store.rebuild(acc)
    assert snapshot(store, acc) == before

    src2, slp2 = source_and_sleep(bump=3)
    sync_account(store, acc, src2, TODAY, sleep=slp2)
    assert requested_days(src2) == RECENT
    assert snapshot(store, acc) == before


def test_ac6_refetch_still_incomplete_keeps_single_row(store: Store, acc: int) -> None:
    """验收 6 边界（空数据）：重拉时 Garmin 仍然返回步数为空，该天仍只有一行，
    下一次同步会再次重拉（直到补全或超出 14 天）。"""
    seed(store, acc, overrides={6: {"stats": no_steps}})

    def daily(kind: str, day: date) -> Any:
        p = daily_payload(kind, day)
        return no_steps(p) if kind == "stats" and day == ago(6) else p

    for _ in range(2):
        src = FakeSource(daily=daily)
        result = sync_account(store, acc, src, TODAY, sleep=FakeSleep())
        assert ago(6) in refetched_days(src)
        assert result.error is None
        assert len(stats_row(store, acc, ago(6))) == 1


# ---------------------------------------------------------------- 验收 7：限流 / 认证


def test_ac7_rate_limit_during_refetch_backs_off_then_succeeds(store: Store, acc: int) -> None:
    """验收 7：重拉时遇到限流 → 按原有退避（60、120 秒）重试成功，同步正常完成。"""
    seed(store, acc, overrides={6: {"stats": no_steps}})
    n = 0

    def fail(name: str, args: tuple[Any, ...]) -> BaseException | None:
        nonlocal n
        if name == "fetch_daily" and args[1] == ago(6):
            n += 1
            return RateLimited("429") if n <= 2 else None
        return None

    src, slp = source_and_sleep(fail=fail)
    result = sync_account(store, acc, src, TODAY, sleep=slp)
    assert backoff_sleeps(slp) == [60, 120]
    assert result.error is None
    assert (result.days_ok, result.days_failed) == (4, 0)
    assert stats_row(store, acc, ago(6))[0]["steps"] == 8500


def test_ac7_persistent_rate_limit_during_refetch_stops(store: Store, acc: int) -> None:
    """验收 7：重拉时持续限流 → 退避 60/120/240 后停止本次同步（遇 _Stop 立即停止），
    不再请求其他重拉日，error 写入 SyncResult 和 sync_log。"""
    seed(store, acc, overrides={6: {"stats": no_steps}, 9: {"stats": no_steps}})
    targets = {ago(6), ago(9)}

    def fail(name: str, args: tuple[Any, ...]) -> BaseException | None:
        if name == "fetch_daily" and args[1] in targets:
            return RateLimited("429")
        return None

    src, slp = source_and_sleep(fail=fail)
    result = sync_account(store, acc, src, TODAY, sleep=slp)
    assert backoff_sleeps(slp) == [60, 120, 240]
    assert result.error == "rate_limited"
    first = next(i for i, (n, a) in enumerate(src.calls) if n == "fetch_daily" and a[1] in targets)
    tail = src.calls[first:]
    assert len(tail) == 4  # 1 次 + 3 次重试，之后不再发任何请求
    assert len(set(tail)) == 1
    assert len(refetched_days(src)) == 1
    logs = store.query(acc, "sync_log")
    assert [r["error"] for r in logs] == ["rate_limited"]
    assert logs[0]["days_ok"] == result.days_ok


def test_ac7_auth_expired_during_refetch_stops_and_logs(store: Store, acc: int) -> None:
    """验收 7：重拉时认证失效 → 立即停止（不重试、不退避、不再请求），记录 auth_expired。"""
    seed(store, acc, overrides={6: {"stats": no_steps}, 9: {"stats": no_steps}})
    targets = {ago(6), ago(9)}

    def fail(name: str, args: tuple[Any, ...]) -> BaseException | None:
        if name == "fetch_daily" and args[1] in targets:
            return AuthExpired("expired")
        return None

    src, slp = source_and_sleep(fail=fail)
    result = sync_account(store, acc, src, TODAY, sleep=slp)
    assert result.error == "auth_expired"
    assert backoff_sleeps(slp) == []
    hits = [i for i, (n, a) in enumerate(src.calls) if n == "fetch_daily" and a[1] in targets]
    assert len(hits) == 1
    assert hits[0] == len(src.calls) - 1  # 失效的那次请求是最后一次
    logs = store.query(acc, "sync_log")
    assert [r["error"] for r in logs] == ["auth_expired"]
    assert logs[0]["days_ok"] == result.days_ok


def test_ac7_other_error_on_refetch_day_counts_as_failed(store: Store, acc: int) -> None:
    """验收 7 / 接口定义：重拉日的普通错误只让这一天失败、继续下一天；
    SyncResult.days_ok / days_failed 把重拉的日子算进去。"""
    seed(store, acc, overrides={6: {"stats": no_steps}, 9: {"stats": no_steps}})

    def fail(name: str, args: tuple[Any, ...]) -> BaseException | None:
        if name == "fetch_daily" and args == ("stats", ago(6)):
            return RuntimeError("server error 500")
        return None

    src, slp = source_and_sleep(fail=fail)
    result = sync_account(store, acc, src, TODAY, sleep=slp)
    assert refetched_days(src) == {ago(6), ago(9)}
    assert result.error is None
    assert (result.days_ok, result.days_failed) == (4, 1)
    assert result.failed_days == [ago(6)]  # 澄清 5
    assert stats_row(store, acc, ago(9))[0]["steps"] == 8500
    logs = store.query(acc, "sync_log")
    assert [(r["days_ok"], r["days_failed"]) for r in logs] == [(4, 1)]


# ---------------------------------------------------------------- 验收 8：多账号


def test_ac8_only_own_account_judged_and_refetched(store: Store) -> None:
    """验收 8：多账号——只判断、只重拉本账号的数据。A 的不完整日子不会让 B 重拉，
    同步 A 也不改动 B 的数据。"""
    a = store.add_account("me", "cn", "Asia/Shanghai")
    b = store.add_account("wife", "cn", "Asia/Shanghai")
    seed(store, a, overrides={5: {"stats": no_steps}, 8: {"sleep": MISSING}})
    seed(store, b, overrides={11: {"stats": no_steps}})
    assert sync.incomplete_days(store, a, TODAY) == [ago(8), ago(5)]
    assert sync.incomplete_days(store, b, TODAY) == [ago(11)]

    b_before = snapshot(store, b)
    sa, la = source_and_sleep()
    sync_account(store, a, sa, TODAY, sleep=la)
    assert refetched_days(sa) == {ago(8), ago(5)}
    assert snapshot(store, b) == b_before
    assert stats_row(store, b, ago(11))[0]["steps"] is None

    sb, lb = source_and_sleep()
    sync_account(store, b, sb, TODAY, sleep=lb)
    assert refetched_days(sb) == {ago(11)}


def test_ac8_bmr_reference_is_per_account(store: Store) -> None:
    """验收 8：bmr 参考值只用本账号的数据计算。B 的 bmr 本来就低（1200），不算不完整；
    A 的 bmr 正常是 1800，某天只有 1200 时算不完整。"""
    a = store.add_account("me", "cn", "Asia/Shanghai")
    b = store.add_account("wife", "cn", "Asia/Shanghai")
    seed(store, a, overrides={6: {"stats": with_bmr(1200)}})
    seed(store, b, bmr=1200)
    assert sync.incomplete_days(store, a, TODAY) == [ago(6)]
    assert sync.incomplete_days(store, b, TODAY) == []


def test_ac8_other_account_data_does_not_hide_gap(store: Store) -> None:
    """验收 8：A 缺数据的日子，即使 B 那天数据完整，也要判断为 A 不完整。"""
    a = store.add_account("me", "cn", "Asia/Shanghai")
    b = store.add_account("wife", "cn", "Asia/Shanghai")
    seed(store, a, overrides={7: {k: MISSING for k in DAILY_KINDS}})
    seed(store, b)
    assert sync.incomplete_days(store, a, TODAY) == [ago(7)]
    assert sync.incomplete_days(store, b, TODAY) == []


# ---------------------------------------------------------------- 验收 9：范围拉取


def covered(calls: list[tuple[Any, ...]]) -> set[date]:
    out: set[date] = set()
    for s, e in calls:
        out |= {s + timedelta(days=i) for i in range((e - s).days + 1)}
    return out


def test_ac9_ranges_start_at_today_minus_13(store: Store, acc: int) -> None:
    """验收 9：常规窗口只有 3 天时，activities / weigh_ins 的范围拉取从 today−13 开始，到 today。"""
    seed(store, acc)
    src, slp = source_and_sleep()
    sync_account(store, acc, src, TODAY, sleep=slp)
    for name in ("fetch_activities", "fetch_weigh_ins"):
        calls = src.calls_of(name)
        assert calls, name
        assert min(s for s, _ in calls) == ago(13), name
        assert max(e for _, e in calls) == TODAY, name
        assert covered(calls) == span(13, 0), name


def test_ac9_ranges_start_at_earlier_start(store: Store, acc: int) -> None:
    """验收 9：start 早于 today−13 时（latest_day = today−20 → start = today−22），
    从 start 开始。"""
    for n in range(20, 26):
        for kind in DAILY_KINDS:
            store.apply_raw(acc, kind, ago(n).isoformat(), daily_payload(kind, ago(n)))
    assert store.latest_day(acc) == ago(20)
    src, slp = source_and_sleep()
    sync_account(store, acc, src, TODAY, sleep=slp)
    for name in ("fetch_activities", "fetch_weigh_ins"):
        calls = src.calls_of(name)
        assert min(s for s, _ in calls) == ago(22), name
        assert covered(calls) == span(22, 0), name


def test_ac9_late_activity_ingested_without_duplicates(store: Store, acc: int) -> None:
    """验收 9：晚到的运动记录（today−10）能进库，没有重复行；再同步一次行数不变。"""
    base = load("activities")
    backfill_account(store, acc, FakeSource(activities=base), TODAY, 20, sleep=FakeSleep())
    ids_before = {str(r["id"]) for r in store.query(acc, "activity")}
    n_weigh = len(store.query(acc, "weigh_in"))
    assert ids_before == {"1234567890", "1234567891"}

    late = late_activity(ago(10))
    for _ in range(2):
        src = FakeSource(activities=[*base, late])
        result = sync_account(store, acc, src, TODAY, sleep=FakeSleep())
        assert result.error is None
        rows = store.query(acc, "activity")
        ids = [str(r["id"]) for r in rows]
        assert sorted(ids) == sorted([*ids_before, "1234567999"])
        assert len(ids) == len(set(ids))
        assert {str(r["day"]) for r in rows if str(r["id"]) == "1234567999"} == {
            ago(10).isoformat()
        }
        assert len(store.query(acc, "weigh_in")) == n_weigh


# ---------------------------------------------------------------- 验收 10：新数据库


def test_ac10_first_sync_behaviour_unchanged(store: Store, acc: int) -> None:
    """验收 10：新数据库（第一次同步）行为不变——每日数据只请求最近 7 天，每天每类一次，
    days_ok == 7。"""
    assert store.latest_day(acc) is None
    src, slp = source_and_sleep()
    result = sync_account(store, acc, src, TODAY, sleep=slp)
    assert src.daily_requests() == {(k, d) for k in DAILY_KINDS for d in span(6, 0)}
    assert_no_duplicate_daily_requests(src)
    assert result.error is None
    assert (result.days_ok, result.days_failed) == (7, 0)
    assert len(store.query(acc, "daily_stats")) == 7
    # 澄清 2：第一次同步的范围拉取仍从 start（today−6）开始
    for name in ("fetch_activities", "fetch_weigh_ins"):
        calls = src.calls_of(name)
        assert calls, name
        assert min(s for s, _ in calls) == ago(6), name
        assert covered(calls) == span(6, 0), name


# ---------------------------------------------------------------- 澄清 1、2：first_day


def test_clarify1_window_clamped_to_first_day(store: Store, acc: int) -> None:
    """验收 5 / 澄清 1、2：库里最早的 daily_stats 是 ago(8) 时，ago(13)~ago(9) 虽然没有数据，
    也不算不完整（不是"已经同步过的时间段"）；范围拉取从 ago(8) 开始。"""
    seed(store, acc, days=range(9), overrides={5: {"stats": no_steps}})
    assert sync.incomplete_days(store, acc, TODAY) == [ago(5)]
    src, slp = source_and_sleep()
    result = sync_account(store, acc, src, TODAY, sleep=slp)
    assert refetched_days(src) == {ago(5)}
    assert result.days_ok == 4
    for name in ("fetch_activities", "fetch_weigh_ins"):
        calls = src.calls_of(name)
        assert min(s for s, _ in calls) == ago(8), name
        assert covered(calls) == span(8, 0), name


def test_clarify1_first_day_is_per_account(store: Store) -> None:
    """验收 8 / 澄清 1：first_day 按账号计算。B 从 ago(19) 起就有数据，不影响 A 的窗口
    （A 只有 ago(6) 起的数据，ago(13)~ago(7) 不算不完整）。"""
    a = store.add_account("me", "cn", "Asia/Shanghai")
    b = store.add_account("wife", "cn", "Asia/Shanghai")
    seed(store, a, days=range(7))
    seed(store, b)
    assert sync.incomplete_days(store, a, TODAY) == []
    sa, la = source_and_sleep()
    sync_account(store, a, sa, TODAY, sleep=la)
    assert requested_days(sa) == RECENT
    assert min(s for s, _ in sa.calls_of("fetch_activities")) == ago(6)


# ---------------------------------------------------------------- 回归（Codex 审查 PR #44）


def test_regression_incomplete_days_judged_after_regular_sync(store: Store, acc: int) -> None:
    """验收 2、4 回归（Codex 复现）：不完整日子要在常规同步 [start, today] 完成之后再判断。

    [today−13, today] 14 天步数和睡眠都完整；8 天 bmr=900（含最近 3 天和 today−13），
    其余 6 天 bmr=1800 → 同步前中位数是 900，没有日子低于 0.9×参考值。
    同步时 Garmin 对最近 3 天返回 bmr=1800 → 常规同步后中位数变为 1800，
    其余 bmr=900 的旧日子（含 today−13，窗口内且 ≥ first_day）都应被重拉；
    最近 3 天每天每类只请求一次。
    """
    low = (0, 1, 2, 13, 12, 10, 7, 4)
    seed(store, acc, days=range(14), overrides={n: {"stats": with_bmr(900)} for n in low})
    assert sync.incomplete_days(store, acc, TODAY) == []  # 同步前：中位数 900

    src, slp = source_and_sleep()  # daily_payload 的 bmr 是 1800
    result = sync_account(store, acc, src, TODAY, sleep=slp)

    old_low = {ago(n) for n in low} - RECENT
    assert ago(13) in old_low
    assert refetched_days(src) == old_low
    assert_all_kinds_requested(src, old_low | RECENT)
    assert_no_duplicate_daily_requests(src)
    assert result.error is None
    assert (result.days_ok, result.days_failed) == (3 + len(old_low), 0)
    for d in RECENT | old_low:
        assert stats_row(store, acc, d)[0]["bmr_kcal"] == BMR


# ---------------------------------------------------------------- 验收补测（/verify PR #44）


def test_verify_still_incomplete_day_inside_window_not_refetched_again(
    store: Store, acc: int
) -> None:
    """验收 4 / 接口定义：常规窗口 [start, today] 内的日子在常规同步后仍不完整时，
    也不能作为重拉日再请求一次（只排除窗口内的，窗口外的照常重拉）。
    latest_day = today−5 → start = today−7；Garmin 对 today−6 仍返回步数为空。"""
    seed(store, acc, days=range(5, 20), overrides={9: {"stats": no_steps}})

    def daily(kind: str, day: date) -> Any:
        p = daily_payload(kind, day)
        return no_steps(p) if kind == "stats" and day == ago(6) else p

    src = FakeSource(daily=daily)
    result = sync_account(store, acc, src, TODAY, sleep=FakeSleep())
    assert ago(6) in sync.incomplete_days(store, acc, TODAY)  # 同步后仍不完整
    assert requested_days(src) == span(7, 0) | {ago(9)}
    assert_no_duplicate_daily_requests(src)
    assert (result.days_ok, result.days_failed) == (9, 0)


def test_verify_backfill_does_not_refetch_and_progress_unchanged(store: Store, acc: int) -> None:
    """接口定义：重拉只发生在 sync_account；backfill_account 不重拉窗口外的不完整日子，
    progress(已完成, 总数) 的总数仍是 backfill 的天数，范围拉取仍从 backfill 起点开始。"""
    seed(store, acc, overrides={6: {"stats": no_steps}, 9: {"sleep": MISSING}})
    progress: list[tuple[int, int]] = []
    src, slp = source_and_sleep()
    result = backfill_account(
        store, acc, src, TODAY, 3, sleep=slp, progress=lambda d, t: progress.append((d, t))
    )
    assert requested_days(src) == RECENT
    assert progress == [(1, 3), (2, 3), (3, 3)]
    assert (result.days_ok, result.days_failed) == (3, 0)
    assert min(s for s, _ in src.calls_of("fetch_activities")) == ago(2)


def test_verify_raw_without_stats_rows_no_refetch(store: Store, acc: int) -> None:
    """澄清 1、2 边界：库里有每日原始数据但没有任何 daily_stats 行（first_day 不存在）时
    不重拉，范围拉取仍从 start 开始（与改动前相同）。"""
    for kind in DAILY_KINDS:
        if kind != "stats":
            store.apply_raw(acc, kind, TODAY.isoformat(), daily_payload(kind, TODAY))
    assert store.latest_day(acc) == TODAY
    assert store.query(acc, "daily_stats") == []
    assert sync.incomplete_days(store, acc, TODAY) == []
    src, slp = source_and_sleep()
    result = sync_account(store, acc, src, TODAY, sleep=slp)
    assert requested_days(src) == RECENT
    assert min(s for s, _ in src.calls_of("fetch_activities")) == ago(2)
    assert result.days_ok == 3


def test_verify_first_day_after_window_end_returns_empty(store: Store, acc: int) -> None:
    """澄清 1 边界：first_day 晚于 today−3（只同步过最近 2 天）时候选窗口为空，
    不重拉；范围拉取从 max(today−13, first_day) 与 start 的较小者开始。"""
    seed(store, acc, days=range(2), overrides={1: {"stats": no_steps}})
    assert sync.incomplete_days(store, acc, TODAY) == []
    src, slp = source_and_sleep()
    sync_account(store, acc, src, TODAY, sleep=slp)
    assert requested_days(src) == RECENT
    assert min(s for s, _ in src.calls_of("fetch_activities")) == ago(2)


def test_verify_stop_in_regular_sync_skips_refetch(store: Store, acc: int) -> None:
    """验收 7：常规同步阶段就认证失效时立即停止，不再进入重拉阶段。"""
    seed(store, acc, overrides={6: {"stats": no_steps}})

    def fail(name: str, args: tuple[Any, ...]) -> BaseException | None:
        if name == "fetch_daily" and args[1] == ago(1):
            return AuthExpired("expired")
        return None

    src, slp = source_and_sleep(fail=fail)
    result = sync_account(store, acc, src, TODAY, sleep=slp)
    assert result.error == "auth_expired"
    assert refetched_days(src) == set()
    assert src.calls[-1][0] == "fetch_daily" and src.calls[-1][1][1] == ago(1)
    assert [r["error"] for r in store.query(acc, "sync_log")] == ["auth_expired"]
