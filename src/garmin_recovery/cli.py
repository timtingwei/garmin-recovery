"""命令行入口。只做参数解析和输出，逻辑都在 sync.py 和 Store 里。"""

from __future__ import annotations

import logging
import os
import sys
from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Annotated

import typer

from garmin_recovery import config
from garmin_recovery.ingest.source import AuthExpired
from garmin_recovery.storage.db import Account, Store

if TYPE_CHECKING:
    from garmin_recovery.ingest.garmin_login import GarminLogin
    from garmin_recovery.vision.qwen import FoodVision
from garmin_recovery.sync import (
    SyncResult,
    backfill_account,
    import_raw_dir,
    local_today,
    log_auth_failure,
    sync_account,
)

app = typer.Typer(no_args_is_help=True, help="Garmin 健康数据同步")
account_app = typer.Typer(no_args_is_help=True, help="管理 Garmin 账号")
app.add_typer(account_app, name="account")
user_app = typer.Typer(no_args_is_help=True, help="管理网页登录用户")
app.add_typer(user_app, name="user")


def _store() -> Store:
    return Store(config.db_path())


def _need(store: Store, name: str) -> Account:
    acc = store.get_account(name)
    if acc is None:
        typer.echo(f"✗ 账号 {name} 不存在，先运行 garmin-recovery account add {name}", err=True)
        raise typer.Exit(2)
    return acc


def _tokenstore(acc: Account) -> str:
    from garmin_recovery.ingest.garmin import default_tokenstore

    return acc.tokenstore or default_tokenstore(acc.name)


def _report(name: str, r: SyncResult) -> bool:
    if r.error == "auth_expired":
        typer.echo(f"✗ {name}: 认证失效，请运行 garmin-recovery login {name}", err=True)
    elif r.error:
        typer.echo(f"✗ {name}: 同步中止（{r.error}），稍后重试", err=True)
    msg = f"{name}: 成功 {r.days_ok} 天，失败 {r.days_failed} 天"
    if r.failed_days:
        msg += "（" + ", ".join(d.isoformat() for d in r.failed_days[:10]) + "）"
    typer.echo(("✓ " if not r.error else "") + msg)
    return r.error is None


def maybe_drop_root(
    argv: list[str],
    *,
    geteuid: Callable[[], int] | None = None,
    environ: Mapping[str, str] | None = None,
    execvp: Callable[[str, list[str]], object] | None = None,
) -> None:
    """容器里以 root 运行命令时（Container Station 的终端默认是 root），
    切换为 GARMIN_RUN_AS 指定的用户
    再执行同一条命令，避免 token 和数据库文件属于 root、之后定时同步（以 app 运行）读不了。
    没有设置 GARMIN_RUN_AS（开发环境）或已经不是 root 时什么都不做。"""
    env = os.environ if environ is None else environ
    user = env.get("GARMIN_RUN_AS", "").strip()
    if not user or (geteuid or os.geteuid)() != 0:
        return
    (execvp or os.execvp)(
        "setpriv", ["setpriv", f"--reuid={user}", f"--regid={user}", "--init-groups", *argv]
    )


@app.callback()
def main(verbose: Annotated[bool, typer.Option("--verbose", "-v")] = False) -> None:
    maybe_drop_root(sys.argv)
    logging.basicConfig(
        level=logging.INFO if verbose else logging.WARNING,
        format="%(asctime)s %(levelname)s %(message)s",
    )


@account_app.command("add")
def account_add(
    name: str,
    region: Annotated[str, typer.Option(help="cn 或 global")] = "cn",
    tz: Annotated[str, typer.Option(help="时区")] = "Asia/Shanghai",
    tokenstore: Annotated[str | None, typer.Option(help="默认 ~/.garminconnect-<名字>")] = None,
) -> None:
    store = _store()
    if store.get_account(name):
        typer.echo(f"✗ 账号 {name} 已存在", err=True)
        raise typer.Exit(1)
    store.add_account(name, region, tz, tokenstore)
    typer.echo(f"✓ 已添加账号 {name}（{region}，{tz}）。下一步：garmin-recovery login {name}")


def make_food_vision() -> FoodVision | None:
    """拍照识别客户端：配置了 DASHSCOPE_API_KEY 才启用（ADR-009）。
    模型用 FOOD_VISION_MODEL 指定。"""
    from garmin_recovery.vision.qwen import DEFAULT_MODEL, QwenVision

    key = os.getenv("DASHSCOPE_API_KEY", "").strip()
    if not key:
        return None
    return QwenVision(key, os.getenv("FOOD_VISION_MODEL", DEFAULT_MODEL).strip() or DEFAULT_MODEL)


def make_garmin_login() -> GarminLogin:
    """读取 Garmin 身份用的客户端（测试里替换成假的）。"""
    from garmin_recovery.ingest.garmin_login import GarminConnectLogin

    return GarminConnectLogin()


@app.command()
def login(name: str) -> None:
    """本人交互输入 Garmin 密码，只保存 token；成功后记录 Garmin 身份（标记为已绑定）。"""
    from garmin_recovery.ingest import garmin as garmin_mod
    from garmin_recovery.ingest.garmin_login import LoginError

    store = _store()
    acc = _need(store, name)
    tokenstore = _tokenstore(acc)
    try:
        garmin_mod.interactive_login(acc.region, tokenstore)
    except AuthExpired:
        typer.echo("✗ 登录失败，请检查账号、密码和区域设置", err=True)
        raise typer.Exit(1) from None
    try:
        ident = make_garmin_login().identity(acc.region, tokenstore)
    except (AuthExpired, LoginError):
        typer.echo("✗ 登录成功，但读取 Garmin 资料失败，请稍后重新运行 login", err=True)
        raise typer.Exit(1) from None
    # 终端是管理员操作，不做身份比对
    store.set_garmin_identity(acc.id, ident, datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"))
    typer.echo(f"✓ 登录成功，token 已保存（Garmin 昵称：{ident.display_name or '无'}）")


def _source(acc: Account):  # type: ignore[no-untyped-def]
    from garmin_recovery.ingest.garmin import GarminSource

    return GarminSource(acc.region, _tokenstore(acc))


@app.command()
def sync(name: Annotated[str | None, typer.Argument()] = None) -> None:
    """增量同步；不写名字则依次同步所有账号。"""
    store = _store()
    accounts = [_need(store, name)] if name else store.list_accounts()
    all_ok = True
    for acc in accounts:
        try:
            src = _source(acc)
        except AuthExpired:
            all_ok &= _report(acc.name, log_auth_failure(store, acc.id))
            continue
        today = local_today(acc.timezone)
        all_ok &= _report(acc.name, sync_account(store, acc.id, src, today))
    if not all_ok:
        raise typer.Exit(1)


@app.command()
def backfill(name: str, days: Annotated[int, typer.Option(min=1)] = 365) -> None:
    """补拉历史数据，可中断后重新运行继续。"""
    store = _store()
    acc = _need(store, name)
    try:
        src = _source(acc)
    except AuthExpired:
        _report(name, log_auth_failure(store, acc.id))
        raise typer.Exit(1) from None
    today = local_today(acc.timezone)
    if not _report(name, backfill_account(store, acc.id, src, today, days)):
        raise typer.Exit(1)


@app.command("import-raw")
def import_raw(name: str, path: Path) -> None:
    """导入 scripts/backfill_raw.py 保存的原始 JSON 目录。"""
    store = _store()
    acc = _need(store, name)

    def show(done: int, total: int) -> None:
        if total and (done % 100 == 0 or done == total):
            typer.echo(f"  {done}/{total}")

    n = import_raw_dir(store, acc.id, path, progress=show, batch=100)
    typer.echo(f"✓ {name}: 导入 {n} 个文件")


@app.command()
def status() -> None:
    """每个账号的数据覆盖范围、缺失天数、最近一次同步结果（不显示任何健康数值）。"""
    store = _store()
    for acc in store.list_accounts():
        nick = f" · {acc.garmin_display_name}" if acc.garmin_display_name else ""
        bound = "" if acc.bound_at else "，未绑定"
        typer.echo(f"== {acc.name}{nick}（{acc.region}，{acc.timezone}{bound}）")
        for table in ("daily_hrv", "daily_sleep", "daily_stats"):
            days = sorted(str(r["day"]) for r in store.query(acc.id, table))
            if not days:
                typer.echo(f"  {table}: 无数据")
                continue
            span = (date.fromisoformat(days[-1]) - date.fromisoformat(days[0])).days + 1
            typer.echo(
                f"  {table}: {days[0]} ~ {days[-1]}，{len(days)} 天，缺 {span - len(days)} 天"
            )
        typer.echo(f"  activity: {len(store.query(acc.id, 'activity'))} 条")
        logs = store.query(acc.id, "sync_log")
        if logs:
            last = logs[-1]
            typer.echo(
                f"  最近同步: {last['finished_at']}，成功 {last['days_ok']} 天，"
                f"失败 {last['days_failed']} 天，错误 {last['error'] or '无'}"
            )


# ---------------------------------------------------------------- 网页用户


def _ask_password() -> str:
    pw = typer.prompt("网页登录密码", hide_input=True)
    again = typer.prompt("再输入一次", hide_input=True)
    if pw != again:
        typer.echo("✗ 两次输入的密码不一致", err=True)
        raise typer.Exit(1)
    return str(pw)


@user_app.command("add")
def user_add(
    username: str,
    account: Annotated[str, typer.Option(help="关联的 Garmin 账号名")],
    display_name: Annotated[str | None, typer.Option(help="显示名，默认为用户名")] = None,
    admin: Annotated[bool, typer.Option("--admin", help="可以查看全家人的同步状态")] = False,
) -> None:
    """创建网页登录用户（交互输入密码两次）。"""
    from garmin_recovery.web.users import UserStore

    us = UserStore(_store())
    if _store().get_account(account) is None:
        typer.echo(f"✗ Garmin 账号 {account} 不存在", err=True)
        raise typer.Exit(2)
    if any(u["username"] == username for u in us.list_users()):
        typer.echo(f"✗ 用户 {username} 已存在", err=True)
        raise typer.Exit(1)
    password = _ask_password()
    try:
        us.add_user(username, password, account, display_name=display_name, is_admin=admin)
    except ValueError as e:
        typer.echo(f"✗ {e}", err=True)
        raise typer.Exit(1) from None
    typer.echo(f"✓ 已创建用户 {username}（Garmin 账号 {account}{'，管理员' if admin else ''}）")


@user_app.command("passwd")
def user_passwd(username: str) -> None:
    """修改网页登录密码。"""
    from garmin_recovery.web.users import UserStore

    us = UserStore(_store())
    if not any(u["username"] == username for u in us.list_users()):
        typer.echo(f"✗ 用户 {username} 不存在", err=True)
        raise typer.Exit(1)
    us.set_password(username, _ask_password())
    typer.echo(f"✓ 已修改 {username} 的密码")


@user_app.command("list")
def user_list() -> None:
    """列出网页用户（不显示密码）。"""
    from garmin_recovery.web.users import UserStore

    for u in UserStore(_store()).list_users():
        flag = "（管理员）" if u["is_admin"] else ""
        typer.echo(f"{u['username']}  →  {u['account']}  {u['display_name']}{flag}")


@app.command()
def serve(
    host: Annotated[str, typer.Option()] = "127.0.0.1",
    port: Annotated[int, typer.Option()] = 8000,
) -> None:
    """启动网页服务。"""
    import os

    import uvicorn

    from garmin_recovery.web.app import create_app

    secure = os.getenv("WEB_COOKIE_SECURE", "0") == "1"
    uvicorn.run(create_app(_store(), cookie_secure=secure), host=host, port=port)


@app.command()
def run(
    host: Annotated[str, typer.Option()] = "0.0.0.0",  # noqa: S104 - 容器内监听所有地址
    port: Annotated[int, typer.Option()] = 8000,
) -> None:
    """容器入口：Web 服务 + 后台定时同步（SYNC_TIMES，默认 09:00,21:00；时区 TZ）和每日备份。"""
    import os
    import threading
    from datetime import date as _date

    import uvicorn

    from garmin_recovery.backup import backup
    from garmin_recovery.ingest.garmin import GarminSource, default_tokenstore
    from garmin_recovery.jobs import SyncManager
    from garmin_recovery.scheduler import DEFAULT_TIMES, parse_times, run_forever
    from garmin_recovery.web.app import create_app

    times = parse_times(os.getenv("SYNC_TIMES", DEFAULT_TIMES))
    tz = os.getenv("TZ", "Asia/Shanghai")
    path = config.db_path()

    def factory(acc: Account) -> GarminSource:
        return GarminSource(acc.region, acc.tokenstore or default_tokenstore(acc.name))

    manager = SyncManager(path, factory, times=times, tz=tz)

    def job() -> None:
        # 定时任务：同步所有账号（正在手动同步的账号跳过），然后备份（同步出错也备份）
        try:
            manager.run_scheduled()
        finally:
            backup(path, path.parent / "backups", _date.today())

    threading.Thread(target=run_forever, args=(job, times, tz), daemon=True, name="sync").start()
    secure = os.getenv("WEB_COOKIE_SECURE", "0") == "1"
    app_ = create_app(
        Store(path),
        cookie_secure=secure,
        sync_manager=manager,
        garmin_login=make_garmin_login(),
        food_vision=make_food_vision(),
    )
    uvicorn.run(app_, host=host, port=port)
