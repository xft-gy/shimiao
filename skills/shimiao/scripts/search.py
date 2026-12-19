"""Query the loopback-only Shimiao service without proxies or redirects."""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCES = {"s": "字幕", "c": "章节", "v": "画面文字"}
FRAGMENT = re.compile(
    r"#clip/([0-9]{8,22})(?:/([scv])/([0-9]+(?:\.[0-9]+)?)/([0-9]+(?:\.[0-9]+)?))?"
)


class SearchError(Exception):
    pass


def local_port():
    file = ROOT / "port.txt"
    raw = os.environ.get("SHIMIAO_PORT") or (
        file.read_text("ascii").strip() if file.exists() else "18357"
    )
    if not re.fullmatch(r"[0-9]{1,5}", raw) or not 1 <= int(raw) <= 65535:
        raise SearchError("请检查拾秒本机端口配置。")
    return int(raw)


def request(port, payload=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=12)
    try:
        if payload is None:
            conn.request("GET", "/health")
        else:
            conn.request(
                "POST",
                "/api/skill",
                json.dumps(payload).encode(),
                headers={"Content-Type": "application/json", "X-Shimiao": "1"},
            )
        response = conn.getresponse()
        if response.status == 400:
            raise SearchError("查询条件无效或片段已经变化，请重新检索。")
        if response.status != 200:
            raise SearchError("拾秒本机服务未能完成查询。")
        data = json.loads(response.read(65537))
        if not isinstance(data, dict):
            raise SearchError("拾秒返回了未知响应。")
        return data
    finally:
        conn.close()


def launch_config(port):
    path = ROOT / "launch.local"
    if not path.exists() or int((ROOT / "port.txt").read_text("ascii")) != port:
        return None
    try:
        config = json.loads(path.read_bytes())
        paths = tuple(Path(config[k]) for k in ("project", "python", "data"))
        if not all(p.is_absolute() for p in paths):
            raise ValueError()
        return paths
    except (OSError, KeyError, TypeError, ValueError) as exc:
        raise SearchError("拾秒启动配置无效，请重新运行 install_skill.py。") from exc


def start_service(port, config):
    if not config:
        raise SearchError(
            "此端口未配置自动启动。请启动拾秒或重新运行 install_skill.py。"
        )
    project, python, data = config
    if not (data / "shelf.json").is_file():
        raise SearchError(
            "未找到已有拾秒资料库。请先导入或同步收藏，或用 install_skill.py --data 指定已有资料库。"
        )
    server = project / "server.py"
    if not python.is_file() or not server.is_file():
        raise SearchError(
            "拾秒项目或 Python 已移走。请在完整版目录重新运行 install_skill.py。"
        )
    env = dict(os.environ, SHIMIAO_PORT=str(port), SHIMIAO_DATA=str(data))
    for key in ("SHIMIAO_LOCAL_AUTO", "__PYVENV_LAUNCHER__"):
        env.pop(key, None)
    options = (
        dict(
            creationflags=subprocess.DETACHED_PROCESS
            | subprocess.CREATE_NEW_PROCESS_GROUP
        )
        if os.name == "nt"
        else dict(start_new_session=True)
    )
    # Never pass user text or URLs to the launcher. Only the installed project runs.
    return subprocess.Popen(
        [str(python), "-E", "-B", str(server), "--skill"],
        env=env,
        cwd=project,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        **options,
    )


def ensure_service(port):
    config = launch_config(port)
    child = None
    until = time.monotonic() + 20
    while True:
        try:
            health = request(port)
            break
        except ConnectionRefusedError:
            if child is None:
                child = start_service(port, config)
            # The data lock elects one server among concurrent first queries.
            # Even if our own child exits, wait for the winner to become ready.
            if time.monotonic() >= until:
                raise SearchError("拾秒未在时限内就绪，请检查 Python、资料库锁及端口。")
            time.sleep(0.15)
        except (OSError, ValueError, http.client.HTTPException, SearchError) as exc:
            raise SearchError(
                "端口已占用或拾秒响应异常。请检查本机服务和端口。"
            ) from exc
    if health.get("app") != "shimiao-community-v1" or health.get("skill") != 1:
        raise SearchError("此端口没有运行支持 Skill 的拾秒完整版，请检查版本和端口。")
    if config and "library" in health:
        expected = hashlib.sha256(os.path.normcase(str(config[2])).encode()).hexdigest()
        if health["library"] != expected:
            raise SearchError(
                "端口上的拾秒使用了另一套资料库。请核对安装时的 --data 和 --port。"
            )


def context_payload(url, base):
    match = FRAGMENT.fullmatch(url[len(base) :]) if url.startswith(base) else None
    if not match or not match[2] or not 0 <= float(match[3]) < float(match[4]) <= 1e8:
        raise SearchError("请使用本机拾秒返回的带时间片段链接。")
    return dict(
        mode="context",
        id=match[1],
        source=SOURCES[match[2]],
        start=float(match[3]),
        end=float(match[4]),
    )


def query(port, args):
    base = f"http://127.0.0.1:{port}/"
    if args.context:
        payload = context_payload(args.context, base)
    elif args.query and 0 < len(args.query.strip()) <= 120:
        payload = dict(
            mode="search",
            q=args.query.strip(),
            limit=args.limit,
            offset=args.offset,
            kind=args.kind,
            author=args.author,
        )
    else:
        raise SearchError("请提供 1 到 120 个字的描述，或用 --context 核对片段。")
    ensure_service(port)
    until = time.monotonic() + 90
    while True:
        result = request(port, payload)
        if result.get("state") == "building":
            if time.monotonic() >= until:
                raise SearchError("本机索引仍在建立，稍后可以再查。")
            time.sleep(1)
            continue
        if result.get("state") == "off":
            raise SearchError(
                "尚未安装「按意思查」。请在拾秒目录运行 setup-search 安装脚本。"
            )
        if result.get("state") != "ready" or not isinstance(result.get("hits"), list):
            raise SearchError("请检查拾秒本机搜索组件。")
        for hit in result["hits"]:
            fragment = hit.pop("fragment", "")
            match = FRAGMENT.fullmatch(fragment)
            if not match or (match[2] and hit.get("source") != SOURCES[match[2]]):
                raise SearchError("结果缺少有效的本机片段链接。")
            hit["local_url"] = base + fragment
            if args.context:
                if (
                    match[1] != payload["id"]
                    or hit.get("source") != payload["source"]
                    or not match[2]
                ):
                    raise SearchError("片段已变化，请重新检索。")
                for line in hit.get("before", []) + hit.get("after", []):
                    section = (
                        f"#clip/{match[1]}/{match[2]}/{line['start']}/{line['end']}"
                    )
                    if FRAGMENT.fullmatch(section):
                        line["local_url"] = base + section
        return result


def main(argv=None):
    cli = argparse.ArgumentParser(description="在本机拾秒中查已同步的收藏")
    group = cli.add_mutually_exclusive_group(required=True)
    group.add_argument("query", nargs="?", help="你记得的内容")
    group.add_argument(
        "--context", metavar="URL", help="核对带时间的字幕、章节或画面文字"
    )
    cli.add_argument("--author", default="", help="只在指定昵称中查")
    cli.add_argument("--kind", choices=("all", "video", "timed"), default="all")
    cli.add_argument("--limit", type=int, choices=range(1, 11), default=8)
    cli.add_argument("--offset", type=int, choices=range(0, 30), default=0)
    args = cli.parse_args(argv)
    try:
        data = query(local_port(), args)
    except SearchError as exc:
        data = {"error": str(exc)}
    except (OSError, http.client.HTTPException, ValueError, TypeError, AttributeError):
        data = {
            "error": "连接拾秒失败。请启动本机完整版，并确认服务端口与 Skill 配置一致。"
        }
    print(json.dumps(data, ensure_ascii=False))
    return 1 if "error" in data else 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
