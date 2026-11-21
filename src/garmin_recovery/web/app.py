"""FastAPI 应用：/api/* JSON 接口 + 静态前端。规格见 docs/specs/web.md。

所有接口只用会话里的用户来确定 account_id，不接受客户端传入的账号或用户 ID。
"""

from __future__ import annotations

import dataclasses
import json
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StringConstraints

from garmin_recovery.report.daily import daily_summary
from garmin_recovery.storage.db import Store
from garmin_recovery.sync import local_today
from garmin_recovery.web import trends as trends_mod
from garmin_recovery.web.users import SESSION_TTL, LoginLimiter, User, UserStore

log = logging.getLogger(__name__)
STATIC = Path(__file__).parent / "static"
COOKIE = "session"
PUBLIC_API = {"/api/login", "/api/health"}
INVALID = {"detail": "invalid_credentials"}


class LoginBody(BaseModel):
    username: str
    password: str


class SettingsPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    display_name: (
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)] | None
    ) = None  # noqa: E501
    default_page: Literal["today", "trend", "food", "sport", "me"] | None = None
    style: Literal["clean", "night"] | None = None
    show_food: StrictBool | None = None
    show_recovery: StrictBool | None = None
    base_sleep_hours: Annotated[float, Field(gt=0, le=24)] | None = None


def _jsonable(obj: Any) -> Any:
    return json.loads(json.dumps(dataclasses.asdict(obj), default=str))


def _parse_day(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise HTTPException(422, "invalid date") from None


def create_app(
    store: Store, *, cookie_secure: bool = False, now: Callable[[], datetime] | None = None
) -> FastAPI:
    clock = now or (lambda: datetime.now(UTC))
    users = UserStore(store)
    limiter = LoginLimiter(clock)
    app = FastAPI(title="garmin-recovery", docs_url=None, redoc_url=None, openapi_url=None)

    # ------------------------------------------------------------ 认证中间件
    @app.middleware("http")
    async def auth(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        path = request.url.path
        if path.startswith("/api/") and path not in PUBLIC_API:
            token = request.cookies.get(COOKIE)
            user = users.session_user(token, clock()) if token else None
            if user is None:
                return JSONResponse({"detail": "not_authenticated"}, status_code=401)
            request.state.user = user
            request.state.token = token
            response = await call_next(request)
            # 滑动过期：每次通过认证的访问都给浏览器续期 cookie（logout 自己删除 cookie，不续期）
            if path != "/api/logout" and token:
                set_session_cookie(response, token)
            return response
        return await call_next(request)

    def set_session_cookie(resp: Response, token: str) -> None:
        resp.set_cookie(
            COOKIE, token, max_age=int(SESSION_TTL.total_seconds()), path="/",
            httponly=True, samesite="lax", secure=cookie_secure,
        )  # fmt: skip

    def current(request: Request) -> User:
        user: User = request.state.user
        return user

    def me_json(user: User) -> dict[str, Any]:
        acc = store.get_account_by_id(user.account_id)
        logs = store.query(user.account_id, "sync_log")
        last = logs[-1] if logs else None
        return {
            "username": user.username,
            "is_admin": user.is_admin,
            "settings": user.settings,
            "account": {
                "region": acc.region if acc else None,
                "timezone": acc.timezone if acc else None,
                "last_sync_at": last["finished_at"] if last else None,
                "last_sync_error": last["error"] if last else None,
                "auth_expired": bool(last and last["error"] == "auth_expired"),
            },
        }

    def today_of(user: User) -> date:
        acc = store.get_account_by_id(user.account_id)
        return local_today(acc.timezone if acc else "UTC", clock())

    # ------------------------------------------------------------ 登录
    @app.get("/api/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/api/login")
    async def login(body: LoginBody) -> Response:
        if limiter.locked(body.username):
            return JSONResponse(INVALID, status_code=401)
        user = users.verify(body.username, body.password)
        if user is None:
            limiter.fail(body.username)
            return JSONResponse(INVALID, status_code=401)
        limiter.succeed(body.username)
        token = users.create_session(user.id, clock())
        resp = JSONResponse(me_json(user))
        set_session_cookie(resp, token)
        return resp

    @app.post("/api/logout")
    async def logout(request: Request) -> Response:
        users.delete_session(request.state.token)
        resp = Response(status_code=204)
        resp.delete_cookie(COOKIE, path="/")
        return resp

    # ------------------------------------------------------------ 本人
    @app.get("/api/me")
    async def me(request: Request) -> dict[str, Any]:
        return me_json(current(request))

    @app.patch("/api/me/settings")
    async def patch_settings(request: Request, body: SettingsPatch) -> dict[str, Any]:
        user = current(request)
        changes = body.model_dump(exclude_unset=True)
        if any(v is None for v in changes.values()):  # 显式传 null：拒绝，不修改任何设置
            raise HTTPException(422, "settings cannot be null")
        users.update_settings(user.id, changes)
        updated = users.get(user.id)
        assert updated is not None
        return me_json(updated)

    # ------------------------------------------------------------ 数据
    @app.get("/api/today")
    async def today(request: Request, date: str | None = None) -> dict[str, Any]:
        user = current(request)
        day = _parse_day(date) if date else today_of(user)
        summary = daily_summary(
            store, user.account_id, day, base_sleep_hours=user.settings["base_sleep_hours"]
        )
        body: dict[str, Any] = _jsonable(summary)
        body["energy"] = None  # 热量环在 nutrition-weight PR 中提供
        # 当天的原始值（详情卡片显示用）
        hrv = store.query(user.account_id, "daily_hrv", start=day, end=day)
        stats = store.query(user.account_id, "daily_stats", start=day, end=day)
        sleep = store.query(user.account_id, "daily_sleep", start=day, end=day)
        body["hrv"] = hrv[0]["last_night_avg"] if hrv else None
        body["resting_hr"] = stats[0]["resting_hr"] if stats else None
        body["resp"] = sleep[0]["avg_resp"] if sleep else None
        return body

    @app.get("/api/trends")
    async def trends(request: Request, metric: str | None = None, days: str | None = None) -> Any:
        user = current(request)
        if metric in trends_mod.NOT_YET:
            return JSONResponse({"detail": "metric_not_available"}, status_code=422)
        if metric not in trends_mod.METRICS:
            return JSONResponse({"detail": "invalid_metric"}, status_code=422)
        if days not in {str(d) for d in trends_mod.DAYS}:
            return JSONResponse({"detail": "invalid_days"}, status_code=422)
        return trends_mod.trend(
            store, user.account_id, metric, int(days), today_of(user),
            user.settings["base_sleep_hours"],
        )  # fmt: skip

    def _activity_rows(account_id: int) -> list[dict[str, Any]]:
        return sorted(
            store.query(account_id, "activity"), key=lambda a: a["start_utc"], reverse=True
        )

    @app.get("/api/activities")
    async def activities(request: Request, before: str | None = None, limit: int = 30) -> Any:
        if not 1 <= limit <= 100:
            raise HTTPException(422, "limit must be 1-100")
        rows = _activity_rows(current(request).account_id)
        if before:
            rows = [a for a in rows if a["start_utc"] < before]
        keys = ("id", "type", "day", "start_utc", "duration_s", "avg_hr", "max_hr", "kcal")
        return {"items": [{k: a[k] for k in keys} for a in rows[:limit]]}

    @app.get("/api/activities/{activity_id}")
    async def activity(request: Request, activity_id: str) -> Any:
        user = current(request)
        row = next(
            (a for a in store.query(user.account_id, "activity") if a["id"] == activity_id), None
        )  # noqa: E501
        if row is None:
            raise HTTPException(404, "not found")
        zones = [
            {"zone": z["zone"], "seconds": z["seconds"], "low_bpm": z["low_bpm"]}
            for z in store.query(user.account_id, "activity_hr_zone")
            if z["activity_id"] == activity_id
        ]
        summary = daily_summary(
            store, user.account_id, date.fromisoformat(row["day"]),
            base_sleep_hours=user.settings["base_sleep_hours"],
        )  # fmt: skip
        strain = next((a.strain for a in summary.activities if a.id == activity_id), None)
        body = {k: v for k, v in row.items() if k != "account_id"}
        body.update({"distance_m": None, "hr_zones": sorted(zones, key=lambda z: z["zone"]),
                     "strain": strain})  # fmt: skip
        return body

    # ------------------------------------------------------------ 管理员
    @app.get("/api/family/status")
    async def family_status(request: Request) -> Any:
        if not current(request).is_admin:
            raise HTTPException(403, "admin only")
        out = []
        for u in users.all_users():
            acc = store.get_account_by_id(u.account_id)
            logs = store.query(u.account_id, "sync_log")
            last = logs[-1] if logs else None
            out.append({
                "display_name": u.settings["display_name"],
                "region": acc.region if acc else None,
                "last_sync_at": last["finished_at"] if last else None,
                "last_sync_error": last["error"] if last else None,
                "auth_expired": bool(last and last["error"] == "auth_expired"),
            })  # fmt: skip
        return out

    # ------------------------------------------------------------ 前端
    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(STATIC / "index.html", media_type="text/html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app
