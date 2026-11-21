"""deploy-nas 审查修复第 2 轮：容器终端里以 root 执行的 CLI 命令自动降权为 GARMIN_RUN_AS。

接口约定（Lead）：
garmin_recovery.cli.maybe_drop_root(argv, *, geteuid=os.geteuid, environ=os.environ,
execvp=os.execvp) -> None
- environ 里 GARMIN_RUN_AS 非空且 geteuid() == 0 →
  execvp("setpriv", ["setpriv", "--reuid=<用户>", "--regid=<用户>", "--init-groups", *argv])
- 否则什么都不做
- CLI 在执行任何子命令前以 sys.argv 调用它
"""

from __future__ import annotations

import os
import shlex
import sys
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from garmin_recovery import cli
from garmin_recovery.storage.db import Store

ROOT = Path(__file__).resolve().parent.parent
ARGV = ["garmin-recovery", "account", "add", "x", "--region", "cn"]


class ExecCalled(Exception):  # noqa: N818
    """假 execvp 抛出，阻止命令继续执行。"""


class Recorder:
    def __init__(self, *, raise_exc: bool = False) -> None:
        self.calls: list[tuple[str, list[str]]] = []
        self.raise_exc = raise_exc

    def __call__(self, file: str, args: list[str]) -> None:
        self.calls.append((file, list(args)))
        if self.raise_exc:
            raise ExecCalled


def expected_call(user: str, argv: list[str]) -> tuple[str, list[str]]:
    return (
        "setpriv",
        ["setpriv", f"--reuid={user}", f"--regid={user}", "--init-groups", *argv],
    )


# ================================================================ maybe_drop_root 单元


def test_root_with_run_as_execs_setpriv() -> None:
    rec = Recorder()
    argv = list(ARGV)
    cli.maybe_drop_root(argv, geteuid=lambda: 0, environ={"GARMIN_RUN_AS": "app"}, execvp=rec)
    assert rec.calls == [expected_call("app", ARGV)]
    assert argv == ARGV  # 不修改传入的 argv


def test_root_with_run_as_other_user() -> None:
    rec = Recorder()
    cli.maybe_drop_root(
        ["garmin-recovery", "sync"], geteuid=lambda: 0, environ={"GARMIN_RUN_AS": "bob"}, execvp=rec
    )
    assert rec.calls == [expected_call("bob", ["garmin-recovery", "sync"])]


@pytest.mark.parametrize("environ", [{}, {"GARMIN_RUN_AS": ""}, {"OTHER": "app"}])
def test_root_without_run_as_does_nothing(environ: dict[str, str]) -> None:
    rec = Recorder()
    got = cli.maybe_drop_root(list(ARGV), geteuid=lambda: 0, environ=environ, execvp=rec)
    assert got is None
    assert rec.calls == []


@pytest.mark.parametrize("uid", [1000, 1, 65534])
def test_non_root_does_nothing(uid: int) -> None:
    rec = Recorder()
    got = cli.maybe_drop_root(
        list(ARGV), geteuid=lambda: uid, environ={"GARMIN_RUN_AS": "app"}, execvp=rec
    )
    assert got is None
    assert rec.calls == []


# ================================================================ CLI 入口集成


def _patch_root(monkeypatch: pytest.MonkeyPatch, rec: Recorder, run_as: str | None) -> None:
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(os, "execvp", rec)
    if run_as is None:
        monkeypatch.delenv("GARMIN_RUN_AS", raising=False)
    else:
        monkeypatch.setenv("GARMIN_RUN_AS", run_as)
    # 默认参数在定义时绑定，替换 os.* 不影响它们；按约定的关键字参数一并替换
    kwdefaults: dict[str, Any] | None = getattr(cli.maybe_drop_root, "__kwdefaults__", None)
    if kwdefaults:
        if "geteuid" in kwdefaults:
            monkeypatch.setitem(kwdefaults, "geteuid", lambda: 0)
        if "execvp" in kwdefaults:
            monkeypatch.setitem(kwdefaults, "execvp", rec)
    monkeypatch.setattr(sys, "argv", list(ARGV))


def test_cli_as_root_reexecs_before_running_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "g.db"
    monkeypatch.setattr(cli.config, "db_path", lambda: db)
    rec = Recorder(raise_exc=True)
    _patch_root(monkeypatch, rec, "app")

    r = CliRunner().invoke(cli.app, ARGV[1:])

    assert rec.calls == [expected_call("app", ARGV)], r.output
    assert isinstance(r.exception, ExecCalled)
    assert Store(db).get_account("x") is None  # 命令没有以 root 真正执行


def test_cli_as_root_without_run_as_runs_normally(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "g.db"
    monkeypatch.setattr(cli.config, "db_path", lambda: db)
    rec = Recorder(raise_exc=True)
    _patch_root(monkeypatch, rec, None)
    assert hasattr(cli, "maybe_drop_root")  # 接口存在

    r = CliRunner().invoke(cli.app, ARGV[1:])

    assert r.exit_code == 0, r.output
    assert rec.calls == []
    assert Store(db).get_account("x") is not None


# ================================================================ Dockerfile 静态


def _dockerfile_env() -> dict[str, str]:
    text = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    joined = text.replace("\\\n", " ")
    env: dict[str, str] = {}
    for raw in joined.splitlines():
        line = raw.strip()
        op, _, arg = line.partition(" ")
        if op.upper() != "ENV":
            continue
        parts = shlex.split(arg)
        if parts and "=" not in parts[0]:  # 旧语法 ENV KEY value
            env[parts[0]] = " ".join(parts[1:])
            continue
        for p in parts:
            k, _, v = p.partition("=")
            env[k] = v
    return env


def test_dockerfile_sets_garmin_run_as_app() -> None:
    assert _dockerfile_env().get("GARMIN_RUN_AS") == "app"
