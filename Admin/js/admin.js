/**
 * 統合管理画面 & 初回セットアップウィザード (Admin/js/admin.js, Issue #154)
 * - 確定機能名のみを UI に表示（旧パッケージ名は出さない）
 * - OBS パスワード等の秘密情報は平文表示・ログ出力しない
 * - 設定保存先は data/twitch_config.json (/api/twitch/save-config)
 */
(() => {
  'use strict';

  const WIDGET_CATALOG = [
    {
      id: 'clock',
      name: '時計',
      requiresExternal: false,
      description: '日付・曜日・現在時刻を配信画面に表示します。',
      obsUrl: '/Clock/Date.html',
      obsSize: '320 × 140',
      hasStyleEditor: true,
      links: [],
    },
    {
      id: 'ticker',
      name: 'お知らせバー',
      requiresExternal: false,
      description: '配信のお知らせテキストを横スクロールで表示します。',
      obsUrl: '/Ticker/info.html',
      obsSize: '1920 × 80',
      hasStyleEditor: true,
      hasTickerTab: true,
      links: [],
    },
    {
      id: 'png_avatar',
      name: 'PNGアバター',
      requiresExternal: false,
      description: 'マイク音量に合わせて口パク・瞬きするアバターを表示します。',
      obsUrl: '/PngTuber/index.html',
      obsSize: '600 × 600',
      hasStyleEditor: false,
      links: [{ label: '詳細設定', href: '/PngTuber/settings.html' }],
    },
    {
      id: 'voice_command',
      name: '音声コマンド',
      requiresExternal: false,
      description: '声のキーワードで OBS の音量・シーン・ミュートを操作します。',
      obsUrl: '',
      obsSize: 'ブラウザソース不要',
      hasStyleEditor: false,
      links: [{ label: '詳細設定', href: '/VoiceCommand/settings.html' }],
    },
    {
      id: 'screen_share_annotate',
      name: '安心画面共有＋注記',
      requiresExternal: false,
      description: 'モザイク保護付き画面共有とペン注記オーバーレイを使えます。',
      obsUrl: '/ChatCanvas/overlay.html',
      obsSize: '1920 × 1080',
      hasStyleEditor: false,
      links: [
        { label: '安心画面共有', href: '/ChatCanvas/pad.html' },
        { label: '注記ペン', href: '/ChatCanvas/pad.html?mode=annotate' },
      ],
    },
    {
      id: 'midi_keyboard',
      name: 'MIDI鍵盤表示',
      requiresExternal: false,
      description: 'MIDI キーボードの演奏とコード名をリアルタイム表示します。',
      obsUrl: '/KeyboardVisualizer/viewer.html',
      obsSize: '1280 × 320',
      hasStyleEditor: false,
      links: [{ label: 'MIDI 入力画面', href: '/KeyboardVisualizer/keyboard.html' }],
    },
    {
      id: 'comment_viewer',
      name: 'コメント＆リスナー管理',
      requiresExternal: true,
      description: 'コメント・アラートの統合表示、翻訳・読み上げ、リスナー管理を行います。',
      obsUrl: '/CommentViewer/index.html',
      obsSize: '480 × 900',
      hasStyleEditor: true,
      links: [
        { label: '詳細設定', href: '/CommentViewer/settings.html' },
        { label: '配信者モード', href: '/CommentViewer/index.html?mode=streamer' },
      ],
    },
    {
      id: 'stamp_alert',
      name: 'スタンプ演出',
      requiresExternal: true,
      description: 'チャットのスタンプを画面にカットイン表示します。',
      obsUrl: '/StampAlert_Twitch/stamp-alert.html',
      obsSize: '1920 × 1080',
      hasStyleEditor: true,
      links: [],
    },
    {
      id: 'end_roll',
      name: 'エンドロール',
      requiresExternal: true,
      description: '配信参加者を自動でまとめて映画風のエンドロールを流します（わんコメ連携）。',
      obsUrl: '',
      obsSize: '1920 × 1080',
      obsLocalGuide: {
        label: 'OBS ブラウザソース（ローカルファイル指定必須）',
        summary:
          'わんコメのテンプレートフォルダ 2 階層下（例: templates/custom/EndRoll/）へ EndRoll/ をコピーし、OBS の「ローカルファイル」にチェックを入れて EndRoll/index.html を指定してください（http://localhost 経由では OneSDK 未検出になります）。',
      },
      hasStyleEditor: false,
      links: [],
    },
  ];

  const DEFAULT_TICKER_PRESETS = [
    { label: '開始挨拶', msg: 'ただいま配信開始準備中です。しばらくおまちください。' },
    { label: '通常挨拶', msg: '配信へのご参加ありがとうございます！コメントやフォローはお気軽にどうぞ✨' },
    { label: '離席中', msg: 'ただいま少し離席中です。すぐに戻りますので少々お待ちください☕' },
    { label: '配信終了', msg: '本日の配信は終了しました。ご視聴ありがとうございました！次回もお楽しみに👋' },
  ];

  const STYLE_PRESETS = {
    clock: {
      default: { label: '標準', values: { preset: 'default', text_color: '#ffffff', accent_color: '#ffffff', bg_color: '#12121a', bg_opacity: 0.82, date_font_size: 28, time_font_size: 46, border_radius: 14, position: 'center' } },
      minimal: { label: 'ミニマル', values: { preset: 'minimal', text_color: '#f8fafc', accent_color: '#94a3b8', bg_color: '#0f172a', bg_opacity: 0.45, date_font_size: 22, time_font_size: 38, border_radius: 8, position: 'top-right' } },
      neon: { label: 'ネオン', values: { preset: 'neon', text_color: '#e0f2fe', accent_color: '#38bdf8', bg_color: '#090d1f', bg_opacity: 0.88, date_font_size: 28, time_font_size: 48, border_radius: 16, position: 'center' } },
      pastel: { label: 'パステル', values: { preset: 'pastel', text_color: '#fff1f2', accent_color: '#f9a8d4', bg_color: '#3b1d3e', bg_opacity: 0.78, date_font_size: 26, time_font_size: 44, border_radius: 22, position: 'center' } },
    },
    ticker: {
      default: { label: '標準', values: { preset: 'default', text_color: '#ffffff', accent_color: '#a970ff', bg_color: '#0f0f14', bg_opacity: 0.75, font_size: 46, bar_height: 56, position: 'bottom', badge_text: 'INFO' } },
      minimal: { label: 'ミニマル', values: { preset: 'minimal', text_color: '#f8fafc', accent_color: '#64748b', bg_color: '#0f172a', bg_opacity: 0.65, font_size: 34, bar_height: 46, position: 'bottom', badge_text: 'NEWS' } },
      neon: { label: 'ネオン', values: { preset: 'neon', text_color: '#e0f2fe', accent_color: '#06b6d4', bg_color: '#020617', bg_opacity: 0.85, font_size: 44, bar_height: 56, position: 'top', badge_text: 'LIVE' } },
      warm: { label: 'ウォーム', values: { preset: 'warm', text_color: '#fffbeb', accent_color: '#f59e0b', bg_color: '#291507', bg_opacity: 0.82, font_size: 42, bar_height: 54, position: 'bottom', badge_text: 'INFO' } },
    },
    stamp_alert: {
      default: { label: '標準', values: { preset: 'default', stamp_size: 130, stop_left: 60, position: 'left', duration_sec: 6.2, shadow_opacity: 0.85 } },
      compact: { label: 'コンパクト', values: { preset: 'compact', stamp_size: 96, stop_left: 36, position: 'left', duration_sec: 4.5, shadow_opacity: 0.75 } },
      big: { label: '大きめ', values: { preset: 'big', stamp_size: 190, stop_left: 80, position: 'left', duration_sec: 7.0, shadow_opacity: 0.9 } },
      minimal: { label: '右端シンプル', values: { preset: 'minimal', stamp_size: 120, stop_left: 48, position: 'right', duration_sec: 5.0, shadow_opacity: 0.6 } },
    },
    comment_viewer: {
      default: { label: 'スタンダード', values: { preset: 'default', font_size: 16, text_color: '#f8fafc', bg_color: '#0f1118', bg_opacity: 0.84, accent_color: '#a855f7' } },
      comic: { label: 'コミック吹き出し', values: { preset: 'comic', font_size: 18, text_color: '#ffffff', bg_color: '#1e1b4b', bg_opacity: 0.9, accent_color: '#f59e0b' } },
    },
  };

  const STYLE_FIELD_DEFS = {
    clock: [
      { key: 'text_color', label: '文字色', type: 'color' },
      { key: 'accent_color', label: 'アクセント色', type: 'color' },
      { key: 'bg_color', label: '背景色', type: 'color' },
      { key: 'bg_opacity', label: '背景不透明度 (0〜1)', type: 'range', min: 0, max: 1, step: 0.05 },
      { key: 'date_font_size', label: '日付サイズ (px)', type: 'number', min: 12, max: 96, step: 1 },
      { key: 'time_font_size', label: '時刻サイズ (px)', type: 'number', min: 16, max: 140, step: 1 },
      { key: 'border_radius', label: '角丸 (px)', type: 'number', min: 0, max: 48, step: 1 },
      {
        key: 'position',
        label: '表示位置',
        type: 'select',
        options: [
          ['center', '中央'],
          ['top-left', '左上'],
          ['top-right', '右上'],
          ['bottom-left', '左下'],
          ['bottom-right', '右下'],
        ],
      },
    ],
    ticker: [
      { key: 'text_color', label: '文字色', type: 'color' },
      { key: 'accent_color', label: 'アクセント色', type: 'color' },
      { key: 'bg_color', label: '背景色', type: 'color' },
      { key: 'bg_opacity', label: '背景不透明度 (0〜1)', type: 'range', min: 0, max: 1, step: 0.05 },
      { key: 'font_size', label: '文字サイズ (px)', type: 'number', min: 16, max: 96, step: 1 },
      { key: 'bar_height', label: 'バーの高さ (px)', type: 'number', min: 32, max: 140, step: 1 },
      {
        key: 'position',
        label: '表示位置',
        type: 'select',
        options: [
          ['bottom', '画面下'],
          ['top', '画面上'],
        ],
      },
      { key: 'badge_text', label: '左端バッジ文字（空で非表示）', type: 'text', maxLength: 24 },
    ],
    stamp_alert: [
      { key: 'stamp_size', label: 'スタンプサイズ (px)', type: 'number', min: 48, max: 360, step: 2 },
      { key: 'stop_left', label: '端からの余白 (px)', type: 'number', min: 0, max: 600, step: 4 },
      {
        key: 'position',
        label: '表示側',
        type: 'select',
        options: [
          ['left', '左端'],
          ['right', '右端'],
        ],
      },
      { key: 'duration_sec', label: '表示時間 (秒)', type: 'number', min: 2, max: 15, step: 0.2 },
      { key: 'shadow_opacity', label: '影の濃さ (0〜1)', type: 'range', min: 0, max: 1, step: 0.05 },
    ],
    comment_viewer: [
      { key: 'font_size', label: '文字サイズ (px)', type: 'number', min: 12, max: 48, step: 1 },
      { key: 'text_color', label: '文字色', type: 'color' },
      { key: 'bg_color', label: 'カード背景色', type: 'color' },
      { key: 'bg_opacity', label: '背景不透明度 (0〜1)', type: 'range', min: 0, max: 1, step: 0.05 },
      { key: 'accent_color', label: 'アクセント色', type: 'color' },
    ],
  };

  const STYLE_OPEN_URLS = {
    clock: '/Clock/Date.html',
    ticker: '/Ticker/info.html',
    stamp_alert: '/StampAlert_Twitch/stamp-alert.html',
    comment_viewer: '/CommentViewer/index.html',
  };

  const INTEGRATION_INPUT_IDS = [
    'ext-twitch-channel',
    'ext-twitch-client-id',
    'ext-twitch-client-secret',
    'ext-tc-client-id',
    'ext-tc-client-secret',
    'ext-tc-user-id',
    'ext-yt-client-id',
    'ext-yt-client-secret',
    'ext-yt-client-type',
  ];

  const state = {
    config: null,
    enabledWidgets: {},
    configuredWidgets: {},
    wizardInitialEnabled: {},
    savingWidgets: {},
    widgetToggleEpoch: {},
    widgetStyles: {},
    tickerPresets: DEFAULT_TICKER_PRESETS.map((p) => ({ ...p })),
    activeTab: 'dashboard',
    activeStyleWidget: 'clock',
    wizardStep: 1,
    wizardDraftEnabled: {},
    wizardOpenEpoch: 0,
    wizardLoading: false,
    wizardBlockedReason: '',
    wizardStep3Snapshot: { streamer_name: '', channel_name: '', youtube_handle: '' },
    ytPendingJsonText: '',
    ytPendingFileName: '',
    ytLiveStatus: null,
    integrationDirty: {},
    integrationDraftRev: {},
    integrationState: {
      twitch: { fingerprint: null, lastTestRes: null, epoch: 0 },
      twitcasting: { fingerprint: null, lastTestRes: null, epoch: 0 },
      youtube: { fingerprint: null, lastTestRes: null, epoch: 0 },
    },
  };

  function parseObsPortInput(rawValue) {
    const trimmed = String(rawValue ?? '').trim();
    if (trimmed === '') return 4455;
    const num = Number(trimmed);
    return Number.isFinite(num) ? num : trimmed;
  }

  let toastTimer = null;

  function showToast(message, isError = false) {
    const el = document.getElementById('toast-banner');
    if (!el) return;
    el.textContent = message;
    el.classList.toggle('is-err', Boolean(isError));
    el.hidden = false;
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      el.hidden = true;
    }, 3500);
  }

  function fullObsUrl(path) {
    if (!path) return '';
    return `${window.location.origin}${path}`;
  }

  async function copyText(text) {
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(text);
        showToast('URL をコピーしました');
        return;
      }
    } catch (e) {}
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    try {
      document.execCommand('copy');
      showToast('URL をコピーしました');
    } catch (e) {
      showToast('コピーに失敗しました', true);
    }
    document.body.removeChild(ta);
  }

  async function apiPostJson(url, payload) {
    const doFetch = typeof window.authFetch === 'function' ? window.authFetch : fetch;
    const res = await doFetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload || {}),
    });
    const data = await res.json().catch(() => ({}));
    if (res.status === 401 || res.status === 403) {
      const panel = document.getElementById('token-panel');
      if (panel) panel.hidden = false;
      throw new Error('認証が必要です。LAN 端末の場合は API トークンを入力してください。');
    }
    if (!res.ok) {
      throw new Error(data.error || `リクエストに失敗しました (${res.status})`);
    }
    return data;
  }

  function setStagePill(el, kind, text) {
    if (!el) return;
    el.textContent = text;
    el.className = `stage-pill${kind ? ` stage-${kind}` : ''}`;
  }

  function renderIntegrationTestResult(targetEl, res) {
    if (!targetEl) return;
    targetEl.hidden = false;
    const cls = res.ok ? 'ok' : (res.transient ? 'warn' : 'err');
    targetEl.className = `obs-result ${cls}`;
    targetEl.innerHTML = '';

    const title = document.createElement('strong');
    if (res.ok) {
      title.textContent = `✅ ${res.message || 'API 疎通 OK'}`;
    } else {
      const tag = res.error_label || res.error_category || 'エラー';
      const transientNote = res.transient ? '（一時障害・再試行可）' : '';
      title.textContent = `⚠️ [${tag}]${transientNote}`;
    }
    targetEl.appendChild(title);

    if (!res.ok && res.message) {
      const p = document.createElement('p');
      p.style.margin = '4px 0 0';
      p.textContent = res.message;
      targetEl.appendChild(p);
    }

    if (Array.isArray(res.missing_scopes) && res.missing_scopes.length > 0 && res.error_category === 'insufficient_scope') {
      const p2 = document.createElement('p');
      p2.className = 'hint';
      p2.style.marginTop = '4px';
      p2.textContent = `不足スコープ: ${res.missing_scopes.join(', ')}`;
      targetEl.appendChild(p2);
    }
  }

  function updatePlatformStages(platform, stages, res) {
    const prefix = platform === 'twitcasting' ? 'tc' : (platform === 'youtube' ? 'yt' : 'twitch');
    const elCreds = document.getElementById(`stage-${prefix}-creds`);
    const elOauth = document.getElementById(`stage-${prefix}-oauth`);
    const elApi = document.getElementById(`stage-${prefix}-api`);

    const credsOk = Boolean(stages && stages.credentials_configured);
    const oauthOk = Boolean(stages && stages.oauth_authorized);
    const apiOk = Boolean(stages && stages.api_ok);

    setStagePill(elCreds, credsOk ? 'ok' : '', credsOk ? '1. 認証情報: 設定済み' : '1. 認証情報: 未設定');
    setStagePill(
      elOauth,
      oauthOk ? 'ok' : (res && res.error_category === 'auth_error' ? 'err' : ''),
      oauthOk ? '2. OAuth 認可: 済み' : (res && res.error_category === 'auth_error' ? '2. OAuth 認可: 要再認可' : '2. OAuth 認可: 未認可')
    );

    if (res) {
      if (apiOk) {
        setStagePill(elApi, 'ok', '3. API 疎通: OK');
      } else if (res.transient) {
        setStagePill(elApi, 'warn', `3. API 疎通: ${res.error_label || '一時障害'}`);
      } else {
        setStagePill(elApi, 'err', `3. API 疎通: ${res.error_label || 'エラー'}`);
      }
    } else {
      setStagePill(elApi, '', '3. API 疎通: 未実行');
    }
  }

  function nextPlatformEpoch(platform) {
    const pState = state.integrationState[platform];
    if (!pState) return 0;
    pState.epoch += 1;
    return pState.epoch;
  }

  function markIntegrationInputDirty(id) {
    if (!id) return;
    state.integrationDirty[id] = true;
    state.integrationDraftRev[id] = (state.integrationDraftRev[id] || 0) + 1;
  }

  function snapshotDraftRevs(ids) {
    const snap = {};
    for (const id of ids) {
      snap[id] = state.integrationDraftRev[id] || 0;
    }
    return snap;
  }

  function clearDirtyIfUnchanged(ids, revSnapshot, clearSecretIds = []) {
    for (const id of ids) {
      if ((state.integrationDraftRev[id] || 0) === (revSnapshot[id] || 0)) {
        state.integrationDirty[id] = false;
        if (clearSecretIds.includes(id)) {
          const el = document.getElementById(id);
          if (el) el.value = '';
        }
      }
    }
  }

  function setIntegrationInputValue(el, value, preserveInputs) {
    if (!el) return;
    if (preserveInputs && (state.integrationDirty[el.id] || document.activeElement === el)) {
      return;
    }
    el.value = value;
  }

  function applyPlatformStagesWithPreservation(platform, baseStages, newFingerprint, resetTestResult) {
    const pState = state.integrationState[platform];
    const configChanged = pState.fingerprint !== null && pState.fingerprint !== newFingerprint;
    pState.fingerprint = newFingerprint;
    if (resetTestResult || configChanged) {
      pState.lastTestRes = null;
      updatePlatformStages(platform, baseStages, null);
      return;
    }
    if (pState.lastTestRes) {
      const prevStages = pState.lastTestRes.stages || {};
      updatePlatformStages(platform, {
        ...baseStages,
        api_ok: Boolean(prevStages.api_ok),
      }, pState.lastTestRes);
    } else {
      updatePlatformStages(platform, baseStages, null);
    }
  }

  function getEffectiveServerPort(cfg) {
    return Number(cfg && cfg.server_port) || Number(window.location.port) || 8080;
  }

  function renderIntegrationsFromConfig(cfg, options = {}) {
    if (!cfg) return;
    const preserveInputs = Boolean(options.preserveInputs);
    const applyTwitch = options.applyTwitch !== false;
    const applyTwitcasting = options.applyTwitcasting !== false;
    const resetPlatforms = options.resetPlatforms || {};

    const redirects = cfg.redirect_uris || {};
    const currentOrigin = window.location.origin || 'http://localhost:8080';
    const serverPort = getEffectiveServerPort(cfg);
    const isNon8080Port = serverPort !== 8080;

    const twRedirect = redirects.twitch || `${currentOrigin}/api/twitch/callback`;
    const tcRedirect = redirects.twitcasting || `http://localhost:${serverPort}/api/twitcasting/callback`;
    const ytRedirect = redirects.youtube || 'http://localhost:8080/api/youtube/callback';

    const elTwUri = document.getElementById('ext-twitch-redirect-uri');
    const elTcUri = document.getElementById('ext-tc-redirect-uri');
    const elYtUri = document.getElementById('ext-yt-redirect-uri');
    if (elTwUri) elTwUri.textContent = twRedirect;
    if (elTcUri) elTcUri.textContent = tcRedirect;
    if (elYtUri) elYtUri.textContent = ytRedirect;

    const ytPortNote = document.getElementById('ext-yt-port-note');
    if (ytPortNote) {
      if (isNon8080Port) {
        ytPortNote.textContent = `Google OAuth 仕様によりポート 8080 固定です（現在のポートは ${serverPort} のため、YouTube 認可時はポート 8080 で起動してください）。`;
      } else {
        ytPortNote.textContent = 'Google OAuth 仕様によりポート 8080 固定です。';
      }
    }

    const ytPortWarning = document.getElementById('ext-yt-port-warning');
    const ytPortWarningDetail = document.getElementById('ext-yt-port-warning-detail');
    if (ytPortWarning) {
      ytPortWarning.hidden = !isNon8080Port;
    }
    if (ytPortWarningDetail && isNon8080Port) {
      ytPortWarningDetail.textContent = `現在サーバーはポート ${serverPort} で起動しているため、YouTube OAuth 認可（${ytRedirect} 固定）は利用できません。YouTube 認可を行う場合は OBS_WIDGETS_PORT の変更を解除し、既定ポート 8080 で起動してください。`;
    }
    const ytAuthBtn = document.getElementById('btn-ext-yt-auth');
    if (ytAuthBtn) {
      const ytConfigured = Boolean(state.ytLiveStatus && state.ytLiveStatus.client_secret_configured);
      ytAuthBtn.disabled = !ytConfigured || isNon8080Port;
      ytAuthBtn.title = isNon8080Port
        ? `YouTube OAuth 認可はポート 8080 固定のため、ポート ${serverPort} では実行できません`
        : '';
    }

    if (applyTwitch) {
      // Twitch fields (NEVER populate client_secret in plain text; preserve unsaved input)
      const twCh = document.getElementById('ext-twitch-channel');
      const twCid = document.getElementById('ext-twitch-client-id');
      const twCsec = document.getElementById('ext-twitch-client-secret');
      const twSecStatus = document.getElementById('ext-twitch-secret-status');
      setIntegrationInputValue(twCh, cfg.channel_name || '', preserveInputs);
      setIntegrationInputValue(twCid, cfg.client_id || '', preserveInputs);
      if (twCsec) {
        if (!preserveInputs && !state.integrationDirty[twCsec.id] && document.activeElement !== twCsec) {
          twCsec.value = '';
        }
        twCsec.placeholder = cfg.twitch_has_client_secret
          ? '設定済み（空欄で既存を保持・変更時のみ入力）'
          : 'Client Secret を入力';
      }
      if (twSecStatus) {
        twSecStatus.textContent = cfg.twitch_has_client_secret
          ? '設定済みです（空欄のまま保存しても既存値は消えません）'
          : '未設定です';
      }
      const twAuthBtn = document.getElementById('btn-ext-twitch-auth');
      if (twAuthBtn) twAuthBtn.disabled = !cfg.client_id;

      const twFingerprint = JSON.stringify([
        Boolean(cfg.client_id),
        String(cfg.client_id || ''),
        Boolean(cfg.twitch_has_client_secret),
        Boolean(cfg.twitch_has_access_token || cfg.configured),
        String(cfg.channel_name || ''),
      ]);
      applyPlatformStagesWithPreservation(
        'twitch',
        {
          credentials_configured: Boolean(cfg.client_id),
          oauth_authorized: Boolean(cfg.twitch_has_access_token || cfg.configured),
          api_ok: false,
        },
        twFingerprint,
        Boolean(resetPlatforms.twitch)
      );
    }

    if (applyTwitcasting) {
      // TwitCasting fields (NEVER populate twitcasting_client_secret in plain text; preserve unsaved input)
      const tcCid = document.getElementById('ext-tc-client-id');
      const tcCsec = document.getElementById('ext-tc-client-secret');
      const tcSecStatus = document.getElementById('ext-tc-secret-status');
      const tcUid = document.getElementById('ext-tc-user-id');
      setIntegrationInputValue(tcCid, cfg.twitcasting_client_id || '', preserveInputs);
      if (tcCsec) {
        if (!preserveInputs && !state.integrationDirty[tcCsec.id] && document.activeElement !== tcCsec) {
          tcCsec.value = '';
        }
        tcCsec.placeholder = cfg.twitcasting_has_client_secret
          ? '設定済み（空欄で既存を保持・変更時のみ入力）'
          : 'Client Secret を入力';
      }
      if (tcSecStatus) {
        tcSecStatus.textContent = cfg.twitcasting_has_client_secret
          ? '設定済みです（空欄のまま保存しても既存値は消えません）'
          : '未設定です';
      }
      setIntegrationInputValue(tcUid, cfg.twitcasting_user_id || '', preserveInputs);
      const tcAuthBtn = document.getElementById('btn-ext-tc-auth');
      if (tcAuthBtn) tcAuthBtn.disabled = !cfg.twitcasting_has_client_credentials;

      const tcFingerprint = JSON.stringify([
        Boolean(cfg.twitcasting_has_client_credentials),
        String(cfg.twitcasting_client_id || ''),
        Boolean(cfg.twitcasting_has_client_secret),
        Boolean(cfg.twitcasting_has_access_token || cfg.twitcasting_configured),
        String(cfg.twitcasting_user_id || ''),
      ]);
      applyPlatformStagesWithPreservation(
        'twitcasting',
        {
          credentials_configured: Boolean(cfg.twitcasting_has_client_credentials),
          oauth_authorized: Boolean(cfg.twitcasting_has_access_token || cfg.twitcasting_configured),
          api_ok: false,
        },
        tcFingerprint,
        Boolean(resetPlatforms.twitcasting)
      );
    }
  }

  function renderYouTubeLiveStatus(st, options = {}) {
    const preserveInputs = Boolean(options.preserveInputs);
    const resetTestResult = Boolean(options.resetTestResult);
    state.ytLiveStatus = st || null;
    const cidEl = document.getElementById('ext-yt-client-id');
    const csecEl = document.getElementById('ext-yt-client-secret');
    const secStatusEl = document.getElementById('ext-yt-secret-status');
    const ctypeEl = document.getElementById('ext-yt-client-type');
    const warnEl = document.getElementById('ext-yt-redirect-warning');
    const authBtn = document.getElementById('btn-ext-yt-auth');

    const configured = Boolean(st && st.client_secret_configured);
    const hasRefresh = Boolean(st && st.has_refresh_token && !st.reauth_required);
    if (cidEl && st && typeof st.client_id === 'string') {
      setIntegrationInputValue(cidEl, st.client_id, preserveInputs);
    }
    if (csecEl) {
      if (!preserveInputs && !state.integrationDirty[csecEl.id] && document.activeElement !== csecEl) {
        csecEl.value = '';
      }
      csecEl.placeholder = configured
        ? '設定済み（空欄で既存を保持・変更時のみ入力）'
        : 'Client Secret を入力';
    }
    if (secStatusEl) {
      secStatusEl.textContent = configured
        ? '設定済みです（空欄のまま保存しても既存値は消えません）'
        : '未設定です';
    }
    if (ctypeEl && st && (st.client_type === 'web' || st.client_type === 'installed')) {
      setIntegrationInputValue(ctypeEl, st.client_type, preserveInputs);
    }
    if (warnEl) {
      warnEl.hidden = !(st && st.redirect_uri_warning);
    }
    if (authBtn) {
      const serverPort = getEffectiveServerPort(state.config);
      const isNon8080Port = serverPort !== 8080;
      authBtn.disabled = !configured || isNon8080Port;
      authBtn.title = isNon8080Port
        ? `YouTube OAuth 認可はポート 8080 固定のため、ポート ${serverPort} では実行できません`
        : '';
    }
    const ytFingerprint = JSON.stringify([
      configured,
      String((st && st.client_id) || ''),
      String((st && st.client_type) || ''),
      Boolean(st && st.redirect_uri_warning),
      Boolean(st && st.has_refresh_token),
      Boolean(st && st.reauth_required),
      String((st && st.state) || ''),
    ]);
    applyPlatformStagesWithPreservation(
      'youtube',
      {
        credentials_configured: configured,
        oauth_authorized: hasRefresh,
        api_ok: false,
      },
      ytFingerprint,
      resetTestResult
    );
  }

  async function refreshYouTubeLiveStatus(options = {}) {
    const myEpoch = nextPlatformEpoch('youtube');
    try {
      const doFetch = typeof window.authFetch === 'function' ? window.authFetch : fetch;
      const res = await doFetch('/api/youtube/live/status', { cache: 'no-store' });
      if (!res.ok) return;
      const data = await res.json();
      if (state.integrationState.youtube.epoch !== myEpoch) return;
      renderYouTubeLiveStatus(data, options);
    } catch (e) {}
  }

  async function refreshAllIntegrations(options = {}) {
    const preserveInputs = options.preserveInputs !== undefined ? Boolean(options.preserveInputs) : true;
    const resetPlatforms = options.resetPlatforms || {};
    const doFetch = typeof window.authFetch === 'function' ? window.authFetch : fetch;
    const twEpoch = nextPlatformEpoch('twitch');
    const tcEpoch = nextPlatformEpoch('twitcasting');
    try {
      const res = await doFetch('/api/config', { cache: 'no-store' });
      if (res.ok) {
        const cfg = await res.json();
        state.config = cfg;
        const applyTwitch = state.integrationState.twitch.epoch === twEpoch;
        const applyTwitcasting = state.integrationState.twitcasting.epoch === tcEpoch;
        if (applyTwitch || applyTwitcasting) {
          renderIntegrationsFromConfig(cfg, {
            preserveInputs,
            applyTwitch,
            applyTwitcasting,
            resetPlatforms,
          });
        }
      }
    } catch (e) {}
    await refreshYouTubeLiveStatus({
      preserveInputs,
      resetTestResult: Boolean(resetPlatforms.youtube),
    });
  }

  function applyHashTab() {
    const hash = (window.location.hash || '').replace(/^#/, '').trim();
    const validTabs = ['dashboard', 'integrations', 'styles', 'ticker', 'common'];
    if (validTabs.includes(hash)) {
      switchTab(hash);
    }
  }

  async function apiSaveConfig(payload) {
    const doFetch = typeof window.authFetch === 'function' ? window.authFetch : fetch;
    const res = await doFetch('/api/twitch/save-config', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const data = await res.json().catch(() => ({}));
    if (res.status === 401 || res.status === 403) {
      const panel = document.getElementById('token-panel');
      if (panel) panel.hidden = false;
      throw new Error('認証が必要です。LAN 端末の場合は API トークンを入力してください。');
    }
    if (!res.ok) {
      throw new Error(data.error || `保存に失敗しました (${res.status})`);
    }
    return data;
  }

  async function apiTestObs(port, password) {
    const doFetch = typeof window.authFetch === 'function' ? window.authFetch : fetch;
    const body = { obs_ws_port: port };
    if (password !== '') {
      body.obs_password = password;
    }
    const res = await doFetch('/api/obs/test', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    const data = await res.json().catch(() => ({}));
    if (res.status === 401 || res.status === 403) {
      const panel = document.getElementById('token-panel');
      if (panel) panel.hidden = false;
      throw new Error('OBS 接続テストの権限がありません（API トークンを設定してください）。');
    }
    if (!res.ok && data.ok === undefined) {
      throw new Error(data.error || `テストに失敗しました (${res.status})`);
    }
    return data;
  }

  function renderObsTestResult(targetEl, res) {
    if (!targetEl) return;
    targetEl.hidden = false;
    targetEl.className = `obs-result ${res.ok ? 'ok' : 'err'}`;
    targetEl.innerHTML = '';

    const title = document.createElement('strong');
    if (res.ok) {
      const scenes = Array.isArray(res.scenes) ? res.scenes : [];
      const sources = Array.isArray(res.sources) ? res.sources : [];
      title.textContent = `OBS に接続できました（ポート ${res.port} / シーン ${scenes.length} 件・ソース ${sources.length} 件）`;
      targetEl.appendChild(title);
      if (scenes.length > 0) {
        const p = document.createElement('p');
        p.className = 'hint';
        p.style.marginTop = '6px';
        p.textContent = `シーン候補: ${scenes.slice(0, 8).join(' / ')}${scenes.length > 8 ? ' ...' : ''}`;
        targetEl.appendChild(p);
      }
      if (sources.length > 0) {
        const p2 = document.createElement('p');
        p2.className = 'hint';
        p2.style.marginTop = '4px';
        const names = sources.slice(0, 8).map((s) => s.name);
        p2.textContent = `ソース候補: ${names.join(' / ')}${sources.length > 8 ? ' ...' : ''}`;
        targetEl.appendChild(p2);
      }
    } else {
      title.textContent = `接続失敗 (${res.reason || 'error'})`;
      targetEl.appendChild(title);
      const p = document.createElement('p');
      p.style.margin = '4px 0 0';
      p.textContent = res.message || 'OBS に接続できませんでした。';
      targetEl.appendChild(p);
    }
  }

  // --- Tabs ---
  function switchTab(tabName) {
    state.activeTab = tabName;
    document.querySelectorAll('.tab-btn').forEach((btn) => {
      const isTarget = btn.dataset.tab === tabName;
      btn.classList.toggle('active', isTarget);
      btn.setAttribute('aria-selected', isTarget ? 'true' : 'false');
    });
    document.querySelectorAll('.tab-pane').forEach((pane) => {
      const isTarget = pane.id === `tab-${tabName}`;
      pane.hidden = !isTarget;
      pane.classList.toggle('active', isTarget);
    });
  }

  // --- Dashboard & Feature List ---
  function renderDashboard() {
    const grid = document.getElementById('widget-cards-grid');
    if (!grid) return;
    grid.innerHTML = '';

    let enabledCount = 0;
    for (const w of WIDGET_CATALOG) {
      const isEnabled = Boolean(state.enabledWidgets[w.id]);
      if (isEnabled) enabledCount += 1;

      const card = document.createElement('article');
      card.className = `widget-card ${isEnabled ? 'is-enabled' : 'is-disabled'}`;
      card.dataset.widgetId = w.id;

      const head = document.createElement('div');
      head.className = 'widget-card-head';

      const titleWrap = document.createElement('div');
      titleWrap.className = 'widget-title-wrap';

      const title = document.createElement('h3');
      title.className = 'widget-name';
      title.textContent = w.name;
      titleWrap.appendChild(title);

      const badge = document.createElement('span');
      badge.className = `badge ${w.requiresExternal ? 'badge-ext' : 'badge-free'}`;
      badge.textContent = w.requiresExternal ? '外部連携が必要' : '登録不要';
      titleWrap.appendChild(badge);

      const isSaving = Boolean(state.savingWidgets[w.id]);
      const toggleLabel = document.createElement('label');
      toggleLabel.className = 'toggle-switch';
      const chk = document.createElement('input');
      chk.type = 'checkbox';
      chk.checked = isEnabled;
      chk.disabled = isSaving;
      chk.setAttribute('aria-label', `${w.name}を有効化`);
      const chkSpan = document.createElement('span');
      chkSpan.textContent = isSaving ? '保存中...' : (isEnabled ? '有効' : '無効');
      chk.addEventListener('change', async () => {
        if (state.savingWidgets[w.id]) {
          chk.checked = Boolean(state.enabledWidgets[w.id]);
          return;
        }
        const prevVal = Boolean(state.enabledWidgets[w.id]);
        const nextVal = chk.checked;
        const myEpoch = (state.widgetToggleEpoch[w.id] || 0) + 1;
        state.widgetToggleEpoch[w.id] = myEpoch;
        state.savingWidgets[w.id] = true;
        state.enabledWidgets[w.id] = nextVal;
        renderDashboard();
        try {
          await apiSaveConfig({ enabled_widgets: { [w.id]: nextVal } });
          if (state.widgetToggleEpoch[w.id] !== myEpoch) return;
          showToast(`${w.name}を${nextVal ? '有効' : '無効'}にしました`);
        } catch (err) {
          if (state.widgetToggleEpoch[w.id] !== myEpoch) return;
          state.enabledWidgets[w.id] = prevVal;
          showToast(err.message, true);
        } finally {
          if (state.widgetToggleEpoch[w.id] === myEpoch) {
            state.savingWidgets[w.id] = false;
            renderDashboard();
          }
        }
      });
      toggleLabel.appendChild(chk);
      toggleLabel.appendChild(chkSpan);

      head.appendChild(titleWrap);
      head.appendChild(toggleLabel);
      card.appendChild(head);

      const desc = document.createElement('p');
      desc.className = 'widget-desc';
      desc.textContent = w.description;
      card.appendChild(desc);

      if (w.obsUrl) {
        const urlBox = document.createElement('div');
        urlBox.className = 'obs-url-box';

        const meta = document.createElement('div');
        meta.className = 'obs-url-meta';
        const metaLabel = document.createElement('span');
        metaLabel.textContent = 'OBS ブラウザソース';
        const metaSize = document.createElement('span');
        metaSize.textContent = `推奨: ${w.obsSize}`;
        meta.appendChild(metaLabel);
        meta.appendChild(metaSize);
        urlBox.appendChild(meta);

        const row = document.createElement('div');
        row.className = 'obs-url-row';
        const urlFull = fullObsUrl(w.obsUrl);
        const urlSpan = document.createElement('span');
        urlSpan.className = 'obs-url-text';
        urlSpan.textContent = urlFull;
        urlSpan.title = urlFull;
        const copyBtn = document.createElement('button');
        copyBtn.type = 'button';
        copyBtn.className = 'btn btn-sm btn-secondary';
        copyBtn.textContent = 'コピー';
        copyBtn.addEventListener('click', () => copyText(urlFull));
        row.appendChild(urlSpan);
        row.appendChild(copyBtn);
        urlBox.appendChild(row);
        card.appendChild(urlBox);
      } else if (w.obsLocalGuide) {
        const guideBox = document.createElement('div');
        guideBox.className = 'obs-url-box obs-local-guide';

        const meta = document.createElement('div');
        meta.className = 'obs-url-meta';
        const metaLabel = document.createElement('span');
        metaLabel.textContent = w.obsLocalGuide.label;
        const metaSize = document.createElement('span');
        metaSize.textContent = `推奨: ${w.obsSize}`;
        meta.appendChild(metaLabel);
        meta.appendChild(metaSize);
        guideBox.appendChild(meta);

        const guideText = document.createElement('p');
        guideText.className = 'hint';
        guideText.style.margin = '0';
        guideText.textContent = w.obsLocalGuide.summary;
        guideBox.appendChild(guideText);
        card.appendChild(guideBox);
      }

      const actions = document.createElement('div');
      actions.className = 'widget-actions';

      if (w.hasStyleEditor) {
        const btnStyle = document.createElement('button');
        btnStyle.type = 'button';
        btnStyle.className = 'btn btn-sm btn-secondary';
        btnStyle.textContent = '見た目設定';
        btnStyle.addEventListener('click', () => {
          selectStyleWidget(w.id);
          switchTab('styles');
        });
        actions.appendChild(btnStyle);
      }

      if (w.hasTickerTab) {
        const btnTicker = document.createElement('button');
        btnTicker.type = 'button';
        btnTicker.className = 'btn btn-sm btn-secondary';
        btnTicker.textContent = '文面を編集';
        btnTicker.addEventListener('click', () => switchTab('ticker'));
        actions.appendChild(btnTicker);
      }

      for (const link of w.links) {
        const a = document.createElement('a');
        a.className = 'btn btn-sm btn-ghost';
        a.href = link.href;
        a.textContent = link.label;
        actions.appendChild(a);
      }

      if (actions.children.length > 0) {
        card.appendChild(actions);
      }

      grid.appendChild(card);
    }

    const badgeEl = document.getElementById('enabled-count-badge');
    if (badgeEl) {
      badgeEl.textContent = `有効: ${enabledCount} / ${WIDGET_CATALOG.length}`;
    }
  }

  // --- First-Run Setup Wizard ---
  function syncCommonInputsFromConfig(cfg) {
    const port = (cfg && cfg.obs_ws_port) || 4455;
    const pwConfigured = Boolean(cfg && cfg.obs_password_configured);
    const pwNote = pwConfigured
      ? '設定済みです（変更する場合のみ新しいパスワードを入力してください）'
      : '未設定です（OBS 側でパスワード認証が有効な場合は入力してください）';

    const elPort = document.getElementById('common-obs-port');
    const elPw = document.getElementById('common-obs-password');
    const elPwStatus = document.getElementById('common-obs-pw-status');
    const elStreamer = document.getElementById('common-streamer-name');
    const elChannel = document.getElementById('common-channel-name');
    const elYt = document.getElementById('common-youtube-handle');

    if (elPort) elPort.value = String(port);
    if (elPw) elPw.value = '';
    if (elPwStatus) elPwStatus.textContent = pwNote;
    if (elStreamer) elStreamer.value = (cfg && cfg.streamer_name) || '';
    if (elChannel) elChannel.value = (cfg && cfg.channel_name) || '';
    if (elYt) elYt.value = (cfg && cfg.youtube_handle) || '';
  }

  function syncWizardInputsFromConfig(cfg) {
    const port = (cfg && cfg.obs_ws_port) || 4455;
    const pwConfigured = Boolean(cfg && cfg.obs_password_configured);
    const pwNote = pwConfigured
      ? '設定済みです（変更する場合のみ新しいパスワードを入力してください）'
      : '未設定です（OBS 側でパスワード認証が有効な場合は入力してください）';
    const streamerName = (cfg && cfg.streamer_name) || '';
    const channelName = (cfg && cfg.channel_name) || '';
    const youtubeHandle = (cfg && cfg.youtube_handle) || '';

    const elPort = document.getElementById('wiz-obs-port');
    const elPw = document.getElementById('wiz-obs-password');
    const elPwHint = document.getElementById('wiz-obs-pw-hint');
    const elStreamer = document.getElementById('wiz-streamer-name');
    const elChannel = document.getElementById('wiz-channel-name');
    const elYt = document.getElementById('wiz-youtube-handle');

    if (elPort) elPort.value = String(port);
    if (elPw) elPw.value = '';
    if (elPwHint) elPwHint.textContent = pwNote;
    if (elStreamer) elStreamer.value = streamerName;
    if (elChannel) elChannel.value = channelName;
    if (elYt) elYt.value = youtubeHandle;

    state.wizardStep3Snapshot = {
      streamer_name: streamerName.trim(),
      channel_name: channelName.trim(),
      youtube_handle: youtubeHandle.trim(),
    };
  }

  function applyWizardConfigSnapshot(cfg) {
    state.config = cfg;
    state.enabledWidgets = Object.assign({}, (cfg && cfg.enabled_widgets) || {});
    state.configuredWidgets = Object.assign({}, (cfg && cfg.configured_widgets) || {});
    if (cfg && cfg.wizard_initial_enabled && typeof cfg.wizard_initial_enabled === 'object') {
      state.wizardInitialEnabled = Object.assign({}, cfg.wizard_initial_enabled);
    } else {
      state.wizardInitialEnabled = Object.assign({}, state.enabledWidgets);
    }

    const banner = document.getElementById('config-error-banner');
    const detail = document.getElementById('config-error-detail');
    if (cfg && cfg.config_status && cfg.config_status.status === 'corrupt') {
      if (banner) banner.hidden = false;
      if (detail) detail.textContent = cfg.config_status.error || 'JSON 構文を確認してください。';
      state.wizardBlockedReason = '設定ファイルが破損しているため保存できません。先に設定ファイルを修復してください。';
    } else {
      if (banner) banner.hidden = true;
      state.wizardBlockedReason = '';
    }

    syncWizardInputsFromConfig(cfg);
  }

  const WIZARD_LOADING_REASON = '最新設定を読み込み中です。完了してから操作してください。';

  function getWizardGuardReason() {
    if (state.wizardLoading) return WIZARD_LOADING_REASON;
    return state.wizardBlockedReason || '';
  }

  function syncWizardLoadingState() {
    const disabled = Boolean(state.wizardLoading);
    for (const id of ['btn-wiz-obs-save', 'btn-wiz-finish']) {
      const btn = document.getElementById(id);
      if (btn) btn.disabled = disabled;
    }
  }

  async function openWizard(options = {}) {
    const sec = document.getElementById('wizard-section');
    if (!sec) return;
    const epoch = ++state.wizardOpenEpoch;
    const skipFetch = Boolean(options && options.skipFetch);
    const initialMap = Object.keys(state.wizardInitialEnabled).length > 0
      ? state.wizardInitialEnabled
      : state.enabledWidgets;
    state.wizardDraftEnabled = { ...initialMap };
    state.wizardStep = 1;
    state.wizardLoading = !skipFetch;
    sec.hidden = false;
    renderWizardWidgets();
    syncWizardLoadingState();
    setWizardStep(1);
    if (typeof sec.scrollIntoView === 'function') {
      sec.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }

    if (skipFetch) {
      if (state.wizardBlockedReason) {
        showToast(state.wizardBlockedReason, true);
      }
      return;
    }

    try {
      const doFetch = typeof window.authFetch === 'function' ? window.authFetch : fetch;
      const res = await doFetch('/api/config', { cache: 'no-store' });
      if (epoch !== state.wizardOpenEpoch || sec.hidden) return;
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const cfg = await res.json();
      if (epoch !== state.wizardOpenEpoch || sec.hidden) return;

      state.wizardLoading = false;
      applyWizardConfigSnapshot(cfg);
      state.wizardDraftEnabled = { ...state.wizardInitialEnabled };
      syncCommonInputsFromConfig(cfg);
      renderWizardWidgets();
      syncWizardLoadingState();
      if (state.wizardStep === 4) {
        renderWizardObsGuide();
      }
      if (state.wizardBlockedReason) {
        showToast(state.wizardBlockedReason, true);
      }
    } catch (err) {
      if (epoch !== state.wizardOpenEpoch || sec.hidden) return;
      state.wizardLoading = false;
      state.wizardBlockedReason = '最新設定の読み込みに失敗したため、既存設定保護のため保存を停止しています。';
      renderWizardWidgets();
      syncWizardLoadingState();
      showToast(state.wizardBlockedReason, true);
    }
  }

  function closeWizard() {
    state.wizardOpenEpoch += 1;
    state.wizardLoading = false;
    syncWizardLoadingState();
    const sec = document.getElementById('wizard-section');
    if (sec) sec.hidden = true;
  }

  function setWizardStep(step) {
    state.wizardStep = step;
    document.querySelectorAll('#wizard-step-bar .step-item').forEach((item) => {
      const s = Number(item.dataset.step);
      item.classList.toggle('active', s === step);
      item.classList.toggle('done', s < step);
    });
    document.querySelectorAll('[data-wizard-pane]').forEach((pane) => {
      pane.hidden = Number(pane.dataset.wizardPane) !== step;
    });
    if (step === 4) {
      renderWizardObsGuide();
    }
  }

  function renderWizardWidgets() {
    const freeWrap = document.getElementById('wizard-widgets-free');
    const extWrap = document.getElementById('wizard-widgets-ext');
    if (!freeWrap || !extWrap) return;
    freeWrap.innerHTML = '';
    extWrap.innerHTML = '';

    for (const w of WIDGET_CATALOG) {
      const isConfigured = Boolean(state.configuredWidgets && state.configuredWidgets[w.id]);
      const label = document.createElement('label');
      label.className = isConfigured ? 'wizard-widget-opt is-configured' : 'wizard-widget-opt';
      const chk = document.createElement('input');
      chk.type = 'checkbox';
      chk.dataset.widgetId = w.id;
      chk.checked = Boolean(state.wizardDraftEnabled[w.id]);
      chk.disabled = Boolean(state.wizardLoading);
      chk.addEventListener('change', () => {
        if (state.wizardLoading) {
          chk.checked = Boolean(state.wizardDraftEnabled[w.id]);
          return;
        }
        state.wizardDraftEnabled[w.id] = chk.checked;
      });
      const textDiv = document.createElement('div');
      const titleRow = document.createElement('div');
      titleRow.className = 'wizard-widget-title';
      const strong = document.createElement('strong');
      strong.textContent = w.name;
      titleRow.appendChild(strong);
      if (isConfigured) {
        const badge = document.createElement('span');
        badge.className = 'badge badge-configured';
        badge.textContent = '設定済み';
        titleRow.appendChild(badge);
      }
      const small = document.createElement('span');
      small.className = 'hint';
      small.textContent = w.description;
      textDiv.appendChild(titleRow);
      textDiv.appendChild(small);

      label.appendChild(chk);
      label.appendChild(textDiv);
      (w.requiresExternal ? extWrap : freeWrap).appendChild(label);
    }
  }

  function renderWizardObsGuide() {
    const list = document.getElementById('wizard-obs-guide-list');
    if (!list) return;
    list.innerHTML = '';
    const selected = WIDGET_CATALOG.filter(
      (w) => state.wizardDraftEnabled[w.id] && (w.obsUrl || w.obsLocalGuide),
    );
    if (selected.length === 0) {
      const p = document.createElement('p');
      p.className = 'hint';
      p.textContent = 'ブラウザソース登録が必要な機能は選択されていません（後から管理画面トップでいつでも追加できます）。';
      list.appendChild(p);
      return;
    }
    for (const w of selected) {
      const item = document.createElement('div');
      item.className = 'guide-item';
      const top = document.createElement('div');
      top.className = 'obs-url-meta';
      const nameStrong = document.createElement('strong');
      nameStrong.style.color = '#e2e8f0';
      nameStrong.textContent = w.name;
      const sizeSpan = document.createElement('span');
      sizeSpan.textContent = `推奨サイズ: ${w.obsSize}`;
      top.appendChild(nameStrong);
      top.appendChild(sizeSpan);
      item.appendChild(top);

      if (w.obsUrl) {
        const urlFull = fullObsUrl(w.obsUrl);
        const row = document.createElement('div');
        row.className = 'obs-url-row';
        const urlSpan = document.createElement('span');
        urlSpan.className = 'obs-url-text';
        urlSpan.textContent = urlFull;
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'btn btn-sm btn-secondary';
        btn.textContent = 'URL コピー';
        btn.addEventListener('click', () => copyText(urlFull));
        row.appendChild(urlSpan);
        row.appendChild(btn);
        item.appendChild(row);
      } else if (w.obsLocalGuide) {
        const guideText = document.createElement('p');
        guideText.className = 'hint';
        guideText.style.margin = '0';
        guideText.textContent = w.obsLocalGuide.summary;
        item.appendChild(guideText);
      }
      list.appendChild(item);
    }
  }

  // --- Style Editor ---
  function getActiveStyleObj() {
    const wkey = state.activeStyleWidget;
    if (!state.widgetStyles[wkey]) {
      state.widgetStyles[wkey] = { ...STYLE_PRESETS[wkey].default.values, custom_css: '' };
    }
    return state.widgetStyles[wkey];
  }

  function selectStyleWidget(wkey) {
    if (!STYLE_FIELD_DEFS[wkey]) return;
    state.activeStyleWidget = wkey;
    document.querySelectorAll('[data-style-widget]').forEach((btn) => {
      btn.classList.toggle('active', btn.dataset.styleWidget === wkey);
    });
    const openLink = document.getElementById('link-preview-open');
    if (openLink && STYLE_OPEN_URLS[wkey]) {
      openLink.href = STYLE_OPEN_URLS[wkey];
    }
    renderStyleEditor();
  }

  function renderStyleEditor() {
    const wkey = state.activeStyleWidget;
    const styleObj = getActiveStyleObj();
    const presetsWrap = document.getElementById('style-preset-buttons');
    const fieldsWrap = document.getElementById('style-fields-container');
    const cssInput = document.getElementById('style-custom-css');
    const cssCount = document.getElementById('style-css-count');
    if (!presetsWrap || !fieldsWrap || !cssInput) return;

    presetsWrap.innerHTML = '';
    const presets = STYLE_PRESETS[wkey] || {};
    Object.entries(presets).forEach(([pkey, pdef]) => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = `chip-btn ${styleObj.preset === pkey ? 'active' : ''}`;
      btn.textContent = pdef.label;
      btn.addEventListener('click', () => {
        Object.assign(styleObj, pdef.values);
        renderStyleEditor();
      });
      presetsWrap.appendChild(btn);
    });

    fieldsWrap.innerHTML = '';
    for (const def of STYLE_FIELD_DEFS[wkey]) {
      const field = document.createElement('div');
      field.className = 'field';
      const label = document.createElement('label');
      label.textContent = def.label;
      const inputId = `style-field-${wkey}-${def.key}`;
      label.htmlFor = inputId;
      field.appendChild(label);

      if (def.type === 'color') {
        const row = document.createElement('div');
        row.className = 'color-input-row';
        const picker = document.createElement('input');
        picker.type = 'color';
        picker.id = inputId;
        picker.value = styleObj[def.key] || '#ffffff';
        const text = document.createElement('input');
        text.type = 'text';
        text.value = styleObj[def.key] || '#ffffff';
        text.maxLength = 7;
        picker.addEventListener('input', () => {
          styleObj[def.key] = picker.value;
          text.value = picker.value;
          renderStylePreview();
        });
        text.addEventListener('input', () => {
          const v = text.value.trim();
          styleObj[def.key] = v;
          if (/^#[0-9a-fA-F]{6}$/.test(v)) picker.value = v;
          renderStylePreview();
        });
        row.appendChild(picker);
        row.appendChild(text);
        field.appendChild(row);
      } else if (def.type === 'range') {
        const inp = document.createElement('input');
        inp.type = 'range';
        inp.id = inputId;
        inp.min = String(def.min);
        inp.max = String(def.max);
        inp.step = String(def.step);
        inp.value = String(styleObj[def.key] ?? def.max);
        const valSpan = document.createElement('span');
        valSpan.className = 'hint';
        valSpan.textContent = `${Math.round(Number(inp.value) * 100)}%`;
        inp.addEventListener('input', () => {
          const num = Number(inp.value);
          styleObj[def.key] = num;
          valSpan.textContent = `${Math.round(num * 100)}%`;
          renderStylePreview();
        });
        field.appendChild(inp);
        field.appendChild(valSpan);
      } else if (def.type === 'number') {
        const inp = document.createElement('input');
        inp.type = 'number';
        inp.id = inputId;
        inp.min = String(def.min);
        inp.max = String(def.max);
        inp.step = String(def.step || 1);
        inp.value = String(styleObj[def.key] ?? def.min);
        inp.addEventListener('input', () => {
          const num = Number(inp.value);
          if (Number.isFinite(num)) {
            styleObj[def.key] = def.step && def.step < 1 ? num : Math.round(num);
            renderStylePreview();
          }
        });
        field.appendChild(inp);
      } else if (def.type === 'select') {
        const sel = document.createElement('select');
        sel.id = inputId;
        for (const [optVal, optLabel] of def.options) {
          const opt = document.createElement('option');
          opt.value = optVal;
          opt.textContent = optLabel;
          sel.appendChild(opt);
        }
        sel.value = styleObj[def.key] || def.options[0][0];
        sel.addEventListener('change', () => {
          styleObj[def.key] = sel.value;
          renderStylePreview();
        });
        field.appendChild(sel);
      } else {
        const inp = document.createElement('input');
        inp.type = 'text';
        inp.id = inputId;
        if (def.maxLength) inp.maxLength = def.maxLength;
        inp.value = String(styleObj[def.key] ?? '');
        inp.addEventListener('input', () => {
          styleObj[def.key] = inp.value;
          renderStylePreview();
        });
        field.appendChild(inp);
      }

      fieldsWrap.appendChild(field);
    }

    cssInput.value = styleObj.custom_css || '';
    if (cssCount) cssCount.textContent = `${cssInput.value.length} / 4000`;
    renderStylePreview();
  }

  function hexToRgbaPreview(hex, opacity) {
    const clean = String(hex || '#0f172a').replace('#', '');
    if (clean.length !== 6) return `rgba(15, 23, 42, ${opacity ?? 0.8})`;
    const r = parseInt(clean.slice(0, 2), 16);
    const g = parseInt(clean.slice(2, 4), 16);
    const b = parseInt(clean.slice(4, 6), 16);
    return `rgba(${r}, ${g}, ${b}, ${opacity ?? 0.8})`;
  }

  function renderStylePreview() {
    const stage = document.getElementById('style-preview-stage');
    if (!stage) return;
    const wkey = state.activeStyleWidget;
    const s = getActiveStyleObj();
    stage.innerHTML = '';

    if (wkey === 'clock') {
      const card = document.createElement('div');
      card.style.padding = '10px 18px';
      card.style.borderRadius = `${s.border_radius ?? 14}px`;
      card.style.background = hexToRgbaPreview(s.bg_color, s.bg_opacity);
      card.style.border = '2px solid rgba(255,255,255,0.22)';
      card.style.textAlign = 'center';
      card.style.color = s.text_color || '#ffffff';
      const accentColor = s.accent_color || '#ffffff';
      const d = document.createElement('div');
      d.style.fontSize = `${Math.min(28, Math.max(12, Math.round((s.date_font_size || 28) * 0.7)))}px`;
      d.style.fontWeight = '700';
      d.appendChild(document.createTextNode('12/15 '));
      const dDay = document.createElement('span');
      dDay.style.color = accentColor;
      dDay.textContent = '(火)';
      d.appendChild(dDay);
      const t = document.createElement('div');
      t.style.fontSize = `${Math.min(44, Math.max(18, Math.round((s.time_font_size || 46) * 0.75)))}px`;
      t.style.fontWeight = '700';
      t.style.fontFamily = 'ui-monospace, monospace';
      t.appendChild(document.createTextNode('21'));
      const tColon = document.createElement('span');
      tColon.style.color = accentColor;
      tColon.textContent = ':';
      t.appendChild(tColon);
      t.appendChild(document.createTextNode('30'));
      card.appendChild(d);
      card.appendChild(t);
      stage.appendChild(card);
    } else if (wkey === 'ticker') {
      const bar = document.createElement('div');
      bar.style.width = '100%';
      bar.style.height = `${Math.min(68, Math.max(32, s.bar_height || 56))}px`;
      bar.style.background = hexToRgbaPreview(s.bg_color, s.bg_opacity);
      bar.style.display = 'flex';
      bar.style.alignItems = 'center';
      bar.style.overflow = 'hidden';
      bar.style.borderRadius = '6px';
      if ((s.badge_text || '').trim()) {
        const badge = document.createElement('div');
        badge.style.background = s.accent_color || '#a970ff';
        badge.style.color = '#fff';
        badge.style.padding = '0 12px';
        badge.style.height = '100%';
        badge.style.display = 'flex';
        badge.style.alignItems = 'center';
        badge.style.fontWeight = '800';
        badge.textContent = s.badge_text.trim();
        bar.appendChild(badge);
      }
      const txt = document.createElement('div');
      txt.style.padding = '0 12px';
      txt.style.color = s.text_color || '#ffffff';
      txt.style.fontSize = `${Math.min(24, Math.max(12, Math.round((s.font_size || 46) * 0.45)))}px`;
      txt.style.fontWeight = '700';
      txt.style.whiteSpace = 'nowrap';
      txt.textContent = '配信へのご参加ありがとうございます！ ◆';
      bar.appendChild(txt);
      stage.appendChild(bar);
    } else if (wkey === 'stamp_alert') {
      const wrap = document.createElement('div');
      wrap.style.width = '100%';
      wrap.style.display = 'flex';
      wrap.style.justifyContent = s.position === 'right' ? 'flex-end' : 'flex-start';
      const box = document.createElement('div');
      const sz = Math.min(120, Math.max(40, Math.round((s.stamp_size || 130) * 0.65)));
      box.style.width = `${sz}px`;
      box.style.height = `${sz}px`;
      box.style.borderRadius = '16px';
      box.style.background = 'linear-gradient(135deg, #a855f7, #38bdf8)';
      box.style.display = 'flex';
      box.style.alignItems = 'center';
      box.style.justifyContent = 'center';
      box.style.fontSize = `${Math.round(sz * 0.5)}px`;
      box.style.filter = `drop-shadow(0 6px 14px rgba(0, 0, 0, ${s.shadow_opacity ?? 0.85}))`;
      box.textContent = '✨';
      wrap.appendChild(box);
      stage.appendChild(wrap);
    } else if (wkey === 'comment_viewer') {
      const card = document.createElement('div');
      card.style.width = '100%';
      card.style.padding = '10px 14px';
      card.style.borderRadius = s.preset === 'comic' ? '18px' : '10px';
      card.style.background = hexToRgbaPreview(s.bg_color, s.bg_opacity);
      card.style.border = `2px solid ${s.accent_color || '#a855f7'}`;
      card.style.color = s.text_color || '#ffffff';
      const user = document.createElement('div');
      user.style.fontSize = '12px';
      user.style.fontWeight = '700';
      user.style.color = s.accent_color || '#a855f7';
      user.textContent = 'リスナーA';
      const msg = document.createElement('div');
      msg.style.fontSize = `${Math.min(26, Math.max(12, s.font_size || 16))}px`;
      msg.style.fontWeight = '700';
      msg.textContent = 'こんにちは！配信楽しみにしています！';
      card.appendChild(user);
      card.appendChild(msg);
      stage.appendChild(card);
    }
  }

  async function saveActiveStyle() {
    const wkey = state.activeStyleWidget;
    const styleObj = { ...getActiveStyleObj() };
    const cssInput = document.getElementById('style-custom-css');
    if (cssInput) styleObj.custom_css = cssInput.value;

    const payload = { widget_styles: { [wkey]: styleObj } };
    if (wkey === 'comment_viewer' && (styleObj.preset === 'default' || styleObj.preset === 'comic')) {
      payload.viewer_settings = { theme: styleObj.preset };
    }

    try {
      await apiSaveConfig(payload);
      state.widgetStyles[wkey] = styleObj;
      if (window.OBSWidgetStyle && typeof window.OBSWidgetStyle.broadcastStyleUpdate === 'function') {
        window.OBSWidgetStyle.broadcastStyleUpdate(wkey, styleObj);
      }
      if (wkey === 'comment_viewer') {
        try {
          const cvCh = new BroadcastChannel('obs_widgets_comment_viewer_v1');
          cvCh.postMessage({ type: 'update_settings', settings: { theme: styleObj.preset } });
          cvCh.close();
        } catch (e) {}
      }
      showToast('見た目設定を保存し、即時反映しました');
    } catch (err) {
      showToast(err.message, true);
    }
  }

  // --- Ticker Editor ---
  function broadcastTicker(text, speed) {
    try {
      const ch = new BroadcastChannel('stream_ticker_broadcast_v1');
      ch.postMessage({ type: 'UPDATE_TICKER', text, speed });
      ch.close();
    } catch (e) {}
    try {
      localStorage.setItem('stream_ticker_message_v1', text);
      localStorage.setItem('stream_ticker_speed_v1', String(speed));
    } catch (e) {}
  }

  function renderTickerPresets() {
    const list = document.getElementById('ticker-presets-list');
    if (!list) return;
    list.innerHTML = '';

    state.tickerPresets.forEach((preset, idx) => {
      const row = document.createElement('div');
      row.className = 'preset-row-card';

      const inpLabel = document.createElement('input');
      inpLabel.type = 'text';
      inpLabel.maxLength = 40;
      inpLabel.placeholder = 'ラベル';
      inpLabel.value = preset.label || '';
      inpLabel.addEventListener('input', () => {
        state.tickerPresets[idx].label = inpLabel.value;
      });

      const inpMsg = document.createElement('input');
      inpMsg.type = 'text';
      inpMsg.maxLength = 500;
      inpMsg.placeholder = 'お知らせメッセージ';
      inpMsg.value = preset.msg || '';
      inpMsg.addEventListener('input', () => {
        state.tickerPresets[idx].msg = inpMsg.value;
      });

      const btns = document.createElement('div');
      btns.className = 'inline-controls';

      const btnUse = document.createElement('button');
      btnUse.type = 'button';
      btnUse.className = 'btn btn-sm btn-secondary';
      btnUse.textContent = '表示';
      btnUse.addEventListener('click', async () => {
        const txt = (state.tickerPresets[idx].msg || '').trim();
        if (!txt) return;
        const textEl = document.getElementById('ticker-text-input');
        const speedEl = document.getElementById('ticker-speed-range');
        if (textEl) textEl.value = txt;
        const speed = Number(speedEl ? speedEl.value : 80);
        try {
          await apiSaveConfig({ current_ticker: txt, ticker_speed: speed });
          broadcastTicker(txt, speed);
          showToast(`「${state.tickerPresets[idx].label || '定型文'}」をお知らせバーへ反映しました`);
        } catch (err) {
          showToast(err.message, true);
        }
      });

      const btnDel = document.createElement('button');
      btnDel.type = 'button';
      btnDel.className = 'btn btn-sm btn-danger';
      btnDel.textContent = '削除';
      btnDel.disabled = state.tickerPresets.length <= 1;
      btnDel.addEventListener('click', () => {
        state.tickerPresets.splice(idx, 1);
        renderTickerPresets();
      });

      btns.appendChild(btnUse);
      btns.appendChild(btnDel);

      row.appendChild(inpLabel);
      row.appendChild(inpMsg);
      row.appendChild(btns);
      list.appendChild(row);
    });
  }

  // --- Initial Load ---
  async function loadInitialConfig() {
    const statusBadge = document.getElementById('server-status-badge');
    try {
      const doFetch = typeof window.authFetch === 'function' ? window.authFetch : fetch;
      const res = await doFetch('/api/config', { cache: 'no-store' });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const cfg = await res.json();
      state.config = cfg;

      if (statusBadge) {
        statusBadge.textContent = '接続中';
        statusBadge.className = 'pill pill-ok';
      }

      const linkController = document.getElementById('link-controller');
      if (linkController) {
        linkController.hidden = !cfg.controller_enabled;
      }

      const isLocal = ['localhost', '127.0.0.1', '[::1]'].includes(window.location.hostname);
      const tokenToggle = document.getElementById('btn-toggle-token');
      if (tokenToggle) {
        tokenToggle.hidden = isLocal;
      }

      applyWizardConfigSnapshot(cfg);
      state.widgetStyles = JSON.parse(JSON.stringify(cfg.widget_styles || {}));

      if (Array.isArray(cfg.ticker_presets) && cfg.ticker_presets.length > 0) {
        state.tickerPresets = cfg.ticker_presets.map((p) => ({
          label: String(p.label || ''),
          msg: String(p.msg || ''),
        }));
      }

      // Common fields (NEVER populate obs_password in plain text!)
      syncCommonInputsFromConfig(cfg);

      // Ticker editor
      document.getElementById('ticker-text-input').value = cfg.current_ticker || DEFAULT_TICKER_PRESETS[1].msg;
      const spd = Number(cfg.ticker_speed) || 80;
      document.getElementById('ticker-speed-range').value = String(spd);
      document.getElementById('ticker-speed-label').textContent = String(spd);

      renderDashboard();
      renderIntegrationsFromConfig(cfg, { preserveInputs: false });
      refreshYouTubeLiveStatus({ preserveInputs: false });
      selectStyleWidget(state.activeStyleWidget);
      renderTickerPresets();
      applyHashTab();

      if (!cfg.wizard_completed && (window.location.hash || '') !== '#integrations') {
        openWizard({ skipFetch: true });
      }
    } catch (err) {
      state.wizardBlockedReason = 'サーバー設定の読み込みに失敗したため、既存設定保護のため保存を停止しています。';
      if (statusBadge) {
        statusBadge.textContent = '未接続';
        statusBadge.className = 'pill pill-err';
      }
      showToast('サーバー設定の読み込みに失敗しました', true);
    }
  }

  // --- Event Bindings ---
  function bindEvents() {
    document.querySelectorAll('.tab-btn').forEach((btn) => {
      btn.addEventListener('click', () => switchTab(btn.dataset.tab));
    });

    document.querySelectorAll('[data-style-widget]').forEach((btn) => {
      btn.addEventListener('click', () => selectStyleWidget(btn.dataset.styleWidget));
    });

    document.getElementById('btn-open-wizard').addEventListener('click', () => { openWizard(); });
    document.getElementById('btn-rerun-wizard').addEventListener('click', () => { openWizard(); });
    document.getElementById('btn-close-wizard').addEventListener('click', closeWizard);

    document.getElementById('btn-toggle-token').addEventListener('click', () => {
      const panel = document.getElementById('token-panel');
      if (panel) panel.hidden = !panel.hidden;
    });

    document.getElementById('btn-save-token').addEventListener('click', () => {
      const val = (document.getElementById('api-token-input').value || '').trim();
      if (typeof window.setWidgetApiToken === 'function') {
        window.setWidgetApiToken(val);
      }
      document.getElementById('api-token-input').value = '';
      document.getElementById('token-panel').hidden = true;
      showToast('API トークンを適用しました');
    });

    // Wizard navigation
    document.getElementById('btn-wiz-next-1').addEventListener('click', () => setWizardStep(2));
    document.getElementById('btn-wiz-prev-2').addEventListener('click', () => setWizardStep(1));
    document.getElementById('btn-wiz-skip-2').addEventListener('click', () => setWizardStep(3));
    document.getElementById('btn-wiz-next-2').addEventListener('click', () => setWizardStep(3));
    document.getElementById('btn-wiz-prev-3').addEventListener('click', () => setWizardStep(2));
    document.getElementById('btn-wiz-prev-4').addEventListener('click', () => setWizardStep(3));

    document.getElementById('btn-wiz-obs-test').addEventListener('click', async () => {
      const port = parseObsPortInput(document.getElementById('wiz-obs-port').value);
      const pw = document.getElementById('wiz-obs-password').value;
      const resEl = document.getElementById('wiz-obs-result');
      try {
        const res = await apiTestObs(port, pw);
        renderObsTestResult(resEl, res);
      } catch (err) {
        showToast(err.message, true);
      }
    });

    document.getElementById('btn-wiz-obs-save').addEventListener('click', async () => {
      const guardReason = getWizardGuardReason();
      if (guardReason) {
        showToast(guardReason, true);
        return;
      }
      const port = parseObsPortInput(document.getElementById('wiz-obs-port').value);
      const pw = document.getElementById('wiz-obs-password').value;
      const payload = { obs_ws_port: port };
      if (pw !== '') payload.obs_password = pw;
      try {
        await apiSaveConfig(payload);
        document.getElementById('wiz-obs-password').value = '';
        document.getElementById('common-obs-port').value = String(port);
        if (pw !== '') {
          const note = '設定済みです（変更する場合のみ新しいパスワードを入力してください）';
          document.getElementById('wiz-obs-pw-hint').textContent = note;
          document.getElementById('common-obs-pw-status').textContent = note;
        }
        showToast('OBS 接続設定を保存しました');
      } catch (err) {
        showToast(err.message, true);
      }
    });

    document.getElementById('btn-wiz-next-3').addEventListener('click', async () => {
      const current = {
        streamer_name: document.getElementById('wiz-streamer-name').value.trim(),
        channel_name: document.getElementById('wiz-channel-name').value.trim(),
        youtube_handle: document.getElementById('wiz-youtube-handle').value.trim(),
      };
      const snap = state.wizardStep3Snapshot || { streamer_name: '', channel_name: '', youtube_handle: '' };
      const payload = {};
      for (const key of ['streamer_name', 'channel_name', 'youtube_handle']) {
        if (current[key] !== snap[key]) {
          payload[key] = current[key];
        }
      }
      if (Object.keys(payload).length === 0) {
        // 未変更時は保存を行わないため Step 4 閲覧自体は許可するが、ブロック中は警告を通知する
        if (state.wizardBlockedReason) {
          showToast(state.wizardBlockedReason, true);
        }
        setWizardStep(4);
        return;
      }
      const guardReason = getWizardGuardReason();
      if (guardReason) {
        showToast(guardReason, true);
        return;
      }
      try {
        await apiSaveConfig(payload);
        if ('streamer_name' in payload) {
          document.getElementById('common-streamer-name').value = payload.streamer_name;
          state.wizardStep3Snapshot.streamer_name = payload.streamer_name;
        }
        if ('channel_name' in payload) {
          document.getElementById('common-channel-name').value = payload.channel_name;
          state.wizardStep3Snapshot.channel_name = payload.channel_name;
        }
        if ('youtube_handle' in payload) {
          document.getElementById('common-youtube-handle').value = payload.youtube_handle;
          state.wizardStep3Snapshot.youtube_handle = payload.youtube_handle;
        }
        setWizardStep(4);
      } catch (err) {
        showToast(err.message, true);
      }
    });

    document.getElementById('btn-wiz-finish').addEventListener('click', async () => {
      const guardReason = getWizardGuardReason();
      if (guardReason) {
        showToast(guardReason, true);
        return;
      }
      try {
        await apiSaveConfig({
          enabled_widgets: { ...state.wizardDraftEnabled },
          wizard_completed: true,
        });
        for (const w of WIDGET_CATALOG) {
          state.widgetToggleEpoch[w.id] = (state.widgetToggleEpoch[w.id] || 0) + 1;
          state.savingWidgets[w.id] = false;
        }
        state.enabledWidgets = { ...state.wizardDraftEnabled };
        state.wizardInitialEnabled = { ...state.wizardDraftEnabled };
        for (const wid of ['screen_share_annotate', 'midi_keyboard', 'end_roll']) {
          state.configuredWidgets[wid] = Boolean(state.wizardDraftEnabled[wid]);
        }
        closeWizard();
        renderDashboard();
        showToast('初回セットアップを完了しました！');
      } catch (err) {
        showToast(err.message, true);
      }
    });

    // Style Editor events
    document.getElementById('style-custom-css').addEventListener('input', (ev) => {
      const s = getActiveStyleObj();
      s.custom_css = ev.target.value;
      document.getElementById('style-css-count').textContent = `${ev.target.value.length} / 4000`;
    });

    document.getElementById('btn-style-save').addEventListener('click', saveActiveStyle);
    document.getElementById('btn-style-reset').addEventListener('click', () => {
      const wkey = state.activeStyleWidget;
      state.widgetStyles[wkey] = { ...STYLE_PRESETS[wkey].default.values, custom_css: '' };
      renderStyleEditor();
      showToast('初期値に戻しました（保存ボタンで反映されます）');
    });

    // Ticker Editor events
    const speedRange = document.getElementById('ticker-speed-range');
    speedRange.addEventListener('input', () => {
      document.getElementById('ticker-speed-label').textContent = speedRange.value;
    });

    document.getElementById('btn-ticker-apply').addEventListener('click', async () => {
      const text = document.getElementById('ticker-text-input').value.trim();
      const speed = Number(speedRange.value) || 80;
      try {
        await apiSaveConfig({ current_ticker: text, ticker_speed: speed });
        broadcastTicker(text, speed);
        showToast('お知らせバーを即時反映して保存しました');
      } catch (err) {
        showToast(err.message, true);
      }
    });

    document.getElementById('btn-ticker-add-preset').addEventListener('click', () => {
      if (state.tickerPresets.length >= 20) {
        showToast('プリセットは最大 20 件までです', true);
        return;
      }
      state.tickerPresets.push({ label: `定型文 ${state.tickerPresets.length + 1}`, msg: '' });
      renderTickerPresets();
    });

    document.getElementById('btn-ticker-save-presets').addEventListener('click', async () => {
      try {
        await apiSaveConfig({ ticker_presets: state.tickerPresets });
        try {
          localStorage.setItem('stream_ticker_presets_v2', JSON.stringify(state.tickerPresets));
        } catch (e) {}
        showToast('定型文プリセットを保存しました');
      } catch (err) {
        showToast(err.message, true);
      }
    });

    // Common Settings events
    document.getElementById('btn-common-obs-test').addEventListener('click', async () => {
      const port = parseObsPortInput(document.getElementById('common-obs-port').value);
      const pw = document.getElementById('common-obs-password').value;
      const resEl = document.getElementById('common-obs-result');
      try {
        const res = await apiTestObs(port, pw);
        renderObsTestResult(resEl, res);
      } catch (err) {
        showToast(err.message, true);
      }
    });

    document.getElementById('btn-common-save').addEventListener('click', async () => {
      const port = parseObsPortInput(document.getElementById('common-obs-port').value);
      const pw = document.getElementById('common-obs-password').value;
      const payload = {
        obs_ws_port: port,
        streamer_name: document.getElementById('common-streamer-name').value.trim(),
        channel_name: document.getElementById('common-channel-name').value.trim(),
        youtube_handle: document.getElementById('common-youtube-handle').value.trim(),
      };
      if (pw !== '') {
        payload.obs_password = pw;
      }
      try {
        await apiSaveConfig(payload);
        document.getElementById('common-obs-password').value = '';
        if (state.config) {
          state.config.obs_ws_port = port;
          state.config.streamer_name = payload.streamer_name;
          state.config.channel_name = payload.channel_name;
          state.config.youtube_handle = payload.youtube_handle;
          if (pw !== '') state.config.obs_password_configured = true;
        }
        syncWizardInputsFromConfig({
          obs_ws_port: port,
          obs_password_configured: Boolean(pw !== '' || (state.config && state.config.obs_password_configured)),
          streamer_name: payload.streamer_name,
          channel_name: payload.channel_name,
          youtube_handle: payload.youtube_handle,
        });
        if (pw !== '') {
          const note = '設定済みです（変更する場合のみ新しいパスワードを入力してください）';
          const elCommonPwStatus = document.getElementById('common-obs-pw-status');
          if (elCommonPwStatus) elCommonPwStatus.textContent = note;
        }
        showToast('共通設定を保存しました');
      } catch (err) {
        showToast(err.message, true);
      }
    });

    // External Integrations events (Issue #155)
    for (const inputId of INTEGRATION_INPUT_IDS) {
      const el = document.getElementById(inputId);
      if (!el) continue;
      const evtType = el.tagName === 'SELECT' ? 'change' : 'input';
      el.addEventListener(evtType, () => markIntegrationInputDirty(inputId));
    }

    window.addEventListener('hashchange', applyHashTab);

    document.getElementById('btn-ext-refresh-all').addEventListener('click', async () => {
      await refreshAllIntegrations({ preserveInputs: true });
      showToast('外部連携の状態を更新しました');
    });

    document.getElementById('btn-copy-twitch-redirect').addEventListener('click', () => {
      copyText(document.getElementById('ext-twitch-redirect-uri').textContent || '');
    });
    document.getElementById('btn-copy-tc-redirect').addEventListener('click', () => {
      copyText(document.getElementById('ext-tc-redirect-uri').textContent || '');
    });
    document.getElementById('btn-copy-yt-redirect').addEventListener('click', () => {
      copyText(document.getElementById('ext-yt-redirect-uri').textContent || '');
    });

    // Twitch save / auth / test
    document.getElementById('btn-ext-twitch-save').addEventListener('click', async () => {
      const twFieldIds = ['ext-twitch-channel', 'ext-twitch-client-id', 'ext-twitch-client-secret'];
      const revSnap = snapshotDraftRevs(twFieldIds);
      const channel = document.getElementById('ext-twitch-channel').value.trim();
      const cid = document.getElementById('ext-twitch-client-id').value.trim();
      const csec = document.getElementById('ext-twitch-client-secret').value.trim();
      const payload = {};
      if (channel !== '') payload.channel_name = channel;
      if (cid !== '') payload.client_id = cid;
      if (csec !== '') payload.client_secret = csec;
      if (Object.keys(payload).length === 0) {
        showToast('保存する項目を入力してください', true);
        return;
      }
      try {
        await apiSaveConfig(payload);
        clearDirtyIfUnchanged(twFieldIds, revSnap, ['ext-twitch-client-secret']);
        if (channel !== '') {
          document.getElementById('common-channel-name').value = channel;
        }
        await refreshAllIntegrations({ preserveInputs: true, resetPlatforms: { twitch: true } });
        showToast('Twitch 認証情報を保存しました');
      } catch (err) {
        showToast(err.message, true);
      }
    });

    document.getElementById('btn-ext-twitch-auth').addEventListener('click', () => {
      window.open('/api/twitch/auth', '_blank', 'noopener');
    });

    document.getElementById('btn-ext-twitch-test').addEventListener('click', async () => {
      const resEl = document.getElementById('ext-twitch-result');
      const myEpoch = nextPlatformEpoch('twitch');
      try {
        const res = await apiPostJson('/api/twitch/connection-test', {});
        if (state.integrationState.twitch.epoch !== myEpoch) return;
        state.integrationState.twitch.lastTestRes = res;
        updatePlatformStages('twitch', res.stages, res);
        renderIntegrationTestResult(resEl, res);
      } catch (err) {
        if (state.integrationState.twitch.epoch !== myEpoch) return;
        showToast(err.message, true);
      }
    });

    // TwitCasting save / auth / test
    document.getElementById('btn-ext-tc-save').addEventListener('click', async () => {
      const tcFieldIds = ['ext-tc-client-id', 'ext-tc-client-secret', 'ext-tc-user-id'];
      const revSnap = snapshotDraftRevs(tcFieldIds);
      const cid = document.getElementById('ext-tc-client-id').value.trim();
      const csec = document.getElementById('ext-tc-client-secret').value.trim();
      const uid = document.getElementById('ext-tc-user-id').value.trim();
      const payload = {};
      if (cid !== '') payload.twitcasting_client_id = cid;
      if (csec !== '') payload.twitcasting_client_secret = csec;
      if (uid !== '') payload.twitcasting_user_id = uid;
      if (Object.keys(payload).length === 0) {
        showToast('保存する項目を入力してください', true);
        return;
      }
      try {
        await apiSaveConfig(payload);
        clearDirtyIfUnchanged(tcFieldIds, revSnap, ['ext-tc-client-secret']);
        await refreshAllIntegrations({ preserveInputs: true, resetPlatforms: { twitcasting: true } });
        showToast('ツイキャス認証情報を保存しました（再起動不要で認可へ進めます）');
      } catch (err) {
        showToast(err.message, true);
      }
    });

    document.getElementById('btn-ext-tc-auth').addEventListener('click', () => {
      window.open('/api/twitcasting/auth', '_blank', 'noopener');
    });

    document.getElementById('btn-ext-tc-test').addEventListener('click', async () => {
      const resEl = document.getElementById('ext-tc-result');
      const myEpoch = nextPlatformEpoch('twitcasting');
      try {
        const res = await apiPostJson('/api/twitcasting/connection-test', {});
        if (state.integrationState.twitcasting.epoch !== myEpoch) return;
        state.integrationState.twitcasting.lastTestRes = res;
        updatePlatformStages('twitcasting', res.stages, res);
        renderIntegrationTestResult(resEl, res);
      } catch (err) {
        if (state.integrationState.twitcasting.epoch !== myEpoch) return;
        showToast(err.message, true);
      }
    });

    // YouTube JSON file select & drag-and-drop
    const ytFileInput = document.getElementById('ext-yt-json-file');
    const ytDropzone = document.getElementById('ext-yt-dropzone');
    const ytFileNameEl = document.getElementById('ext-yt-file-name');
    const ytSaveJsonBtn = document.getElementById('btn-ext-yt-save-json');

    function handleYouTubeJsonFile(file) {
      if (!file) return;
      if (file.size > 65536) {
        showToast('JSON ファイルが大きすぎます（64KB 以内）', true);
        return;
      }
      const reader = new FileReader();
      reader.onload = () => {
        state.ytPendingJsonText = String(reader.result || '');
        state.ytPendingFileName = file.name || 'client_secret.json';
        if (ytFileNameEl) {
          ytFileNameEl.textContent = `選択中: ${state.ytPendingFileName}`;
        }
        if (ytSaveJsonBtn) ytSaveJsonBtn.disabled = false;
      };
      reader.onerror = () => {
        showToast('ファイルの読み込みに失敗しました', true);
      };
      reader.readAsText(file, 'utf-8');
    }

    if (ytFileInput) {
      ytFileInput.addEventListener('change', (ev) => {
        const file = ev.target.files && ev.target.files[0];
        handleYouTubeJsonFile(file);
      });
    }

    if (ytDropzone) {
      ['dragenter', 'dragover'].forEach((evtName) => {
        ytDropzone.addEventListener(evtName, (ev) => {
          ev.preventDefault();
          ytDropzone.classList.add('dragover');
        });
      });
      ['dragleave', 'drop'].forEach((evtName) => {
        ytDropzone.addEventListener(evtName, (ev) => {
          ev.preventDefault();
          ytDropzone.classList.remove('dragover');
        });
      });
      ytDropzone.addEventListener('drop', (ev) => {
        const file = ev.dataTransfer && ev.dataTransfer.files && ev.dataTransfer.files[0];
        handleYouTubeJsonFile(file);
      });
    }

    if (ytSaveJsonBtn) {
      ytSaveJsonBtn.addEventListener('click', async () => {
        if (!state.ytPendingJsonText) {
          showToast('JSON ファイルを選択してください', true);
          return;
        }
        const myEpoch = nextPlatformEpoch('youtube');
        try {
          const data = await apiPostJson('/api/youtube/live/client-secret', {
            raw_json: state.ytPendingJsonText,
          });
          state.ytPendingJsonText = '';
          state.ytPendingFileName = '';
          if (ytFileInput) ytFileInput.value = '';
          if (ytFileNameEl) ytFileNameEl.textContent = '保存済み（再起動不要で Google 認可へ進めます）';
          ytSaveJsonBtn.disabled = true;
          if (state.integrationState.youtube.epoch === myEpoch) {
            renderYouTubeLiveStatus(data.live_status, { preserveInputs: true, resetTestResult: true });
          }
          showToast('YouTube クライアント JSON を検証して保存しました');
        } catch (err) {
          showToast(err.message, true);
        }
      });
    }

    document.getElementById('btn-ext-yt-save-manual').addEventListener('click', async () => {
      const ytFieldIds = ['ext-yt-client-id', 'ext-yt-client-secret', 'ext-yt-client-type'];
      const revSnap = snapshotDraftRevs(ytFieldIds);
      const cid = document.getElementById('ext-yt-client-id').value.trim();
      const csec = document.getElementById('ext-yt-client-secret').value.trim();
      const ctype = document.getElementById('ext-yt-client-type').value || 'web';
      if (!cid) {
        showToast('Client ID を入力してください', true);
        return;
      }
      const payload = { client_id: cid, client_type: ctype };
      if (csec !== '') payload.client_secret = csec;
      const myEpoch = nextPlatformEpoch('youtube');
      try {
        const data = await apiPostJson('/api/youtube/live/client-secret', payload);
        clearDirtyIfUnchanged(ytFieldIds, revSnap, ['ext-yt-client-secret']);
        if (state.integrationState.youtube.epoch === myEpoch) {
          renderYouTubeLiveStatus(data.live_status, { preserveInputs: true, resetTestResult: true });
        }
        showToast('YouTube 認証情報を保存しました（再起動不要で認可へ進めます）');
      } catch (err) {
        showToast(err.message, true);
      }
    });

    document.getElementById('btn-ext-yt-auth').addEventListener('click', () => {
      window.open('/api/youtube/auth', '_blank', 'noopener');
    });

    document.getElementById('btn-ext-yt-test').addEventListener('click', async () => {
      const resEl = document.getElementById('ext-yt-result');
      const myEpoch = nextPlatformEpoch('youtube');
      try {
        const res = await apiPostJson('/api/youtube/live/connection-test', {});
        if (state.integrationState.youtube.epoch !== myEpoch) return;
        state.integrationState.youtube.lastTestRes = res;
        updatePlatformStages('youtube', res.stages, res);
        renderIntegrationTestResult(resEl, res);
      } catch (err) {
        if (state.integrationState.youtube.epoch !== myEpoch) return;
        showToast(err.message, true);
      }
    });

    try {
      const ytBc = new BroadcastChannel('obs_widgets_youtube_auth_v1');
      ytBc.onmessage = () => {
        refreshYouTubeLiveStatus({ preserveInputs: true });
      };
    } catch (e) {}

    try {
      const twBc = new BroadcastChannel('obs_widgets_twitch_auth_v1');
      twBc.onmessage = () => {
        refreshAllIntegrations({ preserveInputs: true });
      };
    } catch (e) {}

    try {
      const tcBc = new BroadcastChannel('obs_widgets_twitcasting_auth_v1');
      tcBc.onmessage = () => {
        refreshAllIntegrations({ preserveInputs: true });
      };
    } catch (e) {}

    window.addEventListener('focus', () => {
      if (state.activeTab === 'integrations') {
        refreshAllIntegrations({ preserveInputs: true });
      }
    });
  }

  bindEvents();
  loadInitialConfig();
})();
