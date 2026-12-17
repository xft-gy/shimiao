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
