"""Install the shared Codex / dsh skill without copying local library data."""

from __future__ import annotations

import argparse
import os
import stat
import tempfile
from pathlib import Path

SOURCE = Path(__file__).resolve().parent / "skills" / "shimiao"
FILES = ("SKILL.md", "agents/openai.yaml", "scripts/search.py")
DEFAULT_PORT = 18357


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


def install(dest: Path, port: int | None = None) -> tuple[Path, int]:
    if port is not None and not 1 <= port <= 65535:
        raise ValueError("端口必须在 1 到 65535 之间。")
    check_directory(SOURCE.parent)
    check_directory(SOURCE)
    files = {name: read_file(SOURCE / name) for name in FILES}

    target = dest / "shimiao"
    for path in (dest.parent, dest, target):
        check_directory(path)
    existing = target.exists()
    if existing:
        try:
            for name, data in files.items():
                if read_file(target / name, len(data)) != data:
                    raise ValueError(f"{name} 内容不同")
            raw = read_file(target / "port.txt", 6)
            previous = int(raw)
            if not 1 <= previous <= 65535 or raw != f"{previous}\n".encode():
                raise ValueError("port.txt 格式有变动")
        except (OSError, ValueError) as exc:
            raise ValueError(
                f"无法确认已有技能与当前版本一致，未覆盖 {target}。"
                f"请先检查并备份移走该目录。原因：{exc}"
            ) from exc
        if port is None or port == previous:
            return target, previous

    port = port or DEFAULT_PORT
    dest.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest, prefix=".shimiao-") as tmp:
        staged = Path(tmp) / "shimiao"
        staged.mkdir()
        config = staged / "port.txt"
        config.write_bytes(f"{port}\n".encode())
        if existing:
            config.replace(target / "port.txt")
        else:
            for name, data in files.items():
                path = staged / name
                path.parent.mkdir(exist_ok=True)
                path.write_bytes(data)
            staged.rename(target)
    return target, port


def main():
    parser = argparse.ArgumentParser(description="安装 Codex 和 dsh 共享的拾秒技能")
    parser.add_argument(
        "--port", type=int, help=f"拾秒服务端口，首次默认 {DEFAULT_PORT}，重装时沿用"
    )
    parser.add_argument("--dest", type=Path, help="技能父目录，默认 ~/.agents/skills")
    args = parser.parse_args()
    try:
        dest = args.dest or Path.home() / ".agents" / "skills"
        target, port = install(dest.expanduser(), args.port)
    except (OSError, RuntimeError, ValueError) as exc:
        parser.exit(1, f"安装失败：{exc}\n")
    print(f"拾秒技能已就绪：{target}（本机端口 {port}）")


if __name__ == "__main__":
    os.umask(0o077)
    main()
