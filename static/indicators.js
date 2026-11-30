/* K 线指标和"规则对照"信号。纯函数，页面（chart.html）和测试（tests/indicators.test.js）共用。

   只做一件事：把你贴的那篇文章里的条件，机械地套到行情数据上，告诉你"哪几条现在成立"。
   不预测行情，不替你决定买卖。指标都是滞后的，单边行情里会钝化（文章自己也这么说）。

   文章里没给具体数字的地方，这里取了固定的口径（都写在 RULES 里，页面上也会显示）：
     - "偏离黄线过大"：文章只给了下跌 2%，上涨这边也按 2% 算
     - "放量"：低点附近 5 分钟的平均量 ≥ 之前 30 分钟平均量的 1.5 倍
     - "量能萎缩"：最近 5 分钟的平均量 ≤ 之前 30 分钟平均量的 0.7 倍
     - "不再创新低 / 冲高回落"：日内最低点出现在 3 分钟以前；或从日内最高点回落 ≥ 0.5%
     - "长下影线 / 上影线"：影线长度 ≥ 这根 K 线振幅的一半
     - "最近"：最近 3 根 K 线
     - "当天状态"（震荡 / 单边上涨 / 单边下跌）：文章没有给算法，这里用分时自己定的口径，见 dayState
     - "紧贴下轨"：最近 3 根收盘都在下轨到中轨之间靠下的 1/3 以内（或更低）
   指标参数用最常见的默认值：MACD(12,26,9)、BOLL(20,2)、KDJ(9,3,3)。 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.T0Ind = factory();
})(typeof self !== 'undefined' ? self : this, function () {
  var RULES = { dev: 0.02, volUp: 1.5, volDown: 0.7, lowAge: 3, pullback: 0.005, shadow: 0.5, recent: 3, hug: 1 / 3, minBars: 35,
    stMin: 30, stWin: 30, stSide: 0.75, stMove: 0.015, stEdge: 1 / 3 };      // 当天状态的口径，见 dayState

  function ema(a, n) {
    var k = 2 / (n + 1), out = [], prev = null;
    for (var i = 0; i < a.length; i++) { prev = prev === null ? a[i] : a[i] * k + prev * (1 - k); out.push(prev); }
    return out;
  }
  /** MACD(12,26,9)。hist 按国内软件的习惯 = 2 ×(DIF − DEA)：红柱为正、绿柱为负。 */
  function macd(c) {
    var e12 = ema(c, 12), e26 = ema(c, 26), dif = c.map(function (_, i) { return e12[i] - e26[i]; }), dea = ema(dif, 9);
    return { dif: dif, dea: dea, hist: dif.map(function (d, i) { return 2 * (d - dea[i]); }) };
  }
  /** 布林带(20,2)：中轨 = 20 根收盘均值，上下轨 = 中轨 ± 2 × 标准差（总体标准差）。前 19 根是 null。 */
  function boll(c, n, k) {
    n = n || 20; k = k || 2;
    var mid = [], up = [], low = [];
    for (var i = 0; i < c.length; i++) {
      if (i < n - 1) { mid.push(null); up.push(null); low.push(null); continue; }
      var s = 0, j;
      for (j = i - n + 1; j <= i; j++) s += c[j];
      var m = s / n, v = 0;
      for (j = i - n + 1; j <= i; j++) v += (c[j] - m) * (c[j] - m);
      var sd = Math.sqrt(v / n);
      mid.push(m); up.push(m + k * sd); low.push(m - k * sd);
    }
    return { mid: mid, up: up, low: low };
  }
  /** KDJ(9,3,3)：RSV = (收 − 9 根最低) / (9 根最高 − 最低) × 100；K、D 初值 50；J = 3K − 2D。 */
  function kdj(bars, n) {
    n = n || 9;
    var K = [], D = [], J = [], k = 50, d = 50;
    for (var i = 0; i < bars.length; i++) {
      var hi = -Infinity, lo = Infinity;
      for (var j = Math.max(0, i - n + 1); j <= i; j++) { if (bars[j].h > hi) hi = bars[j].h; if (bars[j].l < lo) lo = bars[j].l; }
      var rsv = hi > lo ? (bars[i].c - lo) / (hi - lo) * 100 : 50;
      k = (2 * k + rsv) / 3; d = (2 * d + k) / 3;
      K.push(k); D.push(d); J.push(3 * k - 2 * d);
    }
    return { k: K, d: D, j: J };
  }
  function compute(bars) {
    var c = bars.map(function (b) { return b.c; });
    return { macd: macd(c), boll: boll(c), kdj: kdj(bars) };
  }
  /** 今天第一根 K 线的下标（最后一根 K 线所在的那一天）。 */
  function todayStart(bars) {
    if (!bars.length) return 0;
    var day = bars[bars.length - 1].t.slice(0, 10), i = bars.length - 1;
    while (i > 0 && bars[i - 1].t.slice(0, 10) === day) i--;
    return i;
  }

  /* ---------- MACD 背离 ----------
     把柱子按正负切成一段一段。底背离：今天最近的一段绿柱（刚结束或还在走）和它前面那段绿柱相比，
     股价的最低点更低、而且就是今天的最低点；但绿柱最长处更短、DIF 最低处更高；并且绿柱已经在缩短。顶背离反过来。 */
  function zones(hist, from, sign) {
    var out = [], cur = null;
    for (var i = from; i < hist.length; i++) {
      if (hist[i] * sign > 0) { if (!cur) { cur = { s: i, e: i }; out.push(cur); } else cur.e = i; }
      else cur = null;
    }
    return out;
  }
  function macdDivergence(bars, m, start) {
    var n = bars.length, res = { bottom: false, top: false, text: '' };
    if (n - start < 4) return res;
    var dayLow = Infinity, dayHigh = -Infinity, i;
    for (i = start; i < n; i++) { if (bars[i].l < dayLow) dayLow = bars[i].l; if (bars[i].h > dayHigh) dayHigh = bars[i].h; }
    function side(sign) {
      var z = zones(m.hist, start, sign);
      if (z.length < 2) return false;
      var B = z[z.length - 1], A = z[z.length - 2];
      if (n - 1 - B.e > RULES.recent) return false;                       // 最近那段柱子早就结束了，不算"现在"
      function ext(Z) {
        var p = sign < 0 ? Infinity : -Infinity, h = 0, d = sign < 0 ? Infinity : -Infinity;
        for (var q = Z.s; q <= Z.e; q++) {
          p = sign < 0 ? Math.min(p, bars[q].l) : Math.max(p, bars[q].h);
          if (Math.abs(m.hist[q]) > Math.abs(h)) h = m.hist[q];
          d = sign < 0 ? Math.min(d, m.dif[q]) : Math.max(d, m.dif[q]);
        }
        return { p: p, h: h, d: d };
      }
      var a = ext(A), b = ext(B);
      var newExtreme = sign < 0 ? (b.p < a.p && b.p <= dayLow) : (b.p > a.p && b.p >= dayHigh);
      var shorter = Math.abs(b.h) < Math.abs(a.h);
      var difHolds = sign < 0 ? b.d > a.d : b.d < a.d;
      var shrinking = Math.abs(m.hist[n - 1]) < Math.abs(b.h) || B.e < n - 1;
      return newExtreme && shorter && difHolds && shrinking;
    }
    res.bottom = side(-1); res.top = side(1);
    return res;
  }

  /* ---------- 布林带：触轨 + 影线 ---------- */
  function bollSignal(bars, b) {
    var n = bars.length, res = { touchLow: false, touchUp: false, bottom: false, top: false };
    for (var i = Math.max(0, n - RULES.recent); i < n; i++) {
      if (b.low[i] === null) continue;
      var x = bars[i], range = x.h - x.l, lowSh = Math.min(x.o, x.c) - x.l, upSh = x.h - Math.max(x.o, x.c);
      if (x.l <= b.low[i]) { res.touchLow = true; if (range > 0 && lowSh >= RULES.shadow * range && x.c > b.low[i]) res.bottom = true; }
      if (x.h >= b.up[i]) { res.touchUp = true; if (range > 0 && upSh >= RULES.shadow * range && x.c < b.up[i]) res.top = true; }
    }
    if (n && b.low[n - 1] !== null) {                                    // "重回轨道内"：现在的收盘要在轨道里面
      if (bars[n - 1].c <= b.low[n - 1]) res.bottom = false;
      if (bars[n - 1].c >= b.up[n - 1]) res.top = false;
    }
    return res;
  }

  /* ---------- KDJ：极值 + 拐头 + 交叉 ---------- */
  function kdjSignal(k) {
    var n = k.j.length, res = { bottom: false, top: false, j: n ? k.j[n - 1] : null };
    if (n < 3) return res;
    var lo = Infinity, hi = -Infinity, gold = false, dead = false, i;
    for (i = Math.max(0, n - RULES.recent - 1); i < n; i++) { lo = Math.min(lo, k.j[i]); hi = Math.max(hi, k.j[i]); }
    for (i = Math.max(1, n - RULES.recent); i < n; i++) {
      if (k.k[i - 1] <= k.d[i - 1] && k.k[i] > k.d[i]) gold = true;
      if (k.k[i - 1] >= k.d[i - 1] && k.k[i] < k.d[i]) dead = true;
    }
    res.bottom = lo < 0 && k.j[n - 1] > k.j[n - 2] && gold;
    res.top = hi > 100 && k.j[n - 1] < k.j[n - 2] && dead;
    return res;
  }

  /* ---------- 15 分钟定方向：布林带开口 + 紧贴一侧 ---------- */
  function trend(bars, b) {
    var n = bars.length;
    if (n < 24 || b.mid[n - 4] === null) return 'unknown';
    var w1 = b.up[n - 1] - b.low[n - 1], w0 = b.up[n - 4] - b.low[n - 4], open = w1 > w0;
    var hugLow = true, hugUp = true;
    for (var i = n - 3; i < n; i++) {
      if (bars[i].c > b.low[i] + (b.mid[i] - b.low[i]) * RULES.hug) hugLow = false;
      if (bars[i].c < b.up[i] - (b.up[i] - b.mid[i]) * RULES.hug) hugUp = false;
    }
    if (open && hugLow && b.mid[n - 1] < b.mid[n - 4]) return 'down';
    if (open && hugUp && b.mid[n - 1] > b.mid[n - 4]) return 'up';
    return 'range';
  }

  /* ---------- 钝化：指标长时间停在极值 ---------- */
  function dull(bars, b, k) {
    var n = bars.length, out = [], run = 0, i;
    for (i = n - 1; i >= 0 && k.j[i] < 0; i--) run++;
    if (run >= 4) out.push('KDJ 的 J 值已经连续 ' + run + ' 根在 0 以下（钝化）');
    for (run = 0, i = n - 1; i >= 0 && k.j[i] > 100; i--) run++;
    if (run >= 4) out.push('KDJ 的 J 值已经连续 ' + run + ' 根在 100 以上（钝化）');
    for (run = 0, i = n - 1; i >= 0 && b.low[i] !== null && bars[i].c < b.low[i]; i--) run++;
    if (run >= 3) out.push('收盘价已经连续 ' + run + ' 根在布林带下轨之外');
    for (run = 0, i = n - 1; i >= 0 && b.up[i] !== null && bars[i].c > b.up[i]; i--) run++;
    if (run >= 3) out.push('收盘价已经连续 ' + run + ' 根在布林带上轨之外');
    return out;
  }

  /* ---------- 分时：偏离均价线 + 量能 ---------- */
  function avgVol(p, from, to) {
    var s = 0, c = 0;
    for (var i = Math.max(0, from); i < Math.min(p.length, to); i++) { s += p[i].v; c++; }
    return c ? s / c : 0;
  }
  function minuteSignal(p) {
    var n = p.length, res = { ready: n >= 10, dev: null, bottom: false, top: false, low: {}, high: {} };
    if (!n) return res;
    var last = p[n - 1], iLow = 0, iHigh = 0, i;
    res.dev = last.avg > 0 ? (last.p - last.avg) / last.avg : null;
    if (!res.ready || res.dev === null) return res;
    for (i = 1; i < n; i++) { if (p[i].p <= p[iLow].p) iLow = i; if (p[i].p >= p[iHigh].p) iHigh = i; }
    // 低吸：急跌偏离黄线 2% 以上 + 下方放量承接 + 不再创新低
    var baseL = avgVol(p, iLow - 32, iLow - 2), nearL = avgVol(p, iLow - 2, iLow + 3);
    res.low = { far: res.dev <= -RULES.dev, volume: baseL > 0 && nearL >= RULES.volUp * baseL, held: n - 1 - iLow >= RULES.lowAge };
    res.bottom = res.low.far && res.low.volume && res.low.held;
    // 高抛：急拉偏离黄线过大 + （量能萎缩 或 冲高回落）
    var baseH = avgVol(p, n - 35, n - 5), nearH = avgVol(p, n - 5, n);
    res.high = { far: res.dev >= RULES.dev, shrink: baseH > 0 && nearH <= RULES.volDown * baseH,
      pullback: p[iHigh].p > 0 && (p[iHigh].p - last.p) / p[iHigh].p >= RULES.pullback && n - 1 - iHigh <= 15 };
    res.top = res.high.far && (res.high.shrink || res.high.pullback);
    return res;
  }

  /* ---------- 当天状态：截至此刻是震荡，还是单边上涨 / 单边下跌 ----------
     只用今天的分时（每分钟一个点：价格 p、均价线 avg），所以开盘 30 分钟后就能判断，不像 15 分钟布林带要等 20 根。
     黄色均价线是今天所有成交的平均成本，价格相对它的位置就是"今天到现在谁占上风"。一段分时算单边上涨，要三条同时成立：
       ① 这段时间里 75% 以上的分钟，价格在均价线上方
       ② 均价线在抬升（和这段的开头比；整天的话和 30 分钟前比）
       ③ 现价在这段最高最低之间靠上的 1/3，并且比这段的起点高 1.5% 以上
     单边下跌是全部反过来；都不满足就是震荡。
     给两个结论：all = 今天开盘到现在；recent = 最近 30 分钟。两者不一样说明状态正在切换（比如震荡了一天，尾盘突然拉升）。
     这是对"到现在为止"的描述，不是预测：显示震荡不代表下一刻不会突破。 */
  function segState(seg) {
    var n = seg.length, first = seg[0], last = seg[n - 1], above = 0, cross = 0, hi = -Infinity, lo = Infinity, i;
    for (i = 0; i < n; i++) {
      var d = seg[i].p - seg[i].avg;
      if (d > 0) above++;
      if (i && d * (seg[i - 1].p - seg[i - 1].avg) < 0) cross++;
      if (seg[i].p > hi) hi = seg[i].p;
      if (seg[i].p < lo) lo = seg[i].p;
    }
    var ref = seg[Math.max(0, n - 1 - RULES.stWin)];
    var r = { above: above / n, cross: cross, chg: first.p > 0 ? (last.p - first.p) / first.p : 0,
      pos: hi > lo ? (last.p - lo) / (hi - lo) : 0.5, slope: ref.avg > 0 ? (last.avg - ref.avg) / ref.avg : 0, state: 'range' };
    if (r.above >= RULES.stSide && r.slope > 0 && r.pos >= 1 - RULES.stEdge && r.chg >= RULES.stMove) r.state = 'up';
    else if (r.above <= 1 - RULES.stSide && r.slope < 0 && r.pos <= RULES.stEdge && r.chg <= -RULES.stMove) r.state = 'down';
    return r;
  }
  var STATE_NAME = { up: '单边上涨', down: '单边下跌', range: '震荡' };
  function dayState(p) {
    var n = p ? p.length : 0;
    if (n < RULES.stMin) return { ready: false, all: null, recent: null, text: '开盘 30 分钟后才判断（现在只有 ' + n + ' 分钟的分时）', shifting: false };
    var all = segState(p), recent = segState(p.slice(-RULES.stWin));
    var side = function (r) { return Math.round(r.above * 100) + '% 的时间在均价线上方'; };
    all.text = '今天到现在：' + STATE_NAME[all.state] + '（' + side(all) + '，穿过均价线 ' + all.cross + ' 次，较开盘 ' + pct(all.chg) + '）';
    recent.text = '最近 ' + RULES.stWin + ' 分钟：' + STATE_NAME[recent.state] + '（' + side(recent) + '，这段涨跌 ' + pct(recent.chg) + '）';
    return { ready: true, all: all, recent: recent, shifting: all.state !== recent.state, text: all.text + '；' + recent.text };
  }

  /* ---------- 图上的标记：历史上哪一根 K 线 / 哪一分钟，条件"刚成立" ----------
     每一根只用它自己和它之前的数据来算（不偷看后面的），所以历史标记和当时实盘能看到的一样。
     条件会连续成立好几根（"最近 3 根"的窗口），只在刚成立的那一根标一次；后来升级成"高质量组合"时再标一次。 */
  function barSignals(bars, ind, i) {
    var e = i + 1, sub = bars.slice(0, e);
    var md = macdDivergence(sub, { hist: ind.macd.hist.slice(0, e), dif: ind.macd.dif.slice(0, e) }, todayStart(sub));
    var bs = bollSignal(sub, { low: ind.boll.low.slice(0, e), up: ind.boll.up.slice(0, e), mid: ind.boll.mid.slice(0, e) });
    var ks = kdjSignal({ k: ind.kdj.k.slice(0, e), d: ind.kdj.d.slice(0, e), j: ind.kdj.j.slice(0, e) });
    var f = [], r = [];
    if (md.bottom) f.push('MACD 底背离');
    if (bs.bottom) f.push('布林下轨 + 长下影线');
    if (ks.bottom) f.push('KDJ 超卖拐头 + 金叉');
    if (md.top) r.push('MACD 顶背离');
    if (bs.top) r.push('布林上轨 + 上影线');
    if (ks.top) r.push('KDJ 超买拐头 + 死叉');
    return { fwd: f, rev: r, fwdQ: bs.touchLow && md.bottom, revQ: bs.touchUp && md.top };
  }
  /** 返回 {下标: {fwd:[条件名]|null, rev:[条件名]|null, fwdQ, revQ}}，只包含 from 之后"刚成立"的那些 K 线。 */
  function markers(bars, ind, from) {
    var out = {}, start = Math.max(RULES.minBars - 1, (from || 0) - 1), pf = false, pr = false, pfq = false, prq = false;
    for (var i = start; i < bars.length; i++) {
      var s = barSignals(bars, ind, i), hf = s.fwd.length > 0, hr = s.rev.length > 0;
      if (i >= (from || 0) && i > start) {
        var mf = (hf && !pf) || (s.fwdQ && !pfq), mr = (hr && !pr) || (s.revQ && !prq);
        if (mf || mr) out[i] = { fwd: mf ? s.fwd : null, rev: mr ? s.rev : null, fwdQ: mf && s.fwdQ, revQ: mr && s.revQ };
      }
      pf = hf; pr = hr; pfq = s.fwdQ; prq = s.revQ;
    }
    return out;
  }
  /** 分时图的标记：{下标: 'fwd' | 'rev'}，偏离均价线 + 量能的条件刚成立的那一分钟。 */
  function minuteMarkers(p) {
    var out = {}, pb = false, pt = false;
    for (var i = 9; i < p.length; i++) {
      var s = minuteSignal(p.slice(0, i + 1));
      if (s.bottom && !pb) out[i] = 'fwd'; else if (s.top && !pt) out[i] = 'rev';
      pb = s.bottom; pt = s.top;
    }
    return out;
  }

  var pct = function (v) { return (v >= 0 ? '+' : '−') + Math.abs(v * 100).toFixed(2) + '%'; };

  /** 汇总：m5 / m15 是 K 线数组，minute 是分时点数组。任何一项缺数据，对应的条目就是"数据不够"。 */
  function analyze(d) {
    var out = { trend: 'unknown', trendText: '', fwd: [], rev: [], fwdQuality: false, revQuality: false, fwdBlocked: false, warns: [] };
    var ok5 = d.m5 && d.m5.length >= RULES.minBars, ok15 = d.m15 && d.m15.length >= RULES.minBars;
    var I5 = ok5 ? compute(d.m5) : null, I15 = ok15 ? compute(d.m15) : null;
    function item(name, ok, text) { return { name: name, ok: ok, text: text }; }

    if (ok15) {
      out.trend = trend(d.m15, I15.boll);
      out.trendText = out.trend === 'down' ? '15 分钟布林带开口向下、股价紧贴下轨：按文章这是单边下跌，直接放弃正T。'
        : out.trend === 'up' ? '15 分钟布林带开口向上、股价紧贴上轨：单边上涨，反T 容易卖飞。'
        : out.trend === 'range' ? '15 分钟没有出现"布林带开口 + 紧贴一侧"，按文章不算单边。' : '15 分钟 K 线不够，判断不了方向。';
      out.fwdBlocked = out.trend === 'down';
    } else out.trendText = '15 分钟 K 线不够，判断不了方向。';

    var ms = d.minute && d.minute.length ? minuteSignal(d.minute) : null;
    if (ms && ms.ready) {
      var dv = '现价比均价线 ' + pct(ms.dev);
      out.fwd.push(item('分时：偏离均价线 + 放量承接', ms.bottom, dv + '；' + (ms.low.far ? '已偏离 2% 以上' : '没到 −2%') + '，' +
        (ms.low.volume ? '低点附近放量' : '低点附近没有放量') + '，' + (ms.low.held ? '最近 3 分钟没再创新低' : '还在创新低')));
      out.rev.push(item('分时：偏离均价线 + 量价背离', ms.top, dv + '；' + (ms.high.far ? '已偏离 2% 以上' : '没到 +2%') + '，' +
        (ms.high.shrink ? '量能萎缩' : '量能没有萎缩') + '，' + (ms.high.pullback ? '已冲高回落' : '没有冲高回落')));
    } else {
      out.fwd.push(item('分时：偏离均价线 + 放量承接', null, '分时数据不够（开盘 10 分钟后才判断）'));
      out.rev.push(item('分时：偏离均价线 + 量价背离', null, '分时数据不够（开盘 10 分钟后才判断）'));
    }

    if (ok5) {
      var s = todayStart(d.m5), md = macdDivergence(d.m5, I5.macd, s), bs = bollSignal(d.m5, I5.boll), ks = kdjSignal(I5.kdj);
      out.fwd.push(item('5 分钟 MACD 底背离', md.bottom, md.bottom ? '股价创了日内新低，但绿柱比上一段短、DIF 没有创新低' : '没有出现底背离'));
      out.rev.push(item('5 分钟 MACD 顶背离', md.top, md.top ? '股价创了日内新高，但红柱比上一段短、DIF 没有创新高' : '没有出现顶背离'));
      out.fwd.push(item('5 分钟布林带下轨 + 长下影线', bs.bottom, bs.bottom ? '最近 3 根里触及下轨并收出长下影线，现在回到轨道内'
        : bs.touchLow ? '最近 3 根触及了下轨，但没有"长下影线 + 回到轨道内"' : '最近 3 根没有触及下轨'));
      out.rev.push(item('5 分钟布林带上轨 + 上影线', bs.top, bs.top ? '最近 3 根里触及上轨并收出上影线，现在回到轨道内'
        : bs.touchUp ? '最近 3 根触及了上轨，但没有"上影线 + 回到轨道内"' : '最近 3 根没有触及上轨'));
      var jt = 'J = ' + ks.j.toFixed(1);
      out.fwd.push(item('5 分钟 KDJ 超卖拐头 + 金叉', ks.bottom, jt + (ks.bottom ? '；J 跌破 0 后拐头向上并金叉' : '；没有同时满足"J 跌破 0、拐头向上、金叉"')));
      out.rev.push(item('5 分钟 KDJ 超买拐头 + 死叉', ks.top, jt + (ks.top ? '；J 冲破 100 后拐头向下并死叉' : '；没有同时满足"J 冲破 100、拐头向下、死叉"')));
      out.fwdQuality = bs.touchLow && md.bottom;                           // 文章说的"高质量买点"：5 分钟触及下轨 + MACD 底背离
      out.revQuality = bs.touchUp && md.top;
      out.warns = dull(d.m5, I5.boll, I5.kdj).map(function (t) { return '5 分钟：' + t + '。文章提醒：单边行情里指标会钝化，不要死盯指标，以趋势和止损线为准。'; });
    } else {
      ['5 分钟 MACD 底背离', '5 分钟布林带下轨 + 长下影线', '5 分钟 KDJ 超卖拐头 + 金叉'].forEach(function (nm) { out.fwd.push(item(nm, null, '5 分钟 K 线不够')); });
      ['5 分钟 MACD 顶背离', '5 分钟布林带上轨 + 上影线', '5 分钟 KDJ 超买拐头 + 死叉'].forEach(function (nm) { out.rev.push(item(nm, null, '5 分钟 K 线不够')); });
    }
    out.day = dayState(d.minute || []);
    out.fwdCount = out.fwd.filter(function (x) { return x.ok; }).length;
    out.revCount = out.rev.filter(function (x) { return x.ok; }).length;
    out.volumeConfirm = !!(ms && ms.ready && ms.low.volume && ms.low.held);
    return out;
  }

  return { dayState: dayState, STATE_NAME: STATE_NAME, RULES: RULES, ema: ema, macd: macd, boll: boll, kdj: kdj, compute: compute, todayStart: todayStart,
    macdDivergence: macdDivergence, bollSignal: bollSignal, kdjSignal: kdjSignal, trend: trend, dull: dull,
    minuteSignal: minuteSignal, analyze: analyze, barSignals: barSignals, markers: markers, minuteMarkers: minuteMarkers };
});
