/* 行情自动刷新的节奏：什么时候刷、隔多久刷、什么时候停。纯函数，页面（index.html）和测试（tests/refresh.test.js）共用。

   依据（2026-11-26 在服务器上实测）：腾讯、新浪两个源的行情都是约 3 秒更新一次，没有官方限流规则、响应头里也没有限流字段；
   腾讯连续每秒 6 次、新浪每秒 1 次都没被拦。这里取更稳妥的 5 秒一次：比数据更新慢一点，上游压力很小
   （加上后端 2 秒缓存，每只股票对上游最多约每 2 秒一次，和有几个页面开着无关）。

   nextDelay(state) → 距离下一次刷新的毫秒数；null = 不再自动刷新（交给手动按钮 / 切回页面 / 切换股票时再取）
     state = { auto, hidden, authLost, status, errCount, quote:{is_today, closed} | null, cn:{day, min} }
       status      'idle' | 'loading' | 'ok' | 'error' | 'unsupported'
       cn          北京时间：day 0=周日…6=周六，min=当天第几分钟（9:15 = 555）
*/
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.T0Refresh = factory();
})(typeof self !== 'undefined' ? self : this, function () {
  var TRADING_MS = 5000;                       // 交易时段：5 秒一次
  var LUNCH_MS = 15000;                        // 午休：行情不动，放慢，只为 13:00 开盘能及时接上
  var WAIT_OPEN_MS = 30000;                    // 还没开盘（拿到的是上个交易日的行情）：30 秒一次，等开盘
  var BACKOFF = [10000, 20000, 40000, 60000];  // 取行情失败：越失败越慢，别在对方限流时越刷越猛
  var OPEN_AM = 9 * 60 + 15, END_AM = 11 * 60 + 30, OPEN_PM = 13 * 60, CLOSE = 15 * 60;
  var GIVE_UP = 15 * 60 + 15;                  // 15:15 了还没等到"已收盘"（比如整天停牌）：不再刷

  var DAYS = { Sun: 0, Mon: 1, Tue: 2, Wed: 3, Thu: 4, Fri: 5, Sat: 6 };

  /** 北京时间的 星期几 + 当天第几分钟（和浏览器所在时区无关）。 */
  function cnClock(d) {
    var parts = new Intl.DateTimeFormat('en-US', { timeZone: 'Asia/Shanghai', weekday: 'short', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }).formatToParts(d);
    var o = {};
    parts.forEach(function (p) { o[p.type] = p.value; });
    return { day: DAYS[o.weekday], min: (parseInt(o.hour, 10) % 24) * 60 + parseInt(o.minute, 10) };
  }

  function nextDelay(s) {
    if (!s.auto || s.hidden || s.authLost) return null;            // 关了自动刷新 / 页面在后台 / 登录失效（再请求只会被拒绝、还会触发登录失败锁定）
    if (s.status === 'unsupported') return null;
    if (s.status === 'error') return BACKOFF[Math.min(Math.max((s.errCount || 1) - 1, 0), BACKOFF.length - 1)];
    var q = s.quote;
    if (!q) return null;
    if (q.closed) return null;                                      // 已收盘：价格不会再变
    var m = s.cn.min, weekday = s.cn.day >= 1 && s.cn.day <= 5;
    if (q.is_today) {
      if (m >= GIVE_UP) return null;
      if ((m >= OPEN_AM && m < END_AM) || (m >= OPEN_PM && m < GIVE_UP)) return TRADING_MS;
      if (m >= END_AM && m < OPEN_PM) return LUNCH_MS;
      return WAIT_OPEN_MS;                                          // 9:15 之前就有今天的行情（极少见）：先慢慢等
    }
    // 拿到的不是今天的行情：还没开盘，或者今天休市
    if (weekday && m < CLOSE) return WAIT_OPEN_MS;                  // 工作日收盘前：等开盘
    return null;                                                    // 周末/节假日，或收盘后仍没有今天的行情：不再刷
  }

  /** 给页面显示的一句话：现在是什么刷新状态。d 是 nextDelay 的结果。 */
  function label(s, d) {
    if (!s.auto) return '自动刷新已关闭';
    if (s.authLost) return '登录已失效，已停止自动刷新（刷新页面重新登录）';
    if (s.hidden) return '页面在后台，已暂停自动刷新';
    if (s.status === 'unsupported') return '这只股票不支持自动取价';
    if (s.status === 'error') return d != null ? '取行情失败，' + Math.round(d / 1000) + ' 秒后自动重试' : '';
    if (d == null) return s.quote && s.quote.closed ? '已收盘，不再自动刷新' : '现在不是交易时段，已停止自动刷新';
    return '每 ' + Math.round(d / 1000) + ' 秒自动刷新' + (d === LUNCH_MS ? '（午休，放慢）' : d === WAIT_OPEN_MS ? '（等开盘）' : '');
  }

  return { nextDelay: nextDelay, label: label, cnClock: cnClock, TRADING_MS: TRADING_MS, LUNCH_MS: LUNCH_MS, WAIT_OPEN_MS: WAIT_OPEN_MS, BACKOFF: BACKOFF };
});
