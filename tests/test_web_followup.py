"""web 后续修改第 1 轮的回归测试 + 最终验收补测（docs/specs/web.md「后续修改第 1 轮」第 4、5 条）。

- 设置 PATCH 中任一字段显式为 null → 422，设置不变（不能是 500）
- 每个通过认证的 /api/* 响应重新下发 session cookie（Max-Age 30 天，属性与登录时相同）；
  logout 删除 cookie；401 不下发 cookie；持续访问的浏览器不会因为 cookie 按登录时间过期而掉线
- 验收补测：display_name 校验、limit 范围、/api/family/status 包含管理员自己
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from webworld import PW_ALICE, PW_BOB, Clock, World, make_world

THIRTY_DAYS = 30 * 24 * 3600


@pytest.fixture
def world() -> World:
    return make_world()


def session_cookies(r: Any) -> list[str]:
    headers = [v for k, v in r.headers.multi_items() if k.lower() == "set-cookie"]
    return [h for h in headers if h.strip().lower().startswith("session=")]


def attrs(header: str) -> dict[str, str]:
    """Set-Cookie 属性（小写键）；没有值的属性（HttpOnly）值为 ""。"""
    out: dict[str, str] = {}
    for part in header.split(";")[1:]:
        k, _, v = part.strip().partition("=")
        out[k.strip().lower()] = v.strip()
    return out


def cookie_value(header: str) -> str:
    return header.split(";", 1)[0].split("=", 1)[1].strip().strip('"')


def is_deletion(header: str) -> bool:
    a = attrs(header)
    if "max-age" in a and int(a["max-age"]) <= 0:
        return True
    if "expires" in a:
        exp = parsedate_to_datetime(a["expires"])
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=UTC)
        return exp <= datetime.now(UTC)
    return cookie_value(header) == ""


def is_live(header: str) -> bool:
    return bool(cookie_value(header)) and not is_deletion(header)


def no_raise_client(world: World) -> TestClient:
    return TestClient(world.app, raise_server_exceptions=False)


def login(c: TestClient, username: str, password: str) -> Any:
    r = c.post("/api/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return r


# ================================================================ 设置中的 null

SETTING_FIELDS = [
    "display_name",
    "default_page",
    "style",
    "show_food",
    "show_recovery",
    "base_sleep_hours",
]


@pytest.mark.parametrize("field", SETTING_FIELDS)
def test_settings_patch_null_422(world: World, field: str) -> None:
    c = no_raise_client(world)
    login(c, "bob", PW_BOB)
    before = c.get("/api/me").json()["settings"]
    r = c.patch("/api/me/settings", json={field: None})
    assert r.status_code == 422, f"{field}=null -> {r.status_code}: {r.text[:200]}"
    assert c.get("/api/me").json()["settings"] == before


@pytest.mark.parametrize("field", SETTING_FIELDS)
def test_settings_patch_null_with_valid_field_changes_nothing(world: World, field: str) -> None:
    """null 和合法字段一起提交时整个请求被拒绝，合法字段也不生效。"""
    c = no_raise_client(world)
    login(c, "bob", PW_BOB)
    before = c.get("/api/me").json()["settings"]
    other = {"style": "night"} if field != "style" else {"default_page": "sport"}
    r = c.patch("/api/me/settings", json={**other, field: None})
    assert r.status_code == 422, f"{field}=null -> {r.status_code}: {r.text[:200]}"
    assert c.get("/api/me").json()["settings"] == before


# ================================================================ cookie 续期

AUTHED = [
    ("GET", "/api/me", None),
    ("PATCH", "/api/me/settings", {"style": "night"}),
    ("GET", "/api/today", None),
    ("GET", "/api/today?date=2026-11-19", None),
    ("GET", "/api/trends?metric=recovery&days=7", None),
    ("GET", "/api/activities", None),
    ("GET", "/api/activities/a-1", None),
    ("GET", "/api/family/status", None),
]


@pytest.mark.parametrize(("method", "path", "body"), AUTHED)
def test_authenticated_response_renews_cookie(
    world: World, method: str, path: str, body: Any
) -> None:
    c = world.alice()
    r = c.request(method, path, json=body)
    assert r.status_code == 200, r.text
    cookies = session_cookies(r)
    assert cookies, f"{method} {path}: no renewed session cookie"
    a = attrs(cookies[-1])
    assert "httponly" in a
    assert a.get("samesite", "").lower() == "lax"
    assert a.get("path") == "/"
    assert a.get("max-age") == str(THIRTY_DAYS)
    assert "secure" not in a
    assert cookie_value(cookies[-1])


def test_renewed_cookie_secure_flag() -> None:
    w = make_world(cookie_secure=True)
    c = TestClient(w.app, base_url="https://testserver")  # Secure cookie 只在 https 下发回
    login(c, "alice", PW_ALICE)
    r = c.get("/api/me")
    assert r.status_code == 200, r.text
    cookies = session_cookies(r)
    assert cookies, "no renewed session cookie"
    a = attrs(cookies[-1])
    assert "secure" in a
    assert "httponly" in a
    assert a.get("samesite", "").lower() == "lax"


class Browser:
    """像浏览器一样按 Clock 时间让 cookie 过期：用响应里的 Max-Age 计算到期时间，过期就丢掉。"""

    def __init__(self, world: World, clock: Clock) -> None:
        self.c = world.client()
        self.clock = clock
        self.expires_at: datetime | None = None

    def track(self, r: Any) -> None:
        for h in session_cookies(r):
            a = attrs(h)
            assert "max-age" in a, f"session cookie without Max-Age: {h!r}"
            self.expires_at = self.clock() + timedelta(seconds=int(a["max-age"]))

    def request(self, method: str, path: str, **kw: Any) -> Any:
        if self.expires_at is not None and self.clock() >= self.expires_at:
            self.c.cookies.delete("session")
        r = self.c.request(method, path, **kw)
        self.track(r)
        return r


def test_active_browser_stays_logged_in_for_60_days() -> None:
    clock = Clock()
    w = make_world(clock=clock)
    b = Browser(w, clock)
    login_at = clock()
    r = b.request("POST", "/api/login", json={"username": "alice", "password": PW_ALICE})
    assert r.status_code == 200
    for k in range(1, 4):  # 每 20 天访问一次，共 60 天
        clock.advance(days=20)
        r = b.request("GET", "/api/me")
        assert r.status_code == 200, f"day {20 * k}: {r.status_code} (cookie expired in browser?)"
    assert b.expires_at is not None
    assert b.expires_at > login_at + timedelta(days=30), (
        "browser cookie still expires 30 days after login: not renewed"
    )


def test_idle_browser_still_expires_after_30_days() -> None:
    clock = Clock()
    w = make_world(clock=clock)
    b = Browser(w, clock)
    b.request("POST", "/api/login", json={"username": "alice", "password": PW_ALICE})
    assert b.request("GET", "/api/me").status_code == 200
    clock.advance(days=30, seconds=1)
    assert b.request("GET", "/api/me").status_code == 401


def test_logout_deletes_cookie(world: World) -> None:
    c = world.alice()
    r = c.post("/api/logout")
    assert r.status_code in (200, 204)
    cookies = session_cookies(r)
    assert cookies, "logout did not send a session cookie deletion"
    for h in cookies:  # 不能在删除之后又被续期
        assert is_deletion(h), f"logout response sets a live session cookie: {h!r}"
    assert not c.cookies.get("session")
    assert c.get("/api/me").status_code == 401


def test_unauthenticated_401_sets_no_session_cookie(world: World) -> None:
    c = world.client()
    for path in ("/api/me", "/api/today", "/api/activities"):
        r = c.get(path)
        assert r.status_code == 401
        assert not [h for h in session_cookies(r) if is_live(h)], path


def test_invalid_or_expired_cookie_401_sets_no_session_cookie() -> None:
    clock = Clock()
    w = make_world(clock=clock)
    c = w.client()
    c.cookies.set("session", "not-a-real-token")
    r = c.get("/api/me")
    assert r.status_code == 401
    assert not [h for h in session_cookies(r) if is_live(h)]

    c2 = w.alice()
    clock.advance(days=30, seconds=1)
    r = c2.get("/api/me")
    assert r.status_code == 401
    assert not [h for h in session_cookies(r) if is_live(h)]


def test_failed_login_sets_no_session_cookie(world: World) -> None:
    r = world.client().post("/api/login", json={"username": "alice", "password": "wrong-PW-0"})
    assert r.status_code == 401
    assert not [h for h in session_cookies(r) if is_live(h)]


# ================================================================ 验收补测


@pytest.mark.parametrize("name", ["", "   ", "x" * 41])
def test_display_name_invalid_422(world: World, name: str) -> None:
    c = world.bob()
    assert c.patch("/api/me/settings", json={"display_name": name}).status_code == 422
    assert c.get("/api/me").json()["settings"]["display_name"] == "bob"


def test_display_name_stripped_and_40_chars_ok(world: World) -> None:
    c = world.bob()
    assert c.patch("/api/me/settings", json={"display_name": "  Bobby  "}).status_code == 200
    assert c.get("/api/me").json()["settings"]["display_name"] == "Bobby"
    name = "y" * 40
    assert c.patch("/api/me/settings", json={"display_name": name}).status_code == 200
    assert c.get("/api/me").json()["settings"]["display_name"] == name


def test_base_sleep_hours_24_ok(world: World) -> None:
    c = world.bob()
    assert c.patch("/api/me/settings", json={"base_sleep_hours": 24}).status_code == 200
    assert c.get("/api/me").json()["settings"]["base_sleep_hours"] == 24


@pytest.mark.parametrize("limit", [0, 101, -1])
def test_activities_limit_out_of_range_422(world: World, limit: int) -> None:
    assert world.alice().get("/api/activities", params={"limit": limit}).status_code == 422


@pytest.mark.parametrize("limit", [1, 100])
def test_activities_limit_bounds_ok(world: World, limit: int) -> None:
    r = world.alice().get("/api/activities", params={"limit": limit})
    assert r.status_code == 200
    assert len(r.json()["items"]) == min(limit, len(world.a.acts))


def test_activities_before_is_strict(world: World) -> None:
    c = world.alice()
    first = c.get("/api/activities", params={"limit": 1}).json()["items"][0]
    items = c.get("/api/activities", params={"before": first["start_utc"]}).json()["items"]
    assert first["id"] not in [it["id"] for it in items]
    assert all(it["start_utc"] < first["start_utc"] for it in items)


def test_family_status_includes_admin_self(world: World) -> None:
    names = {m["display_name"] for m in world.alice().get("/api/family/status").json()}
    assert names == {"Alice", "bob"}


def test_settings_patch_ignores_other_users(world: World) -> None:
    """设置只改会话用户自己：bob 的 PATCH 不影响 alice。"""
    assert world.bob().patch("/api/me/settings", json={"base_sleep_hours": 9}).status_code == 200
    assert world.alice().get("/api/me").json()["settings"]["base_sleep_hours"] == 7.5
