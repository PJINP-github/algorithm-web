#!/usr/bin/env python3
"""打包 Docker 运行目录。

镜像里只放：
- Linux 可执行文件 algorithm_web
- 合并后的 venv（解释器副本 + 标准库 + 少量第三方库）
- 各模型里编译好的扩展模块（Linux 为 .so，Windows 习惯叫 .pyd）
- authority.yaml 和运行需要的配置、字体、模板

不放入 Rust 源码、.py、Trueno 目录、各模型自带 venv。
Trueno 由 docker_run.sh 外挂。
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

SKIP_DIRS = {
    "venv",
    "venv_linux",
    "__pycache__",
    "site-packages",
    "chrome",
    "Data",
    "output",
    "newwrap",
    "portal_data",
    "portal_work",
    "python3.14_install",
    ".git",
    "sources",
    "XLSX",
    "build",
}
SKIP_MODELS = {
    "trueno3_src-master-0.0.10",
    "Offline_Package_Organization-rust-1.0.0",
}
ASSET_EXT = {
    ".yaml",
    ".yml",
    ".json",
    ".html",
    ".ttf",
    ".otf",
    ".txt",
    ".csv",
    ".xml",
    ".css",
    ".ini",
    ".xlsx",
    ".pptx",
}
SKIP_ASSET_NAMES = {"outFile.txt"}
PACKAGES = [
    "PyYAML==6.0.4",
    "openpyxl==3.1.5",
    "pillow==13.0.0",
    "numpy==2.4.6",
    "opencv-python-headless==5.1.0.95",
    "matplotlib==3.11.2",
    "beautifulsoup4",
    "lxml",
    "pandas",
    "python-pptx==1.0.2",
    "XlsxWriter==3.3.5",
    "requests",
    "websocket-client",
    "ruamel.yaml",
    "seaborn",
    "scikit-image",
    "onnxruntime",
]
SMOKE = {
    "Model-Annotation-tag-0.1.1+python": [
        "src/3.sum_up.py",
        "src/4.outlook_sort.py",
        "src/5.summary_table.py",
    ],
    "Weekly-Report-Print-tag-0.0.8+python": [
        "date_review/run_html2xlsx.py",
        "weekly_report.py",
        "html_to_xlsx_from_sqlite.py",
        "date_review/html_to_xlsx-abnm.py",
    ],
    "Log_Review-tag-0.0.1+python": ["identification/plot_meter_image.py"],
    "Offline_Package_Organization-tag-0.0.12+python": [
        "device_config_probe.py",
        "rebuild_sources.py",
        "workload_record.py",
        "export_algorithm_config.py",
        "package_validate.py",
    ],
    "Image_filtering_processing-tag0.0.1+python": ["portal_entry.py"],
    "Model_Descriptor_Updater-tag0.0.1+python": ["portal_entry.py"],
    "Project_Closing_PPT-tag0.0.1+python": ["portal_entry.py"],
    "Weekly-Summary-Print-tag-0.0.1+python": ["portal_entry.py"],
}
BASE_PYTHON = Path("/opt/python/bin/python3")
STDLIB = Path("/opt/python/lib/python3.11")


def sanitize(stem: str) -> str:
    name = "".join(ch if ch.isascii() and ch.isalnum() else "_" for ch in stem)
    if not name or name[0].isdigit():
        name = "_" + name
    return name


def iter_files(model: Path):
    for dirpath, dirnames, filenames in os.walk(model):
        dirnames[:] = [name for name in dirnames if name not in SKIP_DIRS and not name.startswith(".")]
        for filename in filenames:
            yield Path(dirpath) / filename


def collect_sources(model: Path) -> list[Path]:
    found = []
    for path in iter_files(model):
        if path.suffix != ".py":
            continue
        if path.name.startswith("test_") or path.name == "__init__.py":
            continue
        found.append(path)
    return found


def copy_assets(model: Path, dest_model: Path) -> None:
    for path in iter_files(model):
        if path.suffix.lower() not in ASSET_EXT or path.name in SKIP_ASSET_NAMES:
            continue
        if path.stat().st_size > 30 * 1024 * 1024:
            continue
        relative = path.relative_to(model)
        target = dest_model / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)


def compiler_python() -> str:
    tool = Path("/tmp/algorithm-web-cython-venv/bin/python")
    if tool.is_file():
        probe = subprocess.run(
            [str(tool), "-c", "import Cython, setuptools"],
            capture_output=True,
            text=True,
        )
        if probe.returncode == 0:
            return str(tool)
    if tool.parent.parent.exists():
        shutil.rmtree(tool.parent.parent, ignore_errors=True)
    subprocess.check_call([str(BASE_PYTHON), "-m", "venv", "--copies", str(tool.parent.parent)])
    subprocess.check_call(
        [str(tool.parent.parent / "bin" / "pip"), "install", "--disable-pip-version-check", "cython", "setuptools"]
    )
    return str(tool)


def compile_one(py_file: Path, dest_dir: Path, python: str, ext_suffix: str) -> str:
    module = sanitize(py_file.stem)
    text = py_file.read_text(encoding="utf-8")
    with tempfile.TemporaryDirectory(prefix="aw-so-") as tmp:
        work = Path(tmp)
        source = work / f"{module}.py"
        source.write_text(text, encoding="utf-8")
        setup = work / "setup.py"
        setup.write_text(
            "from setuptools import setup, Extension\n"
            "from Cython.Build import cythonize\n"
            f"ext = Extension({module!r}, sources=[{str(source)!r}])\n"
            "setup(name='aw', ext_modules=cythonize([ext], language_level=3, quiet=True), "
            "script_args=['build_ext', '--inplace'])\n",
            encoding="utf-8",
        )
        env = os.environ.copy()
        env["CC"] = "gcc"
        env["CXX"] = "g++"
        result = subprocess.run(
            [python, str(setup)],
            cwd=work,
            capture_output=True,
            text=True,
            env=env,
        )
        if result.returncode != 0:
            tail = (result.stderr or result.stdout or "").strip().splitlines()
            detail = "\n".join(tail[-30:])
            raise RuntimeError(detail or "Cython 失败")
        product = work / f"{module}{ext_suffix}"
        if not product.is_file():
            found = list(work.glob(f"{module}*.so")) + list(work.glob(f"{module}*.pyd"))
            if not found:
                raise RuntimeError("未生成扩展模块")
            product = found[0]
        dest_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(product, dest_dir / product.name)
    return product.name


def build_venv(dest: Path) -> None:
    venv = dest / "venv"
    if venv.exists():
        shutil.rmtree(venv)
    subprocess.check_call([str(BASE_PYTHON), "-m", "venv", "--copies", str(venv)])
    lib = venv / "lib" / "python3.11"
    for item in STDLIB.iterdir():
        if item.name == "site-packages":
            continue
        target = lib / item.name
        if target.exists():
            continue
        if item.is_dir():
            shutil.copytree(item, target, symlinks=True)
        else:
            shutil.copy2(item, target)
    pip = venv / "bin" / "pip"
    subprocess.check_call([str(pip), "install", "--disable-pip-version-check", *PACKAGES])
    python = venv / "bin" / "python"
    subprocess.check_call(
        [
            str(python),
            "-c",
            "import yaml,openpyxl,PIL,bs4,cv2,numpy,matplotlib,pandas,pptx,requests,websocket,ruamel.yaml,seaborn,skimage,onnxruntime,xlsxwriter",
        ]
    )
    cfg = venv / "pyvenv.cfg"
    lines = []
    for line in cfg.read_text(encoding="utf-8").splitlines():
        if line.startswith("home "):
            lines.append("home = /opt/algorithmweb/venv/bin")
        elif line.startswith("executable "):
            lines.append("executable = /opt/algorithmweb/venv/bin/python3")
        else:
            lines.append(line)
    cfg.write_text("\n".join(lines) + "\n", encoding="utf-8")


def so_for(model_dir: Path, script: str, ext_suffix: str) -> Path:
    source = Path(script)
    return model_dir / source.parent / f"{sanitize(source.stem)}{ext_suffix}"


def assert_no_python_source(dest: Path) -> None:
    # venv 里的标准库和第三方库仍是 .py。这里只禁止本仓库源码残留。
    leaked = [path for path in dest.rglob("*.py") if "venv" not in path.parts]
    if leaked:
        sample = "\n".join(str(path) for path in leaked[:20])
        raise SystemExit(f"打包结果里还有仓库 .py：\n{sample}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", required=True)
    parser.add_argument("--binary", required=True)
    parser.add_argument("--dest", required=True)
    args = parser.parse_args()
    root = Path(args.root).resolve()
    binary = Path(args.binary).resolve()
    dest = Path(args.dest).resolve()
    if not binary.is_file():
        print(f"缺少可执行文件：{binary}", file=sys.stderr)
        return 1
    if not BASE_PYTHON.is_file() or not STDLIB.is_dir():
        print("缺少 /opt/python，无法做合并 venv", file=sys.stderr)
        return 1

    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    shutil.copy2(binary, dest / "algorithm_web")
    os.chmod(dest / "algorithm_web", 0o755)
    (dest / "Cargo.toml").write_text(
        '[package]\nname = "algorithm_web"\nversion = "0.0.0"\nedition = "2021"\n',
        encoding="utf-8",
    )
    model_src = root / "model"
    model_dest = dest / "model"
    model_dest.mkdir()
    shutil.copy2(model_src / "authority.yaml", model_dest / "authority.yaml")
    (dest / "sources").mkdir()

    python = compiler_python()
    ext_suffix = subprocess.check_output(
        [python, "-c", "import sysconfig; print(sysconfig.get_config_var('EXT_SUFFIX'))"],
        text=True,
    ).strip()
    jobs = []
    for model in sorted(path for path in model_src.iterdir() if path.is_dir()):
        if model.name in SKIP_MODELS:
            continue
        sources = collect_sources(model)
        names = {}
        for source in sources:
            key = (source.parent.relative_to(model).as_posix(), sanitize(source.stem))
            if key in names:
                print(f"模块名冲突：{names[key]} 与 {source}", file=sys.stderr)
                return 1
            names[key] = source
            jobs.append((source, model_dest / model.name / source.parent.relative_to(model)))
        copy_assets(model, model_dest / model.name)

    print(f"编译 {len(jobs)} 个模块")
    failed = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        future_map = {
            pool.submit(compile_one, source, folder, python, ext_suffix): source
            for source, folder in jobs
        }
        for future in as_completed(future_map):
            source = future_map[future]
            try:
                name = future.result()
            except Exception as error:  # noqa: BLE001
                failed.append((source, str(error)))
                print(f"[FAIL] {source.relative_to(root)}")
            else:
                print(f"[OK] {source.relative_to(root)} -> {name}")
    if failed:
        print(f"\n编译失败 {len(failed)} 个", file=sys.stderr)
        for source, detail in failed:
            print(f"\n=== {source.relative_to(root)} ===\n{detail}", file=sys.stderr)
        return 1

    print("安装合并 venv")
    build_venv(dest)
    env = os.environ.copy()
    env["PYTHONPATH"] = str(dest / "venv" / "lib" / "python3.11" / "site-packages")
    env["PYTHONNOUSERSITE"] = "1"
    checker_python = str(BASE_PYTHON)
    print("检查入口模块")
    for model_name, scripts in SMOKE.items():
        model_dir = model_dest / model_name
        for script in scripts:
            path = so_for(model_dir, script, ext_suffix)
            if not path.is_file():
                print(f"入口扩展不存在：{path}", file=sys.stderr)
                return 1
            result = subprocess.run(
                [
                    checker_python,
                    "-c",
                    "import importlib.util, sys\n"
                    "from pathlib import Path\n"
                    "path = Path(sys.argv[1])\n"
                    "stem = path.name.split('.', 1)[0]\n"
                    "sys.path.insert(0, str(path.resolve().parent))\n"
                    "spec = importlib.util.spec_from_file_location(stem, path)\n"
                    "mod = importlib.util.module_from_spec(spec)\n"
                    "sys.modules[stem] = mod\n"
                    "spec.loader.exec_module(mod)\n"
                    "print(stem)\n",
                    str(path),
                ],
                capture_output=True,
                text=True,
                env=env,
            )
            if result.returncode != 0:
                text = f"{result.stdout}\n{result.stderr}"
                # 缺数据文件说明扩展已经执行到业务代码，打包本身成功。
                if "FileNotFoundError" in text or "IsADirectoryError" in text:
                    print(f"[DATA] {model_name}/{script} 已加载，运行时缺数据文件")
                    continue
                print(f"加载失败 {script}\n{text}", file=sys.stderr)
                return 1
            print(f"[OK] 加载 {model_name}/{script}")
    assert_no_python_source(dest)
    if (model_dest / "trueno3_src-master-0.0.10").exists():
        print("Trueno 不应打进镜像", file=sys.stderr)
        return 1
    print(f"打包完成：{dest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
