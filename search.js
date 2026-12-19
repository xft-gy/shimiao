/* 拾秒本地检索。只用书签、字幕、章节或画面文字已有的时间，不能从普通文稿推断。 */
(() => {
  'use strict';

  const clean = value => String(value ?? '').normalize('NFKC').toLowerCase()
    .replace(/[^\p{L}\p{M}\p{N}]/gu, '');
  const list = value => Array.isArray(value) ? value : [];
  const aliases = new Map();
  for (const group of [
    '批量 全部 全都 统一 一次性 一键 一口气 一次',
    '替换 修改 更改 改成 改为 换成 改掉 改完 改正 改回来 更正 改',
    '错误 出错 错字 错别字 写错 打错 拼错 错了 错的 有误 全错了 全错 全是错的 全都错了',
    '查找 搜索 查一下 搜一下 检索',
    '转文字 转写 语音转文字 语音识别 听写',
    '背景音乐 配乐 bgm', '封面 缩略图', '蒙版 遮罩',
    '配音 旁白', '快捷键 热键', '智能体 agent', '写代码 编程'
  ]) {
    const words = group.split(' ');
    for (const word of words) aliases.set(word, words.filter(x => x !== word && x.length > 1));
  }
  const filler = new Set(('请问 帮我找一下 帮我找 帮我 我想找 找一下 那个 之前 关于 ' +
    '怎么才能 怎么样 怎么办 怎么 如何 能不能 视频里 里面 里的 中的 的 了 和').split(' '));
  const split = new RegExp('(' + [...aliases.keys(), ...filler].sort((a, b) => b.length - a.length).join('|') + ')');

  // 一次筛选对每条收藏传入同一查询。仅缓存最近的查询和仍在使用的长转写。
  let previous;
  const transcripts = new WeakMap();
  function parse(q) {
    if (previous && previous.q === q) return previous;
    const raw = String(q ?? '').normalize('NFKC').toLowerCase();
    const key = clean(raw);
    const words = raw.split(/[^\p{L}\p{M}\p{N}]+/u).filter(Boolean);
    const parts = words.flatMap(s => s.replace(/^把(?=.{3})/u, '').split(split));
    const tokens = [...new Set(parts.filter(p => p && !filler.has(p)))];
    // 短词和固定搭配按原词找，避免把“我的”放宽为“我”，或把数量词当独立意图。
    const phrase = words.length === 1 && (key.length < 4 || tokens.every(t => aliases.has(t)));
    const terms = (phrase ? [key] : tokens).map(p => [p, ...(aliases.get(p) || [])]);
    return previous = {q, key, terms};
  }

  // 原句优先。自然问句拆成词组，要求所有实词在同一小段里出现，保留人名等未知词。
  function locate(text, {key, terms}, expand) {
    const exact = text.indexOf(key);
    if (exact >= 0) return {at: exact, points: text === key ? 140 : 125};
    if (!terms.length || terms.length > 16 || key.length > 120) return null;
    // 当问题包含批量操作时，要求数量修饰词与动作相近，避免把“第一次”与别处的“修改”误配。
    if (expand && /批量|全部|全都|统一|一次性|一键|一口气|一次/.test(key) && /改|替换|换成/.test(key) &&
       !/(批量|全部|全都|统一|一次性|一键|一口气|一次).{0,6}(替换|修改|更改|改|换成)|(替换|修改|更改|换成).{0,3}(全部|批量)/u.test(text))return null;
    let literal = 0;
    const hits = [];
    for (const term of terms) {
      const words = expand ? term : [term[0]];
      const present = words.filter(word => text.includes(word));
      if (!present.length) return null;
      if (present[0] === term[0]) literal++;
      hits.push(present);
    }
    const points = 80 + Math.round(20 * literal / terms.length);
    if (terms.length === 1) return {at: text.indexOf(hits[0][0]), points};
    // 每次推进最靠前的一组，直至找到覆盖所有词的窗口。
    const next = (words, from) => {
      let at = Infinity;
      for (const word of words) {
        const pos = text.indexOf(word, from);
        if (pos >= 0 && pos < at) at = pos;
      }
      return at;
    };
    const positions = hits.map(words => next(words, 0));
    while (true) {
      const start = Math.min(...positions), end = Math.max(...positions);
      if (!Number.isFinite(end)) return null;
      if (end - start <= 90) return {at: start, points};
      const i = positions.indexOf(start);
      positions[i] = next(hits[i], end - 90);
    }
  }

  // 从原文取上下文，不用清洗后的字符位置直接裁切含空格或标点的原文。
  function excerpt(raw, at) {
    if (raw.length <= 120) return raw;
    let offset = 0, count = 0;
    for (const c of raw) {
      count += clean(c).length;
      if (count > at) break;
      offset += c.length;
    }
    let lo = Math.min(raw.length - 118, Math.max(0, offset - 18));
    let hi = lo + 118;
    if (/[\uDC00-\uDFFF]/.test(raw[lo])) lo++;
    if (/[\uD800-\uDBFF]/.test(raw[hi - 1])) hi--;
    return (lo ? '…' : '') + raw.slice(lo, hi) + (hi < raw.length ? '…' : '');
  }

  globalThis.findClip = function (d, q, field = 'all') {
    const query = parse(q);
    if (!query.key) return {score: 0, label: '', excerpt: '', start: null, end: null, mark: null};
    if (!d) return null;
    let best = null;
    function check(raw, label, weight, cue, mark = null, body = false) {
      if (typeof raw !== 'string' || !raw) return;
      let text;
      if (body && raw.length > 500) {
        let cached = transcripts.get(d);
        if (cached?.raw !== raw) {
          cached = {raw, text: clean(raw)};
          transcripts.set(d, cached);
        }
        text = cached.text;
      } else text = clean(raw);
      const hit = locate(text, query, body);
      if (!hit) return;
      const score = weight + hit.points;
      if (best && best.score >= score) return;
      const start = Number.isFinite(cue?.start) && cue.start >= 0 ? cue.start : null;
      const end = start !== null && Number.isFinite(cue?.end) && cue.end > start ? cue.end : null;
      best = {score, label, excerpt: excerpt(raw, hit.at), start, end, mark};
    }
    // 文本得分在 80 到 140 之间。间隔 70 分，保证书签、字幕、章节、画面文字、正文依次优先。
    if (field === 'all' || field === 'note') {
      const meta = d.meta || {};
      for (const mark of list(meta.marks)) check(mark?.name, '书签', 280, mark, mark?.id ?? null);
      check(meta.note, '备注', 26);
      check(meta.folder, '文件夹', 20);
      for (const tag of list(meta.tags)) check(tag, '标签', 20);
    }
    if (field === 'all' || field === 'title') check(d.title, '标题', 14);
    if (field === 'all' || field === 'author') check(d.author, '作者', 14);
    if (field === 'all') check(d.category, '分类', 4);
    if (field === 'all' || field === 'text') {
      for (const cue of list(d.times)) check(cue?.text, '字幕', 210, cue, null, true);
      for (const chapter of list(d.chapters)) check(chapter?.text, '章节', 140, chapter, null, true);
      check(d.transcript, '正文', 0, null, null, true);
    }
    if (field === 'all' || field === 'text' || field === 'screen') {
      for (const cue of list(d.screen)) check(cue?.text, '画面文字', 70, cue, null, true);
    }
    return best;
  };
})();
