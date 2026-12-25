"""饮食记录、常用食物、手动体重、减重目标。全部按 account_id 隔离；手动数据放在独立的表里，
ingest 的 rebuild 和范围删除不会动它们（docs/specs/nutrition-weight.md「已决定的问题」第 4 条）。"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from typing import Any

from garmin_recovery.storage.db import Store

MEALS = ("breakfast", "lunch", "dinner", "snack")
DEFAULT_WEEKLY_RATE = 0.5
DEFAULT_EAT_BACK_PCT = 50
EAT_BACK_CHOICES = (0, 25, 50, 75, 100)
MAX_COMBOS = 30

SCHEMA = """
CREATE TABLE IF NOT EXISTS food_item (
    id INTEGER PRIMARY KEY, account_id INTEGER NOT NULL, name TEXT NOT NULL,
    kcal_per_serving REAL NOT NULL, serving_desc TEXT, protein_g REAL, fat_g REAL, carbs_g REAL,
    use_count INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS food_log (
    id INTEGER PRIMARY KEY, account_id INTEGER NOT NULL, day TEXT NOT NULL, meal TEXT NOT NULL,
    food_item_id INTEGER, name TEXT NOT NULL, servings REAL NOT NULL, kcal REAL NOT NULL,
    protein_g REAL, fat_g REAL, carbs_g REAL, created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS food_log_day ON food_log (account_id, day);
CREATE TABLE IF NOT EXISTS food_combo (
    id INTEGER PRIMARY KEY, account_id INTEGER NOT NULL, name TEXT NOT NULL,
    items TEXT NOT NULL, use_count INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS food_day (
    account_id INTEGER NOT NULL, day TEXT NOT NULL, incomplete INTEGER NOT NULL,
    PRIMARY KEY (account_id, day));
CREATE TABLE IF NOT EXISTS manual_weigh_in (
    id INTEGER PRIMARY KEY, account_id INTEGER NOT NULL, ts_utc TEXT NOT NULL,
    weight_kg REAL NOT NULL, body_fat_pct REAL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS weight_goal (
    account_id INTEGER PRIMARY KEY, target_kg REAL, weekly_rate_kg REAL NOT NULL, start_day TEXT,
    eat_back_pct INTEGER NOT NULL DEFAULT 50);
CREATE TABLE IF NOT EXISTS day_finish (
    account_id INTEGER NOT NULL, day TEXT NOT NULL, intake_kcal REAL NOT NULL,
    budget_raw_kcal REAL, projected_burn REAL, target_deficit REAL NOT NULL,
    met INTEGER NOT NULL, finished_at TEXT NOT NULL, PRIMARY KEY (account_id, day));
"""
FINISH_COLS = ("intake_kcal", "budget_raw_kcal", "projected_burn", "target_deficit", "finished_at")
LOG_COLS = (
    "id",
    "day",
    "meal",
    "name",
    "kcal",
    "servings",
    "food_item_id",
    "protein_g",
    "fat_g",
    "carbs_g",
)
ITEM_COLS = (
    "id",
    "name",
    "kcal_per_serving",
    "serving_desc",
    "use_count",
    "protein_g",
    "fat_g",
    "carbs_g",
)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _day(d: date | str) -> str:
    return d.isoformat() if isinstance(d, date) else date.fromisoformat(d).isoformat()


class _Unset:
    """update_weight 里"没传 body_fat_pct"的标记（None 表示清空）。"""


UNSET = _Unset()


class NutritionStore:
    def __init__(self, store: Store) -> None:
        self.db = store.db
        self.db.executescript(SCHEMA)
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(weight_goal)")}
        if "eat_back_pct" not in cols:  # 旧库升级（deficit-health PR A）
            with self.db:
                self.db.execute(
                    "ALTER TABLE weight_goal ADD COLUMN eat_back_pct INTEGER NOT NULL DEFAULT 50"
                )

    # ------------------------------------------------------------ 饮食记录
    def add_log(
        self,
        account_id: int,
        day: date | str,
        meal: str,
        name: str,
        kcal: float,
        servings: float = 1.0,
        *,
        food_item_id: int | None = None,
        protein_g: float | None = None,
        fat_g: float | None = None,
        carbs_g: float | None = None,
    ) -> int:
        """kcal 是这条记录的总卡路里（快照）。带 food_item_id 时该常用食物 use_count + 1。"""
        if meal not in MEALS:
            raise ValueError(f"invalid meal {meal!r}")
        with self.db:
            if food_item_id is not None:
                self.item(account_id, food_item_id)  # 不属于该账号 → KeyError
                self.db.execute(
                    "UPDATE food_item SET use_count = use_count + 1 "
                    "WHERE id = ? AND account_id = ?",
                    (food_item_id, account_id),
                )
            cur = self.db.execute(
                "INSERT INTO food_log (account_id, day, meal, food_item_id, name, servings, kcal, "
                "protein_g, fat_g, carbs_g, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (account_id, _day(day), meal, food_item_id, name, servings, kcal,
                 protein_g, fat_g, carbs_g, _now()),
            )  # fmt: skip
            self._unfinish(account_id, day)
        assert cur.lastrowid is not None
        return cur.lastrowid

    def log(self, account_id: int, log_id: int) -> dict[str, Any]:
        row = self.db.execute(
            f"SELECT {', '.join(LOG_COLS)} FROM food_log WHERE id = ? AND account_id = ?",  # noqa: S608
            (log_id, account_id),
        ).fetchone()
        if row is None:
            raise KeyError(log_id)
        return dict(row)

    def update_log(self, account_id: int, log_id: int, **changes: Any) -> dict[str, Any]:
        """可改 meal、kcal、servings、name、营养素。
        只改 servings 时 kcal 按比例换算（缺口决议 6）。"""
        cur = self.log(account_id, log_id)
        allowed = {"meal", "kcal", "servings", "name", "protein_g", "fat_g", "carbs_g"}
        bad = set(changes) - allowed
        if bad:
            raise ValueError(f"cannot change {sorted(bad)}")
        if "meal" in changes and changes["meal"] not in MEALS:
            raise ValueError("invalid meal")
        if "servings" in changes and "kcal" not in changes and cur["servings"]:
            changes["kcal"] = cur["kcal"] / cur["servings"] * changes["servings"]
        if changes:
            with self.db:
                self.db.execute(
                    f"UPDATE food_log SET {', '.join(f'{k} = ?' for k in changes)} "  # noqa: S608
                    "WHERE id = ? AND account_id = ?",
                    (*changes.values(), log_id, account_id),
                )
                self._unfinish(account_id, cur["day"])
        return self.log(account_id, log_id)

    def delete_log(self, account_id: int, log_id: int) -> None:
        day = self.log(account_id, log_id)["day"]
        with self.db:
            self.db.execute(
                "DELETE FROM food_log WHERE id = ? AND account_id = ?", (log_id, account_id)
            )
            self._unfinish(account_id, day)

    def logs(self, account_id: int, day: date | str) -> list[dict[str, Any]]:
        rows = self.db.execute(
            f"SELECT {', '.join(LOG_COLS)} FROM food_log "  # noqa: S608
            "WHERE account_id = ? AND day = ? ORDER BY id",
            (account_id, _day(day)),
        ).fetchall()
        return [dict(r) for r in rows]

    def logs_between(self, account_id: int, start: date, end: date) -> list[dict[str, Any]]:
        rows = self.db.execute(
            f"SELECT {', '.join(LOG_COLS)} FROM food_log "  # noqa: S608
            "WHERE account_id = ? AND day >= ? AND day <= ?",
            (account_id, start.isoformat(), end.isoformat()),
        ).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------ 常用食物
    def add_item(
        self,
        account_id: int,
        name: str,
        kcal_per_serving: float,
        serving_desc: str | None = None,
        *,
        protein_g: float | None = None,
        fat_g: float | None = None,
        carbs_g: float | None = None,
        use_count: int = 0,
    ) -> int:
        with self.db:
            cur = self.db.execute(
                "INSERT INTO food_item (account_id, name, kcal_per_serving, serving_desc, "
                "protein_g, fat_g, carbs_g, use_count, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (account_id, name, kcal_per_serving, serving_desc, protein_g, fat_g, carbs_g,
                 use_count, _now()),
            )  # fmt: skip
        assert cur.lastrowid is not None
        return cur.lastrowid

    def item(self, account_id: int, item_id: int) -> dict[str, Any]:
        row = self.db.execute(
            f"SELECT {', '.join(ITEM_COLS)} FROM food_item WHERE id = ? AND account_id = ?",  # noqa: S608
            (item_id, account_id),
        ).fetchone()
        if row is None:
            raise KeyError(item_id)
        return dict(row)

    def items(self, account_id: int) -> list[dict[str, Any]]:
        rows = self.db.execute(
            f"SELECT {', '.join(ITEM_COLS)} FROM food_item WHERE account_id = ? "  # noqa: S608
            "ORDER BY use_count DESC, id",
            (account_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    def delete_item(self, account_id: int, item_id: int) -> None:
        self.item(account_id, item_id)
        with self.db:
            self.db.execute(
                "DELETE FROM food_item WHERE id = ? AND account_id = ?", (item_id, account_id)
            )

    # ------------------------------------------------------------ 常用组合（food-photo PR A）
    def _combo(self, row: Any) -> dict[str, Any]:
        items = json.loads(row["items"])
        return {
            "id": row["id"],
            "name": row["name"],
            "items": items,
            "kcal": sum(float(i["kcal"]) for i in items),
            "use_count": row["use_count"],
        }

    def combos(self, account_id: int) -> list[dict[str, Any]]:
        """该账号的常用组合，按使用次数（多的在前）、id 排序。"""
        rows = self.db.execute(
            "SELECT * FROM food_combo WHERE account_id = ? ORDER BY use_count DESC, id",
            (account_id,),
        ).fetchall()
        return [self._combo(r) for r in rows]

    def combo(self, account_id: int, combo_id: int) -> dict[str, Any]:
        row = self.db.execute(
            "SELECT * FROM food_combo WHERE id = ? AND account_id = ?", (combo_id, account_id)
        ).fetchone()
        if row is None:
            raise KeyError(combo_id)
        return self._combo(row)

    def add_combo(self, account_id: int, name: str, items: list[dict[str, Any]]) -> int:
        """新建组合。items = [{name, kcal}]；超过 30 个时抛 OverflowError（校验在 API 层）。"""
        count = self.db.execute(
            "SELECT COUNT(*) FROM food_combo WHERE account_id = ?", (account_id,)
        ).fetchone()[0]
        if count >= MAX_COMBOS:
            raise OverflowError("too many combos")
        clean = [{"name": str(i["name"]), "kcal": float(i["kcal"])} for i in items]
        with self.db:
            cur = self.db.execute(
                "INSERT INTO food_combo (account_id, name, items, created_at) VALUES (?, ?, ?, ?)",
                (account_id, name, json.dumps(clean, ensure_ascii=False), _now()),
            )
        assert cur.lastrowid is not None
        return cur.lastrowid

    def delete_combo(self, account_id: int, combo_id: int) -> None:
        """删除组合；已记录的饮食不受影响。不属于该账号 → KeyError。"""
        self.combo(account_id, combo_id)
        with self.db:
            self.db.execute(
                "DELETE FROM food_combo WHERE id = ? AND account_id = ?", (combo_id, account_id)
            )

    def log_combo(self, account_id: int, combo_id: int, day: date | str, meal: str) -> list[int]:
        """把组合里每样食物各记一条 food_log（servings = 1），use_count + 1，返回新记录的 id。"""
        combo = self.combo(account_id, combo_id)
        if meal not in MEALS:
            raise ValueError(f"invalid meal {meal!r}")
        ids = [
            self.add_log(account_id, day, meal, i["name"], float(i["kcal"])) for i in combo["items"]
        ]
        with self.db:
            self.db.execute(
                "UPDATE food_combo SET use_count = use_count + 1 WHERE id = ? AND account_id = ?",
                (combo_id, account_id),
            )
        return ids

    # ------------------------------------------------------------ "这天没记全"
    def set_incomplete(self, account_id: int, day: date | str, incomplete: bool) -> None:
        with self.db:
            self.db.execute(
                "INSERT INTO food_day (account_id, day, incomplete) VALUES (?, ?, ?) "
                "ON CONFLICT (account_id, day) DO UPDATE SET incomplete = excluded.incomplete",
                (account_id, _day(day), int(incomplete)),
            )
            self._unfinish(account_id, day)

    def incomplete_days(self, account_id: int) -> set[str]:
        rows = self.db.execute(
            "SELECT day FROM food_day WHERE account_id = ? AND incomplete = 1", (account_id,)
        ).fetchall()
        return {r["day"] for r in rows}

    # ---------------------------------------------------- "今天吃完了"锁定（deficit-unify 3.1）
    def finish_day(
        self,
        account_id: int,
        day: date | str,
        *,
        intake_kcal: float,
        budget_raw_kcal: float | None,
        projected_burn: float | None,
        target_deficit: float,
        met: bool,
    ) -> None:
        """写入（同一天覆盖）某天的锁定：点"今天吃完了"时的已吃、原始额度 Q₀、Ĉ、D 和是否达成。"""
        with self.db:
            self.db.execute(
                "INSERT INTO day_finish (account_id, day, intake_kcal, budget_raw_kcal, "
                "projected_burn, target_deficit, met, finished_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (account_id, day) DO UPDATE SET intake_kcal = excluded.intake_kcal, "
                "budget_raw_kcal = excluded.budget_raw_kcal, "
                "projected_burn = excluded.projected_burn, "
                "target_deficit = excluded.target_deficit, met = excluded.met, "
                "finished_at = excluded.finished_at",
                (account_id, _day(day), intake_kcal, budget_raw_kcal, projected_burn,
                 target_deficit, int(met), _now()),
            )  # fmt: skip

    def unfinish_day(self, account_id: int, day: date | str) -> None:
        with self.db:
            self._unfinish(account_id, day)

    def _unfinish(self, account_id: int, day: date | str) -> None:
        """删除某天的锁定（调用方负责事务）：饮食记录或"没记全"变了，锁定作废。"""
        self.db.execute(
            "DELETE FROM day_finish WHERE account_id = ? AND day = ?", (account_id, _day(day))
        )

    @staticmethod
    def _finish(row: Any) -> dict[str, Any]:
        return {"met": bool(row["met"]), **{k: row[k] for k in FINISH_COLS}}

    def finish_of(self, account_id: int, day: date | str) -> dict[str, Any] | None:
        row = self.db.execute(
            "SELECT * FROM day_finish WHERE account_id = ? AND day = ?", (account_id, _day(day))
        ).fetchone()
        return None if row is None else self._finish(row)

    def finishes_between(
        self, account_id: int, start: date, end: date
    ) -> dict[str, dict[str, Any]]:
        """[start, end]（含两端）内的锁定，键为 ISO 日期。"""
        rows = self.db.execute(
            "SELECT * FROM day_finish WHERE account_id = ? AND day >= ? AND day <= ?",
            (account_id, start.isoformat(), end.isoformat()),
        ).fetchall()
        return {r["day"]: self._finish(r) for r in rows}

    # ------------------------------------------------------------ 体重、目标
    def add_weight(
        self, account_id: int, ts_utc: str, weight_kg: float, body_fat_pct: float | None = None
    ) -> int:
        with self.db:
            cur = self.db.execute(
                "INSERT INTO manual_weigh_in "
                "(account_id, ts_utc, weight_kg, body_fat_pct, created_at) VALUES (?, ?, ?, ?, ?)",
                (account_id, ts_utc, weight_kg, body_fat_pct, _now()),
            )
        assert cur.lastrowid is not None
        return cur.lastrowid

    def manual_weights(self, account_id: int) -> list[dict[str, Any]]:
        rows = self.db.execute(
            "SELECT id, ts_utc, weight_kg, body_fat_pct FROM manual_weigh_in WHERE account_id = ?",
            (account_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    def manual_weight(self, account_id: int, weight_id: int) -> dict[str, Any]:
        """一条手动称重；不存在或不属于该账号 → KeyError。"""
        row = self.db.execute(
            "SELECT id, ts_utc, weight_kg, body_fat_pct FROM manual_weigh_in "
            "WHERE id = ? AND account_id = ?",
            (weight_id, account_id),
        ).fetchone()
        if row is None:
            raise KeyError(weight_id)
        return dict(row)

    def update_weight(
        self,
        account_id: int,
        weight_id: int,
        *,
        weight_kg: float | None = None,
        body_fat_pct: float | None | _Unset = UNSET,
        ts_utc: str | None = None,
    ) -> dict[str, Any]:
        """修改手动称重，未传的字段不变（body_fat_pct 可显式设为 None）。
        不存在或不属于该账号 → KeyError。返回修改后的记录。"""
        cur = self.manual_weight(account_id, weight_id)
        fat = cur["body_fat_pct"] if isinstance(body_fat_pct, _Unset) else body_fat_pct
        new = {
            "weight_kg": cur["weight_kg"] if weight_kg is None else weight_kg,
            "body_fat_pct": fat,
            "ts_utc": cur["ts_utc"] if ts_utc is None else ts_utc,
        }
        with self.db:
            self.db.execute(
                "UPDATE manual_weigh_in SET weight_kg = ?, body_fat_pct = ?, ts_utc = ? "
                "WHERE id = ? AND account_id = ?",
                (new["weight_kg"], new["body_fat_pct"], new["ts_utc"], weight_id, account_id),
            )
        return self.manual_weight(account_id, weight_id)

    def delete_weight(self, account_id: int, weight_id: int) -> None:
        """删除手动称重；不存在或不属于该账号 → KeyError。"""
        self.manual_weight(account_id, weight_id)
        with self.db:
            self.db.execute(
                "DELETE FROM manual_weigh_in WHERE id = ? AND account_id = ?",
                (weight_id, account_id),
            )

    def get_goal(self, account_id: int) -> dict[str, Any]:
        row = self.db.execute(
            "SELECT target_kg, weekly_rate_kg, eat_back_pct FROM weight_goal WHERE account_id = ?",
            (account_id,),
        ).fetchone()
        if row:
            return dict(row)
        return {
            "target_kg": None,
            "weekly_rate_kg": DEFAULT_WEEKLY_RATE,
            "eat_back_pct": DEFAULT_EAT_BACK_PCT,
        }

    def set_goal(
        self,
        account_id: int,
        target_kg: float | None,
        weekly_rate_kg: float,
        eat_back_pct: int | None = None,
    ) -> None:
        """保存减重目标。eat_back_pct 为 None 时不修改（新建时为 50）。"""
        if eat_back_pct is not None and eat_back_pct not in EAT_BACK_CHOICES:
            raise ValueError("eat_back_pct must be one of 0, 25, 50, 75, 100")
        with self.db:
            self.db.execute(
                "INSERT INTO weight_goal (account_id, target_kg, weekly_rate_kg, start_day, "
                "eat_back_pct) VALUES (?, ?, ?, ?, ?) ON CONFLICT (account_id) DO UPDATE SET "
                "target_kg = excluded.target_kg, weekly_rate_kg = excluded.weekly_rate_kg, "
                "eat_back_pct = COALESCE(?, weight_goal.eat_back_pct)",
                (account_id, target_kg, weekly_rate_kg, date.today().isoformat(),
                 DEFAULT_EAT_BACK_PCT if eat_back_pct is None else eat_back_pct, eat_back_pct),
            )  # fmt: skip
