"""Install the optional local search model independently of audio and collection."""

from __future__ import annotations

import argparse
import hashlib
import os
import subprocess
import sys
import tempfile
from http.client import HTTPException
from pathlib import Path
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parent
MODEL = "Xenova/bge-small-zh-v1.5"
REVISION = "75c43b069aac4d136ba6bc1122f995fedcfd2781"
# Relative path on Hugging Face, exact byte count, SHA-256.
FILES = (
    (
        "tokenizer.json",
        439125,
        "48cea5d44424912a6fd1ea647bf4fe50b55ab8b1e5879c3275f80e339e8fae26",
    ),
    (
        "onnx/model_quantized.onnx",
        24010842,
        "15b717c382bcb518ba457b93ea6850ede7f4f1cd8937454aa06972366cd19bcc",
    ),
)


def model_path() -> Path:
    data = Path(os.environ.get("SHIMIAO_DATA", Path.home() / ".shimiao")).expanduser()
    return data / "models" / "bge-small-zh-v1.5"


def valid_model(path: Path) -> bool:
    """Verify both files offline before passing either to a native library."""
    try:
        for remote, size, expected in FILES:
            file = path / Path(remote).name
            if not file.is_file() or file.stat().st_size != size:
                return False
            digest = hashlib.sha256()
            with file.open("rb") as stream:
                while block := stream.read(1024 * 1024):
                    digest.update(block)
            if digest.hexdigest() != expected:
                return False
    except OSError:
        return False
    return True


def smoke_test(path: Path):
    import numpy as np
    import onnxruntime as ort
    from tokenizers import Tokenizer

    tokenizer = Tokenizer.from_file(str(path / "tokenizer.json"))
    tokens = tokenizer.encode("查找收藏")
    session = ort.InferenceSession(
        str(path / "model_quantized.onnx"), providers=["CPUExecutionProvider"]
    )
    inputs = {
        "input_ids": np.array([tokens.ids], dtype=np.int64),
        "attention_mask": np.array([tokens.attention_mask], dtype=np.int64),
        "token_type_ids": np.array([tokens.type_ids], dtype=np.int64),
    }
    output = session.run(None, inputs)[0]
    if output.shape != (1, len(tokens.ids), 512) or not np.isfinite(output).all():
        raise SystemExit("语义模型试运行失败，请检查搜索组件。")


def download(path: Path, remote: str, size: int):
    url = f"https://huggingface.co/{MODEL}/resolve/{REVISION}/{remote}"
    file = path / Path(remote).name
    print(f"正在下载 {file.name}…", flush=True)
    with urlopen(url, timeout=60) as response, file.open("xb") as target:
        remaining = size
        while block := response.read(min(1024 * 1024, remaining + 1)):
            remaining -= len(block)
            if remaining < 0:
                raise SystemExit(f"{file.name} 超出预期大小，已停止下载。")
            target.write(block)
        if remaining:
            raise SystemExit(f"{file.name} 下载不完整，请重新运行安装脚本。")


def install_model(*, check_only=False):
    dest = model_path()
    if valid_model(dest):
        smoke_test(dest)
        return
    if check_only:
        raise SystemExit("语义模型缺失或校验失败，请重新运行安装脚本。")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".search-") as tmp:
        staged = Path(tmp) / "new"
        staged.mkdir()
        for remote, size, _ in FILES:
            download(staged, remote, size)
        if not valid_model(staged):
            raise SystemExit("下载的语义模型未通过 SHA-256 校验，已停止安装。")
        smoke_test(staged)

        # Publish a complete pair on the same filesystem. Never remove unrelated files.
        previous = Path(tmp) / "old"
        if dest.exists():
            names = {Path(remote).name for remote, _, _ in FILES}
            if dest.is_symlink() or any(
                item.name not in names or not item.is_file() for item in dest.iterdir()
            ):
                raise SystemExit(f"模型目录含其他内容，请先移走该目录后重试：{dest}")
            dest.rename(previous)
        try:
            staged.rename(dest)
        except BaseException:
            if previous.exists():
                previous.rename(dest)
            raise


def install():
    import venv

    env = ROOT / ".venv"
    python = env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    print(
        "将联网安装语义搜索组件和约 25 MB 的中文模型。已有模型将复用。"
        "安装阶段不会读取收藏。",
        flush=True,
    )
    if not python.is_file():
        if sys.version_info < (3, 10):
            raise SystemExit("请使用 Python 3.10 或更高版本，建议 3.11 或 3.12。")
        venv.create(env, with_pip=True)
    subprocess.run(
        [
            str(python),
            "-m",
            "pip",
            "install",
            "numpy>=1.24,<3",
            "tokenizers>=0.20,<1",
            "onnxruntime>=1.18,<2",
        ],
        check=True,
    )
    subprocess.run(
        [str(python), "-B", str(ROOT / "setup_search.py"), "--model"], check=True
    )
    subprocess.run([str(python), "-B", str(ROOT / "server.py"), "--open"], check=True)


if __name__ == "__main__":
    os.umask(0o077)
    cli = argparse.ArgumentParser(description="准备拾秒的本机语义搜索组件")
    mode = cli.add_mutually_exclusive_group()
    mode.add_argument("--model", action="store_true", help="仅在当前环境安装并验证模型")
    mode.add_argument("--check", action="store_true", help="仅验证已有模型，不下载")
    args = cli.parse_args()
    try:
        if args.model or args.check:
            install_model(check_only=args.check)
            print("本机语义搜索模型已就绪。", flush=True)
        else:
            install()
    except ImportError as exc:
        raise SystemExit("缺少语义搜索依赖，请运行完整安装脚本。") from exc
    except (subprocess.CalledProcessError, OSError, HTTPException) as exc:
        raise SystemExit(
            "安装或启动失败，请检查网络、磁盘空间和 Python 环境。原有收藏会保留。"
        ) from exc
