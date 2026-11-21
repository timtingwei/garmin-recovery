"""Tester 验收（/verify PR #3）补充的边界测试。

覆盖原有测试没有直接验证、但规格要求了的行为：
- 认证：CLI 在 token 失效时提示"请运行 garmin-recovery login"，退出码非 0
- 多账号容错：CLI 依次同步时一个账号认证失败，其他账号照常同步，status 标出失效账号
- 审查修复第 1 轮第 3、4 条：CLI 认证失败写 sync_log；sync/backfill 按各账号时区计算 today
- 区域：GarminSource 按 region 设置 is_cn
- 安全：GarminSource 转换库异常时丢弃原始消息；token 路径在 .gitignore 范围内
- 规格缺口决议 1、3、5、6、7、8、9；审查修复第 1 轮第 1、5 条；第 2 轮第 4 条
"""

from __future__ import annotations

import logging
import re
import shutil
import subprocess
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fakes import DAILY_KINDS, FakeSleep, FakeSource, daily_payload, load, source_and_sleep
from test_review_round2 import make_activity
from typer.testing import CliRunner

from garmin_recovery import cli, sync
from garmin_recovery.ingest import garmin as garmin_mod
from garmin_recovery.ingest import parse
from garmin_recovery.ingest.source import AuthExpired, RateLimited
from garmin_recovery.storage.db import Store
from garmin_recovery.sync import backfill_account, sync_account

TODAY = date(2026, 11, 20)
REPO = Path(__file__).resolve().parent.parent
PASSWORD = "hunter2-PASSWORD-9f8e7d"  # noqa: S105  (fictional)
TOKEN = "oauth-TOKEN-a1b2c3d4e5"  # noqa: S105  (fictional)
SECRET_MSG = f"login failed for password={PASSWORD} oauth_token={TOKEN}"
UTC_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


# ---------------------------------------------------------------- CLI 辅助


@pytest.fixture
def cli_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """CLI 使用 tmp 目录里的数据库；GarminSource 换成假实现；sync/backfill 注入假 sleep。

    - auth_fail: 这些账号名的 GarminSource 初始化时抛 AuthExpired（消息里带假密码）
    - todays: 记录 CLI 传给 sync_account/backfill_account 的 today（按账号 id）
    """
    db = tmp_path / "garmin.db"
    monkeypatch.setattr(cli.config, "db_path", lambda: db)
    env: dict[str, Any] = {"db": db, "auth_fail": set(), "todays": {}, "regions": {}}

    class FakeGarminSource(FakeSource):
        def __init__(self, region: str, tokenstore: str) -> None:
            name = Path(tokenstore).name.removeprefix(".garminconnect-")
            env["regions"][name] = region
            if name in env["auth_fail"]:
                raise AuthExpired(SECRET_MSG)
            super().__init__()

    monkeypatch.setattr(garmin_mod, "GarminSource", FakeGarminSource)
    monkeypatch.setattr(
        garmin_mod, "default_tokenstore", lambda n: f"/nonexistent/.garminconnect-{n}"
    )

    real_sync, real_backfill = cli.sync_account, cli.backfill_account

    def fake_sync(store: Store, account_id: int, src: Any, today: date) -> Any:
        env["todays"][account_id] = today
        return real_sync(store, account_id, src, today, sleep=FakeSleep())

    def fake_backfill(store: Store, account_id: int, src: Any, today: date, days: int) -> Any:
        env["todays"][account_id] = today
        return real_backfill(store, account_id, src, today, days, sleep=FakeSleep())

    monkeypatch.setattr(cli, "sync_account", fake_sync)
    monkeypatch.setattr(cli, "backfill_account", fake_backfill)
    return env


def run_cli(*args: str) -> Any:
    return CliRunner().invoke(cli.app, list(args))


# ---------------------------------------------------------------- 认证（CLI）


def test_cli_sync_auth_expired_prompts_login_and_exits_nonzero(cli_env: dict[str, Any]) -> None:
    """认证：token 失效时 CLI 提示"请运行 garmin-recovery login"，退出码非 0，并写 sync_log。

    输出里不出现异常原始消息里的密码/token。
    """
    assert run_cli("account", "add", "me", "--region", "cn", "--tz", "Asia/Shanghai").exit_code == 0
    cli_env["auth_fail"].add("me")
    res = run_cli("sync", "me")
    assert res.exit_code != 0
    assert "请运行 garmin-recovery login" in res.output
    assert PASSWORD not in res.output and TOKEN not in res.output
    store = Store(cli_env["db"])
    acc = store.get_account("me")
    assert acc is not None
    assert [r["error"] for r in store.query(acc.id, "sync_log")] == ["auth_expired"]


def test_cli_backfill_auth_expired_prompts_login_and_exits_nonzero(
    cli_env: dict[str, Any],
) -> None:
    """认证：backfill 时 token 失效同样提示 login、退出码非 0，并写 sync_log（第 1 轮第 3 条）。"""
    run_cli("account", "add", "me")
    cli_env["auth_fail"].add("me")
    res = run_cli("backfill", "me", "--days", "3")
    assert res.exit_code != 0
    assert "请运行 garmin-recovery login" in res.output
    store = Store(cli_env["db"])
    acc = store.get_account("me")
    assert acc is not None
    assert [r["error"] for r in store.query(acc.id, "sync_log")] == ["auth_expired"]


def test_cli_sync_all_one_account_auth_fails_others_continue_status_marks_it(
    cli_env: dict[str, Any],
) -> None:
    """多账号容错：sync（不写名字）时一个账号 token 失效，其他账号照常同步；

    退出码非 0；status 里标出失效的账号（auth_expired），正常账号没有错误。
    """
    run_cli("account", "add", "me", "--region", "cn", "--tz", "Asia/Shanghai")
    run_cli("account", "add", "wife", "--region", "cn", "--tz", "Asia/Shanghai")
    cli_env["auth_fail"].add("me")
    res = run_cli("sync")
    assert res.exit_code != 0
    assert "请运行 garmin-recovery login me" in res.output

    store = Store(cli_env["db"])
    me, wife = store.get_account("me"), store.get_account("wife")
    assert me is not None and wife is not None
    assert store.query(me.id, "daily_hrv") == []
    assert len(store.query(wife.id, "daily_hrv")) > 0
    assert [r["error"] for r in store.query(wife.id, "sync_log")] == [None]

    status = run_cli("status")
    assert status.exit_code == 0
    blocks = dict((b.split("（", 1)[0].strip(), b) for b in status.output.split("== ") if b.strip())
    assert "auth_expired" in blocks["me"]
    assert "auth_expired" not in blocks["wife"]


def test_cli_uses_each_accounts_local_today(cli_env: dict[str, Any]) -> None:
    """审查修复第 1 轮第 4 条：CLI 的 sync 和 backfill 对每个账号分别按其时区计算 today。

    UTC+14 与 UTC-11 相差 25 小时，任何时刻两地的日期都不同。
    """
    run_cli("account", "add", "east", "--region", "global", "--tz", "Pacific/Kiritimati")
    run_cli("account", "add", "west", "--region", "global", "--tz", "Pacific/Pago_Pago")
    before = datetime.now(UTC)
    assert run_cli("sync").exit_code == 0
    store = Store(cli_env["db"])
    east, west = store.get_account("east"), store.get_account("west")
    assert east is not None and west is not None
    got = dict(cli_env["todays"])
    assert got[east.id] != got[west.id]
    after = datetime.now(UTC)
    assert got[east.id] in {sync.local_today("Pacific/Kiritimati", t) for t in (before, after)}
    assert got[west.id] in {sync.local_today("Pacific/Pago_Pago", t) for t in (before, after)}

    cli_env["todays"].clear()
    assert run_cli("backfill", "east", "--days", "1").exit_code == 0
    assert cli_env["todays"][east.id] in {
        sync.local_today("Pacific/Kiritimati", t) for t in (before, datetime.now(UTC))
    }


def test_cli_passes_account_region_to_source(cli_env: dict[str, Any]) -> None:
    """区域：CLI 为每个账号用它自己的 region 创建数据源；cn 和 global 账号可以同时同步。"""
    run_cli("account", "add", "me", "--region", "cn", "--tz", "Asia/Shanghai")
    run_cli("account", "add", "friend", "--region", "global", "--tz", "UTC")
    assert run_cli("sync").exit_code == 0
    assert cli_env["regions"] == {"me": "cn", "friend": "global"}


# ---------------------------------------------------------------- 区域 / 安全（GarminSource）


class FakeGarmin:
    """替换 garminconnect.Garmin：记录构造参数；login 行为由类属性控制。"""

    instances: list[FakeGarmin] = []
    login_error: BaseException | None = None

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.args, self.kwargs = args, kwargs
        FakeGarmin.instances.append(self)

    def login(self, tokenstore: str | None = None) -> None:
        if FakeGarmin.login_error is not None:
            raise FakeGarmin.login_error

    def _none(self, *args: Any) -> Any:
        return None

    get_hrv_data = get_stats = get_sleep_data = get_heart_rates = _none
    get_nutrition_daily_food_log = _none


@pytest.fixture
def fake_garmin(monkeypatch: pytest.MonkeyPatch) -> type[FakeGarmin]:
    FakeGarmin.instances = []
    FakeGarmin.login_error = None
    monkeypatch.setattr(garmin_mod, "Garmin", FakeGarmin)
    return FakeGarmin


@pytest.mark.parametrize(("region", "is_cn"), [("cn", True), ("global", False)])
def test_garmin_source_sets_is_cn_by_region(
    fake_garmin: type[FakeGarmin], region: str, is_cn: bool
) -> None:
    """区域：每个账号按自己的 region 设置 is_cn。"""
    garmin_mod.GarminSource(region, "/nonexistent/.garminconnect-x")
    assert fake_garmin.instances[-1].kwargs.get("is_cn") is is_cn


def test_garmin_source_cn_and_global_side_by_side(fake_garmin: type[FakeGarmin]) -> None:
    """区域：一个 cn 账号和一个 global 账号的数据源可以同时存在，互不影响。"""
    a = garmin_mod.GarminSource("cn", "/nonexistent/.garminconnect-a")
    b = garmin_mod.GarminSource("global", "/nonexistent/.garminconnect-b")
    assert a.api is not b.api
    assert a.api.kwargs["is_cn"] is True  # type: ignore[attr-defined]
    assert b.api.kwargs["is_cn"] is False  # type: ignore[attr-defined]


def test_garmin_source_login_failure_hides_message(fake_garmin: type[FakeGarmin]) -> None:
    """安全 + 认证：token 登录失败转换成 AuthExpired，消息和异常链里都不带原始消息。"""
    fake_garmin.login_error = garmin_mod.GarminConnectAuthenticationError(SECRET_MSG)
    with pytest.raises(AuthExpired) as ei:
        garmin_mod.GarminSource("cn", "/nonexistent/.garminconnect-x")
    assert PASSWORD not in str(ei.value) and TOKEN not in str(ei.value)
    assert ei.value.__cause__ is None
    assert ei.value.__suppress_context__ is True


class _Resp:
    def __init__(self, status_code: int) -> None:
        self.status_code = status_code


def _conn_error(status: int | None) -> Exception:
    e = garmin_mod.GarminConnectConnectionError(SECRET_MSG)
    if status is not None:
        e.response = _Resp(status)
    return e


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        (garmin_mod.GarminConnectTooManyRequestsError(SECRET_MSG), RateLimited),
        (garmin_mod.GarminConnectAuthenticationError(SECRET_MSG), AuthExpired),
        (_conn_error(500), ConnectionError),
        (_conn_error(None), ConnectionError),
    ],
    ids=["429", "auth", "http500", "no_response"],
)
def test_garmin_source_wraps_library_errors_without_message(
    fake_garmin: type[FakeGarmin], exc: Exception, expected: type[Exception]
) -> None:
    """安全 + 限流 + 认证：库异常转换成 RateLimited / AuthExpired / 普通错误，丢弃原始消息。"""
    src = garmin_mod.GarminSource("cn", "/nonexistent/.garminconnect-x")

    def boom(*args: Any) -> Any:
        raise exc

    src.api.get_hrv_data = boom  # type: ignore[attr-defined]
    with pytest.raises(expected) as ei:
        src.fetch_daily("hrv", TODAY)
    assert PASSWORD not in str(ei.value) and TOKEN not in str(ei.value)
    assert PASSWORD not in repr(ei.value) and TOKEN not in repr(ei.value)
    assert ei.value.__cause__ is None and ei.value.__suppress_context__ is True


@pytest.mark.parametrize("status", [204, 404])
def test_garmin_source_no_data_status_returns_none(
    fake_garmin: type[FakeGarmin], status: int
) -> None:
    """DataSource 协议：无数据（204/404）时 fetch_daily 返回 None。"""
    src = garmin_mod.GarminSource("cn", "/nonexistent/.garminconnect-x")

    def boom(*args: Any) -> Any:
        raise _conn_error(status)

    src.api.get_sleep_data = boom  # type: ignore[attr-defined]
    assert src.fetch_daily("sleep", TODAY) is None


@pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")
@pytest.mark.parametrize("path", [".garminconnect-me", ".garminconnect", ".env"])
def test_token_path_is_gitignored(path: str) -> None:
    """安全：token 路径（~/.garminconnect-<名字>，若放在仓库里）和 .env 在 .gitignore 范围内。"""
    res = subprocess.run(  # noqa: S603
        ["git", "check-ignore", "-q", "--no-index", path],  # noqa: S607
        cwd=REPO,
        check=False,
    )
    assert res.returncode == 0, f"{path} is not ignored by .gitignore"


def test_default_tokenstore_outside_repo() -> None:
    """安全：默认 token 路径是 ~/.garminconnect-<名字>（不在仓库里）。"""
    p = Path(garmin_mod.default_tokenstore("me"))
    assert p == Path("~/.garminconnect-me").expanduser()
    assert REPO not in p.parents


# ---------------------------------------------------------------- 规格缺口决议


def test_gap1_day_is_date_and_utc_fields_format() -> None:
    """缺口决议 1：dataclass 的 day 是 datetime.date；*_utc 为 YYYY-MM-DDTHH:MM:SSZ 字符串。"""
    sleep_row = parse.parse_sleep(TODAY, load("sleep"))
    hrv_row = parse.parse_hrv(TODAY, load("hrv"))
    stats_row = parse.parse_stats(TODAY, load("stats"))
    acts = parse.parse_activities(load("activities"), "Asia/Shanghai")
    for row in (sleep_row, hrv_row, stats_row, *acts):
        assert row is not None
        assert type(row.day) is date
    assert sleep_row is not None
    for value in (
        sleep_row.start_utc,
        sleep_row.end_utc,
        *(a.start_utc for a in acts),
        *(h.ts_utc for h in parse.parse_heart_rates(load("heart_rates"))),
        *(w.ts_utc for w in parse.parse_weigh_ins(load("weigh_ins"))),
    ):
        assert isinstance(value, str) and UTC_RE.match(value), value


@pytest.mark.parametrize("table", ["hr_sample", "weigh_in", "profile", "sync_log"])
def test_gap3_query_ignores_dates_for_tables_without_day(
    store: Store, account_id: int, table: str
) -> None:
    """缺口决议 3：没有 day 列的表忽略 start/end，返回该账号全部行。"""
    src, slp = source_and_sleep()
    backfill_account(store, account_id, src, TODAY, 3, sleep=slp)
    full = store.query(account_id, table)
    assert full
    far = date(2000, 1, 1)
    assert store.query(account_id, table, start=far, end=far) == full


def test_gap5_days_ok_plus_failed_equals_requested(store: Store, account_id: int) -> None:
    """缺口决议 5：同一天多类数据失败只算一天；营养失败不算；days_ok + days_failed = 请求天数。"""
    bad = date(2026, 11, 17)

    def fail(name: str, args: tuple[Any, ...]) -> BaseException | None:
        if name != "fetch_daily":
            return None
        kind, day = args
        if day == bad and kind in ("hrv", "sleep"):
            return RuntimeError("500")
        if kind == "nutrition":
            return RuntimeError("403")
        return None

    src, slp = source_and_sleep(fail=fail)
    r = backfill_account(store, account_id, src, TODAY, 7, sleep=slp)
    assert r.error is None
    assert r.failed_days == [bad]
    assert (r.days_ok, r.days_failed) == (6, 1)
    assert r.days_ok + r.days_failed == 7


def test_gap5_failed_day_retried_on_resume(store: Store, account_id: int) -> None:
    """补拉可中断续跑：失败那天（旧日期）在下次补拉时重新请求失败的数据，成功后补齐。"""
    bad = date(2026, 11, 14)

    def fail(name: str, args: tuple[Any, ...]) -> BaseException | None:
        return RuntimeError("500") if name == "fetch_daily" and args == ("hrv", bad) else None

    src, slp = source_and_sleep(fail=fail)
    backfill_account(store, account_id, src, TODAY, 10, sleep=slp)
    assert not store.has_raw(account_id, "hrv", bad.isoformat())

    src2, slp2 = source_and_sleep()
    r = backfill_account(store, account_id, src2, TODAY, 10, sleep=slp2)
    assert ("hrv", bad) in src2.daily_requests()
    assert ("stats", bad) not in src2.daily_requests()  # 已有 raw 的不重复请求
    assert r.days_failed == 0
    assert bad.isoformat() in {str(x["day"]) for x in store.query(account_id, "daily_hrv")}


@pytest.mark.parametrize(
    "payload", [None, {}, "fixture"], ids=["none", "empty_dict", "empty_lists"]
)
def test_gap6_nutrition_empty_saves_raw(store: Store, account_id: int, payload: Any) -> None:
    """缺口决议 6：营养返回空时照常保存 raw（补拉时不反复请求），daily_nutrition 无行。"""

    def daily(kind: str, day: date) -> Any:
        if kind == "nutrition":
            return daily_payload("nutrition", day) if payload == "fixture" else payload
        return daily_payload(kind, day)

    backfill_account(store, account_id, FakeSource(daily=daily), TODAY, 5, sleep=FakeSleep())
    for i in range(5):
        assert store.has_raw(account_id, "nutrition", (TODAY - timedelta(days=i)).isoformat())
    assert store.query(account_id, "daily_nutrition") == []

    src2 = FakeSource(daily=daily)
    backfill_account(store, account_id, src2, TODAY, 5, sleep=FakeSleep())
    old = {TODAY - timedelta(days=i) for i in (3, 4)}
    assert not {("nutrition", d) for d in old} & src2.daily_requests()


def test_gap6_nutrition_error_saves_no_raw(store: Store, account_id: int) -> None:
    """缺口决议 6：营养报错时不写 raw，也不算失败；其他每日数据照常保存 raw。"""

    def fail(name: str, args: tuple[Any, ...]) -> BaseException | None:
        return RuntimeError("403") if name == "fetch_daily" and args[0] == "nutrition" else None

    src, slp = source_and_sleep(fail=fail)
    r = backfill_account(store, account_id, src, TODAY, 3, sleep=slp)
    assert r.days_failed == 0 and r.error is None
    for i in range(3):
        key = (TODAY - timedelta(days=i)).isoformat()
        assert not store.has_raw(account_id, "nutrition", key)
        for kind in DAILY_KINDS:
            if kind != "nutrition":
                assert store.has_raw(account_id, kind, key)
    assert store.query(account_id, "daily_nutrition") == []


def test_gap7_empty_db_sync_fetches_last_7_days(store: Store, account_id: int) -> None:
    """缺口决议 7：数据库为空时 sync_account 拉取最近 7 天（today-6 ~ today）。"""
    src, slp = source_and_sleep()
    r = sync_account(store, account_id, src, TODAY, sleep=slp)
    window = {TODAY - timedelta(days=i) for i in range(7)}
    assert src.daily_requests() == {(k, d) for k in DAILY_KINDS for d in window}
    assert r.days_ok == 7 and r.days_failed == 0
    assert src.calls_of("fetch_activities") == [(TODAY - timedelta(days=6), TODAY)]


def test_gap8_raw_kind_and_key_naming(store: Store, account_id: int) -> None:
    """缺口决议 8：profile/devices 的 key=latest；activities/weigh_ins 的 key=<开始>_<结束>；
    activity_hr_zones 的 key=运动 ID；每日数据 key=日期。"""
    src, slp = source_and_sleep()
    backfill_account(store, account_id, src, TODAY, 3, sleep=slp)
    keys = {(k, key) for k, key, _ in store.iter_raw(account_id)}
    rng = f"{TODAY - timedelta(days=2)}_{TODAY}"
    expected = {
        ("profile", "latest"),
        ("devices", "latest"),
        ("activities", rng),
        ("weigh_ins", rng),
        ("activity_hr_zones", "1234567890"),
        ("activity_hr_zones", "1234567891"),
    } | {(k, (TODAY - timedelta(days=i)).isoformat()) for k in DAILY_KINDS for i in range(3)}
    assert keys == expected


def test_gap9_weigh_in_skip_count_logged(caplog: pytest.LogCaptureFixture) -> None:
    """缺口决议 9：体重解析不了的条目跳过，跳过数量用 warning 输出；source=garmin。"""
    caplog.set_level(logging.WARNING)
    rows = parse.parse_weigh_ins(load("weigh_ins"))
    assert {r.source for r in rows} == {"garmin"}
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert warnings, "跳过条目时应输出 warning"
    assert any("2" in r.getMessage() for r in warnings)


def test_gap10_profile_updated_at_is_utc_now() -> None:
    """缺口决议 10：ProfileRow.updated_at = 解析时的 UTC 时间。"""
    before = datetime.now(UTC).replace(microsecond=0)
    row = parse.parse_profile(load("profile"))
    after = datetime.now(UTC)
    assert row is not None and UTC_RE.match(row.updated_at)
    ts = datetime.fromisoformat(row.updated_at.replace("Z", "+00:00"))
    assert before <= ts <= after


# ---------------------------------------------------------------- 限流边界


def test_rate_limit_succeeds_on_third_retry(store: Store, account_id: int) -> None:
    """限流：前 3 次都 429，第 3 次重试（第 4 次请求）成功 → 不报错，退避 60/120/240。"""
    n = 0

    def fail(name: str, args: tuple[Any, ...]) -> BaseException | None:
        nonlocal n
        n += 1
        return RateLimited("429") if n <= 3 else None

    src, slp = source_and_sleep(fail=fail)
    r = backfill_account(store, account_id, src, TODAY, 1, sleep=slp)
    assert [s for s in slp.calls if s != 1.0] == [60, 120, 240]
    assert r.error is None and r.days_ok == 1


def test_rate_limit_backoff_resets_per_request(store: Store, account_id: int) -> None:
    """限流：每个请求独立计算重试次数——两个请求各被 429 两次，都能成功，不提前停止。"""
    seen: dict[Any, int] = {}

    def fail(name: str, args: tuple[Any, ...]) -> BaseException | None:
        k = (name, args)
        seen[k] = seen.get(k, 0) + 1
        if name in ("fetch_profile", "fetch_devices") and seen[k] <= 2:
            return RateLimited("429")
        return None

    src, slp = source_and_sleep(fail=fail)
    r = backfill_account(store, account_id, src, TODAY, 1, sleep=slp)
    assert r.error is None
    assert [s for s in slp.calls if s != 1.0] == [60, 120, 60, 120]


def test_rate_limited_stop_writes_sync_log_with_error(store: Store, account_id: int) -> None:
    """限流：中途持续 429 停止同步，sync_log 的 error 与 SyncResult.error 一致。"""

    def fail(name: str, args: tuple[Any, ...]) -> BaseException | None:
        if name == "fetch_daily" and args == ("sleep", TODAY - timedelta(days=1)):
            return RateLimited("429")
        return None

    src, slp = source_and_sleep(fail=fail)
    r = backfill_account(store, account_id, src, TODAY, 5, sleep=slp)
    assert r.error is not None
    logs = store.query(account_id, "sync_log")
    assert [x["error"] for x in logs] == [r.error]
    assert logs[0]["days_ok"] == r.days_ok == 1
    # 停止之后不再请求更早的天
    assert all(d >= TODAY - timedelta(days=1) for _, d in src.daily_requests())


# ---------------------------------------------------------------- 审查修复第 1 轮


def test_round1_5_local_today_rejects_naive_datetime() -> None:
    """审查修复第 1 轮第 5 条：local_today 收到不带时区的 now 时抛 ValueError。"""
    with pytest.raises(ValueError):
        sync.local_today("Asia/Shanghai", datetime(2026, 11, 20, 23, 0))  # noqa: DTZ001


def test_round1_1_zone_rows_retracted_when_zone_payload_shrinks(
    store: Store, account_id: int
) -> None:
    """审查修复第 1 轮第 1 条：activity_hr_zones 覆盖时撤销旧数据里有、新数据里没有的区间。"""
    zones = load("activity_hr_zones")
    store.apply_raw(account_id, "activity_hr_zones", "1234567890", zones)
    assert len(store.query(account_id, "activity_hr_zone")) == 5
    store.apply_raw(account_id, "activity_hr_zones", "1234567890", zones[:2])
    got = sorted(r["zone"] for r in store.query(account_id, "activity_hr_zone"))
    assert got == [1, 2]
    online = store.query(account_id, "activity_hr_zone")
    store.rebuild(account_id)
    assert store.query(account_id, "activity_hr_zone") == online


def test_round1_1_profile_none_retracts_profile_row(store: Store, account_id: int) -> None:
    """审查修复第 1 轮第 1 条：资料重新拉取变成 None 时 profile 行消失（只影响本账号）。"""
    other = store.add_account("wife", "cn", "Asia/Shanghai")
    for acc in (account_id, other):
        store.apply_raw(acc, "profile", "latest", load("profile"))
    store.apply_raw(account_id, "profile", "latest", None)
    assert store.query(account_id, "profile") == []
    assert len(store.query(other, "profile")) == 1


def test_round1_5_zones_kept_when_activity_removed(store: Store, account_id: int) -> None:
    """审查修复第 1 轮第 5 条：运动从列表中消失时，它的 activity_hr_zone 行保留。"""
    src, slp = source_and_sleep()
    backfill_account(store, account_id, src, TODAY, 3, sleep=slp)
    before = store.query(account_id, "activity_hr_zone")
    src2, slp2 = source_and_sleep(activities=[])
    sync_account(store, account_id, src2, TODAY, sleep=slp2)
    assert store.query(account_id, "activity") == []
    assert store.query(account_id, "activity_hr_zone") == before


def test_round1_5_fetched_order_strict_for_rapid_saves(store: Store, account_id: int) -> None:
    """审查修复第 1 轮第 2、5 条：同一连接内快速连续保存，rebuild 仍以最后保存的为准。"""
    key_a, key_b = "2026-11-11_2026-11-20", "2026-11-18_2026-11-20"
    for i in range(30):
        hr = 100 + i
        key = key_a if i % 2 == 0 else key_b
        a = make_activity(4242, "2026-11-19 02:00:00", hr)
        store.save_raw(account_id, "activities", key, [a])
    store.rebuild(account_id)
    assert [r["avg_hr"] for r in store.query(account_id, "activity")] == [129]


# ---------------------------------------------------------------- 审查修复第 2 轮


def test_round2_4_returned_records_outside_range_are_written(store: Store, account_id: int) -> None:
    """审查修复第 2 轮第 4 条：返回结果中落在 [s, e] 之外的记录照常写入，不丢数据。

    范围 11-18~11-20，返回的运动在上海时间 11-25 和 11-10。
    """
    later = make_activity(5001, "2026-11-25 02:00:00")
    earlier = make_activity(5002, "2026-11-10 02:00:00")
    inside = make_activity(5003, "2026-11-19 02:00:00")
    store.apply_raw(account_id, "activities", "2026-11-18_2026-11-20", [later, earlier, inside])
    days = {str(r["id"]): str(r["day"]) for r in store.query(account_id, "activity")}
    assert days == {"5001": "2026-11-25", "5002": "2026-11-10", "5003": "2026-11-19"}
    store.rebuild(account_id)
    assert {str(r["id"]) for r in store.query(account_id, "activity")} == {"5001", "5002", "5003"}


# ---------------------------------------------------------------- 多账号隔离


@pytest.mark.parametrize("method", ["apply_raw"])
def test_apply_raw_requires_account_id(method: str) -> None:
    """多账号隔离：第 3 轮新增的公开接口 apply_raw 第一个参数也是必填的 account_id。"""
    import inspect

    params = list(inspect.signature(getattr(Store, method)).parameters.values())
    assert params[1].name == "account_id"
    assert params[1].default is inspect.Parameter.empty


def test_import_raw_dir_isolated_per_account(tmp_path: Path) -> None:
    """多账号隔离 + 导入：导入到账号 b 不影响账号 a 的数据。"""
    from test_sync import write_raw_dir

    write_raw_dir(tmp_path / "b", [TODAY])
    store = Store(":memory:")
    a = store.add_account("me", "cn", "Asia/Shanghai")
    b = store.add_account("wife", "cn", "Asia/Shanghai")
    src, slp = source_and_sleep(bump=10)
    backfill_account(store, a, src, TODAY, 1, sleep=slp)
    a_hrv = store.query(a, "daily_hrv")
    sync.import_raw_dir(store, b, tmp_path / "b")
    assert store.query(a, "daily_hrv") == a_hrv
    assert [r["last_night_avg"] for r in store.query(b, "daily_hrv")] == [50]
