"""deploy-nas 的静态检查（开发服务器上没有 Docker，镜像构建由 GitHub Actions 验证）。

读取 Dockerfile、.dockerignore、.github/workflows/docker.yml、docs/deploy.md、docker-compose.yml
的文本，对照 docs/specs/deploy-nas.md「镜像与容器」「实现约定」「镜像构建与分发」检查。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
IMAGE = "ghcr.io/timtingwei/garmin-recovery"
ALIYUN_HOST = "crpi-3sy2r1sh2xx12tuw.cn-hangzhou.personal.cr.aliyuncs.com"
ALIYUN_IMAGE = f"{ALIYUN_HOST}/timtingwei/garmin-recovery"
CMD = ["garmin-recovery", "run", "--host", "0.0.0.0", "--port", "8000"]  # noqa: S104


def read(rel: str) -> str:
    path = ROOT / rel
    assert path.is_file(), f"{rel} 不存在"
    return path.read_text(encoding="utf-8")


def yaml_load(text: str) -> Any:
    yaml = pytest.importorskip("yaml")
    return yaml.safe_load(text)


# ================================================================ Dockerfile


def instructions() -> list[tuple[str, str]]:
    """Dockerfile 指令列表 [(指令大写, 参数)]，处理续行和注释。"""
    lines: list[str] = []
    buf = ""
    for raw in read("Dockerfile").splitlines():
        line = raw.strip()
        if not buf and (not line or line.startswith("#")):
            continue
        if line.startswith("#"):
            continue
        if line.endswith("\\"):
            buf += line[:-1] + " "
            continue
        lines.append(buf + line)
        buf = ""
    if buf:
        lines.append(buf)
    out = []
    for line in lines:
        op, _, arg = line.partition(" ")
        out.append((op.upper(), arg.strip()))
    return out


def args_of(op: str) -> list[str]:
    return [a for o, a in instructions() if o == op]


def test_dockerfile_final_base_is_python_312_slim() -> None:
    froms = args_of("FROM")
    assert froms, "缺少 FROM"
    image = froms[-1].split()[0]
    assert re.fullmatch(r"python:3\.12-slim(@sha256:[0-9a-f]+)?", image), froms[-1]


def test_dockerfile_runs_as_non_root_app_user() -> None:
    """规格「审查修复第 1 轮」：应用以 app（uid 1000）运行，由入口脚本降权保证。"""
    runs = args_of("RUN")
    assert any(
        re.search(r"\b(useradd|adduser)\b", r)
        and re.search(r"\b1000\b", r)
        and re.search(r"\bapp\b", r)
        for r in runs
    ), "要创建 uid 1000 的用户 app"

    entry = args_of("ENTRYPOINT")
    assert entry, "缺少 ENTRYPOINT"
    assert "docker-entrypoint.sh" in entry[-1], entry[-1]

    copies = [a for a in args_of("COPY") + args_of("ADD") if "docker-entrypoint.sh" in a]
    assert copies, "docker-entrypoint.sh 要 COPY 进镜像"
    chmod_on_copy = any(re.search(r"--chmod=0?[0-7]*[157][0-7]*\b", c) for c in copies)
    chmod_in_run = any(
        re.search(r"\bchmod\b", r)
        and "docker-entrypoint.sh" in r
        and re.search(r"(\+x|\b0?[0-7]?[157][0-7][0-7]\b)", r)
        for r in runs
    )
    assert chmod_on_copy or chmod_in_run, (
        "docker-entrypoint.sh 要可执行（COPY --chmod 或 chmod +x）"
    )

    # 入口脚本需要 root 修正 /data 权限：最后不能切到非 root 用户
    users = args_of("USER")
    if users:
        assert users[-1].split(":")[0] in ("root", "0"), (
            "入口脚本需以 root 启动，不要以 USER app 结尾"
        )


def test_dockerfile_healthcheck_uses_api_health() -> None:
    checks = args_of("HEALTHCHECK")
    assert checks, "缺少 HEALTHCHECK"
    hc = checks[-1]
    assert "/api/health" in hc
    assert "8000" in hc
    # python:3.12-slim 没有 curl/wget，若使用必须先安装
    text = read("Dockerfile")
    for tool in ("curl", "wget"):
        if re.search(rf"\b{tool}\b", hc):
            assert re.search(rf"apt-get install[^\n]*\b{tool}\b", text.replace("\\\n", " ")), (
                f"HEALTHCHECK 用了 {tool} 但镜像里没装"
            )


def test_dockerfile_expose_and_volume() -> None:
    assert any("8000" in a.split() for a in args_of("EXPOSE")), "缺少 EXPOSE 8000"
    vols = " ".join(args_of("VOLUME"))
    assert re.search(r'(^|[\s\["])/data($|[\s\]"])', vols), "缺少 VOLUME /data"


def test_dockerfile_cmd_is_run() -> None:
    cmds = args_of("CMD")
    assert cmds, "缺少 CMD"
    assert json.loads(cmds[-1]) == CMD


def test_dockerfile_installs_with_uv_from_lock_without_dev() -> None:
    runs = args_of("RUN")
    uv_runs = [r for r in runs if re.search(r"\buv (sync|pip install)\b", r)]
    assert uv_runs, "没有用 uv 安装依赖"
    assert any(re.search(r"--(frozen|locked)\b", r) for r in uv_runs), "要按 uv.lock 安装"
    assert all("--no-dev" in r for r in uv_runs if "uv sync" in r), "不能安装 dev 依赖"
    assert "uv.lock" in read("Dockerfile"), "镜像构建要用到 uv.lock"


# ================================================================ docker-entrypoint.sh


def entrypoint() -> str:
    """入口脚本文本：去掉注释行，合并续行。"""
    text = read("docker-entrypoint.sh")
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    return code.replace("\\\n", " ")


def test_entrypoint_shebang_and_set_e() -> None:
    text = read("docker-entrypoint.sh")
    assert text.splitlines()[0].strip() == "#!/bin/sh"
    assert re.search(r"^\s*set\s+-[a-z]*e", entrypoint(), flags=re.M), "要 set -e"


def test_entrypoint_checks_root() -> None:
    code = entrypoint()
    assert re.search(r"\bid\s+-u\b", code), "要用 id -u 判断是否 root"
    assert re.search(r"""(-eq|-ne|!?=)\s*["']?0["']?(\s|\]|;|$)""", code, flags=re.M)


def test_entrypoint_creates_data_dirs() -> None:
    code = entrypoint()
    mkdirs = " ".join(re.findall(r"\bmkdir\b[^\n]*", code))
    assert "/data/tokens" in mkdirs
    assert "/data/backups" in mkdirs


def test_entrypoint_chowns_data_to_app() -> None:
    chowns = re.findall(r"\bchown\b[^\n]*", entrypoint())
    assert any(re.search(r"\b(app|1000)\b", c) and "/data" in c for c in chowns), chowns


def test_entrypoint_drops_privileges_with_setpriv() -> None:
    lines = [ln for ln in entrypoint().splitlines() if re.search(r"\bsetpriv\b", ln)]
    assert lines, "要用 setpriv 降权"
    line = " ".join(lines)
    assert re.search(r"--reuid[= ](app|1000)\b", line), line
    assert re.search(r"--regid[= ](app|1000)\b", line), line
    assert re.search(r"--(init|clear)-groups\b", line), line


def test_entrypoint_execs_command_in_both_branches() -> None:
    code = entrypoint()
    assert re.search(r'\bexec\s+setpriv\b[^\n]*"\$@"', code), 'root 分支：exec setpriv ... "$@"'
    assert re.search(r'^\s*exec\s+"\$@"', code, flags=re.M), '非 root 分支：exec "$@"'


def test_entrypoint_does_not_loosen_permissions() -> None:
    code = entrypoint()
    assert not re.search(r"\bchmod\b[^\n]*\b0?777\b", code)
    assert not re.search(r"\bchmod\b[^\n]*\b[augo]*\+rwx\b", code)
    assert not re.search(r"\bchmod\b[^\n]*\bo\+w\b", code)


def test_entrypoint_non_root_execs_directly(tmp_path: Path) -> None:
    """当前用户非 root：入口脚本不修改任何东西，直接 exec 命令。"""
    script = ROOT / "docker-entrypoint.sh"
    assert script.is_file(), "docker-entrypoint.sh 不存在"
    if os.geteuid() == 0:
        pytest.skip("以 root 运行，无法验证非 root 分支")
    sh = shutil.which("sh")
    if sh is None:
        pytest.skip("没有 sh")
    proc = subprocess.run(  # noqa: S603
        [sh, str(script), "echo", "ok"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=10,
        env={"PATH": os.environ.get("PATH", "/usr/bin:/bin")},
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "ok"


# ================================================================ .dockerignore


@pytest.mark.parametrize(
    "required",
    [
        ("data", "data/", "/data", "/data/", "data/**"),
        (".env", "/.env", ".env*"),
        (".venv", ".venv/", "/.venv", "/.venv/"),
        (".git", ".git/", "/.git", "/.git/"),
        (".garminconnect*", "/.garminconnect*", "**/.garminconnect*"),
        ("tests", "tests/", "/tests", "/tests/"),
    ],
    ids=["data", "env", "venv", "git", "garminconnect", "tests"],
)
def test_dockerignore_excludes(required: tuple[str, ...]) -> None:
    entries = {
        line.strip()
        for line in read(".dockerignore").splitlines()
        if line.strip() and not line.strip().startswith("#")
    }
    assert entries & set(required), f".dockerignore 需要包含 {required[0]}"


# ================================================================ GitHub Actions


@pytest.fixture
def wf() -> dict[str, Any]:
    data = yaml_load(read(".github/workflows/docker.yml"))
    assert isinstance(data, dict)
    return data


def _on(wf: dict[str, Any]) -> dict[str, Any]:
    on = wf.get("on", wf.get(True))  # PyYAML 把裸 on 解析成 True
    if isinstance(on, list):
        return {k: None for k in on}
    assert isinstance(on, dict)
    return on


def _steps(wf: dict[str, Any]) -> list[tuple[str, dict[str, Any], dict[str, Any]]]:
    out = []
    for name, job in (wf.get("jobs") or {}).items():
        for step in job.get("steps") or []:
            out.append((name, job, step))
    return out


def _build_steps(wf: dict[str, Any]) -> list[tuple[str, dict[str, Any], dict[str, Any]]]:
    return [s for s in _steps(wf) if "docker/build-push-action" in str(s[2].get("uses", ""))]


def test_workflow_triggers(wf: dict[str, Any]) -> None:
    on = _on(wf)
    assert "pull_request" in on
    assert "push" in on
    push = on["push"] or {}
    assert "main" in (push.get("branches") or []), "push 要限定 main 分支"


def test_workflow_runs_checks(wf: dict[str, Any]) -> None:
    runs = " ".join(str(step.get("run", "")) for _, _, step in _steps(wf))
    assert "pytest" in runs
    assert "ruff" in runs
    assert "mypy" in runs


def test_workflow_builds_amd64_image(wf: dict[str, Any]) -> None:
    builds = _build_steps(wf)
    assert builds, "要用 docker/build-push-action 构建"
    for _, _, step in builds:
        assert "linux/amd64" in str((step.get("with") or {}).get("platforms", ""))
    assert any("setup-buildx-action" in str(s.get("uses", "")) for _, _, s in _steps(wf))


def test_workflow_push_only_on_main(wf: dict[str, Any]) -> None:
    for _, job, step in _build_steps(wf):
        push = (step.get("with") or {}).get("push", False)
        if push is False or str(push).lower() == "false":
            continue
        cond = " ".join(str(x) for x in (push, step.get("if", ""), job.get("if", "")))
        assert "github.event_name" in cond or "github.ref" in cond, (
            f"推送必须只在 push 到 main 时执行：{cond}"
        )
        if "github.ref" in cond:
            assert "refs/heads/main" in cond
        else:
            assert "'push'" in cond or '"push"' in cond
    assert any(
        (s.get("with") or {}).get("push") not in (None, False, "false")
        for _, _, s in _build_steps(wf)
    ), "没有任何推送步骤"


def test_workflow_tests_gate_the_push(wf: dict[str, Any]) -> None:
    jobs = wf.get("jobs") or {}
    test_jobs = {
        n
        for n, j in jobs.items()
        if any("pytest" in str(s.get("run", "")) for s in j.get("steps") or [])
    }
    for name, job, step in _build_steps(wf):
        if name in test_jobs:
            steps = job["steps"]
            idx = steps.index(step)
            assert any("pytest" in str(s.get("run", "")) for s in steps[:idx]), "测试要在构建前"
        else:
            needs = job.get("needs") or []
            needs = [needs] if isinstance(needs, str) else needs
            assert set(needs) & test_jobs, f"构建 job {name} 必须 needs 测试 job"


def test_workflow_image_name_and_tags() -> None:
    text = read(".github/workflows/docker.yml")
    assert IMAGE in text
    assert "latest" in text
    assert "sha-" in text or "type=sha" in text


def test_workflow_permissions(wf: dict[str, Any]) -> None:
    perms = [wf.get("permissions") or {}]
    perms += [j.get("permissions") or {} for j in (wf.get("jobs") or {}).values()]
    assert any(isinstance(p, dict) and p.get("packages") == "write" for p in perms)
    assert "GITHUB_TOKEN" in read(".github/workflows/docker.yml")


def _with(step: dict[str, Any]) -> dict[str, Any]:
    w = step.get("with") or {}
    assert isinstance(w, dict)
    return w


def _squash(s: object) -> str:
    return re.sub(r"\s+", "", str(s))


def test_workflow_logs_in_to_aliyun_only_on_main_with_vars(wf: dict[str, Any]) -> None:
    """ADR-007：设置了 vars.ALIYUN_REGISTRY 时，push 到 main 才登录阿里云。"""
    logins = [
        (job, step)
        for _, job, step in _steps(wf)
        if "docker/login-action" in str(step.get("uses", ""))
        and "vars.ALIYUN_REGISTRY" in str(_with(step).get("registry", ""))
    ]
    assert logins, "缺少登录阿里云（registry: vars.ALIYUN_REGISTRY）的步骤"
    for job, step in logins:
        cond = _squash(f"{step.get('if', '')} {job.get('if', '')}")
        assert "github.event_name=='push'" in cond, cond
        assert "github.ref=='refs/heads/main'" in cond, cond
        assert re.search(r"vars\.ALIYUN_REGISTRY!=''", cond), cond
        w = _with(step)
        assert _squash(w.get("username")) == "${{secrets.ALIYUN_REGISTRY_USERNAME}}"
        assert _squash(w.get("password")) == "${{secrets.ALIYUN_REGISTRY_PASSWORD}}"


def test_workflow_metadata_includes_aliyun_and_ghcr_images(wf: dict[str, Any]) -> None:
    metas = [s for _, _, s in _steps(wf) if "docker/metadata-action" in str(s.get("uses", ""))]
    assert metas, "要用 docker/metadata-action 生成标签"
    images = " ".join(str(_with(s).get("images", "")) for s in metas)
    env_image = str((wf.get("env") or {}).get("IMAGE", ""))
    assert IMAGE in images or ("env.IMAGE" in images and env_image == IMAGE), "ghcr 镜像要保留"
    lines = [ln.strip() for ln in images.splitlines()]
    aliyun = [
        ln
        for ln in lines
        if re.search(
            r"\$\{\{\s*vars\.ALIYUN_REGISTRY\s*\}\}/\$\{\{\s*vars\.ALIYUN_NAMESPACE\s*\}\}"
            r"/garmin-recovery\b",
            ln,
        )
    ]
    assert aliyun, f"images 要包含 vars.ALIYUN_REGISTRY/vars.ALIYUN_NAMESPACE 的镜像：{images}"
    for ln in aliyun:
        m = re.search(r",\s*enable=(.+)$", ln)
        assert m, f"阿里云镜像要带 enable= 条件：{ln}"
        assert "vars.ALIYUN_REGISTRY" in m.group(1), ln


def test_workflow_has_no_plaintext_secrets(wf: dict[str, Any]) -> None:
    """密码、令牌只能通过 secrets 引用，不能明文写在 workflow 里。"""
    for _, _, step in _steps(wf):
        for key, value in _with(step).items():
            if re.search(r"(password|token|secret)", str(key), flags=re.I):
                assert re.fullmatch(r"\$\{\{\s*secrets\.[A-Za-z0-9_]+\s*\}\}", str(value)), (
                    f"{step.get('name') or step.get('uses')}: {key} 必须引用 secrets"
                )
    text = read(".github/workflows/docker.yml")
    for line in text.splitlines():
        code = line.split("#", 1)[0]
        if re.search(r"(password|passwd|token)\s*[:=]", code, flags=re.I):
            assert "secrets." in code, f"疑似明文凭据：{line.strip()}"
        assert not re.search(r"docker\s+login\b[^\n]*\s(-p|--password)\s", code), line
    assert "ALIYUN_REGISTRY_PASSWORD" in text


# ================================================================ deploy.md / docker-compose


def _compose_blocks() -> list[dict[str, Any]]:
    blocks = re.findall(r"```ya?ml\n(.*?)```", read("docs/deploy.md"), flags=re.S)
    out = [yaml_load(b) for b in blocks if "services:" in b]
    compose = ROOT / "docker-compose.yml"
    if compose.is_file():
        out.append(yaml_load(compose.read_text(encoding="utf-8")))
    return out


def test_compose_examples_consistent() -> None:
    blocks = _compose_blocks()
    assert blocks, "docs/deploy.md 里要有 docker-compose 示例"
    for data in blocks:
        svc = data["services"]["garmin-recovery"]
        # 规格「镜像来源变更」（ADR-007）：compose 示例从阿里云拉取
        assert svc["image"] == f"{ALIYUN_IMAGE}:latest"
        assert [str(p) for p in svc["ports"]] == ["8787:8000"]
        assert svc["volumes"] == ["/share/Container/garmin-recovery:/data"]
        env = svc["environment"]
        assert env["GARMIN_DB_PATH"] == "/data/garmin.db"
        assert env["GARMIN_TOKEN_DIR"] == "/data/tokens"  # noqa: S105
        assert env["TZ"] == "Asia/Shanghai"
        assert str(env["WEB_COOKIE_SECURE"]) == "0"
        assert svc["restart"] == "unless-stopped"


def test_deploy_doc_mentions_address_and_backups() -> None:
    text = read("docs/deploy.md")
    assert "http://192.168.88.252:8787" in text
    assert "backups" in text
    assert "14" in text


def test_deploy_doc_keeps_ghcr_as_fallback() -> None:
    """规格「镜像来源变更」：ghcr.io 作为备选写在文档里。"""
    text = read("docs/deploy.md")
    assert ALIYUN_IMAGE in text
    assert IMAGE in text, "要保留 ghcr 镜像名作为备选"
    assert "备选" in text


def test_deploy_doc_registry_url_is_public_https() -> None:
    text = read("docs/deploy.md")
    assert f"https://{ALIYUN_HOST}" in text, "Registry 网址要以 https:// 开头"
    hosts = re.findall(r"crpi-[a-z0-9]+[\w.-]*aliyuncs\.com", text)
    assert hosts, "文档里要有阿里云 Registry 地址"
    for host in hosts:
        assert "-vpc" not in host, f"要用公网地址，不要用专有网络地址：{host}"
