#!/bin/sh
# code-init 容器入口：把镜像里的代码与静态成品权威铺进 code 命名卷
# （先清再铺，避免上一版带 hash 的遗留资源）。卷布局与重跑时机见 handbook/deploy.md。

set -e

SRC=/opt/netops
CODE_DIR=/app

# 代码 + 静态成品（frontend/dist 与 www）→ code 卷（app / worker / consumer / beat 以 /app:ro 使用）
rm -rf "${CODE_DIR:?}/"*
cp -a "${SRC}/code/." "${CODE_DIR}/"

echo "code initialized: code=$(find "${CODE_DIR}" -type f | wc -l) files"
