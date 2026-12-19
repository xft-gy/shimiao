"""Install the shared Codex / dsh skill without copying local library data."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import stat
import sys
import tempfile
from pathlib import Path

SOURCE = Path(__file__).resolve().parent / "skills" / "shimiao"
FILES = ("SKILL.md", "agents/openai.yaml", "scripts/search.py")
DEFAULT_PORT = 18357
# Exact bytes of the three unmodified 0.5.0 files, in FILES order.
LEGACY = (
    "2b561cdc177d75ebeab94f5b26f74ab198aba398152555b4b761950e7147fee7",
    "2f4e11b7c50cc0a5a9d02fde7b86ea87cc174adf7bcd54d425b2aee1d2a46c80",
    "4cddfb880439a39b7c5b374fdd68224fe40a3a423ceca5a994caa783e0c66922",
)


def check_directory(path: Path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    # Windows junctions can point outside the skill even when is_symlink() is false.
    if not stat.S_ISDIR(info.st_mode) or (
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise ValueError(f"需要普通目录，不能使用链接或文件：{path}")


def read_file(path: Path, limit: int | None = None) -> bytes:
    check_directory(path.parent)
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError(f"需要普通文件，不能使用链接：{path}")
    if limit is not None and info.st_size > limit:
        raise ValueError(f"文件内容有变动：{path}")
    return path.read_bytes()


def existing_config(target, files):
    try:
        found = {name: read_file(target / name, 256 * 1024) for name in FILES}
        legacy = tuple(hashlib.sha256(v).hexdigest() for v in found.values()) == LEGACY
        if found != files and not legacy:
            raise ValueError("技能文件内容不同")
        raw = read_file(target / "port.txt", 6)
        previous = int(raw)
        if not 1 <= previous <= 65535 or raw != f"{previous}\n".encode():
            raise ValueError("port.txt 格式有变动")
        path = target / "launch.local"
        if legacy:
            if path.exists() or path.is_symlink():
                raise ValueError("旧版目录存在同名配置")
            return previous, {}
        saved = json.loads(read_file(path, 32768))
        if (
            not isinstance(saved, dict)
            or saved.keys() != {"project", "python", "data"}
            or not all(
                isinstance(v, str) and Path(v).is_absolute() for v in saved.values()
            )
        ):
            raise ValueError("launch.local 格式有变动")
        return previous, saved
    except (OSError, ValueError) as exc:
        raise ValueError(
            f"无法确认已有技能与当前版本一致，未覆盖 {target}。"
            f"请先检查并备份移走该目录。原因：{exc}"
        ) from exc


def install(dest: Path, port=None, *, python=None, data=None) -> tuple[Path, int]:
    if port is not None and not 1 <= port <= 65535:
        raise ValueError("端口必须在 1 到 65535 之间。")
    check_directory(SOURCE.parent)
    check_directory(SOURCE)
    files = {name: read_file(SOURCE / name) for name in FILES}
    target = dest / "shimiao"
    for path in (dest.parent, dest, target):
        check_directory(path)
    existing = target.exists()
    previous, saved = existing_config(target, files) if existing else (DEFAULT_PORT, {})
    port = port or previous
    project = SOURCE.parents[1]
    venv = (
        project / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    )
    if python is None:
        if saved.get("project") == str(project) and Path(saved["python"]).is_file():
            python = Path(saved["python"])
        else:
            python = venv if venv.is_file() else Path(sys.executable)
    # Resolving the final symlink of a venv interpreter loses the venv.
    python = python.expanduser().absolute()
    if not python.is_file() or not os.access(python, os.X_OK):
        raise ValueError("找不到可执行的 Python，请用 --python 指定解释器路径。")
    if data is None:
        data = Path(
            saved.get("data")
            or os.environ.get("SHIMIAO_DATA")
            or Path.home() / ".shimiao"
        )
    launch = dict(
        project=str(project), python=str(python), data=str(data.expanduser().resolve())
    )
    updates = {} if saved else files.copy()
    if saved != launch:
        updates["launch.local"] = json.dumps(launch, ensure_ascii=False).encode()
    if not saved or previous != port:
        updates["port.txt"] = f"{port}\n".encode()
    if not updates:
        return target, port
    dest.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest, prefix=".shimiao-") as tmp:
        staged = Path(tmp) / "shimiao"
        staged.mkdir()
        for name, content in updates.items():
            path = staged / name
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(content)
        if existing:
            for name in updates:
                (staged / name).replace(target / name)
        else:
            staged.rename(target)
    return target, port


def main():
    parser = argparse.ArgumentParser(description="安装 Codex 和 dsh 共享的拾秒技能")
    parser.add_argument(
        "--port", type=int, help=f"拾秒服务端口，首次默认 {DEFAULT_PORT}，重装时沿用"
    )
    parser.add_argument(
        "--python", type=Path, help="启动服务的 Python 路径，优先使用项目 .venv"
    )
    parser.add_argument(
        "--data", type=Path, help="已有资料库目录，默认 SHIMIAO_DATA 或 ~/.shimiao"
    )
    parser.add_argument("--dest", type=Path, help="技能父目录，默认 ~/.agents/skills")
    args = parser.parse_args()
    try:
        dest = args.dest or Path.home() / ".agents" / "skills"
        target, port = install(
            dest.expanduser(), args.port, python=args.python, data=args.data
        )
    except (OSError, RuntimeError, ValueError) as exc:
        parser.exit(1, f"安装失败：{exc}\n")
    print(f"拾秒技能已就绪：{target}（本机端口 {port}）")


if __name__ == "__main__":
    os.umask(0o077)
    main()
