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
const dotVoicevox = document.getElementById('dot-voicevox');
const dotTranslate = document.getElementById('dot-translate');
const scopeWarningBox = document.getElementById('scope-warning-box');
const btnOauthUpgrade = document.getElementById('btn-oauth-upgrade');
const hudLog = document.getElementById('hud-log');

const selTheme = document.getElementById('sel-theme');
const lblYtStatus = document.getElementById('lbl-yt-status');
const inpYtHandle = document.getElementById('inp-yt-handle');
const btnYtReconnect = document.getElementById('btn-yt-reconnect');
const btnYtSave = document.getElementById('btn-yt-save');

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
  hide_after_sec: 0
};

let allUsers = [];

let controlChannel = null;
let authChannel = null;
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
  if (selTheme) selTheme.value = currentSettings.theme === 'comic' ? 'comic' : 'default';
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
  const next = Object.assign({}, currentSettings, {
    theme: selTheme ? selTheme.value : 'default',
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
      body: JSON.stringify({ viewer_settings: next })
    });
    if (res.ok) {
      setLog('💾 設定を保存し、CommentViewer 本体に反映しました');
    } else {
      setLog(`⚠️ 設定保存に失敗しました (HTTP ${res.status})`);
    }
  } catch (e) {
    setLog(`⚠️ 設定保存エラー: ${e.message}`);
  }
}

[selTheme, chkTtsEnabled, chkTranslateEnabled, selSpeaker, rngSpeed, rngVolume, chkReadUser, chkReadAlerts]
  .filter(Boolean)
  .forEach((el) => el.addEventListener('change', saveSettingsFromForm));
if (rngSpeed) rngSpeed.addEventListener('input', () => { if (lblSpeed) lblSpeed.textContent = Number(rngSpeed.value).toFixed(2); });
if (rngVolume) rngVolume.addEventListener('input', () => { if (lblVolume) lblVolume.textContent = Number(rngVolume.value).toFixed(1); });

async function loadTwitchConfig() {
  try {
    const res = await fetch(`${API_BASE}/api/config`, { cache: 'no-store' });
    if (!res.ok) return;
    const cfg = await res.json();
    if (cfg.viewer_settings && typeof cfg.viewer_settings === 'object') {
      applySettingsToForm(cfg.viewer_settings);
    }
    if (inpYtHandle && document.activeElement !== inpYtHandle && !inpYtHandle.dataset.edited) {
      inpYtHandle.value = cfg.youtube_video_id || cfg.youtube_handle || '@your_channel';
    }
  } catch (e) {
    setLog(`⚠️ 設定読み込みエラー: ${e.message}`);
  }
}

async function pollViewerStatus() {
  try {
    const res = await fetch(`${API_BASE}/api/comment-viewer/status`, { cache: 'no-store' });
    if (!res.ok) return;
    const st = await res.json();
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

async function pollVoicevoxStatus() {
  try {
    const res = await fetch(`${API_BASE}/api/voicevox/status`, { cache: 'no-store' });
    if (!res.ok) {
      setDot(dotVoicevox, 'warn', 'VOICEVOX 未起動');
      return;
    }
    const data = await res.json();
    if (Array.isArray(data.speakers) && data.speakers.length > 0) {
      setDot(dotVoicevox, 'ok', `VOICEVOX 接続済み (${data.speakers.length}話者)`);
    } else {
      setDot(dotVoicevox, 'warn', 'VOICEVOX 応答あり');
    }
  } catch (e) {
    setDot(dotVoicevox, 'warn', 'VOICEVOX 未接続');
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
        setLog(`⚠️ YouTube 接続先の保存に失敗しました (HTTP ${res.status})`);
        return;
      }
      if (inpYtHandle) delete inpYtHandle.dataset.edited;
      await authFetch(`${API_BASE}/api/youtube/reconnect`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body)
      });
      setLog(`▶️ YouTube 接続先を保存・再接続しました: ${val}`);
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

document.querySelectorAll('[data-test]').forEach((btn) => {
  btn.addEventListener('click', () => {
    const testKind = btn.getAttribute('data-test');
    if (!testKind) return;
    if (controlChannel) {
      controlChannel.postMessage({ type: 'test_trigger', testKind });
    }
    authFetch(`${API_BASE}/api/comment-viewer/command`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ type: 'test_trigger', testKind })
    }).catch(() => {});
    setLog(`🧪 テスト発火を送信しました: ${testKind}`);
  });
});

if (btnClearFeed) {
  btnClearFeed.addEventListener('click', () => {
    if (controlChannel) {
      controlChannel.postMessage({ type: 'clear_feed' });
    }
    authFetch(`${API_BASE}/api/comment-viewer/command`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ type: 'clear_feed' })
    }).catch(() => {});
    setLog('🧹 画面クリアを送信しました');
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
    badge.className = `badge badge-${u.platform === 'youtube' ? 'youtube' : 'twitch'}`;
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

// 初期ロード
loadTwitchConfig();
pollViewerStatus();
pollYouTubeStatus();
pollSubtitleLang();
loadUsers();
setInterval(pollViewerStatus, 5000);
setInterval(pollYouTubeStatus, 10000);
setInterval(pollSubtitleLang, 10000);
