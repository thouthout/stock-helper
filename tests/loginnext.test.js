// 登录后跳回哪里：只允许同目录的 xxx.html，其余一律回首页
const test = require('node:test');
const assert = require('node:assert/strict');
const { safeNext } = require('../static/loginnext.js');

test('正常的页面和带查询参数的页面都能跳回去', () => {
  assert.equal(safeNext('index.html'), 'index.html');
  assert.equal(safeNext('stocks.html'), 'stocks.html');
  assert.equal(safeNext('journal.html?code=300364'), 'journal.html?code=300364');
  assert.equal(safeNext('journal.html?code=A-B.1&x=%E4%B8%AD'), 'journal.html?code=A-B.1&x=%E4%B8%AD');
});

test('构造出来想把人带去别处的地址一律改回首页', () => {
  for (const bad of ['https://evil.com', '//evil.com', 'http://evil.com/index.html', '/index.html', '../index.html', 'a/b.html',
    'javascript:alert(1)', 'data:text/html,x', 'index.html#x', 'index.html?x=<script>', 'index.html?x="', 'INDEX.html',
    'index.htm', 'evil.com/index.html', '\\\\evil.com', ' index.html', 'index.html ', 'index.html\n', '']) {
    assert.equal(safeNext(bad), './', JSON.stringify(bad));
  }
  for (const notString of [null, undefined, 123, {}, []]) assert.equal(safeNext(notString), './');
});
