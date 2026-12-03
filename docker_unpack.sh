#!/bin/bash
# 更新代码后的一键打包。不启动容器，不停本机 portal。
#
# 产物只有一个压缩包 dist/algorithm-web-linux.tar.gz，里面两种启动方式都在：
#   ./run.sh          Linux 可执行文件
#   ./docker_run.sh   加载包内 image/algorithm-web-image.tar 后用 Docker 启动
#
# 解压：tar -xzf algorithm-web-linux.tar.gz && cd algorithm-web-linux
#
# ALGORITHM_WEB_SKIP_CARGO=1   不重新编译 Rust
# ALGORITHM_WEB_SKIP_PACK=1    运行目录已是最新时，跳过 Cython 和 venv

set -euo pipefail

if [ "${1:-}" = "-h" ] || [ "${1:-}" = "--help" ]; then
  cat <<EOF
用法：./docker_unpack.sh
先 cargo build --release，再刷新 docker/image，构建 Docker 镜像，最后打进 dist/algorithm-web-linux.tar.gz。
跳过 Rust 编译：ALGORITHM_WEB_SKIP_CARGO=1 ./docker_unpack.sh
运行目录已打包过：ALGORITHM_WEB_SKIP_PACK=1 ./docker_unpack.sh
镜像名：ALGORITHM_WEB_IMAGE（默认 algorithm-web:local）
解压后：./run.sh 直接启动，./docker_run.sh 用包内镜像启动。
EOF
  exit 0
fi

cd "$(dirname "$0")"
ROOT=$(pwd)
IMAGE="${ALGORITHM_WEB_IMAGE:-algorithm-web:local}"
STAGE="$ROOT/docker/image"
TRUENO="$ROOT/model/trueno3_src-master-0.0.10"
DIST="$ROOT/dist"
BUNDLE="$DIST/algorithm-web-linux"
ARCHIVE="$DIST/algorithm-web-linux.tar.gz"
ARCHIVE_PARTIAL="$ARCHIVE.partial"
RUN_SRC="$ROOT/tools/pack/portable_run.sh"
DOCKER_RUN_SRC="$ROOT/tools/pack/portable_docker_run.sh"

cleanup() {
  rm -rf "$BUNDLE"
  rm -f "$ARCHIVE_PARTIAL"
}
trap cleanup EXIT

if [ ! -x /opt/python/bin/python3 ]; then
  echo "缺少 /opt/python/bin/python3" >&2
  exit 1
fi
if [ ! -d /opt/python/lib/python3.11 ]; then
  echo "缺少 /opt/python/lib/python3.11" >&2
  exit 1
fi
if [ ! -d "$TRUENO" ]; then
  echo "缺少 Trueno 目录：$TRUENO" >&2
  exit 1
fi
if [ ! -f "$RUN_SRC" ]; then
  echo "缺少启动脚本：$RUN_SRC" >&2
  exit 1
fi
if [ ! -f "$DOCKER_RUN_SRC" ]; then
  echo "缺少 Docker 启动脚本：$DOCKER_RUN_SRC" >&2
  exit 1
fi
if [ ! -f "$ROOT/Dockerfile" ]; then
  echo "缺少 Dockerfile" >&2
  exit 1
fi

if [ "${ALGORITHM_WEB_SKIP_CARGO:-0}" != "1" ]; then
  echo "编译 Rust 发布版本"
  cargo build --release --bin algorithm_web
fi
if [ ! -x "$ROOT/target/release/algorithm_web" ]; then
  echo "缺少 target/release/algorithm_web" >&2
  exit 1
fi

if [ "${ALGORITHM_WEB_SKIP_PACK:-0}" = "1" ] && [ -x "$STAGE/algorithm_web" ] && [ -x "$STAGE/venv/bin/python3" ]; then
  echo "沿用已有运行目录：$STAGE"
else
  echo "刷新运行目录（编译扩展并安装合并 venv）"
  /opt/python/bin/python3 "$ROOT/tools/pack/pack_runtime.py" \
    --root "$ROOT" \
    --binary "$ROOT/target/release/algorithm_web" \
    --dest "$STAGE"
fi

mkdir -p "$DIST"
if ! docker info >/dev/null 2>&1; then
  echo "Docker 守护进程没启动，无法把镜像打进压缩包。" >&2
  echo "请先执行：sudo service docker start" >&2
  exit 1
fi
echo "收集系统动态库"
/opt/python/bin/python3 "$ROOT/tools/pack/collect_host_libs.py" \
  --stage "$STAGE" \
  --extra /opt/python/lib/python3.11/lib-dynload
echo "构建镜像 $IMAGE"
docker build --network host -t "$IMAGE" "$ROOT"

echo "组装完整压缩包"
rm -rf "$BUNDLE"
if ! cp -al "$STAGE" "$BUNDLE"; then
  echo "运行目录硬链接失败，改为完整复制" >&2
  rm -rf "$BUNDLE"
  cp -a "$STAGE" "$BUNDLE"
fi
rm -rf "$BUNDLE/model/trueno3_src-master-0.0.10"
if ! cp -al "$TRUENO" "$BUNDLE/model/trueno3_src-master-0.0.10"; then
  echo "Trueno 硬链接失败，改为完整复制" >&2
  rm -rf "$BUNDLE/model/trueno3_src-master-0.0.10"
  cp -a "$TRUENO" "$BUNDLE/model/trueno3_src-master-0.0.10"
fi
rm -rf "$BUNDLE/opt-python"
cp -a /opt/python "$BUNDLE/opt-python"
rm -rf "$BUNDLE/sources"
mkdir -p "$BUNDLE/sources/database"
copy_sqlite() {
  src=$1
  dest=$2
  if [ ! -f "$src" ]; then
    return 0
  fi
  /opt/python/bin/python3 - "$src" "$dest" <<'PY'
import sqlite3
import sys

source = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
target = sqlite3.connect(sys.argv[2])
with target:
    source.backup(target)
source.close()
target.close()
PY
}
copy_sqlite "$ROOT/sources/database/todo.db" "$BUNDLE/sources/database/todo.db"
copy_sqlite "$ROOT/sources/database/weekly_sites.sqlite3" "$BUNDLE/sources/database/weekly_sites.sqlite3"
if [ ! -f "$BUNDLE/sources/database/todo.db" ]; then
  echo "警告：没有 sources/database/todo.db，解压后的登录账号是空的。" >&2
fi
cp "$RUN_SRC" "$BUNDLE/run.sh"
cp "$DOCKER_RUN_SRC" "$BUNDLE/docker_run.sh"
chmod +x "$BUNDLE/run.sh" "$BUNDLE/docker_run.sh" "$BUNDLE/algorithm_web"
mkdir -p "$BUNDLE/image"
echo "导出镜像到压缩包内"
docker save -o "$BUNDLE/image/algorithm-web-image.tar" "$IMAGE"
if [ ! -s "$BUNDLE/image/algorithm-web-image.tar" ]; then
  echo "镜像导出失败" >&2
  exit 1
fi

tar --owner=0 --group=0 -C "$DIST" -cf - algorithm-web-linux | gzip -1 > "$ARCHIVE_PARTIAL"
mv "$ARCHIVE_PARTIAL" "$ARCHIVE"

echo "完整压缩包：$ARCHIVE"
ls -lh "$ARCHIVE"
echo "解压：tar -xzf algorithm-web-linux.tar.gz && cd algorithm-web-linux"
echo "Linux 可执行文件启动：./run.sh"
echo "Docker 启动：./docker_run.sh"
