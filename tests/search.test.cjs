const assert = require('node:assert/strict');
const test = require('node:test');
require('../search.js');

const item = {
  title: '给片子做最后一次检查',
  author: '拾秒',
  times: [{ start: 8, end: 16, text: '要批量改字幕，先核对两处匹配，再点“全部替换”。' }],
  meta: { marks: [{ id: 'bookmark1', name: '交片之前', start: 10, end: 15 }] },
};

test('标题和视频内容分开搜索，时间取自字幕', () => {
  assert.equal(findClip(item, '批量改字幕', 'title'), null);
  const hit = findClip(item, '全部替换', 'text');
  assert.deepEqual([hit.start, hit.end], [8, 16]);
  assert.equal(findClip(item, '拾秒', 'author').label, '作者');
});

test('已有书签优先，纯文字不能捏造时间', () => {
  const hit = findClip(item, '交片之前');
  assert.deepEqual([hit.mark, hit.start, hit.end], ['bookmark1', 10, 15]);
  const doc = {transcript:'字幕里有个错字，点击全部替换。'};
  assert.equal(findClip(doc, '批量改字幕', 'text').start, null);
  assert.equal(findClip(doc, '如何去掉图层里的白边'), null);
});

test('全角、标点与大小写', () => {
  assert.equal(findClip({title: '新手 ＡＢＣ-3'}, 'abc3', 'all').label, '标题');
  assert.equal(findClip(item, '  ', 'all').score, 0);
});

test('章节只在全部和视频内容中命中，保留索引中的秒数', () => {
  const doc = {title: '夏日旅行', chapters: [{text: '稻田里的风', start: 61.28, end: 103.4}]};
  assert.equal(findClip(doc, '稻田', 'title'), null);
  assert.equal(findClip(doc, '稻田', 'note'), null);
  for (const field of ['text', 'all']) {
    const hit = findClip(doc, '稻田', field);
    assert.deepEqual([hit.label, hit.start, hit.end], ['章节', 61.28, 103.4]);
  }
});

test('同一查询按书签、时间字幕、章节、普通文稿依次优先', () => {
  const query = '批量改字幕';
  const doc = {transcript: query, chapters: [{text: '字幕里的全部替换', start: 0, end: 12}]};
  const chapter = findClip(doc, query, 'text');
  assert.deepEqual([chapter.label, chapter.start], ['章节', 0]);
  doc.chapters[0].text = query;
  doc.times = [{text: '字幕要怎么全部替换呢', start: 7.01, end: 9.78}];
  assert.equal(findClip(doc, query, 'text').label, '字幕');
  doc.meta = {marks: [{id: 'edit', name: query, start: 7, end: 12}]};
  assert.equal(findClip(doc, query).label, '书签');
  assert.equal(findClip({transcript: query}, query).start, null);
});

test('只有画面文字也能定位，保留抽帧时间和独立来源', () => {
  const cue = {text: '导出为 ＭＰ４', start: 0, end: 2.75};
  const doc = {screen: [cue, {text: '正在导出', start: 6, end: 8}]};
  for (const scope of ['all', 'text', 'screen']) {
    const hit = findClip(doc, 'mp4', scope);
    assert.deepEqual([hit.label, hit.excerpt, hit.start, hit.end], ['画面文字', cue.text, 0, 2.75]);
    assert.equal(findClip(doc, 'mp4 正在导出', scope), null);
  }
  for (const scope of ['title', 'note', 'author']) assert.equal(findClip(doc, '导出', scope), null);
  assert.equal(findClip({title: '导出'}, '导出', 'screen'), null);
});

test('画面文字排在章节和字幕之后、正文之前，可单独查画面', () => {
  const query = '新建画布';
  const doc = {transcript: query, screen: [{text: '点击新建画布', start: 2.2, end: 4.4}]};
  assert.equal(findClip(doc, query).label, '画面文字');
  doc.chapters = [{text: '新建画布并设置尺寸', start: 0, end: 30}];
  assert.equal(findClip(doc, query).label, '章节');
  doc.times = [{text: '先新建画布', start: 4.8, end: 6.2}];
  assert.equal(findClip(doc, query, 'text').label, '字幕');
  doc.meta = {marks: [{id: 'canvas', name: query, start: 6, end: 9}]};
  assert.equal(findClip(doc, query).label, '书签');
  assert.equal(findClip(doc, query, 'screen').start, 2.2);
});
