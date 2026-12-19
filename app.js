'use strict';

const $ = selector => document.querySelector(selector);
const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({
  '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
})[c]);
const at = t => String(Math.floor(t / 60)).padStart(2, '0') + ':' + String(Math.floor(t % 60)).padStart(2, '0');

function clock(t) {
  const ms = Math.round(t * 1000);
  return at(ms / 1000) + (ms % 1000 ? '.' + String(ms % 1000).padStart(3, '0').replace(/0+$/, '') : '');
}

// 导入的时间可能精细到毫秒以下。链接中的数字只用于比对，展示使用本机原值。
const clipTime = t => Math.round(t * 1000) / 1000 === t ? clock(t) : t + ' 秒';

function seconds(input) {
  const t = input.trim();
  return /^\d+(?::[0-5]?\d){0,2}(?:\.\d{1,3})?$/.test(t)
    ? t.split(':').reduce((a, x) => 60 * a + Number(x), 0) : NaN;
}

const icons = {
  all: 'M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z',
  live: 'M5 3h14v18l-7-5-7 5Z',
  missing: 'M12 8v4l3 2M3 5v5h5M3 10a9 9 0 1 1 1 7',
  imported: 'M4 15v5h16v-5M12 16V3M7 11l5 5 5-5',
  pin: 'm12 3 3 6 6 1-4.5 4.5 1 6.5-5.5-3-5.5 3 1-6.5L3 10l6-1Z',
  seen: 'M21 12a9 9 0 1 1-4-7.5M7 11l5 5L22 5',
  marks: 'M5 7v14l6-4 6 4V7ZM8 3h12v14',
  archive: 'M3 5h18v4H3zM5 9v11h14V9M10 13h4',
  folder: 'M2 5h7l2 2h11v13H2Z',
  local: 'M2 4h20v13H2ZM8 21h8M12 17v4',
  demo: 'M8 6l10 6-10 6Z M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0',
  help: 'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0 M9 9a3 3 0 1 1 4 3l-1 1v1 M12 17h.1',
  export: 'M4 12v8h16v-8M12 15V3M7 8l5-5 5 5'
};
const icon = name => `<svg width="18" height="18" viewBox="0 0 24 24" fill="none"
  stroke="currentColor" stroke-width="1.7" stroke-linejoin="round" stroke-linecap="round"
  aria-hidden="true"><path d="${icons[name]}"/></svg>`;

const views = {
  all: ['全部记录', () => true],
  live: ['抖音同步', d => d.live],
  missing: ['本次未读到', d => d.syncMissing],
  imported: ['本地导入', d => d.imported && !d.demo],
  marks: ['片段书签', d => d.meta.marks?.length],
  pin: ['稍后看', d => d.meta.pin],
  seen: ['已看完', d => d.meta.seen],
  local: ['本机视频', d => d.local],
  demo: ['演示收藏', d => d.demo],
  archive: ['归档', d => d.meta.archive]
};
const fields = {all: '全部', semantic: '按意思查', title: '标题', text: '视频内容', screen: '画面文字', note: '备注与书签', author: '作者'};
const screenHint = '画面文字来自本机视频抽帧识别（OCR），时间指向字迹清晰的画面附近。文字和时间可能有误，核对台词请听原片。';
const types = {video: '视频', image: '图文', article: '文章'};
const dlog = $('#drawer'), form = $('#form'), q = $('#q'), filter = $('#filter');
const authorFilter = $('#authorFilter'), defaultHint = q.placeholder;
const pageSize = 24;
let data, docs = [], files = {}, state, page = 'all', folder = '', scope = 'all', size = pageSize;
let batch = false, hits = [], active, clip, stopAt = null;
let waiting, toastTimer, lastJob = -1, polling = false;
let currentJob = {}, dismissed, pollAgain = false;
let reviewBusy = false, loadNumber = 0, appliedLoad = 0;
let reading = false, playerBusy = false, playerTimer;
let semantic, composing = false;
const chosen = new Set();

function notify(message) {
  const toast = $('#toast') || document.createElement('div');
  toast.id = 'toast';
  toast.setAttribute('role', 'status');
  (dlog.open ? dlog : document.body).append(toast);
  toast.hidden = false;
  toast.textContent = message;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toast.hidden = true, 4200);
}

function errorMessage(error) {
  const msg = error?.message || '';
  return !msg || msg === 'Failed to fetch' ? '无法连接本机服务，请重启拾秒后重试。' : msg;
}

function showError(error) {
  if (!form.open) return notify(errorMessage(error));
  const box = $('#formError');
  box.textContent = errorMessage(error);
  box.hidden = false;
  box.scrollIntoView({block: 'nearest'});
}

window.addEventListener('unhandledrejection', event => {
  event.preventDefault();
  showError(event.reason);
});

async function api(path, body, signal) {
  const options = {headers: {'X-Shimiao': '1'}, cache: 'no-store', signal};
  if (body) {
    options.method = 'POST';
    if (body instanceof File) options.body = body;
    else {
      options.headers['Content-Type'] = 'application/json';
      options.body = JSON.stringify(body);
    }
  }
  const response = await fetch(path, options);
  if (!response.ok) {
    const failure = await response.json().catch(() => ({}));
    throw new Error(failure.error || '请求失败，请检查拾秒本机服务。');
  }
  return path === '/api/export' ? response.blob() : response.json();
}

function setState(s) {
  state = s;
  for (const d of docs) d.meta = s.by[d.id] || {};
  if (active) active.meta = s.by[active.id] || {};
  if (page === 'folder' && !s.folders.includes(folder)) page = 'all';
  draw();
}

async function act(action, args = {}) {
  const ret = await api('/api/update', {action, ...args});
  if (ret.state) setState(ret.state);
  return ret;
}

async function load() {
  // 快速采纳或撤回时，较早开始的轮询可能更晚返回。
  const request = ++loadNumber;
  const fresh = await api('/api/list');
  if (request < appliedLoad) return;
  appliedLoad = request;
  data = fresh;
  docs = data.items;
  for (const d of docs) {
    d.times ??= [];
    d.chapters ??= [];
    d.screen ??= [];
    d.hasText = !!(d.hasText || d.times.length || d.chapters.length || d.screen.length || d.transcript);
  }
  files = Object.fromEntries(docs.map(d => [d.id, d]));
  for (const id of chosen) {
    const row = files[id];
    if (!row || (page === 'live' && !row.live) || (page === 'missing' && !row.syncMissing)) {
      chosen.delete(id);
    }
  }
  if (page === 'missing' && !data.syncReview?.missing) {
    page = 'live';
    chosen.clear();
    batch = false;
  }
  $('#loading').hidden = true;
  updateCoverage();
  setState(data.state);
  // 后台索引只刷新列表。保持正在播放的视频、未保存的备注和弹窗表单原样。
  const updated = active && files[active.id];
  if (updated && $('#indexRefresh')) {
    $('#indexRefresh').hidden = updated.times.length === active.times.length &&
      updated.chapters.length === active.chapters.length && updated.screen.length === active.screen.length &&
      updated.indexStatus === active.indexStatus;
  }
  lastJob = data.job.rev;
  statusBar(data.job);
}

function statusBar(job) {
  clearTimeout(waiting);
  const paused = data.auto?.enabled && data.auto.paused;
  if (paused && !job.busy && !job.label) {
    job = {...job, label: '自动索引已暂停，请检查登录、网络或模型设置后重试。', error: true};
  }
  currentJob = job;
  if (reading !== !!job.reading) {
    reading = !!job.reading;
    updateSeekButtons();
  }
  if (job.busy) dismissed = null;
  const hidden = dismissed && job.rev === dismissed.rev && job.label === dismissed.label;
  $('#run').hidden = !job.busy && (!job.label || !!hidden);
  $('#run').classList.toggle('error', !!job.error);
  const label = (job.label || '') + (reading ? ' · 读完清单后可回抖音定位' : '');
  if ($('#runLabel').textContent !== label) $('#runLabel').textContent = label;
  $('#stop').hidden = !job.busy;
  $('#dismiss').hidden = !!job.busy;
  const canRetry = data.features.sync && (!data.auto?.speech || data.features.asr);
  $('#retryAuto').hidden = !canRetry || job.busy || !data.auto?.enabled || !(data.auto.paused ?? job.error);
  $('#sync').disabled = $('#startAuto').disabled = $('#startOnce').disabled = !!job.busy;
  updateReviewActions();
  updateAutoActions();
  // 定时任务可在网页打开期间由服务端发起。空闲时只查看任务状态。
  waiting = setTimeout(poll, job.busy ? 1400 : data.auto?.enabled ? 6000 : 30000);
}

async function poll() {
  if (polling) {
    pollAgain = true;
    return;
  }
  clearTimeout(waiting);
  polling = true;
  try {
    const job = await api('/api/job');
    if (job.rev !== lastJob) await load();
    else statusBar(job);
  } catch (error) {
    statusBar({busy: false, error: true, label: errorMessage(error) + ' 请刷新页面查看最新进度。'});
  } finally {
    polling = false;
    if (pollAgain) {
      pollAgain = false;
      clearTimeout(waiting);
      waiting = setTimeout(poll, 0);
    }
  }
}

$('#stop').onclick = () => act('cancel');
$('#dismiss').onclick = () => {
  dismissed = currentJob;
  $('#run').hidden = true;
};
$('#retryAuto').onclick = () => launch('retry_auto');
document.addEventListener('visibilitychange', () => {
  if (document.hidden && semantic && ['loading', 'building'].includes(semantic.state)) stopSemantic();
  if (!document.hidden && scope === 'semantic' && !semantic) draw();
  if (!document.hidden && data) poll();
});

async function launch(action, ids = [], options = {}) {
  await act(action, {ids, ...options});
  if (dlog.open) dlog.close();
  clearBatch();
  await poll();
}

const installer = /Mac/.test(navigator.platform) ? '双击 <code>setup-auto.command</code>'
  : /Win/.test(navigator.platform) ? '双击 <code>setup-auto.bat</code>'
    : '运行 <code>python3 -B setup_auto.py</code>';
const setupGuide = `在启动窗口按 Ctrl + C 退出拾秒，再到解压目录${installer}，补齐缺少的组件。`;
const browserSetup = `<p>${setupGuide}</p>
  <details><summary>手动配置浏览器</summary>
    <p>在启动拾秒的 Python 环境中安装 Playwright 和 Chromium，然后重启拾秒。</p>
    <pre>python -m pip install playwright
python -m playwright install chromium</pre>
  </details>`;

function seekButton(d, cue) {
  if (d.demo || d.kind !== 'video' || !Number.isFinite(cue?.start) || cue.start < 0 ||
      !Number.isFinite(cue.end) || cue.end <= cue.start) return '';
  return `<button class="seek" data-seek="${esc(d.id)}" data-start="${cue.start}" data-end="${cue.end}"
    title="${seekHint()}" ${reading || playerBusy ? 'disabled' : ''}>回抖音 ${at(cue.start)}</button>`;
}

function seekHint() {
  if (reading) return '正在读取收藏清单，读完后可用';
  if (playerBusy) return '正在定位，请稍候';
  return data.features.sync ? '在独立浏览器窗口中打开抖音原作并定位' : '查看手动定位方式与组件安装说明';
}

function updateSeekButtons() {
  for (const button of document.querySelectorAll('[data-seek]')) {
    button.disabled = reading || playerBusy;
    button.title = seekHint();
  }
}

function manualLink(d, start) {
  const url = workUrl(d.url || '');
  return url ? `<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">打开原作，手动定位到 ${at(start)} ↗</a>` : '';
}

// 播放器和同步、转写任务分别轮询。转写过程中仍可使用原作定位。
function playerStatus(result, d, start) {
  const box = $('#player');
  clearTimeout(playerTimer);
  if (playerBusy !== !!result.busy) {
    playerBusy = !!result.busy;
    updateSeekButtons();
    updateReviewActions();
  }
  const message = result.label || (playerBusy ? '正在打开抖音原作…' : '请查看独立浏览器窗口');
  box.dataset.id = d.id;
  box.hidden = false;
  box.classList.toggle('error', !!result.error);
  box.innerHTML = `<div>${esc(message)}${result.error ? manualLink(d, start) : ''}</div>
    ${playerBusy ? '' : '<button class="x" aria-label="关闭播放提示">×</button>'}`;
  if (playerBusy) return;
  box.querySelector('button').onclick = () => box.hidden = true;
  if (!result.error) playerTimer = setTimeout(() => box.hidden = true, 5200);
}

async function seek(button) {
  const {seek: id, start, end} = button.dataset;
  const d = files[id];
  if (!d || d.demo || d.kind !== 'video' || playerBusy || reading) return;
  $('#movie')?.pause();
  if (!data.features.sync) {
    return pop('回抖音定位', `<p>自动定位需要浏览器组件。也可以打开抖音网页，拖动进度条。</p>
      <p>${manualLink(d, Number(start))}</p>${browserSetup}`, null, '知道了');
  }
  $('#toast').hidden = true;
  const target = Number(start);
  playerStatus({busy: true}, d, target);
  try {
    await act('seek', {ids: [id], start: target, end: Number(end)});
    while (playerBusy) {
      const result = await api('/api/player');
      playerStatus(result, d, target);
      if (result.busy) await new Promise(resolve => setTimeout(resolve, 700));
    }
  } catch (error) {
    playerStatus({error: true, label: errorMessage(error)}, d, target);
  }
}

document.addEventListener('click', event => {
  const button = event.target.closest('[data-seek]');
  if (button) seek(button);
});

function pop(title, content, apply, caption = '确定', alt = '') {
  if (form.open) form.close();
  form.innerHTML = `<div class="row">
      <h2 id="formTitle">${esc(title)}</h2><div class="grow"></div>
      <button class="x" id="xpop" aria-label="关闭">×</button>
    </div>
    <div class="formBody">${content}</div>
    <div id="formError" role="alert" class="error" hidden></div>
    <div class="row foot">${alt}<div class="grow"></div>
      <button class="prime" id="apply">${esc(caption)}</button>
    </div>`;
  const submit = $('#apply');
  $('#xpop').onclick = () => form.close();
  submit.onclick = async () => {
    $('#formError').hidden = true;
    submit.disabled = true;
    try {
      if (apply) await apply();
      if (submit === $('#apply')) form.close();
    } catch (error) {
      showError(error);
    } finally {
      submit.disabled = false;
    }
  };
  form.showModal();
  form.scrollTop = 0;
  const input = form.querySelector('input,textarea');
  if (input && input.type !== 'file') input.focus();
  if (input && input.tagName === 'INPUT' && input.type === 'text') {
    input.onkeydown = event => {
      if (event.key === 'Enter' && !event.isComposing) submit.click();
    };
  }
}

// 只接受完整作品地址。保留作品 ID 的字符串形式，移除分享参数。
function workUrl(raw) {
  const match = /^https?:\/\/(?:www\.)?douyin\.com\/(video|note|article)\/(\d{8,22})\/?(?:[?#].*)?$/.exec(raw.trim());
  return match ? `https://www.douyin.com/${match[1]}/${match[2]}` : '';
}

async function importItems(text) {
  if (!text.trim()) throw new Error('请先选择清单或粘贴内容。');
  const {count} = await act('import', {text});
  await load();
  navigate('all');
  notify(count ? `已处理 ${count} 条记录，重复作品按 ID 合并。` : '已读取备份，文件夹已合并。');
}

function pasteLinks() {
  pop('粘贴作品链接', `
    <label>完整的抖音作品链接，每行一条
      <textarea id="urls" rows="4" spellcheck="false" placeholder="https://www.douyin.com/video/…"></textarea>
    </label>
    <p class="hint">支持视频、图文和文章。短链接请先在浏览器打开，再复制地址栏中的完整链接。</p>
    <div id="descriptions"></div>`, async () => {
    const lines = $('#urls').value.split(/\r?\n/);
    const unique = new Map();
    lines.forEach((line, index) => {
      if (!line.trim()) return;
      const url = workUrl(line);
      if (!url) throw new Error(`第 ${index + 1} 行需要完整的抖音作品链接，请检查域名和数字 ID。`);
      const entry = {url};
      for (const [key, value] of Object.entries(details.get(url) || {})) {
        if (value.trim()) entry[key] = value.trim();
      }
      unique.set(url, entry);
    });
    if (!unique.size) throw new Error('请先粘贴作品链接。');
    await importItems(JSON.stringify([...unique.values()]));
  }, '添加到本机', '<button id="toFile">导入清单</button>');

  const details = new Map();
  const section = $('#descriptions');
  $('#urls').oninput = () => {
    const urls = [...new Set($('#urls').value.split(/\r?\n/).map(workUrl).filter(Boolean))];
    section.replaceChildren();
    if (!urls.length) return;
    const tip = document.createElement('p');
    tip.className = 'hint';
    tip.textContent = `已识别 ${urls.length} 条链接。可选填标题、作者和文字，方便以后搜索。`;
    section.append(tip);
    for (const url of urls) {
      const entry = document.createElement('details');
      entry.open = urls.length === 1;
      const obj = details.get(url) || {};
      details.set(url, obj);
      const kind = url.includes('/note/') ? '图文' : url.includes('/article/') ? '文章' : '视频';
      const label = kind + ' · ' + url.split('/').pop();
      entry.innerHTML = `<summary>${esc(obj.title || label)}</summary>
        <div class="row">
          <label>标题<input name="title" maxlength="3000" autocomplete="off" placeholder="给这条收藏起个名字"></label>
          <label>作者<input name="author" maxlength="160" autocomplete="off" placeholder="作者昵称"></label>
        </div>
        <label>文字稿或正文<textarea name="transcript" spellcheck="false" rows="3" placeholder="粘贴可搜索的文字"></textarea></label>`;
      for (const input of entry.querySelectorAll('[name]')) {
        input.value = obj[input.name] || '';
        input.oninput = () => {
          obj[input.name] = input.value;
          entry.firstElementChild.textContent = obj.title?.trim() || label;
        };
      }
      section.append(entry);
    }
  };
  $('#toFile').onclick = importFile;
}

function importFile() {
  pop('导入收藏清单', `
    <label>选择 UTF-8 编码的 CSV 或 JSON 文件
      <input type="file" id="listFile" accept=".csv,.json,text/csv,application/json">
    </label>
    <label>也可直接粘贴清单内容
      <textarea id="rawList" rows="4" spellcheck="false" placeholder="id,title,author,url,kind,transcript"></textarea>
    </label>
    <p class="hint">每条提供完整的抖音作品链接或纯数字 ID。JSON 中请用字符串保存 ID，表格中请把 ID 列设为文本，避免长数字丢失精度。</p>
    <details>
      <summary>查看字段与示例</summary>
      <p>CSV 第一行写字段名，JSON 使用对象数组。标题 title、作者 author、正文 transcript 均可省略。kind 可填 video、image 或 article，分别表示视频、图文或文章。</p>
      <b>CSV</b>
      <pre>url,title,author
https://www.douyin.com/video/1000000000000000001,春日散步,小禾</pre>
      <b>JSON</b>
      <pre>[{
  "id": "1000000000000000001",
  "title": "春日散步",
  "kind": "video",
  "transcript": "今天去河边散步。"
}]</pre>
      <p class="hint">示例数字为占位符，请换成实际作品 ID。</p>
    </details>
    <p class="hint">此处也能恢复拾秒的 JSON 备份。已有备注、整理信息和时间字幕优先保留。</p>`,
    async () => {
      const file = $('#listFile').files[0];
      let raw = $('#rawList').value;
      if (file) {
        try {
          raw = new TextDecoder('utf-8', {fatal: true}).decode(await file.arrayBuffer());
        } catch {
          throw new Error('无法按 UTF-8 读取文件，请检查编码后重试。');
        }
      }
      await importItems(raw);
    }, '导入到本机', '<button id="toPaste">改用链接</button>');
  $('#toPaste').onclick = pasteLinks;
  $('#listFile').onchange = () => {
    if ($('#listFile').files.length) $('#rawList').value = '';
  };
  $('#rawList').oninput = () => $('#listFile').value = '';
}

async function tryDemo() {
  if (!docs.some(d => d.demo && !d.meta.archive)) {
    await act('demo');
    await load();
  }
  navigate('demo');
  q.value = '批量改字幕';
  scope = 'text';
  draw();
}

function exportBackup() {
  pop('导出 JSON 备份', `
    <p>备份包含收藏清单、正文、章节、时间字幕、画面文字、文件夹、备注、标签和书签。请妥善保管这个文件。</p>
    <p>登录信息、视频文件和演示素材不会导出。换电脑后可从「导入清单」恢复，再关联原视频。</p>`, async () => {
    const blob = await api('/api/export');
    const link = document.createElement('a');
    link.href = URL.createObjectURL(blob);
    link.download = '拾秒备份-' + new Date().toISOString().slice(0, 10) + '.json';
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 60000);
  }, '下载备份');
}

function clearBatch() {
  batch = false;
  chosen.clear();
  draw();
}

function navigate(view, which = '') {
  $('#toast').hidden = true;
  if (!playerBusy) $('#player').hidden = true;
  page = view;
  folder = which;
  q.value = '';
  authorFilter.value = '';
  scope = 'all';
  filter.value = '';
  size = pageSize;
  clearBatch();
  closeMenu();
  window.scrollTo(0, 0);
}

function folders(selected = '') {
  return '<option value="">未分组</option>' + state.folders.map(x =>
    `<option value="${esc(x)}" ${x === selected ? 'selected' : ''}>${esc(x)}</option>`
  ).join('');
}

function folderAction(old = '', callback) {
  pop(old ? '编辑文件夹' : '新建文件夹',
    `<input id="foldName" aria-label="文件夹名称" maxlength="45" placeholder="文件夹名称" value="${esc(old)}">`,
    async () => {
      const value = $('#foldName').value.trim();
      const moving = page === 'folder' && folder === old;
      await act(old ? 'rename' : 'new', {old, value});
      if (moving) navigate('folder', value);
      if (callback) callback(value);
    }, '保存', old ? '<button class="alert" id="deleteFold">删除文件夹</button>' : '');
  if (old) $('#deleteFold').onclick = () => pop('删除文件夹？',
    '作品会回到未分组。视频、笔记和抖音收藏都会保留。', () => act('remove', {old}), '确认删除');
}

function side() {
  const visible = docs.filter(d => !d.meta.archive);
  const counts = new Map();
  for (const d of visible) {
    const key = d.meta.folder;
    counts.set(key, (counts.get(key) || 0) + 1);
  }
  $('#views').innerHTML = Object.entries(views).map(([key, [name, fn]]) => {
    const count = key === 'archive' ? docs.length - visible.length :
      key === 'missing' ? docs.filter(fn).length : visible.filter(fn).length;
    if ((key === 'demo' || key === 'missing') && !count && page !== key) return '';
    return `<button class="${page === key ? 'on' : ''}" data-view="${key}">
        ${icon(key)}${name}<b>${count}</b>
      </button>`;
  }).join('');
  $('#folders').innerHTML = state.folders.map((name, i) => `
    <div class="fold ${page === 'folder' && folder === name ? 'on' : ''}">
      <button data-folder="${i}">${icon('folder')}<span>${esc(name)}</span><b>${counts.get(name) || 0}</b></button>
      <button title="编辑文件夹" aria-label="编辑 ${esc(name)}" data-edit="${i}">···</button>
    </div>`).join('') || '<div class="hint">点 ＋ 新建文件夹</div>';
}

function selectedView(d) {
  if (d.meta.archive && page !== 'archive' && page !== 'missing') return false;
  return page === 'folder' ? d.meta.folder === folder : views[page][1](d);
}

function filterOK(d) {
  return {
    local: d.local, text: d.hasText, time: d.times.length, chapter: d.chapters.length, screen: d.screen.length,
    empty: !d.hasText, video: d.kind === 'video',
    other: d.kind !== 'video', fresh: !d.meta.seen, '': true
  }[filter.value];
}

function updateReviewActions() {
  const busy = currentJob.busy || playerBusy;
  const locked = !!busy || reviewBusy || !data?.syncReview?.token;
  $('#acceptSync').disabled = $('#restoreSync').disabled = locked;
  $('#reviewWait').hidden = !busy;
}

function renderReview() {
  const review = data.syncReview;
  const box = $('#syncReview');
  box.hidden = !['all', 'live', 'missing'].includes(page) || !(review?.pending || review?.canRestore);
  if (box.hidden) return;
  const {received, missing, pending, previous, added, retained, baselineAt, at} = review;
  box.classList.toggle('accepted', !pending);
  $('#reviewTitle').textContent = pending
    ? `本次读到 ${received} 条，另有 ${missing} 条未读到`
    : `「抖音同步」已采用本次的 ${received} 条`;
  $('#reviewNote').textContent = pending
    ? `「抖音同步」仍保留 ${retained} 条（含归档）。采用本次清单后，未读到的作品只留在本机历史记录中。`
    : `其余 ${missing} 条仍保存在「全部记录」或「归档」。撤销后，${retained + missing} 条都会回到同步清单。`;
  const baseline = scheduleTime(baselineAt);
  const current = scheduleTime(at);
  $('#reviewCounts').textContent = [
    `${baseline ? baseline + ' ' : ''}原有 ${previous} 条`, `较基线新增 ${added} 条`,
    `${current ? current + ' ' : ''}读到 ${received} 条`
  ].join('　·　');
  $('#showMissing').textContent = page === 'missing' ? '返回抖音同步' : `查看未读到的 ${missing} 条`;
  $('#acceptSync').textContent = `采用这 ${received} 条`;
  $('#acceptSync').hidden = !pending;
  $('#restoreSync').hidden = !review.canRestore;
  updateReviewActions();
}

async function changeSync(action) {
  const review = data?.syncReview;
  const adopt = action === 'accept_sync';
  if (reviewBusy || currentJob.busy || playerBusy || !review?.token ||
      !(adopt ? review.pending : review.canRestore)) return;
  reviewBusy = true;
  updateReviewActions();
  try {
    await act(action, {token: review.token});
    await load();
    notify(adopt ? '已采用本次同步清单，全部历史记录已保留。' : '已撤销采用，恢复了此前保留的作品。');
  } catch (error) {
    // 清单可能已在其他窗口更新。刷新后由用户重新判断，不自动重提。
    await load().catch(() => {});
    showError(error);
  } finally {
    reviewBusy = false;
    updateReviewActions();
  }
}

// 覆盖情况以本机同步清单保留的视频为准，不使用当前搜索结果推算。
function updateCoverage() {
  $('#auto').disabled = false;
  $('#autoFlag').hidden = !data.auto?.enabled;
  $('#autoFlag').textContent = data.auto?.paused ? '已暂停' : '已开';
  $('#autoFlag').classList.toggle('paused', !!data.auto?.paused);
  const coverage = data.coverage;
  if (!coverage?.videos) return;
  $('#covVideos').textContent = coverage.videos;
  $('#covTimed').textContent = coverage.timed;
  $('#covChapters').textContent = coverage.chaptersOnly;
  $('#covScreen').textContent = coverage.screenOnly ?? 0;
  $('#covPlain').textContent = coverage.plainOnly;
  $('#covMetadata').textContent = coverage.metadataOnly;
  const missing = coverage.videos - coverage.timed;
  const gaps = coverage.gaps;
  $('#covGaps').hidden = !gaps || !missing;
  if (gaps && missing) {
    $('#covUntimed').textContent = missing;
    $('#gapTrack').textContent = gaps.track;
    $('#gapCombined').textContent = gaps.combined;
    $('#gapBlocked').textContent = gaps.blocked;
    $('#gapSilent').textContent = gaps.silent;
    $('#gapOther').textContent = gaps.other;
  }
  $('#covLocal').hidden = !coverage.localReady;
  $('#covLocal').textContent = `其中 ${coverage.localReady} 条有本机资料待处理，尚无时间字幕。可在「自动索引」中立即处理。`;
}

function cuesFor(d, label) {
  if (label === '字幕') return d.times;
  if (label === '章节') return d.chapters;
  if (label === '画面文字') return d.screen;
  return [];
}

function stopSemantic() {
  if (!semantic) return;
  clearTimeout(semantic.timer);
  semantic.controller.abort();
  semantic = null;
}

// 只保留当前查询。分页、勾选或保存书签时复用结果，更新清单或更换范围时重新查找。
function startSemantic(term, entries) {
  const request = {term, entries, controller: new AbortController(), state: 'loading'};
  semantic = request;
  const payload = {q: term, ids: entries.map(d => d.id)};
  const allowed = new Set(payload.ids);
  async function search() {
    if (semantic !== request) return;
    try {
      const result = await api('/api/semantic', payload, request.controller.signal);
      if (semantic !== request) return;
      request.state = result.state;
      if (result.state === 'building') {
        request.done = result.done;
        request.total = result.total;
        request.timer = setTimeout(search, 1000);
      } else if (result.state === 'ready') {
        request.rows = result.hits.filter(hit => allowed.has(hit.id)).map(hit => {
          const d = files[hit.id];
          // 只允许用这条作品已有的时间定位，标题与普通文稿没有对应时间。
          const cues = cuesFor(d, hit.label);
          const single = cues.some(c => c.start === hit.start && c.end === hit.end);
          const context = !single && hit.label === '字幕' && hit.end > hit.start &&
            cues.some(c => c.start === hit.start) && cues.some(c => c.end === hit.end);
          if (!single && !context) return {d, hit: {...hit, start: null, end: null}};
          return {d, hit: {...hit, context}};
        });
      }
    } catch {
      if (semantic !== request) return;
      request.state = 'error';
    }
    draw();
  }
  request.timer = setTimeout(search, 300);
}

function semanticResults(group, term) {
  const normalize = s => (s || '').normalize('NFKC').trim().toLowerCase().replace(/^@/, '');
  const author = normalize(authorFilter.value);
  const entries = group.filter(d => filterOK(d) && (!author || normalize(d.author).includes(author)));
  const count = `范围 ${entries.length} 条`;
  function message(title, text = '', actions = '') {
    return {count, empty: `<div class="empty" role="status"><b>${title}</b>${text}
      ${actions ? `<div class="row">${actions}</div>` : ''}</div>`};
  }
  const keywords = '<button id="toKeywords">改用关键词</button>';
  const retry = '<button id="retrySearch" class="prime">重试</button>' + keywords;
  if (semantic && (semantic.term !== term || entries.length !== semantic.entries.length ||
      entries.some((d, i) => d !== semantic.entries[i]))) stopSemantic();
  if (!entries.length) {
    return message('当前范围没有作品', author ? '试试只填作者昵称的一部分，或清空作者筛选。' : '',
      '<button id="reset">清空筛选</button>');
  }
  if (!term) return message('还记得大概讲了什么？', '例如「剪片时怎么一次纠正所有错字」');
  if ([...term].length > 120) return message('请把描述缩短到 120 个字以内', '', keywords);
  if (!semantic && !composing && !document.hidden) startSemantic(term, entries);
  if (!semantic || semantic.state === 'loading') return message('正在本机查找…');
  if (semantic.state === 'building') {
    const {done, total} = semantic;
    return message('正在本机建立索引' + (total ? `　${done} / ${total}` : '…'),
      '完成后会自动显示结果。你也可以先用关键词查找。', keywords);
  }
  if (semantic.state === 'off') {
    return message('还没安装「按意思查」',
      setupGuide + '<br>关键词查找仍可使用。', retry);
  }
  if (semantic.state !== 'ready') {
    return message('本机暂时无法按意思查找', '请检查本机搜索组件后重试。关键词查找仍可使用。', retry);
  }
  hits = semantic.rows;
  return hits.length ? {count: `可能相关 ${hits.length} 条`} :
    message('没有找到相关内容', '试试换个说法，或放宽筛选范围。', keywords);
}

// 有完整安装、部分组件未装好、仅运行基础版三种入口。新库只突出当前能做的一件事。
function setupIssues() {
  const labels = {sync: '同步抖音', asr: '自动听写', search: '按意思查'};
  const missing = data.features.setupMissing || [];
  return Object.keys(labels).filter(key => missing.includes(key)).map(key => labels[key]);
}

function renderWelcome(empty) {
  const {sync, asr} = data.features;
  const planned = data.auto?.enabled;
  const missing = setupIssues();
  const issue = $('#setupIssue');
  issue.hidden = !missing.length && (!empty || sync);
  if (!issue.hidden) {
    const prefix = missing.length ? `<b>${missing.join('、')}暂不可用。</b>`
      : '<b>想同步抖音收藏？</b>';
    issue.innerHTML = prefix + setupGuide;
  }

  $('.headerButtons').hidden = empty && !planned;
  $('#badge').hidden = empty;
  if (!empty) return;
  $('#heading').textContent = '我的收藏';
  $('#notice').textContent = '收藏保存在这台电脑上，导入清单无需登录。';
  const canStart = sync && !planned;
  $('#startAuto').hidden = $('#startOnce').hidden = !canStart;
  $('#startOptions').hidden = !!planned;
  $('#demo').classList.toggle('prime', !canStart && !planned);
  if (planned) {
    $('#startTitle').textContent = data.auto.paused ? '自动同步已暂停' : '已设置自动同步';
    $('#startCopy').textContent = data.auto.paused ? '在「自动索引」里检查计划，或先用示例试搜。'
      : '收藏读入后会显示在这里。等待时，可以先试搜示例视频。';
  } else if (sync) {
    $('#startTitle').textContent = '查收藏夹，找到那一段';
    $('#startCopy').textContent = asr
      ? '登录抖音，搜收藏里的标题和内容，有时间字幕就能定位到那句话。'
      : '可以先同步收藏清单，查标题、章节和已有字幕。';
  } else {
    $('#startTitle').textContent = '试试在视频里搜一句话';
    $('#startCopy').textContent = '用示例视频搜「批量改字幕」，看看这句话出现在第几秒。';
  }
}

function draw() {
  if (!data) return;
  side();
  renderReview();
  const group = docs.filter(selectedView);
  $('#heading').textContent = page === 'folder' ? folder : views[page][0];
  $('#badge').textContent = group.length;
  const empty = !docs.length && page === 'all';
  const showCoverage = data.coverage?.videos > 0 && (page === 'all' || page === 'live');
  $('#coverage').hidden = !showCoverage;
  $('#start').hidden = !empty;
  $('#library').hidden = empty;
  $('#add').hidden = empty;
  if (empty || scope !== 'semantic') stopSemantic();
  $('#export').disabled = !docs.some(d => !d.demo) && !state.folders.length;
  renderWelcome(empty);
  if (empty) return;

  const syncDate = String(data.syncReview?.at || data.at || '').slice(0, 16).replace('T', ' ');
  const hints = {
    live: syncDate ? '最近读取 ' + syncDate + '　·　已归档的作品单独显示' : '本机保留的抖音同步清单',
    missing: '含已归档作品。未读到不代表已取消收藏',
    imported: '由链接或清单导入，也可同时出现在抖音同步中',
    demo: '虚构演示，点击时间即可播放对应片段',
    archive: '归档只影响本机视图，抖音收藏保持原样',
    all: '本机保存，已归档的作品单独显示'
  };
  const hint = hints[page] || '整理结果仅保存在本机';
  $('#notice').textContent = showCoverage ? hint : [
    group.filter(d => d.times.length).length + ' 条有时间字幕',
    group.filter(d => !d.times.length && d.chapters.length).length + ' 条有章节但无逐句字幕',
    group.filter(d => d.screen.length).length + ' 条有画面文字',
    hint
  ].filter(Boolean).join('　·　');
  for (const button of $('#fields').children) {
    const on = scope === button.dataset.field;
    button.classList.toggle('on', on);
    button.setAttribute('aria-pressed', String(on));
  }
  const byMeaning = scope === 'semantic';
  $('#semanticOptions').hidden = !byMeaning;
  q.placeholder = byMeaning ? '描述大意，不必记住原话' : scope === 'screen' ? '查画面上的字，如按钮名、菜单或路牌' : defaultHint;
  q.maxLength = byMeaning ? 120 : 150;

  const term = q.value.trim();
  hits = [];
  if (byMeaning) return renderResults(semanticResults(group, term));
  for (const d of group) {
    if (!filterOK(d) || (scope === 'screen' && !d.screen.length)) continue;
    const hit = findClip(d, term, scope);
    if (!hit) continue;
    if (!term && page === 'marks' && d.meta.marks?.length) {
      const m = d.meta.marks[0];
      Object.assign(hit, {label: '书签', excerpt: m.name, start: m.start, end: m.end, mark: m.id});
    }
    hits.push({d, hit});
  }
  if (term) hits.sort((a, b) => b.hit.score - a.hit.score);
  renderResults({count: (term ? '找到 ' : '共 ') + hits.length + ' 条', empty: noResults(term)});
}

function renderResults({count, empty}) {
  $('#nfound').textContent = count;
  $('#actions').hidden = !batch;
  $('#batch').textContent = batch ? '退出批量' : '批量整理';
  if (batch) $('#actions').innerHTML = `
    <b>已选 ${chosen.size} 条</b>
    <button data-b="visible">选中已显示的作品</button><button data-b="none">清空</button>
    <button data-b="folder">移到文件夹</button><button data-b="pin">稍后看</button>
    <button data-b="seen">已看完</button><button data-b="archive">${page === 'archive' ? '恢复' : '归档'}</button>
    <button data-b="asr">生成时间字幕</button>`;
  $('#results').innerHTML = hits.slice(0, size).map(card).join('') || empty;
  const remaining = hits.length - size;
  $('#more').innerHTML = remaining > 0 ? `<button>再显示 ${Math.min(pageSize, remaining)} 条</button>` : '';
}

function noResults(term) {
  const messages = {
    live: '点击「同步抖音」查看登录与只读同步说明。',
    imported: '点击「添加收藏」，粘贴完整作品链接或导入清单。',
    marks: '在章节、字幕、画面文字或本机视频上点「夹个书签」，保存想回看的片段。',
    local: '打开视频收藏，点击「关联本机 MP4」添加已有原片。',
    archive: '已归档的作品会留在这里，随时可以恢复。',
    folder: '打开作品选择文件夹，或在「全部记录」中批量整理。',
    all: '可以在「归档」里恢复作品，或重新添加收藏。'
  };
  let body = messages[page] || '打开作品，在详情里标记状态。';
  if (term || filter.value || scope === 'screen') {
    body = scope === 'text' ? '仅搜索已保存的正文、字幕、章节和画面文字。'
      : scope === 'screen' ? '只查本机视频里已识别的画面文字。可以换个词或改查视频内容。'
      : '可以换个词，或清空当前筛选。';
    body += '<div class="row">';
    if ((term && scope === 'title') || scope === 'screen') body += '<button id="toText" class="prime">改查视频内容</button>';
    body += '<button id="reset">清空筛选</button></div>';
  }
  return `<div class="empty"><b>${term ? '没有匹配的收藏' : '这里暂时没有作品'}</b>${body}</div>`;
}

function highlight(source) {
  const plain = String(source ?? ''), term = q.value.trim();
  if (!term || scope === 'semantic') return esc(plain);
  const words = term.split(/\s+/).map(w => w.replace(/[.*+?^{}$()|[\]\\]/g, '\\$&'));
  return plain.split(new RegExp('(' + words.join('|') + ')', 'gi')).map((p, i) =>
    i % 2 ? '<mark>' + esc(p) + '</mark>' : esc(p)).join('');
}

function hitLabel(hit) {
  if (hit.context) return '连续字幕';
  const label = hit.label === '章节' ? '章节（非逐字）' :
    hit.label === '画面文字' && hit.start != null ? '画面文字 · 大致位置' : hit.label;
  return scope === 'semantic' && hit.start == null ? label + ' · 无对应时间' : label;
}
const subtitleSource = d => ({
  library: '已有字幕', local: '本机转写', combined: '合流听写',
  audio: '独立音轨听写', captions: '页面字幕'
})[d.indexSource] || '时间字幕';

function adjacentChapters(d, hit) {
  if (batch || scope !== 'semantic' || hit.label !== '章节' || hit.start == null || d.chapters.length < 2) return '';
  const index = d.chapters.findIndex(cue => cue.start === hit.start && cue.end === hit.end);
  if (index < 0) return '';
  const rows = [[1, '下一章'], [2, '再下一章'], [-1, '上一章']].map(([offset, label]) => {
    const i = index + offset, cue = d.chapters[i];
    if (!cue) return '';
    const seek = seekButton(d, cue);
    return `<div class="neighbor">
      <button data-neighbor="${i}" title="查看章节详情">
        <span>${label}</span><span>${esc(cue.text)}</span>${seek ? '' : `<b>${at(cue.start)} ›</b>`}
      </button>${seek}
    </div>`;
  }).join('');
  return `<details class="adjacent" ${matchMedia('(max-width: 665px)').matches ? '' : 'open'}>
    <summary>相邻章节</summary>${rows}</details>`;
}

function card({d, hit}, index) {
  const m = d.meta;
  const pill = (s, c = '') => `<span class="pill ${c}">${esc(s)}</span>`;
  const title = d.title.split(/\s+#/)[0].trim() || d.title;
  const tile = d.demo ? $('#start svg').outerHTML
    : '<strong>' + esc([...(d.author || types[d.kind]).trim()].slice(0, 2).join('')) + '</strong>';
  const visual = hit.label === '画面文字';
  const note = hit.excerpt ? `<p>${pill(hitLabel(hit), visual ? 'visual' : '')} ${highlight(hit.excerpt)}</p>`
    : m.note ? `<p>${esc(m.note.slice(0, 100))}</p>` : '';
  const selected = chosen.has(d.id);
  const local = hit.start != null && d.local
    ? `<button class="play">▶ ${d.demo ? '' : '本机 '}${at(hit.start)}</button>` : '';
  const save = (scope === 'semantic' || visual) && hit.start != null && d.kind === 'video'
    ? '<button data-save-hit>夹个书签</button>' : '';
  const timing = local + seekButton(d, hit) + save;
  const neighbors = adjacentChapters(d, hit);
  return `<div ${batch ? 'role="checkbox" tabindex="0" aria-checked="' + selected + '"' : ''}
      class="item ${selected ? 'selected' : ''}${neighbors ? ' withChapters' : ''}" data-key="${esc(d.id)}" data-row="${index}">
    ${batch ? '<span aria-hidden="true" class="check">' + (selected ? '✓' : '') + '</span>' : ''}
    <div class="tile ${d.demo ? 'demoTile' : 'hue' + Number(d.id.slice(-3)) % 5}">${tile}
      ${d.local && data.features.thumb ? `<img alt="" loading="lazy" src="/thumb/${esc(d.id)}">` : ''}
      ${d.duration > 0 ? `<span class="duration">${at(d.duration)}</span>` : ''}
    </div>
    <div class="info" ${batch ? '' : 'role="button" tabindex="0"'}>
      <div class="title">${highlight(title.slice(0, 160))}</div>
      <div class="meta">
        ${d.demo ? pill('虚构演示', 'gold') : ''}
        ${d.syncMissing ? pill('本次未读到', 'gold') : ''}
        ${page === 'missing' && m.archive ? pill('已归档') : ''}
        ${d.author ? `<span>${esc(d.author)}</span>` : ''}
        <span>${types[d.kind]}</span>
        ${d.times.length ? pill(subtitleSource(d)) : ''}
        ${d.chapters.length && hit.label !== '章节' ? pill('章节（非逐字）') : ''}
        ${d.screen.length && !visual ? pill('画面文字', 'visual') : ''}
        ${!d.hasText ? '<span>仅清单</span>' : !d.chapters.length && !d.times.length && !d.screen.length ? pill('可查正文') : ''}
        ${m.folder ? pill(m.folder, 'gold') : ''}
        ${m.marks?.length ? pill(m.marks.length + ' 枚书签', 'gold') : ''}
        ${m.pin ? pill('稍后看') : ''}${m.seen ? pill('已看完') : ''}
        ${(m.tags || []).map(t => `<span>#${esc(t)}</span>`).join('')}
      </div>
      ${note}
    </div>
    ${batch ? '' : timing ? `<div class="timing">${timing}</div>` : '<span class="arrow">›</span>'}
    ${neighbors}
    </div>`;
}

$('#actions').onclick = async event => {
  const op = event.target.dataset.b;
  if (!op) return;
  if (op === 'visible') {
    hits.slice(0, size).forEach(x => chosen.add(x.d.id));
    return draw();
  }
  if (op === 'none') {
    chosen.clear();
    return draw();
  }
  const ids = [...chosen];
  if (!ids.length) return notify('请先选择作品');
  if (op === 'folder') {
    return pop('移到本机文件夹', `
      <label>已有文件夹<select id="batchfolder">${folders()}</select></label>
      <label>或新建文件夹<input id="batchcreate" maxlength="45" placeholder="文件夹名称"></label>`, async () => {
      const name = $('#batchcreate').value.trim();
      if (name) await act('new', {value: name});
      await act('folder', {ids, value: name || $('#batchfolder').value});
      clearBatch();
      notify(`已整理 ${ids.length} 条收藏`);
    });
  }
  if (op === 'asr') return askAsr(ids);
  await act(op, {ids, on: page !== 'archive' || op !== 'archive'});
  clearBatch();
  notify(`已更新 ${ids.length} 条本机记录`);
};

function jump(start, end, play = true) {
  const v = $('#movie');
  if (!v || start == null) return;
  stopAt = end;
  const go = () => {
    if (!v.isConnected) return;
    if (start >= v.duration) return notify('片段时间超过视频长度，请核对原片。');
    v.currentTime = start;
    if (!play) return;
    v.play().catch(() => {});
    v.scrollIntoView({block: 'nearest'});
  };
  if (v.readyState >= 1) go();
  else v.addEventListener('loadedmetadata', go, {once: true});
}

function markForm(m = null, cue = null, target = active) {
  const v = target === active ? $('#movie') : null;
  if (v && !m && !cue && clip.start == null && v.readyState < 1) return notify('正在读取视频，请稍候');
  const pos = v?.currentTime || 0;
  const useClip = target === active && clip.start != null &&
    (!v || ((clip.linked || clip.label === '画面文字') && v.readyState < 1) ||
      (pos >= clip.start - .5 && pos <= clip.end + .65));
  const range = m || cue || (useClip ? clip : null) || (!v && (target.times[0] || target.chapters[0] || target.screen[0]));
  const visual = range?.label === '画面文字' || target.screen.includes(range);
  let duration = v?.duration || target.duration || 0;
  if (!duration) {
    for (const entries of [target.times, target.chapters, target.screen, target.meta.marks || []]) {
      for (const entry of entries) duration = Math.max(duration, entry.end);
    }
  }
  const start = range?.start ?? Math.max(0, Math.min(pos, duration - .1));
  const end = Math.min(range?.end ?? start + 15, duration);
  const name = m?.name || cue?.text || (visual && (range.text || range.excerpt)) ||
    ((scope === 'semantic' || range?.linked) && range?.text) || q.value.trim() || range?.text || '';
  v?.pause();
  pop(m ? '编辑书签' : '夹个书签', `
    <label>下次会拿什么词查它？
      <input id="markname" maxlength="120" placeholder="给片段起个名字" value="${esc(name.slice(0, 120))}">
    </label>
    <div class="row">
      <label>从<input id="begin" value="${clock(start)}"></label>
      <label>到<input id="end" value="${clock(end)}"></label>
    </div>
    ${range?.context ? '<p class="hint">默认保存这一组连续字幕。可微调起止时间。</p>' : ''}
    ${visual ? '<p class="screenHint">画面文字的时间为估计值。可对照原片调整起止时间。</p>' : ''}
    <div class="hint">填写分秒或总秒数，可带小数。最晚到 ${clock(duration)}。书签仅保存在本机。</div>`, async () => {
    const a = seconds($('#begin').value), b = seconds($('#end').value);
    if (!Number.isFinite(a) || !Number.isFinite(b) || a < 0 || b <= a || b > duration + .1) {
      throw new Error('请检查片段的起止时间');
    }
    await act('mark', {ids: [target.id], start: a, end: b, name: $('#markname').value, mark: m?.id});
    if (target === active) refreshMarks(m?.id);
    notify('书签已保存');
  }, '保存书签', m ? '<button id="delmark" class="alert">删除书签</button>' : '');
  if (m) $('#delmark').onclick = () => pop('删除这枚书签？', '视频和其他笔记都会保留。', async () => {
    await act('unmark', {ids: [target.id], mark: m.id});
    refreshMarks(m.id);
  }, '删除');
}

function refreshMarks(changedId) {
  const list = $('#marks');
  if (!list) return;
  // 编辑或删除命中的书签后，只保留列表中的最新入口，避免提交旧时间。
  if (changedId) {
    const box = $('#panel .box');
    if (box?.dataset.match === changedId) box.remove();
    if (clip.mark === changedId || clip.id === changedId) {
      clip = active.meta.marks?.find(m => m.id === changedId) || {};
    }
  }
  list.innerHTML = (active.meta.marks || []).map(m => {
    const label = `${at(m.start)} – ${at(m.end)}　${esc(m.name)}`;
    const info = active.local ? `<button class="play" data-mark="${esc(m.id)}">▶　${label}</button>`
      : `<span class="markInfo">${label}</span>`;
    return `<div class="row">${info}${seekButton(active, m)}
      ${active.kind === 'video' ? `<button data-rename="${esc(m.id)}">编辑</button>` : ''}</div>`;
  }).join('') || `<span class="hint">${active.local ? '暂停在想记住的位置，再点「夹个书签」。' : '从字幕、章节或画面文字选一段，点「夹个书签」保存时间。'}</span>`;
  list.onclick = event => {
    const id = event.target.dataset.mark || event.target.dataset.rename;
    const m = active.meta.marks?.find(z => z.id === id);
    if (!m) return;
    if (event.target.dataset.rename) markForm(m);
    else {
      clip = m;
      jump(m.start, m.end);
    }
  };
}

function renderCues(list, cues, word = '', selection) {
  const visual = cues === active.screen;
  list.innerHTML = cues.map((t, i) => {
    if (word && !t.text.toLowerCase().includes(word)) return '';
    const selected = selection && i >= selection.first && i < selection.limit;
    const text = selected ? `<b>${clipTime(t.start)}</b><mark>${esc(t.text)}</mark>`
      : `<b>${at(t.start)}</b>${esc(t.text)}`;
    const body = active.local ? `<button class="cueText" data-index="${i}">▶ ${text}</button>`
      : `<span class="cueText">${text}</span>`;
    const mark = (!active.local || visual) && active.kind === 'video'
      ? `<button data-bookmark="${i}">夹个书签</button>` : '';
    return `<div class="cue">${body}${seekButton(active, t)}${mark}</div>`;
  }).join('') || (visual ? '没有匹配的画面文字。' : '没有匹配的字幕。');
  if (selection && !word) {
    const row = list.querySelector('mark')?.closest('.cue');
    if (row) list.scrollTop = row.offsetTop - list.firstElementChild.offsetTop;
  }
  list.onclick = event => {
    const mark = event.target.closest('[data-bookmark]');
    if (mark) return markForm(null, cues[mark.dataset.bookmark]);
    const b = event.target.closest('[data-index]');
    if (!b) return;
    clip = cues[b.dataset.index];
    jump(clip.start, clip.end);
  };
}

function mediaControls(d) {
  if (d.kind !== 'video') return '';
  const canSeek = !d.demo && (d.times.length || d.chapters.length || d.screen.length || d.meta.marks?.length);
  const tips = [];
  if (d.indexStatus) tips.push(esc(d.indexStatus));
  if (canSeek) tips.push(data.features.sync
    ? '点「回抖音」可在独立窗口定位。若定位失败，可打开抖音原作手动跳转。'
    : '自动定位需安装 Playwright 和 Chromium，也可点「抖音原作」手动定位。');
  if (d.local && !d.full) tips.push('可关联 SRT 或 VTT 字幕，或在本机生成时间字幕。');
  if (!d.local && !canSeek) tips.push('关联 SRT 或 VTT 字幕后，可以按时间回抖音定位。');
  if (!d.local) tips.push('关联本机 MP4 后还可离线播放。');
  if (d.demo) tips.push('演示视频和时间字幕已就绪。');
  return `<div class="group">
    <h3>视频与文字</h3>
    <p class="hint">${tips.join('<br>')}</p>
    <div class="row">
      ${!d.local ? '<button id="pair">关联本机 MP4</button><input type="file" id="movieInput" accept=".mp4" hidden>' : ''}
      ${!d.full ? '<button id="sub">关联字幕</button><input type="file" id="subInput" accept=".srt,.vtt" hidden>' : ''}
      ${d.local && !d.full ? '<button id="asr">生成时间字幕</button>' : ''}
    </div>
    </div>`;
}

// 与 semantic.windows 保持一致。不能把两句不相邻的字幕拼成任意区间。
function subtitleWindow(cues, start, end) {
  for (let i = 0; i < cues.length && cues[i].start <= start;) {
    const cue = cues[i];
    let j = i + 1, length = [...cue.text].length, latest = cue.end;
    while (j < cues.length && j - i < 16 && length < 62) {
      const next = cues[j], size = [...next.text].length;
      if (next.start - cues[j - 1].end > 4 || next.start - cue.start > 16 || size > 90) break;
      length += size;
      latest = Math.max(latest, next.end);
      j++;
    }
    if (cue.start === start && latest === end) return {first: i, limit: j};
    if (j === cues.length) break;
    i = cues[j].start - cues[j - 1].end > 4 ? j : i + Math.ceil((j - i) / 2);
  }
}

function linkedClip(d, code, start, end) {
  if (!code) return {linked: true};
  if (!(0 <= start && start < end && end <= 1e8)) return {linked: true, missing: true};
  const label = {s: '字幕', c: '章节', v: '画面文字'}[code];
  const cues = cuesFor(d, label);
  const index = cues.findIndex(t => t.start === start && t.end === end);
  const match = index >= 0 ? {first: index, limit: index + 1}
    : label === '字幕' && subtitleWindow(cues, start, end);
  if (!match) return {linked: true, missing: true};
  const rows = cues.slice(match.first, match.limit);
  const text = rows.map(row => row.text).join(' ');
  return {
    linked: true, ...match, label, context: rows.length > 1,
    start: rows[0].start, end: Math.max(...rows.map(row => row.end)), text, excerpt: text
  };
}

function openClipLink() {
  const linked = dlog.open && dlog.hasAttribute('data-linked');
  const editing = dlog.open && $('#tip').textContent === '未保存';
  if (!location.hash.startsWith('#clip/')) {
    if (linked && !editing && !form.open) dlog.close();
    return;
  }
  if (form.open) return showError(new Error('请先完成或关闭当前操作，再打开片段链接。'));
  if (editing) return notify('请先保存整理，再打开片段链接。');
  const parts = /^#clip\/(\d{8,22})(?:\/([scv])\/(\d+(?:\.\d+)?)\/(\d+(?:\.\d+)?))?$/.exec(location.hash);
  const d = parts && files[parts[1]];
  if (!d) {
    if (linked) dlog.close();
    return notify(parts ? '在本机收藏中找不到这条作品。' : '片段链接无效，请核对作品编号和起止时间。');
  }
  $('#toast').hidden = true;
  detail(d, linkedClip(d, parts[2], Number(parts[3]), Number(parts[4])));
}

function detail(d, h) {
  active = d;
  clip = h;
  stopAt = null;
  const m = d.meta;
  const canMark = d.kind === 'video' && (d.local || d.times.length || d.chapters.length || d.screen.length);
  const visual = h.label === '画面文字';
  const untimed = (scope === 'semantic' || h.linked) && h.start == null;
  const canMarkHere = canMark && (!untimed || d.local);
  const timeLabel = h.linked || visual ? clipTime : at;
  const labels = {pin: ['稍后看', '移出稍后看'], seen: ['标为已看完', '标为未看'], archive: ['归档', '移出归档']};
  const url = !d.demo && d.url && workUrl(d.url);
  const source = d.demo ? '虚构演示' : [d.live && '抖音同步', d.imported && '本地导入'].filter(Boolean).join('、') || '历史同步';
  const lead = [d.author, source, d.syncMissing && '本次未读到', d.category].filter(Boolean).join('　·　');
  $('#panel').innerHTML = `<div class="phead">
      <strong>收藏详情</strong><div class="grow"></div>
      ${url ? `<a class="btn" target="_blank" rel="noreferrer noopener" href="${esc(url)}">抖音原作 ↗</a>` : ''}
      <button class="x" id="close" aria-label="关闭">×</button>
    </div>
    <h2>${esc(d.title.slice(0, 170))}</h2><span class="hint">${esc(lead)}</span>
    ${h.missing ? '<p class="msg" role="status">链接中的时间与本机字幕、章节或画面文字不符，请重新查找。</p>' : ''}
    <p class="msg" id="indexRefresh" role="status" hidden>这条作品的索引已更新，重新打开详情即可查看。</p>
    ${d.local ? `<video id="movie" controls preload="metadata" playsinline src="/video/${esc(d.id)}"></video>` : ''}
    ${h.excerpt ? `<div class="box" data-match="${esc(h.mark)}">
      ${h.start != null ? `<div class="row matchTime"><b>${timeLabel(h.start)} – ${timeLabel(h.end)}　${esc(hitLabel(h))}</b>${seekButton(d, h)}</div>` : ''}
      ${untimed ? `<b>${esc(hitLabel(h))}</b><br>` : ''}
      ${h.context ? '<div class="hint">这里合并了几句相邻的字幕，夹书签时可以调整起止时间。</div>' : ''}
      ${visual ? `<div class="screenHint">${screenHint}</div>` : ''}
      ${highlight(h.excerpt)}</div>` : ''}
    <div class="row options">
      ${canMarkHere ? '<button class="prime" id="mark">＋ 夹个书签</button>' : ''}
      ${Object.keys(labels).map(k => `<button id="${k}">${labels[k][+!!m[k]]}</button>`).join('')}
    </div>
    ${canMark || m.marks?.length ? '<h3>片段书签</h3><div class="marks" id="marks"></div>' : ''}
    ${mediaControls(d)}
    ${d.chapters.length ? `<details id="chapterDetail" ${!d.times.length && !visual ? 'open' : ''}>
      <summary>章节（非逐字） · ${d.chapters.length} 段</summary>
      <div class="transcript" id="chapters"></div></details>` : ''}
    ${d.times.length ? `<details id="timeDetail"><summary>时间字幕 · ${d.times.length} 段${d.indexSource ? ' · ' + esc(subtitleSource(d)) : ''}</summary>
      <p><input type="search" placeholder="在这条视频里查原话" id="inside" aria-label="查原话"></p>
      <div class="transcript" id="segments"></div></details>` : ''}
    ${d.screen.length ? `<details id="screenDetail">
      <summary>画面文字 · ${d.screen.length} 段</summary>
      ${visual && h.excerpt ? '' : `<p class="screenHint">${screenHint}</p>`}
      <p><input type="search" placeholder="在这条视频里查画面上的字" id="insideScreen" aria-label="查画面文字"></p>
      <div class="transcript" id="screenSegments"></div></details>` : ''}
    ${d.transcript ? `<details><summary>已保存的文字</summary><p class="transcript">${esc(d.transcript)}</p></details>` : ''}
    ${d.title.length > 170 ? `<details><summary>展开完整标题</summary><p>${esc(d.title)}</p></details>` : ''}
    <div class="group">
      <h3>本机整理</h3>
      <div class="row">
        <label>文件夹<select id="assign">${folders(m.folder)}</select></label>
        <button id="addFold">＋ 新建</button>
      </div>
      <label>标签<input id="tags" maxlength="500" placeholder="用逗号隔开" value="${esc((m.tags || []).join('，'))}"></label>
      <label>备注<textarea id="note" maxlength="2000" rows="3" placeholder="为什么存下这条？">${esc(m.note)}</textarea></label>
      <div class="row">
        <button id="save" class="prime">保存整理</button><span class="tip" role="status" id="tip"></span>
      </div>
    </div>`;
  if (!playerBusy && $('#player').dataset.id !== d.id) $('#player').hidden = true;
  dlog.append($('#player'));
  dlog.toggleAttribute('data-linked', !!h.linked);
  if (!dlog.open) dlog.showModal();
  dlog.scrollTop = 0;
  $('#close').onclick = () => dlog.close();
  for (const k of Object.keys(labels)) {
    const button = $('#' + k);
    button.onclick = async () => {
      const on = !d.meta[k];
      await act(k, {ids: [d.id], on});
      button.textContent = labels[k][+on];
      notify('本机状态已更新');
    };
  }
  $('#addFold').onclick = () => folderAction('', value => {
    $('#assign').innerHTML = folders(value);
    $('#tip').textContent = '选择后请保存整理';
  });
  $('#save').onclick = async () => {
    await act('edit', {ids: [d.id], value: $('#assign').value, note: $('#note').value, tags: $('#tags').value});
    $('#tip').textContent = '已保存在本机';
  };
  for (const node of ['#assign', '#tags', '#note']) $(node).oninput = () => $('#tip').textContent = '未保存';
  refreshMarks();
  if (canMarkHere) $('#mark').onclick = () => markForm();
  if (d.local) {
    const v = $('#movie');
    v.ontimeupdate = () => {
      if (stopAt != null && v.currentTime >= stopAt) {
        v.pause();
        stopAt = null;
      }
    };
    v.onerror = () => notify('当前浏览器无法播放此视频，请检查 MP4 编码。');
    if (h.start != null) jump(h.start, h.end, !h.linked);
  }
  function searchableCues(section, list, input, cues, selection, expand = false) {
    const tlist = () => renderCues(list, cues, input.value.toLowerCase().trim(), selection);
    input.oninput = tlist;
    section.ontoggle = () => {
      if (section.isConnected && section.open) tlist();
    };
    if (selection || expand) section.open = true;
  }
  if ($('#inside')) {
    const selection = h.linked && h.label === '字幕' ? h : null;
    searchableCues($('#timeDetail'), $('#segments'), $('#inside'), d.times, selection);
  }
  if ($('#insideScreen')) {
    const i = visual ? d.screen.findIndex(t => t.start === h.start && t.end === h.end) : -1;
    const selection = i < 0 ? null : {first: i, limit: i + 1};
    searchableCues($('#screenDetail'), $('#screenSegments'), $('#insideScreen'), d.screen, selection,
      !d.times.length && !d.chapters.length);
  }
  if ($('#chapters')) {
    const selection = h.linked && h.label === '章节' ? h : null;
    if (selection) $('#chapterDetail').open = true;
    renderCues($('#chapters'), d.chapters, '', selection);
  }
  if ($('#asr')) $('#asr').onclick = () => askAsr([d.id]);
  function pair(btn, field, type) {
    if (!$(btn)) return;
    $(btn).onclick = () => {
      $(field).value = '';
      $(field).click();
    };
    $(field).onchange = () => {
      const file = $(field).files[0];
      if (!file) return;
      const content = type === 'movie' ? '视频副本' : '时间与字幕文字';
      pop('关联到这条收藏？', `将「${esc(file.name)}」的${content}保存在本机。请核对是否为同一作品。`, async () => {
        const draft = [$('#assign').value, $('#tags').value, $('#note').value, $('#tip').textContent];
        await api('/api/attach/' + type + '/' + d.id, file);
        await load();
        if (dlog.open && active === d) {
          detail(files[d.id], h);
          [$('#assign').value, $('#tags').value, $('#note').value, $('#tip').textContent] = draft;
        }
        notify('已关联');
      }, '确认关联');
    };
  }
  pair('#sub', '#subInput', 'sub');
  pair('#pair', '#movieInput', 'movie');
}

dlog.onclose = () => {
  if (dlog.open) return;
  if (dlog.hasAttribute('data-linked') && location.hash.startsWith('#clip/')) {
    history.replaceState(history.state, '', location.href.split('#')[0]);
  }
  $('#movie')?.pause();
  if (dlog.contains($('#toast'))) document.body.append($('#toast'));
  document.body.append($('#player'));
  $('#panel').replaceChildren();
  active = null;
};

const modelSetup = `<p>${setupGuide}</p>
  <details><summary>手动配置本机听写</summary>
    <p>在启动拾秒的 Python 环境中安装转写依赖。</p>
    <pre>python -m pip install faster-whisper zhconv</pre>
    <p>准备本地 faster-whisper 模型，将环境变量 <code>SHIMIAO_MODEL</code> 设为模型目录的完整路径，然后重启拾秒。</p>
  </details>`;

function askAsr(ids) {
  ids = ids.filter(i => files[i].local && !files[i].full);
  if (!ids.length) return notify('请选择已关联本机视频且没有时间字幕的作品。');
  if (!data.features.asr) {
    return pop('启用本机转写', modelSetup + `
      <p class="hint">也可直接关联 UTF-8 编码的 SRT 或 VTT 字幕，无需模型。</p>`, null, '知道了');
  }
  pop('在本机生成时间字幕？',
    `将依次处理 ${ids.length} 条视频，可能需要几分钟。视频保留在本机。自动转写可能听错，请对照原片核实。`,
    () => launch('asr', ids), '开始转写');
}

function scheduleTime(raw) {
  const date = new Date(raw);
  if (!raw || !Number.isFinite(date.getTime())) return '';
  return date.toLocaleString('zh-CN', {
    month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false
  });
}

function updateAutoActions() {
  if (!form.open || !$('#autoPlan')) return;
  const job = currentJob;
  $('#localIndex').disabled = !!job.busy;
  $('#retryPlan').hidden = $('#retryAuto').hidden;
  $('#apply').disabled = !!job.busy;
  $('#planJob').hidden = !job.label || (!job.busy && !job.error);
  $('#planJob').textContent = job.busy ? job.label + ' · 任务结束后可保存设置。' : job.label || '';
  const last = scheduleTime(data.auto?.lastAt);
  const next = data.auto?.enabled && scheduleTime(data.auto?.nextAt);
  $('#planTimes').textContent = [last && '上次运行 ' + last,
    data.auto?.paused ? '计划已暂停' : next && '下次计划 ' + next].filter(Boolean).join('　·　');
}

const mediaHint = '联网听写一次只下载一条，处理后删除临时媒体，保留文字和时间。独立音轨每条上限 96 MiB。支持识字的 Mac 还会在本机短视频听写无结果时尝试读取画面文字。';
const combinedHint = '仅在你有权处理且平台明确允许保存时勾选。可能临时下载整条视频，每条上限 256 MiB。';

function mediaBudget(id, label, value = 1000) {
  return `<label class="budgetLine">${label}
      <input id="${id}" type="number" min="100" max="10000" step="1" inputmode="numeric" value="${esc(value)}"> MB
    </label>
    <p class="hint">填 100 至 10000 的整数。按本批音轨和视频标注的大小计，不含网页等流量。临时文件逐条清理。</p>`;
}

function readBudget(id) {
  const budget = $(id).valueAsNumber;
  if (!Number.isInteger(budget) || budget < 100 || budget > 10000) {
    throw new Error('媒体流量上限请填 100 至 10000 的整数。');
  }
  return budget;
}

function offerSetup() {
  const {onboard, sync, asr} = data.features;
  if (!onboard || !sync || !asr || setupIssues().length || docs.length || data.auto?.enabled || currentJob.busy ||
      location.hash || form.open || dlog.open) return;
  // 只提示一次。刷新页面、轮询或取消都不能替用户开启计划。
  try {
    if (sessionStorage.getItem('shimiao-setup-shown')) return;
    sessionStorage.setItem('shimiao-setup-shown', '1');
  } catch {
    // 浏览器可能禁用会话存储，当前页面仍只在首次加载时提示。
  }
  autoSettings(true, true);
}

function autoSettings(start = false, onboard = false) {
  const plan = data.auto || {};
  const {sync, asr, localSources} = data.features;
  const canConfigure = sync || plan.enabled;
  const enable = sync && (plan.enabled || start === true);
  const ready = data.coverage?.localReady || 0;
  const localNote = ready ? `同步视频中有 ${ready} 条本机资料待处理。` : '';
  const planInfo = `<section id="autoPlan">
    <div ${sync ? '' : 'hidden'}>
      <p class="setupHint">请确认已获得平台和内容授权。开启后在独立窗口登录本人抖音账号，登录有效时无需重复操作。</p>
      <label class="mainSwitch">
        <input id="autoEnabled" type="checkbox" ${enable ? 'checked' : ''} ${sync ? '' : 'disabled'}>
        每 12 小时同步一次抖音收藏
      </label>
      <p class="hint">立即读取清单、章节和已有字幕，之后在拾秒运行时更新。登录失效或遇到验证时请重新操作。</p>
      <p class="planTimes" id="planTimes"></p>
    </div>
    ${sync ? '' : `<details><summary>定时同步需要浏览器组件</summary>${browserSetup}</details>`}

    ${plan.enabled && (!sync || (plan.speech && !asr))
      ? `<p class="setupHint">原计划需要${sync ? '听写' : '同步'}组件。要保留原设置，请关闭此窗口，补装后再试。</p>` : ''}
    <div class="audioOption" ${sync ? '' : 'hidden'}>
      <label><input id="autoSpeech" type="checkbox" ${(onboard || plan.speech) && asr && sync ? 'checked' : ''} ${asr && sync ? '' : 'disabled'}>
        在本机听写缺少字幕的作品</label>
      ${asr ? '' : `<details><summary>可先同步清单，如何补装听写？</summary>${modelSetup}</details>`}
      <p class="hint" ${asr ? '' : 'hidden'}>优先用本机资料。允许保存的音轨逐条临时下载，处理后删除。听写可能有误。</p>
      <div id="onlineMedia" hidden>
        <label><input id="autoRecover" type="checkbox" ${onboard || plan.recover ? 'checked' : ''}>
          补查本次没读到的旧收藏</label>
        <p class="hint">仅对曾有独立音轨的作品打开原页复核，受限则跳过。网页加载另计流量。</p>
        <details id="mediaOptions" ${start ? '' : 'open'}>
          <summary id="mediaSummary"></summary>
          ${mediaBudget('budgetMB', '每轮媒体流量上限', plan.budgetMB ?? 1000)}
          <label><input id="autoCombined" type="checkbox" ${!onboard && plan.combined ? 'checked' : ''}>
            额外听写合流视频（音画合一）</label>
          <p class="hint">${combinedHint}</p>
          <p class="hint">${mediaHint}</p>
        </details>
      </div>
    </div>

    <section class="localIndex" ${start ? 'hidden' : ''}>
      <p class="hint">${localNote}只读已配置的资料目录和关联 MP4，无需浏览器。${asr
        ? '这次会单独转写本机音视频。短视频听写无结果时，支持识字的 Mac 会尝试在本机识别画面文字。'
        : '未配置语音模型，本次只读取已有字幕和文字。'}</p>
      <button id="localIndex">立即索引本机资料</button>
      <details><summary>${localSources ? '已配置本机资料目录，查看文件命名' : '如何设置本机资料目录'}</summary>
        <p>将环境变量 <code>SHIMIAO_LIBRARY</code> 设为你有权处理的资料目录，然后重启拾秒。请使用真实的绝对路径，含符号链接的路径会被跳过。网页不接收文件夹路径。</p>
        <p>按作品 ID 命名，例如 <code>作品ID.srt</code>、<code>作品ID.vtt</code>、<code>作品ID.txt</code>、<code>作品ID.mp4</code>、<code>作品ID.m4a</code>，也可以用 <code>作品ID_标题/video.mp4</code>。</p>
      </details>
    </section>
    <p class="hint" id="unsavedPlan" hidden>上方改动尚未保存，本次操作使用原有设置。</p>
    <p class="hint" id="planJob" role="status" hidden></p>
  </section>`;

  pop(start ? '设置自动同步' : '自动索引', planInfo, async () => {
    if (!canConfigure) return;
    const enabled = $('#autoEnabled').checked;
    if (onboard && !enabled) return;
    const speech = $('#autoSpeech').checked;
    const combined = speech && sync && $('#autoCombined').checked;
    const recover = speech && sync && $('#autoRecover').checked;
    if (!$('#budgetMB').checkValidity() || !$('#budgetMB').value) $('#mediaOptions').open = true;
    const budgetMB = readBudget('#budgetMB');
    if (enabled && !sync) throw new Error('请先安装浏览器组件，或取消勾选定时同步。');
    await act('configure', {enabled, speech, combined, recover, budgetMB});
    await load();
    notify(enabled ? '已保存自动索引计划' : '已保存设置，定时同步已关闭');
  }, '保存设置', '<button id="retryPlan" hidden>重试自动索引</button>' +
    (onboard ? '<button id="skipAuto">暂不开启</button>' : ''));
  if (onboard) $('#skipAuto').onclick = () => form.close();

  let changed = !!enable !== !!plan.enabled;
  function updateBudget() {
    const budget = $('#budgetMB');
    const amount = budget.checkValidity() && budget.value ? `每轮媒体上限 ${budget.valueAsNumber} MB` : '请设置媒体上限';
    const combined = $('#autoCombined').checked ? '可能下载整段视频' : '不下载整段视频';
    $('#mediaSummary').textContent = `${amount} · ${combined}`;
  }
  function adjust() {
    const enabled = $('#autoEnabled').checked;
    const speech = $('#autoSpeech').checked;
    $('#onlineMedia').hidden = !speech || !sync;
    $('#autoRecover').disabled = $('#autoCombined').disabled = !speech || !sync;
    if ($('#autoCombined').disabled) {
      $('#autoRecover').checked = false;
      $('#autoCombined').checked = false;
      $('#budgetMB').value = plan.budgetMB ?? 1000;
    }
    if (onboard) {
      $('#autoPlan .audioOption').hidden = !enabled;
      $('#skipAuto').hidden = !enabled;
    }
    updateBudget();
    const startLabel = plan.enabled && plan.speech && !asr ? '关闭听写并同步'
      : plan.enabled ? '保存并立即同步' : '开启并登录抖音';
    $('#apply').textContent = !canConfigure ? '知道了' : enabled ? startLabel
      : onboard ? '暂不开启' : plan.enabled ? '关闭定时同步' : '保存设置';
  }
  $('#autoPlan').oninput = () => { changed = true; };
  $('#autoEnabled').onchange = $('#autoSpeech').onchange = adjust;
  $('#autoCombined').onchange = $('#budgetMB').oninput = updateBudget;
  adjust();
  updateAutoActions();
  for (const [id, action] of [['localIndex', 'local_index'], ['retryPlan', 'retry_auto']]) {
    const button = $('#' + id);
    button.onclick = async () => {
      button.disabled = true;
      $('#formError').hidden = true;
      try {
        await launch(action);
        if (button.isConnected && form.open) {
          if (changed) $('#unsavedPlan').hidden = false;
          else form.close();
        }
      } catch (error) {
        showError(error);
      } finally {
        button.disabled = !!currentJob.busy;
      }
    };
  }
}

function sync() {
  const scope = `<p>只读同步保存清单及其中的章节和字幕，不会下载整库原片。章节只概括主题，部分作品没有字幕。</p>`;
  const audio = `<div class="audioOption">
    <label><input type="checkbox" id="syncAudio" ${!data.features.sync || !data.features.asr ? 'disabled' : ''}>
      本次同步后听写可用音轨</label>
    <p class="hint">优先用本机资料。仅限有权使用且允许保存的来源。模型听写可能有误。</p>
    <p class="hint">${mediaHint}</p>
    <div id="syncMedia" hidden>
      <label class="budgetLine">本次联网媒体上限
        <select id="syncTrackLimit" aria-describedby="syncLimitHint">
          <option value="1" selected>先试 1 条</option>
          <option value="5">最多 5 条</option>
          <option value="10">最多 10 条</option>
          <option value="0">只按流量预算</option>
        </select>
      </label>
      <p class="hint" id="syncLimitHint">只限制联网获取的音轨和视频条数。已有本机资料不受影响。</p>
      <label><input type="checkbox" id="syncCombined" disabled>额外听写合流 MP4（音画合一）</label>
      <p class="hint">${combinedHint}</p>
      ${mediaBudget('syncBudgetMB', '本次媒体流量上限')}
      <p class="hint">仅本次生效，达到条数或流量上限后不会自动续跑。下次默认关闭听写和合流，自动索引计划保持原样。</p>
    </div>
    ${data.features.asr ? '' : `<details><summary>本机转写尚未配置，查看安装步骤</summary>${modelSetup}</details>`}
  </div>`;
  if (!data.features.sync) {
    return pop('启用只读同步', scope + browserSetup + audio + `
      <p class="hint">粘贴链接和导入清单可离线使用，无需安装这些组件。</p>`, null, '知道了');
  }
  pop('只读同步抖音收藏', scope + `
    <p>请在独立窗口登录抖音并进入收藏页。登录状态仅存本机，抖音收藏保持原样。</p>
    ${audio}
    <p class="hint">如果有作品本次未读到，拾秒会保留旧记录。读完清单后即可回抖音定位。</p>
    <details><summary>如果浏览器无法启动</summary>
      ${browserSetup}
    </details>`, () => {
      if (!$('#syncAudio').checked) return launch('sync');
      const limit = $('#syncTrackLimit').value;
      if (!['1', '5', '10', '0'].includes(limit)) throw new Error('请选择本次联网媒体上限。');
      return launch('sync_audio', [], {
        trackLimit: Number(limit), combined: $('#syncCombined').checked, budgetMB: readBudget('#syncBudgetMB')
      });
    }, '开始同步', !data.auto?.enabled ? '<button id="syncToAuto">设置自动同步</button>' : '');
  if ($('#syncToAuto')) $('#syncToAuto').onclick = () => autoSettings(true);
  $('#syncAudio').onchange = () => {
    const enabled = $('#syncAudio').checked;
    $('#syncMedia').hidden = !enabled;
    $('#syncCombined').disabled = !enabled;
    if (!enabled) {
      $('#syncTrackLimit').value = '1';
      $('#syncCombined').checked = false;
      $('#syncBudgetMB').value = 1000;
    }
  };
}

function help() {
  pop('拾秒怎么用', `
    <b>添加收藏</b>
    <p>粘贴完整的抖音作品链接，或导入 UTF-8 编码的 CSV、JSON 清单。两种方式都能离线使用。链接只保存你提供的信息，标题和作者可以手动填。</p>
    <b>查视频内容</b>
    <p>可查正文、字幕、章节和画面文字。同步时会索引清单提供的章节和字幕。部分作品只有清单信息。</p>
    <b>画面文字</b>
    <p>在支持画面识别的 Mac 上，点「自动索引」里的「立即索引本机资料」。本机模型听写短视频时，若未识别到有效中文语音，会尝试从画面识字。选「画面文字」可以单独查这些字。</p>
    <p>${screenHint}</p>
    <b>按意思查</b>
    <p>只记得大意时，选「按意思查」，用一句话描述主题。还记得作者可以填昵称，缩小查找范围。拾秒在本机按相关程度排列候选。字幕可定位到原句，章节定位到章首，画面文字定位到相应画面附近。标题和正文没有对应时间。想核对原话，可在详情里查时间字幕。</p>
    <b>自动索引</b>
    <p>开启后，拾秒会立即同步并索引，以后每 12 小时执行一次。只在拾秒运行时执行，到期后重新启动会补跑。登录过期时请在独立窗口重新验证。取消勾选并保存可关闭定时同步。只想读取本机资料，可直接点「立即索引本机资料」。</p>
    <p>启用听写后，还能勾选「补查」。只对曾允许处理且本次清单没有返回的独立音轨逐条复核。打开原作品页会产生额外流量，作品受限或撤回时跳过。</p>
    <b>核对同步清单</b>
    <p>「本次未读到」列出本轮缺少的旧记录，含已归档作品。默认全部保留，无需操作。核对账号和收藏范围后，可采用本次清单，让「抖音同步」只显示本轮读到的作品。页面显示「撤销采用」时可以恢复。操作只改变本机视图，全部历史记录、字幕和书签都会保留。</p>
    <b>回抖音看原作</b>
    <p>命中时间字幕、章节、画面文字或书签时，点「回抖音」可在独立浏览器中尝试定位，无需本机 MP4。自动定位需要 Playwright 和 Chromium。遇到登录验证或定位失败，可打开抖音原作，手动拖到标出的时间。</p>
    <b>离线播放</b>
    <p>关联本机 MP4 后，点击带时间的搜索结果可直接在拾秒播放。字幕可导入 SRT、VTT，也可用本机模型生成。</p>
    <b>整理与回看</b>
    <p>点章节、字幕或画面文字旁的「夹个书签」保存片段，无需本机视频。也可暂停本机视频夹书签。下次搜书签名就能回看。文件夹、标签和备注请点「保存整理」。</p>
    <b>数据范围</b>
    <p>整理和书签只保存在本机。手动同步、定时同步和回抖音定位需联网，不会修改平台收藏。仅处理你有权处理且平台授权的来源。备份不含登录信息、音视频文件和演示素材。</p>`,
    null, '知道了', '<button id="helpDemo">一键试用</button>');
  $('#helpDemo').onclick = async () => {
    await tryDemo();
    form.close();
  };
}

function closeMenu() {
  document.body.classList.remove('menu');
  $('#hamb').setAttribute('aria-expanded', 'false');
}

$('#views').onclick = event => {
  const btn = event.target.closest('[data-view]');
  if (btn) navigate(btn.dataset.view);
};
$('#folders').onclick = event => {
  const btn = event.target.closest('button');
  if (!btn) return;
  if (btn.hasAttribute('data-edit')) folderAction(state.folders[btn.dataset.edit]);
  else navigate('folder', state.folders[btn.dataset.folder]);
};
$('#new').onclick = () => folderAction();
$('#add').onclick = $('#paste').onclick = pasteLinks;
$('#import').onclick = importFile;
$('#auto').onclick = $('#startOptions').onclick = () => autoSettings();
$('#startAuto').onclick = () => autoSettings(true);
$('#sync').onclick = $('#startOnce').onclick = sync;
$('#showMissing').onclick = () => navigate(page === 'missing' ? 'live' : 'missing');
$('#acceptSync').onclick = () => changeSync('accept_sync');
$('#restoreSync').onclick = () => changeSync('restore_sync');
$('#demo').onclick = tryDemo;
$('#export').onclick = exportBackup;
$('#help').onclick = help;
for (const id of ['help', 'export']) $('#' + id).insertAdjacentHTML('afterbegin', icon(id));
$('#hideSide').onclick = $('#shade').onclick = closeMenu;
$('#hamb').onclick = () => {
  document.body.classList.add('menu');
  $('#hamb').setAttribute('aria-expanded', 'true');
  $('#hideSide').focus();
};
$('#more').onclick = () => {
  size += pageSize;
  draw();
};
$('#fields').innerHTML = Object.entries(fields).map(([key, name]) =>
  `<button data-field="${key}">${name}</button>`
).join('');
function chooseField(key) {
  scope = key;
  if (scope !== 'semantic') authorFilter.value = '';
  size = pageSize;
  draw();
  q.focus();
}
$('#fields').onclick = event => {
  if (event.target.dataset.field) chooseField(event.target.dataset.field);
};
$('#batch').onclick = () => {
  batch = !batch;
  chosen.clear();
  draw();
};
filter.onchange = () => {
  size = pageSize;
  draw();
};

let debounce;
function queryChanged() {
  size = pageSize;
  clearTimeout(debounce);
  if (scope === 'semantic') draw();
  else debounce = setTimeout(draw, 125);
}
for (const input of [q, authorFilter]) {
  input.oninput = queryChanged;
  input.addEventListener('compositionstart', () => { composing = true; });
  input.addEventListener('compositionend', () => {
    composing = false;
    queryChanged();
  });
}
document.onkeydown = event => {
  if (dlog.open || form.open) return;
  if (event.key === 'Escape') closeMenu();
  if (event.key === '/' && ![q, authorFilter].includes(document.activeElement) && !$('#library').hidden) {
    event.preventDefault();
    q.focus();
  }
};
document.addEventListener('error', event => {
  if (event.target.tagName === 'IMG') event.target.hidden = true;
}, true);
$('#results').onkeydown = event => {
  if (['Enter', ' '].includes(event.key) && event.target.matches('.item, .info')) {
    event.preventDefault();
    event.target.click();
  }
};
$('#results').onclick = event => {
  if (event.target.closest('[data-seek]')) return;
  if (event.target.id === 'toText') return chooseField('text');
  if (event.target.id === 'toKeywords') return chooseField('all');
  if (event.target.id === 'retrySearch') {
    stopSemantic();
    return draw();
  }
  if (event.target.id === 'reset') return navigate(page, folder);
  const el = event.target.closest('.item');
  if (!el) return;
  const key = el.dataset.key;
  if (batch) {
    if (chosen.has(key)) chosen.delete(key);
    else chosen.add(key);
    draw();
    if (event.detail === 0) $('[data-key="' + key + '"]')?.focus();
    return;
  }
  const row = hits[el.dataset.row];
  if (event.target.closest('[data-save-hit]')) return markForm(null, row.hit, row.d);
  if (event.target.closest('.adjacent')) {
    const button = event.target.closest('[data-neighbor]');
    if (!button) return;
    const cue = row.d.chapters[button.dataset.neighbor];
    return detail(row.d, {...cue, label: '章节', excerpt: cue.text});
  }
  detail(row.d, row.hit);
};

load().then(() => {
  window.addEventListener('hashchange', openClipLink);
  openClipLink();
  offerSetup();
}).catch(error => {
  $('#loading').textContent = errorMessage(error);
  for (const id of ['add', 'auto', 'sync', 'new', 'export', 'help']) $('#' + id).disabled = true;
});
