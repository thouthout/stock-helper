// 风险提示逻辑的单元测试：node --test tests/    （pytest 里 tests/test_risk_js.py 会自动跑它）
const test = require('node:test');
const assert = require('node:assert/strict');
const { build, count } = require('../static/risk.js');

const F = (p, q = 1000, rem = q) => ({ kind: 'F', p, q, rem });
const R = (p, q = 1000, rem = q) => ({ kind: 'R', p, q, rem });
const quote = (o = {}) => Object.assign({ is_today: true, closed: false, quote_time: '2026-11-25T10:30:00+08:00', limit_up: null, limit_down: null }, o);
const ctx = (o = {}) => Object.assign({
  legs: [], liveP: 10, fx: 0.02, rx: 0.02, budget: 0, used: 0, pnl: 0, maxN: 0, nOpened: 0, lotF: 0, lotR: 0,
  gap: 0, shares: 0, env: 'range', quote: quote(), quoteStatus: 'ok'
}, o);
const codes = (c) => build(c).map((r) => r.code);
const find = (c, code) => build(c).find((r) => r.code === code);

// ---------------------------------------------------------------- 止损
test('正T：跌到失效价就是红色，按规则卖出等量老股，并算出浮亏', () => {
  const r = find(ctx({ legs: [F(10)], liveP: 9.8 }), 'stop_hit');          // 10 × (1−2%) = 9.8，刚好到价也算
  assert.equal(r.lvl, 'red');
  assert.match(r.title, /正T 第 1 笔已到止损价/);
  assert.match(r.text, /用限价单卖出等量老股 1,000 股/);
  assert.match(r.text, /浮亏约 200 元/);
  assert.equal(find(ctx({ legs: [F(10)], liveP: 9.5 }), 'stop_hit').lvl, 'red');   // 跌穿更要提示
});

test('正T：差一分没到失效价不是"已到"，但已走完 75% 以上是"快到"（黄色）', () => {
  assert.equal(find(ctx({ legs: [F(10)], liveP: 9.81 }), 'stop_hit'), undefined);
  const near = find(ctx({ legs: [F(10)], liveP: 9.81 }), 'stop_near');         // 走完 95%
  assert.equal(near.lvl, 'warn');
  assert.match(near.text, /95%/);
  assert.ok(find(ctx({ legs: [F(10)], liveP: 9.85 }), 'stop_near'));            // 刚好 75%
  assert.equal(find(ctx({ legs: [F(10)], liveP: 9.86 }), 'stop_near'), undefined);  // 70%
});

test('反T：涨到强制接回价才是风险，方向和正T 相反，文案是无条件买回', () => {
  const hit = find(ctx({ legs: [R(10)], liveP: 10.2 }), 'stop_hit');
  assert.equal(hit.lvl, 'red');
  assert.match(hit.title, /反T 第 1 笔已到止损价/);
  assert.match(hit.text, /无条件买回 1,000 股，记为 T 失败/);
  assert.equal(find(ctx({ legs: [R(10)], liveP: 10.1 }), 'stop_near'), undefined);  // 只走了 50%
  assert.ok(find(ctx({ legs: [R(10)], liveP: 10.16 }), 'stop_near'));               // 80%
  // 价格往有利方向走（反T 卖出后下跌）没有任何止损提示
  assert.deepEqual(codes(ctx({ legs: [R(10)], liveP: 9.5 })).filter((c) => c.startsWith('stop')), []);
});

test('正T 价格往有利方向走、已平仓的单子、没有当前价：都不提示止损', () => {
  assert.deepEqual(codes(ctx({ legs: [F(10)], liveP: 10.5 })).filter((c) => c.startsWith('stop')), []);
  assert.deepEqual(codes(ctx({ legs: [F(10, 1000, 0)], liveP: 9 })).filter((c) => c.startsWith('stop')), []);
  assert.deepEqual(codes(ctx({ legs: [F(10)], liveP: 0 })).filter((c) => c.startsWith('stop')), []);
});

test('部分平仓：按还没平的股数算浮亏，多笔各自提示并带上正确的序号', () => {
  const r = build(ctx({ legs: [F(10, 1000, 0), F(10, 1000, 400), R(10)], liveP: 9.7 }));
  const hit = r.find((x) => x.code === 'stop_hit');
  assert.match(hit.title, /正T 第 2 笔/);
  assert.match(hit.text, /400 股/);
  assert.match(hit.text, /浮亏约 120 元/);                                         // (10−9.7) × 400
  assert.equal(r.filter((x) => x.code === 'stop_hit').length, 1);                 // 反T 在 9.7 是赚的，不提示
});

test('没设止损距离：不报"已到止损"，只提醒要设（有没平的单才提醒）', () => {
  const c = ctx({ legs: [F(10)], liveP: 9, fx: 0 });
  assert.deepEqual(codes(c).filter((x) => x === 'stop_hit' || x === 'stop_near'), []);
  assert.equal(find(c, 'no_stop').lvl, 'warn');
  assert.equal(find(ctx({ legs: [F(10, 1000, 0)], fx: 0 }), 'no_stop'), undefined);
  assert.equal(find(ctx({ legs: [], fx: 0 }), 'no_stop'), undefined);
});

// ---------------------------------------------------------------- 封板
test('涨跌停：正T 怕跌停、反T 怕涨停；刚到是红，不到 1% 是黄，其他不提示', () => {
  const q = quote({ limit_up: 12, limit_down: 8 });
  assert.equal(find(ctx({ legs: [F(10)], liveP: 8, quote: q }), 'limit_hit').lvl, 'red');
  assert.match(find(ctx({ legs: [F(10)], liveP: 8, quote: q }), 'limit_hit').text, /多 1,000 股/);
  assert.equal(find(ctx({ legs: [F(10)], liveP: 8.07, quote: q }), 'limit_near').lvl, 'warn');
  assert.equal(find(ctx({ legs: [F(10)], liveP: 8.5, quote: q }), 'limit_near'), undefined);
  const up = find(ctx({ legs: [R(10)], liveP: 12, quote: q }), 'limit_hit');
  assert.match(up.title, /已涨停，可能买不回/);
  assert.match(up.text, /少 1,000 股/);
  assert.equal(find(ctx({ legs: [R(10)], liveP: 8, quote: q }), 'limit_hit'), undefined);   // 反T 碰到跌停是有利的
  assert.equal(find(ctx({ legs: [F(10)], liveP: 12, quote: q }), 'limit_hit'), undefined);  // 正T 碰到涨停是有利的
});

test('没有涨跌停价（备用行情源）就不做封板提示', () => {
  assert.equal(find(ctx({ legs: [F(10)], liveP: 8, quote: quote() }), 'limit_hit'), undefined);
});

// ---------------------------------------------------------------- 预算、笔数、超仓
test('日预算：用到 80% 提醒（黄），用完（≥100%）是红色并说明要怎么做', () => {
  assert.equal(find(ctx({ budget: 1000, used: 799 }), 'budget_near'), undefined);
  assert.equal(find(ctx({ budget: 1000, used: 800, pnl: -800 }), 'budget_near').lvl, 'warn');
  const used = find(ctx({ budget: 1000, used: 1000, pnl: -1000, shares: 4000 }), 'budget_used');
  assert.equal(used.lvl, 'red');
  assert.match(used.text, /今天不再开新 T 单/);
  assert.match(used.text, /4,000 股/);
  assert.equal(find(ctx({ budget: 1000, used: 1500, pnl: -1500 }), 'budget_used').lvl, 'red');
  assert.deepEqual(codes(ctx({ budget: 0, used: 999 })).filter((c) => c.startsWith('budget')), []);   // 没设预算不判断
});

test('笔数：做满上限才提示；没设上限不提示', () => {
  assert.equal(find(ctx({ maxN: 3, nOpened: 2 }), 'count_full'), undefined);
  assert.equal(find(ctx({ maxN: 3, nOpened: 3 }), 'count_full').lvl, 'warn');
  assert.equal(find(ctx({ maxN: 0, nOpened: 9 }), 'count_full'), undefined);
});

test('超过计划股数：正T/反T 各用各的上限', () => {
  assert.ok(find(ctx({ legs: [F(10, 1500)], lotF: 1000 }), 'over_size'));
  assert.equal(find(ctx({ legs: [F(10, 1000)], lotF: 1000 }), 'over_size'), undefined);
  assert.equal(find(ctx({ legs: [R(10, 1500)], lotF: 1000, lotR: 0 }), 'over_size'), undefined);   // 没有计划上限就不比
  assert.ok(find(ctx({ legs: [R(10, 1500)], lotR: 1000 }), 'over_size'));
});

// ---------------------------------------------------------------- 收盘前持股
test('持股数对不上：盘中是黄色提醒，14:30 后升级为红色，14:57 起提示集合竞价不能撤单', () => {
  const base = { gap: 1000, shares: 4000 };
  const mid = find(ctx({ ...base, quote: quote({ quote_time: '2026-11-25T10:30:00+08:00' }) }), 'gap_open');
  assert.equal(mid.lvl, 'warn');
  assert.match(mid.title, /收盘前要卖出 1,000 股/);
  assert.equal(find(ctx({ ...base, quote: quote({ quote_time: '2026-11-25T14:29:59+08:00' }) }), 'gap_late'), undefined);
  const late = find(ctx({ ...base, quote: quote({ quote_time: '2026-11-25T14:30:00+08:00' }) }), 'gap_late');
  assert.equal(late.lvl, 'red');
  assert.match(late.text, /不能撤单/);
  assert.match(find(ctx({ ...base, quote: quote({ quote_time: '2026-11-25T14:58:00+08:00' }) }), 'gap_late').text, /已经进入收盘集合竞价/);
  const buyBack = find(ctx({ gap: -300, shares: 4000 }), 'gap_open');
  assert.match(buyBack.title, /买回 300 股/);
  assert.equal(find(ctx({ gap: 0 }), 'gap_open'), undefined);
});

test('已收盘还对不上：红色，说明只能记违规了', () => {
  const r = find(ctx({ gap: -200, quote: quote({ closed: true, quote_time: '2026-11-25T16:14:15+08:00' }) }), 'gap_closed');
  assert.equal(r.lvl, 'red');
  assert.match(r.text, /少 200 股/);
  assert.match(r.text, /违规/);
});

test('没有行情或行情不是今天：不做和时间有关的判断，只给通用提醒', () => {
  assert.ok(find(ctx({ gap: 500, quote: null }), 'gap_open'));
  assert.equal(find(ctx({ gap: 500, quote: quote({ is_today: false, quote_time: '2026-11-24T15:00:00+08:00' }) }), 'gap_late'), undefined);
});

// ---------------------------------------------------------------- 行情状态、环境、说明
test('行情取不到/不支持/不是今天：给出对应的黄色提醒', () => {
  assert.equal(find(ctx({ quoteStatus: 'error', quote: null }), 'quote_error').lvl, 'warn');
  assert.ok(find(ctx({ quoteStatus: 'unsupported', quote: null }), 'quote_unsupported'));
  assert.ok(find(ctx({ quote: quote({ is_today: false }) }), 'quote_stale'));
  assert.equal(find(ctx(), 'quote_error'), undefined);
});

test('市场环境和已开的单子冲突时提醒（单边下跌有正T、单边上涨有反T）', () => {
  assert.ok(find(ctx({ env: 'down', legs: [F(10, 1000, 0)] }), 'env_down_f'));
  assert.equal(find(ctx({ env: 'down', legs: [R(10)] }), 'env_down_f'), undefined);
  assert.ok(find(ctx({ env: 'up', legs: [R(10)] }), 'env_up_r'));
  assert.equal(find(ctx({ env: 'range', legs: [F(10), R(10)] }), 'env_up_r'), undefined);
});

test('排序：红 → 黄 → 灰；同一级别保持原来的先后；count 统计各级数量', () => {
  const r = build(ctx({ legs: [F(10)], liveP: 9.7, budget: 1000, used: 850, pnl: -850, shares: 4000, gap: 1000, maxN: 1, nOpened: 1 }));
  const lv = r.map((x) => x.lvl);
  assert.deepEqual(lv, [...lv].sort((a, b) => ({ red: 0, warn: 1, info: 2 }[a] - { red: 0, warn: 1, info: 2 }[b])));
  assert.equal(r[0].code, 'stop_hit');
  assert.equal(r[r.length - 1].code, 'base_note');
  const n = count(r);
  assert.equal(n.red + n.warn + n.info, r.length);
  assert.ok(n.red >= 1 && n.warn >= 2 && n.info === 1);
});

test('一切正常：没有红、黄，只剩一句"止损只管 T 单"的说明', () => {
  const r = build(ctx({ legs: [F(10, 1000, 0)], liveP: 10.1, budget: 3000, used: 0, maxN: 3, nOpened: 1, shares: 4000, lotF: 1000 }));
  assert.deepEqual(r.map((x) => x.code), ['base_note']);
  assert.deepEqual(count(r), { red: 0, warn: 0, info: 1 });
  assert.deepEqual(build(ctx()), []);                    // 没有底仓也没有任何操作：什么都不提示
});

// ---------------------------------------------------------------- 每一笔的盈亏（先开先平配对）
const { pair } = require('../static/risk.js');
const near = (a, b) => assert.ok(Math.abs(a - b) < 1e-6, `${a} ≠ ${b}`);
const T = (type, price, shares) => ({ type, price, shares });

test('正T 赚了是正数、亏了是负数，记在平仓那一行', () => {
  const win = pair([T('fo', 10, 1000), T('fc', 10.2, 1000)], 4000, 10.5);
  near(win.rows[1].real, 200); near(win.realized, 200); near(win.unreal, 0);
  assert.equal(win.rows[0].leg.rem, 0); near(win.rows[0].leg.real, 200); assert.equal(win.rows[0].leg.float, null);
  assert.equal(win.cur, 4000);
  const lose = pair([T('fo', 10, 1000), T('fc', 9.7, 1000)], 4000, 10.5);
  near(lose.rows[1].real, -300); near(lose.realized, -300);
});

test('反T：卖得比买回高是赚，买回更贵是亏', () => {
  near(pair([T('ro', 10, 500), T('rc', 9.8, 500)], 4000, 0).rows[1].real, 100);
  near(pair([T('ro', 10, 500), T('rc', 10.3, 500)], 4000, 0).rows[1].real, -150);
});

test('还没平的部分按现价算浮动盈亏；没有现价就不算', () => {
  const p = pair([T('fo', 10, 1000), T('ro', 10, 400)], 4000, 9.9);
  near(p.rows[0].leg.float, -100); near(p.rows[1].leg.float, 40); near(p.unreal, -60);
  assert.equal(p.cur, 4600);
  const q = pair([T('fo', 10, 1000)], 4000, 0);
  assert.equal(q.rows[0].leg.float, null); assert.equal(q.unreal, 0);
});

test('部分平仓：平掉的算已实现，剩下的算浮动', () => {
  const p = pair([T('fo', 10, 1000), T('fc', 10.1, 400)], 4000, 9.9);
  near(p.rows[1].real, 40); assert.equal(p.rows[0].leg.rem, 600);
  near(p.rows[0].leg.real, 40); near(p.rows[0].leg.float, -60);
  near(p.realized + p.unreal, -20);
});

test('一次平仓跨两笔开仓，按先开先平分别算', () => {
  const p = pair([T('fo', 10, 500), T('fo', 10.4, 500), T('fc', 10.2, 800)], 4000, 10.2);
  near(p.rows[2].real, 0.2 * 500 - 0.2 * 300);                              // 第一笔赚 100，第二笔的 300 股亏 60
  near(p.legs[0].real, 100); near(p.legs[1].real, -60); assert.equal(p.legs[1].rem, 200);
  assert.equal(p.rows[2].matched, 800); assert.equal(p.rows[2].left, 0);
});

test('每行盈亏加起来等于合计', () => {
  const p = pair([T('fo', 10, 1000), T('ro', 10.3, 600), T('fc', 10.15, 1000), T('rc', 10.05, 300), T('fo', 10, 200)], 4000, 10.1);
  let sum = 0;
  p.rows.forEach((r) => { sum += r.open ? (r.leg.float || 0) : r.real; });
  near(sum, p.realized + p.unreal);
});

test('平仓找不到开仓、没填完的行：不算盈亏，也不打乱行号', () => {
  const p = pair([T('fo', '', 1000), T('fc', 10, 300), T('ro', 10, 500), T('rc', 9.9, 700)], 4000, 10);
  assert.equal(p.rows[0], null);
  assert.equal(p.rows[1].matched, 0); assert.equal(p.rows[1].left, 300); near(p.rows[1].real, 0);
  near(p.rows[3].real, 50); assert.equal(p.rows[3].left, 200);
  assert.equal(p.unmatched, 500); assert.equal(p.legs[0].idx, 2);
  assert.equal(pair(null, 100, 0).rows.length, 0);
});

// ---------------------------------------------------------------- 选的市场环境和按分时算出的当天状态对不上
const dayOf = (all, recent = all) => ({ ready: true, all: { state: all, text: '今天到现在：' + all }, recent: { state: recent, text: '最近 30 分钟：' + recent } });

test('选了震荡市，但今天到现在是单边下跌：提醒，并带上文章对单边下跌的说法', () => {
  const r = find(ctx({ env: 'range', day: dayOf('down') }), 'env_mismatch');
  assert.equal(r.lvl, 'warn'); assert.match(r.title, /今天到现在是单边下跌，和你选的「震荡市」不一样/);
  assert.match(r.text, /停做正T/); assert.match(r.text, /不预测接下来/);
  assert.match(find(ctx({ env: 'range', day: dayOf('up') }), 'env_mismatch').text, /少做反T/);
  assert.equal(find(ctx({ env: 'down', day: dayOf('range') }), 'env_mismatch').lvl, 'info');      // 实际是震荡：只是说明
});

test('选的和算出来的一样：不提醒', () => {
  for (const e of ['range', 'up', 'down']) assert.ok(!codes(ctx({ env: e, day: dayOf(e) })).some((c) => c.startsWith('env_')), e);
});

test('全天和选的一致，但最近 30 分钟变成了单边：提醒状态可能在切换', () => {
  const r = find(ctx({ env: 'range', day: dayOf('range', 'up') }), 'env_shift');
  assert.equal(r.lvl, 'warn'); assert.match(r.title, /最近 30 分钟变成了单边上涨/);
  assert.ok(!codes(ctx({ env: 'up', day: dayOf('up', 'range') })).includes('env_shift'));         // 最近转成震荡不提醒
  assert.ok(!codes(ctx({ env: 'range', day: dayOf('down', 'up') })).includes('env_shift'));       // 已经有 env_mismatch 了，不重复
});

test('没有分时、开盘不到 30 分钟、已收盘、不是今天的行情：都不提醒', () => {
  const none = (c) => assert.ok(!codes(c).some((x) => x.startsWith('env_')));
  none(ctx({ env: 'range', day: null })); none(ctx({ env: 'range' }));
  none(ctx({ env: 'range', day: { ready: false, all: null, recent: null } }));
  none(ctx({ env: 'range', day: dayOf('down'), quote: quote({ closed: true }) }));
  none(ctx({ env: 'range', day: dayOf('down'), quote: quote({ is_today: false }) }));
});

test('每笔 T 占用的资金 = 开仓价 × 股数，百分比用它做分母', () => {
  const win = pair([T('fo', 22.38, 700), T('fc', 22.88, 700)], 1000, 22.9);
  near(win.rows[1].real, 350); near(win.rows[1].base, 15666); near(win.realBase, 15666); near(win.unrealBase, 0);
  const rev = pair([T('ro', 10, 500), T('rc', 9.8, 300)], 4000, 9.9);              // 反T 买回 300，还剩 200 没买回
  near(rev.rows[1].base, 3000); near(rev.realBase, 3000);
  near(rev.rows[0].leg.floatBase, 2000); near(rev.unrealBase, 2000); near(rev.unreal, 20);
  const noQuote = pair([T('fo', 10, 1000)], 4000, 0);                                // 没有实时价：不算浮动，也不计入资金
  near(noQuote.unrealBase, 0);
});

test('扣费：每笔成交收手续费，卖出再收印花税，开仓费用摊到平仓上', () => {
  const C = { fee: 5, tax: 8 };
  const win = pair([T('fo', 22.38, 700), T('fc', 22.88, 700)], 1000, 22.9, C);
  near(win.rows[1].cost, 5 + 5 + 22.88 * 700 * 0.0008);                              // 买 5 + 卖 5 + 卖出印花税 12.8128
  near(win.rows[1].real, 350 - 22.8128); near(win.realized, 350 - 22.8128); near(win.fees, 22.8128); near(win.cost, 22.8128);
  const rev = pair([T('ro', 10, 500), T('rc', 9.8, 500)], 4000, 0, C);               // 反T：印花税收在开仓（卖出）那一行
  near(rev.rows[1].real, 100 - (5 + 4) - 5);
  const half = pair([T('fo', 10, 1000), T('fc', 10.1, 400)], 4000, 10.2, C);         // 平了 400，还剩 600 浮动
  near(half.rows[1].real, 40 - 5 * 0.4 - (5 + 10.1 * 400 * 0.0008));
  near(half.rows[0].leg.float, 120 - 5 * 0.6 - (5 + 10.2 * 600 * 0.0008));
  near(half.cost, 5 + (5 + 3.232) + (5 + 4.896));
  near(pair([T('fo', 10, 1000), T('fc', 10.2, 1000)], 4000, 10.5).rows[1].real, 200);   // 不传费用 = 不扣
});
