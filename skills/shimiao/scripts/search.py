"""Query the loopback-only Shimiao service without proxies or redirects."""

from __future__ import annotations

import argparse
import http.client
import json
import os
from pathlib import Path
import re
import sys
import time

FRAGMENT = re.compile(
    r"#clip/([0-9]{8,22})(?:/([sc])/([0-9]+(?:\.[0-9]+)?)/([0-9]+(?:\.[0-9]+)?))?"
)


class SearchError(Exception):
    pass


def local_port():
    file = Path(__file__).resolve().parents[1] / "port.txt"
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


def context_payload(url, base):
    match = FRAGMENT.fullmatch(url[len(base) :]) if url.startswith(base) else None
    if not match or not match[2]:
        raise SearchError("请使用本机拾秒返回的带时间片段链接。")
    return dict(
        mode="context",
        id=match[1],
        source="字幕" if match[2] == "s" else "章节",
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
    health = request(port)
    if health.get("app") != "shimiao-community-v1" or health.get("skill") != 1:
        raise SearchError("请启动支持 Skill 的拾秒完整版（0.5.0 或更新）。")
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
            if not FRAGMENT.fullmatch(fragment):
                raise SearchError("结果缺少有效的本机片段链接。")
            hit["local_url"] = base + fragment
            if args.context and payload["source"] == "字幕":
                for line in hit.get("before", []) + hit.get("after", []):
                    section = f"#clip/{payload['id']}/s/{line['start']}/{line['end']}"
                    if FRAGMENT.fullmatch(section):
                        line["local_url"] = base + section
        return result


def main(argv=None):
    cli = argparse.ArgumentParser(description="在本机拾秒中查已同步的收藏")
    group = cli.add_mutually_exclusive_group(required=True)
    group.add_argument("query", nargs="?", help="你记得的内容")
    group.add_argument("--context", metavar="URL", help="查看一条结果前后相邻的字幕")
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
