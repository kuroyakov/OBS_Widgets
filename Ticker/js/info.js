/**
 * Ticker 表示メインスクリプト (Ticker/js/info.js)
 * - OBS WebSocket 経由の CustomEvent (UPDATE_TICKER) 受信 (shared/obs-client.js 使用)
 * - シーン切替連動 (CurrentProgramSceneChanged) による定型文自動反映
 * - BroadcastChannel / localStorage / HTTP API (/api/config) による多重同期
 */
(() => {
  'use strict';

  const env = window.OBSWidgetsEnv || {};
  const DEFAULT_ADDRS = env.OBS_FALLBACK_ADDRESSES || ['ws://127.0.0.1:4455', 'ws://localhost:4455'];

  const LIVE_SCENE_KEYS = ['liveMain', 'liveChat', 'live3', 'live4', 'live5'];
  const PUBLIC_SCENE_KEYS = [
    'starting',
    'liveMain',
    'liveChat',
    'live3',
    'live4',
    'live5',
    'intermission',
    'ending',
  ];
  const DEFAULT_SCENE_NAMES = {
    starting: 'Starting',
    liveMain: 'Live Main',
    liveChat: 'Live Chat',
    live3: '',
    live4: '',
    live5: '',
    intermission: '',
    ending: 'Ending',
  };

  const CONFIG = {
    speedPxPerSec: 80,
    storageKey: 'stream_ticker_message_v1',
    speedKey: 'stream_ticker_speed_v1',
    presetsKey: 'stream_ticker_presets_v2',
    channelName: 'stream_ticker_broadcast_v1',
    wsAddresses: DEFAULT_ADDRS,
    wsPassword: env.OBS_DEFAULT_PASSWORD || '',

    // シーン別デフォルト定型文
    defaultPresets: [
      { label: '開始挨拶', msg: 'ただいま配信開始準備中です。しばらくおまちください。' },
      { label: '通常挨拶', msg: '配信へのご参加ありがとうございます！コメントやフォローはお気軽にどうぞ✨' },
      { label: '離席中',   msg: 'ただいま少し離席中です。すぐに戻りますので少々お待ちください☕' },
      { label: '配信終了', msg: '本日の配信は終了しました。ご視聴ありがとうございました！次回もお楽しみに👋' }
    ],
    defaultText: '配信へのご参加ありがとうございます！コメントやフォローはお気軽にどうぞ✨'
  };

  function isPlainObject(val) {
    return Boolean(val) && typeof val === 'object' && !Array.isArray(val);
  }

  // env-config.local.js で明示定義されたシーン名キーは /api/config より常に優先維持する (Issue #187)
  const explicitLocalSceneNames = {};
  if (
    typeof window !== 'undefined' &&
    isPlainObject(window.OBS_LOCAL_ENV) &&
    isPlainObject(window.OBS_LOCAL_ENV.OBS_SCENE_NAMES)
  ) {
    for (const key of PUBLIC_SCENE_KEYS) {
      if (
        Object.prototype.hasOwnProperty.call(window.OBS_LOCAL_ENV.OBS_SCENE_NAMES, key) &&
        typeof window.OBS_LOCAL_ENV.OBS_SCENE_NAMES[key] === 'string'
      ) {
        explicitLocalSceneNames[key] = window.OBS_LOCAL_ENV.OBS_SCENE_NAMES[key].trim();
      }
    }
  }

  const sceneNames = Object.assign({}, DEFAULT_SCENE_NAMES);
  if (isPlainObject(env.OBS_SCENE_NAMES)) {
    for (const key of PUBLIC_SCENE_KEYS) {
      if (
        Object.prototype.hasOwnProperty.call(env.OBS_SCENE_NAMES, key) &&
        typeof env.OBS_SCENE_NAMES[key] === 'string'
      ) {
        sceneNames[key] = env.OBS_SCENE_NAMES[key].trim();
      }
    }
  }
  for (const key of Object.keys(explicitLocalSceneNames)) {
    sceneNames[key] = explicitLocalSceneNames[key];
  }

  let serverSceneMap = null;
  let cachedPresets = null;
  let tickerTextEpoch = 0;
  let pendingSceneSaves = 0;
  let hasSyncedConfigFromPoll = false;

  const track = document.getElementById('ticker-track');
  const originalItem = document.getElementById('ticker-item');
  let currentClone = null;

  // 状態復元
  let currentText = localStorage.getItem(CONFIG.storageKey) || CONFIG.defaultText;
  let currentSpeed = parseInt(localStorage.getItem(CONFIG.speedKey), 10) || CONFIG.speedPxPerSec;

  function applySceneNamesFromServer(incomingMap) {
    if (!isPlainObject(incomingMap)) return;
    for (const key of PUBLIC_SCENE_KEYS) {
      if (Object.prototype.hasOwnProperty.call(explicitLocalSceneNames, key)) {
        sceneNames[key] = explicitLocalSceneNames[key];
      } else if (
        Object.prototype.hasOwnProperty.call(incomingMap, key) &&
        typeof incomingMap[key] === 'string'
      ) {
        sceneNames[key] = incomingMap[key].trim();
      } else {
        sceneNames[key] = DEFAULT_SCENE_NAMES[key];
      }
    }
  }

  function applySceneConfigFromServer(data) {
    if (!isPlainObject(data)) return false;
    let applied = false;
    if (isPlainObject(data.obs_scene_names)) {
      applySceneNamesFromServer(data.obs_scene_names);
      applied = true;
    }
    if (Object.prototype.hasOwnProperty.call(data, 'ticker_scene_map')) {
      if (data.ticker_scene_map === null) {
        serverSceneMap = null;
        applied = true;
      } else if (isPlainObject(data.ticker_scene_map)) {
        serverSceneMap = data.ticker_scene_map;
        applied = true;
      }
    }
    if (Array.isArray(data.ticker_presets) && data.ticker_presets.length > 0) {
      cachedPresets = data.ticker_presets;
      applied = true;
      try {
        localStorage.setItem(CONFIG.presetsKey, JSON.stringify(data.ticker_presets));
      } catch (_) {}
    }
    return applied;
  }

  // 保存されている定型文プリセットを取得（1〜20件対応。編集済みの場合はそれを反映）
  function getPresets() {
    if (Array.isArray(cachedPresets) && cachedPresets.length > 0) {
      return cachedPresets;
    }
    try {
      const raw = localStorage.getItem(CONFIG.presetsKey);
      if (raw) {
        const parsed = JSON.parse(raw);
        if (Array.isArray(parsed) && parsed.length > 0) {
          cachedPresets = parsed;
          return parsed;
        }
      }
    } catch (e) {}
    return CONFIG.defaultPresets;
  }

  function resolveEffectiveSceneMap(presets) {
    const count = Array.isArray(presets) ? presets.length : 0;
    const validIdx = (v) => (typeof v === 'number' && Number.isInteger(v) && v >= 0 && v < count ? v : null);

    if (isPlainObject(serverSceneMap)) {
      const rawLive = (Array.isArray(serverSceneMap.live) && serverSceneMap.live.length >= 1)
        ? serverSceneMap.live.slice(0, 5)
        : [1, 1];
      return {
        starting: validIdx(serverSceneMap.starting),
        live: rawLive.map(validIdx),
        intermission: validIdx(serverSceneMap.intermission),
        ending: validIdx(serverSceneMap.ending),
      };
    }

    // ticker_scene_map 未設定時の互換解決: Starting=0, Live 1/2=1, Intermission=null, Ending=3
    let liveCount = 2;
    for (let i = 2; i < LIVE_SCENE_KEYS.length; i += 1) {
      if (typeof sceneNames[LIVE_SCENE_KEYS[i]] === 'string' && sceneNames[LIVE_SCENE_KEYS[i]].trim() !== '') {
        liveCount = i + 1;
      }
    }
    const live = [];
    for (let i = 0; i < liveCount; i += 1) {
      live.push(i < 2 ? validIdx(1) : null);
    }
    return {
      starting: validIdx(0),
      live,
      intermission: null,
      ending: validIdx(3),
    };
  }

  // シーン名に対応するティッカー定型文を返す（決定的な先勝ち照合: starting -> live[0..N-1] -> intermission -> ending）
  function getTextForScene(sceneName) {
    if (typeof sceneName !== 'string') return null;
    const target = sceneName.trim();
    if (!target) return null;

    const presets = getPresets();
    const map = resolveEffectiveSceneMap(presets);
    const slots = [{ key: 'starting', idx: map.starting }];
    for (let i = 0; i < map.live.length && i < LIVE_SCENE_KEYS.length; i += 1) {
      slots.push({ key: LIVE_SCENE_KEYS[i], idx: map.live[i] });
    }
    slots.push({ key: 'intermission', idx: map.intermission });
    slots.push({ key: 'ending', idx: map.ending });

    for (const slot of slots) {
      const slotScene = typeof sceneNames[slot.key] === 'string' ? sceneNames[slot.key].trim() : '';
      if (!slotScene) continue;
      if (slotScene === target) {
        if (slot.idx === null || slot.idx === undefined) return null;
        const preset = presets[slot.idx];
        const msg = preset && typeof preset.msg === 'string' ? preset.msg.trim() : '';
        return msg || null;
      }
    }
    return null;
  }

  // 表示更新
  function updateTicker(text) {
    if (!text || text === currentText && originalItem.textContent.trim() !== '') return;
    currentText = text;
    try {
      localStorage.setItem(CONFIG.storageKey, text);
    } catch (e) {}

    originalItem.innerHTML = '';
    originalItem.appendChild(document.createTextNode(text + ' '));
    const sep = document.createElement('span');
    sep.className = 'ticker-separator';
    sep.textContent = '◆';
    originalItem.appendChild(sep);

    if (currentClone) currentClone.remove();
    currentClone = originalItem.cloneNode(true);
    currentClone.removeAttribute('id');
    currentClone.setAttribute('aria-hidden', 'true');
    track.appendChild(currentClone);

    applyConstantSpeed();
  }

  function applyConstantSpeed() {
    track.style.animation = 'none';
    track.offsetHeight; // reflow

    const distancePx = originalItem.offsetWidth;
    const speed = Math.max(10, currentSpeed);
    const durationSec = distancePx / speed;

    track.style.animation = '';
    track.style.animationDuration = `${durationSec}s`;
  }

  // シーン由来の文面はサーバーの current_ticker にも保存する (Issue #180)。
  // 保存しないと 3 秒ポーリング (syncServerTicker) がサーバー値 (旧文面) で
  // 表示を巻き戻してしまう。シーン→文面の対応付けは Ticker 側に一元化し、
  // quick-dock 側には持たせない (quick-dock は離席トグルの保存のみ担当)。
  function saveTickerToServer(text) {
    try {
      const doFetch = (typeof window.authFetch === 'function') ? window.authFetch : fetch;
      pendingSceneSaves += 1;
      Promise.resolve(
        doFetch('/api/twitch/save-config', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ current_ticker: text, ticker_speed: currentSpeed })
        })
      )
        .catch(() => {})
        .finally(() => {
          pendingSceneSaves = Math.max(0, pendingSceneSaves - 1);
        });
    } catch (e) {
      pendingSceneSaves = Math.max(0, pendingSceneSaves - 1);
    }
  }

  function applySceneTicker(sceneName) {
    const sceneMsg = getTextForScene(sceneName);
    if (!sceneMsg) return;
    tickerTextEpoch += 1;
    updateTicker(sceneMsg);
    saveTickerToServer(sceneMsg);
  }

  // 初回 env-config.js 非同期読込完了時にシーン名・プリセット割り当てを取り込む
  if (env.configReady && typeof env.configReady.then === 'function') {
    env.configReady
      .then((sData) => {
        if (hasSyncedConfigFromPoll) return;
        if (isPlainObject(sData)) {
          applySceneConfigFromServer(sData);
        } else if (isPlainObject(env.OBS_SCENE_NAMES)) {
          for (const key of PUBLIC_SCENE_KEYS) {
            if (Object.prototype.hasOwnProperty.call(explicitLocalSceneNames, key)) {
              sceneNames[key] = explicitLocalSceneNames[key];
            } else if (
              Object.prototype.hasOwnProperty.call(env.OBS_SCENE_NAMES, key) &&
              typeof env.OBS_SCENE_NAMES[key] === 'string'
            ) {
              sceneNames[key] = env.OBS_SCENE_NAMES[key].trim();
            }
          }
        }
      })
      .catch(() => {});
  }

  // 初回表示
  updateTicker(currentText);

  if (document.fonts && document.fonts.ready) {
    document.fonts.ready.then(applyConstantSpeed);
  } else {
    window.addEventListener('load', applyConstantSpeed);
  }

  /* ========================================================
   * 1. OBS WebSocket 連携
   * - 既定 OFF: 現行 shared/obs-client.js (createManagedObsClient) を無変更維持
   * - opt-in 有効時 (?obs_hub=1 / OBS_LOCAL_ENV.OBS_HUB_ENABLED / /api/config obs_hub_enabled):
   *   shared/obs-hub-client.js 経由で Hub SSE を購読する (Issue #192 Phase 1)
   *   ※ Phase 1 の SSE は localhost / OBS CEF 環境限定（LAN / iPad Safari SSE は Phase 2a/2c へ移管）。
   *   対象外環境では理由を明示して直接接続へフォールバックする。
   * ======================================================== */
  let directClientStarted = false;
  let hubClientStarted = false;
  let hubSnapshotEpoch = 0;
  let obsTransportInitEpoch = 0;

  function handleCustomTickerEvent(raw) {
    if (!raw) return;
    const data = (raw && raw.eventData) || raw;
    if (data && (data.type === 'UPDATE_TICKER' || data.realm === 'obs-stream-ticker-v1')) {
      if (typeof data.text === 'string' && data.text.trim() !== '') {
        tickerTextEpoch += 1;
        updateTicker(data.text.trim());
      }
      if (typeof data.speed === 'number' && data.speed > 0) {
        currentSpeed = data.speed;
        applyConstantSpeed();
      }
    }
  }

  function resolveExplicitObsHubOptIn() {
    if (typeof location !== 'undefined' && typeof location.search === 'string' && location.search) {
      try {
        const params = new URLSearchParams(location.search);
        if (params.has('obs_hub')) {
          const raw = String(params.get('obs_hub') || '').trim().toLowerCase();
          if (raw === '1' || raw === 'true') return true;
          if (raw === '0' || raw === 'false') return false;
        }
      } catch (_) {}
    }
    if (
      typeof window !== 'undefined' &&
      isPlainObject(window.OBS_LOCAL_ENV) &&
      typeof window.OBS_LOCAL_ENV.OBS_HUB_ENABLED === 'boolean'
    ) {
      return window.OBS_LOCAL_ENV.OBS_HUB_ENABLED;
    }
    if (
      typeof window !== 'undefined' &&
      isPlainObject(window.OBS_SERVER_CONFIG) &&
      typeof window.OBS_SERVER_CONFIG.obs_hub_enabled === 'boolean'
    ) {
      return window.OBS_SERVER_CONFIG.obs_hub_enabled;
    }
    return null;
  }

  function startDirectObsClient() {
    if (directClientStarted) return;
    if (!window.OBSWidgetsClient || typeof window.OBSWidgetsClient.createManagedObsClient !== 'function') {
      return;
    }
    directClientStarted = true;
    const client = window.OBSWidgetsClient.createManagedObsClient({
      addresses: CONFIG.wsAddresses,
      password: CONFIG.wsPassword,
      reconnectDelayMs: 3000,
      setupListeners: (obs) => {
        obs.on('CurrentProgramSceneChanged', (data) => {
          if (data && data.sceneName) {
            applySceneTicker(data.sceneName);
          }
        });

        obs.on('CustomEvent', (raw) => {
          handleCustomTickerEvent(raw);
        });
      },
      onConnected: async (obs) => {
        // 接続時は表示だけ合わせ、サーバーへは保存しない (Issue #180)。
        // リロード時にサーバー側の離席文面・カスタム文面をシーン定型文で
        // 潰さないためで、保存はシーン切替イベント (applySceneTicker) 側で行う。
        const connEpoch = tickerTextEpoch;
        try {
          if (env.configReady && typeof env.configReady.then === 'function') {
            await env.configReady.catch(() => {});
          }
          const cur = await obs.call('GetCurrentProgramScene');
          if (connEpoch !== tickerTextEpoch) return;
          if (cur && cur.currentProgramSceneName) {
            const sceneMsg = getTextForScene(cur.currentProgramSceneName);
            if (sceneMsg) {
              updateTicker(sceneMsg);
            }
          }
        } catch (e) {}
      }
    });

    client.connect();
  }

  function startHubObsClient() {
    if (hubClientStarted) return;
    if (!window.OBSWidgetsHubClient || typeof window.OBSWidgetsHubClient.createObsHubClient !== 'function') {
      startDirectObsClient();
      return;
    }
    hubClientStarted = true;
    const hubClient = window.OBSWidgetsHubClient.createObsHubClient({
      events: ['scene_changed', 'custom_event'],
      onSnapshot: async (snap) => {
        if (!snap || snap.state !== 'connected') return;
        const sceneName = typeof snap.current_program_scene === 'string' ? snap.current_program_scene : '';
        if (!sceneName) return;
        // ST-3: await 開始前に世代番号を採番・記録し、待機中の手動更新や新しい snapshot を上書きしない
        const mySnapEpoch = ++hubSnapshotEpoch;
        const baseTextEpoch = tickerTextEpoch;
        try {
          if (env.configReady && typeof env.configReady.then === 'function') {
            await env.configReady.catch(() => {});
          }
          if (mySnapEpoch !== hubSnapshotEpoch || baseTextEpoch !== tickerTextEpoch) return;
          const sceneMsg = getTextForScene(sceneName);
          if (sceneMsg) {
            updateTicker(sceneMsg);
          }
        } catch (_) {}
      },
      onSceneChanged: (data) => {
        if (data && typeof data.scene_name === 'string' && data.scene_name) {
          applySceneTicker(data.scene_name);
        }
      },
      onCustomEvent: (eventData) => {
        handleCustomTickerEvent(eventData);
      },
      onFallback: (info) => {
        const reason = (info && info.reason) || 'unknown';
        const detail = info && info.message ? `: ${info.message}` : '';
        try {
          console.warn(`[Ticker] OBS Hub fallback (${reason})${detail}`);
        } catch (_) {}
        if (info && info.recoverable === false) {
          hubClient.disconnect();
          startDirectObsClient();
        }
      },
    });
    hubClient.connect();
  }

  const explicitHubOptIn = resolveExplicitObsHubOptIn();
  const hasHubClient = Boolean(
    window.OBSWidgetsHubClient && typeof window.OBSWidgetsHubClient.createObsHubClient === 'function'
  );

  if (explicitHubOptIn === true && hasHubClient) {
    startHubObsClient();
  } else if (explicitHubOptIn === false || !hasHubClient) {
    startDirectObsClient();
  } else if (env.configReady && typeof env.configReady.then === 'function') {
    const initEpoch = ++obsTransportInitEpoch;
    env.configReady
      .then((sData) => {
        if (initEpoch !== obsTransportInitEpoch) return;
        if (isPlainObject(sData) && sData.obs_hub_enabled === true) {
          startHubObsClient();
        } else {
          startDirectObsClient();
        }
      })
      .catch(() => {
        if (initEpoch !== obsTransportInitEpoch) return;
        startDirectObsClient();
      });
  } else {
    startDirectObsClient();
  }

  /* ========================================================
   * 2. BroadcastChannel（同一PC・同一オリジン即時同期）
   * ======================================================== */
  try {
    const broadcast = new BroadcastChannel(CONFIG.channelName);
    broadcast.onmessage = (event) => {
      if (!event.data) return;
      const d = event.data;
      if ((d.type === 'UPDATE_TICKER' || d.type === 'UPDATE_TEXT') && typeof d.text === 'string') {
        tickerTextEpoch += 1;
        updateTicker(d.text);
      }
      if ((d.type === 'UPDATE_TICKER' || d.type === 'UPDATE_SPEED') && typeof d.speed === 'number') {
        currentSpeed = d.speed;
        applyConstantSpeed();
      }
    };
  } catch (e) {}

  /* ========================================================
   * 3. storage イベント受信（同一ブラウザタブ間同期）
   * ======================================================== */
  window.addEventListener('storage', (e) => {
    if (e.key === CONFIG.storageKey && e.newValue) {
      tickerTextEpoch += 1;
      updateTicker(e.newValue);
    } else if (e.key === CONFIG.speedKey && e.newValue) {
      currentSpeed = parseInt(e.newValue, 10) || 80;
      applyConstantSpeed();
    } else if (e.key === CONFIG.presetsKey && e.newValue) {
      try {
        const parsed = JSON.parse(e.newValue);
        if (Array.isArray(parsed) && parsed.length > 0) {
          cachedPresets = parsed;
        }
      } catch (_) {}
    }
  });

  /* ========================================================
   * 4. サーバーAPI (/api/config) 同期
   * - iPad等の別端末・Admin画面からHTTP保存された最新ティッカー・プリセット・シーン連動設定を拾う
   * ======================================================== */
  async function syncServerTicker() {
    const reqEpoch = tickerTextEpoch;
    try {
      const doFetch = (typeof window.authFetch === 'function') ? window.authFetch : fetch;
      const res = await doFetch('/api/config', { cache: 'no-store' });
      if (!res || !res.ok) return;
      const data = await res.json();
      if (!isPlainObject(data)) return;

      if (applySceneConfigFromServer(data)) {
        hasSyncedConfigFromPoll = true;
      }

      // シーン切替や手動反映が進行中／発生後の古い応答では表示を巻き戻さない (T1)
      if (reqEpoch !== tickerTextEpoch || pendingSceneSaves > 0) return;

      if (typeof data.current_ticker === 'string' && data.current_ticker.trim() !== '' && data.current_ticker.trim() !== currentText) {
        tickerTextEpoch += 1;
        updateTicker(data.current_ticker.trim());
      }
      if (typeof data.ticker_speed === 'number' && data.ticker_speed > 0 && data.ticker_speed !== currentSpeed) {
        currentSpeed = data.ticker_speed;
        applyConstantSpeed();
      }
    } catch (e) {}
  }

  setInterval(syncServerTicker, 3000);
  setTimeout(syncServerTicker, 1500);

  if (window.OBSWidgetStyle && typeof window.OBSWidgetStyle.initWidgetStyleSync === 'function') {
    window.OBSWidgetStyle.initWidgetStyleSync('ticker', {
      onApplied: () => applyConstantSpeed()
    });
  }

})();
