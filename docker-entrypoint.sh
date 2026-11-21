#!/bin/sh
# 容器入口（docs/specs/deploy-nas.md「审查修复第 1 轮」）：
# NAS 上挂载的 /data 目录通常属于 NAS 用户，程序用户 app（uid 1000）写不进去。
# 以 root 启动时：只修正 /data 的所有者，然后立刻降权为 app 运行真正的命令。
# 以非 root 启动时（例如 compose 里指定了 user）：什么都不改，直接运行。
set -e

if [ "$(id -u)" = "0" ]; then
    mkdir -p /data/tokens /data/backups
    chown -R app:app /data
    exec setpriv --reuid=app --regid=app --init-groups "$@"
fi

exec "$@"
