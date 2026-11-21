"""规格「审查修复第 3 轮」（Codex 第 3 次审查 PR #3 提出）的回归测试。

1. 范围型数据（activities、weigh_ins）不做"按旧数据主键撤销"：覆盖旧原始数据时只删除 [s, e] 内的
   当前记录，不删除旧数据里出现过、但现在已经移到范围之外的记录
2. import_raw_dir 按文件 mtime 升序导入，mtime 相同时按路径排序；结果与同样先后顺序的在线同步一致
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from test_review_round1 import assert_matches_rebuild, snapshot
from test_review_round2 import make_activity, weigh_entry, weigh_payload, weights

from garmin_recovery.storage.db import Store
from garmin_recovery.sync import import_raw_dir


def activity_days(store: Store, account_id: int) -> dict[str, str]:
    """activity 表：{运动 ID: day}。"""
    return {str(r["id"]): str(r["day"]) for r in store.query(account_id, "activity")}


def new_store() -> tuple[Store, int]:
    s = Store(":memory:")
    return s, s.add_account("me", "cn", "Asia/Shanghai")


# ---------------------------------------------------------------- 第 1 条：不按旧主键撤销


def test_activity_moved_to_other_range_survives_refetch_of_old_range(
    store: Store, account_id: int
) -> None:
    """审查修复第 3 轮 第 1 条：Codex 的复现。

    apply 11-01_11-10（ID=1 在上海 11-05，ID=2 在 11-03）
    → apply 11-18_11-20（ID=1 日期修正到 11-19）
    → 空列表重新 apply 11-01_11-10。ID=1（11-19）保留；ID=2（在被重拉范围内）删除；
    在线 == rebuild。
    """
    moved_old = make_activity(1, "2026-11-05 02:00:00")  # 上海 11-05
    other = make_activity(2, "2026-11-03 02:00:00")  # 上海 11-03
    moved_new = make_activity(1, "2026-11-19 02:00:00")  # 上海 11-19

    store.apply_raw(account_id, "activities", "2026-11-01_2026-11-10", [moved_old, other])
    assert activity_days(store, account_id) == {"1": "2026-11-05", "2": "2026-11-03"}

    store.apply_raw(account_id, "activities", "2026-11-18_2026-11-20", [moved_new])
    assert activity_days(store, account_id) == {"1": "2026-11-19", "2": "2026-11-03"}

    store.apply_raw(account_id, "activities", "2026-11-01_2026-11-10", [])
    assert activity_days(store, account_id) == {"1": "2026-11-19"}
    assert_matches_rebuild(store, account_id)
    assert activity_days(store, account_id) == {"1": "2026-11-19"}


def test_weigh_in_outside_refetched_range_survives(store: Store, account_id: int) -> None:
    """审查修复第 3 轮 第 1 条：weigh_ins 的对应场景。

    同一 ts_utc 的体重不会换日期，但第 2 轮第 4 条规定返回结果中落在 [s, e] 之外的记录照常写入，
    所以旧范围的原始数据里可能有范围外的记录：
    apply 11-01_11-10（含 W_in 上海 11-05、W_out 上海 11-19）→ apply 11-18_11-20（W_out 体重更新）
    → 空体重重新 apply 11-01_11-10。W_out 日期不在被重拉的范围内，保留且为新体重；W_in 删除；
    在线 == rebuild。
    """
    w_in = weigh_entry("2026-11-05 00:00:00", 66000.0)
    w_out = weigh_entry("2026-11-19 00:00:00", 65400.0)
    k_in, k_out = "2026-11-05T00:00:00Z", "2026-11-19T00:00:00Z"

    store.apply_raw(account_id, "weigh_ins", "2026-11-01_2026-11-10", weigh_payload([w_in, w_out]))
    assert weights(store, account_id) == {k_in: 66.0, k_out: 65.4}

    store.apply_raw(
        account_id,
        "weigh_ins",
        "2026-11-18_2026-11-20",
        weigh_payload([dict(w_out, weight=65000.0)]),
    )
    assert weights(store, account_id) == {k_in: 66.0, k_out: 65.0}

    store.apply_raw(account_id, "weigh_ins", "2026-11-01_2026-11-10", weigh_payload([]))
    assert weights(store, account_id) == {k_out: 65.0}
    assert_matches_rebuild(store, account_id)
    assert weights(store, account_id) == {k_out: 65.0}


# ---------------------------------------------------------------- 第 2 条：import_raw_dir 按 mtime

NARROW = "2026-11-18_2026-11-20"
WIDE = "2026-11-11_2026-11-20"
TARGET = make_activity(3001, "2026-11-19 02:00:00")  # 上海 11-19，只在窄范围文件里
KEEP = make_activity(3002, "2026-11-12 02:00:00")  # 上海 11-12，只在宽范围文件里
BASE_MTIME = 1_790_000_000


def write_activity_dir(root: Path, mtimes: dict[str, int]) -> Path:
    """先写 NARROW（含 TARGET），再写 WIDE（含 KEEP、不含 TARGET），然后用 os.utime 设置 mtime。"""
    d = root / "activities"
    d.mkdir(parents=True)
    contents = {NARROW: [TARGET], WIDE: [KEEP]}
    for key in (NARROW, WIDE):
        f = d / f"{key}.json"
        f.write_text(json.dumps(contents[key]), encoding="utf-8")
        os.utime(f, (mtimes[key], mtimes[key]))
    return root


def online(order: list[str]) -> dict[str, Any]:
    """按给定先后顺序 apply_raw，返回结构化表快照。"""
    s, a = new_store()
    contents = {NARROW: [TARGET], WIDE: [KEEP]}
    for key in order:
        s.apply_raw(a, "activities", key, contents[key])
    return snapshot(s, a)


def test_import_raw_dir_newer_wide_file_removes_activity(tmp_path: Path) -> None:
    """审查修复第 3 轮 第 2 条：WIDE 的 mtime 比 NARROW 新 → 先导入 NARROW 再导入 WIDE，
    TARGET 被 WIDE 覆盖删除，只剩 KEEP。与"先拉 11-18~20，再拉 11-11~20"的在线结果一致；
    导入后 rebuild 结果不变。
    """
    root = write_activity_dir(tmp_path / "me", {NARROW: BASE_MTIME, WIDE: BASE_MTIME + 100})
    s, a = new_store()
    assert import_raw_dir(s, a, root) == 2
    assert set(activity_days(s, a)) == {"3002"}
    assert snapshot(s, a) == online([NARROW, WIDE])
    assert_matches_rebuild(s, a)
    assert set(activity_days(s, a)) == {"3002"}


def test_import_raw_dir_newer_narrow_file_keeps_activity(tmp_path: Path) -> None:
    """审查修复第 3 轮 第 2 条：反过来，NARROW 的 mtime 更新 → 先导入 WIDE 再导入 NARROW，
    TARGET 存在（KEEP 也在）。与"先拉 11-11~20，再拉 11-18~20"的在线结果一致；rebuild 不变。
    """
    root = write_activity_dir(tmp_path / "me", {NARROW: BASE_MTIME + 100, WIDE: BASE_MTIME})
    s, a = new_store()
    assert import_raw_dir(s, a, root) == 2
    assert set(activity_days(s, a)) == {"3001", "3002"}
    assert snapshot(s, a) == online([WIDE, NARROW])
    assert_matches_rebuild(s, a)
    assert set(activity_days(s, a)) == {"3001", "3002"}


def test_import_raw_dir_equal_mtime_is_deterministic(tmp_path: Path) -> None:
    """审查修复第 3 轮 第 2 条：mtime 相同时按路径排序，结果确定：
    导入到两个新库结果相同；同一库再导入一次结果也相同；与 rebuild 一致。
    """
    root = write_activity_dir(tmp_path / "me", {NARROW: BASE_MTIME, WIDE: BASE_MTIME})
    s1, a1 = new_store()
    s2, a2 = new_store()
    import_raw_dir(s1, a1, root)
    import_raw_dir(s2, a2, root)
    first = snapshot(s1, a1)
    assert first["activity"]
    assert snapshot(s2, a2) == first
    import_raw_dir(s1, a1, root)
    assert snapshot(s1, a1) == first
    assert_matches_rebuild(s1, a1)
    assert snapshot(s1, a1) == first
