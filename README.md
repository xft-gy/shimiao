# 拾秒 · Shimiao

**你收藏了半小时的教程，下次想看的可能只有十四秒。**

拾秒是一个用 AI 辅助开发的本机收藏夹。把散在抖音里的教程整理到电脑上，有字幕就能查讲过的话，有对应视频就能点开那一段。给它起个自己记得住的名字，下次直接点书签。

[下载单文件试用版](https://github.com/xft-gy/shimiao/releases/download/v0.1.0/shimiao-demo.html) · [下载完整项目](https://github.com/xft-gy/shimiao/releases/download/v0.1.0/shimiao-v0.1.0.zip) · [查看版本](https://github.com/xft-gy/shimiao/releases)

## 先试一遍

在电脑上下载上面的 HTML 文件，用 Chrome 或 Edge 打开。无需安装 Python、登录抖音或准备自己的视频。试用版只带一段原创静音练习，书签只在当前页面有效。

1. 查「批量改字幕」。教程名叫《给片子做最后一次检查》，所以只查标题会错过它。
2. 切到「视频内容」，点命中的原句，从 **00:08** 看起。
3. 给这段夹个书签，叫「人名又错了」。再点一次书签，就能回到这一步。

![完整版里查出第 8 至 16 秒并回看原片](docs/preview.png)

上图的字幕编辑器是教程画面。拾秒帮你找回教程里的那一步，实际改字幕仍在你用的剪辑软件里操作。

## 用自己的收藏

下载并解压完整项目。电脑需要 Python 3，推荐 3.11 或 3.12。基础功能只用标准库和现代浏览器，不需要 API Key。

- macOS 可以运行 `start.command`，Windows 可以运行 `start.bat`。如果系统没有 Python 或无法直接打开脚本，请先安装 Python，在解压后的项目目录中打开终端。
- macOS / Linux 运行 `python3 -B server.py --open`，Windows 运行 `python -B server.py --open`。
- 浏览器会打开 [本机拾秒](http://127.0.0.1:18357/)。保留终端窗口，结束时按 Ctrl+C。不要直接打开项目里的 index.html。
- 首次使用可点「一键试用」，之后也能在「使用说明」中找到入口。演示数据不会写入导出的收藏清单。

| 你手上有什么 | 能做什么 |
| --- | --- |
| 抖音作品完整链接 | 一行一条粘贴，可填标题、作者、文字稿，打开原作品。短链接请先在浏览器展开。 |
| CSV 或 JSON 清单 | 按作品 ID 合并，管理视频、图文和文章。也可以用下面的可选同步读取自己的抖音收藏清单。 |
| 收藏记录 | 建文件夹、加标签和备注，标为稍后看或已看完，批量移动、归档与恢复。归档不会删除文件。 |
| 正文、文字稿或字幕 | 跨收藏查内容、标题、作者、备注与书签。每条作品展示最匹配的一处，时间字幕可在详情里逐条看。 |
| 对应的本机 MP4 | 在详情里关联，手动选取起止点、命名片段书签。未配字幕也可以夹书签。 |
| MP4 和带时间的字幕 | 点击命中结果直接播放对应片段。支持 UTF-8 的 SRT、VTT。没字幕可选装本机语音识别。 |

检索用本地关键词和少量近义词规则。例如「批量改」也会尝试匹配「全部替换」。没有字幕或正文时，只凭链接无法查到视频里的台词。拾秒不会推测没有依据的时间，也不会自动理解画面。书签保存起止时间和名字，不剪出新视频。

### 清单格式

UTF-8 编码。CSV 示例中的编号为虚构数据，请换成自己的作品 ID。也可把 `id` 列换成 `url` 填完整作品链接。

```csv
id,title,author,kind,transcript
1000000000000000001,春日散步,小禾,video,逆光时先锁定曝光
```

JSON 数组可以附带按秒计的时间字幕。作品 ID 请用字符串，避免电子表格或 JavaScript 丢失末尾数字。类型支持 `video`、`image`、`article`。

```json
[
  {
    "id": "1000000000000000001",
    "title": "春日散步",
    "author": "小禾",
    "kind": "video",
    "times": [{"start": 2.5, "end": 6.0, "text": "逆光时先锁定曝光"}]
  }
]
```

常规清单单次最多 30,000 条。每条视频可以关联一份浏览器能播放的 MP4（建议 H.264，最多 3 GiB）和一份字幕（小于 8 MB）。MP4 会复制到本机资料库，请预留磁盘空间。当前版本不覆盖已关联的视频或时间字幕，请先核对文件。系统能找到 FFmpeg 时可以生成缩略图。

## 可选功能

为避免混用环境，可以先在项目目录运行 `python3 -m venv .venv`，再执行 `source .venv/bin/activate`。Windows 的命令提示符中用 `python -m venv .venv` 和 `.venv\Scripts\activate.bat`。以下步骤请使用同一环境，安装后重启拾秒。

### 只读同步抖音清单 · 实验功能

```sh
python -m pip install playwright
python -m playwright install chromium
python -B server.py --open
```

点击「同步抖音」，在打开的独立浏览器里自行登录抖音官网，按提示完成验证并停留在个人收藏页。此功能需要联网，只在你手动发起时读取网页加载的收藏清单，不下载整库视频，不更改平台上的收藏或文件夹。

- 「抖音同步」显示最近一次成功读取的清单。后来没再出现的记录仍可在本机「全部记录」或「归档」找到。
- 目前单次最多 3,500 条，登录等待 3 分钟，总时限 8 分钟。网页变化、验证、网络中断、空清单或超限等情况可能导致同步失败。失败时保留旧清单，可改用手动导入。
- 独立浏览器的登录状态保存在本机。仅用于自己有权访问的收藏，请遵守平台规则。此项目与抖音无隶属关系。

### 没字幕时在本机转写中文

```sh
python -m pip install faster-whisper zhconv
```

自行准备本地 CTranslate2 格式的多语言 faster-whisper 模型目录，例如 faster-whisper-small。目录中应有完整模型文件，包括 model.bin、config.json 和 tokenizer.json。模型权重未随项目分发，程序不会帮你联网下载。

```sh
# macOS / Linux，替换为实际目录
export SHIMIAO_MODEL="/path/to/faster-whisper-small"
python -B server.py --open
```

Windows PowerShell 中用 `$env:SHIMIAO_MODEL="D:\models\faster-whisper-small"`，再在同一个窗口运行 `python -B server.py --open`。选择已关联视频、还没有时间字幕的条目，点「生成时间字幕」。可批量处理，使用 CPU，长视频需要等待。自动识别可能听错，关键片段请对照原片并用书签微调。

## 数据与备份

- 服务只监听本机回环地址。默认资料库在用户主目录的 `.shimiao`，可用 `SHIMIAO_DATA` 改目录、`SHIMIAO_PORT` 改端口。请勿对外开放服务。多套库需使用各自的目录和端口。
- 数据文件是明文。请保护资料库、备份和 `douyin-profile` 登录目录，不要提交到 GitHub。录屏前建议使用干净的演示库。
- 「导出 JSON 备份」包含清单、文字、字幕时间、文件夹、标签、状态、备注和书签，不含视频文件、登录信息与演示作品。换机时自行保管原片，另行关联。
- 用「导入清单」合并备份。已有的本地整理与时间字幕优先保留。网页请求上限为 80 MiB，超大备份请先退出程序，再运行 `python3 -B server.py --restore backup.json`。恢复后重新启动拾秒。

## 开发与许可

```sh
python3 -B -m unittest discover -s tests
node --test tests/search.test.cjs
```

测试使用虚构数据，无需登录。测试检索需要 Node.js 18+。演示视频由 [生成脚本](demo/build.py) 绘制，可用 Pillow、中文字体和带 libx264 的 FFmpeg 重建。运行 `python3 demo/portable.py -o shimiao-demo.html` 可用仓库里的视频、字幕和检索代码生成单文件试用版。

项目采用 [MIT 许可证](LICENSE)。请只处理自己有权使用的资料。第三方视频、模型权重和可选依赖各自保留原有许可。
