"""网页文件不长期缓存的回归测试（fix/static-cache）。

问题：更新镜像后浏览器（Windows、iPhone）一直用缓存里的旧 JS。
约定：首页 "/"、"/static/*"、"/algorithms.html" 的响应带 Cache-Control: no-cache，
浏览器每次重新验证（内容不变时 304）；/api/* 不受影响。这些页面不需要登录。
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from garmin_recovery.storage.db import Store
from garmin_recovery.web.app import create_app

FRONTEND_PATHS = [
    "/",
    "/static/app.js",
    "/static/pages/photo.js",
    "/static/app.css",
    "/algorithms.html",
]


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_app(Store(":memory:")))


@pytest.mark.parametrize("path", FRONTEND_PATHS)
def test_frontend_files_are_no_cache(client: TestClient, path: str) -> None:
    resp = client.get(path)
    assert resp.status_code == 200
    assert resp.headers.get("cache-control") == "no-cache"


def test_static_revalidation_returns_304_with_no_cache(client: TestClient) -> None:
    first = client.get("/static/app.js")
    assert first.status_code == 200
    etag = first.headers.get("etag")
    assert etag, "静态文件应带 ETag，浏览器才能用 If-None-Match 重新验证"

    second = client.get("/static/app.js", headers={"If-None-Match": etag})
    assert second.status_code == 304
    assert second.headers.get("cache-control") == "no-cache"


def test_api_not_affected(client: TestClient) -> None:
    resp = client.get("/api/health")
    assert resp.status_code == 200
    assert "no-cache" not in (resp.headers.get("cache-control") or "")
