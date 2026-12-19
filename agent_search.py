"""Small, read-only view of local results for an agent. Never export a shelf."""

from __future__ import annotations

from decimal import Decimal

import semantic
from catalog import check


def seconds(value):
    return format(Decimal(str(value)), "f")


def entry(key, label, text, start=None, end=None):
    fragment = f"#clip/{key}"
    if label in ("字幕", "章节", "画面文字") and start is not None and end is not None:
        code = {"字幕": "s", "章节": "c", "画面文字": "v"}[label]
        fragment += f"/{code}/{seconds(start)}/{seconds(end)}"
    else:
        start = end = None
    return dict(
        source=label, excerpt=text[:240], start=start, end=end, fragment=fragment
    )


def context(rows, req):
    """Resolve a link against the current collection, never by rank or supplied text."""
    key, source = req.get("id"), req.get("source")
    a, b = req.get("start"), req.get("end")
    check(type(a) in (int, float) and type(b) in (int, float) and 0 <= a < b <= 1e8)
    check(isinstance(key, str) and source in ("字幕", "章节", "画面文字"))
    row = next((r for r in rows if r["id"] == key), None)
    check(row is not None, "未找到作品")
    cues = row.get(
        {"字幕": "times", "章节": "chapters", "画面文字": "screen"}[source], []
    )
    text = next((c["text"] for c in cues if (c["start"], c["end"]) == (a, b)), None)
    if text is None and source == "字幕":
        text = next((t for x, y, t in semantic.windows(cues) if (x, y) == (a, b)), None)
    check(text is not None, "片段已变化，请重新查询")
    result = entry(key, source, text, a, b)
    if source == "字幕":
        before = [c for c in cues if a - 10 <= c["start"] < a]
        after = [c for c in cues if b <= c["start"] < b + 10]
        for name, block in [("before", before[-5:]), ("after", after[:5])]:
            result[name] = [
                dict(start=c["start"], end=c["end"], text=c["text"][:160])
                for c in block
            ]
    return dict(state="ready", hits=[result])


def handle(req, rows, meta, search):
    check(isinstance(req, dict))
    visible = [
        r
        for r in rows
        if not r.get("demo") and not meta.get(r["id"], {}).get("archive")
    ]
    if req.get("mode") == "context":
        return context(visible, req)
    check(req.get("mode") == "search")
    q = req.get("q")
    check(isinstance(q, str) and 0 < len(q.strip()) <= 120)
    limit, offset = req.get("limit", 8), req.get("offset", 0)
    author = req.get("author", "")
    check(type(limit) is int and 1 <= limit <= 10)
    check(type(offset) is int and 0 <= offset < 30)
    check(isinstance(author, str) and len(author) <= 160)
    kind = req.get("kind", "all")
    check(kind in ("all", "video", "timed"))
    ids = {
        r["id"]
        for r in visible
        if (kind == "all" or r["kind"] == "video")
        and (kind != "timed" or r["times"] or r["chapters"] or r.get("screen"))
        and author.strip().lstrip("@").casefold() in r.get("author", "").casefold()
    }
    if not ids:
        return dict(state="ready", hits=[], more=False)
    result = search(q.strip(), ids)
    if result["state"] != "ready":
        return dict(state=result["state"], hits=[])
    hits = [
        hit
        for hit in result["hits"]
        if hit["id"] in ids and (kind != "timed" or hit["start"] is not None)
    ]
    items = []
    for rank, hit in enumerate(hits[offset : offset + limit], offset + 1):
        items.append(
            dict(
                rank=rank,
                **entry(
                    hit["id"], hit["label"], hit["excerpt"], hit["start"], hit["end"]
                ),
            )
        )
    return dict(state="ready", hits=items, more=len(hits) > offset + limit)
