#!/usr/bin/env bash
# 把本机生成的文件（例如日报网页版 HTML）交给人查看：复制到 ~/previews/，打印可直接复制的 scp 下载命令。
# 不启动任何服务，不开放端口。
#
# 用法：scripts/preview.sh <文件> [<文件>...]
#
# 配置（用户级，所有项目共用）：~/.config/preview/preview.env，或用环境变量 PREVIEW_CONFIG 指定别的路径
#   PREVIEW_SSH_HOST=100.x.x.x     # 你的电脑 ssh 到这台开发机时用的地址
#   PREVIEW_SSH_PORT=22            # 可选，缺省 22
#   PREVIEW_SSH_USER=              # 可选，缺省为当前用户
#   PREVIEW_DIR=~/previews         # 可选，存放目录
#   PREVIEW_DEST=~/Downloads/      # 可选，scp 命令里的本地目标目录
# 环境变量里的同名变量优先于配置文件。
set -euo pipefail

CONFIG="${PREVIEW_CONFIG:-$HOME/.config/preview/preview.env}"
KEYS='PREVIEW_SSH_HOST|PREVIEW_SSH_PORT|PREVIEW_SSH_USER|PREVIEW_DIR|PREVIEW_DEST'

if [ "$#" -lt 1 ]; then
  echo "用法：$0 <文件> [<文件>...]" >&2
  exit 2
fi

declare -A conf=()
if [ -f "$CONFIG" ]; then
  # 只读取上面列出的键，不执行文件内容
  while IFS='=' read -r key value; do
    value="${value%%#*}"; value="$(echo "$value" | xargs)"
    conf[$key]="$value"
  done < <(grep -E "^\s*($KEYS)\s*=" "$CONFIG" | sed 's/^\s*//; s/\s*=\s*/=/')
fi
pick() { local v="${!1:-}"; [ -n "$v" ] && echo "$v" || echo "${conf[$1]:-$2}"; }

HOST="$(pick PREVIEW_SSH_HOST "")"
PORT="$(pick PREVIEW_SSH_PORT 22)"
USER_NAME="$(pick PREVIEW_SSH_USER "$(id -un)")"
DIR="$(pick PREVIEW_DIR "$HOME/previews")"; DIR="${DIR/#\~/$HOME}"
DEST="$(pick PREVIEW_DEST "~/Downloads/")"

mkdir -p "$DIR"
names=()
for src in "$@"; do
  if [ ! -f "$src" ]; then
    echo "找不到文件：$src" >&2
    exit 2
  fi
  cp "$src" "$DIR"/
  names+=("$(basename "$src")")
done

rel="$DIR"; [[ "$DIR" == "$HOME"/* ]] && rel="~/${DIR#"$HOME"/}"
echo "已复制到 ${DIR}："
printf '  %s\n' "${names[@]}"
if [ -z "$HOST" ]; then
  cat >&2 <<HINT

还没配置 scp 地址：请在 $CONFIG 写入（你的电脑 ssh 到这台机器时用的地址和端口）：
  PREVIEW_SSH_HOST=<地址>
  PREVIEW_SSH_PORT=22
HINT
  exit 0
fi
echo
echo "在你的电脑上执行："
for n in "${names[@]}"; do
  echo "scp -P $PORT $USER_NAME@$HOST:$rel/$n $DEST"
done
