// ========================================================
// CommentViewer 状態管理・DOM参照・設定同期・重複排除 (js/state-settings.js)
// ========================================================
'use strict';

// file:// で直接開かれた場合でもローカルサーバー(既定 localhost:8080 / env-config.local.js で変更可)のAPIを使えるようにする
const API_BASE = (window.OBSWidgetsEnv && typeof window.OBSWidgetsEnv.API_BASE === 'string')
  ? window.OBSWidgetsEnv.API_BASE
  : ((window.location.protocol === 'http:' || window.location.protocol === 'https:')
    ? ''
    : 'http://localhost:8080');
const VOICEVOX_DIRECT_URL = 'http://127.0.0.1:50021';

const stage = document.getElementById('viewer-stage');
const hudPanel = document.getElementById('hud-panel');
const btnHideHud = document.getElementById('btn-hide-hud');
const hudLog = document.getElementById('hud-log');

const dotIrc = document.getElementById('dot-irc');
const dotEventSub = document.getElementById('dot-eventsub');
const dotTranslate = document.getElementById('dot-translate');
const dotVoicevox = document.getElementById('dot-voicevox');
const scopeWarningBox = document.getElementById('scope-warning-box');
const btnOauthUpgrade = document.getElementById('btn-oauth-upgrade');

const chkTtsEnabled = document.getElementById('chk-tts-enabled');
const chkTranslateEnabled = document.getElementById('chk-translate-enabled');
const selSpeaker = document.getElementById('sel-speaker');
const btnReloadSpeakers = document.getElementById('btn-reload-speakers');
const rngSpeed = document.getElementById('rng-speed');
const lblSpeed = document.getElementById('lbl-speed');
const rngVolume = document.getElementById('rng-volume');
const lblVolume = document.getElementById('lbl-volume');
const chkReadUser = document.getElementById('chk-read-user');
const chkReadAlerts = document.getElementById('chk-read-alerts');
const btnClearFeed = document.getElementById('btn-clear-feed');
const selTheme = document.getElementById('sel-theme');

// URLパラメータ (?theme=comic / ?theme=default でスタイル指定。?mode=streamer で配信者モードを有効化。?hud=0 等の旧パラメータは無視して互換維持)
const urlParams = new URLSearchParams(window.location.search);

// 単一切り替え点: ?mode=streamer のみ配信者モードを有効化し、副作用モジュールを一括ゲートする (Issue #118)
const isStreamerMode = String(urlParams.get('mode') || '').trim().toLowerCase() === 'streamer';
const VIEWER_MODE = Object.freeze({
  isStreamer: isStreamerMode,
  allowTts: !isStreamerMode,
  allowFeedLog: !isStreamerMode,
  allowJimakuSync: !isStreamerMode,
  allowChromeTranslateBridge: !isStreamerMode,
  allowBrowserDirectTranslate: !isStreamerMode,
  allowRemoteSettingsWrite: !isStreamerMode,
  allowBroadcastChannelSync: !isStreamerMode,
  allowStatusReport: !isStreamerMode,
  allowRemoteCommands: !isStreamerMode,
  allowUserLedger: !isStreamerMode,
  allowHideEmoteOnly: !isStreamerMode,
  maxComments: isStreamerMode ? 300 : null,
  allowAutoHide: !isStreamerMode
});
window.VIEWER_MODE = VIEWER_MODE;
if (VIEWER_MODE.isStreamer && document.body) {
  document.body.classList.add('mode-streamer');
}

// URLパラメータからテーマを取得（大文字小文字 ?Theme= / ?theme= / ?style= / ?Style= に完全対応）
function getUrlTheme() {
  for (const [k, v] of urlParams.entries()) {
    const key = k.trim().toLowerCase();
    if (key === 'theme' || key === 'style') {
      const val = String(v || '').trim().toLowerCase();
      if (['comic', 'sf6', 'bubble'].includes(val)) return 'comic';
      if (['default', 'standard', 'glass'].includes(val)) return 'default';
    }
  }
  return null;
}
const lockedUrlTheme = getUrlTheme();

// 状態管理（★デフォルトは必ず元のスタンダード 'default'）
// env-config.local.js または /api/config からチャンネル名が解決済みなら初期値として即座にセット
let channelName = (window.OBS_LOCAL_ENV && window.OBS_LOCAL_ENV.TWITCH_CHANNEL)
  || (window.OBS_SERVER_CONFIG && window.OBS_SERVER_CONFIG.channel_name)
  || '';
let settings = {
  theme: lockedUrlTheme || 'default', // デフォルトは元のスタンダード
  tts_enabled: true,
  speaker_id: 3,
  tts_speed: 1.05,
  tts_volume: 1.0,
  read_username: false,
  read_alerts: true,
  translate_enabled: true,
  max_comments: 8,
  hide_after_sec: 0,
  hide_emote_only: false
};

let currentAppliedTheme = null;

function applyTheme(themeName) {
  const effectiveTheme = (themeName === 'comic') ? 'comic' : 'default';
  const prevTheme = currentAppliedTheme;
  currentAppliedTheme = effectiveTheme;
  settings.theme = effectiveTheme;
  document.body.classList.remove('theme-default', 'theme-comic');
  document.body.classList.add(`theme-${effectiveTheme}`);
  if (stage) {
    stage.classList.remove('theme-default', 'theme-comic');
    stage.classList.add(`theme-${effectiveTheme}`);
  }
  if (selTheme) {
    selTheme.value = effectiveTheme;
  }
  if (
    prevTheme !== null &&
    prevTheme !== effectiveTheme &&
    !VIEWER_MODE.isStreamer &&
    typeof rerenderExistingFeedForTheme === 'function'
  ) {
    rerenderExistingFeedForTheme(effectiveTheme);
  }
}
applyTheme(settings.theme);

// 重複排除用セット（IRC と EventSub の両方で同じメッセージを受信した場合の二重処理防止）
const processedMessageIds = new Set();
function markProcessed(id) {
  if (!id) return false;
  if (processedMessageIds.has(id)) return true;
  processedMessageIds.add(id);
  if (processedMessageIds.size > 300) {
    const first = processedMessageIds.values().next().value;
    processedMessageIds.delete(first);
  }
  return false;
}

// BroadcastChannel
let controlChannel = null;
let authChannel = null;
try {
  if (VIEWER_MODE.allowBroadcastChannelSync) {
    controlChannel = new BroadcastChannel('obs_widgets_comment_viewer_v1');
    controlChannel.onmessage = (ev) => {
      const data = ev.data || {};
      if (data.type === 'update_settings' && data.settings) {
        applySettingsToUI(data.settings, false);
      } else if (data.type === 'users_updated') {
        if (typeof refreshUserLedger === 'function') refreshUserLedger();
      }
    };
  }
  authChannel = new BroadcastChannel('obs_widgets_twitch_auth_v1');
  authChannel.onmessage = (ev) => {
    if (ev.data && ev.data.type === 'auth_updated') {
      setLog('🔑 新しいトークンを検知！EventSubを再接続します...');
      initViewer();
    }
  };
} catch (e) {}

let viewerStatus = {
  irc: 'unknown',
  eventsub: 'unknown',
  voicevox: 'unknown',
  translate: 'ok',
  scope_warning: false
};
let lastKnownSettingsSeq = -1;
let lastKnownUsersSeq = -1;
let lastKnownCommandSeq = -1;
let statusReportTimer = null;

function reportViewerStatusToServer() {
  if (!VIEWER_MODE.allowStatusReport) return;
  if (typeof authFetch !== 'function') return;
  authFetch(`${API_BASE}/api/comment-viewer/status`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(viewerStatus)
  }).catch(() => {});
}

function updateViewerStatus(partial) {
  let changed = false;
  for (const [k, v] of Object.entries(partial || {})) {
    if (viewerStatus[k] !== v) {
      viewerStatus[k] = v;
      changed = true;
    }
  }
  if (changed) {
    if (VIEWER_MODE.allowStatusReport) {
      if (statusReportTimer) clearTimeout(statusReportTimer);
      statusReportTimer = setTimeout(reportViewerStatusToServer, 150);
    }
    if (window.StreamerMode && typeof window.StreamerMode.onViewerStatusChanged === 'function') {
      try {
        window.StreamerMode.onViewerStatusChanged(Object.assign({}, viewerStatus));
      } catch (e) {}
    }
  }
}

if (VIEWER_MODE.allowStatusReport) {
  setInterval(reportViewerStatusToServer, 10000);
}

async function syncSettingsFromServerIfChanged() {
  try {
    const res = await fetch(`${API_BASE}/api/comment-viewer/status`, { cache: 'no-store' });
    if (!res.ok) return;
    const data = await res.json();

    const seq = typeof data.viewer_settings_seq === 'number' ? data.viewer_settings_seq : -1;
    if (seq > 0 && seq !== lastKnownSettingsSeq) {
      const cfgRes = await fetch(`${API_BASE}/api/config`, { cache: 'no-store' });
      if (cfgRes.ok) {
        const cfg = await cfgRes.json();
        if (cfg && cfg.viewer_settings) {
          applySettingsToUI(cfg.viewer_settings, false);
          lastKnownSettingsSeq = seq;
        }
      }
    }

    const usersSeq = typeof data.users_seq === 'number' ? data.users_seq : -1;
    if (VIEWER_MODE.allowUserLedger && usersSeq > 0 && usersSeq !== lastKnownUsersSeq) {
      if (typeof refreshUserLedger === 'function') {
        const ok = await refreshUserLedger();
        if (ok) lastKnownUsersSeq = usersSeq;
      } else {
        lastKnownUsersSeq = usersSeq;
      }
    }

    if (VIEWER_MODE.allowRemoteCommands && Array.isArray(data.commands)) {
      if (lastKnownCommandSeq < 0) {
        // 初回同期時は既存コマンドをスキップして最新 seq に合わせる
        lastKnownCommandSeq = data.commands.reduce((m, c) => Math.max(m, Number(c.seq || 0)), 0);
      } else {
        for (const cmd of data.commands) {
          const cseq = Number(cmd && cmd.seq || 0);
          if (cseq > lastKnownCommandSeq) {
            lastKnownCommandSeq = cseq;
            if (cmd.type === 'test_trigger' && cmd.testKind && typeof runTestTrigger === 'function') {
              runTestTrigger(cmd.testKind);
            } else if (cmd.type === 'clear_feed' && stage) {
              stage.innerHTML = '';
            }
          }
        }
      }
    }
  } catch (e) {}
}

setInterval(syncSettingsFromServerIfChanged, 5000);

function setLog(text) {
  if (hudLog) hudLog.textContent = text;
  if (controlChannel) {
    try {
      controlChannel.postMessage({ type: 'viewer_log', text, timestamp: Date.now() });
    } catch (e) {}
  }
}

/* ========================================================
 * 設定の同期・保存
 * ======================================================== */
function applySettingsToUI(newSettings, saveRemote = true) {
  settings = Object.assign({}, settings, newSettings);
  // T3: hide_emote_only は厳密な true のみ有効扱い（"false" や非 bool は安全側 false へ正規化）
  settings.hide_emote_only = (settings.hide_emote_only === true);

  // ★重要: URLパラメータでテーマが指定されている場合は、localStorageやサーバー設定による上書きをブロックする！
  if (lockedUrlTheme) {
    settings.theme = lockedUrlTheme;
  } else if (newSettings && newSettings.theme !== undefined) {
    settings.theme = (newSettings.theme === 'comic') ? 'comic' : 'default';
  } else if (!settings.theme) {
    settings.theme = 'default';
  }

  applyTheme(settings.theme);

  if (chkTtsEnabled) chkTtsEnabled.checked = Boolean(settings.tts_enabled);
  if (chkTranslateEnabled) chkTranslateEnabled.checked = Boolean(settings.translate_enabled);
  if (selSpeaker && settings.speaker_id !== undefined) {
    selSpeaker.value = String(settings.speaker_id);
  }
  if (rngSpeed) rngSpeed.value = String(settings.tts_speed ?? 1.05);
  if (lblSpeed) lblSpeed.textContent = Number(settings.tts_speed ?? 1.05).toFixed(2);
  if (rngVolume) rngVolume.value = String(settings.tts_volume ?? 1.0);
  if (lblVolume) lblVolume.textContent = Number(settings.tts_volume ?? 1.0).toFixed(1);
  if (chkReadUser) chkReadUser.checked = Boolean(settings.read_username);
  if (chkReadAlerts) chkReadAlerts.checked = Boolean(settings.read_alerts);

  if (VIEWER_MODE.allowRemoteSettingsWrite) {
    try {
      localStorage.setItem('obs_comment_viewer_settings_v1', JSON.stringify(settings));
    } catch (e) {}

    if (saveRemote) {
      authFetch(`${API_BASE}/api/twitch/save-config`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ viewer_settings: settings })
      }).catch(() => {});
      if (controlChannel) {
        controlChannel.postMessage({ type: 'settings_synced', settings });
      }
    }
  }
}

if (rngSpeed) rngSpeed.addEventListener('input', () => { if (lblSpeed) lblSpeed.textContent = Number(rngSpeed.value).toFixed(2); });
if (rngVolume) rngVolume.addEventListener('input', () => { if (lblVolume) lblVolume.textContent = Number(rngVolume.value).toFixed(1); });

if (window.OBSWidgetStyle && typeof window.OBSWidgetStyle.initWidgetStyleSync === 'function') {
  window.OBSWidgetStyle.initWidgetStyleSync('comment_viewer', {
    onApplied: (st) => {
      if (!lockedUrlTheme && st && (st.preset === 'default' || st.preset === 'comic')) {
        applyTheme(st.preset);
      }
    }
  });
}
