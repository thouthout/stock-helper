// K 线指标和"规则对照"信号的单元测试：node --test tests/
const test = require('node:test');
const assert = require('node:assert/strict');
const I = require('../static/indicators.js');

const near = (a, b, eps = 1e-9) => assert.ok(Math.abs(a - b) < eps, `${a} ≉ ${b}`);
const bar = (c, o = {}) => Object.assign({ t: '2026-11-26 10:00', o: c, h: c, l: c, c, v: 100 }, o);
const flat = (n, c = 10) => Array.from({ length: n }, () => bar(c));

/* ---------------- 指标本身的数值 ---------------- */
test('EMA：第一项是它自己，之后按 2/(n+1) 加权', () => {
  const e = I.ema([1, 2, 3], 3);                       // k = 0.5
  near(e[0], 1); near(e[1], 1.5); near(e[2], 2.25);
});

test('MACD：价格不动时 DIF、DEA、柱子都是 0；柱子 = 2 ×(DIF − DEA)', () => {
  const m = I.macd(Array(40).fill(10));
  assert.ok(m.hist.every(v => v === 0) && m.dif.every(v => v === 0));
  const up = I.macd(Array.from({ length: 40 }, (_, i) => 10 + i * 0.1));
  assert.ok(up.dif[39] > 0 && up.hist[39] > 0);        // 一路涨：红柱
  near(up.hist[39], 2 * (up.dif[39] - up.dea[39]));
});

test('BOLL(20,2)：1~20 的中轨是 10.5，标准差用总体标准差', () => {
  const c = Array.from({ length: 20 }, (_, i) => i + 1), b = I.boll(c);
  assert.equal(b.mid[18], null);
  near(b.mid[19], 10.5);
  const sd = Math.sqrt((20 * 20 - 1) / 12);            // 1..n 的总体标准差
  near(b.up[19], 10.5 + 2 * sd); near(b.low[19], 10.5 - 2 * sd);
});

test('KDJ(9,3,3)：K、D 初值 50，J = 3K − 2D；收在最高是往 100 走，收在最低是往 0 走', () => {
  const top = I.kdj([bar(10, { h: 10, l: 9 })]);        // RSV = 100
  near(top.k[0], (2 * 50 + 100) / 3); near(top.d[0], (2 * 50 + top.k[0]) / 3); near(top.j[0], 3 * top.k[0] - 2 * top.d[0]);
  const falling = I.kdj(Array.from({ length: 30 }, (_, i) => bar(20 - i * 0.3, { h: 20 - i * 0.3 + 0.1, l: 20 - i * 0.3 })));
  assert.ok(falling.j[29] < 20);
  const same = I.kdj(flat(5));                          // 最高 = 最低：RSV 取 50，不除以 0
  assert.ok(same.k.every(v => v === 50));
});

test('todayStart：只取最后一根 K 线那一天', () => {
  const bars = [bar(1, { t: '2026-11-25 14:55' }), bar(1, { t: '2026-11-25 15:00' }), bar(1, { t: '2026-11-26 09:35' }), bar(1, { t: '2026-11-26 09:40' })];
  assert.equal(I.todayStart(bars), 2);
  assert.equal(I.todayStart([]), 0);
});

/* ---------------- MACD 背离（直接喂构造好的指标数组） ---------------- */
// 两段绿柱：A（下标 1~3）和 B（下标 6~8），中间隔着红柱
const divBars = lows => lows.map(l => bar(l + 0.1, { l, h: l + 0.2 }));
const LOWS_NEW_LOW = [10, 9.6, 9.5, 9.7, 9.9, 9.8, 9.5, 9.3, 9.4];          // B 段的最低 9.3 < A 段的 9.5，也是全天最低
const HIST = [0.1, -0.3, -0.6, -0.2, 0.1, 0.05, -0.1, -0.3, -0.15];        // B 段最长 −0.3，比 A 段的 −0.6 短；最后一根在缩短
const DIF = [0, -0.2, -0.5, -0.3, -0.1, -0.1, -0.2, -0.3, -0.25];          // B 段 DIF 最低 −0.3 > A 段 −0.5

test('底背离：股价创日内新低、绿柱更短、DIF 没创新低、绿柱在缩短 → 成立', () => {
  assert.equal(I.macdDivergence(divBars(LOWS_NEW_LOW), { hist: HIST, dif: DIF }, 0).bottom, true);
});

test('底背离的每个条件缺一不可', () => {
  const B = divBars(LOWS_NEW_LOW);
  const noNewLow = divBars([10, 9.6, 9.2, 9.7, 9.9, 9.8, 9.5, 9.3, 9.4]);                       // 股价没创新低
  assert.equal(I.macdDivergence(noNewLow, { hist: HIST, dif: DIF }, 0).bottom, false);
  const longer = [0.1, -0.3, -0.6, -0.2, 0.1, 0.05, -0.1, -0.7, -0.15];                         // 绿柱反而更长
  assert.equal(I.macdDivergence(B, { hist: longer, dif: DIF }, 0).bottom, false);
  const difLower = [0, -0.2, -0.5, -0.3, -0.1, -0.1, -0.2, -0.6, -0.25];                        // DIF 也创了新低
  assert.equal(I.macdDivergence(B, { hist: HIST, dif: difLower }, 0).bottom, false);
  const stillGrowing = [0.1, -0.3, -0.6, -0.2, 0.1, 0.05, -0.1, -0.2, -0.3];                    // 绿柱还在变长
  assert.equal(I.macdDivergence(B, { hist: stillGrowing, dif: DIF }, 0).bottom, false);
  const oneZone = [0.1, 0.2, 0.1, 0.2, 0.1, 0.05, -0.1, -0.3, -0.15];                           // 今天只有一段绿柱，没得比
  assert.equal(I.macdDivergence(B, { hist: oneZone, dif: DIF }, 0).bottom, false);
});

test('底背离只看今天：昨天的那段绿柱不拿来比', () => {
  assert.equal(I.macdDivergence(divBars(LOWS_NEW_LOW), { hist: HIST, dif: DIF }, 5).bottom, false);   // 今天从下标 5 开始，A 段在昨天
});

test('背离要是"现在"的：那段柱子结束超过 3 根就不算', () => {
  const lows = LOWS_NEW_LOW.concat([9.6, 9.7, 9.8, 9.9]);
  const hist = HIST.concat([0.1, 0.2, 0.2, 0.2]), dif = DIF.concat([-0.2, -0.1, 0, 0.1]);
  assert.equal(I.macdDivergence(divBars(lows), { hist, dif }, 0).bottom, false);
});

test('顶背离：股价创日内新高、红柱更短、DIF 没创新高 → 成立', () => {
  const highs = [10, 10.4, 10.5, 10.3, 10.1, 10.2, 10.5, 10.7, 10.6];
  const bars = highs.map(h => bar(h - 0.1, { h, l: h - 0.2 }));
  const hist = HIST.map(v => -v), dif = DIF.map(v => -v);
  const r = I.macdDivergence(bars, { hist, dif }, 0);
  assert.equal(r.top, true); assert.equal(r.bottom, false);
});

/* ---------------- 布林带 ---------------- */
const band = (n, low, up) => ({ low: Array(n).fill(low), up: Array(n).fill(up), mid: Array(n).fill((low + up) / 2) });

test('布林下轨：触及下轨 + 长下影线 + 收回轨道内 → 成立', () => {
  const bars = [bar(10), bar(10), bar(9.6, { o: 9.62, l: 9.2, h: 9.65 })];       // 下影线 0.4 / 振幅 0.45
  const r = I.bollSignal(bars, band(3, 9.3, 10.7));
  assert.deepEqual([r.touchLow, r.bottom, r.touchUp, r.top], [true, true, false, false]);
});

test('布林下轨：只是跌穿、没有长下影线，或者还收在轨道外 → 只算"触及"', () => {
  const noShadow = [bar(10), bar(10), bar(9.25, { o: 9.6, l: 9.2, h: 9.6 })];    // 光脚阴线
  let r = I.bollSignal(noShadow, band(3, 9.3, 10.7));
  assert.deepEqual([r.touchLow, r.bottom], [true, false]);
  const stillOut = [bar(10), bar(9.6, { o: 9.62, l: 9.2, h: 9.65 }), bar(9.1, { l: 9.0, h: 9.2 })];   // 上一根有下影线，但现在又收在下轨外
  r = I.bollSignal(stillOut, band(3, 9.3, 10.7));
  assert.deepEqual([r.touchLow, r.bottom], [true, false]);
});

test('布林带：只看最近 3 根；上轨是对称的', () => {
  const old = [bar(9.6, { o: 9.62, l: 9.2, h: 9.65 }), bar(10), bar(10), bar(10)];
  assert.equal(I.bollSignal(old, band(4, 9.3, 10.7)).touchLow, false);
  const top = [bar(10), bar(10), bar(10.4, { o: 10.38, h: 10.8, l: 10.35 })];
  const r = I.bollSignal(top, band(3, 9.3, 10.7));
  assert.deepEqual([r.touchUp, r.top], [true, true]);
});

/* ---------------- KDJ ---------------- */
test('KDJ 低吸：J 跌破 0 后拐头向上并金叉 → 成立；缺金叉或还在往下都不算', () => {
  assert.equal(I.kdjSignal({ k: [20, 12, 10, 16], d: [25, 18, 14, 13], j: [10, 0, -6, 22] }).bottom, true);
  assert.equal(I.kdjSignal({ k: [20, 12, 10, 12], d: [25, 18, 14, 13], j: [10, 0, -6, 10] }).bottom, false);      // K 还在 D 下面
  assert.equal(I.kdjSignal({ k: [20, 12, 10, 16], d: [25, 18, 14, 13], j: [10, 5, 3, 22] }).bottom, false);       // J 没跌破 0
  assert.equal(I.kdjSignal({ k: [20, 12, 15, 14], d: [25, 18, 14, 13], j: [10, -5, 17, 16] }).bottom, false);     // J 又掉头向下
});

test('KDJ 高抛：J 冲破 100 后拐头向下并死叉 → 成立', () => {
  const r = I.kdjSignal({ k: [80, 88, 90, 84], d: [75, 82, 86, 87], j: [90, 100, 106, 78] });
  assert.equal(r.top, true); assert.equal(r.bottom, false); assert.equal(r.j, 78);
});

/* ---------------- 15 分钟方向 ---------------- */
function trendCase(closeAt, midStep, widen) {
  const n = 24, bars = [], b = { mid: [], up: [], low: [] };
  for (let i = 0; i < n; i++) {
    const mid = 10 + midStep * i, half = 0.5 + (widen ? 0.05 * i : 0);
    b.mid.push(mid); b.up.push(mid + half); b.low.push(mid - half);
    bars.push(bar(closeAt(mid, half)));
  }
  return [bars, b];
}

test('15 分钟：布林带开口向下 + 收盘紧贴下轨 → 单边下跌', () => {
  assert.equal(I.trend(...trendCase((m, h) => m - h * 0.9, -0.05, true)), 'down');
});

test('15 分钟：开口向上 + 紧贴上轨 → 单边上涨；其余都算震荡', () => {
  assert.equal(I.trend(...trendCase((m, h) => m + h * 0.9, 0.05, true)), 'up');
  assert.equal(I.trend(...trendCase((m, h) => m - h * 0.9, -0.05, false)), 'range');      // 没开口
  assert.equal(I.trend(...trendCase((m, h) => m - h * 0.3, -0.05, true)), 'range');       // 没贴下轨
  assert.equal(I.trend(...trendCase(m => m, 0, true)), 'range');
  assert.equal(I.trend(flat(5), I.boll(flat(5).map(b => b.c))), 'unknown');               // K 线不够
});

/* ---------------- 钝化 ---------------- */
test('钝化提示：J 连续 4 根以上在 0 以下，或收盘连续 3 根在下轨外', () => {
  const bars = flat(6, 9), b = band(6, 9.3, 10.7);
  const out = I.dull(bars, b, { j: [5, -1, -3, -5, -4, -2] });
  assert.equal(out.length, 2);
  assert.match(out[0], /连续 5 根在 0 以下/); assert.match(out[1], /连续 6 根在布林带下轨之外/);
  assert.deepEqual(I.dull(flat(6, 10), b, { j: [5, -1, 20, 30, -4, -2] }), []);            // 只有 2 根，不算钝化
});

/* ---------------- 分时 ---------------- */
const mins = (prices, vols, avg = 10) => prices.map((p, i) => ({ t: '10:00', p, v: vols[i], avg }));

test('分时低吸：偏离均价线 ≥2% + 低点附近放量 + 最近 3 分钟没再创新低 → 成立', () => {
  const prices = Array(30).fill(10).concat([9.9, 9.7, 9.6, 9.65, 9.7, 9.72, 9.75]);       // 最低 9.6 在倒数第 5 个
  const vols = Array(30).fill(100).concat([150, 400, 600, 500, 300, 200, 150]);
  const r = I.minuteSignal(mins(prices, vols));
  assert.deepEqual(r.low, { far: true, volume: true, held: true });
  assert.equal(r.bottom, true); assert.equal(r.top, false);
  assert.ok(Math.abs(r.dev - (-0.025)) < 1e-9);
});

test('分时低吸：还在创新低、或没放量、或偏离不到 2%，都不成立', () => {
  const base = Array(30).fill(10), bv = Array(30).fill(100);
  let r = I.minuteSignal(mins(base.concat([9.9, 9.8, 9.7, 9.6]), bv.concat([400, 500, 600, 700])));      // 最后一分钟就是最低
  assert.equal(r.low.held, false); assert.equal(r.bottom, false);
  r = I.minuteSignal(mins(base.concat([9.7, 9.6, 9.65, 9.7, 9.72, 9.75]), bv.concat([100, 100, 100, 100, 100, 100])));   // 没放量
  assert.equal(r.low.volume, false); assert.equal(r.bottom, false);
  r = I.minuteSignal(mins(base.concat([9.9, 9.85, 9.86, 9.87, 9.88, 9.9]), bv.concat([300, 600, 500, 300, 200, 150])));  // 只偏离 1%
  assert.equal(r.low.far, false); assert.equal(r.bottom, false);
});

test('分时高抛：偏离 ≥2% 且（量能萎缩 或 冲高回落）→ 成立', () => {
  const up = Array(30).fill(10).concat([10.1, 10.2, 10.25, 10.28, 10.3]);
  let r = I.minuteSignal(mins(up, Array(30).fill(100).concat([60, 50, 40, 40, 30])));                     // 价格新高、量在缩
  assert.equal(r.high.far, true); assert.equal(r.high.shrink, true); assert.equal(r.top, true);
  const back = Array(30).fill(10).concat([10.2, 10.35, 10.4, 10.3, 10.25]);
  r = I.minuteSignal(mins(back, Array(35).fill(100)));                                                     // 量没缩，但从 10.4 回落了 1.4%
  assert.equal(r.high.shrink, false); assert.equal(r.high.pullback, true); assert.equal(r.top, true);
  r = I.minuteSignal(mins(up, Array(35).fill(100)));                                                       // 只是偏离大，量没缩也没回落
  assert.equal(r.top, false);
});

test('分时：开盘不到 10 分钟不判断', () => {
  const r = I.minuteSignal(mins([10, 9.7, 9.6], [100, 500, 600]));
  assert.equal(r.ready, false); assert.equal(r.bottom, false);
  assert.equal(I.minuteSignal([]).ready, false);
});

/* ---------------- 汇总 ---------------- */
test('analyze：数据不够时每一条都是"数据不够"（ok 为 null），不会假装没信号', () => {
  const a = I.analyze({ m5: flat(10), m15: flat(10), minute: [] });
  assert.equal(a.trend, 'unknown');
  assert.equal(a.fwd.length, 4); assert.equal(a.rev.length, 4);
  assert.ok(a.fwd.every(x => x.ok === null) && a.rev.every(x => x.ok === null));
  assert.equal(a.fwdCount, 0); assert.equal(a.fwdBlocked, false);
});

test('analyze：平盘时四条都不成立，方向是震荡，没有钝化提示', () => {
  const a = I.analyze({ m5: flat(60), m15: flat(60), minute: mins(Array(40).fill(10), Array(40).fill(100)) });
  assert.equal(a.trend, 'range');
  assert.ok(a.fwd.every(x => x.ok === false) && a.rev.every(x => x.ok === false));
  assert.deepEqual([a.fwdCount, a.revCount, a.fwdQuality, a.revQuality, a.warns.length], [0, 0, false, false, 0]);
});

test('analyze：15 分钟单边下跌时，正T 被标成"放弃"', () => {
  // 先横盘再加速下跌：布林带开口向下，收盘贴着下轨
  const m15 = Array.from({ length: 60 }, (_, i) => { const c = i < 40 ? 20 : 20 - Math.pow(i - 39, 1.6) * 0.1; return bar(c, { h: c + 0.02, l: c - 0.02 }); });
  const a = I.analyze({ m5: flat(60), m15, minute: [] });
  assert.equal(a.trend, 'down'); assert.equal(a.fwdBlocked, true);
  assert.match(a.trendText, /放弃正T/);
});

test('analyze：一路阴跌的 5 分钟 K 线会给出钝化提示', () => {
  const m5 = Array.from({ length: 60 }, (_, i) => { const c = 20 - i * 0.1; return bar(c, { h: c + 0.1, l: c, o: c + 0.1 }); });   // 每根都收在最低：K 一直比 D 低，J 掉到 0 以下出不来
  const a = I.analyze({ m5, m15: flat(60), minute: [] });
  assert.ok(a.warns.some(w => /钝化/.test(w)));
});

/* ---------------- 图上的标记 ---------------- */
// 60 根小幅来回的 K 线（布林带有宽度），第 45 根是"跌穿下轨 + 长下影线 + 收回轨道内"
const BOLL_LOW = '布林下轨 + 长下影线';
function hammerCase() {
  const bars = Array.from({ length: 60 }, (_, i) => { const c = i % 2 ? 10.1 : 9.9; return bar(c, { o: c, h: c + 0.05, l: c - 0.05 }); });
  bars[45] = bar(9.97, { o: 9.95, l: 9.3, h: 10 });
  return bars;
}
const hasLow = m => !!(m && m.fwd && m.fwd.includes(BOLL_LOW));

test('标记：条件刚成立的那一根标一次，连续成立的后面几根不重复标', () => {
  const bars = hammerCase(), ind = I.compute(bars), mk = I.markers(bars, ind, 0);
  assert.equal(hasLow(mk[45]), true);
  assert.equal(mk[45].fwdQ, false);                                        // 没有 MACD 底背离，不算高质量组合
  assert.ok(I.barSignals(bars, ind, 46).fwd.includes(BOLL_LOW));           // 第 46 根条件仍然成立（还在"最近 3 根"里）
  assert.equal(hasLow(mk[46]), false); assert.equal(hasLow(mk[47]), false); // 但不重复标
  assert.equal(Object.keys(mk).filter(k => hasLow(mk[k])).length, 1);
});

test('标记不偷看后面的数据：某一根的标记，和只拿到这一根为止的数据算出来的一样', () => {
  const bars = hammerCase(), full = I.markers(bars, I.compute(bars), 0);
  for (const n of [40, 46, 50, 60]) {
    const cut = bars.slice(0, n), part = I.markers(cut, I.compute(cut), 0);
    const expect = {};
    Object.keys(full).filter(k => +k < n).forEach(k => { expect[k] = full[k]; });
    assert.deepEqual(part, expect, '截到第 ' + n + ' 根');
  }
});

test('标记：只返回 from 之后的；K 线不够 35 根时不标', () => {
  const bars = hammerCase(), ind = I.compute(bars), all = I.markers(bars, ind, 0);
  for (const from of [30, 45, 46, 55]) {
    const expect = {};
    Object.keys(all).filter(k => +k >= from).forEach(k => { expect[k] = all[k]; });
    assert.deepEqual(I.markers(bars, ind, from), expect, 'from=' + from);   // 从哪一根开始算，不影响结果
  }
  const few = hammerCase().slice(30, 50);                                    // 只有 20 根
  assert.deepEqual(I.markers(few, I.compute(few), 0), {});
});

test('分时标记：低吸条件刚成立的那一分钟标 fwd，高抛标 rev，各只标一次', () => {
  const prices = Array(30).fill(10).concat([9.9, 9.7, 9.6, 9.65, 9.7, 9.72, 9.75]);
  const vols = Array(30).fill(100).concat([150, 400, 600, 500, 300, 200, 150]);
  const mk = I.minuteMarkers(mins(prices, vols));
  assert.deepEqual(mk, { 35: 'fwd' });                       // 最低点在第 32 个，3 分钟后（第 35 个）才算"不再创新低"
  const up = Array(30).fill(10).concat([10.1, 10.2, 10.25, 10.28, 10.3]);
  const mk2 = I.minuteMarkers(mins(up, Array(30).fill(100).concat([60, 50, 40, 40, 30])));
  assert.deepEqual(Object.values(mk2), ['rev']);
  assert.deepEqual(I.minuteMarkers(mins(Array(40).fill(10), Array(40).fill(100))), {});
});

// ---------------------------------------------------------------- 当天状态：震荡 / 单边上涨 / 单边下跌
const { dayState } = require('../static/indicators.js');
const pts = (rows) => rows.map(([p, avg]) => ({ p, avg, v: 100 }));
const line = (n, f) => pts(Array.from({ length: n }, (_, i) => f(i)));

test('开盘不到 30 分钟不判断', () => {
  const s = dayState(line(29, (i) => [10 + i * 0.01, 10]));
  assert.equal(s.ready, false); assert.equal(s.all, null); assert.match(s.text, /30 分钟后才判断/);
  assert.equal(dayState([]).ready, false); assert.equal(dayState(null).ready, false);
});

test('一直在均价线上方、均价线抬升、涨幅够、贴着高点：单边上涨', () => {
  const s = dayState(line(90, (i) => [10 + i * 0.004, 10 + i * 0.002]));          // 90 分钟涨 3.6%，均价线跟着走高
  assert.equal(s.all.state, 'up'); assert.equal(s.recent.state, 'range');           // 最近 30 分钟只涨了 1.2%，不到 1.5%
  assert.ok(s.all.above > 0.95 && s.all.cross === 0 && s.all.pos === 1);
  assert.match(s.all.text, /今天到现在：单边上涨/); assert.equal(s.shifting, true);
  const fast = dayState(line(90, (i) => [10 + i * 0.008, 10 + i * 0.004]));
  assert.equal(fast.recent.state, 'up'); assert.equal(fast.shifting, false);
});

test('镜像：一直在均价线下方、均价线下降、跌幅够、贴着低点：单边下跌', () => {
  const s = dayState(line(90, (i) => [10 - i * 0.008, 10 - i * 0.004]));
  assert.equal(s.all.state, 'down'); assert.equal(s.recent.state, 'down');
  assert.match(s.recent.text, /最近 30 分钟：单边下跌/);
});

test('围着均价线来回穿：震荡，并数出穿越次数', () => {
  const s = dayState(line(120, (i) => [10 + (i % 10 < 5 ? 0.05 : -0.05), 10]));
  assert.equal(s.all.state, 'range'); assert.equal(s.recent.state, 'range');
  assert.ok(s.all.cross >= 20 && Math.abs(s.all.above - 0.5) < 0.05);
});

test('三条缺一条都不算单边', () => {
  const base = (i) => [10 + i * 0.004, 10 + i * 0.002];
  assert.equal(dayState(line(90, (i) => (i < 40 ? [9.9, 10] : base(i)))).all.state, 'range');                  // 在上方的时间不到 75%
  assert.equal(dayState(line(90, (i) => [10 + i * 0.001, 10 + i * 0.0005])).all.state, 'range');               // 只涨了 0.9%
  const fade = line(90, base).concat(line(20, (i) => [10.36 - i * 0.012, 10.19]));                            // 冲高后回落到当天中部
  assert.equal(dayState(fade).all.state, 'range');
});

test('震荡了一天、尾盘拉升：全天仍是震荡，最近 30 分钟是单边上涨', () => {
  const day = line(200, (i) => [10 + (i % 10 < 5 ? 0.04 : -0.04), 10]).concat(line(30, (i) => [10.05 + i * 0.01, 10 + i * 0.001]));
  const s = dayState(day);
  assert.equal(s.all.state, 'range'); assert.equal(s.recent.state, 'up'); assert.equal(s.shifting, true);
});

test('判断只用到截至当前的数据（后面的走势不影响前面的结论）', () => {
  const up = line(90, (i) => [10 + i * 0.008, 10 + i * 0.004]), later = up.concat(line(60, (i) => [10.7 - i * 0.02, 10.3]));
  assert.equal(dayState(later.slice(0, 90)).all.state, dayState(up).all.state);
  assert.equal(dayState(later).all.state, 'range');
});

test('analyze 的结果里带当天状态', () => {
  const a = I.analyze({ m5: [], m15: [], minute: line(60, (i) => [10 + i * 0.008, 10 + i * 0.004]) });
  assert.equal(a.day.ready, true); assert.equal(a.day.all.state, 'up');
  assert.equal(I.analyze({ m5: [], m15: [], minute: [] }).day.ready, false);
});
