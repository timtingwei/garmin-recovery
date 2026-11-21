"""命令行入口。只做参数解析和输出，逻辑都在 sync.py 和 Store 里。"""

from __future__ import annotations

import logging
from datetime import date
from pathlib import Path
from typing import Annotated

import typer

from garmin_recovery import config
from garmin_recovery.ingest.source import AuthExpired
from garmin_recovery.storage.db import Account, Store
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


@app.callback()
def main(verbose: Annotated[bool, typer.Option("--verbose", "-v")] = False) -> None:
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


@app.command()
def login(name: str) -> None:
    """本人交互输入 Garmin 密码，只保存 token。"""
    from garmin_recovery.ingest.garmin import interactive_login

    acc = _need(_store(), name)
    try:
        interactive_login(acc.region, _tokenstore(acc))
    except AuthExpired:
        typer.echo("✗ 登录失败，请检查账号、密码和区域设置", err=True)
        raise typer.Exit(1) from None
    typer.echo("✓ 登录成功，token 已保存")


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
    n = import_raw_dir(store, acc.id, path)
    typer.echo(f"✓ {name}: 导入 {n} 个文件")


@app.command()
def status() -> None:
    """每个账号的数据覆盖范围、缺失天数、最近一次同步结果（不显示任何健康数值）。"""
    store = _store()
    for acc in store.list_accounts():
        typer.echo(f"== {acc.name}（{acc.region}，{acc.timezone}）")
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
