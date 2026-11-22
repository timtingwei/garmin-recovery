"""网页绑定 Garmin 用的登录客户端（docs/specs/web-followup-2.md「PR B 实现约定」）。

- 密码只在内存里用于登录，不写数据库、日志、文件；只保存 token
- 错误只用固定代码（LoginError.code），不透传 Garmin 的原始消息
- garminconnect 只在真实客户端里延迟导入，测试用假的实现，不访问网络
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol

from garmin_recovery.ingest.source import AuthExpired

log = logging.getLogger(__name__)
LoginCode = Literal["invalid_credentials", "mfa_failed", "garmin_unavailable"]


@dataclass(frozen=True)
class GarminIdentity:
    user_id: str  # Garmin 用户资料（get_user_profile）里的 id，转成字符串
    display_name: str | None  # Garmin 昵称（full_name，空时用 display_name）
    devices: list[str] = field(default_factory=list)  # 设备名称（productDisplayName）


class LoginError(Exception):
    """登录失败。异常消息只放 code，不带 Garmin 原始消息。"""

    def __init__(self, code: LoginCode) -> None:
        super().__init__(code)
        self.code: str = code


class GarminLogin(Protocol):
    def login(self, region: str, username: str, password: str, tokenstore: str) -> object | None:
        """None：登录完成，token 已写入 tokenstore；非 None：需要验证码，返回暂存的登录状态。"""
        ...

    def resume(self, region: str, mfa_state: object, code: str, tokenstore: str) -> None:
        """用验证码完成登录并写 token；验证码错误抛 LoginError("mfa_failed")。"""
        ...

    def identity(self, region: str, tokenstore: str) -> GarminIdentity:
        """用 tokenstore 里的 token 读取资料；token 无效抛 AuthExpired。"""
        ...


def _devices(raw: Any) -> list[str]:
    if not isinstance(raw, list):
        return []
    names = [d.get("productDisplayName") for d in raw if isinstance(d, dict)]
    return [str(n) for n in names if n]


class GarminConnectLogin:
    """基于 python-garminconnect（return_on_mfa=True / resume_login）的真实实现。"""

    def _map(self, e: Exception, *, mfa: bool = False) -> LoginError:
        from garminconnect import (
            GarminConnectAuthenticationError,
            GarminConnectTooManyRequestsError,
        )

        # 只记录异常类型，不记录消息（可能带凭据）
        log.warning("garmin login failed: %s", type(e).__name__)
        if isinstance(e, GarminConnectTooManyRequestsError):
            return LoginError("garmin_unavailable")
        if isinstance(e, GarminConnectAuthenticationError):
            return LoginError("mfa_failed" if mfa else "invalid_credentials")
        return LoginError("garmin_unavailable")

    def login(self, region: str, username: str, password: str, tokenstore: str) -> object | None:
        from garminconnect import Garmin

        api = Garmin(username, password, is_cn=(region == "cn"), return_on_mfa=True)
        try:
            status, state = api.login()
            if status == "needs_mfa":
                return (api, state)
            Path(tokenstore).mkdir(parents=True, exist_ok=True)
            api.client.dump(tokenstore)
        except Exception as e:  # noqa: BLE001
            raise self._map(e) from None
        finally:
            api.password = None
        return None

    def resume(self, region: str, mfa_state: object, code: str, tokenstore: str) -> None:
        if not isinstance(mfa_state, tuple) or len(mfa_state) != 2:
            raise LoginError("mfa_failed")
        api: Any = mfa_state[0]
        state: Any = mfa_state[1]
        try:
            api.resume_login(state, code)
            Path(tokenstore).mkdir(parents=True, exist_ok=True)
            api.client.dump(tokenstore)
        except Exception as e:  # noqa: BLE001
            raise self._map(e, mfa=True) from None

    def identity(self, region: str, tokenstore: str) -> GarminIdentity:
        from garminconnect import Garmin, GarminConnectAuthenticationError

        api = Garmin(is_cn=(region == "cn"))
        try:
            api.login(tokenstore)
            profile = api.get_user_profile()
            devices = api.get_devices()
        except GarminConnectAuthenticationError:
            raise AuthExpired("token missing or expired") from None
        except Exception as e:  # noqa: BLE001
            log.warning("garmin identity failed: %s", type(e).__name__)
            raise LoginError("garmin_unavailable") from None
        uid = profile.get("id") if isinstance(profile, dict) else None
        if uid is None:
            raise AuthExpired("profile without id")
        name = api.get_full_name() or api.display_name or None
        return GarminIdentity(user_id=str(uid), display_name=name, devices=_devices(devices))
