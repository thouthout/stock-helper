/* 登录后跳回哪里：只允许同目录下的 xxx.html（可带查询参数），其他一律回首页——防止被人构造 ?next=https://坏站 把你带走。
   纯函数：登录页（login.html）和测试（tests/loginnext.test.js）共用。 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.T0Login = factory();
})(typeof self !== 'undefined' ? self : this, function () {
  var OK = /^[a-z]+\.html(\?[A-Za-z0-9%=&._-]*)?$/;
  function safeNext(raw) {
    return typeof raw === 'string' && OK.test(raw) ? raw : './';
  }
  return { safeNext: safeNext };
});
