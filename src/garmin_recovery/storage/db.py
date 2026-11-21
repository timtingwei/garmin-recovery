"""SQLite 存储。每张数据表的主键第一列都是 account_id，所有读写接口都必须传 account_id。"""

from __future__ import annotations

import dataclasses
import json
import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from garmin_recovery.ingest import parse
from garmin_recovery.ingest.garmin_login import GarminIdentity
from garmin_recovery.ingest.source import DAILY_KINDS

SCHEMA = """
CREATE TABLE IF NOT EXISTS garmin_account (
    id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL, region TEXT NOT NULL,
    timezone TEXT NOT NULL, tokenstore TEXT, created_at TEXT NOT NULL,
    garmin_user_id TEXT, garmin_display_name TEXT, garmin_devices TEXT, bound_at TEXT);
CREATE TABLE IF NOT EXISTS raw_payload (
    account_id INTEGER NOT NULL, kind TEXT NOT NULL, key TEXT NOT NULL,
    json TEXT NOT NULL, fetched_at TEXT NOT NULL, PRIMARY KEY (account_id, kind, key));
CREATE TABLE IF NOT EXISTS daily_hrv (
    account_id INTEGER NOT NULL, day TEXT NOT NULL, last_night_avg REAL, weekly_avg REAL,
    status TEXT, baseline_low REAL, baseline_high REAL, PRIMARY KEY (account_id, day));
CREATE TABLE IF NOT EXISTS daily_sleep (
    account_id INTEGER NOT NULL, day TEXT NOT NULL, start_utc TEXT, end_utc TEXT,
    total_s INTEGER, deep_s INTEGER, light_s INTEGER, rem_s INTEGER, awake_s INTEGER,
    score INTEGER, avg_resp REAL, PRIMARY KEY (account_id, day));
CREATE TABLE IF NOT EXISTS daily_stats (
    account_id INTEGER NOT NULL, day TEXT NOT NULL, resting_hr INTEGER, avg_stress INTEGER,
    body_battery_max INTEGER, body_battery_min INTEGER, steps INTEGER, total_kcal INTEGER,
    active_kcal INTEGER, bmr_kcal INTEGER, PRIMARY KEY (account_id, day));
CREATE TABLE IF NOT EXISTS daily_nutrition (
    account_id INTEGER NOT NULL, day TEXT NOT NULL, intake_kcal INTEGER, protein_g REAL,
    fat_g REAL, carbs_g REAL, source TEXT, PRIMARY KEY (account_id, day));
CREATE TABLE IF NOT EXISTS weigh_in (
    account_id INTEGER NOT NULL, ts_utc TEXT NOT NULL, weight_kg REAL, body_fat_pct REAL,
    source TEXT, PRIMARY KEY (account_id, ts_utc));
CREATE TABLE IF NOT EXISTS hr_sample (
    account_id INTEGER NOT NULL, ts_utc TEXT NOT NULL, bpm INTEGER NOT NULL,
    PRIMARY KEY (account_id, ts_utc));
CREATE TABLE IF NOT EXISTS activity (
    account_id INTEGER NOT NULL, id TEXT NOT NULL, day TEXT NOT NULL, type TEXT,
    start_utc TEXT NOT NULL, duration_s REAL, avg_hr INTEGER, max_hr INTEGER, kcal INTEGER,
    aerobic_te REAL, anaerobic_te REAL, device_id TEXT, PRIMARY KEY (account_id, id));
CREATE TABLE IF NOT EXISTS activity_hr_zone (
    account_id INTEGER NOT NULL, activity_id TEXT NOT NULL, zone INTEGER NOT NULL,
    seconds REAL, low_bpm INTEGER, PRIMARY KEY (account_id, activity_id, zone));
CREATE TABLE IF NOT EXISTS profile (
    account_id INTEGER PRIMARY KEY, sex TEXT, birth_year INTEGER, height_cm REAL,
    max_hr INTEGER, updated_at TEXT);
CREATE TABLE IF NOT EXISTS sync_log (
    id INTEGER PRIMARY KEY, account_id INTEGER NOT NULL, started_at TEXT, finished_at TEXT,
    days_ok INTEGER, days_failed INTEGER, error TEXT);
"""

ROW_TABLE: dict[type, str] = {
    parse.HrvRow: "daily_hrv",
    parse.SleepRow: "daily_sleep",
    parse.StatsRow: "daily_stats",
    parse.HrSample: "hr_sample",
    parse.ActivityRow: "activity",
    parse.HrZoneRow: "activity_hr_zone",
    parse.WeighInRow: "weigh_in",
    parse.ProfileRow: "profile",
}
DATA_TABLES = (
    "daily_hrv", "daily_sleep", "daily_stats", "daily_nutrition", "weigh_in",
    "hr_sample", "activity", "activity_hr_zone", "profile",
)  # fmt: skip
GARMIN_ACCOUNT_NEW_COLS = ("garmin_user_id", "garmin_display_name", "garmin_devices", "bound_at")
QUERYABLE = (*DATA_TABLES, "sync_log")
DAY_TABLES = {"daily_hrv", "daily_sleep", "daily_stats", "daily_nutrition", "activity"}
PK_COLS: dict[str, tuple[str, ...]] = {
    "daily_hrv": ("day",),
    "daily_sleep": ("day",),
    "daily_stats": ("day",),
    "hr_sample": ("ts_utc",),
    "activity": ("id",),
    "activity_hr_zone": ("activity_id", "zone"),
    "weigh_in": ("ts_utc",),
    "profile": (),  # 每个账号一行
}


def _now() -> str:
    return datetime.now(UTC).strftime(parse.UTC_FMT)


RANGE_KINDS = {"activities", "weigh_ins"}


def _range_bounds(kind: str, key: str) -> tuple[date, date] | None:
    """范围型原始数据的 key 是 "<开始日期>_<结束日期>"，返回 (开始, 结束)。"""
    if kind not in RANGE_KINDS:
        return None
    try:
        s, e = key.split("_", 1)
        return date.fromisoformat(s), date.fromisoformat(e)
    except ValueError:
        return None


def _sql_value(v: Any) -> Any:
    return v.isoformat() if isinstance(v, date) else v


@dataclass(frozen=True)
class Account:
    id: int
    name: str
    region: str
    timezone: str
    tokenstore: str | None
    garmin_user_id: str | None = None
    garmin_display_name: str | None = None
    garmin_devices: list[str] = field(default_factory=list)
    bound_at: str | None = None


def rows_from_raw(kind: str, key: str, payload: Any, tz: str) -> list[parse.Row]:
    """把一条原始数据解析成结构化行（rebuild 和同步共用，保证两条路径结果一致）。"""
    rows: list[parse.Row | None] = []
    if kind in DAILY_KINDS:
        day = date.fromisoformat(key)
        if kind == "hrv":
            rows.append(parse.parse_hrv(day, payload))
        elif kind == "sleep":
            rows.append(parse.parse_sleep(day, payload))
        elif kind == "stats":
            rows.append(parse.parse_stats(day, payload))
        elif kind == "heart_rates":
            rows.extend(parse.parse_heart_rates(payload))
        # nutrition：本期只存原始 JSON，不解析
    elif kind == "activities":
        rows.extend(parse.parse_activities(payload, tz))
    elif kind == "activity_hr_zones":
        rows.extend(parse.parse_hr_zones(key, payload))
    elif kind == "weigh_ins":
        rows.extend(parse.parse_weigh_ins(payload))
    elif kind == "profile":
        rows.append(parse.parse_profile(payload))
    return [r for r in rows if r is not None]


class Store:
    def __init__(self, path: str | Path) -> None:
        # Web 服务在事件循环线程里串行访问；连接可能在别的线程创建（例如测试、CLI）
        self.db = sqlite3.connect(str(path), check_same_thread=False, timeout=30)
        self.db.row_factory = sqlite3.Row
        # 网页、定时同步、手动同步、终端命令会同时访问：WAL 允许读写并发，写入冲突时最多等 30 秒
        self.db.execute("PRAGMA busy_timeout=30000")
        if str(path) != ":memory:":
            self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.executescript(SCHEMA)
        self._migrate()
        self._last_fetch: datetime | None = None
        self._tx_depth = 0

    @contextmanager
    def _tx(self) -> Iterator[None]:
        """写事务：在 transaction() 里时不单独提交，由外层统一提交。"""
        if self._tx_depth:
            yield
            return
        with self.db:
            yield

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """把多次写入合并为一个事务（批量导入用，大幅减少机械硬盘上的提交次数）。"""
        if self._tx_depth:
            self._tx_depth += 1
            try:
                yield
            finally:
                self._tx_depth -= 1
            return
        self._tx_depth = 1
        try:
            with self.db:
                yield
        finally:
            self._tx_depth = 0

    def _fetch_ts(self) -> str:
        """raw_payload.fetched_at：微秒精度，并且在本连接内严格递增，保证"后抓取的胜出"。"""
        now = datetime.now(UTC)
        if self._last_fetch is not None and now <= self._last_fetch:
            now = self._last_fetch + timedelta(microseconds=1)
        self._last_fetch = now
        return now.isoformat(timespec="microseconds")

    def _migrate(self) -> None:
        """旧数据库自动加列（PR B）。终端时代已有的账号视为已绑定：bound_at = created_at。"""
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(garmin_account)")}
        if "bound_at" in cols:
            return
        with self.db:
            for col in GARMIN_ACCOUNT_NEW_COLS:
                if col not in cols:
                    self.db.execute(f"ALTER TABLE garmin_account ADD COLUMN {col} TEXT")
            self.db.execute("UPDATE garmin_account SET bound_at = created_at")

    # ------------------------------------------------------------ 账号

    def add_account(
        self, name: str, region: str, timezone: str, tokenstore: str | None = None
    ) -> int:
        if region not in ("cn", "global"):
            raise ValueError("region must be 'cn' or 'global'")
        with self._tx():
            cur = self.db.execute(
                "INSERT INTO garmin_account (name, region, timezone, tokenstore, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (name, region, timezone, tokenstore, _now()),
            )
        assert cur.lastrowid is not None
        return cur.lastrowid

    def _account(self, row: sqlite3.Row) -> Account:
        devices = json.loads(row["garmin_devices"]) if row["garmin_devices"] else []
        return Account(
            row["id"], row["name"], row["region"], row["timezone"], row["tokenstore"],
            garmin_user_id=row["garmin_user_id"], garmin_display_name=row["garmin_display_name"],
            garmin_devices=[str(d) for d in devices], bound_at=row["bound_at"],
        )  # fmt: skip

    def set_garmin_identity(self, account_id: int, identity: GarminIdentity, bound_at: str) -> None:
        """保存 Garmin 身份（GarminIdentity：user_id、display_name、devices）并标记为已绑定。"""
        with self._tx():
            self.db.execute(
                "UPDATE garmin_account SET garmin_user_id = ?, garmin_display_name = ?, "
                "garmin_devices = ?, bound_at = ? WHERE id = ?",
                (str(identity.user_id), identity.display_name,
                 json.dumps(list(identity.devices), ensure_ascii=False), bound_at, account_id),
            )  # fmt: skip

    def set_region(self, account_id: int, region: str) -> None:
        if region not in ("cn", "global"):
            raise ValueError("region must be 'cn' or 'global'")
        with self._tx():
            self.db.execute(
                "UPDATE garmin_account SET region = ? WHERE id = ?", (region, account_id)
            )

    def account_with_garmin_user(self, garmin_user_id: str) -> int | None:
        row = self.db.execute(
            "SELECT id FROM garmin_account WHERE garmin_user_id = ? ORDER BY id LIMIT 1",
            (garmin_user_id,),
        ).fetchone()
        return None if row is None else int(row["id"])

    def has_data(self, account_id: int) -> bool:
        """该账号在 raw_payload 或任何数据表里有行。"""
        for table in ("raw_payload", *DATA_TABLES):
            row = self.db.execute(
                f"SELECT 1 FROM {table} WHERE account_id = ? LIMIT 1",  # noqa: S608
                (account_id,),
            ).fetchone()
            if row is not None:
                return True
        return False

    def raw_garmin_user_id(self, account_id: int) -> str | None:
        """从已保存的原始资料（kind=profile，key=latest）的 id 读取 Garmin 用户 ID；
        没有、或不是正整数时返回 None。devices 原始数据里没有用户 ID，不使用。"""
        row = self.db.execute(
            "SELECT json FROM raw_payload WHERE account_id = ? AND kind = 'profile' "
            "AND key = 'latest'",
            (account_id,),
        ).fetchone()
        if row is None:
            return None
        payload = json.loads(row["json"])
        uid = payload.get("id") if isinstance(payload, dict) else None
        if isinstance(uid, bool) or not isinstance(uid, int) or uid <= 0:
            return None
        return str(uid)

    def get_account(self, name: str) -> Account | None:
        row = self.db.execute("SELECT * FROM garmin_account WHERE name = ?", (name,)).fetchone()
        return None if row is None else self._account(row)

    def get_account_by_id(self, account_id: int) -> Account | None:
        row = self.db.execute("SELECT * FROM garmin_account WHERE id = ?", (account_id,)).fetchone()
        return None if row is None else self._account(row)

    def list_accounts(self) -> list[Account]:
        rows = self.db.execute("SELECT * FROM garmin_account ORDER BY id").fetchall()
        return [self._account(r) for r in rows]

    # ------------------------------------------------------------ 原始数据

    def save_raw(self, account_id: int, kind: str, key: str, payload: Any) -> None:
        with self._tx():
            self.db.execute(
                "INSERT INTO raw_payload (account_id, kind, key, json, fetched_at) "
                "VALUES (?, ?, ?, ?, ?) ON CONFLICT (account_id, kind, key) "
                "DO UPDATE SET json = excluded.json, fetched_at = excluded.fetched_at",
                (account_id, kind, key, json.dumps(payload, ensure_ascii=False), self._fetch_ts()),
            )

    def apply_raw(self, account_id: int, kind: str, key: str, payload: Any) -> None:
        """保存一条原始数据并更新结构化表：先撤销旧原始数据解析出的行，再写入新行。

        这样 Garmin 修正数据（心率点变成 null、某晚睡眠被删除、运动被删除）后，
        失效的记录不会残留，结果与 rebuild 一致。
        """
        acc = self.get_account_by_id(account_id)
        tz = acc.timezone if acc else "UTC"
        row = self.db.execute(
            "SELECT json FROM raw_payload WHERE account_id = ? AND kind = ? AND key = ?",
            (account_id, kind, key),
        ).fetchone()
        # 范围型数据不按旧主键撤销（会误删已移出范围的记录），由 _apply_parsed 按范围删除
        if row is not None and kind not in RANGE_KINDS:
            self.delete_rows(account_id, rows_from_raw(kind, key, json.loads(row["json"]), tz))
        self.save_raw(account_id, kind, key, payload)
        self._apply_parsed(account_id, kind, key, payload, tz)

    def _apply_parsed(self, account_id: int, kind: str, key: str, payload: Any, tz: str) -> None:
        """写入一条原始数据解析出的行。按日期范围拉取的数据（activities、weigh_ins）
        是该范围的权威版本：先删除本账号在 [s, e]（账号本地日期）内的已有记录。
        在线同步和 rebuild 都走这里，保证两条路径结果一致。"""
        bounds = _range_bounds(kind, key)
        if bounds is not None:
            self._delete_range(account_id, kind, bounds[0], bounds[1], tz)
        self.upsert(account_id, rows_from_raw(kind, key, payload, tz))

    def _delete_range(self, account_id: int, kind: str, start: date, end: date, tz: str) -> None:
        with self._tx():
            if kind == "activities":
                self.db.execute(
                    "DELETE FROM activity WHERE account_id = ? AND day >= ? AND day <= ?",
                    (account_id, start.isoformat(), end.isoformat()),
                )
            elif kind == "weigh_ins":
                zone = ZoneInfo(tz)
                rows = self.db.execute(
                    "SELECT ts_utc FROM weigh_in WHERE account_id = ?", (account_id,)
                ).fetchall()
                for r in rows:
                    ts = datetime.fromisoformat(r["ts_utc"].replace("Z", "+00:00"))
                    if start <= ts.astimezone(zone).date() <= end:
                        self.db.execute(
                            "DELETE FROM weigh_in WHERE account_id = ? AND ts_utc = ?",
                            (account_id, r["ts_utc"]),
                        )

    def iter_raw(self, account_id: int) -> Iterator[tuple[str, str, Any]]:
        """按抓取先后返回原始数据（rebuild 依赖这个顺序：后抓取的胜出）。"""
        cur = self.db.execute(
            "SELECT kind, key, json FROM raw_payload WHERE account_id = ? "
            "ORDER BY fetched_at, kind, key",
            (account_id,),
        )
        for row in cur.fetchall():
            yield row["kind"], row["key"], json.loads(row["json"])

    def has_raw(self, account_id: int, kind: str, key: str) -> bool:
        row = self.db.execute(
            "SELECT 1 FROM raw_payload WHERE account_id = ? AND kind = ? AND key = ?",
            (account_id, kind, key),
        ).fetchone()
        return row is not None

    def latest_day(self, account_id: int) -> date | None:
        marks = ",".join("?" * len(DAILY_KINDS))
        row = self.db.execute(
            f"SELECT MAX(key) FROM raw_payload WHERE account_id = ? AND kind IN ({marks})",  # noqa: S608
            (account_id, *DAILY_KINDS),
        ).fetchone()
        return None if row[0] is None else date.fromisoformat(row[0])

    # ------------------------------------------------------------ 结构化数据

    def upsert(self, account_id: int, rows: Sequence[parse.Row]) -> None:
        with self._tx():
            for r in rows:
                table = ROW_TABLE[type(r)]
                data = {f.name: _sql_value(getattr(r, f.name)) for f in dataclasses.fields(r)}
                cols = ["account_id", *data]
                marks = ",".join("?" * len(cols))
                self.db.execute(
                    f"INSERT OR REPLACE INTO {table} ({','.join(cols)}) VALUES ({marks})",  # noqa: S608
                    (account_id, *data.values()),
                )

    def delete_rows(self, account_id: int, rows: Sequence[parse.Row]) -> None:
        """按各表主键删除这些行（只删本账号的）。"""
        with self._tx():
            for r in rows:
                table = ROW_TABLE[type(r)]
                cols = PK_COLS[table]
                where = "".join(f" AND {c} = ?" for c in cols)
                self.db.execute(
                    f"DELETE FROM {table} WHERE account_id = ?{where}",  # noqa: S608
                    (account_id, *(_sql_value(getattr(r, c)) for c in cols)),
                )

    def query(
        self,
        account_id: int,
        table: str,
        start: date | None = None,
        end: date | None = None,
    ) -> list[dict[str, Any]]:
        if table not in QUERYABLE:
            raise ValueError(f"unknown table {table!r}")
        sql = f"SELECT * FROM {table} WHERE account_id = ?"  # noqa: S608
        params: list[Any] = [account_id]
        if table in DAY_TABLES:
            if start is not None:
                sql += " AND day >= ?"
                params.append(start.isoformat())
            if end is not None:
                sql += " AND day <= ?"
                params.append(end.isoformat())
        order = "day" if table in DAY_TABLES else "rowid"
        rows = self.db.execute(f"{sql} ORDER BY {order}", params).fetchall()
        return [dict(r) for r in rows]

    def query_hr(self, account_id: int, start_utc: str, end_utc: str) -> list[tuple[str, int]]:
        """[start_utc, end_utc) 内的心率点 (ts_utc, bpm)，按时间排序（UTC 字符串）。"""
        rows = self.db.execute(
            "SELECT ts_utc, bpm FROM hr_sample WHERE account_id = ? AND ts_utc >= ? AND ts_utc < ? "
            "ORDER BY ts_utc",
            (account_id, start_utc, end_utc),
        ).fetchall()
        return [(r["ts_utc"], r["bpm"]) for r in rows]

    def log_sync(
        self,
        account_id: int,
        started_at: str,
        finished_at: str,
        days_ok: int,
        days_failed: int,
        error: str | None,
    ) -> None:
        with self._tx():
            self.db.execute(
                "INSERT INTO sync_log (account_id, started_at, finished_at, days_ok, "
                "days_failed, error) VALUES (?, ?, ?, ?, ?, ?)",
                (account_id, started_at, finished_at, days_ok, days_failed, error),
            )

    def rebuild(self, account_id: int) -> None:
        """清空该账号的结构化表，再按抓取先后逐条重放 raw_payload（规则与在线同步相同）。"""
        acc = self.get_account_by_id(account_id)
        tz = acc.timezone if acc else "UTC"
        raws = list(self.iter_raw(account_id))
        with self._tx():
            for table in DATA_TABLES:
                self.db.execute(f"DELETE FROM {table} WHERE account_id = ?", (account_id,))  # noqa: S608
        for kind, key, payload in raws:
            self._apply_parsed(account_id, kind, key, payload, tz)
