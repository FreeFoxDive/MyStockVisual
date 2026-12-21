/**
 * Shared fetch helper: same-origin JSON + CSRF double-submit header.
 */
(function (global) {
  'use strict';

  // Invalidate already-open views on every successful login or logout, even
  // when the new account never opens the same page. This is not a credential.
  var authKey = 'visual.auth.version.v1';
  function authVersion() {
    try { return global.localStorage.getItem(authKey) || ''; }
    catch (e) { return ''; }
  }
  function notifyAuthChange() {
    var version = Date.now().toString(36) + '-' + Math.random().toString(36).slice(2);
    try { global.localStorage.setItem(authKey, version); } catch (e) { /* try the channel */ }
    try {
      var channel = new global.BroadcastChannel(authKey);
      channel.postMessage(version);
      channel.close();
    } catch (e) { /* optional */ }
    if (global.dispatchEvent) global.dispatchEvent(new Event('visual-auth-changed'));
  }
  function onAuthChange(callback) {
    var initial = authVersion();
    global.addEventListener('visual-auth-changed', callback);
    global.addEventListener('storage', function (e) {
      if (e.key === null || (e.key === authKey && e.newValue !== initial)) callback();
    });
    try {
      var channel = new global.BroadcastChannel(authKey);
      channel.onmessage = function (e) { if (e.data !== initial) callback(); };
    } catch (e) { /* storage events still work */ }
  }

  function getCookie(name) {
    try {
      var parts = (document.cookie || '').split(';');
      for (var i = 0; i < parts.length; i++) {
        var p = parts[i].trim();
        if (p.indexOf(name + '=') === 0) {
          return decodeURIComponent(p.substring(name.length + 1));
        }
      }
    } catch (e) { /* ignore */ }
    return '';
  }

  /**
   * @param {string} path
   * @param {RequestInit} [options]
   * @param {{ onUnauthorized?: function }} [hooks]
   */
  async function api(path, options, hooks) {
    options = options || {};
    hooks = hooks || {};
    var method = (options.method || 'GET').toUpperCase();
    var headers = Object.assign(
      { 'Content-Type': 'application/json' },
      options.headers || {}
    );
    if (method !== 'GET' && method !== 'HEAD') {
      var csrf = getCookie('csrf_token');
      if (csrf) headers['X-CSRF-Token'] = csrf;
    }
    var opts = Object.assign({ credentials: 'same-origin' }, options, { headers: headers });
    var res = await fetch(path, opts);
    if (res.ok && method === 'POST' && (path === '/api/auth/login' || path === '/api/auth/logout')) {
      notifyAuthChange();
    }
    var data = null;
    try { data = await res.json(); } catch (e) { /* empty */ }
    if (res.status === 401 && typeof hooks.onUnauthorized === 'function') {
      hooks.onUnauthorized();
    }
    if (!res.ok) {
      throw new Error((data && data.error) || ('请求失败 (' + res.status + ')'));
    }
    return data;
  }

  global.VisualApi = { getCookie: getCookie, api: api, authVersion: authVersion, onAuthChange: onAuthChange };
})(typeof window !== 'undefined' ? window : this);
