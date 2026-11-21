"""公共 fixture。

验收标准"测试不访问网络"：autouse 的 no_network 把 socket 连接和 DNS 解析全部替换成报错，
任何测试只要尝试联网就会失败。
"""

from __future__ import annotations

import socket
import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).parent))  # 让测试文件可以 `from fakes import ...`


class NetworkAccessError(RuntimeError):
    pass


def _blocked(*args: Any, **kwargs: Any) -> Any:
    raise NetworkAccessError("tests must not access the network")


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(socket.socket, "connect", _blocked)
    monkeypatch.setattr(socket.socket, "connect_ex", _blocked)
    monkeypatch.setattr(socket, "create_connection", _blocked)
    monkeypatch.setattr(socket, "getaddrinfo", _blocked)


@pytest.fixture
def store() -> Any:
    from garmin_recovery.storage.db import Store

    return Store(":memory:")


@pytest.fixture
def account_id(store: Any) -> int:
    return int(store.add_account("me", "cn", "Asia/Shanghai"))
