/**
 * shared/api-token.js
 * 状態変更 API 用の共有トークン解決と fetch ラッパー (Issue #46)
 *
 * 解決順:
 *   1. localStorage の保存値（iPad で初回に手入力したトークン等）
 *   2. localhost で開いている場合のみ /api/auth/token から自動取得して保存
 * LAN 上のページでは自動取得できないため、操作ページの設定欄から入力する。
 */
(function () {
  const STORAGE_KEY = 'widgetApiToken';
  let cached = null;
  let inflight = null;

  function isLocalHostName() {
    return ['localhost', '127.0.0.1', '[::1]'].includes(location.hostname);
  }

  function readStored() {
    try { return localStorage.getItem(STORAGE_KEY) || ''; } catch (e) { return ''; }
  }

  async function fetchFreshLocalToken() {
    if (!isLocalHostName()) return '';
    try {
      const res = await fetch('/api/auth/token', { cache: 'no-store' });
      if (res.ok) {
        const data = await res.json();
        if (data && data.api_token) {
          cached = data.api_token;
          try { localStorage.setItem(STORAGE_KEY, cached); } catch (e) {}
          return cached;
        }
      }
    } catch (e) {}
    return '';
  }

  async function resolveToken() {
    const stored = readStored();
    if (stored) { cached = stored; return cached; }
    if (isLocalHostName()) {
      const fresh = await fetchFreshLocalToken();
      if (fresh) return fresh;
    }
    cached = '';
    return cached;
  }

  window.getWidgetApiToken = function () {
    if (cached !== null) return Promise.resolve(cached);
    if (!inflight) inflight = resolveToken();
    return inflight;
  };

  window.getCachedWidgetApiToken = function () {
    if (cached !== null) return cached;
    return readStored();
  };

  window.setWidgetApiToken = function (token) {
    cached = token || '';
    inflight = null;
    try {
      if (token) localStorage.setItem(STORAGE_KEY, token);
      else localStorage.removeItem(STORAGE_KEY);
    } catch (e) {}
  };

  window.refreshWidgetApiToken = async function () {
    if (!isLocalHostName()) {
      return window.getCachedWidgetApiToken();
    }
    cached = null;
    inflight = null;
    try { localStorage.removeItem(STORAGE_KEY); } catch (e) {}
    const fresh = await fetchFreshLocalToken();
    cached = fresh || '';
    return cached;
  };

  function isAllowedTokenOrigin(url) {
    let parsed;
    try {
      parsed = new URL(url, location.href);
    } catch (e) {
      return false;
    }
    if (location.protocol === 'http:' || location.protocol === 'https:') {
      return parsed.origin === location.origin;
    }
    return false;
  }

  window.authFetch = async function (url, options) {
    const opts = Object.assign({}, options || {});
    const allowedOrigin = isAllowedTokenOrigin(url);
    let sentToken = '';
    if (allowedOrigin) {
      sentToken = await window.getWidgetApiToken();
      if (sentToken) {
        opts.headers = Object.assign({}, opts.headers || {}, { 'X-Widget-Token': sentToken });
      }
    }
    const res = await fetch(url, opts);
    if (res && res.status === 401 && allowedOrigin && isLocalHostName()) {
      const refreshed = await window.refreshWidgetApiToken();
      if (refreshed && refreshed !== sentToken) {
        const retryOpts = Object.assign({}, options || {});
        retryOpts.headers = Object.assign({}, retryOpts.headers || {}, { 'X-Widget-Token': refreshed });
        return fetch(url, retryOpts);
      }
    }
    return res;
  };
})();
