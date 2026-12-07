#!/bin/sh
set -e

# 启动前确保 SQLite 表结构与内置样例批次就绪（幂等）。
# 官方 python 镜像中 python3 一定存在。
python3 -m app.cli bootstrap

exec "$@"
