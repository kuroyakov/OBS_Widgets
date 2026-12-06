/**
 * background.js (MV3 Service Worker)
 * 音声認識字幕ちゃん (content.js) からの依頼を受け、host_permissions を用いて
 * ローカル統合サーバー (http://localhost:<port>) へ X-Widget-Token 付き HTTP リクエストを代行する。
 */
(() => {
  'use strict';

  const DEFAULT_SERVER_PORT = 8080;
  const ALLOWED_SENDER_ORIGINS = new Set([
    'https://sayonari.github.io',
    'https://www.sayonari.com'
  ]);
  const ALLOWED_ROUTES = new Map([
    ['/api/subtitle/lang', new Set(['GET', 'POST'])],
    ['/api/voice-command/utterance', new Set(['POST'])],
    ['/api/config', new Set(['GET'])]
  ]);

  function normalizePort(raw) {
    const n = Number(raw);
    return (Number.isInteger(n) && n >= 1 && n <= 65535) ? n : DEFAULT_SERVER_PORT;
  }

  function loadSettings() {
    return new Promise((resolve) => {
      chrome.storage.local.get({ serverPort: DEFAULT_SERVER_PORT, apiToken: '' }, (items) => {
        if (chrome.runtime && chrome.runtime.lastError) {
          resolve({ serverPort: DEFAULT_SERVER_PORT, apiToken: '' });
          return;
        }
        resolve({
          serverPort: normalizePort(items && items.serverPort),
          apiToken: typeof (items && items.apiToken) === 'string' ? items.apiToken.trim() : ''
        });
      });
    });
  }

  function isAllowedSender(sender) {
    if (!sender || !sender.tab) return false;
    const rawUrl = sender.url || (sender.tab && sender.tab.url) || '';
    try {
      const origin = new URL(rawUrl).origin;
      return ALLOWED_SENDER_ORIGINS.has(origin);
    } catch (e) {
      return false;
    }
  }

  async function handleHttpRequest(msg) {
    const method = typeof msg.method === 'string' ? msg.method.toUpperCase() : '';
    const path = typeof msg.path === 'string' ? msg.path : '';
    const allowedMethods = ALLOWED_ROUTES.get(path);
    if (!allowedMethods || !allowedMethods.has(method)) {
      return { ok: false, status: 400, errorType: 'invalid_route', data: null };
    }

    const { serverPort, apiToken } = await loadSettings();
    const requiresToken = !(method === 'GET' && path === '/api/subtitle/lang');
    if (requiresToken && !apiToken) {
      return { ok: false, status: 0, errorType: 'no_token', data: null };
    }

    const url = `http://localhost:${serverPort}${path}`;
    const headers = {};
    if (apiToken) {
      headers['X-Widget-Token'] = apiToken;
    }
    const fetchOpts = {
      method,
      headers,
      cache: 'no-store'
    };
    if (method === 'POST' && typeof msg.body === 'string') {
      headers['Content-Type'] = 'application/json';
      fetchOpts.body = msg.body;
    }

    try {
      const res = await fetch(url, fetchOpts);
      if (res.status === 401) {
        return { ok: false, status: 401, errorType: 'unauthorized', data: null };
      }
      if (res.status === 403) {
        return { ok: false, status: 403, errorType: 'forbidden', data: null };
      }
      if (!res.ok) {
        return { ok: false, status: res.status, errorType: 'http_error', data: null };
      }
      let data = null;
      try {
        data = await res.json();
      } catch (e) {
        return { ok: false, status: res.status, errorType: 'invalid_json', data: null };
      }
      return { ok: true, status: res.status, errorType: null, data };
    } catch (e) {
      return { ok: false, status: 0, errorType: 'network_error', data: null };
    }
  }

  chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
    if (!isAllowedSender(sender)) {
      return false;
    }
    if (!message || typeof message !== 'object') {
      return false;
    }
    if (message.type === 'OBS_WIDGETS_HTTP_REQUEST') {
      handleHttpRequest(message)
        .then((result) => sendResponse(result))
        .catch(() => sendResponse({ ok: false, status: 0, errorType: 'network_error', data: null }));
      return true;
    }
    return false;
  });
})();
