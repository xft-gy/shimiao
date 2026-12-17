"""Optional one-time installation, isolated to this copy of the app."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import venv
from pathlib import Path

ROOT = Path(__file__).resolve().parent
FILES = ("config.json", "model.bin", "tokenizer.json", "vocabulary.txt")
MODEL = "Systran/faster-whisper-small"
REVISION = "536b0662742c02347bc0e980a01041f333bce120"


def model_path():
    data = Path(os.environ.get("SHIMIAO_DATA", Path.home() / ".shimiao")).expanduser()
    return Path(
        os.environ.get("SHIMIAO_MODEL", data / "models" / "faster-whisper-small")
    ).expanduser()


def install_model():
    from huggingface_hub import snapshot_download

    dest = model_path()
    if not all((dest / f).is_file() for f in FILES):
        if os.environ.get("SHIMIAO_MODEL"):
            raise SystemExit(
                "请检查已有 SHIMIAO_MODEL 路径，或取消设置后安装默认模型。"
            )
        snapshot_download(
            repo_id=MODEL,
            revision=REVISION,
            allow_patterns=list(FILES),
            local_dir=str(dest),
            token=False,
            max_workers=2,
        )
    verify_model()


def verify_model():
    from faster_whisper import WhisperModel
    import zhconv

    if not all((model_path() / f).is_file() for f in FILES):
        raise SystemExit("未找到完整模型。")
    WhisperModel(
        str(model_path()),
        device="cpu",
        compute_type="int8",
        local_files_only=True,
        cpu_threads=2,
    )
    zhconv.convert("資料", "zh-cn")
    print("本机听写模型已就绪。")


def install():
    if sys.version_info < (3, 10):
        raise SystemExit(
            "安装索引组件请使用 Python 3.10 或更高版本，建议 3.11 或 3.12。"
        )
    env = ROOT / ".venv"
    python = env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    print(
        "将联网安装浏览器、语音识别组件和约 500 MB 的中文可用模型。已有模型将复用。"
        "安装阶段不会读取收藏。",
        flush=True,
    )
    if not python.is_file():
        venv.create(env, with_pip=True)
    subprocess.run(
        [
            str(python),
            "-m",
            "pip",
            "install",
            "playwright>=1.50,<2",
            "faster-whisper>=1.2,<2",
            "zhconv==1.4.3",
            "huggingface-hub>=0.25,<2",
        ],
        check=True,
    )
    if os.environ.get("SHIMIAO_USE_CHROME") != "1":
        subprocess.run(
            [str(python), "-m", "playwright", "install", "chromium"], check=True
        )
    subprocess.run(
        [str(python), "-B", str(ROOT / "setup_index.py"), "--model"], check=True
    )
    print(
        "在拾秒中打开「自动索引」查看选项。仅在拥有平台与内容授权时开启在线功能。",
        flush=True,
    )
    subprocess.run([str(python), "-B", str(ROOT / "server.py"), "--open"], check=True)


if __name__ == "__main__":
    os.umask(0o077)
    cli = argparse.ArgumentParser(description="准备拾秒的浏览器组件和本机语音模型")
    cli.add_argument("--model", action="store_true", help="仅在当前环境准备并验证模型")
    cli.add_argument(
        "--check", action="store_true", help="仅验证当前环境已有的本地模型，不下载"
    )
    args = cli.parse_args()
    try:
        if args.check:
            verify_model()
        elif args.model:
            install_model()
        else:
            install()
    except (subprocess.CalledProcessError, OSError, ImportError) as exc:
        raise SystemExit(
            "组件准备或启动失败，请检查 Python 环境、网络、磁盘空间和端口，已有资料会保留。"
        ) from exc
