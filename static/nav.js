/* 左侧菜单：被每个页面引用，自己把页面内容包进"左菜单 + 右内容"的布局里。
   现在五项：做T助手、K线指标、复盘记录、我的持仓、股票管理；管理员多一项「用户管理」（有待审批的申请时带数字角标），普通用户看不到。以后加页面，在 ITEMS 里加一项（图标用 24x24 的线条 svg 路径）即可。
   另外两件事：①页面里任何 api/ 请求收到 401（会话过期、被退出、密码被改）就自动跳到登录页，登录后回到原页面；
   ②账号入口是一个带头像的按钮（电脑上在菜单底部，手机上在顶部横条最右边），点一下弹出小菜单：个人信息、修改密码、退出登录。 */
var T0_FETCH = window.fetch;                      // 先留一份原始的 fetch：退出登录用它，不会被下面的 401 拦截误伤
(function () {
  if (!window.fetch || window.fetch.__t0) return;
  var going = false;
  function goLogin() {
    if (going) return;
    going = true;
    var seg = location.pathname.split('/').pop();
    var nxt = /^[a-z]+\.html$/.test(seg) ? seg + location.search : '';
    location.replace('login.html' + (nxt ? '?next=' + encodeURIComponent(nxt) : ''));
  }
  window.fetch = function (input) {
    return T0_FETCH.apply(this, arguments).then(function (r) {
      var url = typeof input === 'string' ? input : (input && input.url) || '';
      if (r.status === 401 && /(^|\/)api\//.test(url) && !/api\/(login|logout)/.test(url)) goLogin();
      return r;
    });
  };
  window.fetch.__t0 = true;

  // 退出后点"后退"/从浏览器缓存恢复页面时，页面里的脚本不会重新跑：这里主动问一次服务器，没登录就去登录页
  window.addEventListener('pageshow', function (e) {
    var nav = performance.getEntriesByType && performance.getEntriesByType('navigation')[0];
    if (!(e.persisted || (nav && nav.type === 'back_forward'))) return;
    T0_FETCH('api/me', { credentials: 'same-origin', cache: 'no-store' })
      .then(function (r) { if (r.status === 401) goLogin(); })
      .catch(function () {});
  });
})();

(function () {
  var ICONS = {
    // 折线上升
    trend: '<polyline points="22 7 13.5 15.5 8.5 10.5 2 17"/><polyline points="16 7 22 7 22 13"/>',
    // 退出
    logout: '<path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/><polyline points="16 17 21 12 16 7"/><line x1="21" y1="12" x2="9" y2="12"/>',
    // K 线（两根蜡烛）
    candle: '<line x1="8" y1="3" x2="8" y2="21"/><rect x="5" y="7" width="6" height="9" rx="1"/><line x1="16" y1="5" x2="16" y2="19"/><rect x="13" y="9" width="6" height="6" rx="1"/>',
    // 柱状图
    bars: '<line x1="18" y1="20" x2="18" y2="10"/><line x1="12" y1="20" x2="12" y2="4"/><line x1="6" y1="20" x2="6" y2="14"/>',
    // 列表
    list: '<line x1="9" y1="6" x2="21" y2="6"/><line x1="9" y1="12" x2="21" y2="12"/><line x1="9" y1="18" x2="21" y2="18"/>' +
          '<circle cx="4" cy="6" r="1"/><circle cx="4" cy="12" r="1"/><circle cx="4" cy="18" r="1"/>',
    // 两个人
    // 钱包
    wallet: '<path d="M20 12V8H6a2 2 0 0 1 0-4h12v4"/><path d="M4 6v12a2 2 0 0 0 2 2h14v-4"/><path d="M18 12a2 2 0 0 0 0 4h4v-4z"/>',
    // 一个人
    user: '<path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2"/><circle cx="12" cy="7" r="4"/>',
    // 钥匙
    key: '<circle cx="7.5" cy="15.5" r="4.5"/><path d="M10.7 12.3 21 2"/><path d="M16 7l3 3"/><path d="M18.5 4.5l2 2"/>',
    spark: '<path d="M12 3l1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9z"/><path d="M19 15l.8 2.2L22 18l-2.2.8L19 21l-.8-2.2L16 18l2.2-.8z"/>',
    filter: '<path d="M3 5h18l-7 8v6l-4 2v-8z"/>',
    users: '<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/>'
  };

  var ITEMS = [
    { file: 'index.html', label: '做T助手', href: './', icon: 'trend' },
    { file: 'chart.html', label: 'K线指标', href: 'chart.html', icon: 'candle' },
    { file: 'swing.html', label: '短线筛选', html: '短线<i>筛选</i>', href: 'swing.html', icon: 'filter' },
    { file: 'journal.html', label: '复盘记录', href: 'journal.html', icon: 'bars' },
    { file: 'holdings.html', label: '我的持仓', html: '<i>我的</i>持仓', href: 'holdings.html', icon: 'wallet' },      // html：手机上藏掉「我的」，只留「持仓」
    { file: 'stocks.html', label: '股票管理', href: 'stocks.html', icon: 'list' }
  ];

  var css = [
    '.t0-shell{display:flex;min-height:100vh}',
    '.t0-nav{width:224px;flex:none;position:sticky;top:0;align-self:flex-start;height:100vh;padding:24px 14px 18px;',
    '  display:flex;flex-direction:column;gap:22px;background:var(--surface);border-right:1px solid var(--line)}',
    '.t0-brand{display:flex;align-items:center;gap:12px;padding:0 8px;text-decoration:none}',
    '.t0-logo{width:38px;height:38px;flex:none;border-radius:12px;display:grid;place-items:center;color:#fff;font-weight:800;font-size:18px;',
    '  background:linear-gradient(135deg,var(--accent),color-mix(in srgb,var(--accent) 50%,#06302e));',
    '  box-shadow:0 4px 12px color-mix(in srgb,var(--accent) 32%,transparent)}',
    '.t0-bt{display:flex;flex-direction:column;line-height:1.3;min-width:0}',
    '.t0-bt b{font-size:18px;font-weight:650;color:var(--ink)}',
    '.t0-bt span{font-size:12px;color:var(--ink2)}',
    '.t0-label{font-size:12px;color:var(--ink2);padding:0 12px;margin-bottom:-12px;letter-spacing:.06em}',
    '.t0-nav nav{display:flex;flex-direction:column;gap:4px}',
    '.t0-nav nav a{position:relative;display:flex;align-items:center;gap:12px;padding:11px 12px;border-radius:12px;',
    '  color:var(--ink2);text-decoration:none;font-size:14px;transition:background .15s,color .15s}',
    '.t0-nav nav a svg{width:20px;height:20px;flex:none;stroke:currentColor;fill:none;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round;transition:transform .15s}',
    '.t0-nav nav a:hover{background:var(--bg);color:var(--ink)}',
    '.t0-nav nav a:hover svg{transform:translateX(2px)}',
    '.t0-nav nav a.on{background:var(--accent-bg);color:var(--accent);font-weight:600}',
    '.t0-nav nav a.on::before{content:"";position:absolute;left:-14px;top:9px;bottom:9px;width:4px;border-radius:0 4px 4px 0;background:var(--accent)}',
    '.t0-nav nav a:focus-visible{outline:2px solid var(--accent);outline-offset:2px}',
    // 账号入口：头像 + 昵称 + 角色是一个按钮，点了弹出小菜单（个人信息 / 修改密码 / 退出登录）。电脑上在菜单底部、往上弹；手机上只剩头像、在右上角往下弹
    '.t0-acct{margin-top:auto;position:relative}',
    '.t0-acct[hidden]{display:none}',
    '.t0-who{width:100%;min-width:0;display:flex;align-items:center;gap:10px;padding:10px 12px;border:0;border-radius:14px;background:var(--bg);font:inherit;text-align:left;cursor:pointer;transition:background .15s}',
    '.t0-who:hover,.t0-who[aria-expanded="true"]{background:var(--accent-bg)}',
    '.t0-who:focus-visible{outline:2px solid var(--accent);outline-offset:2px}',
    '.t0-av{width:36px;height:36px;flex:none;border-radius:50%;display:grid;place-items:center;overflow:hidden;background:var(--accent-bg);color:var(--accent);font-weight:700}',
    '.t0-av img{width:100%;height:100%;object-fit:cover;display:block}',
    '.t0-wt{flex:1;display:flex;flex-direction:column;line-height:1.35;min-width:0}',
    '.t0-wt b{font-size:14px;font-weight:600;color:var(--ink);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}',
    '.t0-wt span{font-size:12px;color:var(--ink2);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}',
    '.t0-chev{flex:none;width:16px;height:16px;stroke:var(--ink2);fill:none;stroke-width:2;stroke-linecap:round;stroke-linejoin:round;transition:transform .15s}',
    '.t0-who[aria-expanded="true"] .t0-chev{transform:rotate(180deg)}',
    '.t0-menu{position:absolute;left:0;right:0;bottom:calc(100% + 8px);z-index:60;padding:6px;border:1px solid var(--line);border-radius:14px;background:var(--surface);',
    '  box-shadow:0 8px 28px rgba(30,32,36,.16)}',
    '.t0-menu[hidden]{display:none}',
    '.t0-mhead{display:none;padding:8px 10px 10px;margin-bottom:4px;border-bottom:1px solid var(--line);line-height:1.35}',
    '.t0-mhead b{display:block;font-size:14px;color:var(--ink);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}',
    '.t0-mhead span{display:block;font-size:12px;color:var(--ink2);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}',
    '.t0-menu a{display:flex;align-items:center;gap:10px;padding:10px;border-radius:10px;color:var(--ink);text-decoration:none;font-size:14px}',
    '.t0-menu a svg{width:18px;height:18px;flex:none;stroke:currentColor;fill:none;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round}',
    '.t0-menu a:hover,.t0-menu a:focus-visible{background:var(--bg);outline:none}',
    '.t0-menu a.on{color:var(--accent);font-weight:600}',
    '.t0-menu a.t0-danger{color:var(--bad,#b3362d)}',
    '.t0-nav nav a span i{font-style:normal}',
    '.t0-main{flex:1;min-width:0}',
    '@media (max-width:760px){',
    '  .t0-shell{flex-direction:column}',
    '  .t0-nav{position:static;width:auto;align-self:stretch;min-width:0;height:auto;flex-direction:row;align-items:center;gap:6px;padding:10px 10px;',
    '    border-right:0;border-bottom:1px solid var(--line)}',      // 这里不能写 overflow：会把头像的下拉菜单裁掉；万一菜单项排不下，由里面的 nav 自己横向滚动
    '  .t0-bt,.t0-label,.t0-wt,.t0-chev{display:none}',
    '  .t0-brand{padding:0}',
    '  .t0-logo{width:32px;height:32px;border-radius:10px;font-size:16px}',
    '  .t0-nav nav{flex-direction:row}',
    '  .t0-nav nav{gap:2px}',
    '  .t0-nav nav a{padding:9px 9px;gap:5px;font-size:14px;white-space:nowrap}',
    '  .t0-nav nav a svg{display:none}',   // 菜单项：手机上只留文字才放得下
    '  .t0-nav nav a.on::before{display:none}',
    '  .t0-nav nav a span i{display:none}',
    '  .t0-nav nav{flex:1;min-width:0;overflow-x:auto;scrollbar-width:none}',
    '  .t0-acct{margin:0 0 0 auto;flex:none}',
    '  .t0-who{width:auto;padding:3px;border-radius:50%;background:none}',
    '  .t0-av{width:34px;height:34px}',
    '  .t0-menu{left:auto;right:0;bottom:auto;top:calc(100% + 10px);width:200px}',
    '  .t0-mhead{display:block}',
    '}',
    '.t0-nav nav a .t0-badge{margin-left:auto;min-width:20px;height:20px;padding:0 6px;border-radius:10px;display:inline-grid;place-items:center;',
    '  font-size:12px;font-weight:700;line-height:1;background:var(--bad,#b3362d);color:#fff}',
    '.t0-nav nav a .t0-badge[hidden]{display:none}',
    '@media (max-width:760px){.t0-nav nav a .t0-badge{margin-left:4px}}'
  ].join('\n');

  function icon(name) {
    return '<svg viewBox="0 0 24 24" aria-hidden="true">' + (ICONS[name] || '') + '</svg>';
  }

  function build() {
    if (document.querySelector('.t0-shell')) return;
    var file = location.pathname.split('/').pop() || 'index.html';
    var st = document.createElement('style');
    st.textContent = css;
    document.head.appendChild(st);

    var aside = document.createElement('aside');
    aside.className = 't0-nav';
    aside.innerHTML =
      '<a class="t0-brand" href="./" aria-label="做T助手首页"><span class="t0-logo">T</span>' +
        '<span class="t0-bt"><b>做T助手</b><span>股票 · 日内做T</span></span></a>' +
      '<div class="t0-label">功能</div>' +
      '<nav aria-label="主菜单">' + ITEMS.map(function (it) {
        return '<a href="' + it.href + '"' + (it.file === file ? ' class="on" aria-current="page"' : '') + '>' + icon(it.icon) + '<span>' + (it.html || it.label.slice(0, -2) + '<i>' + it.label.slice(-2) + '</i>') + '</span></a>';      // 后两个字包一层：手机上藏掉，只留「做T / K线 / 复盘 / 股票」，一行才放得下
      }).join('') + '</nav>' +
      '<div class="t0-acct" id="t0acct" hidden>' +
        '<button class="t0-who" id="t0who" type="button" aria-haspopup="menu" aria-expanded="false" aria-controls="t0menu" title="账号菜单">' +
          '<span class="t0-av" id="t0av"></span><span class="t0-wt"><b id="t0name"></b><span id="t0role">已登录</span></span>' +
          '<svg class="t0-chev" viewBox="0 0 24 24" aria-hidden="true"><polyline points="6 15 12 9 18 15"/></svg></button>' +
        '<div class="t0-menu" id="t0menu" role="menu" hidden>' +
          '<div class="t0-mhead"><b id="t0name2"></b><span id="t0role2"></span></div>' +
          '<a role="menuitem" href="profile.html"' + (file === 'profile.html' ? ' class="on"' : '') + '>' + icon('user') + '个人信息</a>' +
          '<a role="menuitem" href="password.html"' + (file === 'password.html' ? ' class="on"' : '') + '>' + icon('key') + '修改密码</a>' +
          '<a role="menuitem" class="t0-danger" href="login.html" data-logout>' + icon('logout') + '退出登录</a>' +
        '</div></div>';

    var main = document.createElement('main');
    main.className = 't0-main';
    while (document.body.firstChild) main.appendChild(document.body.firstChild);

    var shell = document.createElement('div');
    shell.className = 't0-shell';
    shell.appendChild(aside);
    shell.appendChild(main);
    document.body.appendChild(shell);

    // 退出登录：服务器作废会话、清掉 Cookie，然后回到登录页；再进来必须重新登录
    function logout(e) {
      if (e) e.preventDefault();
      T0_FETCH('api/logout', { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' }, body: '{}' })
        .catch(function () {})
        .then(function () { location.replace('login.html'); });
    }
    document.querySelector('[data-logout]').addEventListener('click', logout);

    // 账号菜单：点头像开 / 关；点别处、按 Esc、点了里面的链接都关
    var who = document.getElementById('t0who'), menu = document.getElementById('t0menu');
    function setMenu(open) { menu.hidden = !open; who.setAttribute('aria-expanded', open ? 'true' : 'false'); }
    who.addEventListener('click', function (e) { e.stopPropagation(); setMenu(menu.hidden); });
    document.addEventListener('click', function (e) { if (!menu.hidden && !menu.contains(e.target)) setMenu(false); });
    document.addEventListener('keydown', function (e) { if (e.key === 'Escape' && !menu.hidden) { setMenu(false); who.focus(); } });

    // 底部显示当前登录账号（离线打开时没有接口，就不显示）；管理员在菜单里多一项「用户管理」，有待审批的申请就带数字角标
    // 第一次直接用服务器写在页面里的 window.T0_BOOT（省掉一次请求，菜单马上画出来）；之后页面主动调 refresh()（改了昵称/头像、审批了申请）才去问服务器
    var boot = window.T0_BOOT && window.T0_BOOT.user ? window.T0_BOOT : null;
    function refresh() {
      if (!/^https?:$/.test(location.protocol)) return;
      var first = boot;
      boot = null;
      (first ? Promise.resolve(first) : fetch('api/me', { credentials: 'same-origin' }).then(function (r) { return r.ok ? r.json() : null; }))
        .then(function (j) {
          if (!j || !j.user) return;
          var shown = j.nickname || j.user, av = document.getElementById('t0av');
          document.getElementById('t0name').textContent = shown;
          document.getElementById('t0name2').textContent = shown;
          if (j.avatar) av.innerHTML = '<img alt="" src="api/avatar?v=' + encodeURIComponent(j.avatar) + '">';
          else av.textContent = shown.charAt(0).toUpperCase();
          var roleText = (j.role === 'admin' ? '管理员' : '普通用户') + (j.nickname ? ' · ' + j.user : '');
          document.getElementById('t0role').textContent = roleText;
          document.getElementById('t0role2').textContent = roleText;
          document.getElementById('t0acct').hidden = false;
          if (j.role !== 'admin') return;
          if (!document.getElementById('t0chat')) {          // AI 助手：先只给管理员
            var c = document.createElement('a');
            c.id = 't0chat';
            c.href = 'chat.html';
            if (file === 'chat.html') { c.className = 'on'; c.setAttribute('aria-current', 'page'); }
            c.innerHTML = icon('spark') + '<span>AI<i> 助手</i></span>';
            aside.querySelector('nav').appendChild(c);
          }
          var a = document.getElementById('t0admin');
          if (!a) {
            a = document.createElement('a');
            a.id = 't0admin';
            a.href = 'users.html';
            if (file === 'users.html') { a.className = 'on'; a.setAttribute('aria-current', 'page'); }
            a.innerHTML = icon('users') + '<span>用户<i>管理</i></span><b class="t0-badge" id="t0badge" hidden></b>';
            var nav = aside.querySelector('nav');
            nav.appendChild(a);
          }
          var n = j.pending || 0, bd = document.getElementById('t0badge');
          bd.textContent = n > 99 ? '99+' : String(n);
          bd.hidden = !n;
          bd.setAttribute('aria-label', n ? '有 ' + n + ' 个申请等待审批' : '');
        })
        .catch(function () {});
    }
    window.T0Nav = { refresh: refresh };
    refresh();
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', build);
  else build();
})();
