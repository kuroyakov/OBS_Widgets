/**
 * content.js (Isolated World)
 * 音声認識字幕ちゃん (https://sayonari.github.io/jimakuChan/v2/ 等) 上で動作するコンテンツスクリプト。
 * - page_bridge.js (MAIN world) をページ開始時に注入し、翻訳リクエスト・言語切替・確定発話のみを中継
 * - サーバーへの HTTP 通信は background.js (MV3 Service Worker) 経由で X-Widget-Token を付与して実行
 * - OBS WebSocket (ws://localhost:<obs_ws_port>) ブリッジを Isolated World 内で維持し、obs_password / api_token をページへ露出させない
 * - 【重要】字幕ちゃんの音声認識セッションをリセットさせないよう、実際に翻訳言語が変化した瞬間だけ DOM 変更イベントを送出する
 */
(() => {
  'use strict';

  // 子フレーム（音声認識用の内部iframe等）では一切のポーリングやDOM書き換えを行わない（音声認識リセット防止）
  if (window !== window.top) {
    return;
  }

  const DEFAULT_OBS_WS_PORT = 4455;
  const OBS_WS_AUTH_FAILED_CLOSE_CODE = 4009;
  const FIVE_MIN_MS = 5 * 60 * 1000;
  const ALLOWED_ORIGINS = new Set([
    'https://sayonari.github.io',
    'https://www.sayonari.com'
  ]);

  function updateAuthErrorHintForResponse(method, path, res) {
    const isUnauthenticatedRoute = method === 'GET' && path === '/api/subtitle/lang';
    if (isUnauthenticatedRoute || !res) {
      return;
    }
    const prevHint = authErrorHint;
    if (res.ok) {
      const isTokenVerifiedPost =
        method === 'POST' &&
        (path === '/api/subtitle/lang' || path === '/api/voice-command/utterance');
      const isRedactedObsConfig =
        method === 'GET' &&
        path === '/api/config' &&
        Boolean(res.data && res.data.obs_password === '' && res.data.obs_password_configured === true);
      const isTokenVerifiedConfig =
        method === 'GET' &&
        path === '/api/config' &&
        Boolean(res.data && typeof res.data.obs_password === 'string' && res.data.obs_password.length > 0);
      if (isRedactedObsConfig) {
        authErrorHint = '要トークン設定';
      } else if (isTokenVerifiedPost || isTokenVerifiedConfig) {
        authErrorHint = '';
      }
    } else if (res.errorType === 'no_token' || res.errorType === 'unauthorized') {
      authErrorHint = '要トークン設定';
    } else if (res.errorType === 'forbidden') {
      authErrorHint = '接続拒否403';
    }
    if (authErrorHint !== prevHint) {
      tickLocalCountdown();
    }
  }

  function bgRequest(method, path, bodyObj, options) {
    const shouldUpdateAuthHint = !(options && options.skipAuthHintUpdate);
    return new Promise((resolve) => {
      try {
        if (typeof chrome === 'undefined' || !chrome.runtime || !chrome.runtime.sendMessage) {
          resolve({ ok: false, status: 0, errorType: 'runtime_unavailable', data: null });
          return;
        }
        const payload = {
          type: 'OBS_WIDGETS_HTTP_REQUEST',
          method,
          path
        };
        if (bodyObj !== undefined) {
          payload.body = JSON.stringify(bodyObj);
        }
        chrome.runtime.sendMessage(payload, (response) => {
          if (chrome.runtime && chrome.runtime.lastError) {
            resolve({ ok: false, status: 0, errorType: 'runtime_error', data: null });
            return;
          }
          const resolved = response || { ok: false, status: 0, errorType: 'empty_response', data: null };
          if (shouldUpdateAuthHint) {
            updateAuthErrorHintForResponse(method, path, resolved);
          }
          resolve(resolved);
        });
      } catch (e) {
        resolve({ ok: false, status: 0, errorType: 'runtime_error', data: null });
      }
    });
  }

  // 1. page_bridge.js を親フレームにのみ注入
  function injectPageBridge() {
    try {
      const script = document.createElement('script');
      script.src = chrome.runtime.getURL('page_bridge.js');
      script.onload = () => script.remove();
      (document.head || document.documentElement).appendChild(script);
    } catch (e) {
      console.warn('jimakuChan bridge injection error:', e);
    }
  }
  injectPageBridge();

  const LANG_NAMES_JA = {
    'en': '英語', 'ko': '韓国語', 'zh-CN': '中国語', 'zh-TW': '台湾語', 'zh-HK': '香港語',
    'fr': 'フランス語', 'it': 'イタリア語', 'de': 'ドイツ語', 'es': 'スペイン語',
    'pt': 'ポルトガル語', 'ru': 'ロシア語', 'tr': 'トルコ語', 'sv': 'スウェーデン語',
    'pl': 'ポーランド語', 'uk': 'ウクライナ語', 'nl': 'オランダ語', 'id': 'インドネシア語',
    'vi': 'ベトナム語', 'th': 'タイ語', 'ar': 'アラビア語', 'hi': 'ヒンディー語', 'so': 'ソマリ語', 'el': 'ギリシャ語'
  };

  function normalizeLang(raw) {
    if (!raw) return 'en';
    const low = String(raw).trim().toLowerCase();
    if (low === 'ja' || low === 'jp' || low === 'auto' || low === 'unknown' || low === 'error') return 'en';
    if (low.startsWith('zh-tw') || low.startsWith('zh-hant')) return 'zh-TW';
    if (low.startsWith('zh-hk')) return 'zh-HK';
    if (low.startsWith('zh')) return 'zh-CN';
    const base = low.split('-')[0];
    return LANG_NAMES_JA[base] ? base : 'en';
  }

  // ローカル5分タイマー状態と「最後に字幕ちゃんへ適用した言語」の記録
  let localState = {
    lang: 'en',
    lastForeignCommentMs: 0
  };
  let lastAppliedLangToPage = 'en';
  let authErrorHint = '';
  let obsWsErrorHint = '';

  // 2. 右下ステータスバッジUI（クリックで手動英語リセットも可能）
  let badge = null;
  let dotEl = null;
  let textEl = null;

  function ensureBadgeMounted() {
    if (badge || !document.body) return;
    badge = document.createElement('div');
    badge.id = 'obs-widgets-jimaku-badge';
    badge.style.cssText = [
      'position: fixed',
      'bottom: 12px',
      'right: 12px',
      'z-index: 2147483647',
      'background: rgba(17, 18, 24, 0.92)',
      'border: 1.5px solid #a970ff',
      'border-radius: 999px',
      'padding: 6px 14px',
      'color: #f8fafc',
      'font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif',
      'font-size: 12px',
      'font-weight: 800',
      'display: flex',
      'align-items: center',
      'gap: 8px',
      'box-shadow: 0 6px 20px rgba(0, 0, 0, 0.65)',
      'cursor: pointer',
      'user-select: none',
      'transition: all 0.2s ease'
    ].join(';');
    badge.title = 'クリックで英語(デフォルト)に即時リセット';

    dotEl = document.createElement('span');
    dotEl.style.cssText = 'width: 8px; height: 8px; border-radius: 50%; background: #10b981; box-shadow: 0 0 6px #10b981; flex-shrink: 0;';

    textEl = document.createElement('span');
    textEl.textContent = '🌐 コメビュ連動: 英語 (EN / デフォルト)';

    badge.appendChild(dotEl);
    badge.appendChild(textEl);
    document.body.appendChild(badge);

    badge.addEventListener('click', async () => {
      localState.lang = 'en';
      localState.lastForeignCommentMs = 0;
      sendLangToPageIfChanged('en', { manualReset: true }, true);
      updateBadgeUI('en', 0);
      await bgRequest('POST', '/api/subtitle/lang', { lang: 'en', reset: true });
    });
  }

  function formatMmSs(totalSec) {
    const s = Math.max(0, Math.ceil(totalSec));
    const m = Math.floor(s / 60);
    const rem = s % 60;
    return `${m}:${String(rem).padStart(2, '0')}`;
  }

  // 実際に言語が変わった時（または手動リセット時）だけ page_bridge.js に通知を送る
  // ※毎秒のカウントダウンで change イベントを発火させると字幕ちゃんの音声認識がリセットされて止まるため
  function sendLangToPageIfChanged(langCode, stateInfo, force = false) {
    const norm = normalizeLang(langCode);
    if (!force && norm === lastAppliedLangToPage) {
      return;
    }
    lastAppliedLangToPage = norm;
    window.postMessage({
      type: 'OBS_WIDGETS_SET_JIMAKU_LANG',
      lang: norm,
      state: stateInfo
    }, window.location.origin);
  }

  function updateBadgeUI(langCode, remainingSec) {
    ensureBadgeMounted();
    if (!badge || !textEl || !dotEl) return;

    const cleanCode = langCode || 'en';
    const jaName = LANG_NAMES_JA[cleanCode] || LANG_NAMES_JA[cleanCode.split('-')[0]] || cleanCode.toUpperCase();
    const isSwitched = remainingSec > 0 && cleanCode.toLowerCase() !== 'en';
    const hint = authErrorHint || obsWsErrorHint;
    const suffix = hint ? ` (${hint})` : '';

    if (isSwitched) {
      badge.style.borderColor = '#38bdf8';
      badge.style.background = 'rgba(12, 45, 72, 0.94)';
      dotEl.style.background = '#38bdf8';
      dotEl.style.boxShadow = '0 0 8px #38bdf8';
      textEl.textContent = `🌐 自動翻訳切替中: ${jaName} (${cleanCode.toUpperCase()}) ⏱ ${formatMmSs(remainingSec)}${suffix}`;
    } else if (hint) {
      badge.style.borderColor = '#f59e0b';
      badge.style.background = 'rgba(17, 18, 24, 0.92)';
      dotEl.style.background = '#f59e0b';
      dotEl.style.boxShadow = '0 0 6px #f59e0b';
      textEl.textContent = `🌐 コメビュ連動: 英語 (EN)${suffix}`;
    } else {
      badge.style.borderColor = '#a970ff';
      badge.style.background = 'rgba(17, 18, 24, 0.92)';
      dotEl.style.background = '#10b981';
      dotEl.style.boxShadow = '0 0 6px #10b981';
      textEl.textContent = '🌐 コメビュ連動: 英語 (EN / デフォルト)';
    }
  }

  let cmdToast = null;
  let cmdToastTimer = null;

  function showVoiceCommandToast(summary, isOk) {
    try {
      ensureBadgeMounted();
      if (!document.body) return;
      if (!cmdToast) {
        cmdToast = document.createElement('div');
        cmdToast.id = 'obs-widgets-voice-cmd-toast';
        cmdToast.style.cssText = [
          'position: fixed',
          'bottom: 54px',
          'right: 12px',
          'z-index: 2147483647',
          'background: rgba(17, 18, 24, 0.94)',
          'border: 1.5px solid #38bdf8',
          'border-radius: 10px',
          'padding: 7px 14px',
          'color: #f8fafc',
          'font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif',
          'font-size: 12px',
          'font-weight: 700',
          'box-shadow: 0 6px 20px rgba(0, 0, 0, 0.65)',
          'pointer-events: none',
          'transition: opacity 0.25s ease',
          'opacity: 0'
        ].join(';');
        document.body.appendChild(cmdToast);
      }
      cmdToast.style.borderColor = isOk ? '#38bdf8' : '#f87171';
      cmdToast.textContent = summary;
      cmdToast.style.opacity = '1';
      if (cmdToastTimer) clearTimeout(cmdToastTimer);
      cmdToastTimer = setTimeout(() => {
        if (cmdToast) cmdToast.style.opacity = '0';
      }, 3500);
    } catch (e) {}
  }

  async function forwardUtteranceToVoiceCommand(text) {
    const res = await bgRequest('POST', '/api/voice-command/utterance', { text });
    if (!res.ok || !res.data) return;
    const data = res.data;
    if (data.executed && data.summary) {
      showVoiceCommandToast(data.summary, data.ok !== false);
    }
  }

  /* ========================================================
   * OBS WebSocket ブリッジ (Isolated World 内で完結、ページへ秘密を露出しない)
   * ======================================================== */
  const processedReqIds = new Set();
  let obsWsPort = DEFAULT_OBS_WS_PORT;
  let obsWsPass = '';
  let bridgeObsWs = null;
  let bridgeObsAuthenticated = false;
  let bridgeReconnectTimer = null;
  let obsConnectEpoch = 0;
  let lastObsConfigLogKey = '';
  let lastObsWsLogKey = '';

  function setObsWsErrorHint(nextHint) {
    if (obsWsErrorHint === nextHint) return;
    obsWsErrorHint = nextHint;
    tickLocalCountdown();
  }

  function logObsBridgeConfigWarn(key, message, meta) {
    if (lastObsConfigLogKey === key) return;
    lastObsConfigLogKey = key;
    if (typeof console !== 'undefined' && typeof console.warn === 'function') {
      console.warn(message, meta || {});
    }
  }

  function logObsBridgeWsWarn(key, message, meta) {
    if (lastObsWsLogKey === key) return;
    lastObsWsLogKey = key;
    if (typeof console !== 'undefined' && typeof console.warn === 'function') {
      console.warn(message, meta || {});
    }
  }

  function logObsBridgeInfo(message, meta) {
    if (typeof console !== 'undefined' && typeof console.info === 'function') {
      console.info(message, meta || {});
    }
  }

  function clearBridgeReconnectTimer() {
    if (bridgeReconnectTimer) {
      clearTimeout(bridgeReconnectTimer);
      bridgeReconnectTimer = null;
    }
  }

  function scheduleBridgeReconnect(delayMs = 5000) {
    clearBridgeReconnectTimer();
    bridgeReconnectTimer = setTimeout(connectDedicatedObsBridge, delayMs);
  }

  async function fetchObsConfigFromBackground(expectedEpoch) {
    const res = await bgRequest('GET', '/api/config', undefined, { skipAuthHintUpdate: true });
    if (expectedEpoch !== undefined && expectedEpoch !== obsConnectEpoch) {
      return false;
    }
    updateAuthErrorHintForResponse('GET', '/api/config', res);
    if (!res || !res.ok || !res.data || typeof res.data !== 'object') {
      const errorType = res && typeof res.errorType === 'string' ? res.errorType : 'unknown';
      const status = res && typeof res.status === 'number' ? res.status : 0;
      logObsBridgeConfigWarn(
        `config_fetch_failed:${errorType}:${status}`,
        '[jimakuChan OBS WS] /api/config fetch failed; keeping cached settings',
        { status, errorType }
      );
      return false;
    }

    const rawPass = res.data.obs_password;
    const passConfigured = res.data.obs_password_configured;
    const isRedactedConfig = rawPass === '' && passConfigured === true;
    if (isRedactedConfig) {
      logObsBridgeConfigWarn(
        'config_password_redacted',
        '[jimakuChan OBS WS] /api/config omitted obs_password (token missing or invalid); keeping cached settings',
        { port: obsWsPort }
      );
      return false;
    }

    let portValid = true;
    if (Object.prototype.hasOwnProperty.call(res.data, 'obs_ws_port') && res.data.obs_ws_port !== undefined) {
      const rawPort = res.data.obs_ws_port;
      if (typeof rawPort === 'number' && Number.isInteger(rawPort) && rawPort >= 1 && rawPort <= 65535) {
        obsWsPort = rawPort;
      } else {
        portValid = false;
        logObsBridgeConfigWarn(
          `invalid_port:${typeof rawPort}`,
          '[jimakuChan OBS WS] Invalid obs_ws_port received; keeping current port',
          { port: obsWsPort, receivedType: typeof rawPort }
        );
      }
    }

    if (typeof rawPass === 'string' && (rawPass.length > 0 || passConfigured === false)) {
      obsWsPass = rawPass;
    }

    if (portValid) {
      lastObsConfigLogKey = '';
    }
    return true;
  }

  function sendObsBroadcastCustomEvent(eventData) {
    if (!bridgeObsWs || !bridgeObsAuthenticated || bridgeObsWs.readyState !== WebSocket.OPEN) {
      return false;
    }
    try {
      bridgeObsWs.send(JSON.stringify({
        op: 6,
        d: {
          requestType: 'BroadcastCustomEvent',
          requestId: 'bridge-' + Date.now() + '-' + Math.random().toString(36).slice(2, 6),
          requestData: { eventData }
        }
      }));
      return true;
    } catch (e) {
      return false;
    }
  }

  function applyForeignLangEvent(langRaw, isReset) {
    if (isReset) {
      localState.lang = 'en';
      localState.lastForeignCommentMs = 0;
      sendLangToPageIfChanged('en', { reset: true }, true);
      updateBadgeUI('en', 0);
    } else {
      const norm = normalizeLang(langRaw);
      localState.lang = norm;
      localState.lastForeignCommentMs = Date.now();
      sendLangToPageIfChanged(norm, { remaining_sec: 300 });
      updateBadgeUI(norm, 300);
    }
  }

  function handleIncomingObsCustomEvent(ed) {
    if (!ed || typeof ed !== 'object') return;

    if (ed.realm === 'obs-subtitle-lang-v1' && ed.type === 'FOREIGN_COMMENT_LANG') {
      applyForeignLangEvent(ed.lang, Boolean(ed.reset));
      return;
    }

    if (ed.realm === 'obs-chrome-translate-v1' && ed.type === 'CHROME_TRANSLATE_REQ' && ed.reqId && ed.text) {
      if (processedReqIds.has(ed.reqId)) return;
      processedReqIds.add(ed.reqId);
      if (processedReqIds.size > 200) {
        const first = processedReqIds.values().next().value;
        processedReqIds.delete(first);
      }
      window.postMessage({
        type: 'OBS_WIDGETS_CHROME_TRANSLATE_REQ',
        reqId: ed.reqId,
        text: ed.text,
        hintLang: ed.hintLang || 'EN'
      }, window.location.origin);
    }
  }

  async function sha256Base64(inputStr) {
    const bytes = new TextEncoder().encode(inputStr);
    const digest = await window.crypto.subtle.digest('SHA-256', bytes);
    let binary = '';
    const arr = new Uint8Array(digest);
    for (let i = 0; i < arr.length; i++) {
      binary += String.fromCharCode(arr[i]);
    }
    return window.btoa(binary);
  }

  async function connectDedicatedObsBridge() {
    const myEpoch = ++obsConnectEpoch;
    clearBridgeReconnectTimer();

    if (bridgeObsWs) {
      const prevWs = bridgeObsWs;
      bridgeObsWs = null;
      bridgeObsAuthenticated = false;
      try { prevWs.close(); } catch (e) {}
    }

    await fetchObsConfigFromBackground(myEpoch);
    if (myEpoch !== obsConnectEpoch) {
      return;
    }

    const targetPort = obsWsPort;
    const targetUrl = `ws://localhost:${targetPort}`;
    const connectPassword = obsWsPass;

    try {
      const ws = new WebSocket(targetUrl);
      bridgeObsWs = ws;
      bridgeObsAuthenticated = false;

      ws.addEventListener('message', async (ev) => {
        if (bridgeObsWs !== ws || myEpoch !== obsConnectEpoch) return;
        try {
          const packet = JSON.parse(ev.data);
          if (!packet) return;

          if (packet.op === 0 && packet.d) {
            let authString = undefined;
            if (packet.d.authentication && packet.d.authentication.challenge && packet.d.authentication.salt) {
              try {
                const secret = await sha256Base64(connectPassword + packet.d.authentication.salt);
                authString = await sha256Base64(secret + packet.d.authentication.challenge);
              } catch (e) {
                logObsBridgeWsWarn(
                  `auth_hash_error:${targetPort}`,
                  '[jimakuChan OBS WS] Failed to compute authentication digest; closing socket to retry',
                  { port: targetPort }
                );
                if (bridgeObsWs === ws && myEpoch === obsConnectEpoch) {
                  try { ws.close(); } catch (closeErr) {}
                }
                return;
              }
              if (bridgeObsWs !== ws || myEpoch !== obsConnectEpoch || ws.readyState !== WebSocket.OPEN) {
                return;
              }
            }
            const identifyPayload = {
              op: 1,
              d: { rpcVersion: 1 }
            };
            if (authString) {
              identifyPayload.d.authentication = authString;
            }
            ws.send(JSON.stringify(identifyPayload));
          } else if (packet.op === 2) {
            bridgeObsAuthenticated = true;
            setObsWsErrorHint('');
            if (lastObsWsLogKey) {
              lastObsWsLogKey = '';
              logObsBridgeInfo('[jimakuChan OBS WS] Connected and authenticated', { port: targetPort });
            }
          } else if (packet.op === 5 && packet.d && packet.d.eventType === 'CustomEvent') {
            handleIncomingObsCustomEvent(packet.d.eventData);
          }
        } catch (e) {
          logObsBridgeWsWarn(
            `message_error:${targetPort}`,
            '[jimakuChan OBS WS] Failed to handle WebSocket message',
            { port: targetPort }
          );
        }
      });

      ws.addEventListener('close', (ev) => {
        if (bridgeObsWs !== ws || myEpoch !== obsConnectEpoch) return;
        bridgeObsWs = null;
        bridgeObsAuthenticated = false;
        const closeCode = ev && typeof ev.code === 'number' ? ev.code : 0;
        if (closeCode === OBS_WS_AUTH_FAILED_CLOSE_CODE) {
          obsWsPass = '';
          setObsWsErrorHint('OBS認証失敗');
          logObsBridgeWsWarn(
            `close:${closeCode}:${targetPort}`,
            '[jimakuChan OBS WS] Authentication failed (close code 4009); will refetch config and retry',
            { port: targetPort, code: closeCode }
          );
        } else {
          logObsBridgeWsWarn(
            `close:${closeCode}:${targetPort}`,
            '[jimakuChan OBS WS] Connection closed; will refetch config and retry',
            { port: targetPort, code: closeCode }
          );
        }
        scheduleBridgeReconnect(5000);
      });

      ws.addEventListener('error', () => {
        if (bridgeObsWs !== ws || myEpoch !== obsConnectEpoch) return;
        try { ws.close(); } catch (e) {}
      });
    } catch (e) {
      bridgeObsWs = null;
      bridgeObsAuthenticated = false;
      logObsBridgeWsWarn(
        `connect_error:${targetPort}`,
        '[jimakuChan OBS WS] Failed to open WebSocket connection; will retry',
        { port: targetPort }
      );
      scheduleBridgeReconnect(6000);
    }
  }

  if (typeof chrome !== 'undefined' && chrome.storage && chrome.storage.onChanged) {
    chrome.storage.onChanged.addListener((changes, areaName) => {
      if (areaName === 'local' && (changes.serverPort || changes.apiToken)) {
        obsWsPass = '';
        if (changes.serverPort) {
          obsWsPort = DEFAULT_OBS_WS_PORT;
        }
        lastObsConfigLogKey = '';
        lastObsWsLogKey = '';
        setObsWsErrorHint('');
        syncServerSubtitleLang();
        connectDedicatedObsBridge();
      }
    });
  }

  // 字幕ちゃん自身の初期化を一切邪魔しないよう、ページ読み込み完了後に OBS WS 接続を開始
  if (document.readyState === 'complete') {
    setTimeout(connectDedicatedObsBridge, 1500);
  } else {
    window.addEventListener('load', () => setTimeout(connectDedicatedObsBridge, 1500), { once: true });
  }

  // page_bridge.js (MAIN world) からのメッセージ受信
  window.addEventListener('message', (event) => {
    if (event.source !== window) return;
    if (!ALLOWED_ORIGINS.has(event.origin)) return;
    if (!event.data || typeof event.data !== 'object') return;
    if (typeof event.data.type !== 'string') return;

    if (event.data.type === 'OBS_WIDGETS_PAGE_BRIDGE_READY') {
      if (lastAppliedLangToPage !== 'en') {
        sendLangToPageIfChanged(lastAppliedLangToPage, { syncedOnReady: true }, true);
      }
      return;
    }
    if (event.data.type === 'OBS_WIDGETS_JIMAKU_UTTERANCE' && typeof event.data.text === 'string') {
      forwardUtteranceToVoiceCommand(event.data.text);
      return;
    }
    if (event.data.type === 'OBS_WIDGETS_CHROME_TRANSLATE_RES' && event.data.reqId) {
      sendObsBroadcastCustomEvent({
        realm: 'obs-chrome-translate-v1',
        type: 'CHROME_TRANSLATE_RES',
        reqId: event.data.reqId,
        ok: Boolean(event.data.ok),
        translated: event.data.translated,
        detectedLang: event.data.detectedLang,
        engine: event.data.engine,
        error: event.data.error
      });
    }
  });

  // 3. サーバー同期（5秒に1回のみ軽量チェック・言語が変化した時のみ反映）
  async function syncServerSubtitleLang() {
    const res = await bgRequest('GET', '/api/subtitle/lang');
    if (res.ok && res.data) {
      const data = res.data;
      const serverLang = normalizeLang(data.lang || 'en');
      const serverTsMs = Number(data.last_foreign_comment_ts || 0) * 1000;
      const remSec = Number(data.remaining_sec || 0);

      if (remSec > 0 && serverTsMs > 0) {
        localState.lang = serverLang;
        localState.lastForeignCommentMs = serverTsMs;
        sendLangToPageIfChanged(serverLang, data);
        updateBadgeUI(serverLang, remSec);
      } else if (localState.lastForeignCommentMs > 0 && serverTsMs === 0) {
        localState.lang = 'en';
        localState.lastForeignCommentMs = 0;
        sendLangToPageIfChanged('en', data, true);
        updateBadgeUI('en', 0);
      } else {
        updateBadgeUI('en', 0);
      }
    }
  }

  // 4. ローカルのカウントダウン表示＆5分経過判定（1秒ごと・バッジ表示のみ更新し、5分満了時のみ英語へ戻す）
  function tickLocalCountdown() {
    ensureBadgeMounted();
    if (localState.lastForeignCommentMs > 0) {
      const elapsedMs = Date.now() - localState.lastForeignCommentMs;
      if (elapsedMs >= FIVE_MIN_MS) {
        localState.lang = 'en';
        localState.lastForeignCommentMs = 0;
        sendLangToPageIfChanged('en', { reverted: true });
        updateBadgeUI('en', 0);
      } else {
        const remSec = (FIVE_MIN_MS - elapsedMs) / 1000;
        updateBadgeUI(localState.lang, remSec);
      }
    } else {
      updateBadgeUI('en', 0);
    }
  }

  setInterval(syncServerSubtitleLang, 5000);
  setInterval(tickLocalCountdown, 1000);
  // 初回起動時は字幕ちゃん自身の音声認識スタートを邪魔しないよう3秒待ってからステータス同期
  setTimeout(syncServerSubtitleLang, 3000);
})();
