"""数据库每日备份：SQLite 在线备份 API，保留最近 keep 份。"""

from __future__ import annotations

import re
import sqlite3
from datetime import date
from pathlib import Path

NAME = re.compile(r"^garmin-(\d{4}-\d{2}-\d{2})\.db$")


def backup(db_path: Path, dest_dir: Path, today: date, keep: int = 14) -> Path:
    """把 db_path 备份为 dest_dir/garmin-YYYY-MM-DD.db（同一天覆盖）。
    按文件名日期只保留最新的 keep 份；不符合命名规则的文件不动。"""
    dest_dir.mkdir(parents=True, exist_ok=True)
    target = dest_dir / f"garmin-{today.isoformat()}.db"
    tmp = target.with_suffix(".db.tmp")
    src = sqlite3.connect(str(db_path))
    try:
        dst = sqlite3.connect(str(tmp))
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()
    tmp.replace(target)
    dated = sorted(
        (m.group(1), p) for p in dest_dir.iterdir() if (m := NAME.match(p.name)) and p.is_file()
    )
    for _, old in dated[: max(0, len(dated) - keep)]:
        old.unlink()
    return target
