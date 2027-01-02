// ========================================================
// CommentViewer 管理ページ ロジック (js/settings.js)
// ========================================================
'use strict';

const API_BASE = (window.OBSWidgetsEnv && typeof window.OBSWidgetsEnv.API_BASE === 'string')
  ? window.OBSWidgetsEnv.API_BASE
  : ((window.location.protocol === 'http:' || window.location.protocol === 'https:')
    ? ''
    : 'http://localhost:8080');

const dotIrc = document.getElementById('dot-irc');
const dotEventSub = document.getElementById('dot-eventsub');
const dotYouTube = document.getElementById('dot-youtube');
const dotTwitCasting = document.getElementById('dot-twitcasting');
const dotVoicevox = document.getElementById('dot-voicevox');
const dotTranslate = document.getElementById('dot-translate');
const scopeWarningBox = document.getElementById('scope-warning-box');
const btnOauthUpgrade = document.getElementById('btn-oauth-upgrade');
const configErrorBanner = document.getElementById('config-error-banner');
const configErrorDetail = document.getElementById('config-error-detail');
const hudLog = document.getElementById('hud-log');

const selTheme = document.getElementById('sel-theme');
const chkHideEmoteOnly = document.getElementById('chk-hide-emote-only');
const twitchChannelSection = document.getElementById('twitch-channel-section');
const btnTwitchRefresh = document.getElementById('btn-twitch-refresh');
const lblTwitchAuthStatus = document.getElementById('lbl-twitch-auth-status');
const btnTwitchAuth = document.getElementById('btn-twitch-auth');
const twitchChannelErrorBox = document.getElementById('twitch-channel-error-box');
const lblTwitchChannelError = document.getElementById('lbl-twitch-channel-error');
const lblTwitchCurrentTitle = document.getElementById('lbl-twitch-current-title');
const lblTwitchCurrentCategory = document.getElementById('lbl-twitch-current-category');
const twitchChannelControls = document.getElementById('twitch-channel-controls');
const formTwitchTitle = document.getElementById('form-twitch-title');
const inpTwitchTitle = document.getElementById('inp-twitch-title');
const btnTwitchSetTitle = document.getElementById('btn-twitch-set-title');
const inpTwitchCategoryQuery = document.getElementById('inp-twitch-category-query');
const btnTwitchCategorySearch = document.getElementById('btn-twitch-category-search');
const lblTwitchCategorySearchStatus = document.getElementById('lbl-twitch-category-search-status');
const twitchCategorySelectRow = document.getElementById('twitch-category-select-row');
const selTwitchCategory = document.getElementById('sel-twitch-category');
const btnTwitchSetCategory = document.getElementById('btn-twitch-set-category');

const lblYtStatus = document.getElementById('lbl-yt-status');
const inpYtHandle = document.getElementById('inp-yt-handle');
const btnYtReconnect = document.getElementById('btn-yt-reconnect');
const btnYtSave = document.getElementById('btn-yt-save');

const twitCastingSection = document.getElementById('twitcasting-section');
const lblTcStatus = document.getElementById('lbl-tc-status');
const btnTcAuth = document.getElementById('btn-tc-auth');
const lblTcAuthReason = document.getElementById('lbl-tc-auth-reason');
const btnTcReconnect = document.getElementById('btn-tc-reconnect');
const tcTokenWarning = document.getElementById('tc-token-warning');
const lblTcTokenWarning = document.getElementById('lbl-tc-token-warning');
const tcSetupGuide = document.getElementById('tc-setup-guide');
const inpTcUserId = document.getElementById('inp-tc-user-id');
const btnTcSave = document.getElementById('btn-tc-save');

const ytLiveApiSection = document.getElementById('yt-live-api-section');
const lblYtLiveApiStatus = document.getElementById('lbl-yt-live-api-status');
const btnYtLiveAuth = document.getElementById('btn-yt-live-auth');
const ytLiveRedirectWarning = document.getElementById('yt-live-redirect-warning');
const ytLiveSetupGuide = document.getElementById('yt-live-setup-guide');
const ytLiveErrorBox = document.getElementById('yt-live-error-box');
const lblYtLiveErrorCat = document.getElementById('lbl-yt-live-error-cat');
const lblYtLiveErrorMsg = document.getElementById('lbl-yt-live-error-msg');
const ytLiveStreamBox = document.getElementById('yt-live-stream-box');
const lblYtStreamStatus = document.getElementById('lbl-yt-stream-status');
const btnYtLoadStreams = document.getElementById('btn-yt-load-streams');
const ytStreamSelectRow = document.getElementById('yt-stream-select-row');
const selYtStream = document.getElementById('sel-yt-stream');
const btnYtSaveStream = document.getElementById('btn-yt-save-stream');
const ytStreamEmptyMsg = document.getElementById('yt-stream-empty-msg');
const formYtBroadcast = document.getElementById('form-yt-broadcast');
const inpYtBroadcastTitle = document.getElementById('inp-yt-broadcast-title');
const inpYtBroadcastDesc = document.getElementById('inp-yt-broadcast-desc');
const selYtBroadcastCategory = document.getElementById('sel-yt-broadcast-category');
const selYtBroadcastPrivacy = document.getElementById('sel-yt-broadcast-privacy');
const btnYtCreateBroadcast = document.getElementById('btn-yt-create-broadcast');
const ytLastBroadcastBox = document.getElementById('yt-last-broadcast-box');
const lblYtBcTitle = document.getElementById('lbl-yt-bc-title');
const lblYtBcState = document.getElementById('lbl-yt-bc-state');
const lblYtBcCategory = document.getElementById('lbl-yt-bc-category');
const lnkYtBcUrl = document.getElementById('lnk-yt-bc-url');
const lblYtBcUrlText = document.getElementById('lbl-yt-bc-url-text');
const ytLiveWarningBox = document.getElementById('yt-live-warning-box');
const lblYtLiveWarningTitle = document.getElementById('lbl-yt-live-warning-title');
const lblYtLiveWarningMsg = document.getElementById('lbl-yt-live-warning-msg');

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

const lblJimakuLang = document.getElementById('lbl-jimaku-lang');
const btnResetJimakuLang = document.getElementById('btn-reset-jimaku-lang');
const btnClearFeed = document.getElementById('btn-clear-feed');

const inpUserSearch = document.getElementById('inp-user-search');
const chkOnlyNamed = document.getElementById('chk-only-named');
const btnRefreshUsers = document.getElementById('btn-refresh-users');
const userLedgerTbody = document.getElementById('user-ledger-tbody');
const formAddUser = document.getElementById('form-add-user');

let currentSettings = {
  theme: 'default',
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

let allUsers = [];

let currentConfigStatus = {
  status: 'ok',
  error_code: null,
  line: null,
  column: null
};
let lastTwitCastingState = null;

function formatConfigErrorDetail(st) {
  const code = (st && typeof st.error_code === 'string') ? st.error_code : '';
  const line = (st && Number.isInteger(st.line) && st.line > 0) ? st.line : null;
  const col = (st && Number.isInteger(st.column) && st.column > 0) ? st.column : null;

  if (code === 'invalid_json') {
    const loc = (line !== null && col !== null) ? `（${line}行目 ${col}列目付近）` : '';
    return `JSON 書式エラー${loc}。引用符（全角・スマートクォート “ ” など）やカンマ・括弧の抜けを確認して修正・保存してください（修復すると自動で消えます）。`;
  }
  if (code === 'invalid_encoding') {
    return '文字コードエラー。data/twitch_config.json を UTF-8 で保存し直してください（修復すると自動で消えます）。';
  }
  if (code === 'root_not_object') {
    return 'JSON のルートがオブジェクト（{ ... }）ではありません。ファイル全体が { で始まり } で終わる形式か確認してください（修復すると自動で消えます）。';
  }
  if (code === 'read_error') {
    return 'ファイルの読み取りに失敗しました。ファイルの配置や読み取り権限を確認してください（修復すると自動で消えます）。';
  }
  return '設定ファイルが読めていません。data/twitch_config.json の引用符など JSON 書式を確認して修正・保存してください（修復すると自動で消えます）。';
}

function updateTwitCastingAuthButton() {
  if (!btnTcAuth) return;
  if (!lastTwitCastingState) return;

  if (lastTwitCastingState.unavailable) {
    btnTcAuth.disabled = true;
    const reason = '認可ボタン無効: このサーバー構成ではツイキャス機能が無効です';
    btnTcAuth.title = reason;
    if (lblTcAuthReason) {
      lblTcAuthReason.textContent = reason;
      lblTcAuthReason.style.display = 'block';
    }
    return;
  }

  const hasClientCreds = Boolean(lastTwitCastingState.hasClientCreds);
  const cfgState = currentConfigStatus.status;
  if (hasClientCreds && cfgState !== 'corrupt') {
    btnTcAuth.disabled = false;
    btnTcAuth.title = '';
    if (lblTcAuthReason) {
      lblTcAuthReason.textContent = '';
      lblTcAuthReason.style.display = 'none';
    }
    return;
  }

  btnTcAuth.disabled = true;
  let reason;
  if (cfgState === 'corrupt') {
    reason = '認可ボタン無効: data/twitch_config.json を読み込めないため Client ID / Secret を取得できません（上部のエラー案内を確認してください）';
  } else if (cfgState === 'missing') {
    reason = '認可ボタン無効: data/twitch_config.json が見つかりません（作成して twitcasting_client_id / twitcasting_client_secret を記入してください）';
  } else {
    reason = '認可ボタン無効: data/twitch_config.json に twitcasting_client_id / twitcasting_client_secret が未記入です';
  }
  btnTcAuth.title = reason;
  if (lblTcAuthReason) {
    lblTcAuthReason.textContent = reason;
    lblTcAuthReason.style.display = 'block';
  }
}

function applyConfigStatus(st, { triggerRefresh = true, source = null } = {}) {
  if (!st || typeof st !== 'object') return;
  const rawStatus = st.status;
  if (rawStatus !== 'ok' && rawStatus !== 'missing' && rawStatus !== 'corrupt') return;

  const prevStatus = currentConfigStatus.status;
  const hasDetail = Object.prototype.hasOwnProperty.call(st, 'error_code');
  const next = {
    status: rawStatus,
    error_code: hasDetail
      ? (typeof st.error_code === 'string' ? st.error_code : null)
      : (rawStatus === prevStatus ? currentConfigStatus.error_code : null),
    line: hasDetail
      ? (Number.isInteger(st.line) && st.line > 0 ? st.line : null)
      : (rawStatus === prevStatus ? currentConfigStatus.line : null),
    column: hasDetail
      ? (Number.isInteger(st.column) && st.column > 0 ? st.column : null)
      : (rawStatus === prevStatus ? currentConfigStatus.column : null)
  };
  currentConfigStatus = next;

  const isCorrupt = next.status === 'corrupt';
  if (configErrorBanner) {
    configErrorBanner.classList.toggle('visible', isCorrupt);
  }
  if (configErrorDetail) {
    configErrorDetail.textContent = isCorrupt ? formatConfigErrorDetail(next) : '';
  }

  updateTwitCastingAuthButton();

  if (prevStatus === 'corrupt' && next.status !== 'corrupt' && triggerRefresh) {
    setLog('✅ data/twitch_config.json の読み込みが回復しました。設定を再取得します...');
    if (source !== 'config') loadTwitchConfig();
    if (source !== 'twitch_status') loadTwitchStatus();
    if (source !== 'twitcasting') pollTwitCastingStatus();
  }
}

let controlChannel = null;
let authChannel = null;
let ytAuthChannel = null;
let tcAuthChannel = null;
try {
  controlChannel = new BroadcastChannel('obs_widgets_comment_viewer_v1');
  controlChannel.onmessage = (ev) => {
    const data = ev.data || {};
    if (data.type === 'settings_synced' && data.settings) {
      applySettingsToForm(data.settings);
    } else if (data.type === 'viewer_log' && data.text) {
      setLog(data.text);
    } else if (data.type === 'users_updated') {
      loadUsers();
    }
  };
  authChannel = new BroadcastChannel('obs_widgets_twitch_auth_v1');
  authChannel.onmessage = (ev) => {
    if (ev.data && ev.data.type === 'auth_updated') {
      setLog('🔑 Twitch トークンが更新されました。設定を再取得します...');
      loadTwitchConfig();
      loadTwitchStatus(true);
    }
  };
  ytAuthChannel = new BroadcastChannel('obs_widgets_youtube_auth_v1');
  ytAuthChannel.onmessage = (ev) => {
    if (ev.data && ev.data.type === 'auth_updated') {
      setLog('🔑 YouTube Google 認可が更新されました。状態を再取得します...');
      loadedYtStreams = [];
      if (selYtStream) selYtStream.textContent = '';
      if (ytStreamSelectRow) ytStreamSelectRow.style.display = 'none';
      if (ytStreamEmptyMsg) ytStreamEmptyMsg.style.display = 'none';
      clearYouTubeLiveError();
      clearYouTubeLiveWarning();
      loadYouTubeLiveStatus();
    }
  };
  tcAuthChannel = new BroadcastChannel('obs_widgets_twitcasting_auth_v1');
  tcAuthChannel.onmessage = (ev) => {
    if (ev.data && ev.data.type === 'auth_updated') {
      setLog('🔑 ツイキャス認可が更新されました。状態を再取得します...');
      if (inpTcUserId) delete inpTcUserId.dataset.edited;
      loadTwitchConfig();
      pollTwitCastingStatus();
    }
  };
} catch (e) {}

function setLog(text) {
  if (hudLog) hudLog.textContent = text;
}

function setDot(el, state, title) {
  if (!el) return;
  el.className = `dot${state ? ' ' + state : ''}`;
  if (title !== undefined) el.title = title;
}

function applySettingsToForm(s) {
  currentSettings = Object.assign({}, currentSettings, s || {});
  // T3: hide_emote_only は厳密な true のみ有効扱い（"false" や非 bool は安全側 false へ正規化）
  currentSettings.hide_emote_only = (currentSettings.hide_emote_only === true);
  if (selTheme) selTheme.value = currentSettings.theme === 'comic' ? 'comic' : 'default';
  if (chkHideEmoteOnly) chkHideEmoteOnly.checked = (currentSettings.hide_emote_only === true);
  if (chkTtsEnabled) chkTtsEnabled.checked = Boolean(currentSettings.tts_enabled);
  if (chkTranslateEnabled) chkTranslateEnabled.checked = Boolean(currentSettings.translate_enabled);
  if (selSpeaker && currentSettings.speaker_id !== undefined) {
    selSpeaker.value = String(currentSettings.speaker_id);
  }
  if (rngSpeed) rngSpeed.value = String(currentSettings.tts_speed ?? 1.05);
  if (lblSpeed) lblSpeed.textContent = Number(currentSettings.tts_speed ?? 1.05).toFixed(2);
  if (rngVolume) rngVolume.value = String(currentSettings.tts_volume ?? 1.0);
  if (lblVolume) lblVolume.textContent = Number(currentSettings.tts_volume ?? 1.0).toFixed(1);
  if (chkReadUser) chkReadUser.checked = Boolean(currentSettings.read_username);
  if (chkReadAlerts) chkReadAlerts.checked = Boolean(currentSettings.read_alerts);
}

async function saveSettingsFromForm() {
  const normalizedTheme = (selTheme && selTheme.value === 'comic') ? 'comic' : 'default';
  const next = Object.assign({}, currentSettings, {
    theme: normalizedTheme,
    hide_emote_only: chkHideEmoteOnly ? Boolean(chkHideEmoteOnly.checked) : (currentSettings.hide_emote_only === true),
    tts_enabled: chkTtsEnabled ? chkTtsEnabled.checked : true,
    translate_enabled: chkTranslateEnabled ? chkTranslateEnabled.checked : true,
    speaker_id: selSpeaker ? (parseInt(selSpeaker.value, 10) || 3) : 3,
    tts_speed: rngSpeed ? (parseFloat(rngSpeed.value) || 1.05) : 1.05,
    tts_volume: rngVolume ? (parseFloat(rngVolume.value) || 1.0) : 1.0,
    read_username: chkReadUser ? chkReadUser.checked : false,
    read_alerts: chkReadAlerts ? chkReadAlerts.checked : true
  });
  applySettingsToForm(next);

  try {
    localStorage.setItem('obs_comment_viewer_settings_v1', JSON.stringify(next));
  } catch (e) {}

  if (controlChannel) {
    try {
      controlChannel.postMessage({ type: 'update_settings', settings: next });
    } catch (e) {}
  }

  try {
    const res = await authFetch(`${API_BASE}/api/twitch/save-config`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        viewer_settings: next,
        widget_styles: {
          comment_viewer: {
            preset: normalizedTheme
          }
        }
      })
    });
    if (res.ok) {
      setLog('💾 設定を保存し、CommentViewer 本体に反映しました');
      try {
        const syncCh = new BroadcastChannel('obs_widgets_config_sync_v1');
        syncCh.postMessage({ type: 'config_updated' });
        syncCh.close();
      } catch (e) {}
    } else {
      const errData = await res.json().catch(() => ({}));
      if (errData.config_status) {
        applyConfigStatus(errData.config_status, { triggerRefresh: false });
      }
      setLog(`⚠️ 設定保存に失敗しました: ${errData.error || `HTTP ${res.status}`}`);
    }
  } catch (e) {
    setLog(`⚠️ 設定保存エラー: ${e.message}`);
  }
}

[selTheme, chkHideEmoteOnly, chkTtsEnabled, chkTranslateEnabled, selSpeaker, rngSpeed, rngVolume, chkReadUser, chkReadAlerts]
  .filter(Boolean)
  .forEach((el) => el.addEventListener('change', saveSettingsFromForm));
if (rngSpeed) rngSpeed.addEventListener('input', () => { if (lblSpeed) lblSpeed.textContent = Number(rngSpeed.value).toFixed(2); });
if (rngVolume) rngVolume.addEventListener('input', () => { if (lblVolume) lblVolume.textContent = Number(rngVolume.value).toFixed(1); });

async function loadTwitchConfig() {
  try {
    const fetchFn = (typeof authFetch === 'function') ? authFetch : fetch;
    const res = await fetchFn(`${API_BASE}/api/config`, { cache: 'no-store' });
    if (!res.ok) return;
    const cfg = await res.json();
    if (cfg.config_status) {
      applyConfigStatus(cfg.config_status, { source: 'config' });
    }
    if (currentConfigStatus.status === 'corrupt') {
      return;
    }
    if (cfg.viewer_settings && typeof cfg.viewer_settings === 'object') {
      applySettingsToForm(cfg.viewer_settings);
    }
    if (inpYtHandle && document.activeElement !== inpYtHandle && !inpYtHandle.dataset.edited) {
      inpYtHandle.value = cfg.youtube_video_id || cfg.youtube_handle || '@your_channel';
    }
    if (inpTcUserId && document.activeElement !== inpTcUserId && !inpTcUserId.dataset.edited) {
      inpTcUserId.value = cfg.twitcasting_user_id || '';
    }
    const ytLivePortWarning = document.getElementById('yt-live-port-warning');
    if (ytLivePortWarning) {
      const serverPort = Number(cfg.server_port) || Number(window.location.port) || 8080;
      const isNon8080 = serverPort !== 8080;
      ytLivePortWarning.classList.toggle('visible', isNon8080);
      if (isNon8080) {
        ytLivePortWarning.textContent = `⚠️ 現在サーバーはポート ${serverPort} で起動しているため、YouTube OAuth 認可（http://localhost:8080/api/youtube/callback 固定）は利用できません。YouTube 認可を行う場合は既定ポート 8080 で起動してください。`;
      }
    }
  } catch (e) {
    setLog(`⚠️ 設定読み込みエラー: ${e.message}`);
  }
}

/* ========================================================
 * Twitch 配信情報設定（タイトル・カテゴリ検索＆変更）
 * ======================================================== */
let twitchStatusSeq = 0;
let isUpdatingTwitchTitle = false;
let isUpdatingTwitchCategory = false;
let twitchCategorySearchSeq = 0;

function clearTwitchChannelError() {
  if (twitchChannelErrorBox) twitchChannelErrorBox.classList.remove('visible');
  if (lblTwitchChannelError) lblTwitchChannelError.textContent = '';
}

function showTwitchChannelError(message) {
  if (lblTwitchChannelError) {
    lblTwitchChannelError.textContent = String(message || '不明なエラーが発生しました');
  }
  if (twitchChannelErrorBox) twitchChannelErrorBox.classList.add('visible');
}

function updateCurrentTwitchChannelInfo(channelInfo, syncTitleInput = false) {
  const titleText = (channelInfo && typeof channelInfo.title === 'string') ? channelInfo.title : '';
  const gameName = (channelInfo && typeof channelInfo.game_name === 'string') ? channelInfo.game_name : '';
  const gameId = (channelInfo && channelInfo.game_id !== undefined && channelInfo.game_id !== null)
    ? String(channelInfo.game_id)
    : '';

  if (lblTwitchCurrentTitle) {
    lblTwitchCurrentTitle.textContent = titleText || (channelInfo ? '(未設定)' : '-');
  }
  if (lblTwitchCurrentCategory) {
    if (gameName && gameId) {
      lblTwitchCurrentCategory.textContent = `${gameName} (${gameId})`;
    } else if (gameName || gameId) {
      lblTwitchCurrentCategory.textContent = gameName || gameId;
    } else {
      lblTwitchCurrentCategory.textContent = channelInfo ? '(未設定)' : '-';
    }
  }
  if (inpTwitchTitle && channelInfo) {
    if (syncTitleInput || (document.activeElement !== inpTwitchTitle && !inpTwitchTitle.dataset.edited)) {
      inpTwitchTitle.value = titleText;
      if (syncTitleInput) delete inpTwitchTitle.dataset.edited;
    }
  }
}

function applyTwitchStatus(st) {
  if (!st || typeof st !== 'object') return;
  if (st.config_status) {
    applyConfigStatus(st.config_status, { source: 'twitch_status' });
  }
  const configured = Boolean(st.configured);
  const tokenInfo = (st.token_info && typeof st.token_info === 'object') ? st.token_info : {};
  const hasScopeDetail = Array.isArray(tokenInfo.missing_scopes);
  const tokenValid = Boolean(tokenInfo.valid);
  const missingScopes = hasScopeDetail ? tokenInfo.missing_scopes : [];
  const hasManageBroadcast = tokenValid && hasScopeDetail && !missingScopes.includes('channel:manage:broadcast');
  const channelInfo = (st.channel_info && typeof st.channel_info === 'object') ? st.channel_info : null;

  clearTwitchChannelError();

  if (!hasScopeDetail) {
    if (lblTwitchAuthStatus) {
      lblTwitchAuthStatus.textContent = '🔒 API トークンが必要です（LAN からの操作にはトークン設定が必要）';
    }
    if (btnTwitchAuth) btnTwitchAuth.style.display = 'none';
    if (twitchChannelControls) twitchChannelControls.style.display = 'none';
    twitchCategorySearchSeq += 1;
    updateCurrentTwitchChannelInfo(null);
    return;
  }

  if (!configured) {
    if (lblTwitchAuthStatus) {
      lblTwitchAuthStatus.textContent = (currentConfigStatus.status === 'corrupt')
        ? '⚠️ 設定ファイル (data/twitch_config.json) を読み込めていないため未設定扱いになっています（上部のエラー案内を確認してください）'
        : '未設定（data/twitch_config.json に Client ID / Access Token を設定してください）';
    }
    if (btnTwitchAuth) btnTwitchAuth.style.display = 'none';
    if (twitchChannelControls) twitchChannelControls.style.display = 'none';
    twitchCategorySearchSeq += 1;
    updateCurrentTwitchChannelInfo(null);
    return;
  }

  if (!tokenValid) {
    if (tokenInfo.error) {
      if (lblTwitchAuthStatus) {
        lblTwitchAuthStatus.textContent = `⚠️ トークン検証エラー (${tokenInfo.error})`;
      }
      if (btnTwitchAuth) {
        btnTwitchAuth.textContent = '🔑 Twitch 認可';
        btnTwitchAuth.style.display = 'inline-block';
      }
    } else {
      if (lblTwitchAuthStatus) {
        lblTwitchAuthStatus.textContent = '⚠️ 未認可またはトークン期限切れ（Twitch 認可が必要です）';
      }
      if (btnTwitchAuth) {
        btnTwitchAuth.textContent = '🔑 Twitch 認可';
        btnTwitchAuth.style.display = 'inline-block';
      }
    }
    if (twitchChannelControls) twitchChannelControls.style.display = 'none';
    twitchCategorySearchSeq += 1;
    updateCurrentTwitchChannelInfo(null);
    return;
  }

  if (!hasManageBroadcast) {
    if (lblTwitchAuthStatus) {
      lblTwitchAuthStatus.textContent = '⚠️ スコープ不足（channel:manage:broadcast が未認可です）';
    }
    if (btnTwitchAuth) {
      btnTwitchAuth.textContent = '🔑 Twitch 再認可（全スコープ）';
      btnTwitchAuth.style.display = 'inline-block';
    }
    if (twitchChannelControls) twitchChannelControls.style.display = 'none';
    twitchCategorySearchSeq += 1;
    updateCurrentTwitchChannelInfo(channelInfo);
    return;
  }

  const accountName = tokenInfo.login || (channelInfo && (channelInfo.broadcaster_name || channelInfo.broadcaster_login)) || st.channel_name || '認可済み';
  if (lblTwitchAuthStatus) {
    lblTwitchAuthStatus.textContent = `✅ 認可済み (${accountName})`;
  }
  if (btnTwitchAuth) btnTwitchAuth.style.display = 'none';
  if (twitchChannelControls) twitchChannelControls.style.display = 'flex';
  updateCurrentTwitchChannelInfo(channelInfo);
}

async function loadTwitchStatus(forceRefresh = false) {
  if (!twitchChannelSection) return;
  const seq = ++twitchStatusSeq;
  if (btnTwitchRefresh) btnTwitchRefresh.disabled = true;
  try {
    const url = forceRefresh
      ? `${API_BASE}/api/status?refresh=1`
      : `${API_BASE}/api/status`;
    const res = await authFetch(url, { cache: 'no-store' });
    if (seq !== twitchStatusSeq) return;
    if (!res.ok) {
      if (res.status === 401 || res.status === 403) {
        if (lblTwitchAuthStatus) {
          lblTwitchAuthStatus.textContent = '🔒 API トークンが必要です（LAN からの操作にはトークン設定が必要）';
        }
        if (btnTwitchAuth) btnTwitchAuth.style.display = 'none';
        if (twitchChannelControls) twitchChannelControls.style.display = 'none';
        updateCurrentTwitchChannelInfo(null);
        if (forceRefresh) {
          showTwitchChannelError(`API トークンが必要です (HTTP ${res.status})`);
          setLog(`🔒 Twitch 配信情報の再取得に失敗しました (HTTP ${res.status})`);
        }
        return;
      }
      if (lblTwitchAuthStatus) {
        lblTwitchAuthStatus.textContent = `⚠️ ステータス取得エラー (HTTP ${res.status})`;
      }
      if (forceRefresh) {
        showTwitchChannelError(`Twitch 配信情報の再取得に失敗しました (HTTP ${res.status})`);
        setLog(`⚠️ Twitch 配信情報の再取得に失敗しました (HTTP ${res.status})`);
      }
      return;
    }
    const st = await res.json();
    if (seq !== twitchStatusSeq) return;
    applyTwitchStatus(st);
    if (forceRefresh) {
      setLog('🔄 Twitch 配信情報を再取得しました');
    }
  } catch (e) {
    if (forceRefresh && seq === twitchStatusSeq) {
      const msg = (e && e.message) ? e.message : '通信エラー';
      showTwitchChannelError(`Twitch 配信情報の再取得に失敗しました: ${msg}`);
      setLog(`⚠️ Twitch 配信情報の再取得エラー: ${msg}`);
    }
    // 初期ロード時のオフライン環境ではサイレントに留める
  } finally {
    if (seq === twitchStatusSeq && btnTwitchRefresh) {
      btnTwitchRefresh.disabled = false;
    }
  }
}

if (btnTwitchRefresh) {
  btnTwitchRefresh.addEventListener('click', () => {
    loadTwitchStatus(true);
  });
}

if (btnTwitchAuth) {
  btnTwitchAuth.addEventListener('click', () => {
    clearTwitchChannelError();
    window.open(`${API_BASE}/api/twitch/auth`, '_blank', 'width=540,height=720');
  });
}

if (inpTwitchTitle) {
  inpTwitchTitle.addEventListener('input', () => {
    inpTwitchTitle.dataset.edited = '1';
  });
}

if (formTwitchTitle) {
  formTwitchTitle.addEventListener('submit', async (e) => {
    e.preventDefault();
    if (isUpdatingTwitchTitle) return;
    const title = inpTwitchTitle ? inpTwitchTitle.value.trim() : '';
    if (!title) {
      showTwitchChannelError('配信タイトルを入力してください。');
      return;
    }
    if (title.length > 140) {
      showTwitchChannelError('配信タイトルは 140 文字以内で入力してください。');
      return;
    }
    isUpdatingTwitchTitle = true;
    if (btnTwitchSetTitle) btnTwitchSetTitle.disabled = true;
    clearTwitchChannelError();
    try {
      const res = await authFetch(`${API_BASE}/api/twitch/set-title`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ title })
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        showTwitchChannelError(data.error || `タイトル更新に失敗しました (HTTP ${res.status})`);
        setLog(`⚠️ Twitch タイトル更新に失敗しました (HTTP ${res.status})`);
        return;
      }
      if (data.channel_info) {
        updateCurrentTwitchChannelInfo(data.channel_info, true);
      } else {
        if (inpTwitchTitle) delete inpTwitchTitle.dataset.edited;
        if (lblTwitchCurrentTitle) lblTwitchCurrentTitle.textContent = title;
      }
      setLog(`🟣 Twitch 配信タイトルを更新しました: ${title}`);
    } catch (e) {
      showTwitchChannelError(`タイトル更新エラー: ${e.message}`);
    } finally {
      isUpdatingTwitchTitle = false;
      if (btnTwitchSetTitle) btnTwitchSetTitle.disabled = false;
    }
  });
}

function renderTwitchCategoryOptions(categories) {
  if (!selTwitchCategory) return;
  selTwitchCategory.textContent = '';
  for (const cat of categories) {
    if (!cat || !cat.id || !cat.name) continue;
    const opt = document.createElement('option');
    opt.value = String(cat.id);
    opt.textContent = String(cat.name);
    selTwitchCategory.appendChild(opt);
  }
}

async function searchTwitchCategories() {
  if (!inpTwitchCategoryQuery) return;
  const q = inpTwitchCategoryQuery.value.trim();
  clearTwitchChannelError();
  if (!q) {
    twitchCategorySearchSeq += 1;
    if (lblTwitchCategorySearchStatus) lblTwitchCategorySearchStatus.style.display = 'none';
    showTwitchChannelError('検索キーワードを入力してください。');
    return;
  }
  if (q.length > 100 || /[\x00-\x1f\x7f]/.test(q)) {
    twitchCategorySearchSeq += 1;
    if (lblTwitchCategorySearchStatus) lblTwitchCategorySearchStatus.style.display = 'none';
    showTwitchChannelError('検索キーワードは制御文字を除く 1〜100 文字で入力してください。');
    return;
  }

  const seq = ++twitchCategorySearchSeq;
  if (lblTwitchCategorySearchStatus) {
    lblTwitchCategorySearchStatus.textContent = '🔍 カテゴリを検索中...';
    lblTwitchCategorySearchStatus.style.display = 'block';
  }

  try {
    const res = await authFetch(
      `${API_BASE}/api/twitch/categories?q=${encodeURIComponent(q)}&first=20`,
      { cache: 'no-store' }
    );
    if (seq !== twitchCategorySearchSeq) return;
    const data = await res.json().catch(() => ({}));
    if (seq !== twitchCategorySearchSeq) return;
    if (!res.ok) {
      if (lblTwitchCategorySearchStatus) {
        lblTwitchCategorySearchStatus.style.display = 'none';
      }
      showTwitchChannelError(data.error || `カテゴリ検索に失敗しました (HTTP ${res.status})`);
      return;
    }
    const categories = Array.isArray(data.categories) ? data.categories : [];
    renderTwitchCategoryOptions(categories);
    if (categories.length === 0) {
      if (twitchCategorySelectRow) twitchCategorySelectRow.style.display = 'none';
      if (lblTwitchCategorySearchStatus) {
        lblTwitchCategorySearchStatus.textContent = '該当するカテゴリが見つかりませんでした。';
        lblTwitchCategorySearchStatus.style.display = 'block';
      }
      return;
    }
    if (twitchCategorySelectRow) twitchCategorySelectRow.style.display = 'flex';
    if (btnTwitchSetCategory) btnTwitchSetCategory.disabled = false;
    if (lblTwitchCategorySearchStatus) {
      lblTwitchCategorySearchStatus.textContent = `🔍 ${categories.length} 件のカテゴリが見つかりました`;
      lblTwitchCategorySearchStatus.style.display = 'block';
    }
  } catch (e) {
    if (seq !== twitchCategorySearchSeq) return;
    if (lblTwitchCategorySearchStatus) {
      lblTwitchCategorySearchStatus.style.display = 'none';
    }
    showTwitchChannelError(`カテゴリ検索エラー: ${e.message}`);
  }
}

if (btnTwitchCategorySearch) {
  btnTwitchCategorySearch.addEventListener('click', searchTwitchCategories);
}

if (inpTwitchCategoryQuery) {
  inpTwitchCategoryQuery.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.isComposing && e.keyCode !== 229) {
      e.preventDefault();
      searchTwitchCategories();
    }
  });
}

if (btnTwitchSetCategory) {
  btnTwitchSetCategory.addEventListener('click', async () => {
    if (isUpdatingTwitchCategory || !selTwitchCategory) return;
    const gameId = selTwitchCategory.value ? selTwitchCategory.value.trim() : '';
    if (!gameId) {
      showTwitchChannelError('変更するカテゴリを選択してください。');
      return;
    }
    const selectedOpt = selTwitchCategory.options[selTwitchCategory.selectedIndex];
    const gameName = selectedOpt ? selectedOpt.textContent : gameId;

    isUpdatingTwitchCategory = true;
    btnTwitchSetCategory.disabled = true;
    clearTwitchChannelError();
    try {
      const res = await authFetch(`${API_BASE}/api/twitch/set-category`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ game_id: gameId })
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        showTwitchChannelError(data.error || `カテゴリ変更に失敗しました (HTTP ${res.status})`);
        setLog(`⚠️ Twitch カテゴリ変更に失敗しました (HTTP ${res.status})`);
        return;
      }
      if (data.channel_info) {
        updateCurrentTwitchChannelInfo(data.channel_info, false);
      } else if (lblTwitchCurrentCategory) {
        lblTwitchCurrentCategory.textContent = `${gameName} (${gameId})`;
      }
      setLog(`🟣 Twitch 配信カテゴリを変更しました: ${gameName}`);
    } catch (e) {
      showTwitchChannelError(`カテゴリ変更エラー: ${e.message}`);
    } finally {
      isUpdatingTwitchCategory = false;
      btnTwitchSetCategory.disabled = false;
    }
  });
}

async function pollViewerStatus() {
  try {
    const res = await fetch(`${API_BASE}/api/comment-viewer/status`, { cache: 'no-store' });
    if (!res.ok) return;
    const st = await res.json();
    if (st.config_status) {
      applyConfigStatus(st.config_status, { source: 'viewer' });
    }
    if (!st.alive) {
      setDot(dotIrc, '', '本体未起動 / 応答なし (不明・停止)');
      setDot(dotEventSub, '', '本体未起動 / 応答なし (不明・停止)');
      setDot(dotVoicevox, '', '本体未起動 / 応答なし (不明・停止)');
      setDot(dotTranslate, '', '本体未起動 / 応答なし (不明・停止)');
      if (scopeWarningBox) scopeWarningBox.classList.remove('visible');
      return;
    }
    const mapState = (s) => (s === 'ok' ? 'ok' : s === 'warn' ? 'warn' : s === 'err' ? 'err' : '');
    setDot(dotIrc, mapState(st.irc), `Twitch IRC: ${st.irc}`);
    setDot(dotEventSub, mapState(st.eventsub), `EventSub: ${st.eventsub}`);
    setDot(dotVoicevox, mapState(st.voicevox), `VOICEVOX: ${st.voicevox}`);
    setDot(dotTranslate, mapState(st.translate), `翻訳: ${st.translate}`);
    if (scopeWarningBox) {
      scopeWarningBox.classList.toggle('visible', Boolean(st.scope_warning));
    }
  } catch (e) {
    setDot(dotIrc, 'err', 'サーバー接続エラー');
  }
}

async function pollYouTubeStatus() {
  try {
    const res = await fetch(`${API_BASE}/api/youtube/poll?since=-1`, { cache: 'no-store' });
    if (!res.ok) return;
    const data = await res.json();
    if (data.status === 'live') {
      setDot(dotYouTube, 'ok', `YouTube Live 接続中 (${data.video_id || ''})`);
      if (lblYtStatus) lblYtStatus.textContent = `接続中 (${data.video_id || 'LIVE'})`;
    } else if (data.status === 'offline' || data.status === 'connecting' || data.status === 'idle') {
      setDot(dotYouTube, 'warn', 'YouTube Live 配信待機中');
      if (lblYtStatus) lblYtStatus.textContent = `配信待機中 (${data.youtube_handle || '@your_channel'})`;
    } else {
      setDot(dotYouTube, '', data.error || '未接続');
      if (lblYtStatus) lblYtStatus.textContent = data.error || '未接続';
    }
  } catch (e) {
    setDot(dotYouTube, 'err', 'YouTube ステータス取得失敗');
  }
}

async function pollTwitCastingStatus() {
  if (!twitCastingSection && !dotTwitCasting) return;
  try {
    const res = await fetch(`${API_BASE}/api/twitcasting/poll?since=-1`, { cache: 'no-store' });
    if (res.status === 404) {
      setDot(dotTwitCasting, '', 'このサーバー構成では無効です');
      if (lblTcStatus) lblTcStatus.textContent = 'このサーバー構成では無効です';
      lastTwitCastingState = { unavailable: true, hasClientCreds: false };
      updateTwitCastingAuthButton();
      if (tcTokenWarning) tcTokenWarning.classList.remove('visible');
      if (tcSetupGuide) tcSetupGuide.style.display = 'none';
      return;
    }
    if (!res.ok) return;
    const data = await res.json();
    if (data.config_status) {
      applyConfigStatus(data.config_status, { source: 'twitcasting' });
    }
    const status = data.status || 'unconfigured';
    const hasClientCreds = Boolean(data.has_client_credentials);
    const userId = data.twitcasting_user_id || '';

    if (inpTcUserId && document.activeElement !== inpTcUserId && !inpTcUserId.dataset.edited && userId) {
      inpTcUserId.value = userId;
    }
    lastTwitCastingState = { unavailable: false, hasClientCreds };
    updateTwitCastingAuthButton();
    if (tcSetupGuide) {
      tcSetupGuide.style.display = (hasClientCreds && currentConfigStatus.status !== 'corrupt') ? 'none' : 'block';
    }

    if (status === 'live') {
      setDot(dotTwitCasting, 'ok', `ツイキャス配信中 (${data.movie_id || ''})`);
      if (lblTcStatus) lblTcStatus.textContent = `配信中 (${data.movie_id || 'LIVE'})`;
    } else if (status === 'offline' || status === 'idle') {
      setDot(dotTwitCasting, 'warn', 'ツイキャス配信待機中');
      if (lblTcStatus) lblTcStatus.textContent = `配信待機中 (${userId || 'offline'})`;
    } else if (status === 'auth_error') {
      setDot(dotTwitCasting, 'err', data.error || '認証失効（再認可が必要）');
      if (lblTcStatus) lblTcStatus.textContent = '⚠️ トークン失効（再認可が必要です）';
    } else if (status === 'error') {
      setDot(dotTwitCasting, 'err', data.error || 'エラー');
      if (lblTcStatus) lblTcStatus.textContent = data.error || 'エラー';
    } else if (status === 'disabled') {
      setDot(dotTwitCasting, '', '無効 (viewer_settings.twitcasting_enabled=false)');
      if (lblTcStatus) lblTcStatus.textContent = '無効';
    } else {
      setDot(dotTwitCasting, '', currentConfigStatus.status === 'corrupt' ? '設定ファイル読込エラー' : '未設定');
      if (lblTcStatus) {
        if (currentConfigStatus.status === 'corrupt') {
          lblTcStatus.textContent = '⚠️ 設定ファイル読込エラー（data/twitch_config.json を修正してください）';
        } else {
          lblTcStatus.textContent = hasClientCreds
            ? '未認可（「🔑 ツイキャス認可 / 再認可」を実行してください）'
            : '未設定（data/twitch_config.json に Client ID / Secret を記入）';
        }
      }
    }

    if (tcTokenWarning && lblTcTokenWarning) {
      if (status === 'auth_error') {
        lblTcTokenWarning.textContent = data.error || '⚠️ ツイキャスのアクセストークンが失効しました。「🔑 ツイキャス認可 / 再認可」から再認可してください。';
        tcTokenWarning.classList.add('visible');
      } else if (data.token_expiring_soon && data.token_expires_at) {
        const expDate = new Date(Number(data.token_expires_at) * 1000).toLocaleDateString('ja-JP');
        lblTcTokenWarning.textContent = `⚠️ ツイキャスのアクセストークン有効期限（${expDate}）が14日以内です。「🔑 ツイキャス認可 / 再認可」から更新してください。`;
        tcTokenWarning.classList.add('visible');
      } else {
        tcTokenWarning.classList.remove('visible');
      }
    }
  } catch (e) {
    setDot(dotTwitCasting, 'err', 'ツイキャス ステータス取得失敗');
  }
}

async function reloadSpeakers() {
  try {
    const res = await fetch(`${API_BASE}/api/voicevox/speakers`, { cache: 'no-store' });
    if (!res.ok) return;
    const data = await res.json();
    if (!Array.isArray(data.speakers) || !selSpeaker) return;
    const prev = selSpeaker.value;
    selSpeaker.innerHTML = '';
    for (const sp of data.speakers) {
      const opt = document.createElement('option');
      opt.value = String(sp.id);
      opt.textContent = sp.name || `${sp.speaker_name || ''} (${sp.style_name || ''})`;
      selSpeaker.appendChild(opt);
    }
    if (prev) selSpeaker.value = prev;
    setLog('🔊 VOICEVOX 話者リストを更新しました');
  } catch (e) {
    setLog('⚠️ VOICEVOX 話者リストの取得に失敗しました');
  }
}

if (btnReloadSpeakers) btnReloadSpeakers.addEventListener('click', reloadSpeakers);

if (btnOauthUpgrade) {
  btnOauthUpgrade.addEventListener('click', () => {
    window.open(`${API_BASE}/api/twitch/auth`, '_blank', 'width=540,height=720');
  });
}

if (inpYtHandle) {
  inpYtHandle.addEventListener('input', () => { inpYtHandle.dataset.edited = '1'; });
}
if (btnYtSave) {
  btnYtSave.addEventListener('click', async () => {
    const val = (inpYtHandle ? inpYtHandle.value : '').trim();
    const isVideoTarget = val.includes('youtube.com') || val.includes('youtu.be') || (!val.startsWith('@') && val.length === 11);
    const body = isVideoTarget
      ? { youtube_video_id: val }
      : { youtube_handle: val, youtube_video_id: '' };
    try {
      const res = await authFetch(`${API_BASE}/api/twitch/save-config`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body)
      });
      if (!res.ok) {
        const errData = await res.json().catch(() => ({}));
        if (errData.config_status) {
          applyConfigStatus(errData.config_status, { triggerRefresh: false });
        }
        setLog(`⚠️ YouTube 接続先の保存に失敗しました: ${errData.error || `HTTP ${res.status}`}`);
        return;
      }
      if (inpYtHandle) delete inpYtHandle.dataset.edited;
      await authFetch(`${API_BASE}/api/youtube/reconnect`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body)
      });
      setLog(`▶️ YouTube 接続先を保存・再接続しました: ${val}`);
      try {
        const syncCh = new BroadcastChannel('obs_widgets_config_sync_v1');
        syncCh.postMessage({ type: 'config_updated' });
        syncCh.close();
      } catch (e) {}
      pollYouTubeStatus();
    } catch (e) {
      setLog(`⚠️ YouTube 接続先保存エラー: ${e.message}`);
    }
  });
}
if (btnYtReconnect) {
  btnYtReconnect.addEventListener('click', async () => {
    try {
      const res = await authFetch(`${API_BASE}/api/youtube/reconnect`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: '{}'
      });
      if (!res.ok) {
        setLog(`⚠️ YouTube 再検出に失敗しました (HTTP ${res.status})`);
        return;
      }
      setLog('🔄 YouTube Live の再検出を実行しました');
      pollYouTubeStatus();
    } catch (e) {
      setLog(`⚠️ YouTube 再検出エラー: ${e.message}`);
    }
  });
}

if (inpTcUserId) {
  inpTcUserId.addEventListener('input', () => { inpTcUserId.dataset.edited = '1'; });
}
if (btnTcAuth) {
  btnTcAuth.addEventListener('click', () => {
    if (btnTcAuth.disabled) return;
    window.open(`${API_BASE}/api/twitcasting/auth`, '_blank', 'width=560,height=720');
  });
}
if (btnTcSave) {
  btnTcSave.addEventListener('click', async () => {
    const val = (inpTcUserId ? inpTcUserId.value : '').trim();
    try {
      const res = await authFetch(`${API_BASE}/api/twitcasting/reconnect`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ twitcasting_user_id: val })
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        if (data.config_status) {
          applyConfigStatus(data.config_status, { triggerRefresh: false });
        }
        setLog(`⚠️ ツイキャス設定の保存に失敗しました: ${data.error || `HTTP ${res.status}`}`);
        return;
      }
      if (inpTcUserId) delete inpTcUserId.dataset.edited;
      setLog(`🔵 ツイキャス対象ユーザーIDを保存・再接続しました: ${val || '(空)'}`);
      try {
        const syncCh = new BroadcastChannel('obs_widgets_config_sync_v1');
        syncCh.postMessage({ type: 'config_updated' });
        syncCh.close();
      } catch (e) {}
      pollTwitCastingStatus();
    } catch (e) {
      setLog(`⚠️ ツイキャス設定保存エラー: ${e.message}`);
    }
  });
}
if (btnTcReconnect) {
  btnTcReconnect.addEventListener('click', async () => {
    try {
      const res = await authFetch(`${API_BASE}/api/twitcasting/reconnect`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: '{}'
      });
      if (!res.ok) {
        setLog(`⚠️ ツイキャス再検出に失敗しました (HTTP ${res.status})`);
        return;
      }
      setLog('🔄 ツイキャスの再検出を実行しました');
      pollTwitCastingStatus();
    } catch (e) {
      setLog(`⚠️ ツイキャス再検出エラー: ${e.message}`);
    }
  });
}

async function pollSubtitleLang() {
  try {
    const res = await fetch(`${API_BASE}/api/subtitle/lang`, { cache: 'no-store' });
    if (!res.ok || !lblJimakuLang) return;
    const data = await res.json();
    if (data && data.label) {
      lblJimakuLang.textContent = data.label;
    } else if (data && data.lang) {
      lblJimakuLang.textContent = `現在: ${String(data.lang).toUpperCase()}`;
    }
  } catch (e) {}
}

if (btnResetJimakuLang) {
  btnResetJimakuLang.addEventListener('click', async () => {
    await authFetch(`${API_BASE}/api/subtitle/lang`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ lang: 'en', reason: 'manual_reset' })
    }).catch(() => {});
    if (lblJimakuLang) lblJimakuLang.textContent = '英語 (EN / デフォルト)';
    setLog('🎬 字幕ちゃん翻訳言語を英語に戻しました');
  });
}

async function sendViewerCommand(payload, successMsg) {
  try {
    const res = await authFetch(`${API_BASE}/api/comment-viewer/command`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
    if (!res.ok) {
      setLog(`⚠️ コマンド送信に失敗しました (HTTP ${res.status})`);
      return;
    }
    setLog(successMsg);
  } catch (e) {
    setLog(`⚠️ コマンド送信エラー: ${e.message}`);
  }
}

document.querySelectorAll('[data-test]').forEach((btn) => {
  btn.addEventListener('click', () => {
    const testKind = btn.getAttribute('data-test');
    if (!testKind) return;
    sendViewerCommand({ type: 'test_trigger', testKind }, `🧪 テスト発火を送信しました: ${testKind}`);
  });
});

if (btnClearFeed) {
  btnClearFeed.addEventListener('click', () => {
    sendViewerCommand({ type: 'clear_feed' }, '🧹 画面クリアを送信しました');
  });
}

/* ========================================================
 * ユーザー台帳（CRM 第1弾）
 * ======================================================== */
function formatDateShort(iso) {
  if (!iso) return '-';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString('ja-JP', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' });
}

function renderUsersTable() {
  if (!userLedgerTbody) return;
  const q = (inpUserSearch ? inpUserSearch.value : '').trim().toLowerCase();
  const onlyNamed = Boolean(chkOnlyNamed && chkOnlyNamed.checked);

  const filtered = allUsers.filter((u) => {
    if (onlyNamed && !(u.call_name || '').trim()) return false;
    if (!q) return true;
    return (
      String(u.display_name || '').toLowerCase().includes(q) ||
      String(u.call_name || '').toLowerCase().includes(q) ||
      String(u.memo || '').toLowerCase().includes(q) ||
      String(u.user_id || '').toLowerCase().includes(q)
    );
  });

  if (filtered.length === 0) {
    userLedgerTbody.innerHTML = '<tr><td colspan="6" class="muted">該当するユーザーはいません</td></tr>';
    return;
  }

  userLedgerTbody.innerHTML = '';
  for (const u of filtered) {
    const tr = document.createElement('tr');

    const tdPf = document.createElement('td');
    const badge = document.createElement('span');
    const pfClass = u.platform === 'youtube' ? 'youtube' : (u.platform === 'twitcasting' ? 'twitcasting' : 'twitch');
    badge.className = `badge badge-${pfClass}`;
    badge.textContent = u.platform;
    const idDiv = document.createElement('div');
    idDiv.className = 'muted';
    idDiv.textContent = u.user_id;
    tdPf.appendChild(badge);
    tdPf.appendChild(idDiv);

    const tdDisp = document.createElement('td');
    tdDisp.textContent = u.display_name || u.user_id;

    const tdCall = document.createElement('td');
    const inpCall = document.createElement('input');
    inpCall.type = 'text';
    inpCall.value = u.call_name || '';
    inpCall.placeholder = '未登録 (自動)';
    inpCall.style.width = '120px';
    tdCall.appendChild(inpCall);

    const tdMemo = document.createElement('td');
    const inpMemo = document.createElement('input');
    inpMemo.type = 'text';
    inpMemo.value = u.memo || '';
    inpMemo.placeholder = 'メモ';
    inpMemo.style.width = '150px';
    tdMemo.appendChild(inpMemo);

    const tdStats = document.createElement('td');
    const divCount = document.createElement('div');
    divCount.textContent = `${Number(u.comment_count || 0)}回`;
    const divDate = document.createElement('div');
    divDate.className = 'muted';
    divDate.textContent = formatDateShort(u.last_seen_at);
    tdStats.appendChild(divCount);
    tdStats.appendChild(divDate);

    const tdOps = document.createElement('td');
    tdOps.style.whiteSpace = 'nowrap';
    const btnSave = document.createElement('button');
    btnSave.type = 'button';
    btnSave.className = 'btn btn-primary';
    btnSave.textContent = '保存';
    btnSave.style.marginRight = '4px';
    btnSave.addEventListener('click', async () => {
      await updateUser(u.platform, u.user_id, inpCall.value, inpMemo.value);
    });
    const btnDel = document.createElement('button');
    btnDel.type = 'button';
    btnDel.className = 'btn btn-danger';
    btnDel.textContent = '削除';
    btnDel.addEventListener('click', async () => {
      await deleteUser(u.platform, u.user_id);
    });
    tdOps.appendChild(btnSave);
    tdOps.appendChild(btnDel);

    tr.appendChild(tdPf);
    tr.appendChild(tdDisp);
    tr.appendChild(tdCall);
    tr.appendChild(tdMemo);
    tr.appendChild(tdStats);
    tr.appendChild(tdOps);
    userLedgerTbody.appendChild(tr);
  }
}

async function loadUsers() {
  try {
    const res = await authFetch(`${API_BASE}/api/comment-viewer/users`, { cache: 'no-store' });
    if (!res.ok) return;
    const data = await res.json();
    allUsers = Array.isArray(data.users) ? data.users : [];
    renderUsersTable();
  } catch (e) {
    setLog('⚠️ ユーザー台帳の読み込みに失敗しました');
  }
}

async function updateUser(platform, userId, callName, memo, displayName) {
  const payload = { platform, user_id: userId, call_name: callName, memo };
  if (displayName !== undefined) payload.display_name = displayName;
  try {
    const res = await authFetch(`${API_BASE}/api/comment-viewer/users/update`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
    if (res.ok) {
      setLog(`✅ 台帳を更新しました: ${platform}:${userId}`);
      if (controlChannel) {
        try { controlChannel.postMessage({ type: 'users_updated' }); } catch (e) {}
      }
      await loadUsers();
      return true;
    }
    setLog(`⚠️ 台帳の更新に失敗しました (HTTP ${res.status})`);
    return false;
  } catch (e) {
    setLog(`⚠️ 台帳の更新エラー: ${e.message}`);
    return false;
  }
}

async function deleteUser(platform, userId) {
  try {
    const res = await authFetch(`${API_BASE}/api/comment-viewer/users/delete`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ platform, user_id: userId })
    });
    if (res.ok) {
      setLog(`🗑️ 台帳から削除しました: ${platform}:${userId}`);
      if (controlChannel) {
        try { controlChannel.postMessage({ type: 'users_updated' }); } catch (e) {}
      }
      await loadUsers();
      return true;
    }
    setLog(`⚠️ 台帳の削除に失敗しました (HTTP ${res.status})`);
    return false;
  } catch (e) {
    setLog(`⚠️ 台帳の削除エラー: ${e.message}`);
    return false;
  }
}

if (formAddUser) {
  formAddUser.addEventListener('submit', async (e) => {
    e.preventDefault();
    const platform = document.getElementById('add-platform').value;
    const userId = document.getElementById('add-user-id').value.trim();
    const displayName = document.getElementById('add-display-name').value.trim();
    const callName = document.getElementById('add-call-name').value.trim();
    const memo = document.getElementById('add-memo').value.trim();
    if (!userId) return;
    const ok = await updateUser(platform, userId, callName, memo, displayName);
    if (ok) formAddUser.reset();
  });
}

if (inpUserSearch) inpUserSearch.addEventListener('input', renderUsersTable);
if (chkOnlyNamed) chkOnlyNamed.addEventListener('change', renderUsersTable);
if (btnRefreshUsers) btnRefreshUsers.addEventListener('click', loadUsers);

/* ========================================================
 * YouTube 枠作成・既存ストリーム選択（API 連携）
 * ======================================================== */
const YT_ERROR_CATEGORY_LABELS = {
  auth_expired: '認証失効',
  quota_exceeded: 'クォータ超過',
  invalid_input: '入力不正',
  other: 'その他'
};
let isLoadingYtStreams = false;
let isSavingYtStream = false;
let isCreatingYtBroadcast = false;
let loadedYtStreams = [];
let currentYtStreamSelected = false;

function clearYouTubeLiveError() {
  if (ytLiveErrorBox) ytLiveErrorBox.classList.remove('visible');
  if (lblYtLiveErrorCat) lblYtLiveErrorCat.textContent = '';
  if (lblYtLiveErrorMsg) lblYtLiveErrorMsg.textContent = '';
}

function showYouTubeLiveError(category, label, message) {
  const catText = label || YT_ERROR_CATEGORY_LABELS[category] || 'その他';
  if (lblYtLiveErrorCat) lblYtLiveErrorCat.textContent = `[${catText}]`;
  if (lblYtLiveErrorMsg) lblYtLiveErrorMsg.textContent = String(message || '不明なエラーが発生しました');
  if (ytLiveErrorBox) ytLiveErrorBox.classList.add('visible');
}

function clearYouTubeLiveWarning() {
  if (ytLiveWarningBox) ytLiveWarningBox.classList.remove('visible');
  if (lblYtLiveWarningTitle) lblYtLiveWarningTitle.textContent = '';
  if (lblYtLiveWarningMsg) lblYtLiveWarningMsg.textContent = '';
}

function showYouTubeLiveWarnings(warnings) {
  if (!Array.isArray(warnings) || warnings.length === 0) {
    clearYouTubeLiveWarning();
    return;
  }
  const messages = [];
  let titleText = '⚠️ 一部の処理で警告が発生しました';
  for (const w of warnings) {
    if (!w || typeof w !== 'object') continue;
    if (w.error_label && warnings.length === 1) {
      titleText = `⚠️ [${String(w.error_label)}]`;
    }
    if (w.message) {
      messages.push(String(w.message));
    }
  }
  if (messages.length === 0) {
    clearYouTubeLiveWarning();
    return;
  }
  if (lblYtLiveWarningTitle) lblYtLiveWarningTitle.textContent = titleText;
  if (lblYtLiveWarningMsg) lblYtLiveWarningMsg.textContent = messages.join('\n');
  if (ytLiveWarningBox) ytLiveWarningBox.classList.add('visible');
}

function renderYtCategoryOptions(categories) {
  if (!selYtBroadcastCategory) return;
  const prevValue = selYtBroadcastCategory.value;
  selYtBroadcastCategory.textContent = '';

  const defaultOpt = document.createElement('option');
  defaultOpt.value = '';
  defaultOpt.textContent = '指定しない（チャンネル既定のまま）';
  selYtBroadcastCategory.appendChild(defaultOpt);

  if (Array.isArray(categories)) {
    for (const cat of categories) {
      if (!cat || !cat.id) continue;
      const opt = document.createElement('option');
      opt.value = String(cat.id);
      opt.textContent = String(cat.title || cat.id);
      selYtBroadcastCategory.appendChild(opt);
    }
  }

  const hasPrev = prevValue && Array.from(selYtBroadcastCategory.options).some((o) => o.value === prevValue);
  selYtBroadcastCategory.value = hasPrev ? prevValue : '';
}

function formatYtStreamOptionLabel(stream) {
  const title = (stream && stream.title) ? String(stream.title).trim() : '(無題)';
  const created = (stream && stream.published_at) ? String(stream.published_at).trim() : '日時不明';
  const statusParts = [];
  if (stream && stream.stream_status) statusParts.push(String(stream.stream_status).trim());
  if (stream && stream.health_status) statusParts.push(String(stream.health_status).trim());
  const statusText = statusParts.length ? statusParts.join(' / ') : '状態不明';
  return `${title} / ${created} / ${statusText}`;
}

function renderYtStreamOptions(streams, selectedStreamId) {
  if (!selYtStream) return;
  selYtStream.textContent = '';
  let matched = false;
  for (const s of streams) {
    if (!s || !s.stream_id) continue;
    const opt = document.createElement('option');
    opt.value = String(s.stream_id);
    opt.textContent = formatYtStreamOptionLabel(s);
    if (selectedStreamId && opt.value === selectedStreamId) {
      opt.selected = true;
      matched = true;
    }
    selYtStream.appendChild(opt);
  }
  if (!matched && selYtStream.options.length > 0) {
    selYtStream.selectedIndex = 0;
  }
}

function isSafeYouTubeWatchUrl(url) {
  return typeof url === 'string' && /^https:\/\/www\.youtube\.com\/watch\?v=[A-Za-z0-9_-]+$/.test(url);
}

function renderLastBroadcast(bc) {
  if (!ytLastBroadcastBox) return;
  if (!bc || !bc.broadcast_id) {
    ytLastBroadcastBox.classList.remove('visible');
    if (lblYtBcCategory) lblYtBcCategory.textContent = '';
    return;
  }
  if (lblYtBcTitle) lblYtBcTitle.textContent = bc.title || '';
  if (lblYtBcState) {
    const parts = [bc.life_cycle_status || 'ready', bc.privacy_status || 'public'].filter(Boolean);
    lblYtBcState.textContent = parts.join(' / ');
  }
  if (lblYtBcCategory) {
    if (bc.category_applied === true) {
      const title = bc.category_title ? String(bc.category_title).trim() : '';
      const cid = bc.category_id ? String(bc.category_id).trim() : '';
      lblYtBcCategory.textContent = title && cid ? `${title} (ID: ${cid})` : (title || cid || '設定済み');
    } else if (bc.category_applied === false) {
      lblYtBcCategory.textContent = '設定失敗（YouTube Studio から手動で設定してください）';
    } else {
      lblYtBcCategory.textContent = '指定なし（チャンネル既定）';
    }
  }
  const watchUrl = bc.watch_url || '';
  if (lnkYtBcUrl && lblYtBcUrlText) {
    if (isSafeYouTubeWatchUrl(watchUrl)) {
      lnkYtBcUrl.href = watchUrl;
      lnkYtBcUrl.textContent = watchUrl;
      lnkYtBcUrl.style.display = 'inline';
      lblYtBcUrlText.textContent = '';
      lblYtBcUrlText.style.display = 'none';
    } else {
      lnkYtBcUrl.removeAttribute('href');
      lnkYtBcUrl.style.display = 'none';
      lblYtBcUrlText.textContent = watchUrl || '(URL 不明)';
      lblYtBcUrlText.style.display = 'inline';
    }
  }
  ytLastBroadcastBox.classList.add('visible');
}

function applyYouTubeLiveStatus(st) {
  if (!st || typeof st !== 'object') return;
  const state = st.state || 'unconfigured';
  const active = Boolean(st.active);

  if (lblYtLiveApiStatus) {
    if (state === 'unconfigured') {
      lblYtLiveApiStatus.textContent = st.client_secret_error
        ? `未設定 (${st.client_secret_error})`
        : '未設定（クライアント JSON なし）';
    } else if (state === 'unauthorized') {
      lblYtLiveApiStatus.textContent = '未認可（Google 認可が必要です）';
    } else if (state === 'reauth_required') {
      lblYtLiveApiStatus.textContent = '⚠️ 再認可が必要';
    } else if (state === 'authorized') {
      const chName = st.channel_title || st.channel_id || '認可済み';
      lblYtLiveApiStatus.textContent = `✅ 認可済み (${chName})`;
    } else {
      lblYtLiveApiStatus.textContent = state;
    }
  }

  if (ytLiveRedirectWarning) {
    ytLiveRedirectWarning.classList.toggle('visible', Boolean(st.redirect_uri_warning));
  }
  if (ytLiveSetupGuide) {
    ytLiveSetupGuide.style.display = state === 'unconfigured' ? 'block' : 'none';
  }
  if (btnYtLiveAuth) {
    btnYtLiveAuth.style.display = state === 'unconfigured' ? 'none' : 'inline-block';
    btnYtLiveAuth.textContent = state === 'reauth_required'
      ? '🔑 Google 再認可'
      : state === 'authorized'
        ? '🔑 再認可'
        : '🔑 Google 認可';
  }

  const isInactiveSetup = state === 'unconfigured' || state === 'unauthorized';
  const selectedStream = (st.selected_stream && st.selected_stream.stream_id)
    ? st.selected_stream
    : null;
  const hasSelectedStream = Boolean(st.stream_selected && selectedStream);
  currentYtStreamSelected = hasSelectedStream;

  const showStreamArea = !isInactiveSetup && (active || hasSelectedStream);
  if (ytLiveStreamBox) ytLiveStreamBox.style.display = showStreamArea ? 'flex' : 'none';
  if (lblYtStreamStatus) {
    if (hasSelectedStream) {
      const label = (selectedStream.title || selectedStream.stream_id || '').trim();
      lblYtStreamStatus.textContent = `紐付け先ストリーム: ${label}`;
    } else {
      lblYtStreamStatus.textContent = '紐付け先ストリーム: 未設定（ストリーム未選択）';
    }
  }
  if (btnYtLoadStreams) {
    btnYtLoadStreams.style.display = active ? 'inline-block' : 'none';
  }
  if (isInactiveSetup || !active) {
    loadedYtStreams = [];
    if (selYtStream) selYtStream.textContent = '';
    if (ytStreamSelectRow) ytStreamSelectRow.style.display = 'none';
    if (ytStreamEmptyMsg) ytStreamEmptyMsg.style.display = 'none';
  } else if (loadedYtStreams.length > 0 && selYtStream && selectedStream) {
    if (loadedYtStreams.some((s) => s.stream_id === selectedStream.stream_id)) {
      selYtStream.value = selectedStream.stream_id;
    }
  }

  if (formYtBroadcast) {
    formYtBroadcast.style.display = active ? 'flex' : 'none';
  }
  if (Array.isArray(st.categories)) {
    renderYtCategoryOptions(st.categories);
  }

  if (state === 'reauth_required' && st.reauth_reason) {
    showYouTubeLiveError('auth_expired', '認証失効', `Google 認証の再認可が必要です (${st.reauth_reason})。`);
  }
  if (isInactiveSetup) {
    clearYouTubeLiveWarning();
  }

  renderLastBroadcast(isInactiveSetup ? null : st.last_broadcast);
}

async function loadYouTubeLiveStatus() {
  if (!ytLiveApiSection) return;
  clearYouTubeLiveWarning();
  try {
    const res = await authFetch(`${API_BASE}/api/youtube/live/status`, { cache: 'no-store' });
    if (!res.ok) {
      if (res.status === 401 || res.status === 403) {
        if (lblYtLiveApiStatus) {
          lblYtLiveApiStatus.textContent = '🔒 API トークンが必要です（LAN からの参照・操作には認証設定が必要）';
        }
        currentYtStreamSelected = false;
        loadedYtStreams = [];
        if (ytLiveStreamBox) ytLiveStreamBox.style.display = 'none';
        if (ytStreamSelectRow) ytStreamSelectRow.style.display = 'none';
        if (ytStreamEmptyMsg) ytStreamEmptyMsg.style.display = 'none';
        if (formYtBroadcast) formYtBroadcast.style.display = 'none';
        clearYouTubeLiveWarning();
        renderLastBroadcast(null);
        return;
      }
      if (res.status === 404) {
        if (lblYtLiveApiStatus) lblYtLiveApiStatus.textContent = 'このサーバー構成では無効です';
        return;
      }
      if (lblYtLiveApiStatus) {
        lblYtLiveApiStatus.textContent = `⚠️ 状態取得エラー (HTTP ${res.status})`;
      }
      return;
    }
    const st = await res.json();
    applyYouTubeLiveStatus(st);
  } catch (e) {
    // 初期ロード時の未設定環境・オフライン時はサイレントに留める
  }
}

if (btnYtLiveAuth) {
  btnYtLiveAuth.addEventListener('click', () => {
    clearYouTubeLiveError();
    clearYouTubeLiveWarning();
    window.open(`${API_BASE}/api/youtube/auth`, '_blank', 'width=560,height=720');
  });
}

if (btnYtLoadStreams) {
  btnYtLoadStreams.addEventListener('click', async () => {
    if (isLoadingYtStreams) return;
    isLoadingYtStreams = true;
    btnYtLoadStreams.disabled = true;
    clearYouTubeLiveError();
    clearYouTubeLiveWarning();
    try {
      const res = await authFetch(`${API_BASE}/api/youtube/live/streams`, { cache: 'no-store' });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        showYouTubeLiveError(data.error_category || 'other', data.error_label, data.error || `HTTP ${res.status}`);
        await loadYouTubeLiveStatus();
        return;
      }
      const streams = Array.isArray(data.streams) ? data.streams : [];
      loadedYtStreams = streams;
      if (data.live_status) applyYouTubeLiveStatus(data.live_status);
      if (streams.length === 0) {
        if (selYtStream) selYtStream.textContent = '';
        if (ytStreamSelectRow) ytStreamSelectRow.style.display = 'none';
        if (ytStreamEmptyMsg) ytStreamEmptyMsg.style.display = 'block';
        setLog('📡 チャンネルに既存ストリームが見つかりませんでした');
      } else {
        if (ytStreamEmptyMsg) ytStreamEmptyMsg.style.display = 'none';
        const currentId = (data.live_status && data.live_status.selected_stream)
          ? data.live_status.selected_stream.stream_id
          : '';
        renderYtStreamOptions(streams, currentId);
        if (ytStreamSelectRow) ytStreamSelectRow.style.display = 'flex';
        setLog(`📡 既存ストリーム一覧を取得しました (${streams.length}件)`);
      }
    } catch (e) {
      showYouTubeLiveError('other', 'その他', e.message);
    } finally {
      isLoadingYtStreams = false;
      btnYtLoadStreams.disabled = false;
    }
  });
}

if (btnYtSaveStream) {
  btnYtSaveStream.addEventListener('click', async () => {
    if (isSavingYtStream || !selYtStream) return;
    const streamId = selYtStream.value ? selYtStream.value.trim() : '';
    if (!streamId) {
      showYouTubeLiveError('invalid_input', '入力不正', 'ストリームを選択してください');
      return;
    }
    const matched = loadedYtStreams.find((s) => s && s.stream_id === streamId);
    const title = matched && matched.title ? String(matched.title) : '';

    isSavingYtStream = true;
    btnYtSaveStream.disabled = true;
    clearYouTubeLiveError();
    clearYouTubeLiveWarning();
    try {
      const res = await authFetch(`${API_BASE}/api/youtube/live/stream`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ stream_id: streamId, title })
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        showYouTubeLiveError(data.error_category || 'other', data.error_label, data.error || `HTTP ${res.status}`);
        await loadYouTubeLiveStatus();
        return;
      }
      if (data.live_status) applyYouTubeLiveStatus(data.live_status);
      else await loadYouTubeLiveStatus();
      setLog(`💾 紐付け先ストリームを保存しました: ${title || streamId}`);
    } catch (e) {
      showYouTubeLiveError('other', 'その他', e.message);
    } finally {
      isSavingYtStream = false;
      btnYtSaveStream.disabled = false;
    }
  });
}

if (formYtBroadcast) {
  formYtBroadcast.addEventListener('submit', async (e) => {
    e.preventDefault();
    if (isCreatingYtBroadcast) return;
    clearYouTubeLiveError();
    clearYouTubeLiveWarning();
    if (!currentYtStreamSelected) {
      showYouTubeLiveError(
        'invalid_input',
        '入力不正',
        '紐付け先の既存ストリームが未選択です。「📡 ストリーム一覧を取得」から選択して保存してください。'
      );
      return;
    }
    const title = inpYtBroadcastTitle ? inpYtBroadcastTitle.value.trim() : '';
    const description = inpYtBroadcastDesc ? inpYtBroadcastDesc.value : '';
    const privacyStatus = selYtBroadcastPrivacy ? selYtBroadcastPrivacy.value : 'public';
    const categoryId = selYtBroadcastCategory ? selYtBroadcastCategory.value.trim() : '';
    if (!title) {
      showYouTubeLiveError('invalid_input', '入力不正', 'タイトルを入力してください');
      return;
    }
    if (title.includes('<') || title.includes('>')) {
      showYouTubeLiveError('invalid_input', '入力不正', "タイトルに '<' または '>' は使用できません");
      return;
    }

    const payload = { title, description, privacyStatus };
    if (categoryId) {
      payload.categoryId = categoryId;
    }

    isCreatingYtBroadcast = true;
    if (btnYtCreateBroadcast) btnYtCreateBroadcast.disabled = true;
    try {
      const res = await authFetch(`${API_BASE}/api/youtube/live/broadcast`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        showYouTubeLiveError(data.error_category || 'other', data.error_label, data.error || `HTTP ${res.status}`);
        await loadYouTubeLiveStatus();
        return;
      }
      if (data.live_status) applyYouTubeLiveStatus(data.live_status);
      else if (data.broadcast) renderLastBroadcast(data.broadcast);
      if (Array.isArray(data.warnings) && data.warnings.length > 0) {
        showYouTubeLiveWarnings(data.warnings);
        setLog(`⚠️ YouTube 配信枠を作成しましたが、一部の設定で警告があります: ${title}`);
      } else {
        clearYouTubeLiveWarning();
        setLog(`🚀 YouTube 配信枠を作成しました: ${title}`);
      }
    } catch (e) {
      showYouTubeLiveError('other', 'その他', e.message);
    } finally {
      isCreatingYtBroadcast = false;
      if (btnYtCreateBroadcast) btnYtCreateBroadcast.disabled = false;
    }
  });
}

// 初期ロード
loadTwitchConfig();
loadTwitchStatus();
pollViewerStatus();
pollYouTubeStatus();
pollTwitCastingStatus();
loadYouTubeLiveStatus();
pollSubtitleLang();
loadUsers();
setInterval(pollViewerStatus, 5000);
setInterval(pollYouTubeStatus, 10000);
setInterval(pollTwitCastingStatus, 10000);
setInterval(pollSubtitleLang, 10000);
