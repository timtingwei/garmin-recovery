"""全局配置（.env）。账号信息存在数据库的 garmin_account 表里。"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

DEFAULT_DB_PATH = "data/garmin.db"


def db_path() -> Path:
    load_dotenv()
    path = Path(os.getenv("GARMIN_DB_PATH", DEFAULT_DB_PATH)).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    return path
