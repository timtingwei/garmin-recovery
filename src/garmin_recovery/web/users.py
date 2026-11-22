"""网页用户、会话和登录限流。密码用 argon2 哈希；会话表只存 token 的 SHA-256。"""

from __future__ import annotations

import hashlib
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from argon2 import PasswordHasher
from argon2.exceptions import Argon2Error

from garmin_recovery.storage.db import Store

SESSION_TTL = timedelta(days=30)
LOCK_WINDOW = timedelta(minutes=15)
LOCK_AFTER = 5

SCHEMA = """
CREATE TABLE IF NOT EXISTS web_user (
    id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL,
    account_id INTEGER NOT NULL, display_name TEXT NOT NULL, is_admin INTEGER NOT NULL DEFAULT 0,
    default_page TEXT NOT NULL DEFAULT 'today', style TEXT NOT NULL DEFAULT 'clean',
    show_food INTEGER NOT NULL DEFAULT 1, show_recovery INTEGER NOT NULL DEFAULT 1,
    base_sleep_hours REAL NOT NULL DEFAULT 7.5, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS web_session (
    token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL, created_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL);
"""
SETTING_FIELDS = (
    "display_name", "default_page", "style", "show_food", "show_recovery", "base_sleep_hours",
)  # fmt: skip
BOOL_FIELDS = {"show_food", "show_recovery"}

_hasher = PasswordHasher()
# 不存在的用户名也做一次同样代价的验证，避免通过响应时间判断用户是否存在
_DUMMY_HASH = _hasher.hash(secrets.token_urlsafe(16))


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat(timespec="seconds")


@dataclass(frozen=True)
class User:
    id: int
    username: str
    account_id: int
    is_admin: bool
    settings: dict[str, Any]


class UserStore:
    def __init__(self, store: Store) -> None:
        self.store = store
        self.db = store.db
        self.db.executescript(SCHEMA)

    # ------------------------------------------------------------ 用户
    def add_user(
        self,
        username: str,
        password: str,
        account_name: str,
        *,
        display_name: str | None = None,
        is_admin: bool = False,
    ) -> int:
        acc = self.store.get_account(account_name)
        if acc is None:
            raise ValueError(f"Garmin account {account_name!r} does not exist")
        if self._row(username) is not None:
            raise ValueError(f"user {username!r} already exists")
        with self.db:
            cur = self.db.execute(
                "INSERT INTO web_user (username, password_hash, account_id, display_name, "
                "is_admin, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (username, _hasher.hash(password), acc.id, display_name or username,
                 int(is_admin), _iso(datetime.now(UTC))),
            )  # fmt: skip
        assert cur.lastrowid is not None
        return cur.lastrowid

    def set_password(self, username: str, password: str) -> None:
        if self._row(username) is None:
            raise ValueError(f"user {username!r} does not exist")
        with self.db:
            self.db.execute(
                "UPDATE web_user SET password_hash = ? WHERE username = ?",
                (_hasher.hash(password), username),
            )

    def add_member(self, username: str, password: str, display_name: str) -> int:
        """管理员添加家庭成员：同一事务里创建未绑定的 garmin_account（名称 u<网页用户 id>，
        cn、Asia/Shanghai、默认 token 目录）和网页用户。返回网页用户 id。"""
        from garmin_recovery.ingest.garmin import default_tokenstore

        if self._row(username) is not None:
            raise ValueError(f"user {username!r} already exists")
        now = _iso(datetime.now(UTC))
        pw_hash = _hasher.hash(password)
        with self.store.transaction():
            # 先用临时名称占位，拿到网页用户 id 后改名
            placeholder = f"pending-{secrets.token_hex(8)}"
            acc = self.db.execute(
                "INSERT INTO garmin_account (name, region, timezone, tokenstore, created_at) "
                "VALUES (?, 'cn', 'Asia/Shanghai', NULL, ?)",
                (placeholder, now),
            )
            cur = self.db.execute(
                "INSERT INTO web_user (username, password_hash, account_id, display_name, "
                "is_admin, created_at) VALUES (?, ?, ?, ?, 0, ?)",
                (username, pw_hash, acc.lastrowid, display_name, now),
            )
            assert cur.lastrowid is not None
            name = f"u{cur.lastrowid}"
            self.db.execute(
                "UPDATE garmin_account SET name = ?, tokenstore = ? WHERE id = ?",
                (name, default_tokenstore(name), acc.lastrowid),
            )
        return cur.lastrowid

    def change_password(self, user_id: int, new_password: str, keep_token: str) -> None:
        """修改密码，并让该用户除 keep_token 以外的会话全部失效。"""
        with self.db:
            self.db.execute(
                "UPDATE web_user SET password_hash = ? WHERE id = ?",
                (_hasher.hash(new_password), user_id),
            )
            self.db.execute(
                "DELETE FROM web_session WHERE user_id = ? AND token_hash != ?",
                (user_id, token_hash(keep_token)),
            )

    def list_users(self) -> list[dict[str, Any]]:
        rows = self.db.execute(
            "SELECT u.id, u.username, u.display_name, u.is_admin, a.name AS account "
            "FROM web_user u LEFT JOIN garmin_account a ON a.id = u.account_id ORDER BY u.id"
        ).fetchall()
        return [
            {"id": r["id"], "username": r["username"], "display_name": r["display_name"],
             "is_admin": bool(r["is_admin"]), "account": r["account"]}
            for r in rows
        ]  # fmt: skip

    def _row(self, username: str) -> Any:
        return self.db.execute("SELECT * FROM web_user WHERE username = ?", (username,)).fetchone()

    def _user(self, row: Any) -> User:
        settings = {k: row[k] for k in SETTING_FIELDS}
        for k in BOOL_FIELDS:
            settings[k] = bool(settings[k])
        return User(row["id"], row["username"], row["account_id"], bool(row["is_admin"]), settings)

    def get(self, user_id: int) -> User | None:
        row = self.db.execute("SELECT * FROM web_user WHERE id = ?", (user_id,)).fetchone()
        return None if row is None else self._user(row)

    def all_users(self) -> list[User]:
        return [self._user(r) for r in self.db.execute("SELECT * FROM web_user ORDER BY id")]

    def verify(self, username: str, password: str) -> User | None:
        row = self._row(username)
        try:
            _hasher.verify(row["password_hash"] if row else _DUMMY_HASH, password)
        except Argon2Error:
            return None
        return self._user(row) if row else None

    def update_settings(self, user_id: int, changes: dict[str, Any]) -> None:
        cols = [k for k in changes if k in SETTING_FIELDS]
        if not cols:
            return
        values = [int(changes[k]) if k in BOOL_FIELDS else changes[k] for k in cols]
        with self.db:
            self.db.execute(
                f"UPDATE web_user SET {', '.join(f'{c} = ?' for c in cols)} WHERE id = ?",  # noqa: S608
                (*values, user_id),
            )

    # ------------------------------------------------------------ 会话
    def create_session(self, user_id: int, now: datetime) -> str:
        token = secrets.token_urlsafe(32)
        with self.db:
            self.db.execute(
                "INSERT INTO web_session (token_hash, user_id, created_at, last_seen_at) "
                "VALUES (?, ?, ?, ?)",
                (token_hash(token), user_id, _iso(now), _iso(now)),
            )
        return token

    def session_user(self, token: str, now: datetime) -> User | None:
        """校验会话：30 天未访问则过期并删除；有效时续期。"""
        th = token_hash(token)
        row = self.db.execute("SELECT * FROM web_session WHERE token_hash = ?", (th,)).fetchone()
        if row is None:
            return None
        if now - datetime.fromisoformat(row["last_seen_at"]) > SESSION_TTL:
            self.delete_session(token)
            return None
        with self.db:
            self.db.execute(
                "UPDATE web_session SET last_seen_at = ? WHERE token_hash = ?", (_iso(now), th)
            )
        return self.get(row["user_id"])

    def delete_session(self, token: str) -> None:
        with self.db:
            self.db.execute("DELETE FROM web_session WHERE token_hash = ?", (token_hash(token),))


class LoginLimiter:
    """同一用户名 15 分钟内失败 5 次 → 锁定 15 分钟（从第 5 次失败起算，期间的尝试不延长）。
    不存在的用户名同样计数，响应不暴露用户是否存在。状态只在内存里。"""

    def __init__(self, now: Callable[[], datetime]) -> None:
        self.now = now
        self.failures: dict[str, list[datetime]] = {}
        self.locked_until: dict[str, datetime] = {}

    def locked(self, username: str) -> bool:
        until = self.locked_until.get(username)
        return until is not None and self.now() < until

    def _prune(self, now: datetime) -> None:
        """清理已经过期的失败记录和锁定（防止随机用户名让内存无限增长）。"""
        self.failures = {
            u: ts for u, ts in self.failures.items() if ts and now - ts[-1] < LOCK_WINDOW
        }
        self.locked_until = {u: t for u, t in self.locked_until.items() if t > now}

    def fail(self, username: str) -> None:
        now = self.now()
        if len(self.failures) + len(self.locked_until) > 1000:
            self._prune(now)
        recent = [t for t in self.failures.get(username, []) if now - t < LOCK_WINDOW]
        recent.append(now)
        if len(recent) >= LOCK_AFTER:
            self.locked_until[username] = now + LOCK_WINDOW
            recent = []
        self.failures[username] = recent

    def succeed(self, username: str) -> None:
        self.failures.pop(username, None)
        self.locked_until.pop(username, None)
