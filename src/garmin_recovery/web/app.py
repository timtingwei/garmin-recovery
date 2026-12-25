"""FastAPI 应用：/api/* JSON 接口 + 静态前端。规格见 docs/specs/web.md。

所有接口只用会话里的用户来确定 account_id，不接受客户端传入的账号或用户 ID。
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import dataclasses
import json
import logging
import math
import os
import re
import secrets
import shutil
import sqlite3
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StringConstraints

from garmin_recovery.ingest.garmin import default_tokenstore
from garmin_recovery.ingest.garmin_login import GarminLogin, LoginError
from garmin_recovery.ingest.source import AuthExpired
from garmin_recovery.jobs import EMPTY_BACKFILL, SyncManager
from garmin_recovery.nutrition.store import NutritionStore
from garmin_recovery.report.daily import daily_summary
from garmin_recovery.report.energy import (
    deficit_calendar,
    energy_day,
    eta_trend,
    kcal_trend,
    weight_entries,
    weight_progress,
    weight_trend,
)
from garmin_recovery.report.health import health_trend, load_ratio_for
from garmin_recovery.scheduler import DEFAULT_TIMES, next_run, parse_times
from garmin_recovery.storage.db import Account, Store
from garmin_recovery.sync import local_today
from garmin_recovery.vision.qwen import FoodVision, VisionError, hard_to_estimate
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


Meal = Literal["breakfast", "lunch", "dinner", "snack"]
Kcal = Annotated[float, Field(ge=0, le=10000)]
Servings = Annotated[float, Field(ge=0.1, le=10)]
Macro = Annotated[float, Field(ge=0, le=1000)]
BACKFILL_DAYS = 7


class LogBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    day: date
    meal: Meal
    name: (
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)] | None
    ) = None  # noqa: E501
    kcal: Kcal | None = None
    servings: Servings = 1.0
    food_item_id: int | None = None
    save_as_item: StrictBool = False
    protein_g: Macro | None = None
    fat_g: Macro | None = None
    carbs_g: Macro | None = None


class LogPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    meal: Meal | None = None
    kcal: Kcal | None = None
    servings: Servings | None = None


class ItemBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
    kcal_per_serving: Kcal
    serving_desc: Annotated[str, StringConstraints(max_length=40)] | None = None


class DayBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    incomplete: StrictBool


class WeightBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    weight_kg: Annotated[float, Field(ge=20, le=300)]
    body_fat_pct: Annotated[float, Field(ge=1, le=70)] | None = None
    time: datetime | None = None


class WeightPatch(BaseModel):
    """PATCH /api/weight/{id}：只改带了的字段，至少带一个（weight-fix 1）。"""

    model_config = ConfigDict(extra="forbid")
    weight_kg: Annotated[float, Field(ge=20, le=300)] | None = None
    body_fat_pct: Annotated[float, Field(ge=1, le=70)] | None = None
    time: datetime | None = None


ComboName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=20)]
ComboItemName = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)
]


class ComboItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: ComboItemName
    kcal: Annotated[float, Field(ge=0, le=5000)]


class ComboBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: ComboName
    items: Annotated[list[ComboItem], Field(min_length=1, max_length=20)]


class ComboLogBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    day: date
    meal: Meal


class RecognizeBody(BaseModel):
    images: list[str]
    hint: str | None = None
    meal: Meal | None = None


MAX_IMAGES = 4
MAX_IMAGE_BYTES = 1_500_000
MAX_HINT = 100
RECOGNIZE_PER_DAY = 40


def _decode_image(b64: str) -> bytes | None:
    """base64 → 字节；不是 JPEG / PNG、解码失败或超过 1.5 MB 时返回 None。"""
    try:
        data = base64.b64decode(b64, validate=True)
    except (binascii.Error, ValueError):
        return None
    if len(data) > MAX_IMAGE_BYTES:
        return None
    if not (data.startswith(b"\xff\xd8\xff") or data.startswith(b"\x89PNG\r\n\x1a\n")):
        return None
    return data


class GoalBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target_kg: Annotated[float, Field(ge=20, le=300)] | None = None
    weekly_rate_kg: Annotated[float, Field(ge=0, le=1.0)]
    eat_back_pct: Literal[0, 25, 50, 75, 100] | None = None  # 省略 = 不修改；显式 null → 422


# ------------------------------------------------ PR B：Garmin 绑定、家庭成员、改密码
MFA_TTL = timedelta(minutes=5)
GARMIN_LOGIN_WINDOW = timedelta(minutes=10)
GARMIN_LOGIN_MAX = 3
BACKFILL_CHOICES = (30, 90, 365)
MIN_PASSWORD = 8
USERNAME_RE = re.compile(r"[a-z0-9_]{3,32}")
ERROR_STATUS = {
    "invalid_credentials": 401,
    "mfa_failed": 400,
    "login_expired": 404,
    "rate_limited": 429,
    "garmin_unavailable": 503,
    "sync_unavailable": 503,
    "different_garmin_user": 409,
    "identity_unverifiable": 409,
    "garmin_user_in_use": 409,
    "not_bound": 409,
    "sync_running": 409,
    "username_taken": 409,
    "region_locked": 422,
    "invalid_days": 422,
    "invalid_username": 422,
    "password_too_short": 422,
    "invalid_display_name": 422,
    "admin_only": 403,
}


def error(code: str) -> JSONResponse:
    """错误响应只带固定代码，不透传任何原始消息。"""
    return JSONResponse({"detail": code}, status_code=ERROR_STATUS[code])


class GarminLoginBody(BaseModel):
    region: Literal["cn", "global"] | None = None
    username: Annotated[str, StringConstraints(min_length=1, max_length=200)]
    password: Annotated[str, StringConstraints(min_length=1, max_length=200)]


class MfaBody(BaseModel):
    login_id: Annotated[str, StringConstraints(max_length=200)]
    code: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=20)]


class BackfillBody(BaseModel):
    days: int


class MemberBody(BaseModel):
    display_name: str
    username: str
    password: str


class PasswordBody(BaseModel):
    current_password: str
    new_password: str


@dataclasses.dataclass
class PendingLogin:
    """等待验证码的登录：只对发起的网页用户有效，5 分钟过期。state 里不含密码。"""

    user_id: int
    account_id: int
    region: str
    tmp: str
    state: object
    created: datetime


class GarminLoginLimiter:
    """每个网页用户 10 分钟内最多 3 次 Garmin 登录 / 验证码调用（无论成败都计数）。"""

    def __init__(self, now: Callable[[], datetime]) -> None:
        self.now = now
        self._hits: dict[int, list[datetime]] = {}

    def attempt(self, user_id: int) -> bool:
        now = self.now()
        hits = [t for t in self._hits.get(user_id, []) if now - t < GARMIN_LOGIN_WINDOW]
        if len(hits) >= GARMIN_LOGIN_MAX:
            self._hits[user_id] = hits
            return False
        hits.append(now)
        self._hits[user_id] = hits
        return True


def tokenstore_of(acc: Account) -> str:
    return acc.tokenstore or default_tokenstore(acc.name)


def _utc_iso(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _remove_dir(path: str) -> None:
    shutil.rmtree(path, ignore_errors=True)


def _replace_dir(src: str, dst: str) -> None:
    """把临时目录里的 token 文件逐个原子替换到正式目录（Codex PR 26）。

    正式目录始终存在，同步线程读到的要么是旧 token、要么是新 token；
    进程中途被终止时只会留下临时目录，正式 token 不会丢。"""
    Path(dst).mkdir(parents=True, exist_ok=True)
    for f in sorted(Path(src).iterdir()):
        if f.is_file():
            os.replace(f, Path(dst) / f.name)
    _remove_dir(src)


def _jsonable(obj: Any) -> Any:
    return json.loads(json.dumps(dataclasses.asdict(obj), default=str))


def _parse_day(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise HTTPException(422, "invalid date") from None


def create_app(
    store: Store,
    *,
    cookie_secure: bool = False,
    now: Callable[[], datetime] | None = None,
    sync_manager: SyncManager | None = None,
    garmin_login: GarminLogin | None = None,
    food_vision: FoodVision | None = None,
) -> FastAPI:
    clock = now or (lambda: datetime.now(UTC))
    users = UserStore(store)
    limiter = LoginLimiter(clock)
    app = FastAPI(title="garmin-recovery", docs_url=None, redoc_url=None, openapi_url=None)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> Response:
        """请求校验失败：只返回出错的位置和类型，不回显用户输入（可能含密码）（Codex PR 26）。"""
        errors = [
            {"loc": list(e.get("loc", ())), "type": e.get("type"), "msg": e.get("msg")}
            for e in exc.errors()
        ]
        return JSONResponse({"detail": errors}, status_code=422)

    # ------------------------------------------------------------ 网页文件不长期缓存
    @app.middleware("http")
    async def no_stale_frontend(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        """首页、/static/*、算法说明页：Cache-Control: no-cache，浏览器每次先问服务器有没有更新
        （没更新时 304，很快）。否则浏览器按启发式缓存，更新镜像后可能长时间用旧的 JS。"""
        response = await call_next(request)
        path = request.url.path
        if path == "/" or path.startswith("/static/") or path == "/algorithms.html":
            response.headers["Cache-Control"] = "no-cache"
        return response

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
        body["energy"] = _jsonable(energy_day(store, user.account_id, day, today=today_of(user)))
        body["weight_progress"] = weight_progress(store, user.account_id, day)
        body["strain"]["load_ratio"] = load_ratio_for(store, user.account_id, day)
        # 当天的原始值（详情卡片显示用）
        hrv = store.query(user.account_id, "daily_hrv", start=day, end=day)
        stats = store.query(user.account_id, "daily_stats", start=day, end=day)
        sleep = store.query(user.account_id, "daily_sleep", start=day, end=day)
        body["hrv"] = hrv[0]["last_night_avg"] if hrv else None
        body["resting_hr"] = stats[0]["resting_hr"] if stats else None
        body["resp"] = sleep[0]["avg_resp"] if sleep else None
        return body

    @app.post("/api/today/finish")
    async def finish_today(request: Request) -> Any:
        """「今天吃完了」（deficit-unify 3.1）：锁定账号时区的今天，忽略任何日期参数。
        达成 = 记录完整 且 Ĉ 不为 None 且 已吃 ≤ 原始额度 Q₀（安全下限不让人达成）。"""
        user = current(request)
        day = today_of(user)
        en = energy_day(store, user.account_id, day, today=day)
        raw = en.budget_raw_kcal
        met = (
            en.complete
            and en.projected_burn is not None
            and raw is not None
            and en.intake_kcal <= raw
        )
        nutrition.finish_day(
            user.account_id, day, intake_kcal=en.intake_kcal, budget_raw_kcal=raw,
            projected_burn=en.projected_burn, target_deficit=en.target_deficit, met=met,
        )  # fmt: skip
        return nutrition.finish_of(user.account_id, day)

    @app.delete("/api/today/finish")
    async def unfinish_today(request: Request) -> Any:
        user = current(request)
        nutrition.unfinish_day(user.account_id, today_of(user))
        return {"ok": True}

    @app.get("/api/deficit/calendar")
    async def deficit_calendar_api(request: Request, month: str | None = None) -> Any:
        """缺口月历；month 缺省为账号时区本月，格式错误 / 早于 2020-01 / 晚于本月 → 422。"""
        user = current(request)
        today = today_of(user)
        if month is None:
            first = today.replace(day=1)
        else:
            m = re.fullmatch(r"(\d{4})-(\d{2})", month)
            if m is None or not 1 <= int(m.group(2)) <= 12:
                raise HTTPException(422, "invalid month")
            year, mon = int(m.group(1)), int(m.group(2))
            if year < 2020 or (year, mon) > (today.year, today.month):
                raise HTTPException(422, "month out of range")
            first = date(year, mon, 1)
        return deficit_calendar(store, user.account_id, first, today)

    @app.get("/api/trends")
    async def trends(request: Request, metric: str | None = None, days: str | None = None) -> Any:
        user = current(request)
        if metric == "health" and days in {str(d) for d in trends_mod.DAYS}:
            day_end = today_of(user)
            start = day_end - timedelta(days=int(days) - 1)
            data = health_trend(
                store, user.account_id, start, day_end, day_end,
                base_sleep_hours=user.settings["base_sleep_hours"],
            )  # fmt: skip
            return {"metric": metric, "days": int(days), **data}
        if metric in ("kcal", "weight", "eta") and days in {str(d) for d in trends_mod.DAYS}:
            day_end = today_of(user)
            start = day_end - timedelta(days=int(days) - 1)
            if metric == "kcal":
                data = kcal_trend(store, user.account_id, start, day_end, day_end)
            elif metric == "eta":
                data = eta_trend(store, user.account_id, start, day_end)
            else:
                data = weight_trend(store, user.account_id, start, day_end)
            return {"metric": metric, "days": int(days), **data}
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

    # ------------------------------------------------------------ 同步状态与手动同步
    @app.get("/api/sync")
    async def sync_status(request: Request) -> Any:
        user = current(request)
        if sync_manager is not None:
            return sync_manager.status(user.account_id)
        # 没有同步管理器（例如单独运行 serve）：只显示计划和最近一次结果
        times = parse_times(os.getenv("SYNC_TIMES", DEFAULT_TIMES))
        tz = os.getenv("TZ", "Asia/Shanghai")
        logs = store.query(user.account_id, "sync_log")
        last = logs[-1] if logs else None
        keys = ("finished_at", "days_ok", "days_failed", "error")
        return {
            "schedule": [t.strftime("%H:%M") for t in times],
            "timezone": tz,
            "last": None if last is None else {k: last[k] for k in keys},
            "next_at": next_run(clock(), times, tz).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "running": False,
            "cooldown_until": None,
        }

    @app.post("/api/sync")
    async def sync_now(request: Request) -> Any:
        user = current(request)
        acc = store.get_account_by_id(user.account_id)
        if acc is None or acc.bound_at is None:
            return error("not_bound")
        if sync_manager is None:
            return JSONResponse({"detail": "sync_unavailable"}, status_code=503)
        result = sync_manager.start_manual(user.account_id)
        if result == "running":
            return JSONResponse({"detail": "sync_running", "running": True}, status_code=409)
        if result == "cooldown":
            st = sync_manager.status(user.account_id)
            return JSONResponse(
                {"detail": "sync_cooldown", "cooldown_until": st["cooldown_until"]}, status_code=429
            )
        return JSONResponse({"running": True}, status_code=202)

    # ------------------------------------------------------------ Garmin 绑定（PR B）
    glimiter = GarminLoginLimiter(clock)
    pending: dict[str, PendingLogin] = {}

    def own_account(user: User) -> Account:
        acc = store.get_account_by_id(user.account_id)
        if acc is None:
            raise HTTPException(404, "account_not_found")
        return acc

    def last_auth_expired(account_id: int) -> bool:
        logs = store.query(account_id, "sync_log")
        return bool(logs and logs[-1]["error"] == "auth_expired")

    async def finish_bind(account_id: int, region: str, tmp: str) -> Response:
        """登录完成后（token 在临时目录）：读身份 → 判定 → 替换正式 token 并保存身份。"""
        assert garmin_login is not None
        try:
            ident = await asyncio.to_thread(garmin_login.identity, region, tmp)
        except (AuthExpired, LoginError):
            _remove_dir(tmp)
            return error("garmin_unavailable")
        acc = store.get_account_by_id(account_id)
        assert acc is not None
        verdict: str | None = None
        owner = store.account_with_garmin_user(ident.user_id)
        if owner is not None and owner != account_id:
            verdict = "garmin_user_in_use"
        elif acc.garmin_user_id is not None:
            if acc.garmin_user_id != ident.user_id:
                verdict = "different_garmin_user"
        elif store.has_data(account_id):
            raw_id = store.raw_garmin_user_id(account_id)
            if raw_id is None:
                verdict = "identity_unverifiable"
            elif raw_id != ident.user_id:
                verdict = "different_garmin_user"
        if verdict is not None:
            _remove_dir(tmp)
            return error(verdict)
        _replace_dir(tmp, tokenstore_of(acc))
        store.set_garmin_identity(account_id, ident, _utc_iso(datetime.now(UTC)))
        if region != acc.region:
            store.set_region(account_id, region)
        return JSONResponse(
            {"status": "ok", "display_name": ident.display_name, "devices": list(ident.devices)}
        )

    @app.get("/api/garmin")
    async def garmin_status(request: Request) -> Any:
        acc = own_account(current(request))
        return {
            "bound": acc.bound_at is not None,
            "region": acc.region,
            "timezone": acc.timezone,
            "display_name": acc.garmin_display_name,
            "devices": list(acc.garmin_devices),
            "bound_at": acc.bound_at,
            "auth_expired": last_auth_expired(acc.id),
            "has_data": store.has_data(acc.id),
        }

    @app.post("/api/garmin/login")
    async def garmin_login_start(request: Request, body: GarminLoginBody) -> Response:
        user = current(request)
        if garmin_login is None:
            return error("garmin_unavailable")
        acc = own_account(user)
        region = body.region or acc.region
        if region != acc.region and store.has_data(acc.id):
            return error("region_locked")
        if not glimiter.attempt(user.id):
            return error("rate_limited")
        tmp = f"{tokenstore_of(acc)}.pending-{secrets.token_hex(8)}"
        try:
            state = await asyncio.to_thread(
                garmin_login.login, region, body.username, body.password, tmp
            )
        except LoginError as e:
            _remove_dir(tmp)
            return error(e.code)
        except Exception as e:  # noqa: BLE001
            log.warning("garmin login failed: %s", type(e).__name__)
            _remove_dir(tmp)
            return error("garmin_unavailable")
        if state is not None:
            now = clock()
            for k in [k for k, p in pending.items() if now - p.created > MFA_TTL]:
                _remove_dir(pending.pop(k).tmp)
            login_id = secrets.token_urlsafe(24)
            pending[login_id] = PendingLogin(user.id, acc.id, region, tmp, state, now)
            return JSONResponse({"status": "mfa_required", "login_id": login_id})
        return await finish_bind(acc.id, region, tmp)

    @app.post("/api/garmin/mfa")
    async def garmin_mfa(request: Request, body: MfaBody) -> Response:
        user = current(request)
        if garmin_login is None:
            return error("garmin_unavailable")
        p = pending.get(body.login_id)
        if p is None or p.user_id != user.id:
            return error("login_expired")
        if clock() - p.created > MFA_TTL:
            _remove_dir(pending.pop(body.login_id).tmp)
            return error("login_expired")
        if not glimiter.attempt(user.id):
            return error("rate_limited")
        try:
            await asyncio.to_thread(garmin_login.resume, p.region, p.state, body.code, p.tmp)
        except LoginError as e:
            if e.code != "mfa_failed":
                pending.pop(body.login_id, None)
                _remove_dir(p.tmp)
            return error(e.code)
        except Exception as e:  # noqa: BLE001
            log.warning("garmin mfa failed: %s", type(e).__name__)
            pending.pop(body.login_id, None)
            _remove_dir(p.tmp)
            return error("garmin_unavailable")
        pending.pop(body.login_id, None)
        return await finish_bind(p.account_id, p.region, p.tmp)

    @app.post("/api/garmin/test")
    async def garmin_test(request: Request) -> Response:
        user = current(request)
        if garmin_login is None:
            return error("garmin_unavailable")
        acc = own_account(user)
        if acc.bound_at is None:
            return error("not_bound")
        try:
            ident = await asyncio.to_thread(garmin_login.identity, acc.region, tokenstore_of(acc))
        except AuthExpired:
            now = _utc_iso(clock())
            store.log_sync(acc.id, now, now, 0, 0, "auth_expired")
            return JSONResponse({"ok": False, "reason": "auth_expired"})
        except Exception as e:  # noqa: BLE001
            log.warning("garmin test failed: %s", type(e).__name__)
            return error("garmin_unavailable")
        # 用的是本账号已保存的 token：补全昵称和设备（身份不同或已被别的账号使用时不写）
        owner = store.account_with_garmin_user(ident.user_id)
        if acc.garmin_user_id in (None, ident.user_id) and owner in (None, acc.id):
            store.set_garmin_identity(acc.id, ident, acc.bound_at)
        return JSONResponse(
            {"ok": True, "display_name": ident.display_name, "devices": list(ident.devices)}
        )

    @app.post("/api/garmin/backfill")
    async def garmin_backfill(request: Request, body: BackfillBody) -> Response:
        user = current(request)
        if body.days not in BACKFILL_CHOICES:
            return error("invalid_days")
        acc = own_account(user)
        if acc.bound_at is None:
            return error("not_bound")
        if sync_manager is None:
            return error("sync_unavailable")
        if sync_manager.start_backfill(acc.id, body.days) == "running":
            return error("sync_running")
        return JSONResponse(sync_manager.backfill_status(acc.id), status_code=202)

    @app.get("/api/garmin/backfill")
    async def garmin_backfill_status(request: Request) -> Any:
        user = current(request)
        if sync_manager is None:
            return dict(EMPTY_BACKFILL)
        return sync_manager.backfill_status(user.account_id)

    # ------------------------------------------------------------ 修改自己的密码
    @app.post("/api/me/password")
    async def change_password(request: Request, body: PasswordBody) -> Response:
        user = current(request)
        if limiter.locked(user.username):
            return error("rate_limited")
        if users.verify(user.username, body.current_password) is None:
            limiter.fail(user.username)
            return error("invalid_credentials")
        if len(body.new_password) < MIN_PASSWORD:
            return error("password_too_short")
        users.change_password(user.id, body.new_password, keep_token=request.state.token)
        return Response(status_code=204)

    # ------------------------------------------------------------ 饮食与体重
    nutrition = NutritionStore(store)

    def editable(user: User, day: date) -> None:
        """只能记录、修改过去 7 天内（含今天，按账号时区）的饮食。"""
        today = today_of(user)
        if not today - timedelta(days=BACKFILL_DAYS - 1) <= day <= today:
            raise HTTPException(422, "day_out_of_range")

    def owned_log(user: User, log_id: int) -> dict[str, Any]:
        try:
            return nutrition.log(user.account_id, log_id)
        except KeyError:
            raise HTTPException(404, "not found") from None

    @app.get("/api/food")
    async def food(request: Request, date: str | None = None) -> Any:
        user = current(request)
        day = _parse_day(date) if date else today_of(user)
        e = energy_day(store, user.account_id, day, today=today_of(user))
        return {
            "day": day.isoformat(),
            "logs": nutrition.logs(user.account_id, day),
            "items": nutrition.items(user.account_id),
            "incomplete": day.isoformat() in nutrition.incomplete_days(user.account_id),
            "energy": _jsonable(e),
            "combos": nutrition.combos(user.account_id),
        }

    # ------------------------------------------------------------ 拍照识别（food-photo PR B）
    recognize_count: dict[tuple[int, date], int] = {}

    @app.get("/api/food/vision")
    async def vision_status(request: Request) -> Any:
        current(request)
        return {"enabled": food_vision is not None}

    @app.post("/api/food/recognize")
    async def recognize(request: Request, body: RecognizeBody) -> Response:
        """识别照片里的食物。照片和补充说明只转发给模型，不保存、不写日志。"""
        user = current(request)
        if food_vision is None:
            return JSONResponse({"detail": "vision_unavailable"}, status_code=503)
        if len(body.images) > MAX_IMAGES:
            return JSONResponse({"detail": "too_many_images"}, status_code=422)
        images = [_decode_image(b) for b in body.images]
        if not images or any(i is None for i in images):
            return JSONResponse({"detail": "invalid_image"}, status_code=422)
        hint = (body.hint or "").strip() or None
        if hint is not None and len(hint) > MAX_HINT:
            return JSONResponse({"detail": "invalid_hint"}, status_code=422)
        key = (user.id, today_of(user))
        if recognize_count.get(key, 0) >= RECOGNIZE_PER_DAY:
            return JSONResponse({"detail": "rate_limited"}, status_code=429)
        recognize_count[key] = recognize_count.get(key, 0) + 1
        try:
            items = await asyncio.to_thread(
                food_vision.recognize, [i for i in images if i is not None], hint
            )
        except Exception as e:  # noqa: BLE001 - 不透传原始消息
            if not isinstance(e, VisionError):
                log.warning("food recognize failed: %s", type(e).__name__)
            return JSONResponse({"detail": "vision_failed"}, status_code=502)
        out = [
            {
                "name": it.name,
                "portion": it.portion,
                "grams": it.grams,
                "kcal_per_100g": it.kcal_per_100g,
                "kcal": math.floor(it.grams * it.kcal_per_100g / 100 + 0.5),  # 四舍五入
                "confidence": it.confidence,
                "shared": it.shared,
                "hard_to_estimate": hard_to_estimate(it.name),
            }
            for it in items
        ]
        return JSONResponse({"items": out, "total_kcal": sum(i["kcal"] for i in out)})

    # ------------------------------------------------------------ 常用组合（food-photo PR A）
    @app.get("/api/food/combos")
    async def list_combos(request: Request) -> Any:
        return nutrition.combos(current(request).account_id)

    @app.post("/api/food/combos")
    async def add_combo(request: Request, body: ComboBody) -> Any:
        user = current(request)
        try:
            combo_id = nutrition.add_combo(
                user.account_id, body.name, [i.model_dump() for i in body.items]
            )
        except OverflowError:
            return JSONResponse({"detail": "too_many_combos"}, status_code=409)
        return JSONResponse(nutrition.combo(user.account_id, combo_id), status_code=201)

    @app.post("/api/food/combos/{combo_id}/log")
    async def log_combo(request: Request, combo_id: int, body: ComboLogBody) -> Any:
        user = current(request)
        try:
            nutrition.combo(user.account_id, combo_id)
        except KeyError:
            raise HTTPException(404, "not found") from None
        editable(user, body.day)
        ids = nutrition.log_combo(user.account_id, combo_id, body.day, body.meal)
        return JSONResponse({"log_ids": ids}, status_code=201)

    @app.delete("/api/food/combos/{combo_id}")
    async def delete_combo(request: Request, combo_id: int) -> Response:
        try:
            nutrition.delete_combo(current(request).account_id, combo_id)
        except KeyError:
            raise HTTPException(404, "not found") from None
        return Response(status_code=204)

    @app.post("/api/food/log")
    async def add_log(request: Request, body: LogBody) -> Any:
        user = current(request)
        editable(user, body.day)
        if body.food_item_id is not None:
            try:
                item = nutrition.item(user.account_id, body.food_item_id)
            except KeyError:
                raise HTTPException(404, "food item not found") from None
            name, kcal = item["name"], item["kcal_per_serving"] * body.servings
        else:
            if body.name is None or body.kcal is None:
                raise HTTPException(422, "name and kcal are required")
            name, kcal = body.name, body.kcal
        log_id = nutrition.add_log(
            user.account_id, body.day, body.meal, name, kcal, body.servings,
            food_item_id=body.food_item_id, protein_g=body.protein_g, fat_g=body.fat_g,
            carbs_g=body.carbs_g,
        )  # fmt: skip
        if body.save_as_item and body.food_item_id is None:
            nutrition.add_item(
                user.account_id, name, kcal / body.servings, use_count=1,
                protein_g=body.protein_g, fat_g=body.fat_g, carbs_g=body.carbs_g,
            )  # fmt: skip
        return JSONResponse(nutrition.log(user.account_id, log_id), status_code=201)

    @app.patch("/api/food/log/{log_id}")
    async def patch_log(request: Request, log_id: int, body: LogPatch) -> Any:
        user = current(request)
        log = owned_log(user, log_id)
        editable(user, date.fromisoformat(log["day"]))
        changes = body.model_dump(exclude_unset=True)
        if any(v is None for v in changes.values()):
            raise HTTPException(422, "fields cannot be null")
        return nutrition.update_log(user.account_id, log_id, **changes)

    @app.delete("/api/food/log/{log_id}")
    async def delete_log(request: Request, log_id: int) -> Response:
        user = current(request)
        log = owned_log(user, log_id)
        editable(user, date.fromisoformat(log["day"]))
        nutrition.delete_log(user.account_id, log_id)
        return Response(status_code=204)

    @app.put("/api/food/day/{day}")
    async def set_day(request: Request, day: str, body: DayBody) -> Any:
        user = current(request)
        d = _parse_day(day)
        editable(user, d)
        nutrition.set_incomplete(user.account_id, d, body.incomplete)
        return {"day": d.isoformat(), "incomplete": body.incomplete}

    @app.get("/api/food/items")
    async def list_items(request: Request) -> Any:
        return {"items": nutrition.items(current(request).account_id)}

    @app.post("/api/food/items")
    async def add_item(request: Request, body: ItemBody) -> Any:
        user = current(request)
        item_id = nutrition.add_item(
            user.account_id, body.name, body.kcal_per_serving, body.serving_desc
        )
        return JSONResponse(nutrition.item(user.account_id, item_id), status_code=201)

    @app.delete("/api/food/items/{item_id}")
    async def delete_item(request: Request, item_id: int) -> Response:
        try:
            nutrition.delete_item(current(request).account_id, item_id)
        except KeyError:
            raise HTTPException(404, "not found") from None
        return Response(status_code=204)

    @app.post("/api/weight")
    async def add_weight(request: Request, body: WeightBody) -> Any:
        user = current(request)
        t = body.time or clock()
        if t.tzinfo is None:
            raise HTTPException(422, "time must include a timezone")
        ts = t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        nutrition.add_weight(user.account_id, ts, body.weight_kg, body.body_fat_pct)
        return JSONResponse({"ts_utc": ts, "weight_kg": body.weight_kg}, status_code=201)

    @app.get("/api/weight")
    async def list_weights(request: Request, days: int = 60) -> Any:
        if not 1 <= days <= 365:
            raise HTTPException(422, "days must be 1-365")
        user = current(request)
        today = today_of(user)
        start = today - timedelta(days=days - 1)
        return {"items": weight_entries(store, user.account_id, start, today)}

    @app.patch("/api/weight/{weight_id}")
    async def update_weight(request: Request, weight_id: int, body: WeightPatch) -> Any:
        user = current(request)
        fields = body.model_fields_set
        if not fields:
            raise HTTPException(422, "nothing to update")
        if "weight_kg" in fields and body.weight_kg is None:
            raise HTTPException(422, "weight_kg cannot be null")
        ts = None
        if "time" in fields:
            if body.time is None or body.time.tzinfo is None:
                raise HTTPException(422, "time must include a timezone")
            ts = body.time.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        kwargs: dict[str, Any] = {"weight_kg": body.weight_kg, "ts_utc": ts}
        if "body_fat_pct" in fields:
            kwargs["body_fat_pct"] = body.body_fat_pct
        try:
            row = nutrition.update_weight(user.account_id, weight_id, **kwargs)
        except KeyError:
            raise HTTPException(404, "not found") from None
        return {**row, "source": "manual"}

    @app.delete("/api/weight/{weight_id}")
    async def delete_weight(request: Request, weight_id: int) -> Response:
        try:
            nutrition.delete_weight(current(request).account_id, weight_id)
        except KeyError:
            raise HTTPException(404, "not found") from None
        return Response(status_code=204)

    @app.get("/api/goal")
    async def get_goal(request: Request) -> Any:
        return nutrition.get_goal(current(request).account_id)

    @app.put("/api/goal")
    async def put_goal(request: Request, body: GoalBody) -> Any:
        user = current(request)
        if "eat_back_pct" in body.model_fields_set and body.eat_back_pct is None:
            raise HTTPException(422, "eat_back_pct cannot be null")
        nutrition.set_goal(user.account_id, body.target_kg, body.weekly_rate_kg, body.eat_back_pct)
        return nutrition.get_goal(user.account_id)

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
                "garmin_display_name": acc.garmin_display_name if acc else None,
                "bound": bool(acc and acc.bound_at is not None),
                "region": acc.region if acc else None,
                "last_sync_at": last["finished_at"] if last else None,
                "last_sync_error": last["error"] if last else None,
                "auth_expired": bool(last and last["error"] == "auth_expired"),
            })  # fmt: skip
        return out

    def member_json(u: User) -> dict[str, Any]:
        acc = store.get_account_by_id(u.account_id)
        return {
            "display_name": u.settings["display_name"],
            "username": u.username,
            "is_admin": u.is_admin,
            "bound": bool(acc and acc.bound_at is not None),
            "region": acc.region if acc else None,
            "garmin_display_name": acc.garmin_display_name if acc else None,
        }

    @app.get("/api/family/members")
    async def family_members(request: Request) -> Any:
        if not current(request).is_admin:
            return error("admin_only")
        return [member_json(u) for u in users.all_users()]

    @app.post("/api/family/members")
    async def add_family_member(request: Request, body: MemberBody) -> Response:
        if not current(request).is_admin:
            return error("admin_only")
        if not USERNAME_RE.fullmatch(body.username):
            return error("invalid_username")
        if len(body.password) < MIN_PASSWORD:
            return error("password_too_short")
        display_name = body.display_name.strip()
        if not 1 <= len(display_name) <= 20:
            return error("invalid_display_name")
        try:
            uid = users.add_member(body.username, body.password, display_name)
        except (ValueError, sqlite3.IntegrityError):
            return error("username_taken")
        user = users.get(uid)
        assert user is not None
        out = member_json(user)
        out.pop("garmin_display_name")
        return JSONResponse(out, status_code=201)

    # ------------------------------------------------------------ 前端
    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(STATIC / "index.html", media_type="text/html")

    @app.get("/algorithms.html", include_in_schema=False)
    async def algorithms() -> FileResponse:
        return FileResponse(STATIC / "algorithms.html", media_type="text/html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app
