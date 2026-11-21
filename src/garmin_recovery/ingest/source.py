"""数据源协议：ingest 层对外的唯一接口。真实实现见 ingest/garmin.py，测试用假实现。"""

from __future__ import annotations

from datetime import date
from typing import Any, Protocol

DAILY_KINDS: tuple[str, ...] = ("hrv", "stats", "sleep", "heart_rates", "nutrition")


class AuthExpired(Exception):
    """token 失效且无法自动续期，需要重新运行 login。"""


class RateLimited(Exception):
    """Garmin 返回 429。"""


class DataSource(Protocol):
    def fetch_daily(self, kind: str, day: date) -> Any:
        """返回某类每日数据的原始 JSON；无数据时返回 None。kind 取自 DAILY_KINDS。"""
        ...

    def fetch_activities(self, start: date, end: date) -> list[dict[str, Any]]: ...

    def fetch_activity_zones(self, activity_id: str) -> Any: ...

    def fetch_weigh_ins(self, start: date, end: date) -> Any: ...

    def fetch_profile(self) -> Any: ...

    def fetch_devices(self) -> Any: ...
