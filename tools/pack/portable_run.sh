#!/bin/bash
# Linux 可执行文件启动。在解压后的 algorithm-web-linux 目录执行：./run.sh
# Docker 启动请改用 ./docker_run.sh（使用包内镜像）。
# 换端口：PORT=3001 ./run.sh
# 需要 x86_64 和 glibc >= 2.34。数据目录是 ./sources，临时目录是 /tmp/algorithm-web。

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

if [ "${1:-}" = "-h" ] || [ "${1:-}" = "--help" ]; then
  cat <<EOF
用法：./run.sh
换端口：PORT=3001 ./run.sh
启动后访问 http://127.0.0.1:端口 。默认 3000，该端口被占用时程序会顺延，并打印实际地址。
业务数据在 ./sources ，临时文件在 /tmp/algorithm-web 。
目标机器需要 x86_64 和 glibc >= 2.34。
Docker 启动请改用 ./docker_run.sh。
EOF
  exit 0
fi

need() {
  if [ ! -e "$ROOT/$1" ]; then
    echo "缺少 $1" >&2
    echo "请在解压出来的 algorithm-web-linux 目录里执行 ./run.sh。" >&2
    exit 1
  fi
}

need algorithm_web
need Cargo.toml
need model/authority.yaml
need venv/pyvenv.cfg
need venv/bin/python3
need opt-python/bin/python3.11
need model/trueno3_src-master-0.0.10/venv/pyvenv.cfg
need model/trueno3_src-master-0.0.10/src/SimHei.ttf

arch="$(uname -m)"
if [ "$arch" != "x86_64" ]; then
  echo "当前架构是 $arch，这个包只支持 x86_64。" >&2
  exit 1
fi
if [ ! -e /lib64/ld-linux-x86-64.so.2 ]; then
  echo "缺少动态链接器 /lib64/ld-linux-x86-64.so.2。" >&2
  exit 1
fi

glibc_ver="$(ldd --version | awk 'NR==1 { print $NF }')"
if ! printf '%s\n%s\n' "2.34" "$glibc_ver" | sort -C -V; then
  echo "需要 glibc >= 2.34，当前是 ${glibc_ver}。" >&2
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
    # 先看魔数。直接 head 二进制会把 NUL 带进命令替换，bash 会报警。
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

is_elf() {
  local sig
  sig="$(od -An -t x1 -N 4 -- "$1" 2>/dev/null | tr -d ' \n')"
  [ "$sig" = "7f454c46" ]
}

rewrite_pyvenv "$ROOT/venv/pyvenv.cfg" "$ROOT/venv/bin" "$ROOT/venv/bin/python3"
rewrite_shebangs "$ROOT/venv/bin" "$ROOT/venv/bin/python3"

trueno_bin="$ROOT/model/trueno3_src-master-0.0.10/venv/bin"
ln -sfn "$ROOT/opt-python/bin/python3" "$trueno_bin/python3"
rewrite_pyvenv \
  "$ROOT/model/trueno3_src-master-0.0.10/venv/pyvenv.cfg" \
  "$ROOT/opt-python/bin" \
  "$ROOT/opt-python/bin/python3.11"
rewrite_shebangs "$trueno_bin" "$trueno_bin/python3"

if [ -d "$ROOT/libs" ]; then
  export LD_LIBRARY_PATH="$ROOT/libs${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
fi

shopt -s nullglob
lib_targets=("$ROOT/algorithm_web" "$ROOT/venv/bin/python3" "$ROOT/opt-python/bin/python3.11")
lib_targets+=("$ROOT"/venv/lib/python3.11/site-packages/cv2/cv2*.so)
lib_targets+=("$ROOT"/opt-python/lib/python3.11/lib-dynload/_crypt*.so)
missing="$(
  for f in "${lib_targets[@]}"; do
    [ -e "$f" ] || continue
    is_elf "$f" || continue
    ldd "$f" 2>/dev/null || true
  done | awk '/not found/ { print $1 }' | sort -u
)"
shopt -u nullglob
if [ -n "$missing" ]; then
  echo "缺少系统动态库：" >&2
  printf '%s\n' "$missing" | sed 's/^/  /' >&2
  echo "可执行：sudo apt-get install -y libstdc++6 libgcc-s1 zlib1g libcrypt1" >&2
  exit 1
fi

if [ ! -x "$ROOT/algorithm_web" ]; then
  chmod +x "$ROOT/algorithm_web"
fi

mkdir -p "$ROOT/sources" /tmp/algorithm-web
if [ ! -f "$ROOT/sources/database/todo.db" ]; then
  echo "没有账号库 $ROOT/sources/database/todo.db" >&2
  echo "这是一份空账号库，原来的用户名和密码登不进去。请使用带 sources/database/todo.db 的压缩包。" >&2
fi
export PATH="$ROOT/venv/bin:${PATH:-/usr/bin:/bin}"
export RUST_PORTAL_PROJECT_ROOT="$ROOT"
export OPEN_BROWSER=0
export PYTHONNOUSERSITE=1
export PORT="${PORT:-3000}"
unset PYTHON || true
unset PYTHONPATH || true
unset PYTHONHOME || true

echo "启动 AlgorithmWeb：http://127.0.0.1:${PORT}"
echo "若该端口已被占用，程序会改用后续端口，并打印实际地址。"
echo "数据目录：$ROOT/sources"
exec "$ROOT/algorithm_web"
