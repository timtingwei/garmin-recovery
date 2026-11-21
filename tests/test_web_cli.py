"""`garmin-recovery user add/passwd/list` 的验收测试（docs/specs/web.md「用户与登录」）。

数据库换成 tmp 目录里的文件（monkeypatch cli.config.db_path）；
密码通过 CliRunner 的 input 输入两次。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner
from webworld import users_module, web_app_module

from garmin_recovery import cli
from garmin_recovery.storage.db import Store

PW = "cli-PW-secret-5d4c3b"  # noqa: S105 (fictional)
PW2 = "cli-PW-new-9a8b7c"  # noqa: S105 (fictional)


@pytest.fixture
def db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "garmin.db"
    monkeypatch.setattr(cli.config, "db_path", lambda: path)
    store = Store(path)
    store.add_account("me", "cn", "Asia/Shanghai")
    store.add_account("family", "global", "Europe/London")
    store.db.close()
    return path


def run(*args: str, input: str | None = None) -> Any:
    return CliRunner().invoke(cli.app, list(args), input=input)


def can_login(db: Path, username: str, password: str) -> bool:
    app = web_app_module().create_app(Store(db))
    r = TestClient(app).post("/api/login", json={"username": username, "password": password})
    return r.status_code == 200


def usernames(db: Path) -> set[str]:
    users = users_module().UserStore(Store(db)).list_users()
    return {str(u["username"] if isinstance(u, dict) else u.username) for u in users}


def test_user_add_then_login(db: Path) -> None:
    r = run("user", "add", "alice", "--account", "me", input=f"{PW}\n{PW}\n")
    assert r.exit_code == 0, r.output
    assert PW not in r.output  # 密码不回显
    assert can_login(db, "alice", PW)
    assert not can_login(db, "alice", PW2)


def test_user_add_display_name_and_admin(db: Path) -> None:
    r = run("user", "add", "alice", "--account", "me", "--display-name", "Mom", "--admin",
            input=f"{PW}\n{PW}\n")  # fmt: skip
    assert r.exit_code == 0, r.output
    app = web_app_module().create_app(Store(db))
    c = TestClient(app)
    assert c.post("/api/login", json={"username": "alice", "password": PW}).status_code == 200
    me = c.get("/api/me").json()
    assert me["settings"]["display_name"] == "Mom"
    assert me["is_admin"] is True


def test_user_add_default_not_admin(db: Path) -> None:
    assert run("user", "add", "bob", "--account", "family", input=f"{PW}\n{PW}\n").exit_code == 0
    app = web_app_module().create_app(Store(db))
    c = TestClient(app)
    c.post("/api/login", json={"username": "bob", "password": PW})
    me = c.get("/api/me").json()
    assert me["is_admin"] is False
    assert me["settings"]["display_name"] == "bob"
    assert c.get("/api/family/status").status_code == 403


def test_user_add_password_mismatch(db: Path) -> None:
    r = run("user", "add", "alice", "--account", "me", input=f"{PW}\n{PW2}\n")
    assert r.exit_code != 0
    assert "alice" not in usernames(db)


def test_user_add_unknown_account(db: Path) -> None:
    r = run("user", "add", "alice", "--account", "nope", input=f"{PW}\n{PW}\n")
    assert r.exit_code != 0
    assert "alice" not in usernames(db)


def test_user_add_duplicate(db: Path) -> None:
    assert run("user", "add", "alice", "--account", "me", input=f"{PW}\n{PW}\n").exit_code == 0
    r = run("user", "add", "alice", "--account", "family", input=f"{PW2}\n{PW2}\n")
    assert r.exit_code != 0
    assert can_login(db, "alice", PW)


def test_user_add_stores_argon2_hash(db: Path) -> None:
    run("user", "add", "alice", "--account", "me", input=f"{PW}\n{PW}\n")
    store = Store(db)
    tables = [r[0] for r in store.db.execute("SELECT name FROM sqlite_master WHERE type='table'")]
    cells = []
    for t in tables:
        for row in store.db.execute(f'SELECT * FROM "{t}"').fetchall():  # noqa: S608
            cells += [str(c) for c in row if c is not None]
    assert not any(PW in c for c in cells)
    assert any(c.startswith("$argon2") for c in cells)


def test_user_passwd(db: Path) -> None:
    run("user", "add", "alice", "--account", "me", input=f"{PW}\n{PW}\n")
    r = run("user", "passwd", "alice", input=f"{PW2}\n{PW2}\n")
    assert r.exit_code == 0, r.output
    assert PW2 not in r.output
    assert can_login(db, "alice", PW2)
    assert not can_login(db, "alice", PW)


def test_user_passwd_unknown_user(db: Path) -> None:
    run("user", "add", "alice", "--account", "me", input=f"{PW}\n{PW}\n")
    r = run("user", "passwd", "nobody", input=f"{PW2}\n{PW2}\n")
    assert r.exit_code != 0
    assert usernames(db) == {"alice"}
    assert can_login(db, "alice", PW)


def test_user_list(db: Path) -> None:
    run("user", "add", "alice", "--account", "me", "--admin", input=f"{PW}\n{PW}\n")
    run("user", "add", "bob", "--account", "family", input=f"{PW}\n{PW}\n")
    r = run("user", "list")
    assert r.exit_code == 0, r.output
    for word in ("alice", "bob", "me", "family"):
        assert word in r.output
    assert "$argon2" not in r.output
    assert PW not in r.output
