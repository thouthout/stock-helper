// 行情自动刷新节奏的单元测试：node --test tests/
const test = require('node:test');
const assert = require('node:assert/strict');
const { nextDelay, label, cnClock, TRADING_MS, LUNCH_MS, WAIT_OPEN_MS, BACKOFF } = require('../static/refresh.js');

const at = (hh, mm, day = 4) => ({ day, min: hh * 60 + mm });          // 默认周四
const live = { is_today: true, closed: false };
const st = (o = {}) => Object.assign({ auto: true, hidden: false, authLost: false, status: 'ok', errCount: 0, quote: live, cn: at(10, 30) }, o);

test('交易时段是 5 秒一次（用户定的，比数据 3 秒的更新节奏稳妥）', () => {
  assert.equal(TRADING_MS, 5000);
  for (const [h, m] of [[9, 15], [9, 30], [10, 59], [11, 29], [13, 0], [14, 30], [14, 59]]) {
    assert.equal(nextDelay(st({ cn: at(h, m) })), 5000, `${h}:${m}`);
  }
});

test('午休 11:30–13:00 放慢到 15 秒；13:00 一到恢复 5 秒', () => {
  assert.equal(nextDelay(st({ cn: at(11, 30) })), LUNCH_MS);
  assert.equal(nextDelay(st({ cn: at(12, 30) })), LUNCH_MS);
  assert.equal(nextDelay(st({ cn: at(12, 59) })), LUNCH_MS);
  assert.equal(nextDelay(st({ cn: at(13, 0) })), TRADING_MS);
});

test('已收盘（行情时间 ≥ 15:00）就不再刷', () => {
  assert.equal(nextDelay(st({ quote: { is_today: true, closed: true }, cn: at(15, 1) })), null);
  assert.equal(nextDelay(st({ quote: { is_today: true, closed: true }, cn: at(10, 0) })), null);   // 只看行情的 closed 标记
});

test('15:00 之后还没等到"已收盘"（刚好卡在最后一个快照前）再等一会儿，15:15 还没有就放弃（整天停牌）', () => {
  assert.equal(nextDelay(st({ cn: at(15, 0) })), 5000);
  assert.equal(nextDelay(st({ cn: at(15, 14) })), 5000);
  assert.equal(nextDelay(st({ cn: at(15, 15) })), null);
});

test('还没开盘（拿到的是上个交易日的行情）：工作日收盘前每 30 秒等开盘；周末和收盘后不再刷', () => {
  const stale = { is_today: false, closed: false };
  assert.equal(nextDelay(st({ quote: stale, cn: at(8, 30) })), WAIT_OPEN_MS);
  assert.equal(nextDelay(st({ quote: stale, cn: at(9, 0) })), WAIT_OPEN_MS);
  assert.equal(nextDelay(st({ quote: stale, cn: at(14, 59) })), WAIT_OPEN_MS);       // 工作日盘中还拿不到今天的行情：照样等
  assert.equal(nextDelay(st({ quote: stale, cn: at(15, 0) })), null);                // 收盘后仍没有今天的行情 = 今天休市
  assert.equal(nextDelay(st({ quote: stale, cn: at(10, 0, 6) })), null);             // 周六
  assert.equal(nextDelay(st({ quote: stale, cn: at(10, 0, 0) })), null);             // 周日
  assert.equal(nextDelay(st({ quote: stale, cn: at(10, 0, 1) })), WAIT_OPEN_MS);     // 周一
});

test('后台标签页、关了开关、登录失效、不支持自动取价：一律不刷', () => {
  assert.equal(nextDelay(st({ hidden: true })), null);
  assert.equal(nextDelay(st({ auto: false })), null);
  assert.equal(nextDelay(st({ authLost: true })), null);
  assert.equal(nextDelay(st({ authLost: true, status: 'error', errCount: 1 })), null);   // 登录失效优先于"失败重试"，否则旧密码会反复请求被锁 IP
  assert.equal(nextDelay(st({ status: 'unsupported', quote: null })), null);
});

test('取行情失败：10 → 20 → 40 → 60 秒逐步退避，封顶 60 秒；成功后（errCount 清零）回到正常节奏', () => {
  assert.deepEqual(BACKOFF, [10000, 20000, 40000, 60000]);
  const d = (n) => nextDelay(st({ status: 'error', errCount: n, quote: null }));
  assert.deepEqual([1, 2, 3, 4, 5, 50].map(d), [10000, 20000, 40000, 60000, 60000, 60000]);
  assert.equal(d(0), 10000);
  assert.equal(nextDelay(st({ status: 'ok', errCount: 0 })), 5000);
});

test('还没取到过行情（quote 为空）不排下一次，交给第一次取行情去触发', () => {
  assert.equal(nextDelay(st({ quote: null, status: 'loading' })), null);
});

test('北京时间换算：和浏览器时区无关，周几和分钟数都对', () => {
  assert.deepEqual(cnClock(new Date('2026-11-26T01:51:22Z')), { day: 4, min: 9 * 60 + 51 });     // 周四 09:51
  assert.deepEqual(cnClock(new Date('2026-11-25T16:00:00Z')), { day: 4, min: 0 });               // 北京时间周四 00:00（不能变成 24:00）
  assert.deepEqual(cnClock(new Date('2026-11-28T07:00:00Z')), { day: 6, min: 15 * 60 });         // 周六 15:00
  assert.deepEqual(cnClock(new Date('2026-11-29T15:59:00Z')), { day: 0, min: 23 * 60 + 59 });    // 周日 23:59
  assert.deepEqual(cnClock(new Date('2026-11-29T16:00:00Z')), { day: 1, min: 0 });               // 跨零点：周一 00:00
});

test('页面上显示的那句话', () => {
  assert.equal(label(st(), 5000), '每 5 秒自动刷新');
  assert.match(label(st({ cn: at(12, 0) }), 15000), /午休，放慢/);
  assert.match(label(st({ quote: { is_today: false, closed: false } }), 30000), /等开盘/);
  assert.equal(label(st({ quote: { is_today: true, closed: true } }), null), '已收盘，不再自动刷新');
  assert.match(label(st({ quote: { is_today: false, closed: false }, cn: at(10, 0, 6) }), null), /不是交易时段/);
  assert.equal(label(st({ auto: false }), null), '自动刷新已关闭');
  assert.match(label(st({ hidden: true }), null), /后台/);
  assert.match(label(st({ authLost: true }), null), /登录已失效/);
  assert.equal(label(st({ status: 'error', errCount: 2 }), 20000), '取行情失败，20 秒后自动重试');
});
