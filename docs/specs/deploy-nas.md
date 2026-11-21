# 规格：部署到家庭 NAS（deploy-nas）

- 状态：草稿（NAS 信息已提供；镜像分发方式和 SSH 待定）
- 分支：feat/deploy-nas
- 依赖：web（serve 命令）、ingest-garmin（sync 命令）
- 相关：ADR-005

## 目标
在家里 NAS 的 Docker 上运行整个应用：家人用 `http://192.168.88.252:8787` 访问；
每天自动同步 Garmin 数据；容器重建不丢数据；开发服务器上已有的数据能迁移过去。

## 非目标
- 不做 HTTPS、不做公网访问（ADR-005）
- 不做自动更新镜像（手动 `docker compose pull && up -d`）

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
    image: garmin-recovery:latest     # 在 NAS 上构建，或从开发机构建后导入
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
3. 迁移数据（二选一）：
   - **直接复制**开发服务器上的 `data/garmin.db` 到数据目录（最快）
   - 或复制 `data/raw/me/` 后在容器里运行 `garmin-recovery import-raw me /data/raw/me`
4. 在容器里为每个 Garmin 账号登录一次（本人输入密码）：`docker compose exec garmin-recovery garmin-recovery login <账号>`
5. 创建网页用户：`docker compose exec garmin-recovery garmin-recovery user add <用户名> --account <账号> [--admin]`
6. 家人的 Garmin 账号：`account add` → 她本人 `login` → `backfill <账号> --days 365`
7. 浏览器打开 `http://192.168.88.252:8787` 验证

## 备份
- 每天同步后，用 SQLite 的在线备份 API 把数据库复制到 `/data/backups/garmin-YYYY-MM-DD.db`，保留最近 14 份
- NAS 自身的快照或备份功能覆盖整个数据目录

## 验收标准
- [ ] `docker buildx build --platform linux/amd64` 成功
- [ ] 容器以非 root 用户运行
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

## 开放问题
1. **SSH**：在威联通"控制台 → 网络和文件服务 → Telnet/SSH"里开启 SSH。
   另外，开发服务器（192.168.5.15，不在 192.168.88.x 网段）目前连不到 NAS，所以 Claude 无法直接 SSH 部署
2. **镜像怎么上 NAS**（建议选 A）：
   - A. GitHub Actions 构建 amd64 镜像，推送到 GitHub 私有镜像仓库（ghcr.io），NAS 上 `docker compose pull`。
     以后更新只需在 NAS 上执行一条命令
   - B. 在 NAS 上 `git clone` 仓库后直接 `docker compose build`
   - C. 在开发服务器构建，导出 tar 文件，拷到 NAS 后 `docker load`
