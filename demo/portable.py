"""构建拾秒单文件试用版。运行 python demo/portable.py -o shimiao-demo.html。"""

import argparse
import base64
import json
from pathlib import Path
import re


def seconds(stamp):
    h, m, s = stamp.replace(",", ".").split(":")
    return 3600 * int(h) + 60 * int(m) + float(s)


def build(root, output):
    demo = root / "demo"
    times = []
    for block in re.split(
        r"\n\s*\n", (demo / "captions.srt").read_text(encoding="utf-8-sig").strip()
    ):
        _, span, text = block.split("\n", 2)
        start, end = map(seconds, span.split(" --> "))
        times.append(dict(start=start, end=end, text=text))
    search = (root / "search.js").read_text(encoding="utf-8")
    video = base64.b64encode((demo / "clip.mp4").read_bytes()).decode("ascii")
    data = json.dumps(times, ensure_ascii=False).replace("<", "\\u003c")
    output.write_text(
        PAGE.replace("@SEARCH@", search)
        .replace("@TIMES@", data)
        .replace("@VIDEO@", video),
        encoding="utf-8",
    )


PAGE = r"""<!doctype html>
<html lang="zh-CN">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; media-src data:; img-src data:; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>拾秒 · 离线试用</title>
<link rel="icon" href="data:,">
<style>
*{box-sizing:border-box}
body{margin:0;background:#faf9f5;color:#132f2d;font:16px/1.6 -apple-system,"PingFang SC","Microsoft YaHei",sans-serif}
header{background:#132f2d;color:white}
nav,main{width:min(1080px,92%);margin:auto}
nav,.row{display:flex;align-items:center;gap:10px}
nav{height:74px}nav strong{font-size:25px}nav span{font-size:13px;color:#cde3d9;background:#254844;padding:2px 8px;border-radius:5px}
a{margin-left:auto;color:#fdcb5c;text-decoration:none;font-size:15px}
main{padding:clamp(24px,5vh,60px) 0}
h1,h2,p{margin:0}h1{font-size:clamp(25px,3.3vw,38px);letter-spacing:-.035em;line-height:1.35}
h2{font-size:18px}p{color:#586966;margin:8px 0 22px}
article{display:grid;grid-template-columns: .84fr 1.16fr;gap:24px;align-items:start}
section{min-width:0;background:white;border:1px solid #d8ded7;border-radius:16px;padding:22px}
button,input{font:inherit;color:inherit;border:1px solid #d8ded7;border-radius:9px;padding:9px 13px;background:white}
button{cursor:pointer;font-size:15px}button:hover{background:#f2f6f3}
button:focus-visible,input:focus-visible{outline:3px solid #e8a32d;outline-offset:2px}
input{width:100%;min-width:0}
#q{font-size:18px;font-weight:550;margin:16px 0 12px;padding:13px 14px}
#scope{background:#f1f4f0;padding:4px;border-radius:10px;gap:4px}
#scope button{flex:1;border:none;color:#46615c;background:none}
#scope [aria-pressed=true],button.green{background:#096859;color:white}
.green:hover{background:#075548}
#results{margin-top:20px;padding-top:16px;border-top:1px solid #e2e5df}
#status{font-size:15px;color:#506963;display:block}
#jump{display:block;text-align:left;padding:14px 16px;width:100%;line-height:1.65;margin-top:12px;background:#f6faf7;border:1px solid #b9d6ca}
#jump:hover{border-color:#096859}
#jump b{display:block;color:#096859;font-size:14px;margin-bottom:4px}
#jump[hidden],[hidden]{display:none!important}
#switch{margin-top:16px;background:#fdcb5c;border-color:transparent;font-weight:600}
#switch:hover{background:#f6bb37}
small{color:#586966;font-size:14px;display:block}
#tip{margin-top:22px}
video{width:100%;display:block;aspect-ratio:16/9;background:#132f2d;border-radius:10px;margin:12px 0}
#info{margin-left:auto;font-size:13px;color:#586966}
#save,#replay{flex:none;white-space:nowrap}
#selected{font-size:14px;color:#096859;flex:1}
#saved{margin-top:14px;flex-wrap:wrap}#name{flex:1;min-width:110px}
#note{margin-top:12px}
@media(max-width:810px){article{grid-template-columns:1fr;gap:14px}section{padding:16px}nav{height:60px}main{padding:20px 0}p{font-size:15px;margin-bottom:15px}#tip{margin-top:12px}h2{font-size:16px}#q{margin:10px 0}#results{margin-top:12px;padding-top:12px}}
@media(max-width:440px){#info{font-size:12px}nav span{font-size:12px}a{font-size:14px}#selected{font-size:13px}#saved{gap:7px}#saved label{width:100%}}
</style>
<header><nav>
<svg width="27" height="34" viewBox="0 0 32 39" aria-hidden="true">
<path d="M2 5Q2 2 6 2H26Q30 2 30 6V36L16 27 2 36Z" fill="#ffcb59"/>
<path d="M11 9L23 16 11 23Z" fill="#183431"/></svg>
<strong>拾秒</strong><span>离线试用</span>
<a href="https://github.com/xft-gy/shimiao" target="_blank" rel="noopener noreferrer">查看完整项目 ↗</a>
</nav></header>
<main>
<h1>记得视频里的一句话？</h1>
<p>试试搜「批量改字幕」。从标题切到视频内容，点一句字幕就能回到那一秒。</p>
<article>
<section>
<h2><label for="q">搜索收藏</label></h2>
<input id="q" type="search" value="批量改字幕" maxlength="150" autocomplete="off" placeholder="输入标题或字幕关键词">
<div class="row" id="scope" role="group" aria-label="搜索范围">
<button id="title" aria-pressed="true">标题</button><button id="text" aria-pressed="false">视频内容</button></div>
<div id="results" aria-live="polite">
<span id="status"></span>
<button id="switch">改搜视频内容 →</button>
<button id="jump" hidden><b id="range"></b><span id="excerpt"></span></button>
</div>
<small id="tip">内置一条虚构收藏。还可以试搜「全部替换」或「回放」。</small>
</section>
<section id="player">
<div class="row"><h2 id="heading">给片子做最后一次检查</h2><span id="info">静音 · 24 秒</span></div>
<video id="v" preload="auto" controls playsinline muted src="data:video/mp4;base64,@VIDEO@" aria-label="字幕校对演示"></video>
<div class="row"><span id="selected" role="status">点字幕结果，试播对应片段。</span>
<button id="save" class="green" hidden>夹书签</button></div>
<div class="row" id="saved" hidden>
<label for="name">书签名</label><input id="name" maxlength="40" placeholder="点此改名" autocomplete="off">
<button id="replay">回放书签</button>
</div>
<small id="note">可夹一枚临时书签，点书签名即可改名。刷新或关闭页面后不会保留。</small>
</section>
</article>
</main>
<script>
@SEARCH@
</script>
<script>
'use strict';
const el = id => document.getElementById(id);
const doc = {title:el('heading').textContent, times:@TIMES@};
const v = el('v'), q = el('q');
let field = 'title', hit, active, saved, frame, stopping;
const stamp = t => '00:' + String(Math.floor(t)).padStart(2,'0');
const span = cue => stamp(cue.start)+' – '+stamp(cue.end);
function search(mode) {
  field = mode;
  for (const key of ['title','text']) el(key).setAttribute('aria-pressed',String(field===key));
  hit = findClip(doc,q.value,field);
  const empty = hit?.score===0;
  el('jump').hidden = !hit || empty;
  el('switch').hidden = field!=='title' || !!hit;
  el('status').textContent = empty ? '请输入关键词。' : hit ? (field==='title'?'找到 1 条标题':'找到字幕，点下方片段播放。') :
    field==='title'?'标题里没有找到这句话。':'字幕里没有找到这句话，换个词试试。';
  if (!hit || empty) return;
  el('range').textContent = hit.start===null?'▶ 播放完整视频':'▶  '+span(hit);
  el('excerpt').textContent = hit.excerpt;
}
function watch() {
  cancelAnimationFrame(frame);
  if (!stopping || v.paused || v.seeking) return;
  if (v.currentTime >= active.end) {
    stopping = false;
    v.pause();
    v.currentTime = active.end;
    el('selected').textContent = '已播完 '+span(active);
  } else frame = requestAnimationFrame(watch);
}
function play(cue) {
  active = cue.start===null ? null : cue;
  stopping = !!active;
  el('save').hidden = !active;
  el('save').textContent = saved ? '替换书签' : '夹书签';
  el('selected').textContent = active ? '选段 '+span(active) : '完整视频';
  v.currentTime = cue.start ?? 0;
  v.play().then(watch).catch(e=>{
    if(e.name!=='AbortError') el('selected').textContent='请用支持视频播放的浏览器打开。';
  });
  if (innerWidth<=810) el('player').scrollIntoView({block:'nearest'});
}
v.onplaying = v.onseeked = v.ontimeupdate = watch;
el('title').onclick = ()=>search('title');
el('switch').onclick = el('text').onclick = ()=>search('text');
q.oninput = ()=>search(field);
el('jump').onclick = ()=>play(hit);
el('save').onclick = ()=>{
  saved = active;
  el('saved').hidden = false;
  el('name').value = saved.excerpt.slice(0,40);
  el('name').select();
  el('save').textContent = '替换书签';
  el('replay').textContent = '回放 '+stamp(saved.start);
};
el('replay').onclick = ()=>play(saved);
el('name').onkeydown = event=>{
  if(event.key==='Enter'&&!event.isComposing) event.target.blur();
};
search('title');
</script>
</html>
"""


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root", type=Path, default=Path(__file__).resolve().parents[1]
    )
    parser.add_argument("-o", "--output", type=Path, default=Path("shimiao-demo.html"))
    args = parser.parse_args()
    build(args.root, args.output)
