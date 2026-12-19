"""Make OS-specific starter kits using only files in the release commit."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
import subprocess
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parent

MAC_START = """#!/bin/zsh -f
set -eu
cd "${0:A:h}/shimiao"
exec /bin/zsh -f setup-auto.command "$@"
"""
WIN_START = r"""@echo off
setlocal DisableDelayedExpansion
cd /d "%~dp0shimiao" || exit /b 1
call setup-auto.bat %*
exit /b %errorlevel%
"""
MAC_SKILL = """#!/bin/zsh -f
set -eu
cd "${0:A:h:h}/shimiao"
if [[ ! -x .venv/bin/python ]]; then
  print -u2 "请先双击最外层的 setup-auto.command 完成安装。"
  exit 1
fi
print "将为当前用户安装 Codex 和 dsh 共享的拾秒技能。查询结果可被智能体读取。"
read -r "reply?输入 y 确认安装，直接回车取消。 "
[[ "$reply" == y ]] || exit 0
.venv/bin/python -EsB install_skill.py --python .venv/bin/python
print "请在智能体里新开一个会话，再试试查收藏夹。"
"""
WIN_SKILL = r"""@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
cd /d "%~dp0..\shimiao" || exit /b 1
if not exist ".venv\Scripts\python.exe" (
  echo 请先双击最外层的 setup-auto.bat 完成安装。
  pause
  exit /b 1
)
echo 将为当前用户安装 Codex 和 dsh 共享的拾秒技能。查询结果可被智能体读取。
"%SystemRoot%\System32\choice.exe" /c YN /m "是否安装"
if not "%errorlevel%"=="1" exit /b 0
".venv\Scripts\python.exe" -EsB -X utf8 install_skill.py --python ".venv\Scripts\python.exe"
if not errorlevel 1 echo 请在智能体里新开一个会话，再试试查收藏夹。
pause
"""


def build(snapshot, output, platform):
    mac = platform == "macOS"
    suffix = "command" if mac else "bat"
    version = snapshot.read("VERSION").decode().strip()
    dest = output / f"shimiao-{platform}-v{version}.zip"
    date = snapshot.getinfo("VERSION").date_time
    with ZipFile(dest, "w", compression=ZIP_DEFLATED) as archive:

        def add(name, body, exec_mode=False):
            info = ZipInfo(f"Shimiao/{name}", date)
            info.create_system = 3
            info.external_attr = (0o100755 if exec_mode else 0o100644) << 16
            if isinstance(body, str):
                body = (body if mac else body.replace("\n", "\r\n")).encode("utf8")
            archive.writestr(info, body, compress_type=ZIP_DEFLATED)

        add("setup-auto." + suffix, MAC_START if mac else WIN_START, True)
        add("可选扩展/安装查收藏技能." + suffix, MAC_SKILL if mac else WIN_SKILL, True)
        add(
            "使用说明.txt",
            f"""拾秒 v{version}  ·  {platform}

1. 将整个文件夹解压到可写入的固定位置，双击最外层的 setup-auto.{suffix}。
2. 首次打开要联网准备组件和约 525 MB 的模型，可能需要几分钟。以后打开同一个文件。安装中断时关闭服务，重新打开即可检查缺少的组件。
3. 有权处理自己的资料时，确认自动同步设置，在单独打开的抖音官网窗口登录。先同步清单，再处理可用字幕和音轨。浏览器验证需本人完成。也可以暂不开启，导入本机清单。
4. 在拾秒中选「按意思查」，输入你还记得的内容。章节能定位到章首，字幕能定位到对应的句子。只有标题的记录没有逐句定位。
5. 保留终端窗口，自动计划只在拾秒运行期间执行。停止服务可在窗口里按 Control + C。

选用 Codex 或 dsh 时，先完成常规安装，然后打开「可选扩展」中的「安装查收藏技能」并确认。查询时摘录和本机链接可能进入智能体的模型服务。移动安装目录后需重新安装技能。

项目说明见 shimiao/README.md。不要把已使用的安装目录发给别人。
https://github.com/xft-gy/shimiao
""",
        )
        for name in snapshot.namelist():
            if (
                name.endswith("/")
                or name.startswith((".", "tests/", "docs/"))
                or name == "build_release.py"
            ):
                continue
            data = snapshot.read(name)
            if name.endswith(".bat"):
                data = data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
            add("shimiao/" + name, data, name.endswith(".command"))
    return dest


if __name__ == "__main__":
    source = subprocess.check_output(
        ["git", "archive", "--format=zip", "HEAD"], cwd=ROOT
    )
    with ZipFile(BytesIO(source)) as files:
        for system in ("macOS", "Windows"):
            print(build(files, ROOT.parent, system))
