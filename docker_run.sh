#!/bin/sh
# 启动 AlgorithmWeb 容器。更新代码后重新打包镜像和完整压缩包：./docker_unpack.sh
# 镜像内：algorithm_web、合并 venv、已编译的 Python 扩展（Linux 上是 .so）。
# 不放入 Rust 源码和 .py。
# sources、缓存、Trueno 目录、/opt/python 外挂，不计入镜像体积。
set -e
cd "$(dirname "$0")"
ROOT=$(pwd)
IMAGE="${ALGORITHM_WEB_IMAGE:-algorithm-web:local}"
NAME="${ALGORITHM_WEB_NAME:-algorithm-web}"
PORT="${PORT:-3000}"
HOST_TMP="${ALGORITHM_WEB_TMP:-/tmp/algorithm-web}"
STAGE="$ROOT/docker/image"
TRUENO="$ROOT/model/trueno3_src-master-0.0.10"
mkdir -p "$HOST_TMP" "$ROOT/sources" "$ROOT/docker"
chmod 1777 "$HOST_TMP" 2>/dev/null || true

if [ ! -x "$ROOT/target/release/algorithm_web" ]; then
    echo "缺少 target/release/algorithm_web，请先 cargo build --release" >&2
    exit 1
fi
if [ ! -x /opt/python/bin/python3 ]; then
    echo "缺少 /opt/python/bin/python3，无法打包合并 venv" >&2
    exit 1
fi
if [ ! -d "$TRUENO" ]; then
    echo "缺少 Trueno 目录：$TRUENO" >&2
    exit 1
fi

if [ "${ALGORITHM_WEB_REBUILD:-0}" = "1" ] || [ ! -x "$STAGE/algorithm_web" ] || [ ! -x "$STAGE/venv/bin/python" ]; then
    /opt/python/bin/python3 "$ROOT/tools/pack/pack_runtime.py" \
        --root "$ROOT" \
        --binary "$ROOT/target/release/algorithm_web" \
        --dest "$STAGE"
fi

if ! docker info >/dev/null 2>&1; then
    echo "Docker 守护进程没启动。请先执行：sudo service docker start" >&2
    echo "或：sudo dockerd >/tmp/dockerd.log 2>&1 &" >&2
    echo "运行环境已打包到 $STAGE ，守护进程起来后可再执行本脚本。" >&2
    exit 1
fi
if command -v ss >/dev/null 2>&1 && ss -ltn | awk -v p=":${PORT}\$" 'NR > 1 && $4 ~ p { found = 1 } END { exit !found }'; then
    echo "127.0.0.1:${PORT} 已被占用。容器使用 host 网络，请先停掉本机 portal 再启动。" >&2
    exit 1
fi

if [ "${ALGORITHM_WEB_REBUILD:-0}" = "1" ] || ! docker image inspect "$IMAGE" >/dev/null 2>&1; then
    /opt/python/bin/python3 "$ROOT/tools/pack/collect_host_libs.py" \
        --stage "$STAGE" \
        --extra /opt/python/lib/python3.11/lib-dynload
    docker build --network host -t "$IMAGE" "$ROOT"
fi

docker rm -f "$NAME" >/dev/null 2>&1 || true
docker run -d \
    --name "$NAME" \
    --network host \
    -e RUST_PORTAL_PROJECT_ROOT=/opt/algorithmweb \
    -e OPEN_BROWSER=0 \
    -e PORT="$PORT" \
    -e PATH="/opt/algorithmweb/venv/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin" \
    -v "$ROOT/sources:/opt/algorithmweb/sources" \
    -v "$HOST_TMP:/tmp" \
    -v "$TRUENO:/opt/algorithmweb/model/trueno3_src-master-0.0.10" \
    -v /opt/python:/opt/python:ro \
    "$IMAGE"

echo "已启动 $NAME"
echo "sources -> $ROOT/sources"
echo "缓存和临时文件 -> $HOST_TMP （容器内 /tmp）"
echo "Trueno -> $TRUENO （外挂，不在镜像内）"
echo "http://127.0.0.1:$PORT"
