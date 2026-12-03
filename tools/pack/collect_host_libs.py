#!/usr/bin/env python3
"""把运行时需要的系统动态库复制到运行目录 libs/。

镜像构建时容器里访问不到 Debian 软件源，所以不在 Dockerfile 里 apt-get。
本机和目标镜像都是 glibc 2.36。libc 仍用基础镜像自带的，不复制。
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

SKIP_PREFIXES = (
    "libc.so",
    "libm.so",
    "libdl.so",
    "libpthread.so",
    "librt.so",
    "libutil.so",
    "ld-linux",
    "linux-vdso",
)


def ldd_paths(path: Path) -> list[Path]:
    result = subprocess.run(["ldd", str(path)], capture_output=True, text=True)
    found: list[Path] = []
    for line in result.stdout.splitlines():
        if "=>" not in line or "not found" in line:
            continue
        parts = line.split()
        if len(parts) < 3 or parts[1] != "=>":
            continue
        location = parts[2]
        if not location.startswith("/"):
            continue
        name = parts[0]
        if name.startswith(SKIP_PREFIXES):
            continue
        lib = Path(location)
        if lib.is_file():
            found.append(lib)
    return found


def so_files(root: Path) -> list[Path]:
    files: list[Path] = []
    if not root.exists():
        return files
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [name for name in dirnames if name != "libs"]
        for name in filenames:
            if ".so" in name or name.startswith("python3"):
                candidate = Path(dirpath) / name
                if candidate.is_file() and not candidate.is_symlink():
                    files.append(candidate)
    return files


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--stage", required=True)
    parser.add_argument("--extra", action="append", default=[])
    args = parser.parse_args()
    stage = Path(args.stage)
    binary = stage / "algorithm_web"
    if not binary.is_file():
        print(f"缺少 {binary}", file=sys.stderr)
        return 1
    dest = stage / "libs"
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    targets = [binary]
    targets.extend(so_files(stage / "venv"))
    for extra in args.extra:
        targets.extend(so_files(Path(extra)))
    copied: set[str] = set()
    for target in targets:
        for lib in ldd_paths(target):
            # 只带走系统目录里的库。虚拟环境自带的哈希库留在原处。
            if not str(lib).startswith(("/lib", "/usr/lib", "/lib64")):
                continue
            if lib.name in copied:
                continue
            shutil.copy2(lib, dest / lib.name)
            copied.add(lib.name)
    env = os.environ.copy()
    env["LD_LIBRARY_PATH"] = str(dest)
    missing = []
    check = [binary, stage / "venv" / "bin" / "python3"]
    check.extend((stage / "venv" / "lib").glob("python3.11/site-packages/cv2/cv2*.so"))
    for extra in args.extra:
        check.extend(Path(extra).glob("_crypt*.so"))
    for path in check:
        if not path.is_file():
            continue
        result = subprocess.run(["ldd", str(path)], capture_output=True, text=True, env=env)
        for line in result.stdout.splitlines():
            if "not found" in line:
                missing.append(f"{path.name}: {line.strip()}")
    if missing:
        print("复制系统库后仍缺少：", file=sys.stderr)
        print("\n".join(missing), file=sys.stderr)
        return 1
    print(f"系统库 {len(copied)} 个 -> {dest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
