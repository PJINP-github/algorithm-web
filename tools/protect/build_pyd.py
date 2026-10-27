# tools/protect/build_pyd.py
"""
将 .py 编译为 .pyd（Windows）/ .so（Linux），并验证导入是否正常。

用法：
    python build_pyd.py <file.py>
    python build_pyd.py <dir>
    python build_pyd.py <file.py> --no-test
    python build_pyd.py <file.py> --keep-py
    python build_pyd.py <file.py> --quiet

依赖：
    pip install cython setuptools
    Windows 需要 Visual Studio Build Tools（含 MSVC C++ 生成工具）

行为：
    1. 对每个 .py 调用 Cython 编译为 .pyd。
    2. 默认把同名 .py 临时改名为 .py.pyd_bak，尝试 import .pyd。
    3. 测试完成后恢复 .py。
    4. 编译产物保留在同目录。

风险：
    - 动态特性（importlib、exec、inspect.getsource、__file__）可能失败。
    - 包内模块依赖同包其它文件时，独立 import 可能报错，属正常。
    - 同名 .py 与 .pyd 同时存在时，Python 优先加载 .pyd。
"""
from __future__ import annotations

import argparse
import importlib
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


def check_cython() -> bool:
    try:
        import Cython  # noqa: F401
        return True
    except ImportError:
        return False


def make_setup_source(py_file: Path, quiet: bool) -> str:
    # 用 repr 注入绝对路径，避免 Windows 反斜杠转义问题
    return (
        "from setuptools import setup, Extension\n"
        "from Cython.Build import cythonize\n"
        "ext = Extension(\n"
        f"    {py_file.stem!r},\n"
        f"    sources=[{str(py_file)!r}],\n"
        ")\n"
        "setup(\n"
        "    name='pyd_build',\n"
        f"    ext_modules=cythonize([ext], language_level=3, quiet={quiet!r}),\n"
        "    script_args=['build_ext', '--inplace'],\n"
        ")\n"
    )


def compile_one(py_file: Path, quiet: bool) -> Path:
    py_file = py_file.resolve()
    if not py_file.is_file() or py_file.suffix != ".py":
        raise ValueError(f"不是 .py 文件：{py_file}")

    work_dir = py_file.parent
    with tempfile.NamedTemporaryFile(
        "w", suffix="_pyd_setup.py", delete=False, encoding="utf-8"
    ) as handle:
        handle.write(make_setup_source(py_file, quiet))
        setup_path = Path(handle.name)

    try:
        result = subprocess.run(
            [sys.executable, str(setup_path)],
            cwd=str(work_dir),
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            raise RuntimeError(
                "Cython 编译失败：\n"
                f"STDOUT:\n{result.stdout}\n"
                f"STDERR:\n{result.stderr}"
            )
        candidates: list[Path] = []
        for suffix in (".pyd", ".so"):
            candidates.extend(work_dir.glob(f"{py_file.stem}*{suffix}"))
        if not candidates:
            raise RuntimeError(f"编译完成但未找到 .pyd/.so 产物：{work_dir}")
        return max(candidates, key=lambda item: item.stat().st_mtime)
    finally:
        setup_path.unlink(missing_ok=True)
        build_dir = work_dir / "build"
        if build_dir.is_dir():
            shutil.rmtree(build_dir, ignore_errors=True)
        c_file = work_dir / f"{py_file.stem}.c"
        if c_file.is_file():
            c_file.unlink()


def test_import(py_file: Path, pyd_file: Path) -> tuple[bool, str]:
    py_file = py_file.resolve()
    pyd_file = pyd_file.resolve()
    module_name = py_file.stem
    backup = py_file.with_suffix(".py.pyd_bak")

    moved = False
    added_path: str | None = None
    try:
        if py_file.exists():
            if backup.exists():
                backup.unlink()
            py_file.rename(backup)
            moved = True

        pyd_dir = str(pyd_file.parent)
        if pyd_dir not in sys.path:
            sys.path.insert(0, pyd_dir)
            added_path = pyd_dir

        sys.modules.pop(module_name, None)
        importlib.invalidate_caches()
        importlib.import_module(module_name)
        return True, "导入成功"
    except Exception as error:  # noqa: BLE001 - 需要把失败原因原样带回
        return False, f"{type(error).__name__}: {error}"
    finally:
        if added_path and added_path in sys.path:
            sys.path.remove(added_path)
        sys.modules.pop(module_name, None)
        if moved and backup.exists():
            backup.rename(py_file)


def collect_targets(target: Path) -> list[Path]:
    if target.is_file():
        return [target]
    if target.is_dir():
        return sorted(
            path
            for path in target.rglob("*.py")
            if "__pycache__" not in path.parts
        )
    raise FileNotFoundError(f"目标不存在：{target}")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="把 .py 编译为 .pyd 并验证导入是否可用"
    )
    parser.add_argument("target", help=".py 文件或目录")
    parser.add_argument("--no-test", action="store_true", help="只编译不测试")
    parser.add_argument(
        "--keep-py",
        action="store_true",
        help="保留同名 .py（不推荐，仅用于对照调试；导入时 .pyd 优先）",
    )
    parser.add_argument("--quiet", action="store_true", help="静默 Cython 输出")
    args = parser.parse_args()

    if not check_cython():
        print("[ERROR] 未安装 Cython。请先运行：pip install cython setuptools")
        return 2

    try:
        targets = collect_targets(Path(args.target).resolve())
    except FileNotFoundError as error:
        print(f"[ERROR] {error}")
        return 2

    if not targets:
        print("[WARN] 没有找到 .py 文件")
        return 0

    ok_count = 0
    fail_count = 0
    for py_file in targets:
        print(f"\n=== 编译：{py_file} ===")
        try:
            pyd_file = compile_one(py_file, args.quiet)
            print(f"[OK] 产物：{pyd_file.name}")
        except Exception as error:  # noqa: BLE001
            print(f"[FAIL] 编译失败：{error}")
            fail_count += 1
            continue

        if args.no_test:
            ok_count += 1
            continue

        ok, message = test_import(py_file, pyd_file)
        if ok:
            print(f"[OK] 导入测试：{message}")
            ok_count += 1
        else:
            print(f"[FAIL] 导入测试：{message}")
            fail_count += 1

    print(f"\n=== 结果：成功 {ok_count}，失败 {fail_count} ===")
    return 0 if fail_count == 0 else 1


if __name__ == "__main__":
    sys.exit(main())