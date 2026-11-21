"""web 登录、会话、锁定、未登录 401、日志脱敏的验收测试（docs/specs/web.md「用户与登录」）。

时间通过 create_app(now=Clock) 注入，用来锁定 15 分钟、会话 30 天过期和续期。
"""

from __future__ import annotations

import hashlib
import logging
import sqlite3
from typing import Any

import pytest
from webworld import PW_ALICE, PW_BOB, Clock, World, make_world, users_module

WRONG = "definitely-wrong-PW-000"  # noqa: S105 (fictional)


@pytest.fixture
def world() -> World:
    return make_world()


def login(c: Any, username: str, password: str) -> Any:
    return c.post("/api/login", json={"username": username, "password": password})


def set_cookie_header(r: Any) -> str:
    headers = [v for k, v in r.headers.multi_items() if k.lower() == "set-cookie"]
    session = [h for h in headers if h.strip().lower().startswith("session=")]
    assert session, f"no session cookie in {headers!r}"
    return session[0]


def cookie_attrs(header: str) -> set[str]:
    return {p.strip().lower() for p in header.split(";")[1:]}


def all_cells(db: sqlite3.Connection) -> list[Any]:
    """数据库里所有表的所有单元格。"""
    tables = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
    cells: list[Any] = []
    for t in tables:
        for row in db.execute(f'SELECT * FROM "{t}"').fetchall():  # noqa: S608
            cells.extend(row)
    return cells


def text_cells(db: sqlite3.Connection) -> list[str]:
    out = []
    for c in all_cells(db):
        if isinstance(c, bytes):
            out.append(c.decode("latin-1"))
        elif c is not None:
            out.append(str(c))
    return out


# ================================================================ 用户管理（UserStore）


def test_add_user_returns_id_and_lists(world: World) -> None:
    world.ensure()
    us = users_module().UserStore(world.store)
    uid = us.add_user("carol", "carol-PW-123456", "me")
    assert isinstance(uid, int)
    users = us.list_users()

    def name(u: Any) -> str:
        return str(u["username"] if isinstance(u, dict) else u.username)

    assert {name(u) for u in users} == {"alice", "bob", "carol"}


def test_password_hashed_with_argon2(world: World) -> None:
    world.ensure()
    from argon2 import PasswordHasher

    cells = text_cells(world.store.db)
    for pw in (PW_ALICE, PW_BOB):
        assert not any(pw in c for c in cells), "plaintext password in database"
    hashes = [c for c in cells if c.startswith("$argon2")]
    assert len(hashes) == 2
    ph = PasswordHasher()
    assert any(_verifies(ph, h, PW_ALICE) for h in hashes)
    assert any(_verifies(ph, h, PW_BOB) for h in hashes)


def _verifies(ph: Any, h: str, pw: str) -> bool:
    try:
        return bool(ph.verify(h, pw))
    except Exception:
        return False


def test_add_user_duplicate_raises(world: World) -> None:
    world.ensure()
    us = users_module().UserStore(world.store)
    with pytest.raises(ValueError):
        us.add_user("alice", "other-PW-123", "me")


def test_add_user_unknown_account_raises(world: World) -> None:
    world.ensure()
    us = users_module().UserStore(world.store)
    with pytest.raises(ValueError):
        us.add_user("dave", "dave-PW-123", "no-such-account")


def test_set_password(world: World) -> None:
    world.ensure()
    users_module().UserStore(world.store).set_password("bob", "bob-NEW-pw-456")
    c = world.client()
    assert login(c, "bob", PW_BOB).status_code != 200
    assert login(c, "bob", "bob-NEW-pw-456").status_code == 200


def test_set_password_unknown_user_raises(world: World) -> None:
    world.ensure()
    with pytest.raises(ValueError):
        users_module().UserStore(world.store).set_password("nobody", "x-PW-123")


# ================================================================ 登录和 cookie


def test_login_cookie_attributes(world: World) -> None:
    r = login(world.client(), "alice", PW_ALICE)
    assert r.status_code == 200, r.text
    header = set_cookie_header(r)
    attrs = cookie_attrs(header)
    assert "httponly" in attrs
    assert "samesite=lax" in attrs
    assert "path=/" in attrs
    assert "secure" not in attrs


def test_login_cookie_secure_flag() -> None:
    w = make_world(cookie_secure=True)
    r = login(w.client(), "alice", PW_ALICE)
    assert r.status_code == 200
    attrs = cookie_attrs(set_cookie_header(r))
    assert "secure" in attrs
    assert "httponly" in attrs
    assert "samesite=lax" in attrs


def test_session_token_is_32_random_bytes(world: World) -> None:
    v1 = world.alice().cookies.get("session")
    v2 = world.alice().cookies.get("session")
    assert v1 and v2 and v1 != v2
    assert len(v1) >= 43  # 32 字节的 base64url / hex 编码至少 43 个字符


def test_unknown_user_and_wrong_password_same_response(world: World) -> None:
    c = world.client()
    r1 = login(c, "nobody", WRONG)
    r2 = login(c, "alice", WRONG)
    assert r1.status_code == r2.status_code
    assert r1.status_code in (400, 401)
    assert r1.json() == r2.json()
    assert "session" not in c.cookies


def test_login_missing_fields_422(world: World) -> None:
    assert world.client().post("/api/login", json={"username": "alice"}).status_code == 422


# ================================================================ 锁定


def test_lockout_after_five_failures() -> None:
    clock = Clock()
    w = make_world(clock=clock)
    c = w.client()
    for _ in range(5):
        assert login(c, "alice", WRONG).status_code != 200
        clock.advance(seconds=30)
    r = login(c, "alice", PW_ALICE)  # 锁定期间正确密码也失败
    assert r.status_code != 200
    assert "session" not in c.cookies


def test_lockout_still_locked_before_15_minutes() -> None:
    clock = Clock()
    w = make_world(clock=clock)
    c = w.client()
    for _ in range(5):
        login(c, "alice", WRONG)
    clock.advance(minutes=14, seconds=59)
    assert login(c, "alice", PW_ALICE).status_code != 200


def test_lockout_expires_after_15_minutes() -> None:
    clock = Clock()
    w = make_world(clock=clock)
    c = w.client()
    for _ in range(5):
        login(c, "alice", WRONG)
    assert login(c, "alice", PW_ALICE).status_code != 200
    clock.advance(minutes=15, seconds=1)
    assert login(c, "alice", PW_ALICE).status_code == 200


def test_four_failures_do_not_lock() -> None:
    w = make_world()
    c = w.client()
    for _ in range(4):
        login(c, "alice", WRONG)
    assert login(c, "alice", PW_ALICE).status_code == 200


def test_failures_spread_over_more_than_15_minutes_do_not_lock() -> None:
    clock = Clock()
    w = make_world(clock=clock)
    c = w.client()
    for _ in range(4):
        login(c, "alice", WRONG)
    clock.advance(minutes=16)
    login(c, "alice", WRONG)  # 15 分钟内只有 1 次
    assert login(c, "alice", PW_ALICE).status_code == 200


def test_success_resets_failure_count() -> None:
    w = make_world()
    c = w.client()
    for _ in range(4):
        login(c, "alice", WRONG)
    assert login(c, "alice", PW_ALICE).status_code == 200
    for _ in range(4):
        login(c, "alice", WRONG)
    assert login(c, "alice", PW_ALICE).status_code == 200


def test_lockout_is_per_username() -> None:
    w = make_world()
    c = w.client()
    for _ in range(5):
        login(c, "alice", WRONG)
    assert login(w.client(), "bob", PW_BOB).status_code == 200


def test_lockout_response_same_as_wrong_password() -> None:
    """锁定时也不泄露用户是否存在：不存在的用户名连续失败后，响应与已存在用户相同。"""
    w = make_world()
    c = w.client()
    for _ in range(5):
        login(c, "alice", WRONG)
        login(c, "ghost", WRONG)
    r1, r2 = login(c, "alice", WRONG), login(c, "ghost", WRONG)
    assert r1.status_code == r2.status_code
    assert r1.json() == r2.json()


# ================================================================ 会话


def test_db_stores_only_token_hash(world: World) -> None:
    token = world.alice().cookies.get("session")
    assert token
    cells = all_cells(world.store.db)
    texts = text_cells(world.store.db)
    assert not any(token in t for t in texts), "raw session token stored in database"
    digest = hashlib.sha256(token.encode()).digest()
    assert any(c == digest or (isinstance(c, str) and c.lower() == digest.hex()) for c in cells), (
        "SHA-256 of the token not found in database"
    )


def test_logout_invalidates_cookie(world: World) -> None:
    c = world.alice()
    token = c.cookies.get("session")
    assert c.get("/api/me").status_code == 200
    assert c.post("/api/logout").status_code in (200, 204)
    c2 = world.client()
    c2.cookies.set("session", token)
    assert c2.get("/api/me").status_code == 401
    assert c2.get("/api/today").status_code == 401


def test_logout_only_deletes_own_session(world: World) -> None:
    c1, c2 = world.alice(), world.alice()
    c1.post("/api/logout")
    assert c2.get("/api/me").status_code == 200


def test_session_expires_after_30_days_idle() -> None:
    clock = Clock()
    w = make_world(clock=clock)
    c = w.alice()
    clock.advance(days=30, seconds=1)
    assert c.get("/api/me").status_code == 401


def test_session_valid_within_30_days() -> None:
    clock = Clock()
    w = make_world(clock=clock)
    c = w.alice()
    clock.advance(days=29, hours=23)
    assert c.get("/api/me").status_code == 200


def test_session_renewed_on_access() -> None:
    clock = Clock()
    w = make_world(clock=clock)
    c = w.alice()
    token = c.cookies.get("session")
    for _ in range(3):  # 每 20 天访问一次，总共 60 天仍然有效
        clock.advance(days=20)
        c2 = w.client()
        c2.cookies.set("session", token)
        assert c2.get("/api/me").status_code == 200
    clock.advance(days=30, seconds=1)
    c3 = w.client()
    c3.cookies.set("session", token)
    assert c3.get("/api/me").status_code == 401


def test_invalid_cookie_401(world: World) -> None:
    c = world.client()
    c.cookies.set("session", "not-a-real-token")
    assert c.get("/api/me").status_code == 401


# ================================================================ 未登录 401

PROTECTED = [
    ("GET", "/api/me", None),
    ("PATCH", "/api/me/settings", {"style": "night"}),
    ("GET", "/api/today", None),
    ("GET", "/api/today?date=2026-11-20", None),
    ("GET", "/api/trends?metric=recovery&days=7", None),
    ("GET", "/api/trends?metric=kcal&days=7", None),
    ("GET", "/api/activities", None),
    ("GET", "/api/activities/a-1", None),
    ("GET", "/api/activities/does-not-exist", None),
    ("GET", "/api/family/status", None),
    ("POST", "/api/logout", None),
]


@pytest.mark.parametrize(("method", "path", "body"), PROTECTED)
def test_unauthenticated_401(world: World, method: str, path: str, body: Any) -> None:
    r = world.client().request(method, path, json=body)
    assert r.status_code == 401, r.text


@pytest.mark.parametrize(("method", "path", "body"), PROTECTED)
def test_unauthenticated_401_with_account_param(
    world: World, method: str, path: str, body: Any
) -> None:
    sep = "&" if "?" in path else "?"
    r = world.client().request(method, f"{path}{sep}account_id={world.a.id}", json=body)
    assert r.status_code == 401


def test_unauthenticated_unknown_api_path_not_200(world: World) -> None:
    assert world.client().get("/api/whatever").status_code in (401, 404)


# ================================================================ 日志


def test_logs_do_not_contain_secrets(world: World, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    c = world.client()
    login(c, "alice", WRONG)
    login(c, "nobody", PW_ALICE)
    assert login(c, "alice", PW_ALICE).status_code == 200
    token = c.cookies.get("session")
    assert token
    c.get("/api/me")
    c.get("/api/today")
    c.patch("/api/me/settings", json={"style": "night"})
    c.post("/api/logout")
    c2 = world.client()
    c2.cookies.set("session", token)
    c2.get("/api/me")  # 失效会话
    text = caplog.text + "".join(str(r.args) for r in caplog.records)
    for secret in (PW_ALICE, WRONG, token, hashlib.sha256(token.encode()).hexdigest()):
        assert secret not in text
    assert "session=" not in text.lower()
