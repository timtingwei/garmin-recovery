"""网页后续第 2 轮 PR B 的验收测试（docs/specs/web-followup-2.md「PR B」，Issue #25）。

覆盖：B1 网页绑定 Garmin（登录 / 验证码 / 身份比对 / 老账号 / 区域锁 / 限流 / 测试连接 / 补拉）、
B2 家庭成员、B3 修改密码、B4 隐藏内部账号名、终端 login 补写身份、旧数据库迁移、隔离与凭据不泄露。

接口约定（规格「PR B 实现约定」）：
- garmin_recovery.ingest.garmin_login：GarminIdentity(user_id, display_name, devices)、
  LoginError(code)、GarminLogin 协议（login / resume / identity）
- create_app(store, *, now, sync_manager, garmin_login)
- Store.set_garmin_identity / set_region / has_data / raw_garmin_user_id；Account 新字段
- SyncManager.start_backfill / backfill_status；backfill_account(..., progress=...)
- UserStore.add_member / change_password
- garmin_recovery.cli.make_garmin_login()

Garmin 一律用 FakeGarmin（不访问网络）：login / resume 真的往 tokenstore 目录写一个 token 文件，
identity 在 token 文件不存在时抛 AuthExpired，这样能断言"原 token 不变 / 被替换"。
tokenstore 都在 tmp_path 下（GARMIN_TOKEN_DIR 也指向 tmp_path）。
界面文字（Playwright）不在这里测，由 Lead 冒烟测试负责。
"""

from __future__ import annotations

import asyncio
import importlib
import logging
import sqlite3
from datetime import date
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from fakes import FakeSleep, FakeSource
from fastapi.testclient import TestClient
from test_web_followup2a import COOLDOWN, NOON_SH, SH, TIMES, Deferred, Factory, run_now
from typer.testing import CliRunner
from webworld import PW_ALICE, PW_BOB, Clock, users_module, web_app_module

from garmin_recovery import cli
from garmin_recovery import sync as sync_mod
from garmin_recovery.ingest import garmin as garmin_mod
from garmin_recovery.ingest.parse import StatsRow
from garmin_recovery.ingest.source import AuthExpired
from garmin_recovery.storage.db import Store

LDN = "Europe/London"
# 很独特的内部账号名：任何网页 API 响应里都不应出现
NAME_A = "acct_internal_zq9"
NAME_B = "acct_internal_bob_k4"
GARMIN_USER = "someone@example.invalid"
GARMIN_PW = "garmin-PASSWORD-zz-7Hq2-uniq"  # noqa: S105 (fictional)
MFA_CODE = "246810"
RAW_GARMIN_MSG = "GARMIN-RAW-ERR 401 Unauthorized sso.example.invalid xq77"
TOKEN_FILE = "oauth2_token.json"  # noqa: S105 (file name)
NICK = "Nick Zhao Fake"
DEVICE = "tactix Delta Solar"
CAROL_PW = "carol-INIT-pw-58kq"  # noqa: S105 (fictional)
NEW_PW = "alice-NEW-pw-31vx"  # noqa: S105 (fictional)
WRONG_PW = "wrong-password-123"  # noqa: S105 (fictional)
EIGHT_PW = "12345678"  # noqa: S105 (fictional)
GARMIN_KEYS = {
    "bound",
    "region",
    "timezone",
    "display_name",
    "devices",
    "bound_at",
    "auth_expired",
    "has_data",
}
BACKFILL_KEYS = {"running", "done_days", "total_days", "started_at", "finished_at", "error"}
OLD_SCHEMA = """
CREATE TABLE garmin_account (
    id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL, region TEXT NOT NULL,
    timezone TEXT NOT NULL, tokenstore TEXT, created_at TEXT NOT NULL);
"""


def gl() -> ModuleType:
    return importlib.import_module("garmin_recovery.ingest.garmin_login")


def jobs() -> ModuleType:
    return importlib.import_module("garmin_recovery.jobs")


def _in_event_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


# ---------------------------------------------------------------- 假的 Garmin 登录客户端


class FakeGarmin:
    """实现 GarminLogin 协议，不访问网络。

    - password / code：正确的密码和验证码；mfa=True 时 login 返回暂存状态（不写 token）
    - fail：设置为 LoginError 的 code 时 login 直接抛出（模拟 429 → garmin_unavailable 等）
    - expired：identity 抛 AuthExpired
    - 所有 LoginError 都链着一个带 Garmin 原始消息的异常（检查原始消息不透传）
    """

    def __init__(
        self,
        *,
        user_id: str = "9001",
        display_name: str | None = NICK,
        devices: tuple[str, ...] = (DEVICE,),
        mfa: bool = False,
    ) -> None:
        self.user_id = user_id
        self.display_name = display_name
        self.devices = list(devices)
        self.mfa = mfa
        self.password = GARMIN_PW
        self.code = MFA_CODE
        self.fail: str | None = None
        self.expired = False
        self.calls: list[tuple[str, str, str]] = []  # (方法, region, tokenstore)
        self.states: list[object] = []
        self.resumed_states: list[object] = []
        self.in_loop: list[bool] = []
        self.n = 0

    def _err(self, code: str) -> Exception:
        err: Exception = gl().LoginError(code)
        err.__cause__ = RuntimeError(RAW_GARMIN_MSG)
        return err

    def write_token(self, tokenstore: str) -> None:
        self.n += 1
        p = Path(tokenstore)
        p.mkdir(parents=True, exist_ok=True)
        (p / TOKEN_FILE).write_text(f"token user={self.user_id} n={self.n}", encoding="utf-8")

    def login(self, region: str, username: str, password: str, tokenstore: str) -> object | None:
        self.calls.append(("login", region, tokenstore))
        self.in_loop.append(_in_event_loop())
        if self.fail:
            raise self._err(self.fail)
        if password != self.password:
            raise self._err("invalid_credentials")
        if self.mfa:
            state = object()
            self.states.append(state)
            return state
        self.write_token(tokenstore)
        return None

    def resume(self, region: str, mfa_state: object, code: str, tokenstore: str) -> None:
        self.calls.append(("resume", region, tokenstore))
        self.in_loop.append(_in_event_loop())
        self.resumed_states.append(mfa_state)
        if code != self.code:
            raise self._err("mfa_failed")
        self.write_token(tokenstore)

    def identity(self, region: str, tokenstore: str) -> Any:
        self.calls.append(("identity", region, tokenstore))
        self.in_loop.append(_in_event_loop())
        if self.expired or not (Path(tokenstore) / TOKEN_FILE).exists():
            raise AuthExpired("expired")
        return gl().GarminIdentity(
            user_id=self.user_id, display_name=self.display_name, devices=list(self.devices)
        )

    def count(self, method: str) -> int:
        return sum(1 for c in self.calls if c[0] == method)


def token_text(tokenstore: str | Path) -> str | None:
    p = Path(tokenstore) / TOKEN_FILE
    return p.read_text(encoding="utf-8") if p.exists() else None


# ---------------------------------------------------------------- 环境


class BEnv:
    """文件数据库 + 两个账号（内部名 NAME_A / NAME_B）+ SyncManager + FakeGarmin + 应用。

    网页用户 alice（管理员）→ NAME_A（cn，上海），bob → NAME_B（global，伦敦）。
    两个账号都是新建的（bound_at 为空 = 未绑定）。
    """

    def __init__(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        *,
        executor: Any = run_now,
        garmin: FakeGarmin | None = None,
        with_login: bool = True,
    ) -> None:
        self.tmp_path = tmp_path
        self.tokens = tmp_path / "tokens"
        monkeypatch.setenv("GARMIN_TOKEN_DIR", str(self.tokens))
        self.db_path = tmp_path / "garmin.db"
        self.store = Store(self.db_path)
        self.ts_a = str(self.tokens / NAME_A)
        self.ts_b = str(self.tokens / NAME_B)
        self.a = int(self.store.add_account(NAME_A, "cn", SH, self.ts_a))
        self.b = int(self.store.add_account(NAME_B, "global", LDN, self.ts_b))
        self.clock = Clock(NOON_SH)
        self.factory = Factory()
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
        self.garmin = garmin or FakeGarmin()
        self.users = users_module().UserStore(self.store)
        self.alice_id = self.users.add_user(
            "alice", PW_ALICE, NAME_A, display_name="Alice", is_admin=True
        )
        self.bob_id = self.users.add_user("bob", PW_BOB, NAME_B, display_name="Bob")
        extra: dict[str, Any] = {"garmin_login": self.garmin} if with_login else {}
        self.app = web_app_module().create_app(
            self.store, now=self.clock, sync_manager=self.mgr, **extra
        )

    def login(self, username: str, password: str) -> TestClient:
        c = TestClient(self.app)
        r = c.post("/api/login", json={"username": username, "password": password})
        assert r.status_code == 200, r.text
        return c

    def alice(self) -> TestClient:
        return self.login("alice", PW_ALICE)

    def bob(self) -> TestClient:
        return self.login("bob", PW_BOB)

    def acc(self, account_id: int) -> Any:
        return Store(self.db_path).get_account_by_id(account_id)

    def pending_dirs(self) -> list[Path]:
        return sorted(self.tokens.glob("*.pending-*")) if self.tokens.exists() else []

    def add_data(self, account_id: int, *, profile_id: Any = "absent") -> None:
        """让账号"已有数据"：一天的 daily_stats；
        profile_id 不是 "absent" 时再存一份 raw profile（None 表示 profile 里没有 id）。"""
        self.store.upsert(
            account_id, [StatsRow(date(2026, 11, 19), 55, 30, 90, 20, 8000, 2100, 600, 1500)]
        )
        if profile_id != "absent":
            profile: dict[str, Any] = {"displayName": "x", "userData": {"gender": "MALE"}}
            if profile_id is not None:
                profile["id"] = profile_id
            self.store.save_raw(account_id, "profile", "latest", profile)


def garmin_login(c: TestClient, *, region: str | None = None, password: str = GARMIN_PW) -> Any:
    body: dict[str, Any] = {"username": GARMIN_USER, "password": password}
    if region is not None:
        body["region"] = region
    return c.post("/api/garmin/login", json=body)


def bind(env: BEnv, c: TestClient) -> None:
    r = garmin_login(c)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "ok"


def detail(r: Any) -> Any:
    try:
        return r.json().get("detail")
    except (ValueError, AttributeError):
        return None


# ================================================================ 接口形状


def test_garmin_login_module_interface() -> None:
    m = gl()
    ident = m.GarminIdentity(user_id="42", display_name="N", devices=["D"])
    assert (ident.user_id, ident.display_name, ident.devices) == ("42", "N", ["D"])
    with pytest.raises(AttributeError):
        ident.user_id = "43"  # type: ignore[misc]  # frozen
    for code in ("invalid_credentials", "mfa_failed", "garmin_unavailable"):
        e = m.LoginError(code)
        assert isinstance(e, Exception)
        assert e.code == code
        assert str(e) == code  # 异常消息只放 code
    assert hasattr(m, "GarminLogin")
    assert hasattr(m, "GarminConnectLogin")


def test_account_new_fields_have_defaults() -> None:
    from garmin_recovery.storage.db import Account

    acc = Account(1, "x", "cn", SH, None)
    assert acc.garmin_user_id is None
    assert acc.garmin_display_name is None
    assert acc.garmin_devices == []
    assert acc.bound_at is None


# ================================================================ Store


def test_store_add_account_is_unbound(tmp_path: Path) -> None:
    store = Store(tmp_path / "g.db")
    acc = store.get_account_by_id(store.add_account("x", "cn", SH))
    assert acc.bound_at is None
    assert acc.garmin_user_id is None
    assert acc.garmin_devices == []


def test_store_set_garmin_identity(tmp_path: Path) -> None:
    store = Store(tmp_path / "g.db")
    aid = store.add_account("x", "cn", SH)
    other = store.add_account("y", "cn", SH)
    ident = gl().GarminIdentity(user_id="9001", display_name=NICK, devices=[DEVICE, "Edge 530"])
    store.set_garmin_identity(aid, ident, "2026-11-20T04:00:00Z")
    acc = Store(tmp_path / "g.db").get_account_by_id(aid)  # 新连接：已持久化
    assert acc.garmin_user_id == "9001"
    assert acc.garmin_display_name == NICK
    assert acc.garmin_devices == [DEVICE, "Edge 530"]
    assert acc.bound_at == "2026-11-20T04:00:00Z"
    assert store.get_account_by_id(other).bound_at is None


def test_store_set_region(tmp_path: Path) -> None:
    store = Store(tmp_path / "g.db")
    aid = store.add_account("x", "cn", SH)
    store.set_region(aid, "global")
    assert store.get_account_by_id(aid).region == "global"


def test_store_has_data(tmp_path: Path) -> None:
    store = Store(tmp_path / "g.db")
    a = store.add_account("a", "cn", SH)
    b = store.add_account("b", "cn", SH)
    c = store.add_account("c", "cn", SH)
    assert store.has_data(a) is False
    store.upsert(b, [StatsRow(date(2026, 11, 19), 55, 30, 90, 20, 8000, 2100, 600, 1500)])
    assert store.has_data(b) is True  # 只有结构化数据
    store.save_raw(c, "devices", "latest", [{"productDisplayName": DEVICE}])
    assert store.has_data(c) is True  # 只有 raw_payload
    assert store.has_data(a) is False  # 别人的数据不算


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"id": 100001}, "100001"),
        ({"id": 7}, "7"),
        ({"displayName": "no id"}, None),
        ({"id": None}, None),
        ({"id": 0}, None),
        ({"id": -5}, None),
        ({"id": "abc"}, None),
        ({"id": 1.5}, None),
    ],
    ids=["int", "small", "missing", "null", "zero", "negative", "text", "float"],
)
def test_store_raw_garmin_user_id(tmp_path: Path, payload: Any, expected: str | None) -> None:
    store = Store(tmp_path / "g.db")
    aid = store.add_account("x", "cn", SH)
    store.save_raw(aid, "profile", "latest", payload)
    assert store.raw_garmin_user_id(aid) == expected


def test_store_raw_garmin_user_id_none_without_profile(tmp_path: Path) -> None:
    store = Store(tmp_path / "g.db")
    aid = store.add_account("x", "cn", SH)
    assert store.raw_garmin_user_id(aid) is None
    # devices 原始数据里没有用户 ID，只用 profile
    store.save_raw(aid, "devices", "latest", [{"userProfileId": 9001, "productDisplayName": "D"}])
    assert store.raw_garmin_user_id(aid) is None


def test_store_raw_garmin_user_id_per_account(tmp_path: Path) -> None:
    store = Store(tmp_path / "g.db")
    a = store.add_account("a", "cn", SH)
    b = store.add_account("b", "cn", SH)
    store.save_raw(b, "profile", "latest", {"id": 555})
    assert store.raw_garmin_user_id(a) is None
    assert store.raw_garmin_user_id(b) == "555"


def test_old_database_migration(tmp_path: Path) -> None:
    """旧数据库启动时自动加列，已有账号 bound_at = created_at；之后新建的账号未绑定。"""
    path = tmp_path / "old.db"
    db = sqlite3.connect(path)
    db.executescript(OLD_SCHEMA)
    db.execute(
        "INSERT INTO garmin_account (name, region, timezone, tokenstore, created_at) "
        "VALUES ('me', 'cn', 'Asia/Shanghai', NULL, '2025-01-02T03:04:05Z')"
    )
    db.commit()
    db.close()

    store = Store(path)
    cols = {r[1] for r in store.db.execute("PRAGMA table_info(garmin_account)").fetchall()}
    assert {"garmin_user_id", "garmin_display_name", "garmin_devices", "bound_at"} <= cols
    acc = store.get_account("me")
    assert acc.bound_at == "2025-01-02T03:04:05Z"
    assert acc.garmin_user_id is None
    assert acc.garmin_devices == []
    new = store.get_account_by_id(store.add_account("new", "cn", SH))
    assert new.bound_at is None
    # 再次打开不会出错，也不会改动已有值
    again = Store(path)
    assert again.get_account("me").bound_at == "2025-01-02T03:04:05Z"
    assert again.get_account("new").bound_at is None


def test_migrated_account_shows_bound_in_web(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    db = sqlite3.connect(path)
    db.executescript(OLD_SCHEMA)
    db.execute(
        "INSERT INTO garmin_account (name, region, timezone, tokenstore, created_at) "
        "VALUES (?, 'cn', 'Asia/Shanghai', NULL, '2025-01-02T03:04:05Z')",
        (NAME_A,),
    )
    db.commit()
    db.close()
    store = Store(path)
    users_module().UserStore(store).add_user("alice", PW_ALICE, NAME_A, is_admin=True)
    app = web_app_module().create_app(store, now=Clock(NOON_SH), garmin_login=FakeGarmin())
    c = TestClient(app)
    assert c.post("/api/login", json={"username": "alice", "password": PW_ALICE}).status_code == 200
    body = c.get("/api/garmin").json()
    assert body["bound"] is True
    assert body["bound_at"] == "2025-01-02T03:04:05Z"
    assert body["display_name"] is None  # 还没有 Garmin 昵称；不能退回到内部名
    assert NAME_A not in c.get("/api/garmin").text


# ================================================================ GET /api/garmin


def test_get_garmin_unbound(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = BEnv(tmp_path, monkeypatch)
    r = env.alice().get("/api/garmin")
    assert r.status_code == 200, r.text
    body = r.json()
    assert GARMIN_KEYS <= set(body)
    assert body["bound"] is False
    assert body["display_name"] is None
    assert body["devices"] == []  # 决议 6
    assert body["bound_at"] is None
    assert body["region"] == "cn"
    assert body["timezone"] == SH
    assert body["auth_expired"] is False
    assert body["has_data"] is False


def test_get_garmin_has_data_and_auth_expired(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = BEnv(tmp_path, monkeypatch)
    env.add_data(env.a)
    env.store.log_sync(env.a, "2026-11-20T01:00:00Z", "2026-11-20T01:00:05Z", 0, 0, "auth_expired")
    body = env.alice().get("/api/garmin").json()
    assert body["has_data"] is True
    assert body["auth_expired"] is True
    assert env.bob().get("/api/garmin").json()["has_data"] is False


NEW_ENDPOINTS = [
    ("GET", "/api/garmin", None),
    ("POST", "/api/garmin/login", {"username": GARMIN_USER, "password": GARMIN_PW}),
    ("POST", "/api/garmin/mfa", {"login_id": "x", "code": MFA_CODE}),
    ("POST", "/api/garmin/test", None),
    ("POST", "/api/garmin/backfill", {"days": 30}),
    ("GET", "/api/garmin/backfill", None),
    ("GET", "/api/family/members", None),
    (
        "POST",
        "/api/family/members",
        {"display_name": "C", "username": "carol", "password": "x" * 8},
    ),
    ("POST", "/api/me/password", {"current_password": PW_ALICE, "new_password": NEW_PW}),
]


@pytest.mark.parametrize(("method", "path", "body"), NEW_ENDPOINTS)
def test_new_endpoints_require_login(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, method: str, path: str, body: Any
) -> None:
    env = BEnv(tmp_path, monkeypatch)
    r = TestClient(env.app).request(method, path, json=body)
    assert r.status_code == 401
    assert env.garmin.calls == []
    assert env.factory.accounts == []


# ================================================================ 绑定成功（首次绑定、无数据）


def test_bind_success_saves_token_and_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = BEnv(tmp_path, monkeypatch)
    c = env.alice()
    r = garmin_login(c)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "ok"
    assert body["display_name"] == NICK
    assert body["devices"] == [DEVICE]

    # token 在正式位置，临时目录已清理
    assert token_text(env.ts_a) is not None
    assert env.pending_dirs() == []
    acc = env.acc(env.a)
    assert acc.garmin_user_id == "9001"
    assert acc.garmin_display_name == NICK
    assert acc.garmin_devices == [DEVICE]
    assert acc.bound_at is not None

    g = c.get("/api/garmin").json()
    assert g["bound"] is True
    assert g["display_name"] == NICK
    assert g["devices"] == [DEVICE]
    assert g["bound_at"] is not None
    assert g["region"] == "cn"
    # bob 的账号不受影响
    assert env.acc(env.b).bound_at is None
    assert token_text(env.ts_b) is None


def test_bind_writes_token_to_pending_dir_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """判定顺序 1：token 先写到 <tokenstore>.pending-<随机串>，在那里读资料。"""
    env = BEnv(tmp_path, monkeypatch)
    bind(env, env.alice())
    login_ts = [ts for m, _, ts in env.garmin.calls if m == "login"]
    ident_ts = [ts for m, _, ts in env.garmin.calls if m == "identity"]
    assert len(login_ts) == 1
    assert login_ts[0].startswith(env.ts_a + ".pending-")
    assert ident_ts and ident_ts[0] == login_ts[0]


def test_bind_passes_account_region_to_garmin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = BEnv(tmp_path, monkeypatch)
    bind(env, env.bob())
    assert {region for _, region, _ in env.garmin.calls} == {"global"}
    assert token_text(env.ts_b) is not None
    assert token_text(env.ts_a) is None


def test_garmin_calls_run_outside_event_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """登录、验证码、测试连接在线程里执行，不阻塞事件循环。"""
    env = BEnv(tmp_path, monkeypatch, garmin=FakeGarmin(mfa=True))
    c = env.alice()
    login_id = garmin_login(c).json()["login_id"]
    assert (
        c.post("/api/garmin/mfa", json={"login_id": login_id, "code": MFA_CODE}).json()["status"]
        == "ok"
    )
    c.post("/api/garmin/test")
    assert env.garmin.in_loop
    assert not any(env.garmin.in_loop)


def test_garmin_login_unconfigured_returns_503(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = BEnv(tmp_path, monkeypatch, with_login=False)
    c = env.alice()
    r = garmin_login(c)
    assert r.status_code == 503 and detail(r) == "garmin_unavailable"
    r = c.post("/api/garmin/mfa", json={"login_id": "x", "code": MFA_CODE})
    assert r.status_code == 503 and detail(r) == "garmin_unavailable"
    env.store.set_garmin_identity(
        env.a, gl().GarminIdentity(user_id="9001", display_name=NICK, devices=[]), "2026-11-20"
    )
    r = c.post("/api/garmin/test")
    assert r.status_code == 503 and detail(r) == "garmin_unavailable"


# ================================================================ 登录失败


def test_wrong_password_401_and_nothing_saved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = BEnv(tmp_path, monkeypatch)
    r = garmin_login(env.alice(), password=WRONG_PW)
    assert r.status_code == 401
    assert detail(r) == "invalid_credentials"
    assert RAW_GARMIN_MSG not in r.text
    assert token_text(env.ts_a) is None
    assert env.acc(env.a).bound_at is None
    assert env.acc(env.a).garmin_user_id is None


def test_garmin_unavailable_503(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Garmin 429 等：LoginError("garmin_unavailable") → 503，不透传原始消息。"""
    env = BEnv(tmp_path, monkeypatch)
    env.garmin.fail = "garmin_unavailable"
    r = garmin_login(env.alice())
    assert r.status_code == 503
    assert detail(r) == "garmin_unavailable"
    assert RAW_GARMIN_MSG not in r.text
    assert env.acc(env.a).bound_at is None


# ================================================================ 验证码流程


def test_mfa_flow_success(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = BEnv(tmp_path, monkeypatch, garmin=FakeGarmin(mfa=True))
    c = env.alice()
    r = garmin_login(c)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "mfa_required"
    login_id = body["login_id"]
    assert isinstance(login_id, str) and len(login_id) >= 32  # 决议 9：token_urlsafe(24)
    assert token_text(env.ts_a) is None  # 还没完成登录
    assert env.acc(env.a).bound_at is None

    r = c.post("/api/garmin/mfa", json={"login_id": login_id, "code": MFA_CODE})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "ok"
    assert r.json()["display_name"] == NICK
    assert r.json()["devices"] == [DEVICE]
    assert env.garmin.resumed_states == env.garmin.states  # 用的是 login 返回的暂存状态
    assert token_text(env.ts_a) is not None
    assert env.pending_dirs() == []
    assert env.acc(env.a).garmin_user_id == "9001"
    assert c.get("/api/garmin").json()["bound"] is True


def test_mfa_login_id_invalid_after_use(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = BEnv(tmp_path, monkeypatch, garmin=FakeGarmin(mfa=True))
    c = env.alice()
    login_id = garmin_login(c).json()["login_id"]
    assert (
        c.post("/api/garmin/mfa", json={"login_id": login_id, "code": MFA_CODE}).status_code == 200
    )
    r = c.post("/api/garmin/mfa", json={"login_id": login_id, "code": MFA_CODE})
    assert r.status_code == 404
    assert detail(r) == "login_expired"
    assert env.garmin.count("resume") == 1


def test_mfa_wrong_code_then_retry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = BEnv(tmp_path, monkeypatch, garmin=FakeGarmin(mfa=True))
    c = env.alice()
    login_id = garmin_login(c).json()["login_id"]
    r = c.post("/api/garmin/mfa", json={"login_id": login_id, "code": "000000"})
    assert r.status_code == 400
    assert detail(r) == "mfa_failed"
    assert RAW_GARMIN_MSG not in r.text
    assert token_text(env.ts_a) is None
    assert env.acc(env.a).bound_at is None
    # login_id 仍然有效
    r = c.post("/api/garmin/mfa", json={"login_id": login_id, "code": MFA_CODE})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "ok"
    assert env.acc(env.a).garmin_user_id == "9001"


def test_mfa_login_id_expires_after_5_minutes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = BEnv(tmp_path, monkeypatch, garmin=FakeGarmin(mfa=True))
    c = env.alice()
    login_id = garmin_login(c).json()["login_id"]
    env.clock.advance(minutes=5, seconds=1)
    r = c.post("/api/garmin/mfa", json={"login_id": login_id, "code": MFA_CODE})
    assert r.status_code == 404
    assert detail(r) == "login_expired"
    assert env.garmin.count("resume") == 0
    assert env.acc(env.a).bound_at is None


def test_mfa_login_id_valid_just_before_5_minutes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = BEnv(tmp_path, monkeypatch, garmin=FakeGarmin(mfa=True))
    c = env.alice()
    login_id = garmin_login(c).json()["login_id"]
    env.clock.advance(minutes=4, seconds=59)
    r = c.post("/api/garmin/mfa", json={"login_id": login_id, "code": MFA_CODE})
    assert r.status_code == 200, r.text


def test_mfa_unknown_login_id_404(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = BEnv(tmp_path, monkeypatch, garmin=FakeGarmin(mfa=True))
    r = env.alice().post("/api/garmin/mfa", json={"login_id": "no-such-id", "code": MFA_CODE})
    assert r.status_code == 404
    assert detail(r) == "login_expired"
    assert env.garmin.count("resume") == 0


def test_mfa_login_id_of_other_user_404(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = BEnv(tmp_path, monkeypatch, garmin=FakeGarmin(mfa=True))
    ca, cb = env.alice(), env.bob()
    login_id = garmin_login(ca).json()["login_id"]
    r = cb.post("/api/garmin/mfa", json={"login_id": login_id, "code": MFA_CODE})
    assert r.status_code == 404
    assert detail(r) == "login_expired"
    assert env.garmin.count("resume") == 0
    assert env.acc(env.a).bound_at is None
    assert env.acc(env.b).bound_at is None
    assert token_text(env.ts_b) is None
    # 发起人仍可使用（假设：别人尝试不会让它作废）
    r = ca.post("/api/garmin/mfa", json={"login_id": login_id, "code": MFA_CODE})
    assert r.status_code == 200, r.text
    assert env.acc(env.a).garmin_user_id == "9001"
    assert env.acc(env.b).bound_at is None


# ================================================================ 已绑定后重新登录


def test_relogin_same_garmin_user_replaces_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = BEnv(tmp_path, monkeypatch)
    c = env.alice()
    bind(env, c)
    first = token_text(env.ts_a)
    env.clock.advance(minutes=11)  # 避开限流
    bind(env, c)
    assert token_text(env.ts_a) != first
    assert env.acc(env.a).garmin_user_id == "9001"
    assert env.pending_dirs() == []


def test_relogin_different_garmin_user_409_keeps_binding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = BEnv(tmp_path, monkeypatch)
    c = env.alice()
    bind(env, c)
    before_token = token_text(env.ts_a)
    before = env.acc(env.a)
    env.garmin.user_id = "7777"
    env.garmin.display_name = "Someone Else"
    r = garmin_login(c)
    assert r.status_code == 409
    assert detail(r) == "different_garmin_user"
    assert token_text(env.ts_a) == before_token
    after = env.acc(env.a)
    assert after.garmin_user_id == "9001"
    assert after.garmin_display_name == NICK
    assert after.bound_at == before.bound_at
    assert env.pending_dirs() == []
    assert c.get("/api/garmin").json()["display_name"] == NICK


def test_relogin_different_user_via_mfa_409(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """/api/garmin/mfa 完成登录后用同样的判定。"""
    env = BEnv(tmp_path, monkeypatch)
    c = env.alice()
    bind(env, c)
    before_token = token_text(env.ts_a)
    env.garmin.mfa = True
    env.garmin.user_id = "7777"
    login_id = garmin_login(c).json()["login_id"]
    r = c.post("/api/garmin/mfa", json={"login_id": login_id, "code": MFA_CODE})
    assert r.status_code == 409
    assert detail(r) == "different_garmin_user"
    assert token_text(env.ts_a) == before_token
    assert env.acc(env.a).garmin_user_id == "9001"
    assert env.pending_dirs() == []


def test_stored_garmin_user_id_takes_precedence_over_raw(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """判定顺序 2：账号已有 garmin_user_id 时只与它比对（raw profile 不参与）。"""
    env = BEnv(tmp_path, monkeypatch)
    env.add_data(env.a, profile_id=5555)
    env.store.set_garmin_identity(
        env.a, gl().GarminIdentity(user_id="9001", display_name=None, devices=[]), "2026-01-01"
    )
    r = garmin_login(env.alice())
    assert r.status_code == 200, r.text
    assert env.acc(env.a).garmin_user_id == "9001"


# ======================================================== 老账号（有数据、无 garmin_user_id）


def _old_account(env: BEnv, profile_id: Any) -> None:
    env.add_data(env.a, profile_id=profile_id)
    env.garmin.write_token(env.ts_a)  # 终端时代保存的 token
    env.garmin.n = 100


def test_old_account_same_identity_binds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = BEnv(tmp_path, monkeypatch)
    _old_account(env, 9001)
    old = token_text(env.ts_a)
    r = garmin_login(env.alice())
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "ok"
    acc = env.acc(env.a)
    assert acc.garmin_user_id == "9001"
    assert acc.bound_at is not None
    assert token_text(env.ts_a) != old  # token 已更新
    assert env.pending_dirs() == []


def test_old_account_different_identity_409(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = BEnv(tmp_path, monkeypatch)
    _old_account(env, 5555)
    old = token_text(env.ts_a)
    r = garmin_login(env.alice())
    assert r.status_code == 409
    assert detail(r) == "different_garmin_user"
    assert token_text(env.ts_a) == old
    assert env.acc(env.a).garmin_user_id is None
    assert env.pending_dirs() == []


@pytest.mark.parametrize(
    "profile_id",
    ["absent", None, 0, "abc"],
    ids=["no-profile", "profile-without-id", "id-zero", "id-text"],
)
def test_old_account_unverifiable_identity_409(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, profile_id: Any
) -> None:
    env = BEnv(tmp_path, monkeypatch)
    _old_account(env, profile_id)
    old = token_text(env.ts_a)
    r = garmin_login(env.alice())
    assert r.status_code == 409
    assert detail(r) == "identity_unverifiable"
    assert token_text(env.ts_a) == old
    acc = env.acc(env.a)
    assert acc.garmin_user_id is None
    assert acc.garmin_display_name is None
    assert env.pending_dirs() == []


def test_old_account_unverifiable_via_mfa(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = BEnv(tmp_path, monkeypatch, garmin=FakeGarmin(mfa=True))
    _old_account(env, "absent")
    old = token_text(env.ts_a)
    c = env.alice()
    login_id = garmin_login(c).json()["login_id"]
    r = c.post("/api/garmin/mfa", json={"login_id": login_id, "code": MFA_CODE})
    assert r.status_code == 409
    assert detail(r) == "identity_unverifiable"
    assert token_text(env.ts_a) == old
    assert env.acc(env.a).garmin_user_id is None


# ================================================================ 区域


def test_region_change_locked_when_has_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = BEnv(tmp_path, monkeypatch)
    env.add_data(env.a, profile_id=9001)
    r = garmin_login(env.alice(), region="global")
    assert r.status_code == 422
    assert detail(r) == "region_locked"
    assert env.garmin.calls == []  # 在调用 Garmin 之前判断
    assert env.acc(env.a).region == "cn"
    assert env.acc(env.a).garmin_user_id is None


def test_same_region_with_data_is_allowed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = BEnv(tmp_path, monkeypatch)
    env.add_data(env.a, profile_id=9001)
    r = garmin_login(env.alice(), region="cn")
    assert r.status_code == 200, r.text
    assert env.acc(env.a).region == "cn"


def test_region_change_without_data_applied_after_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = BEnv(tmp_path, monkeypatch)
    c = env.alice()
    r = garmin_login(c, region="global")
    assert r.status_code == 200, r.text
    assert [region for m, region, _ in env.garmin.calls if m == "login"] == ["global"]
    assert env.acc(env.a).region == "global"
    assert c.get("/api/garmin").json()["region"] == "global"


def test_region_not_changed_when_login_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = BEnv(tmp_path, monkeypatch)
    r = garmin_login(env.alice(), region="global", password=WRONG_PW)
    assert r.status_code == 401
    assert env.acc(env.a).region == "cn"


def test_region_not_changed_when_mfa_pending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = BEnv(tmp_path, monkeypatch, garmin=FakeGarmin(mfa=True))
    c = env.alice()
    login_id = garmin_login(c, region="global").json()["login_id"]
    assert env.acc(env.a).region == "cn"
    r = c.post("/api/garmin/mfa", json={"login_id": login_id, "code": MFA_CODE})
    assert r.status_code == 200, r.text
    assert env.acc(env.a).region == "global"
    assert {region for m, region, _ in env.garmin.calls if m == "resume"} == {"global"}


# ================================================================ 限流


def test_rate_limit_fourth_login_429_without_calling_garmin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = BEnv(tmp_path, monkeypatch)
    c = env.alice()
    for _ in range(3):
        assert garmin_login(c, password=WRONG_PW).status_code == 401
    r = garmin_login(c)  # 密码正确也不行
    assert r.status_code == 429
    assert detail(r) == "rate_limited"
    assert env.garmin.count("login") == 3
    assert env.acc(env.a).bound_at is None
    # 别的网页用户不受影响
    env.garmin.user_id = "8888"
    assert garmin_login(env.bob()).status_code == 200
    env.garmin.user_id = "9001"
    # 10 分钟后恢复
    env.clock.advance(minutes=10, seconds=1)
    assert garmin_login(c).status_code == 200


def test_rate_limit_counts_successful_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """每次调用都计 1 次（无论成败）。"""
    env = BEnv(tmp_path, monkeypatch)
    c = env.alice()
    for _ in range(3):
        assert garmin_login(c).status_code == 200
    r = garmin_login(c)
    assert r.status_code == 429
    assert detail(r) == "rate_limited"
    assert env.garmin.count("login") == 3


def test_rate_limit_counts_mfa_calls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = BEnv(tmp_path, monkeypatch, garmin=FakeGarmin(mfa=True))
    c = env.alice()
    login_id = garmin_login(c).json()["login_id"]  # 1
    for _ in range(2):  # 2、3
        r = c.post("/api/garmin/mfa", json={"login_id": login_id, "code": "000000"})
        assert r.status_code == 400
    r = c.post("/api/garmin/mfa", json={"login_id": login_id, "code": MFA_CODE})  # 4
    assert r.status_code == 429
    assert detail(r) == "rate_limited"
    assert env.garmin.count("resume") == 2
    assert env.acc(env.a).bound_at is None


def test_rate_limit_window_is_10_minutes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = BEnv(tmp_path, monkeypatch)
    c = env.alice()
    for _ in range(3):
        garmin_login(c, password=WRONG_PW)
    env.clock.advance(minutes=9)
    assert garmin_login(c).status_code == 429
    assert env.garmin.count("login") == 3


# ================================================================ 未绑定


def test_unbound_test_backfill_sync_409_not_bound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = BEnv(tmp_path, monkeypatch)
    c = env.alice()
    for path, body in (
        ("/api/garmin/test", None),
        ("/api/garmin/backfill", {"days": 30}),
        ("/api/sync", None),
    ):
        r = c.post(path, json=body)
        assert r.status_code == 409, (path, r.text)
        assert detail(r) == "not_bound", path
    assert env.garmin.calls == []
    assert env.factory.accounts == []
    assert env.mgr.backfill_status(env.a)["running"] is False


def test_sync_allowed_after_binding(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = BEnv(tmp_path, monkeypatch)
    c = env.alice()
    bind(env, c)
    assert c.post("/api/sync").status_code == 202
    assert env.factory.accounts == [NAME_A]


# ================================================================ 测试连接


def test_test_connection_ok(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = BEnv(tmp_path, monkeypatch)
    c = env.alice()
    bind(env, c)
    env.garmin.calls.clear()
    r = c.post("/api/garmin/test")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True
    assert body["display_name"] == NICK
    assert body["devices"] == [DEVICE]
    # 用已保存的（正式位置的）token
    assert env.garmin.calls == [("identity", "cn", env.ts_a)]


def test_test_connection_auth_expired(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = BEnv(tmp_path, monkeypatch)
    c = env.alice()
    bind(env, c)
    env.garmin.expired = True
    r = c.post("/api/garmin/test")
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is False
    assert r.json()["reason"] == "auth_expired"
    # 决议 3：写一条 sync_log（error = auth_expired），GET /api/garmin 反映出来
    logs = Store(env.db_path).query(env.a, "sync_log")
    assert [x["error"] for x in logs] == ["auth_expired"]
    assert Store(env.db_path).query(env.b, "sync_log") == []
    assert c.get("/api/garmin").json()["auth_expired"] is True


def test_test_connection_ok_writes_no_sync_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = BEnv(tmp_path, monkeypatch)
    c = env.alice()
    bind(env, c)
    assert c.post("/api/garmin/test").json()["ok"] is True
    assert Store(env.db_path).query(env.a, "sync_log") == []


# ================================================================ 补拉


def test_backfill_status_empty_initially(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = BEnv(tmp_path, monkeypatch)
    r = env.alice().get("/api/garmin/backfill")
    assert r.status_code == 200, r.text
    body = r.json()
    assert BACKFILL_KEYS <= set(body)
    assert body["running"] is False
    for k in BACKFILL_KEYS - {"running"}:
        assert body[k] is None, k


def test_backfill_runs_and_reports_progress(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = BEnv(tmp_path, monkeypatch)
    c = env.alice()
    bind(env, c)
    snaps: list[dict[str, Any]] = []

    def hook(name: str, args: tuple[Any, ...]) -> None:
        if name == "fetch_daily":
            snaps.append(dict(env.mgr.backfill_status(env.a)))

    env.factory.fake_kwargs["fail"] = hook
    r = c.post("/api/garmin/backfill", json={"days": 30})
    assert r.status_code == 202, r.text
    assert env.factory.accounts == [NAME_A]

    # 运行中能看到进度
    assert snaps
    assert all(s["running"] is True for s in snaps)
    assert all(s["total_days"] in (None, 30) for s in snaps)
    assert any(s["total_days"] == 30 for s in snaps)
    done = [s["done_days"] for s in snaps]
    assert done == sorted(done)
    assert any(0 < d < 30 for d in done)
    assert all(s["finished_at"] is None for s in snaps)

    body = c.get("/api/garmin/backfill").json()
    assert body["running"] is False
    assert body["done_days"] == 30
    assert body["total_days"] == 30
    assert body["started_at"] is not None
    assert body["finished_at"] is not None
    assert body["error"] is None
    # 补拉了 30 天（按账号时区的今天往前）
    days = {d for _, d in env.factory.sources[NAME_A][0].daily_requests()}
    assert len(days) == 30
    assert max(days) == date(2026, 11, 20)


def test_backfill_running_visible_via_api(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ex = Deferred()
    env = BEnv(tmp_path, monkeypatch, executor=ex)
    c = env.alice()
    bind(env, c)
    assert c.post("/api/garmin/backfill", json={"days": 90}).status_code == 202
    body = c.get("/api/garmin/backfill").json()
    # 决议 10：202 之后立即可查（任务还没开始执行）
    assert body["running"] is True
    assert body["total_days"] == 90
    assert body["done_days"] == 0
    assert body["started_at"] is not None
    assert body["finished_at"] is None
    assert body["error"] is None
    ex.run_all()
    body = c.get("/api/garmin/backfill").json()
    assert body["running"] is False
    assert body["done_days"] == body["total_days"] == 90
    assert body["finished_at"] is not None


@pytest.mark.parametrize("days", [0, 1, 7, 31, 60, 366, -30, 3650])
def test_backfill_invalid_days_422(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, days: int
) -> None:
    env = BEnv(tmp_path, monkeypatch)
    c = env.alice()
    bind(env, c)
    r = c.post("/api/garmin/backfill", json={"days": days})
    assert r.status_code == 422
    assert detail(r) == "invalid_days"
    assert env.factory.accounts == []


@pytest.mark.parametrize("days", [30, 90, 365])
def test_backfill_valid_days(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, days: int) -> None:
    ex = Deferred()  # 不真的跑完 365 天
    env = BEnv(tmp_path, monkeypatch, executor=ex)
    c = env.alice()
    bind(env, c)
    assert c.post("/api/garmin/backfill", json={"days": days}).status_code == 202


def test_backfill_and_sync_mutually_exclusive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ex = Deferred()
    env = BEnv(tmp_path, monkeypatch, executor=ex)
    c = env.alice()
    bind(env, c)
    assert c.post("/api/garmin/backfill", json={"days": 30}).status_code == 202
    # 补拉进行中：手动同步、再次补拉都 409
    r = c.post("/api/sync")
    assert r.status_code == 409
    r = c.post("/api/garmin/backfill", json={"days": 30})
    assert r.status_code == 409
    assert detail(r) == "sync_running"
    assert env.mgr.try_lock(env.a) is False
    # 定时任务跳过该账号
    env.mgr.run_scheduled()
    assert NAME_A not in env.factory.accounts
    ex.run_all()
    assert env.mgr.try_lock(env.a) is True  # 补拉完成后释放锁
    env.mgr.unlock(env.a)


def test_backfill_blocked_by_running_sync(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ex = Deferred()
    env = BEnv(tmp_path, monkeypatch, executor=ex)
    c = env.alice()
    bind(env, c)
    assert c.post("/api/sync").status_code == 202
    r = c.post("/api/garmin/backfill", json={"days": 30})
    assert r.status_code == 409
    assert detail(r) == "sync_running"
    assert c.get("/api/garmin/backfill").json()["running"] is False


def test_manager_backfill_interface(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = BEnv(tmp_path, monkeypatch)
    assert env.mgr.try_lock(env.a)
    assert env.mgr.start_backfill(env.a, 30) == "running"
    assert env.factory.accounts == []
    env.mgr.unlock(env.a)
    assert env.mgr.start_backfill(env.a, 30) == "started"
    st = env.mgr.backfill_status(env.a)
    assert st["running"] is False
    assert st["done_days"] == st["total_days"] == 30
    assert st["finished_at"] is not None
    # 别的账号状态独立
    other = env.mgr.backfill_status(env.b)
    assert other["running"] is False and other["total_days"] is None


def test_backfill_status_empty_after_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = BEnv(tmp_path, monkeypatch)
    env.mgr.start_backfill(env.a, 30)
    fresh = jobs().SyncManager(
        env.db_path, env.factory, times=TIMES, tz=SH, now=env.clock, executor=run_now
    )
    st = fresh.backfill_status(env.a)
    assert st["running"] is False
    for k in BACKFILL_KEYS - {"running"}:
        assert st[k] is None, k


def test_backfill_account_progress_callback(tmp_path: Path) -> None:
    store = Store(tmp_path / "g.db")
    aid = store.add_account("x", "cn", SH)
    calls: list[tuple[int, int]] = []
    sync_mod.backfill_account(
        store,
        aid,
        FakeSource(),
        date(2026, 11, 20),
        5,
        sleep=FakeSleep(),
        progress=lambda done, total: calls.append((done, total)),
    )
    assert all(total == 5 for _, total in calls)
    assert [c for c in calls if c[0] > 0] == [(i, 5) for i in range(1, 6)]


# ================================================================ 隔离


def test_isolation_login_body_cannot_target_other_account(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """每个网页用户只能绑定自己的账号；请求体里的多余字段不能指定别人的账号。"""
    env = BEnv(tmp_path, monkeypatch)
    c = env.alice()  # 管理员也不行
    r = c.post(
        "/api/garmin/login",
        json={
            "username": GARMIN_USER,
            "password": GARMIN_PW,
            "account_id": env.b,
            "account": NAME_B,
            "user_id": env.bob_id,
        },
    )
    assert r.status_code == 200, r.text
    assert env.acc(env.a).garmin_user_id == "9001"
    assert env.acc(env.b).bound_at is None
    assert token_text(env.ts_b) is None
    assert all(not ts.startswith(env.ts_b) for _, _, ts in env.garmin.calls)


def test_isolation_get_garmin_shows_own_binding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = BEnv(tmp_path, monkeypatch)
    bind(env, env.alice())
    body = env.bob().get("/api/garmin").json()
    assert body["bound"] is False
    assert body["display_name"] is None
    assert body["region"] == "global"
    assert body["timezone"] == LDN


def test_isolation_test_and_backfill_and_sync_only_own(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ex = Deferred()
    env = BEnv(tmp_path, monkeypatch, executor=ex)
    ca, cb = env.alice(), env.bob()
    bind(env, ca)
    # bob 未绑定：不能借用 alice 的绑定
    assert cb.post("/api/garmin/test").status_code == 409
    assert cb.post("/api/garmin/backfill", json={"days": 30}).status_code == 409
    assert cb.post("/api/sync").status_code == 409
    # alice 补拉进行中，bob 看不到 alice 的进度
    assert ca.post("/api/garmin/backfill", json={"days": 30}).status_code == 202
    assert cb.get("/api/garmin/backfill").json()["running"] is False
    assert cb.get("/api/garmin/backfill").json()["total_days"] is None
    # bob 绑定后可以独立补拉（锁按账号）
    env.garmin.user_id = "8888"
    bind(env, cb)
    assert cb.post("/api/garmin/backfill", json={"days": 90}).status_code == 202
    ex.run_all()
    assert sorted(env.factory.accounts) == sorted([NAME_A, NAME_B])
    assert ca.get("/api/garmin/backfill").json()["total_days"] == 30
    assert cb.get("/api/garmin/backfill").json()["total_days"] == 90


def test_isolation_relogin_by_b_does_not_touch_a(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = BEnv(tmp_path, monkeypatch)
    bind(env, env.alice())
    a_token = token_text(env.ts_a)
    env.garmin.user_id = "8888"
    env.garmin.display_name = "Bob Garmin"
    bind(env, env.bob())
    assert token_text(env.ts_a) == a_token
    assert env.acc(env.a).garmin_user_id == "9001"
    assert env.acc(env.b).garmin_user_id == "8888"


# ================================================================ 家庭成员


def _carol(**kw: Any) -> dict[str, Any]:
    body = {"display_name": "Carol", "username": "carol", "password": CAROL_PW}
    body.update(kw)
    return body


def test_family_members_list_admin_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = BEnv(tmp_path, monkeypatch)
    r = env.alice().get("/api/family/members")
    assert r.status_code == 200, r.text
    members = r.json()
    assert isinstance(members, list)
    by_name = {m["username"]: m for m in members}
    assert set(by_name) == {"alice", "bob"}
    for m in members:
        assert {"display_name", "username", "is_admin", "bound", "region"} <= set(m)
    assert by_name["alice"]["is_admin"] is True
    assert by_name["bob"]["is_admin"] is False
    assert by_name["bob"]["display_name"] == "Bob"
    assert by_name["bob"]["region"] == "global"
    assert by_name["bob"]["bound"] is False
    r = env.bob().get("/api/family/members")
    assert r.status_code == 403


def test_family_members_list_shows_bound(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = BEnv(tmp_path, monkeypatch)
    bind(env, env.bob())
    members = {m["username"]: m for m in env.alice().get("/api/family/members").json()}
    assert members["bob"]["bound"] is True
    assert members["alice"]["bound"] is False


def test_add_member_non_admin_403(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = BEnv(tmp_path, monkeypatch)
    n_accounts = len(env.store.list_accounts())
    r = env.bob().post("/api/family/members", json=_carol())
    assert r.status_code == 403
    assert len(Store(env.db_path).list_accounts()) == n_accounts
    assert {u["username"] for u in env.users.list_users()} == {"alice", "bob"}


def test_add_member_then_login_unbound(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = BEnv(tmp_path, monkeypatch)
    n_accounts = len(env.store.list_accounts())
    r = env.alice().post("/api/family/members", json=_carol())
    assert r.status_code == 201, r.text
    assert CAROL_PW not in r.text
    # 决议 4
    assert r.json() == {
        "username": "carol",
        "display_name": "Carol",
        "is_admin": False,
        "bound": False,
        "region": "cn",
    }
    assert len(Store(env.db_path).list_accounts()) == n_accounts + 1

    c = env.login("carol", CAROL_PW)
    g = c.get("/api/garmin").json()
    assert g["bound"] is False
    assert g["region"] == "cn"
    assert g["timezone"] == SH
    assert g["display_name"] is None
    assert g["has_data"] is False
    # 新成员没有数据、没有管理员权限
    assert c.get("/api/family/members").status_code == 403
    members = {m["username"]: m for m in env.alice().get("/api/family/members").json()}
    assert members["carol"]["display_name"] == "Carol"
    assert members["carol"]["bound"] is False
    assert members["carol"]["is_admin"] is False
    assert members["carol"]["region"] == "cn"


def test_new_member_can_bind_own_garmin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = BEnv(tmp_path, monkeypatch)
    assert env.alice().post("/api/family/members", json=_carol()).status_code == 201
    c = env.login("carol", CAROL_PW)
    env.garmin.user_id = "3333"
    r = garmin_login(c)
    assert r.status_code == 200, r.text
    carol_acc = next(a for a in Store(env.db_path).list_accounts() if a.id not in (env.a, env.b))
    assert carol_acc.garmin_user_id == "3333"
    ts = carol_acc.tokenstore or garmin_mod.default_tokenstore(carol_acc.name)
    assert Path(ts).parent == env.tokens  # $GARMIN_TOKEN_DIR/<名称>
    assert token_text(ts) is not None
    assert env.acc(env.a).bound_at is None and env.acc(env.b).bound_at is None


def test_add_member_duplicate_username_409(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = BEnv(tmp_path, monkeypatch)
    c = env.alice()
    assert c.post("/api/family/members", json=_carol()).status_code == 201
    n_accounts = len(Store(env.db_path).list_accounts())
    for name in ("carol", "bob", "alice"):
        r = c.post("/api/family/members", json=_carol(username=name, display_name="X"))
        assert r.status_code == 409, name
        assert detail(r) == "username_taken"
    assert len(Store(env.db_path).list_accounts()) == n_accounts  # 没有留下孤立的账号
    env.login("bob", PW_BOB)  # 原用户密码不变


@pytest.mark.parametrize(
    "username",
    ["ab", "a" * 33, "Carol", "car-ol", "carol!", "car ol", "卡罗尔", "", "carol\n"],
)
def test_add_member_invalid_username_422(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, username: str
) -> None:
    env = BEnv(tmp_path, monkeypatch)
    n_accounts = len(env.store.list_accounts())
    r = env.alice().post("/api/family/members", json=_carol(username=username))
    assert r.status_code == 422
    assert detail(r) == "invalid_username"
    assert len(Store(env.db_path).list_accounts()) == n_accounts


@pytest.mark.parametrize("username", ["abc", "a" * 32, "carol_2", "123"])
def test_add_member_valid_usernames(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, username: str
) -> None:
    env = BEnv(tmp_path, monkeypatch)
    r = env.alice().post("/api/family/members", json=_carol(username=username))
    assert r.status_code == 201, r.text
    env.login(username, CAROL_PW)


@pytest.mark.parametrize("password", ["", "1234567", "short-7"])
def test_add_member_password_too_short_422(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, password: str
) -> None:
    env = BEnv(tmp_path, monkeypatch)
    r = env.alice().post("/api/family/members", json=_carol(password=password))
    assert r.status_code == 422
    assert detail(r) == "password_too_short"
    assert {u["username"] for u in env.users.list_users()} == {"alice", "bob"}


def test_add_member_password_exactly_8_ok(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = BEnv(tmp_path, monkeypatch)
    r = env.alice().post("/api/family/members", json=_carol(password=EIGHT_PW))
    assert r.status_code == 201, r.text
    env.login("carol", EIGHT_PW)


@pytest.mark.parametrize("display_name", ["", "   ", "x" * 21, " " + "y" * 21 + " "])
def test_add_member_invalid_display_name_422(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, display_name: str
) -> None:
    env = BEnv(tmp_path, monkeypatch)
    r = env.alice().post("/api/family/members", json=_carol(display_name=display_name))
    assert r.status_code == 422
    assert detail(r) == "invalid_display_name"
    assert {u["username"] for u in env.users.list_users()} == {"alice", "bob"}


@pytest.mark.parametrize("display_name", ["C", "x" * 20, "  " + "z" * 20 + "  ", "妈妈"])
def test_add_member_valid_display_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, display_name: str
) -> None:
    env = BEnv(tmp_path, monkeypatch)
    c = env.alice()
    r = c.post("/api/family/members", json=_carol(display_name=display_name))
    assert r.status_code == 201, r.text
    # 决议 12：保存去掉首尾空格后的值
    assert r.json()["display_name"] == display_name.strip()
    members = {m["username"]: m for m in c.get("/api/family/members").json()}
    assert members["carol"]["display_name"] == display_name.strip()


def test_userstore_add_member_creates_unbound_account(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = BEnv(tmp_path, monkeypatch)
    uid = env.users.add_member("carol", CAROL_PW, "Carol")
    assert isinstance(uid, int)
    name = f"u{uid}"
    acc = Store(env.db_path).get_account(name)
    assert acc is not None
    assert acc.region == "cn"
    assert acc.timezone == SH
    assert acc.tokenstore == garmin_mod.default_tokenstore(name)
    assert acc.tokenstore == str(env.tokens / name)
    assert acc.bound_at is None
    assert acc.garmin_user_id is None
    user = env.users.get(uid)
    assert user.account_id == acc.id
    assert user.is_admin is False
    assert user.settings["display_name"] == "Carol"
    assert env.users.verify("carol", CAROL_PW) is not None


# ================================================================ 修改密码


def change_pw(c: TestClient, current: str, new: str) -> Any:
    return c.post("/api/me/password", json={"current_password": current, "new_password": new})


def test_change_password_success(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = BEnv(tmp_path, monkeypatch)
    c1, c2 = env.alice(), env.alice()
    r = change_pw(c1, PW_ALICE, NEW_PW)
    assert r.status_code == 204, r.text
    assert c1.get("/api/me").status_code == 200  # 当前会话保留
    assert c2.get("/api/me").status_code == 401  # 其他会话失效
    env.login("alice", NEW_PW)
    r = TestClient(env.app).post("/api/login", json={"username": "alice", "password": PW_ALICE})
    assert r.status_code == 401
    # bob 的会话不受影响
    cb = env.bob()
    assert change_pw(env.login("alice", NEW_PW), NEW_PW, NEW_PW + "-2").status_code == 204
    assert cb.get("/api/me").status_code == 200


def test_change_password_wrong_current_401(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = BEnv(tmp_path, monkeypatch)
    c1, c2 = env.alice(), env.alice()
    r = change_pw(c1, "not-the-password", NEW_PW)
    assert r.status_code == 401
    assert detail(r) == "invalid_credentials"
    assert c1.get("/api/me").status_code == 200  # 不登出
    assert c2.get("/api/me").status_code == 200
    env.login("alice", PW_ALICE)


def test_change_password_wrong_current_counts_toward_limiter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = BEnv(tmp_path, monkeypatch)
    c = env.alice()
    for _ in range(5):  # LoginLimiter：5 次失败锁定
        assert change_pw(c, "not-the-password", NEW_PW).status_code == 401
    r = change_pw(c, PW_ALICE, NEW_PW)  # 当前密码正确也不行
    assert r.status_code == 429
    assert detail(r) == "rate_limited"
    assert env.users.verify("alice", PW_ALICE) is not None  # 密码没有被修改
    # 与登录共用：用户名 alice 被锁定
    r = TestClient(env.app).post("/api/login", json={"username": "alice", "password": PW_ALICE})
    assert r.status_code == 401
    # bob 不受影响
    env.bob()


def test_change_password_login_failures_count_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """登录失败与改密码失败共用 LoginLimiter（按用户名）。"""
    env = BEnv(tmp_path, monkeypatch)
    c = env.alice()
    anon = TestClient(env.app)
    for _ in range(5):
        anon.post("/api/login", json={"username": "alice", "password": "wrong-wrong"})
    r = change_pw(c, PW_ALICE, NEW_PW)
    assert r.status_code == 429
    assert detail(r) == "rate_limited"


@pytest.mark.parametrize("new", ["", "1234567"])
def test_change_password_too_short_422(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, new: str
) -> None:
    env = BEnv(tmp_path, monkeypatch)
    c1, c2 = env.alice(), env.alice()
    r = change_pw(c1, PW_ALICE, new)
    assert r.status_code == 422
    assert detail(r) == "password_too_short"
    assert c2.get("/api/me").status_code == 200
    env.login("alice", PW_ALICE)


def test_userstore_change_password_keeps_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = BEnv(tmp_path, monkeypatch)
    t1 = env.users.create_session(env.alice_id, NOON_SH)
    t2 = env.users.create_session(env.alice_id, NOON_SH)
    tb = env.users.create_session(env.bob_id, NOON_SH)
    env.users.change_password(env.alice_id, NEW_PW, keep_token=t1)
    assert env.users.session_user(t1, NOON_SH) is not None
    assert env.users.session_user(t2, NOON_SH) is None
    assert env.users.session_user(tb, NOON_SH) is not None
    assert env.users.verify("alice", NEW_PW) is not None
    assert env.users.verify("alice", PW_ALICE) is None


# ================================================================ 凭据与内部名不泄露


def _all_files_bytes(root: Path) -> list[tuple[Path, bytes]]:
    return [(p, p.read_bytes()) for p in root.rglob("*") if p.is_file()]


def test_passwords_not_in_db_logs_or_responses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    env = BEnv(tmp_path, monkeypatch, garmin=FakeGarmin(mfa=True))
    c = env.alice()
    texts: list[str] = []

    r = garmin_login(c, password="wrong-" + GARMIN_PW)
    texts.append(r.text)
    env.clock.advance(minutes=11)  # 避开 Garmin 登录限流
    r = garmin_login(c)
    texts.append(r.text)
    login_id = r.json()["login_id"]
    r = c.post("/api/garmin/mfa", json={"login_id": login_id, "code": "000000"})
    texts.append(r.text)
    r = c.post("/api/garmin/mfa", json={"login_id": login_id, "code": MFA_CODE})
    assert r.status_code == 200, r.text
    texts.append(r.text)
    texts.append(c.get("/api/garmin").text)
    texts.append(c.post("/api/garmin/test").text)
    r = c.post("/api/family/members", json=_carol())
    texts.append(r.text)
    texts.append(c.get("/api/family/members").text)
    r = change_pw(c, PW_ALICE, NEW_PW)
    texts.append(r.text)
    texts.append(c.get("/api/me").text)

    secrets = [GARMIN_PW, CAROL_PW, NEW_PW]
    for t in texts:
        for s in secrets:
            assert s not in t
        assert RAW_GARMIN_MSG not in t
    log_text = caplog.text + " ".join(str(rec.args) for rec in caplog.records)
    for s in secrets:
        assert s not in log_text
    # 数据库（含 WAL）、token 目录等 tmp_path 下的所有文件
    files = _all_files_bytes(tmp_path)
    assert any(p.name.startswith("garmin.db") for p, _ in files)
    for p, data in files:
        for s in secrets:
            assert s.encode() not in data, p


def test_raw_garmin_message_not_in_any_error_response(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = BEnv(tmp_path, monkeypatch)
    c = env.alice()
    for code, status in (
        ("invalid_credentials", 401),
        ("garmin_unavailable", 503),
    ):
        env.garmin.fail = code
        r = garmin_login(c)
        assert r.status_code == status
        assert r.json() == {"detail": code}
        assert RAW_GARMIN_MSG not in r.text


def _collect_texts(env: BEnv, c: TestClient) -> list[str]:
    paths = [
        "/api/me",
        "/api/garmin",
        "/api/garmin/backfill",
        "/api/sync",
        "/api/today",
        "/api/trends",
        "/api/activities",
        "/api/food",
        "/api/family/status",
        "/api/family/members",
    ]
    return [f"{p}: {c.get(p).text}" for p in paths]


def test_internal_account_name_never_in_web_responses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = BEnv(tmp_path, monkeypatch)
    ca, cb = env.alice(), env.bob()
    texts = [garmin_login(ca).text, ca.post("/api/garmin/test").text]
    env.garmin.user_id = "8888"
    env.garmin.display_name = None  # 没有 Garmin 昵称：也不能退回到内部名
    texts.append(garmin_login(cb).text)
    texts.append(ca.post("/api/sync").text)
    texts.append(ca.post("/api/garmin/backfill", json={"days": 30}).text)
    env.add_data(env.b)
    env.store.log_sync(env.b, "2026-11-20T01:00:00Z", "2026-11-20T01:00:05Z", 0, 0, "auth_expired")
    texts += _collect_texts(env, ca) + _collect_texts(env, cb)
    texts.append(ca.post("/api/family/members", json=_carol()).text)
    texts += _collect_texts(env, env.login("carol", CAROL_PW))
    carol_acc = next(a for a in Store(env.db_path).list_accounts() if a.id not in (env.a, env.b))
    texts += _collect_texts(env, ca)
    for t in texts:
        assert NAME_A not in t, t[:200]
        assert NAME_B not in t, t[:200]
        assert f'"{carol_acc.name}"' not in t, t[:200]
    assert env.bob().get("/api/garmin").json()["display_name"] is None


def test_family_status_and_members_show_garmin_nickname_not_internal_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = BEnv(tmp_path, monkeypatch)
    bind(env, env.bob())
    c = env.alice()
    for path in ("/api/family/status", "/api/family/members"):
        text = c.get(path).text
        assert NAME_B not in text
        assert NAME_A not in text
    # 决议 7：/api/family/status 每项新增 garmin_display_name 和 bound
    status = c.get("/api/family/status").json()
    by_name = {m["display_name"]: m for m in status}
    assert by_name["Bob"]["garmin_display_name"] == NICK
    assert by_name["Bob"]["bound"] is True
    assert by_name["Alice"]["garmin_display_name"] is None
    assert by_name["Alice"]["bound"] is False


# ================================================================ 终端


def run_cli(*args: str, input: str | None = None) -> Any:
    return CliRunner().invoke(cli.app, list(args), input=input)


@pytest.fixture
def cli_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "garmin.db"
    monkeypatch.setattr(cli.config, "db_path", lambda: path)
    monkeypatch.delenv("GARMIN_RUN_AS", raising=False)
    monkeypatch.setenv("GARMIN_TOKEN_DIR", str(tmp_path / "tokens"))
    store = Store(path)
    store.add_account("me", "cn", SH, str(tmp_path / "tokens" / "me"))
    store.db.close()
    return path


def _patch_cli_garmin(
    monkeypatch: pytest.MonkeyPatch, fake: FakeGarmin, *, fail: bool = False
) -> list[tuple[str, str]]:
    calls: list[tuple[str, str]] = []

    def fake_interactive(region: str, tokenstore: str) -> None:
        calls.append((region, tokenstore))
        if fail:
            raise AuthExpired("login failed")
        fake.write_token(tokenstore)

    monkeypatch.setattr(garmin_mod, "interactive_login", fake_interactive)
    monkeypatch.setattr(cli, "make_garmin_login", lambda: fake)
    return calls


def test_cli_login_writes_garmin_identity(
    cli_db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeGarmin()
    calls = _patch_cli_garmin(monkeypatch, fake)
    r = run_cli("login", "me")
    assert r.exit_code == 0, r.output
    ts = str(tmp_path / "tokens" / "me")
    assert calls == [("cn", ts)]
    assert ("identity", "cn", ts) in fake.calls
    acc = Store(cli_db).get_account("me")
    assert acc.garmin_user_id == "9001"
    assert acc.garmin_display_name == NICK
    assert acc.garmin_devices == [DEVICE]
    assert acc.bound_at is not None


def test_cli_login_overwrites_identity_without_comparison(
    cli_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """终端是管理员操作，不做身份比对。"""
    store = Store(cli_db)
    aid = store.get_account("me").id
    store.set_garmin_identity(
        aid, gl().GarminIdentity(user_id="1111", display_name="Old", devices=[]), "2025-01-01"
    )
    store.save_raw(aid, "profile", "latest", {"id": 2222})
    store.db.close()
    _patch_cli_garmin(monkeypatch, FakeGarmin(user_id="9001"))
    r = run_cli("login", "me")
    assert r.exit_code == 0, r.output
    assert Store(cli_db).get_account("me").garmin_user_id == "9001"


def test_cli_login_failure_keeps_unbound(cli_db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeGarmin()
    _patch_cli_garmin(monkeypatch, fake, fail=True)
    r = run_cli("login", "me")
    assert r.exit_code != 0
    acc = Store(cli_db).get_account("me")
    assert acc.garmin_user_id is None
    assert acc.bound_at is None
    assert fake.count("identity") == 0


def test_cli_account_add_is_unbound(cli_db: Path) -> None:
    r = run_cli("account", "add", "fam", "--region", "global", "--tz", LDN)
    assert r.exit_code == 0, r.output
    acc = Store(cli_db).get_account("fam")
    assert acc.bound_at is None
    assert acc.garmin_user_id is None


def test_cli_status_shows_internal_name_and_nickname(
    cli_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_cli_garmin(monkeypatch, FakeGarmin())
    assert run_cli("login", "me").exit_code == 0
    r = run_cli("status")
    assert r.exit_code == 0, r.output
    assert "me" in r.output
    assert NICK in r.output


def test_cli_make_garmin_login_returns_real_client() -> None:
    client = cli.make_garmin_login()
    assert isinstance(client, gl().GarminConnectLogin)
    for name in ("login", "resume", "identity"):
        assert callable(getattr(client, name))


# ================================================================ 规格缺口决议（2026-11-22）


def test_run_scheduled_skips_unbound_accounts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """决议 1：定时同步跳过未绑定账号（不同步、不写 sync_log）。"""
    env = BEnv(tmp_path, monkeypatch)
    bind(env, env.alice())
    results = env.mgr.run_scheduled()
    assert env.factory.accounts == [NAME_A]
    assert len(Store(env.db_path).query(env.a, "sync_log")) == 1
    assert Store(env.db_path).query(env.b, "sync_log") == []
    r = results.get(NAME_B)
    assert r is None or (r.days_ok == 0 and r.days_failed == 0)
    assert env.mgr.status(env.b)["last"] is None


def test_garmin_user_in_use_by_other_account_409(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """决议 2：Garmin 用户已绑定到别的账号 → 409 garmin_user_in_use，临时 token 丢弃。"""
    env = BEnv(tmp_path, monkeypatch)
    bind(env, env.alice())  # 9001 → alice
    a_token = token_text(env.ts_a)
    env.garmin.write_token(env.ts_b)  # bob 原有的 token
    b_token = token_text(env.ts_b)
    r = garmin_login(env.bob())  # 同一个 Garmin 用户 9001
    assert r.status_code == 409
    assert detail(r) == "garmin_user_in_use"
    assert token_text(env.ts_b) == b_token
    assert token_text(env.ts_a) == a_token
    assert env.acc(env.b).garmin_user_id is None
    assert env.acc(env.b).bound_at is None
    assert env.acc(env.a).garmin_user_id == "9001"
    assert env.pending_dirs() == []


def test_garmin_user_in_use_checked_before_own_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """决议 2：在判定顺序第 2 步之前判断——即使 bob 已有数据、raw profile 也是 9001。"""
    env = BEnv(tmp_path, monkeypatch)
    bind(env, env.alice())
    env.add_data(env.b, profile_id=9001)
    r = garmin_login(env.bob())
    assert r.status_code == 409
    assert detail(r) == "garmin_user_in_use"
    assert env.acc(env.b).garmin_user_id is None


def test_garmin_user_in_use_via_mfa(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = BEnv(tmp_path, monkeypatch)
    bind(env, env.alice())
    env.garmin.mfa = True
    cb = env.bob()
    login_id = garmin_login(cb).json()["login_id"]
    r = cb.post("/api/garmin/mfa", json={"login_id": login_id, "code": MFA_CODE})
    assert r.status_code == 409
    assert detail(r) == "garmin_user_in_use"
    assert token_text(env.ts_b) is None
    assert env.acc(env.b).bound_at is None
    assert env.pending_dirs() == []


def test_add_member_validation_order(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """决议 8：非管理员 403 → 用户名 422 → 密码 422 → 显示名称 422 → 用户名重复 409。"""
    env = BEnv(tmp_path, monkeypatch)
    bad_all = {"display_name": "", "username": "Bad!", "password": "short"}
    r = env.bob().post("/api/family/members", json=bad_all)
    assert r.status_code == 403
    c = env.alice()
    r = c.post("/api/family/members", json=bad_all)
    assert (r.status_code, detail(r)) == (422, "invalid_username")
    r = c.post("/api/family/members", json=dict(bad_all, username="bob"))
    assert (r.status_code, detail(r)) == (422, "password_too_short")
    r = c.post("/api/family/members", json=dict(bad_all, username="bob", password=CAROL_PW))
    assert (r.status_code, detail(r)) == (422, "invalid_display_name")
    r = c.post("/api/family/members", json=_carol(username="bob"))
    assert (r.status_code, detail(r)) == (409, "username_taken")


def test_change_password_validation_order(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """决议 8：已锁定 429 → 当前密码错 401 → 新密码太短 422。"""
    env = BEnv(tmp_path, monkeypatch)
    c = env.alice()
    r = change_pw(c, "not-the-password", "short")
    assert (r.status_code, detail(r)) == (401, "invalid_credentials")
    for _ in range(4):
        change_pw(c, "not-the-password", NEW_PW)
    r = change_pw(c, PW_ALICE, "short")
    assert (r.status_code, detail(r)) == (429, "rate_limited")


def test_region_locked_does_not_count_toward_rate_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """决议 8：region_locked（422）在限流之前判断，不计入限流。"""
    env = BEnv(tmp_path, monkeypatch)
    env.add_data(env.a, profile_id=9001)
    c = env.alice()
    for _ in range(5):
        r = garmin_login(c, region="global")
        assert (r.status_code, detail(r)) == (422, "region_locked")
    assert env.garmin.calls == []
    for _ in range(3):
        assert garmin_login(c).status_code == 200
    r = garmin_login(c)
    assert (r.status_code, detail(r)) == (429, "rate_limited")
    # 限流期间 region_locked 仍然优先
    r = garmin_login(c, region="global")
    assert (r.status_code, detail(r)) == (422, "region_locked")


def test_backfill_validation_order(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """决议 8：invalid_days 422 → not_bound 409 → sync_running 409。"""
    ex = Deferred()
    env = BEnv(tmp_path, monkeypatch, executor=ex)
    c = env.alice()
    r = c.post("/api/garmin/backfill", json={"days": 7})  # 未绑定 + days 非法
    assert (r.status_code, detail(r)) == (422, "invalid_days")
    bind(env, c)
    assert c.post("/api/garmin/backfill", json={"days": 30}).status_code == 202
    r = c.post("/api/garmin/backfill", json={"days": 7})  # 补拉中 + days 非法
    assert (r.status_code, detail(r)) == (422, "invalid_days")
    r = c.post("/api/garmin/backfill", json={"days": 30})
    assert (r.status_code, detail(r)) == (409, "sync_running")
    ex.run_all()


# ================================================================ Codex 审查 PR #26 的回归测试

LONG_SECRET = "long-SECRET-pw-" + "q7" * 120  # 超过 200 个字符  # noqa: S105 (fictional)


def _assert_422_without_input(r: Any, secret: str) -> None:
    assert r.status_code == 422, r.text
    assert secret not in r.text
    det = r.json()["detail"]
    assert isinstance(det, list) and det
    for item in det:
        assert set(item) <= {"loc", "type", "msg"}, item  # 不含 input / ctx


def test_validation_error_does_not_echo_garmin_password(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = BEnv(tmp_path, monkeypatch)
    c = env.alice()
    r = c.post("/api/garmin/login", json={"username": GARMIN_USER, "password": LONG_SECRET})
    _assert_422_without_input(r, LONG_SECRET)
    assert env.garmin.calls == []


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/api/me/password", {"current_password": GARMIN_PW, "new_password": ["x"]}),
        ("/api/me/password", {"current_password": GARMIN_PW}),
        ("/api/me/password", {"current_password": 123, "new_password": GARMIN_PW}),
        ("/api/family/members", {"username": "carol", "password": GARMIN_PW, "display_name": 1}),
        ("/api/family/members", {"password": GARMIN_PW}),
        ("/api/garmin/login", {"password": GARMIN_PW}),
        ("/api/garmin/login", {"username": ["x"], "password": GARMIN_PW}),
    ],
    ids=[
        "pw-wrong-type",
        "pw-missing-field",
        "pw-current-wrong-type",
        "member-wrong-type",
        "member-missing-fields",
        "garmin-missing-username",
        "garmin-wrong-type",
    ],
)
def test_validation_error_does_not_echo_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str, body: dict[str, Any]
) -> None:
    env = BEnv(tmp_path, monkeypatch)
    r = env.alice().post(path, json=body)
    _assert_422_without_input(r, GARMIN_PW)
    assert env.garmin.calls == []


@pytest.mark.parametrize("path", ["/api/garmin/login", "/api/me/password", "/api/family/members"])
def test_malformed_json_does_not_echo_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    env = BEnv(tmp_path, monkeypatch)
    raw = '{"username": "carol", "password": "' + GARMIN_PW + '", "current_password": '
    r = env.alice().post(path, content=raw, headers={"Content-Type": "application/json"})
    _assert_422_without_input(r, GARMIN_PW)
    assert env.garmin.calls == []


def test_relogin_replaces_token_files_in_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """正式 tokenstore 目录本身不被删除重建：临时目录里的文件逐个替换进去。"""
    env = BEnv(tmp_path, monkeypatch)
    formal = Path(env.ts_a)
    formal.mkdir(parents=True)
    (formal / "keep.txt").write_text("keep me", encoding="utf-8")
    inode = formal.stat().st_ino
    c = env.alice()

    bind(env, c)
    assert (formal / "keep.txt").read_text(encoding="utf-8") == "keep me"
    assert formal.stat().st_ino == inode
    first = token_text(formal)
    assert first is not None
    assert env.pending_dirs() == []

    env.clock.advance(minutes=11)  # 避开限流
    bind(env, c)
    assert (formal / "keep.txt").read_text(encoding="utf-8") == "keep me"
    assert formal.stat().st_ino == inode
    assert token_text(formal) not in (None, first)
    assert env.pending_dirs() == []
