#!/bin/bash
# Docker 启动。镜像文件在 ./image/algorithm-web-image.tar。
# 直接跑 Linux 可执行文件请执行 ./run.sh。
# 换端口：PORT=3001 ./docker_run.sh
# 镜像不含 Trueno。Trueno、opt-python、sources 用本目录外挂。

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"
IMAGE="${ALGORITHM_WEB_IMAGE:-algorithm-web:local}"
NAME="${ALGORITHM_WEB_NAME:-algorithm-web}"
PORT="${PORT:-3000}"
HOST_TMP="${ALGORITHM_WEB_TMP:-/tmp/algorithm-web}"
IMAGE_TAR="$ROOT/image/algorithm-web-image.tar"

if [ "${1:-}" = "-h" ] || [ "${1:-}" = "--help" ]; then
  cat <<EOF
用法：./docker_run.sh
换端口：PORT=3001 ./docker_run.sh
会先加载 ./image/algorithm-web-image.tar，再挂上本目录的 Trueno、opt-python、sources。
Linux 可执行文件启动请改用 ./run.sh。
EOF
  exit 0
fi

if [ ! -f "$IMAGE_TAR" ]; then
  echo "缺少镜像文件：$IMAGE_TAR" >&2
  exit 1
fi
if ! docker info >/dev/null 2>&1; then
  echo "Docker 守护进程没启动。请先执行：sudo service docker start" >&2
  exit 1
fi
if command -v ss >/dev/null 2>&1 && ss -ltn | awk -v p=":${PORT}\$" 'NR > 1 && $4 ~ p { found = 1 } END { exit !found }'; then
  echo "127.0.0.1:${PORT} 已被占用。容器使用 host 网络，请换端口：PORT=3001 ./docker_run.sh" >&2
  exit 1
fi

rewrite_pyvenv() {
  local cfg="$1" home="$2" exe="$3" tmp
  tmp="$(mktemp)"
  awk -v home="$home" -v exe="$exe" '
    BEGIN { found_home = 0; found_exe = 0 }
    /^home[[:space:]]*=/ { print "home = " home; found_home = 1; next }
    /^executable[[:space:]]*=/ { print "executable = " exe; found_exe = 1; next }
    { print }
    END {
      if (!found_home) print "home = " home
      if (!found_exe) print "executable = " exe
    }
  ' "$cfg" > "$tmp"
  mv "$tmp" "$cfg"
}

rewrite_shebangs() {
  local dir="$1" py="$2" f sig first tmp
  [ -d "$dir" ] || return 0
  for f in "$dir"/*; do
    [ -f "$f" ] || continue
    [ -L "$f" ] && continue
    sig="$(od -An -t x1 -N 2 -- "$f" 2>/dev/null | tr -d ' \n')"
    [ "$sig" = "2321" ] || continue
    first="$(head -n 1 -- "$f" | tr -d '\r')"
    case "$first" in
      \#!*python*) ;;
      *) continue ;;
    esac
    tmp="$(mktemp)"
    {
      printf '#!%s\n' "$py"
      tail -n +2 -- "$f"
    } > "$tmp"
    chmod --reference="$f" "$tmp"
    mv "$tmp" "$f"
  done
}

# 容器把本目录的 opt-python 挂到 /opt/python。下次 ./run.sh 会改回解压目录。
trueno_cfg="$ROOT/model/trueno3_src-master-0.0.10/venv/pyvenv.cfg"
trueno_bin="$ROOT/model/trueno3_src-master-0.0.10/venv/bin"
if [ -f "$trueno_cfg" ] && [ -d "$trueno_bin" ]; then
  ln -sfn /opt/python/bin/python3 "$trueno_bin/python3"
  rewrite_pyvenv "$trueno_cfg" "/opt/python/bin" "/opt/python/bin/python3.11"
  rewrite_shebangs "$trueno_bin" "/opt/algorithmweb/model/trueno3_src-master-0.0.10/venv/bin/python3"
fi

mkdir -p "$ROOT/sources" "$HOST_TMP"
chmod 1777 "$HOST_TMP" 2>/dev/null || true

echo "加载镜像 $IMAGE_TAR"
docker load -i "$IMAGE_TAR"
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
  -v "$ROOT/model/trueno3_src-master-0.0.10:/opt/algorithmweb/model/trueno3_src-master-0.0.10" \
  -v "$ROOT/opt-python:/opt/python:ro" \
  "$IMAGE"

echo "已用 Docker 启动 $NAME"
echo "Linux 可执行文件启动请改用 ./run.sh"
echo "http://127.0.0.1:${PORT}"
