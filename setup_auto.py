"""One entry point for initial setup, resuming failed steps, and normal use."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import venv
from pathlib import Path

import setup_index
import setup_search

ROOT = Path(__file__).resolve().parent
GROUPS = {"sync": "同步", "search": "按意思查", "asr": "本机听写"}
REQUIREMENTS = (*setup_index.REQUIREMENTS, *setup_search.REQUIREMENTS)
DEPENDENCIES = hashlib.sha256(repr(REQUIREMENTS).encode()).hexdigest()
# Check the target environment, not any packages in the setup interpreter.
PROBE = """from importlib.util import find_spec
import sys
sys.exit(not all(find_spec(m) for m in (
    'playwright', 'faster_whisper', 'zhconv', 'huggingface_hub',
    'numpy', 'tokenizers', 'onnxruntime')))
"""
BROWSER = """from pathlib import Path
from playwright.sync_api import sync_playwright
import sys
with sync_playwright() as driver:
    sys.exit(not Path(driver.chromium.executable_path).is_file())
"""
ERRORS = (subprocess.CalledProcessError, OSError, ImportError)


def _run(python, *args, **kwargs):
    subprocess.run([str(python), *args], check=True, **kwargs)


def _probe(python, code):
    try:
        _run(
            python,
            "-IB",
            "-c",
            code,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return True
    except ERRORS:
        return False


def _read(path):
    try:
        data = json.loads(path.read_text("utf-8"))
    except (ValueError, OSError):
        return {}
    return data if isinstance(data, dict) else {}


def _stamp(group):
    """A verified model can be reused until its location, revision or files change."""
    if group == "search":
        source = setup_search
        names = [Path(name).name for name, _, _ in source.FILES]
    else:
        source = setup_index
        names = source.FILES
    folder = source.model_path()
    key = [source.REVISION, str(folder.resolve())]
    for name in names:
        path = folder / name
        if not path.is_file():
            return None
        stat = path.stat()
        key.extend([name, stat.st_size, stat.st_mtime_ns])
    return hashlib.sha256(repr(key).encode()).hexdigest()


def _prepare(python):
    marker = ROOT / ".venv" / "shimiao-setup.local"
    prior = _read(marker)
    ready = {}
    print(
        "1/4  检查拾秒组件。首次安装需要联网，不会在电脑上全局安装软件包。", flush=True
    )
    if prior.get("packages") != DEPENDENCIES or not _probe(python, PROBE):
        _run(
            python,
            "-I",
            "-m",
            "pip",
            "install",
            *REQUIREMENTS,
            env=dict(
                os.environ,
                PIP_REQUIRE_VIRTUALENV="1",
                PIP_DISABLE_PIP_VERSION_CHECK="1",
            ),
        )
        prior = {}
    ready["packages"] = DEPENDENCIES

    missing = []
    for step, group in enumerate(GROUPS, 2):
        print(f"{step}/4  检查{GROUPS[group]}…", flush=True)
        try:
            if group == "sync":
                if os.environ.get("SHIMIAO_USE_CHROME") != "1" and not _probe(
                    python, BROWSER
                ):
                    setup_index.install_browser(python)
            else:
                stamp = _stamp(group)
                if not stamp or stamp != prior.get(group):
                    script = (
                        "setup_search.py" if group == "search" else "setup_index.py"
                    )
                    _run(python, "-EsB", str(ROOT / script), "--model")
                    stamp = _stamp(group)
                if stamp:
                    ready[group] = stamp
            print(f"     {GROUPS[group]}已就绪。", flush=True)
        except ERRORS:
            missing.append(group)
            print(f"     {GROUPS[group]}暂未就绪，继续准备其他功能。", flush=True)
    if ready != prior:
        try:
            with tempfile.TemporaryDirectory(dir=marker.parent) as staging:
                temp = Path(staging) / "complete"
                temp.write_text(json.dumps(ready), "utf-8")
                temp.replace(marker)
        except OSError:
            print("这次未能保存安装进度，下次会重新检查。", flush=True)
    return missing


def install(*, basic=False):
    env = ROOT / ".venv"
    python = env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if sys.version_info < (3, 10) and not python.is_file():
        raise SystemExit("请直接打开 setup-auto 启动文件，或先安装 Python 3.12。")
    missing = list(GROUPS)
    if basic:
        python = Path(sys.executable)
    else:
        print(
            "首次下载两个本机模型共约 525 MB，另需浏览器组件和依赖。已有组件会复用。"
            "安装不会开启同步计划。",
            flush=True,
        )
        try:
            if not python.is_file():
                venv.create(env, with_pip=True)
            if not _probe(
                python, "import sys; sys.exit(sys.prefix == sys.base_prefix)"
            ):
                raise OSError("项目运行环境无效")
            # A missing pip after an interrupted venv creation can be fixed offline.
            if not _probe(python, "import pip"):
                _run(python, "-I", "-m", "ensurepip", "--upgrade")
            missing = _prepare(python)
        except ERRORS:
            print("安装未完成，请检查网络、磁盘空间和项目目录写入权限。", flush=True)
            python = Path(sys.executable)
    if missing:
        names = "、".join(GROUPS[key] for key in missing)
        print(
            f"先打开拾秒。{names}暂不可用，仍可导入清单、查关键词、加书签。"
            "关闭拾秒服务后重新打开同一启动文件可以继续安装。",
            flush=True,
        )
    else:
        print("已准备好。首次使用请在拾秒中确认同步计划，再登录抖音。", flush=True)
    _run(
        python,
        "-EsB",
        str(ROOT / "server.py"),
        "--open",
        env=dict(
            os.environ, SHIMIAO_ONBOARD="1", SHIMIAO_SETUP_MISSING=",".join(missing)
        ),
    )


if __name__ == "__main__":
    os.umask(0o077)
    cli = argparse.ArgumentParser(description="安装或打开拾秒")
    cli.add_argument(
        "--basic", action="store_true", help="仅打开基础功能，不下载可选组件"
    )
    try:
        install(basic=cli.parse_args().basic)
    except KeyboardInterrupt:
        print("\n已停止拾秒。需要时可重新打开同一启动文件。")
    except ERRORS as exc:
        raise SystemExit(
            "拾秒未能启动。请查看上方提示，检查端口或是否已经打开拾秒。"
        ) from exc
