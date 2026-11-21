"""基于 python-garminconnect 的 DataSource 实现。这是唯一访问网络的模块。

库的异常统一转换成 AuthExpired / RateLimited，并且丢弃原始异常消息（可能带凭据）。
"""

from __future__ import annotations

import getpass
import os
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

from garminconnect import (
    Garmin,
    GarminConnectAuthenticationError,
    GarminConnectConnectionError,
    GarminConnectTooManyRequestsError,
)

from garmin_recovery.ingest.source import AuthExpired, RateLimited


def default_tokenstore(account_name: str) -> str:
    """token 存放目录：设置 GARMIN_TOKEN_DIR 时为 $GARMIN_TOKEN_DIR/<账号名>（容器里放在数据卷），
    否则为 ~/.garminconnect-<账号名>。"""
    token_dir = os.getenv("GARMIN_TOKEN_DIR")
    if token_dir:
        return str(Path(token_dir).expanduser() / account_name)
    return str(Path(f"~/.garminconnect-{account_name}").expanduser())


def _wrap[T](fn: Callable[..., T], *args: Any) -> T | None:
    try:
        return fn(*args)
    except GarminConnectTooManyRequestsError:
        raise RateLimited("429") from None
    except GarminConnectAuthenticationError:
        raise AuthExpired("authentication failed") from None
    except GarminConnectConnectionError as e:
        # 404/204 等：这一类数据当天没有，当成空；其他连接错误交给 sync 记为失败
        status = getattr(getattr(e, "response", None), "status_code", None)
        if status in (204, 404):
            return None
        raise ConnectionError(type(e).__name__) from None


class GarminSource:
    def __init__(self, region: str, tokenstore: str) -> None:
        self.api = Garmin(is_cn=(region == "cn"))
        try:
            self.api.login(tokenstore)
        except Exception:  # noqa: BLE001 - 任何登录失败都提示重新 login，不暴露细节
            raise AuthExpired("token missing or expired") from None

    def fetch_daily(self, kind: str, day: date) -> Any:
        d = day.isoformat()
        fns: dict[str, Callable[[str], Any]] = {
            "hrv": self.api.get_hrv_data,
            "stats": self.api.get_stats,
            "sleep": self.api.get_sleep_data,
            "heart_rates": self.api.get_heart_rates,
            "nutrition": self.api.get_nutrition_daily_food_log,
        }
        return _wrap(fns[kind], d)

    def fetch_activities(self, start: date, end: date) -> list[dict[str, Any]]:
        acts = _wrap(self.api.get_activities_by_date, start.isoformat(), end.isoformat())
        return acts if isinstance(acts, list) else []

    def fetch_activity_zones(self, activity_id: str) -> Any:
        return _wrap(self.api.get_activity_hr_in_timezones, activity_id)

    def fetch_weigh_ins(self, start: date, end: date) -> Any:
        return _wrap(self.api.get_weigh_ins, start.isoformat(), end.isoformat())

    def fetch_profile(self) -> Any:
        return _wrap(self.api.get_user_profile)

    def fetch_devices(self) -> Any:
        return _wrap(self.api.get_devices)


def interactive_login(region: str, tokenstore: str) -> None:
    """交互输入账号密码（支持验证码），只保存 token。密码不落盘、不打印。"""
    email = input("Garmin 账号（邮箱/手机号）: ").strip()
    password = getpass.getpass("密码（不会显示）: ")
    api = Garmin(
        email, password, is_cn=(region == "cn"), prompt_mfa=lambda: input("验证码: ").strip()
    )
    try:
        api.login(tokenstore)
    except Exception:  # noqa: BLE001
        raise AuthExpired("login failed") from None
