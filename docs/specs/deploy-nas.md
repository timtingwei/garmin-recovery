# 规格：部署到家庭 NAS（deploy-nas）

- 状态：草稿（等用户提供 NAS 信息，见开放问题）
- 分支：feat/deploy-nas
- 依赖：web（serve 命令）、ingest-garmin（sync 命令）
- 相关：ADR-005

## 目标
在家里 NAS 的 Docker 上运行整个应用：家人用 `http://192.168.88.252:<端口>` 访问；
每天自动同步 Garmin 数据；容器重建不丢数据；开发服务器上已有的数据能迁移过去。

## 非目标
- 不做 HTTPS、不做公网访问（ADR-005）
- 不做自动更新镜像（手动 `docker compose pull && up -d`）

## 镜像与容器
- `Dockerfile`：基于 `python:3.12-slim`，用 uv 安装依赖（锁定 uv.lock），以非 root 用户运行
- 支持 `linux/amd64` 和 `linux/arm64` 两种架构（具体用哪种看 NAS 的 CPU）
- 一个容器里运行两个进程，由一个小的入口脚本管理：
  1. `garmin-recovery serve --host 0.0.0.0 --port 8000`
  2. 定时同步：每天本地时间 09:00 和 21:00 运行 `garmin-recovery sync`（不写账号名，同步所有账号）。
     用 Python 写的简单调度循环，不依赖系统 cron
- 任何一个进程退出，容器退出，由 Docker 的 `restart: unless-stopped` 拉起
- 健康检查：`GET /api/health` 返回 200（不需要登录，不含任何数据）

## 数据卷（挂载到 NAS 上的一个目录，例如 `/volume1/docker/garmin-recovery/`）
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
    ports: ["<端口>:8000"]
    volumes: ["/volume1/docker/garmin-recovery:/data"]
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
7. 浏览器打开 `http://192.168.88.252:<端口>` 验证

## 备份
- 每天同步后，用 SQLite 的在线备份 API 把数据库复制到 `/data/backups/garmin-YYYY-MM-DD.db`，保留最近 14 份
- NAS 自身的快照或备份功能覆盖整个数据目录

## 验收标准
- [ ] `docker build` 在 amd64 和 arm64 上都能成功（用 buildx 验证）
- [ ] 容器以非 root 用户运行
- [ ] 容器启动后 /api/health 返回 200；Web 页面可以打开
- [ ] 删除并重建容器后，数据库、token、用户都还在
- [ ] 调度器在设定时间触发 sync（测试时注入假时钟，不真的等待）；一次同步失败不影响下一次
- [ ] 任一进程退出时容器退出（由 Docker 重启）
- [ ] GARMIN_TOKEN_DIR 设置后，token 存在 `$GARMIN_TOKEN_DIR/<账号>`；没设置时行为与现在一致
- [ ] 备份：每天生成一份，超过 14 份时删除最旧的；备份文件可以正常打开
- [ ] 镜像里不包含 data/、.env、token、测试数据（.dockerignore）
- [ ] docs/deploy.md 按步骤能从零部署成功（Lead 在 NAS 上实际走一遍，或由用户走一遍）

## 开放问题（需要用户提供）
1. **NAS 的品牌和型号**（群晖、威联通、Unraid 等）、**CPU 架构**（Intel/AMD 还是 ARM）
2. **想用哪个端口**？建议 8787（避开常见的 80、8080、5000/5001）
3. **数据目录放在哪里**？例如群晖的 `/volume1/docker/garmin-recovery`
4. 镜像怎么上 NAS：在 NAS 上直接 `docker build`（需要 NAS 能 SSH），还是在开发服务器构建后导出 tar 再导入？
5. 我（Claude）能不能 SSH 到 NAS 上操作部署？不能的话，我写好步骤，由你在 NAS 上执行
