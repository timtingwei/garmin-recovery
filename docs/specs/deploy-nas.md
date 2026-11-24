# 规格：部署到家庭 NAS（deploy-nas）

- 状态：已完成（2026-11-21，PR #16 #18 #20 #21）
- 分支：feat/deploy-nas
- 依赖：web（serve 命令）、ingest-garmin（sync 命令）
- 相关：ADR-005

## 目标
在家里 NAS 的 Docker 上运行整个应用：家人用 `http://192.168.88.252:8787` 访问；
每天自动同步 Garmin 数据；容器重建不丢数据；开发服务器上已有的数据能迁移过去。

## 非目标
- 不做 HTTPS、不做公网访问（ADR-005）
- 不做自动更新镜像（用户在 Container Station 里手动拉取新版本）
- 不依赖 SSH：所有部署步骤都能在威联通 Container Station 的网页界面完成

## 镜像与容器
- `Dockerfile`：基于 `python:3.12-slim`，用 uv 安装依赖（锁定 uv.lock），以非 root 用户运行
- 目标架构 `linux/amd64`：NAS 是威联通 TS-464C（Intel Celeron N5095，x86-64）。开发服务器是 arm64，所以用 buildx 交叉构建
- 一个容器里运行两个进程，由一个小的入口脚本管理：
  1. `garmin-recovery serve --host 0.0.0.0 --port 8000`
  2. 定时同步：每天本地时间 09:00 和 21:00 运行 `garmin-recovery sync`（不写账号名，同步所有账号）。
     用 Python 写的简单调度循环，不依赖系统 cron
- 任何一个进程退出，容器退出，由 Docker 的 `restart: unless-stopped` 拉起
- 健康检查：`GET /api/health` 返回 200（不需要登录，不含任何数据）

## 数据卷（挂载到 NAS 上的一个目录，例如 `/share/Container/garmin-recovery/`）
```
/data/garmin.db            SQLite 数据库
/data/raw/<账号>/           backfill_raw.py 的原始 JSON（迁移用，导入后可以删除）
/data/tokens/<账号>/        Garmin token（每个账号一个目录，GARMIN_TOKEN_DIR=/data/tokens）
```
- 容器内 `GARMIN_DB_PATH=/data/garmin.db`；账号的默认 tokenstore 改为 `$GARMIN_TOKEN_DIR/<账号名>`
  （未设置 GARMIN_TOKEN_DIR 时仍是 `~/.garminconnect-<账号名>`）
- 文件权限：数据目录只对容器用户可读写

## docker-compose.yml
```yaml
services:
  garmin-recovery:
    image: ghcr.io/timtingwei/garmin-recovery:latest
    ports: ["8787:8000"]
    volumes: ["/share/Container/garmin-recovery:/data"]
    environment:
      TZ: Asia/Shanghai
      GARMIN_DB_PATH: /data/garmin.db
      GARMIN_TOKEN_DIR: /data/tokens
      WEB_COOKIE_SECURE: "0"
    restart: unless-stopped
```

## 首次部署与迁移步骤（写进 docs/deploy.md）
1. 在 NAS 上创建数据目录，复制 docker-compose.yml
2. 构建或导入镜像，`docker compose up -d`
3. 迁移数据：复制 `data/raw/me/` 到数据目录的 `raw/me/`，在容器里运行 `garmin-recovery import-raw me /data/raw/me`
4. 在容器里为每个 Garmin 账号登录一次（本人输入密码）：`docker compose exec garmin-recovery garmin-recovery login <账号>`
5. 创建网页用户：`docker compose exec garmin-recovery garmin-recovery user add <用户名> --account <账号> [--admin]`
6. 家人的 Garmin 账号：`account add` → 她本人 `login` → `backfill <账号> --days 365`
7. 浏览器打开 `http://192.168.88.252:8787` 验证

## 备份
- 每天同步后，用 SQLite 的在线备份 API 把数据库复制到 `/data/backups/garmin-YYYY-MM-DD.db`，保留最近 14 份
- NAS 自身的快照或备份功能覆盖整个数据目录

## 实现约定（2026-11-21，Lead 补充）
- **一个进程**：新命令 `garmin-recovery run [--host 0.0.0.0] [--port 8000]`，在主线程运行 Web 服务，
  在后台线程运行调度器。调度器捕获所有任务异常并记日志，不会退出；Web 服务退出时容器退出（由 Docker 重启）。
  这样比两个进程加入口脚本更简单，满足"任一部分出问题容器能恢复"的要求
- `garmin_recovery/scheduler.py`（纯逻辑可测试）：
  - `next_run(now: datetime, times: Sequence[time], tz: str) -> datetime`：now 之后最近的一个本地时刻（严格晚于 now），返回带时区的 UTC 时间
  - `run_forever(job, times, tz, *, now=..., sleep=..., max_runs=None) -> None`：循环"等到下一个时刻 → 执行 job"；
    job 抛异常时记日志并继续；`max_runs` 供测试使用
  - 同步时刻来自环境变量 `SYNC_TIMES`（默认 `09:00,21:00`），时区来自 `TZ`（默认 Asia/Shanghai）
- 每次定时任务：`sync_all(store)` 依次同步所有账号（每个账号按自己的时区计算"今天"，认证失效时写 sync_log，与 CLI 的 sync 行为一致），
  然后 `backup(db_path, backup_dir, today, keep=14)`
- `garmin_recovery/backup.py`：`backup(db_path: Path, dest_dir: Path, today: date, keep: int = 14) -> Path`，
  用 SQLite 在线备份 API 写 `garmin-YYYY-MM-DD.db`（同一天重复运行则覆盖），只保留按日期最新的 keep 份
- token 目录：设置 `GARMIN_TOKEN_DIR` 时，账号默认 tokenstore 为 `$GARMIN_TOKEN_DIR/<账号名>`
- `/api/health` 已在 web 中实现，Dockerfile 的 HEALTHCHECK 使用它
- 镜像：`Dockerfile` 基于 `python:3.12-slim`，用 uv 按 uv.lock 安装（不装 dev 依赖），以非 root 用户 `app`（uid 1000）运行，
  `VOLUME /data`，`EXPOSE 8000`，`CMD ["garmin-recovery", "run", "--host", "0.0.0.0", "--port", "8000"]`
- GitHub Actions `.github/workflows/docker.yml`：pull_request 时运行测试并构建镜像（不推送）；push 到 main 时测试通过后构建并推送
  `ghcr.io/timtingwei/garmin-recovery:latest` 和 `:sha-<7 位>`，平台 linux/amd64，使用 GITHUB_TOKEN（packages: write）

## 规格缺口决议（2026-11-21，Tester 提出，Lead 决定）
1. `scheduler.parse_times(text) -> list[time]` 解析 SYNC_TIMES（逗号分隔、允许空格、`9:00` 也可），非法值抛 ValueError；
   `run` 命令读取 `SYNC_TIMES`（默认 `09:00,21:00`）和 `TZ`（默认 `Asia/Shanghai`）
2. 定时任务 `scheduled_job(store, db_path, source_factory)`（放在 `garmin_recovery.scheduler`）：先 `sync_all`，然后**无论同步是否出错都备份**；
   备份目录 = 数据库所在目录下的 `backups/`
3. `sync_all(store, source_factory, *, now=None, sleep=time.sleep) -> dict[str, SyncResult]`（键为账号名）；
   生产环境的 source_factory 为 `lambda acc: GarminSource(acc.region, tokenstore)`
4. 仓库里不放 docker-compose.yml，compose 示例只在 docs/deploy.md 中
5. 数据迁移统一用 `import-raw`（复制 data/raw/<账号>/ 后导入），不直接复制数据库文件
6. next_run：times 为空或 now 不带时区时抛 ValueError
7. 镜像私有、amd64、重建容器后数据还在，这些由 GitHub Actions 构建和用户在 NAS 上部署时验证

## 审查修复第 1 轮（2026-11-21，Codex 审查 PR #16，Lead 决定）
1. **[P1] 数据卷权限**：NAS 上用 File Station 建的目录属于 NAS 用户，容器内 uid 1000 无法写入，容器启动失败。
   改为：镜像的入口脚本 `docker-entrypoint.sh` 以 root 启动，只做两件事——创建 `/data/tokens`、`/data/backups`，
   把 `/data` 的所有者改为 app（uid 1000）——然后用 `setpriv` 降权为 app 再 `exec` 真正的命令。
   程序本身仍以非 root 运行；用户在 NAS 上不需要额外设置权限。
   Dockerfile 因此不再以 `USER app` 结尾（入口脚本需要 root 来修正权限）；以 app 身份运行由入口脚本保证。
   如果容器本身就以非 root 启动（例如用户在 compose 里指定了 user），入口脚本直接执行命令，不做任何修改

## 审查修复第 2 轮（2026-11-21，Lead 自查）
1. **容器终端里的命令以 root 运行**：Container Station 的终端默认是 root，`login`、`import-raw`、`account add`、`user add`、
   `backfill`、`sync` 创建的 token 和数据库文件会属于 root，之后以 app 运行的定时同步读不了，自动同步失败。
   改为：镜像设置环境变量 `GARMIN_RUN_AS=app`；CLI 启动时如果当前是 root 且设置了 `GARMIN_RUN_AS`，
   就用 `setpriv` 切换为该用户后重新执行同一条命令（`os.execvp`）。没有设置该变量（开发环境）或已经是非 root 时，行为不变。
   `run` 命令由入口脚本降权启动，不受影响

## 镜像来源变更（2026-11-21，ADR-007）
国内从 ghcr.io 拉取极慢，NAS 改为从阿里云容器镜像服务拉取：`crpi-3sy2r1sh2xx12tuw.cn-hangzhou.personal.cr.aliyuncs.com/timtingwei/garmin-recovery:latest`。
docs/deploy.md 的 compose 示例使用阿里云镜像；ghcr.io 作为备选写在文档里。CI 在设置了阿里云变量时同时推送两处

## 验收标准
- [ ] `docker buildx build --platform linux/amd64` 成功
- [ ] 应用进程以非 root 用户 app（uid 1000）运行（由入口脚本降权保证；入口脚本只在启动时短暂以 root 修正 /data 权限）
- [ ] 容器启动后 /api/health 返回 200；Web 页面可以打开
- [ ] 删除并重建容器后，数据库、token、用户都还在
- [ ] 调度器在设定时间触发 sync（测试时注入假时钟，不真的等待）；一次同步失败不影响下一次
- [ ] 任一进程退出时容器退出（由 Docker 重启）
- [ ] GARMIN_TOKEN_DIR 设置后，token 存在 `$GARMIN_TOKEN_DIR/<账号>`；没设置时行为与现在一致
- [ ] 备份：每天生成一份，超过 14 份时删除最旧的；备份文件可以正常打开
- [ ] 镜像里不包含 data/、.env、token、测试数据（.dockerignore）
- [ ] docs/deploy.md 按步骤能从零部署成功（Lead 在 NAS 上实际走一遍，或由用户走一遍）

## 已确定（2026-11-21 用户提供）
- NAS：威联通 QNAP TS-464C（Intel，x86-64），Container Station 运行 Docker
- 端口：8787 → 访问地址 http://192.168.88.252:8787
- 数据目录：/share/Container/garmin-recovery（与用户已有容器 /share/Container/mt_photos 的习惯一致）

## 镜像构建与分发（用户决定：GitHub 构建）
- `.github/workflows/docker.yml`：main 分支每次合并后，GitHub Actions 用 buildx 构建 `linux/amd64` 镜像，
  推送到 GitHub 私有镜像仓库：`ghcr.io/timtingwei/garmin-recovery:latest` 和 `:sha-<提交前 7 位>`
- 构建前先跑 pytest、ruff、mypy，任何一项失败都不推送镜像
- 镜像保持私有。NAS 拉取时需要 GitHub 个人访问令牌（只勾 `read:packages` 权限），在 Container Station 的镜像仓库设置里登记一次
- 回滚：在 Container Station 把镜像标签改成之前的 `sha-xxxxxxx` 即可

## 部署方式（用户决定：不用 SSH）
- 开发服务器连不到 NAS，Claude 不直接部署；部署步骤写在 **docs/deploy.md**，用户按步骤在 Container Station 网页界面操作
- 需要在容器里执行的命令（login、user add、import-raw）通过 Container Station 里容器的"终端"执行
- 迁移数据：用 File Station 或 SMB 把开发服务器上的 `data/raw/<账号>/` 复制到 NAS 的 `/share/Container/garmin-recovery/raw/`，
  再在容器终端里 `import-raw`（不复制数据库文件，避免版本不一致）

## 补充验收标准
- [ ] 合并到 main 后，GitHub Actions 自动构建并推送 latest 和 sha 两个标签；测试失败时不推送
- [ ] 推送的镜像是私有的，架构为 linux/amd64
- [ ] docs/deploy.md 中每一步都能在 Container Station 网页界面完成，不需要 SSH
