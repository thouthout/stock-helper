/* 风险提示：只用「你设的规则 + 今天的操作 + 当前价」算，不预测行情，不替你决定买卖。
   纯函数，不碰页面：页面（index.html）和测试（tests/risk.test.js）共用。

   build(ctx) 返回按严重程度排好序的提示列表 [{lvl, code, title, text}]：
     red  = 必须处理（已到止损价、预算用完、收盘前持股对不上、封板……）
     warn = 注意（快到止损价、预算快用完、没设止损……）
     info = 说明（止损只管 T 单）

   ctx：
     legs      今天每笔开出的 T 单 [{kind:'F'|'R', p:开仓价, q:开仓股数, rem:还没平的股数}]，F=正T，R=反T，按开单顺序
     liveP     当前价（0 = 没有）
     fx, rx    正T 失效距离、反T 强制接回距离（小数，0.02 = 2%；0 = 没设）
     budget    当日亏损预算（元）；used = 今天 T 单已亏（含浮亏，>=0）；pnl = 今天 T 单合计盈亏
     maxN      每天最多几笔；nOpened = 今天已开几笔
     lotF/lotR 今天计划的每笔股数上限（正T/反T）
     gap       当前持股 − 开盘持股；shares = 开盘持股
     env       'range' | 'up' | 'down'
     quote     最近一次行情 {is_today, closed, quote_time, limit_up, limit_down} 或 null
     quoteStatus  'idle' | 'loading' | 'ok' | 'error' | 'unsupported'
     day       按分时算出的当天状态（indicators.js 的 dayState 结果：{ready, all:{state,text}, recent:{state,text}}），没有就是 null
*/
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.T0Risk = factory();
})(typeof self !== 'undefined' ? self : this, function () {
  var NEAR_STOP = 0.75;            // 已走完止损距离的 75% 起，算"接近止损线"
  var NEAR_BUDGET = 0.8;           // 日预算用到 80% 起，提醒
  var NEAR_LIMIT = 0.01;           // 离涨/跌停价不到 1%，提醒
  var LATE_MIN = 14 * 60 + 30;     // 14:30 起算"临近收盘"
  var AUCTION_MIN = 14 * 60 + 57;  // 14:57 起是收盘集合竞价，订单不能撤
  var EPS = 1e-9;

  var fmt = function (n) { return Math.round(n).toLocaleString('zh-CN'); };
  var p3 = function (v) { return Number(v).toFixed(3).replace(/0$/, ''); };
  var pc = function (v) { return (v * 100).toFixed(1) + '%'; };
  var sg = function (v) { return (v > 0 ? '+' : v < 0 ? '−' : '') + fmt(Math.abs(v)); };

  function build(c) {
    var R = [];
    var add = function (lvl, code, title, text) { R.push({ lvl: lvl, code: code, title: title, text: text }); };
    var q = c.quote || null, live = c.liveP || 0, legs = c.legs || [];
    var mins = null;                                  // 行情时间（北京时间，分钟数）；不是今天的行情就不做和时间有关的判断
    if (q && q.is_today && q.quote_time) mins = parseInt(q.quote_time.slice(11, 13), 10) * 60 + parseInt(q.quote_time.slice(14, 16), 10);
    var closed = !!(q && q.closed);

    // ---- 行情本身能不能信
    if (c.quoteStatus === 'error') add('warn', 'quote_error', '没取到行情，判断不了止损', '点「刷新行情」重试；一直取不到就自己看盘，不能指望页面提醒你。');
    else if (c.quoteStatus === 'unsupported') add('warn', 'quote_unsupported', '这只股票不能自动取价', '代码不是 6 位 A 股/ETF 代码，页面拿不到价格，止损只能靠你自己盯。');
    else if (q && !q.is_today) add('warn', 'quote_stale', '行情不是今天的', '可能还没开盘或今天休市，下面的提示都没有参考价值。');

    // ---- 你开盘前选的"市场环境"和按分时算出来的当天状态对不上：提醒一句（只在盘中提醒，收盘后没有意义）
    var day = c.day;
    if (day && day.ready && q && q.is_today && !closed) {
      var ENV = { range: '震荡市', up: '单边上涨', down: '单边下跌' }, env = ENV[c.env] ? c.env : 'range';
      var ADVICE = { down: '文章对单边下跌的说法是：停做正T，只做反T 降成本，或直接止损。', up: '文章对单边上涨的说法是：少做反T（容易卖飞）。',
        range: '文章认为震荡市最适合做T，正T 反T 都行。' };
      var tail = '这只是对到现在为止的描述，不预测接下来；你认同的话，到「高级设置」里把市场环境改掉，页面的结论会跟着变。';
      if (day.all.state !== env) {
        add(day.all.state === 'range' ? 'info' : 'warn', 'env_mismatch', '今天到现在是' + ENV[day.all.state].replace('市', '') + '，和你选的「' + ENV[env] + '」不一样',
          day.all.text + '。' + ADVICE[day.all.state] + tail);
      } else if (day.recent.state !== 'range' && day.recent.state !== env) {
        add('warn', 'env_shift', '最近 30 分钟变成了' + ENV[day.recent.state] + '，状态可能在切换',
          day.recent.text + '；而' + day.all.text + '。' + ADVICE[day.recent.state] + tail);
      }
    }

    // ---- 逐笔检查还没平的 T 单
    var stopMissing = false;
    legs.forEach(function (l, i) {
      if (!(l.rem > 0)) return;
      var isF = l.kind === 'F';
      var name = (isF ? '正T' : '反T') + ' 第 ' + (i + 1) + ' 笔';
      var dist = isF ? c.fx : c.rx;
      var stp = dist > 0 ? (isF ? l.p * (1 - dist) : l.p * (1 + dist)) : 0;
      if (stp <= 0) stopMissing = true;

      if (live > 0) {
        var adverse = isF ? l.p - live : live - l.p;          // >0 表示这笔现在是浮亏
        var loss = adverse * l.rem;
        if (stp > 0) {
          var hit = isF ? live <= stp + EPS : live >= stp - EPS;
          var prog = adverse > 0 ? adverse / Math.abs(l.p - stp) : 0;   // 已经走完了止损距离的多少
          if (hit) {
            add('red', 'stop_hit', name + '已到止损价',
              '现价 ' + p3(live) + (isF ? ' ≤ 失效价 ' : ' ≥ 强制接回价 ') + p3(stp) + '（你设的止损距离 ' + pc(dist) + '）。按规则：' +
              (isF ? '用限价单卖出等量老股 ' + fmt(l.rem) + ' 股，别在最低点砸' : '无条件买回 ' + fmt(l.rem) + ' 股，记为 T 失败') +
              '；这笔浮亏约 ' + fmt(Math.max(loss, 0)) + ' 元。');
          } else if (prog >= NEAR_STOP - EPS) {
            add('warn', 'stop_near', name + '快到止损价了',
              '现价 ' + p3(live) + '，离止损价 ' + p3(stp) + ' 只差 ' + pc(Math.abs(live - stp) / live) + '（已走完止损距离的 ' + Math.round(prog * 100) + '%）。到价就要' +
              (isF ? '卖出等量老股' : '买回') + '，先准备好。');
          }
        }
        // 封板：正T 怕跌停（卖不掉），反T 怕涨停（买不回）
        var lim = q ? (isF ? q.limit_down : q.limit_up) : 0;
        if (lim > 0) {
          var atLimit = isF ? live <= lim + EPS : live >= lim - EPS;
          var nearLimit = isF ? (live - lim) / live <= NEAR_LIMIT : (lim - live) / live <= NEAR_LIMIT;
          if (atLimit) {
            add('red', 'limit_hit', name + '：已' + (isF ? '跌停，可能卖不掉' : '涨停，可能买不回'),
              '现价 ' + p3(live) + ' 已在' + (isF ? '跌' : '涨') + '停价 ' + p3(lim) + '。封死时止损单可能成交不了，收盘持股会比开盘' + (isF ? '多' : '少') + ' ' + fmt(l.rem) +
              ' 股；按规则这算客观执行失败，复盘仍记违规。');
          } else if (nearLimit) {
            add('warn', 'limit_near', name + '：快到' + (isF ? '跌' : '涨') + '停了',
              '离' + (isF ? '跌' : '涨') + '停价 ' + p3(lim) + ' 不到 1%（还差 ' + pc(Math.abs(live - lim) / live) + '）。封板后' + (isF ? '卖' : '买') + '不出，止损要趁早。');
          }
        }
      }
      var plan = isF ? c.lotF : c.lotR;
      if (plan > 0 && l.q > plan) {
        add('warn', 'over_size', name + '：超过计划股数',
          '这笔 ' + fmt(l.q) + ' 股，比今天计划的每笔上限 ' + fmt(plan) + ' 股多。T 单越大，一次做错亏得越多。');
      }
    });
    if (stopMissing) add('warn', 'no_stop', '有没平的 T 单，但没设止损距离', '没有止损线就管不住这笔单：到「开盘前」里填上止损距离。');

    // ---- 日预算
    if (c.budget > 0) {
      var ratio = (c.used || 0) / c.budget;
      if (ratio >= 1 - EPS) {
        add('red', 'budget_used', '今天的亏损预算已用完',
          '今天 T 单合计 ' + sg(c.pnl || 0) + ' 元，日预算 ' + fmt(c.budget) + ' 元。按规则：今天不再开新 T 单；已开的单子按止损处理；收盘前把持股数恢复到开盘时的 ' + fmt(c.shares || 0) + ' 股。');
      } else if (ratio >= NEAR_BUDGET - EPS) {
        add('warn', 'budget_near', '日预算已用 ' + Math.round(ratio * 100) + '%',
          '今天 T 单合计 ' + sg(c.pnl || 0) + ' 元，日预算 ' + fmt(c.budget) + ' 元，还能亏 ' + fmt(c.budget - c.used) + ' 元。再亏就要停手了。');
      }
    }

    // ---- 笔数上限
    if (c.maxN > 0 && c.nOpened >= c.maxN) {
      add('warn', 'count_full', '今天的 ' + c.maxN + ' 笔 T 已经做满', '已开 ' + c.nOpened + ' 笔。按规则今天不再开新 T 单。');
    }

    // ---- 收盘前持股数必须等于开盘
    var gap = c.gap || 0;
    if (gap !== 0) {
      var more = gap > 0, n = Math.abs(gap);
      var act = more ? '卖出等量老股 ' + fmt(n) + ' 股' : '买回 ' + fmt(n) + ' 股';
      var diff = '现在比开盘' + (more ? '多' : '少') + ' ' + fmt(n) + ' 股';
      if (closed) {
        add('red', 'gap_closed', '已收盘，持股数和开盘不一致', diff + '。按规则收盘持股必须等于开盘；已经收盘没法补了，复盘会记违规。');
      } else if (mins !== null && mins >= LATE_MIN) {
        add('red', 'gap_late', '临近收盘，持股还差 ' + fmt(n) + ' 股',
          diff + '。要' + act + '，把持股数恢复到 ' + fmt(c.shares || 0) + ' 股。' +
          (mins < AUCTION_MIN ? '14:57 起是收盘集合竞价，不能撤单，最好在那之前处理完。' : '已经进入收盘集合竞价（14:57 起），订单不能撤，抓紧。'));
      } else {
        add('warn', 'gap_open', '收盘前要' + (more ? '卖出' : '买回') + ' ' + fmt(n) + ' 股', diff + '。收盘前要' + act + '，让持股数回到开盘时的 ' + fmt(c.shares || 0) + ' 股。');
      }
    }

    // ---- 你自己选的市场环境和已开的单子冲突
    if (c.env === 'down' && legs.some(function (l) { return l.kind === 'F'; })) {
      add('warn', 'env_down_f', '你选的是单边下跌，规则建议不做正T', '单边下跌时文章建议停做正T（防止接飞刀），只做反T 降成本，或直接止损。');
    }
    if (c.env === 'up' && legs.some(function (l) { return l.kind === 'R'; })) {
      add('warn', 'env_up_r', '你选的是单边上涨，规则建议少做反T', '单边上涨时反T 容易卖飞，涨到强制接回价就要无条件买回。');
    }

    // ---- 说明：这套规则管不到什么
    if ((c.shares || 0) > 0) {
      add('info', 'base_note', '止损只管 T 单', '日预算和止损距离只管今天的 T 单；底仓 ' + fmt(c.shares) + ' 股本身的浮亏，不在这套规则里。');
    }

    var order = { red: 0, warn: 1, info: 2 };
    return R.map(function (r, i) { return { r: r, i: i }; })
      .sort(function (a, b) { return order[a.r.lvl] - order[b.r.lvl] || a.i - b.i; })
      .map(function (x) { return x.r; });
  }

  function count(R) {
    var o = { red: 0, warn: 0, info: 0 };
    R.forEach(function (r) { o[r.lvl]++; });
    return o;
  }

  /* 把今天的成交按"先开先平"配对，算出每一笔的盈亏。页面上的合计、每行的盈亏、风险提示都用这一份结果。
     trades  [{type:'fo'|'fc'|'ro'|'rc', price, shares}]，按记录顺序；价格或股数没填的行跳过
     shares  开盘持股；liveP 当前价（0 = 没有，浮动盈亏就算不出来）
     返回：
       legs      每笔开出的 T 单 {kind:'F'|'R', p, q, rem:还没平的股数, real:已平部分的盈亏, float:没平部分按现价的浮动盈亏|null, idx:它在 trades 里的下标}
       rows      和 trades 一一对应，跳过的行是 null；
                 开仓行 {open:true, leg:那笔 T 单}；平仓行 {open:false, real:这次平仓实现的盈亏, matched:配上的股数, left:没配上的股数}
       realized  已实现合计；unreal 浮动合计；unmatched 找不到开仓的平仓股数；cur 现在的持股数
     盈亏按价格差算：正T =（卖价 − 买价）× 股数，反T =（卖价 − 买回价）× 股数，不含任何费用。 */
  /* cost = {fee: 每笔成交的手续费（元）, tax: 卖出印花税（万分之几）}；不传就不扣费。
     每一行成交收一次手续费，卖出的行再按成交额收印花税；开仓那行的费用按股数摊到平掉它的各次平仓上。 */
  function pair(trades, shares, liveP, cost) {
    var n = function (v) { v = parseFloat(v); return isFinite(v) ? v : 0; };
    var legs = [], rows = [], qF = [], qR = [], realized = 0, unmatched = 0, cur = n(shares), realBase = 0, fees = 0;
    var fee = Math.max(n(cost && cost.fee), 0), rate = Math.max(n(cost && cost.tax), 0) / 10000;
    liveP = n(liveP);
    (trades || []).forEach(function (x, idx) {
      var p = n(x && x.price), q = n(x && x.shares), ty = x && x.type;
      if (p <= 0 || q <= 0 || ['fo', 'fc', 'ro', 'rc'].indexOf(ty) < 0) { rows.push(null); return; }
      if (ty === 'fo' || ty === 'rc') cur += q; else cur -= q;
      if (ty === 'fo' || ty === 'ro') {
        var lg = { kind: ty === 'fo' ? 'F' : 'R', p: p, q: q, rem: q, real: 0, float: null, idx: idx, cost: fee + (ty === 'ro' ? p * q * rate : 0) };
        fees += lg.cost;
        legs.push(lg); (ty === 'fo' ? qF : qR).push(lg);
        rows.push({ open: true, leg: lg });
        return;
      }
      var Q = ty === 'fc' ? qF : qR, left = q, got = 0, base = 0, cc = fee + (ty === 'fc' ? p * q * rate : 0), paid = cc;
      fees += cc;      /* base = 这次平掉的那部分，开仓时占用的资金 */
      while (left > 0 && Q.length) {
        var h = Q[0], u = Math.min(left, h.rem), oc = h.cost * u / h.q, v = (ty === 'fc' ? (p - h.p) * u : (h.p - p) * u) - oc - cc * u / q;
        paid += oc;
        h.real += v; got += v; base += h.p * u; h.rem -= u; left -= u;
        if (h.rem <= 0) Q.shift();
      }
      got -= cc * left / q;                                                 /* 没配上的那部分，这次成交的费用照样花了 */
      realized += got; realBase += base; unmatched += left;
      rows.push({ open: false, real: got, base: base, matched: q - left, left: left, cost: paid });
    });
    var unreal = 0, unrealBase = 0, costAll = fees;                     /* costAll = 已经花掉的费用 + 没平的单子现在平掉要花的费用 */
    legs.forEach(function (l) {
      if (l.rem > 0 && liveP > 0) {
        l.floatCost = l.cost * l.rem / l.q + fee + (l.kind === 'F' ? liveP * l.rem * rate : 0);      /* 已花的开仓费用 + 现在平掉要花的费用 */
        costAll += l.floatCost - l.cost * l.rem / l.q;
        l.float = (l.kind === 'F' ? (liveP - l.p) * l.rem : (l.p - liveP) * l.rem) - l.floatCost; unreal += l.float; l.floatBase = l.p * l.rem; unrealBase += l.floatBase; }
    });
    return { legs: legs, rows: rows, realized: realized, unreal: unreal, unmatched: unmatched, cur: cur, realBase: realBase, unrealBase: unrealBase, fees: fees, cost: costAll };
  }

  return { build: build, count: count, pair: pair, NEAR_STOP: NEAR_STOP, NEAR_BUDGET: NEAR_BUDGET, NEAR_LIMIT: NEAR_LIMIT };
});
