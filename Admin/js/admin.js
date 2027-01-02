/**
 * 統合管理画面 (Admin/js/admin.js, Issue #154 / #184)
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
      requiresObs: false,
      requiresExternal: false,
      optionalObsNote: '',
      description: '日付・曜日・現在時刻を配信画面に表示します。',
      obsUrl: '/Clock/Date.html',
      obsSize: '320 × 140',
      hasStyleEditor: true,
      links: [],
    },
    {
      id: 'ticker',
      name: 'お知らせバー',
      requiresObs: false,
      requiresExternal: false,
      optionalObsNote: 'シーン連動を使う場合のみ OBS 接続が必要です（通常表示・文面編集のみなら不要）。',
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
      requiresObs: true,
      requiresExternal: false,
      optionalObsNote: '',
      description: 'マイク音量に合わせて口パク・瞬きするアバターを表示します。',
      obsUrl: '/PngTuber/index.html',
      obsSize: '600 × 600',
      hasStyleEditor: false,
      links: [{ label: '詳細設定', href: '/PngTuber/settings.html' }],
    },
    {
      id: 'voice_command',
      name: '音声コマンド',
      requiresObs: true,
      requiresExternal: false,
      optionalObsNote: '',
      description: '声のキーワードで OBS の音量・シーン・ミュートを操作します。',
      obsUrl: '',
      obsSize: 'ブラウザソース不要',
      noBrowserSource: true,
      hasStyleEditor: false,
      links: [{ label: '詳細設定', href: '/VoiceCommand/settings.html' }],
    },
    {
      id: 'screen_share_annotate',
      name: '安心画面共有＋注記',
      requiresObs: true,
      requiresExternal: false,
      optionalObsNote: '',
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
      requiresObs: true,
      requiresExternal: false,
      optionalObsNote: '',
      description: 'MIDI キーボードの演奏とコード名をリアルタイム表示します。',
      obsUrl: '/KeyboardVisualizer/viewer.html',
      obsSize: '1280 × 320',
      hasStyleEditor: false,
      links: [{ label: 'MIDI 入力画面', href: '/KeyboardVisualizer/keyboard.html' }],
    },
    {
      id: 'comment_viewer',
      name: 'コメント＆リスナー管理',
      requiresObs: false,
      requiresExternal: true,
      optionalObsNote: '多言語自動切り替え（翻訳・字幕連携）を使う場合は OBS 接続設定が必要です（単一言語のコメント表示のみなら不要）。',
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
      requiresObs: false,
      requiresExternal: false,
      optionalObsNote: '',
      description: 'チャットのスタンプを画面にカットイン表示します。共通設定で Twitch チャンネル名を設定すると動作します（開発者登録不要）。',
      obsUrl: '/StampAlert_Twitch/stamp-alert.html',
      obsSize: '1920 × 1080',
      hasStyleEditor: true,
      hasChannelShortcut: true,
      links: [],
    },
    {
      id: 'end_roll',
      name: 'エンドロール',
      requiresObs: false,
      requiresExternal: true,
      optionalObsNote: '',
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

  const TICKER_LIVE_SCENE_KEYS = ['liveMain', 'liveChat', 'live3', 'live4', 'live5'];
  const DEFAULT_OBS_SCENE_NAMES = {
    starting: 'Starting',
    liveMain: 'Live Main',
    liveChat: 'Live Chat',
    live3: '',
    live4: '',
    live5: '',
    intermission: '',
    ending: 'Ending',
  };
  const MIN_TICKER_LIVE_SLOTS = 1;
  const MAX_TICKER_LIVE_SLOTS = 5;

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
    configuredWidgets: {},
    widgetStyles: {},
    tickerPresets: DEFAULT_TICKER_PRESETS.map((p) => ({ ...p })),
    tickerSceneConfig: {
      starting: { scene: 'Starting', presetIdx: 0 },
      live: [
        { scene: 'Live Main', presetIdx: 1 },
        { scene: 'Live Chat', presetIdx: 1 },
      ],
      intermission: { scene: '', presetIdx: null },
      ending: { scene: 'Ending', presetIdx: 3 },
    },
    tickerObsScenes: [],
    tickerObsScenesFetched: false,
    tickerObsSceneFetchEpoch: 0,
    tickerObsSceneFetchingCount: 0,
    tickerPresetSelectEls: [],
    tickerSceneSlotControls: [],
    tickerSaving: false,
    tickerDraftDirty: false,
    tickerDraftRev: 0,
    tickerSyncEpoch: 0,
    tickerPollTimer: null,
    activeTab: 'dashboard',
    activeStyleWidget: 'clock',
    configBlockedReason: '',
    serverUnavailable: false,
    guideOpen: false,
    guideDismissedInSession: false,
    initialConfigEpoch: 0,
    tokenApplyCount: 0,
    obsStatusRefreshCount: 0,
    obsStatusEpoch: 0,
    dashboardRefreshEpoch: 0,
    commonSnapshot: {
      obs_ws_port: 4455,
      obs_audio_desktop: '',
      obs_media_keyboard_bgm: '',
      streamer_name: '',
      channel_name: '',
      youtube_handle: '',
    },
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
    streamPrep: {
      initialized: false,
      loaded: false,
      loadError: '',
      corruptRecovered: false,
      corruptMessage: '',
      platforms: null,
      presets: [],
      templates: { twitch: '{title}', youtube: '{title}', twitcasting: '{title}' },
      recentCategories: [],
      youtubeCategories: [],
      selectedPresetId: '',
      editingPresetId: null,
      editingTwitchCategory: null,
      currentTwitchCategory: null,
      lastResults: {},
      loadEpoch: 0,
      searchEpoch: 0,
      saveEpoch: 0,
      applyEpoch: 0,
      savingCount: 0,
      applyingCount: 0,
      ytSingleCount: 0,
      searchingCount: 0,
      // Phase 2: 固定コメント独立状態・epoch・カウンタ (ST-3)
      pinnedPresets: [],
      pinnedComment: {
        enabled: false,
        selected_preset_id: '',
        text: '',
        auto_pin_on_stream_start: false,
        auto_pin_delay_sec: 5,
      },
      editingPinnedPresetId: null,
      pinAuth: {
        loaded: false,
        linked: false,
        token_valid: false,
        pinned_comment_authorized: false,
        missing_optional_scopes: [],
        error_type: '',
        error: '',
      },
      pinLastResult: null,
      pinPartialMessageId: '',
      pinDiagnostics: {
        loaded: false,
        runtime: null,
        entries: [],
        error: '',
      },
      pinSaveEpoch: 0,
      pinSendEpoch: 0,
      pinAuthEpoch: 0,
      diagEpoch: 0,
      pinSavingCount: 0,
      pinSendingCount: 0,
      pinAuthLoadingCount: 0,
      diagLoadingCount: 0,
    },
    dataMigration: {
      initialized: false,
      loaded: false,
      loadError: '',
      panelOpen: false,
      dismissedInSession: false,
      localOnly: false,
      targetDataDir: '',
      targetHasExistingData: false,
      candidates: [],
      manualCandidate: null,
      manualError: '',
      selectedPath: '',
      lastResult: null,
      loadEpoch: 0,
      previewEpoch: 0,
      importEpoch: 0,
      loadingCount: 0,
      previewingCount: 0,
      importingCount: 0,
    },
    updater: {
      initialized: false,
      localOnly: false,
      selfUpdateSupported: false,
      installMode: '',
      disabledReason: '',
      disabledMessage: '',
      currentVersion: '',
      busy: false,
      release: null,
      lastState: null,
      corruptStateWarning: null,
      corruptDismissed: false,
      backups: [],
      selectedBackupId: '',
      rollbackConfirmed: false,
      checkError: '',
      actionError: '',
      reconnectTimedOut: false,
      dismissedKey: '',
      statusEpoch: 0,
      checkEpoch: 0,
      applyEpoch: 0,
      rollbackEpoch: 0,
      reconnectEpoch: 0,
      checkingCount: 0,
      applyingCount: 0,
      rollingBackCount: 0,
      reconnectingCount: 0,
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
    const validTabs = ['dashboard', 'stream-prep', 'integrations', 'styles', 'ticker', 'common'];
    if (validTabs.includes(hash)) {
      switchTab(hash);
    }
  }

  async function apiSaveConfig(payload) {
    if (state.configBlockedReason) {
      throw new Error(state.configBlockedReason);
    }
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
    const prevTab = state.activeTab;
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
    if (tabName === 'ticker') {
      startTickerLivePolling({ immediate: prevTab !== 'ticker' || !state.tickerPollTimer });
    } else {
      stopTickerLivePolling();
    }
    if (tabName === 'stream-prep') {
      loadStreamPrepState({ preserveInputs: state.streamPrep.initialized });
    }
  }

  // --- Dashboard & Feature List ---
  function getConfiguredCount() {
    return Object.values(state.configuredWidgets || {}).filter(Boolean).length;
  }

  function syncOnboardingGuideVisibility() {
    const guide = document.getElementById('onboarding-guide');
    if (!guide) return;
    guide.hidden = !state.guideOpen;
    const clockUrlEl = document.getElementById('guide-clock-url');
    if (clockUrlEl) clockUrlEl.textContent = fullObsUrl('/Clock/Date.html');
    const tickerUrlEl = document.getElementById('guide-ticker-url');
    if (tickerUrlEl) tickerUrlEl.textContent = fullObsUrl('/Ticker/info.html');
  }

  function renderObsGlobalStatus(kind, badgeText, detailText) {
    const badgeEl = document.getElementById('obs-status-badge');
    const detailEl = document.getElementById('obs-status-detail');
    if (badgeEl) {
      badgeEl.textContent = badgeText;
      badgeEl.className = `pill pill-${kind}`;
    }
    if (detailEl) {
      detailEl.textContent = detailText;
    }
  }

  function applyObsStatusPayload(data) {
    if (!data || typeof data !== 'object') {
      renderObsGlobalStatus('err', 'OBS 疎通できません', 'OBS の状態を確認できませんでした。');
      return;
    }
    if (data.ok) {
      const portLabel = data.port ? `（ポート ${data.port}）` : '';
      renderObsGlobalStatus('ok', `OBS 接続済み${portLabel}`, data.message || 'OBS WebSocket に接続できています。');
      return;
    }
    const reason = String(data.reason || 'connection_error');
    if (reason === 'auth_failed') {
      renderObsGlobalStatus(
        'err',
        'OBS パスワード不一致',
        data.message || 'OBS WebSocket のパスワードが一致しません。共通設定タブの OBS 接続設定を確認してください。'
      );
      return;
    }
    if (reason === 'config_corrupt') {
      renderObsGlobalStatus(
        'err',
        '設定破損のため確認停止',
        data.message || '設定ファイルが破損しているため OBS 接続確認を停止しています。'
      );
      return;
    }
    if (reason === 'not_running') {
      renderObsGlobalStatus(
        'err',
        '疎通できません（OBS 未起動 / WebSocket 無効）',
        data.message || 'OBS が起動していることと、WebSocket サーバーが有効になっていることを確認してください。'
      );
      return;
    }
    if (reason === 'timeout' || reason === 'protocol_error') {
      renderObsGlobalStatus(
        'err',
        '疎通できません（ポート競合または OBS 応答なし）',
        data.message || 'ポート競合や OBS 応答なしのため接続できませんでした。共通設定タブでポート番号を確認してください。'
      );
      return;
    }
    renderObsGlobalStatus(
      'err',
      '疎通できません',
      data.message || 'OBS WebSocket に接続できませんでした。共通設定タブで接続設定を確認してください。'
    );
  }

  async function refreshObsStatus(options = {}) {
    const force = Boolean(options && options.force);
    const myEpoch = ++state.obsStatusEpoch;
    if (state.serverUnavailable) {
      renderObsGlobalStatus('err', 'サーバー未接続のため確認不可', '統合サーバーに接続できないため OBS 状態を確認できません。');
      return;
    }
    if (state.config && state.config.config_status && state.config.config_status.status === 'corrupt') {
      renderObsGlobalStatus('err', '設定破損のため確認停止', '設定ファイルが破損しているため OBS 接続確認を停止しています。');
      return;
    }
    renderObsGlobalStatus('muted', 'OBS 確認中...', 'OBS WebSocket の接続状態を確認しています。');
    try {
      const doFetch = typeof window.authFetch === 'function' ? window.authFetch : fetch;
      const url = force ? '/api/obs/status?force=1' : '/api/obs/status';
      const res = await doFetch(url, { cache: 'no-store' });
      if (myEpoch !== state.obsStatusEpoch) return;
      if (res.status === 401 || res.status === 403) {
        const panel = document.getElementById('token-panel');
        if (panel) panel.hidden = false;
        renderObsGlobalStatus(
          'warn',
          '確認には API トークンが必要です',
          'LAN 端末から OBS 接続状態を確認するには、上の API トークンを入力して適用してください。'
        );
        return;
      }
      const data = await res.json().catch(() => ({}));
      if (myEpoch !== state.obsStatusEpoch) return;
      applyObsStatusPayload(data);
    } catch (err) {
      if (myEpoch !== state.obsStatusEpoch) return;
      renderObsGlobalStatus('err', 'サーバー未接続のため確認不可', '統合サーバーに接続できないため OBS 状態を確認できません。');
    }
  }

  async function refreshDashboardConfig() {
    if (state.serverUnavailable || !state.config || typeof state.config !== 'object') {
      state.dashboardRefreshEpoch += 1;
      await loadInitialConfig({
        forceObsStatus: true,
        applyHash: false,
        preserveUnsavedDrafts: true,
      });
      return false;
    }
    const myEpoch = ++state.dashboardRefreshEpoch;
    const myTickerEpoch = ++state.tickerSyncEpoch;
    try {
      const doFetch = typeof window.authFetch === 'function' ? window.authFetch : fetch;
      const res = await doFetch('/api/config', { cache: 'no-store' });
      if (!res.ok) return false;
      const cfg = await res.json();
      if (myEpoch !== state.dashboardRefreshEpoch) return false;
      const wasCorrupt = Boolean(
        state.config && state.config.config_status && state.config.config_status.status === 'corrupt'
      );
      const isCorrupt = Boolean(
        cfg && cfg.config_status && cfg.config_status.status === 'corrupt'
      );
      if (wasCorrupt && !isCorrupt) {
        state.dashboardRefreshEpoch += 1;
        await loadInitialConfig({
          forceObsStatus: true,
          applyHash: false,
          preserveUnsavedDrafts: true,
        });
        return false;
      }
      state.config.configured_widgets = cfg.configured_widgets;
      state.config.config_status = cfg.config_status;
      state.config.wizard_completed = Boolean(cfg.wizard_completed);
      state.configuredWidgets = Object.assign({}, (cfg && cfg.configured_widgets) || {});
      applyConfigStatusBanner(cfg);
      renderDashboard();
      syncOnboardingGuideVisibility();
      if (myTickerEpoch === state.tickerSyncEpoch) {
        if (typeof cfg.current_ticker === 'string') {
          state.config.current_ticker = cfg.current_ticker;
        }
        if (cfg.ticker_speed !== undefined) {
          state.config.ticker_speed = cfg.ticker_speed;
        }
        syncTickerDisplayFromConfig(cfg);
      }
      return true;
    } catch (e) {
      return false;
    }
  }

  function applyConfigStatusBanner(cfg) {
    const banner = document.getElementById('config-error-banner');
    const detail = document.getElementById('config-error-detail');
    if (cfg && cfg.config_status && cfg.config_status.status === 'corrupt') {
      if (banner) banner.hidden = false;
      if (detail) detail.textContent = cfg.config_status.error || 'JSON 構文を確認してください。';
      state.configBlockedReason = '設定ファイルが破損しているため保存できません。先に設定ファイルを修復してください。';
    } else {
      if (banner) banner.hidden = true;
      state.configBlockedReason = '';
    }
  }

  function renderDashboard() {
    const grid = document.getElementById('widget-cards-grid');
    if (!grid) return;
    grid.innerHTML = '';

    let configuredCount = 0;
    for (const w of WIDGET_CATALOG) {
      const isConfigured = Boolean(state.configuredWidgets && state.configuredWidgets[w.id]);
      if (isConfigured) configuredCount += 1;

      const card = document.createElement('article');
      card.className = isConfigured ? 'widget-card is-configured' : 'widget-card';
      card.dataset.widgetId = w.id;

      const head = document.createElement('div');
      head.className = 'widget-card-head';

      const titleWrap = document.createElement('div');
      titleWrap.className = 'widget-title-wrap';

      const title = document.createElement('h3');
      title.className = 'widget-name';
      title.textContent = w.name;
      titleWrap.appendChild(title);

      if (w.requiresObs || w.requiresExternal) {
        const badges = document.createElement('div');
        badges.className = 'widget-badges';
        if (w.requiresObs) {
          const obsBadge = document.createElement('span');
          obsBadge.className = 'badge badge-obs';
          obsBadge.textContent = 'OBS接続が必要';
          badges.appendChild(obsBadge);
        }
        if (w.requiresExternal) {
          const extBadge = document.createElement('span');
          extBadge.className = 'badge badge-ext';
          extBadge.textContent = '外部連携が必要';
          badges.appendChild(extBadge);
        }
        titleWrap.appendChild(badges);
      }

      head.appendChild(titleWrap);
      if (isConfigured) {
        const configuredBadge = document.createElement('span');
        configuredBadge.className = 'badge badge-configured';
        configuredBadge.textContent = '設定変更済み';
        head.appendChild(configuredBadge);
      }
      card.appendChild(head);

      const desc = document.createElement('p');
      desc.className = 'widget-desc';
      desc.textContent = w.description;
      card.appendChild(desc);

      if (w.optionalObsNote) {
        const note = document.createElement('p');
        note.className = 'widget-note';
        note.textContent = w.optionalObsNote;
        card.appendChild(note);
      }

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
      } else if (w.noBrowserSource) {
        const noSrcBox = document.createElement('div');
        noSrcBox.className = 'obs-url-box';
        const meta = document.createElement('div');
        meta.className = 'obs-url-meta';
        const metaLabel = document.createElement('span');
        metaLabel.textContent = 'OBS ブラウザソース';
        const metaSize = document.createElement('span');
        metaSize.textContent = 'ブラウザソース不要';
        meta.appendChild(metaLabel);
        meta.appendChild(metaSize);
        noSrcBox.appendChild(meta);
        card.appendChild(noSrcBox);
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

      if (w.hasChannelShortcut) {
        const btnCommon = document.createElement('button');
        btnCommon.type = 'button';
        btnCommon.className = 'btn btn-sm btn-ghost';
        btnCommon.textContent = '共通設定を開く';
        btnCommon.addEventListener('click', () => {
          switchTab('common');
          const chEl = document.getElementById('common-channel-name');
          if (chEl && typeof chEl.focus === 'function') chEl.focus();
        });
        actions.appendChild(btnCommon);
      }

      for (const link of w.links) {
        const a = document.createElement('a');
        a.className = 'btn btn-sm btn-ghost';
        a.href = link.href;
        a.target = '_blank';
        a.rel = 'noopener';
        a.textContent = `${link.label} ↗`;
        actions.appendChild(a);
      }

      if (actions.children.length > 0) {
        card.appendChild(actions);
      }

      grid.appendChild(card);
    }

    const badgeEl = document.getElementById('configured-count-badge');
    if (badgeEl) {
      badgeEl.textContent = `設定変更済み: ${configuredCount} 件`;
    }
  }

  const KEYBOARD_BGM_FADE_DEFAULT_MS = 1200;
  const KEYBOARD_BGM_FADE_MIN_MS = 0;
  const KEYBOARD_BGM_FADE_MAX_MS = 10000;

  function normalizeKeyboardBgmFadeMs(raw) {
    if (
      typeof raw === 'number' &&
      Number.isInteger(raw) &&
      raw >= KEYBOARD_BGM_FADE_MIN_MS &&
      raw <= KEYBOARD_BGM_FADE_MAX_MS
    ) {
      return raw;
    }
    return KEYBOARD_BGM_FADE_DEFAULT_MS;
  }

  function parseKeyboardBgmFadeMsInput(raw, label) {
    const str = String(raw == null ? '' : raw).trim();
    if (str === '') {
      return { ok: true, value: KEYBOARD_BGM_FADE_DEFAULT_MS };
    }
    if (!/^[0-9]+$/.test(str)) {
      return {
        ok: false,
        error: `${label}は ${KEYBOARD_BGM_FADE_MIN_MS}〜${KEYBOARD_BGM_FADE_MAX_MS} の整数で入力してください`,
      };
    }
    const n = Number(str);
    if (!Number.isInteger(n) || n < KEYBOARD_BGM_FADE_MIN_MS || n > KEYBOARD_BGM_FADE_MAX_MS) {
      return {
        ok: false,
        error: `${label}は ${KEYBOARD_BGM_FADE_MIN_MS}〜${KEYBOARD_BGM_FADE_MAX_MS} の整数で入力してください`,
      };
    }
    return { ok: true, value: n };
  }

  function syncCommonInputsFromConfig(cfg) {
    const port = (cfg && cfg.obs_ws_port) || 4455;
    const pwConfigured = Boolean(cfg && cfg.obs_password_configured);
    const pwNote = pwConfigured
      ? '設定済みです（変更する場合のみ新しいパスワードを入力してください）'
      : '未設定です（OBS 側でパスワード認証が有効な場合は入力してください）';
    const audioDesktop = (cfg && cfg.obs_audio_sources && typeof cfg.obs_audio_sources.desktop === 'string')
      ? cfg.obs_audio_sources.desktop : '';
    const mediaKeyboardBgm = (cfg && cfg.obs_media_sources && typeof cfg.obs_media_sources.keyboardBgm === 'string')
      ? cfg.obs_media_sources.keyboardBgm : '';
    const fadeOutMs = normalizeKeyboardBgmFadeMs(cfg && cfg.keyboard_bgm_fade_out_ms);
    const fadeInMs = normalizeKeyboardBgmFadeMs(cfg && cfg.keyboard_bgm_fade_in_ms);
    const streamerName = (cfg && cfg.streamer_name) || '';
    const channelName = (cfg && cfg.channel_name) || '';
    const youtubeHandle = (cfg && cfg.youtube_handle) || '';

    const elPort = document.getElementById('common-obs-port');
    const elPw = document.getElementById('common-obs-password');
    const elPwStatus = document.getElementById('common-obs-pw-status');
    const elAudioDesktop = document.getElementById('common-obs-audio-desktop');
    const elMediaKeyboardBgm = document.getElementById('common-obs-media-keyboard-bgm');
    const elFadeOut = document.getElementById('common-kb-bgm-fade-out-ms');
    const elFadeIn = document.getElementById('common-kb-bgm-fade-in-ms');
    const elStreamer = document.getElementById('common-streamer-name');
    const elChannel = document.getElementById('common-channel-name');
    const elYt = document.getElementById('common-youtube-handle');

    if (elPort) elPort.value = String(port);
    if (elPw) elPw.value = '';
    if (elPwStatus) elPwStatus.textContent = pwNote;
    if (elAudioDesktop) elAudioDesktop.value = audioDesktop;
    if (elMediaKeyboardBgm) elMediaKeyboardBgm.value = mediaKeyboardBgm;
    if (elFadeOut) elFadeOut.value = String(fadeOutMs);
    if (elFadeIn) elFadeIn.value = String(fadeInMs);
    if (elStreamer) elStreamer.value = streamerName;
    if (elChannel) elChannel.value = channelName;
    if (elYt) elYt.value = youtubeHandle;

    state.commonSnapshot = {
      obs_ws_port: port,
      obs_audio_desktop: audioDesktop.trim(),
      obs_media_keyboard_bgm: mediaKeyboardBgm.trim(),
      keyboard_bgm_fade_out_ms: fadeOutMs,
      keyboard_bgm_fade_in_ms: fadeInMs,
      streamer_name: String(streamerName).trim(),
      channel_name: String(channelName).trim(),
      youtube_handle: String(youtubeHandle).trim(),
    };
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
        if (wkey === 'comment_viewer') {
          getActiveStyleObj().preset = pkey;
        } else {
          Object.assign(getActiveStyleObj(), pdef.values);
        }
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
          getActiveStyleObj()[def.key] = picker.value;
          text.value = picker.value;
          renderStylePreview();
        });
        text.addEventListener('input', () => {
          const v = text.value.trim();
          getActiveStyleObj()[def.key] = v;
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
          getActiveStyleObj()[def.key] = num;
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
            getActiveStyleObj()[def.key] = def.step && def.step < 1 ? num : Math.round(num);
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
          getActiveStyleObj()[def.key] = sel.value;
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
          getActiveStyleObj()[def.key] = inp.value;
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

  function sanitizeHexPreview(hex, fallback) {
    if (typeof hex !== 'string') return fallback;
    const s = hex.trim();
    return /^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$/.test(s) ? s.toLowerCase() : fallback;
  }

  function hexToRgbaPreview(hex, opacity) {
    const numOpacity = typeof opacity === 'number' ? opacity : Number(opacity);
    const a = (opacity !== null && opacity !== undefined && opacity !== '' && Number.isFinite(numOpacity))
      ? Math.min(1, Math.max(0, numOpacity))
      : 0.8;
    const raw = typeof hex === 'string' ? hex.trim() : '';
    if (!/^#?(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$/.test(raw)) {
      return `rgba(15, 23, 42, ${a})`;
    }
    let clean = raw.startsWith('#') ? raw.slice(1) : raw;
    if (clean.length === 3) {
      clean = clean[0] + clean[0] + clean[1] + clean[1] + clean[2] + clean[2];
    }
    const r = parseInt(clean.slice(0, 2), 16);
    const g = parseInt(clean.slice(2, 4), 16);
    const b = parseInt(clean.slice(4, 6), 16);
    return `rgba(${r}, ${g}, ${b}, ${a})`;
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
      const bgRgba = hexToRgbaPreview(s.bg_color, s.bg_opacity);
      const textColor = sanitizeHexPreview(s.text_color, '#ffffff');
      const fontSize = Math.min(48, Math.max(12, Number.isFinite(Number(s.font_size)) ? Number(s.font_size) : 16));

      if (s.preset === 'comic') {
        const accentColor = sanitizeHexPreview(s.accent_color, '#ffffff');
        const wrap = document.createElement('div');
        wrap.className = 'cv-preview-comic';
        wrap.style.width = '100%';
        wrap.style.display = 'flex';
        wrap.style.flexDirection = 'column';
        wrap.style.alignItems = 'flex-start';

        const header = document.createElement('div');
        header.className = 'comment-header';
        header.style.display = 'flex';
        header.style.alignItems = 'center';
        header.style.gap = '6px';
        header.style.marginBottom = '5px';
        header.style.marginLeft = '2px';

        const avatar = document.createElement('div');
        avatar.className = 'user-avatar';
        avatar.style.width = '28px';
        avatar.style.height = '28px';
        avatar.style.borderRadius = '50%';
        avatar.style.border = '2px solid #ffffff';
        avatar.style.background = '#8b5cf6';
        avatar.style.color = '#ffffff';
        avatar.style.display = 'flex';
        avatar.style.alignItems = 'center';
        avatar.style.justifyContent = 'center';
        avatar.style.fontSize = '13px';
        avatar.style.fontWeight = '900';
        avatar.style.flexShrink = '0';
        avatar.style.boxShadow = '0 2px 6px rgba(0, 0, 0, 0.6)';
        avatar.textContent = 'リ';

        const pill = document.createElement('div');
        pill.className = 'author-pill';
        pill.style.display = 'inline-flex';
        pill.style.alignItems = 'center';
        pill.style.background = '#ffffff';
        pill.style.padding = '2px 10px 2px 7px';
        pill.style.borderRadius = '999px';
        pill.style.border = '1.5px solid #111111';
        pill.style.transform = 'skewX(-10deg)';
        pill.style.boxShadow = '0 2px 6px rgba(0, 0, 0, 0.5)';

        const user = document.createElement('span');
        user.className = 'user-name';
        user.style.display = 'inline-block';
        user.style.transform = 'skewX(10deg)';
        user.style.color = '#111111';
        user.style.fontSize = '12px';
        user.style.fontWeight = '800';
        user.textContent = '@リスナーA';
        pill.appendChild(user);

        header.appendChild(avatar);
        header.appendChild(pill);
        wrap.appendChild(header);

        const bubble = document.createElement('div');
        bubble.className = 'comment-bubble';
        bubble.style.position = 'relative';
        bubble.style.background = bgRgba;
        bubble.style.border = `2px solid ${accentColor}`;
        bubble.style.borderRadius = '3px';
        bubble.style.transform = 'skewX(-10deg)';
        bubble.style.padding = '6px 16px 7px 14px';
        bubble.style.marginLeft = '36px';
        bubble.style.boxShadow = '0 4px 14px rgba(0, 0, 0, 0.85)';
        bubble.style.width = 'fit-content';
        bubble.style.maxWidth = 'calc(100% - 40px)';

        const msg = document.createElement('div');
        msg.className = 'comment-body';
        msg.style.transform = 'skewX(10deg)';
        msg.style.fontSize = `${fontSize}px`;
        msg.style.fontWeight = '800';
        msg.style.lineHeight = '1.4';
        msg.style.color = textColor;
        msg.style.textShadow = '0 1px 3px rgba(0, 0, 0, 0.9)';
        msg.textContent = 'こんにちは！配信楽しみにしています！';
        bubble.appendChild(msg);

        const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
        svg.setAttribute('class', 'bubble-tail');
        svg.setAttribute('viewBox', '0 0 28 14');
        svg.setAttribute('aria-hidden', 'true');
        svg.style.display = 'block';
        svg.style.position = 'absolute';
        svg.style.top = '-13px';
        svg.style.left = '-14px';
        svg.style.width = '28px';
        svg.style.height = '14px';
        svg.style.overflow = 'visible';
        svg.style.pointerEvents = 'none';
        svg.style.filter = 'drop-shadow(0 -1px 2px rgba(0, 0, 0, 0.4))';

        const fillPath = document.createElementNS('http://www.w3.org/2000/svg', 'path');
        fillPath.setAttribute('class', 'bubble-tail-fill');
        fillPath.setAttribute('d', 'M 12,11 L 1,1 L 25,11 Z');
        fillPath.setAttribute('fill', bgRgba);
        fillPath.setAttribute('stroke', 'none');

        const strokePath = document.createElementNS('http://www.w3.org/2000/svg', 'path');
        strokePath.setAttribute('class', 'bubble-tail-stroke');
        strokePath.setAttribute('d', 'M 12,12 L 1,1 L 25,12');
        strokePath.setAttribute('fill', 'none');
        strokePath.setAttribute('stroke', accentColor);
        strokePath.setAttribute('stroke-width', '2');
        strokePath.setAttribute('stroke-linejoin', 'round');
        strokePath.setAttribute('stroke-linecap', 'round');

        svg.appendChild(fillPath);
        svg.appendChild(strokePath);
        bubble.appendChild(svg);

        wrap.appendChild(bubble);
        stage.appendChild(wrap);
      } else {
        const accentColor = sanitizeHexPreview(s.accent_color, '#a855f7');
        const card = document.createElement('div');
        card.className = 'cv-preview-default';
        card.style.width = '100%';
        card.style.padding = '10px 14px';
        card.style.borderRadius = '12px';
        card.style.background = bgRgba;
        card.style.border = `1px solid ${accentColor}`;
        card.style.color = textColor;
        const user = document.createElement('div');
        user.style.fontSize = '14px';
        user.style.fontWeight = '800';
        user.style.color = accentColor;
        user.textContent = 'リスナーA';
        const msg = document.createElement('div');
        msg.style.fontSize = `${fontSize}px`;
        msg.style.fontWeight = '700';
        msg.style.color = textColor;
        msg.textContent = 'こんにちは！配信楽しみにしています！';
        card.appendChild(user);
        card.appendChild(msg);
        stage.appendChild(card);
      }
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
      refreshDashboardConfig();
    } catch (err) {
      showToast(err.message, true);
    }
  }

  // --- Ticker Editor ---
  const TICKER_LIVE_POLL_INTERVAL_MS = 3000;

  function syncTickerDisplayFromConfig(cfg, { forceInputs = false, emptyInputFallback = '' } = {}) {
    if (!cfg || typeof cfg !== 'object') return;
    const hasText = typeof cfg.current_ticker === 'string';
    const rawText = hasText ? cfg.current_ticker : '';
    const hasSpeed = cfg.ticker_speed !== undefined && cfg.ticker_speed !== null && Number.isFinite(Number(cfg.ticker_speed)) && Number(cfg.ticker_speed) > 0;
    const spd = hasSpeed ? Number(cfg.ticker_speed) : 80;

    if (hasText) {
      const liveTextEl = document.getElementById('ticker-live-current-text');
      if (liveTextEl) {
        liveTextEl.textContent = rawText || '（未設定）';
      }
      const textEl = document.getElementById('ticker-text-input');
      if (textEl && (forceInputs || (!state.tickerDraftDirty && document.activeElement !== textEl))) {
        textEl.value = rawText || emptyInputFallback;
      }
    }

    if (hasSpeed) {
      const liveSpeedEl = document.getElementById('ticker-live-current-speed');
      if (liveSpeedEl) {
        liveSpeedEl.textContent = String(spd);
      }
      const speedEl = document.getElementById('ticker-speed-range');
      const speedLabelEl = document.getElementById('ticker-speed-label');
      if (speedEl && (forceInputs || (!state.tickerDraftDirty && document.activeElement !== speedEl))) {
        speedEl.value = String(spd);
        if (speedLabelEl) speedLabelEl.textContent = String(spd);
      }
    }
  }

  async function refreshTickerDisplay() {
    const myEpoch = ++state.tickerSyncEpoch;
    try {
      const doFetch = typeof window.authFetch === 'function' ? window.authFetch : fetch;
      const res = await doFetch('/api/config', { cache: 'no-store' });
      if (!res || !res.ok) return false;
      const cfg = await res.json();
      if (myEpoch !== state.tickerSyncEpoch) return false;
      if (state.config && typeof state.config === 'object') {
        if (typeof cfg.current_ticker === 'string') {
          state.config.current_ticker = cfg.current_ticker;
        }
        if (cfg.ticker_speed !== undefined) {
          state.config.ticker_speed = cfg.ticker_speed;
        }
      }
      syncTickerDisplayFromConfig(cfg);
      return true;
    } catch (e) {
      return false;
    }
  }

  function stopTickerLivePolling() {
    if (state.tickerPollTimer !== null) {
      if (typeof clearInterval === 'function') {
        clearInterval(state.tickerPollTimer);
      }
      state.tickerPollTimer = null;
    }
  }

  function startTickerLivePolling({ immediate = true } = {}) {
    stopTickerLivePolling();
    if (state.activeTab !== 'ticker' || (typeof document !== 'undefined' && document.hidden)) {
      return;
    }
    if (immediate) {
      refreshTickerDisplay();
    }
    if (typeof setInterval !== 'function') {
      return;
    }
    state.tickerPollTimer = setInterval(() => {
      if (state.activeTab !== 'ticker' || (typeof document !== 'undefined' && document.hidden)) {
        stopTickerLivePolling();
        return;
      }
      refreshTickerDisplay();
    }, TICKER_LIVE_POLL_INTERVAL_MS);
  }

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

  function isPlainObject(val) {
    return Boolean(val) && typeof val === 'object' && !Array.isArray(val);
  }

  function initTickerSceneConfigFromConfig(cfg) {
    const rawNames = (cfg && isPlainObject(cfg.obs_scene_names)) ? cfg.obs_scene_names : {};
    const getScene = (key) => {
      if (Object.prototype.hasOwnProperty.call(rawNames, key) && typeof rawNames[key] === 'string') {
        return rawNames[key].trim();
      }
      return DEFAULT_OBS_SCENE_NAMES[key] || '';
    };
    const presetCount = state.tickerPresets.length;
    const validIdx = (v) => (
      typeof v === 'number' && Number.isInteger(v) && v >= 0 && v < presetCount ? v : null
    );
    const rawMap = (cfg && isPlainObject(cfg.ticker_scene_map)) ? cfg.ticker_scene_map : null;

    if (rawMap) {
      const rawLive = (Array.isArray(rawMap.live) && rawMap.live.length >= MIN_TICKER_LIVE_SLOTS)
        ? rawMap.live.slice(0, MAX_TICKER_LIVE_SLOTS)
        : [1, 1];
      state.tickerSceneConfig = {
        starting: { scene: getScene('starting'), presetIdx: validIdx(rawMap.starting) },
        live: rawLive.map((idx, i) => ({
          scene: getScene(TICKER_LIVE_SCENE_KEYS[i]),
          presetIdx: validIdx(idx),
        })),
        intermission: { scene: getScene('intermission'), presetIdx: validIdx(rawMap.intermission) },
        ending: { scene: getScene('ending'), presetIdx: validIdx(rawMap.ending) },
      };
      return;
    }

    // ticker_scene_map 未設定時の互換解決: Starting=0, Live 1/2=1, Intermission=null, Ending=3
    let liveCount = 2;
    for (let i = 2; i < TICKER_LIVE_SCENE_KEYS.length; i += 1) {
      if (getScene(TICKER_LIVE_SCENE_KEYS[i]) !== '') {
        liveCount = i + 1;
      }
    }
    const live = [];
    for (let i = 0; i < liveCount; i += 1) {
      live.push({
        scene: getScene(TICKER_LIVE_SCENE_KEYS[i]),
        presetIdx: i < 2 ? validIdx(1) : null,
      });
    }
    state.tickerSceneConfig = {
      starting: { scene: getScene('starting'), presetIdx: validIdx(0) },
      live,
      intermission: { scene: getScene('intermission'), presetIdx: null },
      ending: { scene: getScene('ending'), presetIdx: validIdx(3) },
    };
  }

  function getTickerPresetSlotBadges(presetIdx) {
    const badges = [];
    const cfg = state.tickerSceneConfig;
    if (!cfg) return badges;
    if (cfg.starting && cfg.starting.presetIdx === presetIdx) {
      badges.push('開始');
    }
    if (Array.isArray(cfg.live)) {
      cfg.live.forEach((slot, i) => {
        if (slot && slot.presetIdx === presetIdx) {
          badges.push(`Live ${i + 1}`);
        }
      });
    }
    if (cfg.intermission && cfg.intermission.presetIdx === presetIdx) {
      badges.push('中断');
    }
    if (cfg.ending && cfg.ending.presetIdx === presetIdx) {
      badges.push('終了');
    }
    return badges;
  }

  function formatTickerPresetOptionLabel(idx, preset) {
    const label = (preset && typeof preset.label === 'string' ? preset.label.trim() : '') || '(無題)';
    return `#${idx + 1}: ${label}`;
  }

  function refreshTickerScenePresetOptionLabels() {
    for (const sel of state.tickerPresetSelectEls) {
      const opts = sel.children || [];
      for (const opt of opts) {
        if (opt.value === '') continue;
        const idx = Number(opt.value);
        if (Number.isInteger(idx) && idx >= 0 && idx < state.tickerPresets.length) {
          opt.textContent = formatTickerPresetOptionLabel(idx, state.tickerPresets[idx]);
        }
      }
    }
  }

  function getOrderedTickerSceneSlotEntries() {
    const cfg = state.tickerSceneConfig;
    const entries = [
      { key: 'starting', label: 'Starting', slot: cfg.starting },
    ];
    cfg.live.forEach((slot, i) => {
      entries.push({
        key: TICKER_LIVE_SCENE_KEYS[i],
        label: `Live ${i + 1}`,
        slot,
      });
    });
    entries.push({ key: 'intermission', label: 'Intermission', slot: cfg.intermission });
    entries.push({ key: 'ending', label: 'Ending', slot: cfg.ending });
    return entries;
  }

  function findDuplicateTickerScenes() {
    const byScene = new Map();
    for (const entry of getOrderedTickerSceneSlotEntries()) {
      const scene = (entry.slot && typeof entry.slot.scene === 'string' ? entry.slot.scene : '').trim();
      if (!scene) continue;
      if (!byScene.has(scene)) {
        byScene.set(scene, []);
      }
      byScene.get(scene).push(entry.label);
    }
    const dups = [];
    for (const [scene, labels] of byScene.entries()) {
      if (labels.length > 1) {
        dups.push({ scene, labels });
      }
    }
    return dups;
  }

  function updateTickerSaveButtonsDisabled() {
    const dups = findDuplicateTickerScenes();
    const shouldDisable = Boolean(state.tickerSaving || dups.length > 0);
    const btnPresets = document.getElementById('btn-ticker-save-presets');
    const btnSceneMap = document.getElementById('btn-ticker-save-scene-map');
    if (btnPresets) {
      btnPresets.disabled = shouldDisable;
    }
    if (btnSceneMap) {
      btnSceneMap.disabled = shouldDisable;
    }
  }

  function updateTickerSceneDuplicateState() {
    const dups = findDuplicateTickerScenes();
    const dupSet = new Set(dups.map((d) => d.scene));
    const warnEl = document.getElementById('ticker-scene-dup-warning');
    if (warnEl) {
      if (dups.length > 0) {
        const desc = dups.map((d) => `「${d.scene}」（${d.labels.join(' / ')}）`).join('、');
        warnEl.textContent = `同じ OBS シーン名が複数スロットに設定されています: ${desc}。重複を解消してから保存してください。`;
        warnEl.hidden = false;
      } else {
        warnEl.textContent = '';
        warnEl.hidden = true;
      }
    }
    for (const ctrl of state.tickerSceneSlotControls) {
      const val = (ctrl.slot && typeof ctrl.slot.scene === 'string' ? ctrl.slot.scene : '').trim();
      const isDup = Boolean(val && dupSet.has(val));
      if (ctrl.inputEl && ctrl.inputEl.classList) {
        ctrl.inputEl.classList.toggle('is-invalid', isDup);
      }
      if (ctrl.selectEl && ctrl.selectEl.classList) {
        ctrl.selectEl.classList.toggle('is-invalid', isDup);
      }
    }
    updateTickerSaveButtonsDisabled();
  }

  function buildTickerSceneSavePayload() {
    const cfg = state.tickerSceneConfig;
    // 公開 8 キーのみ送信し、未使用の Live スロット (live3..live5、1件時の liveChat) は
    // 明示的に "" で上書きして旧シーン残留を防ぐ。他キー (verticalMain 等) はサーバー側マージで保全。
    const obsSceneNames = {
      starting: (cfg.starting.scene || '').trim(),
      liveMain: '',
      liveChat: '',
      live3: '',
      live4: '',
      live5: '',
      intermission: (cfg.intermission.scene || '').trim(),
      ending: (cfg.ending.scene || '').trim(),
    };
    cfg.live.forEach((slot, i) => {
      if (i < TICKER_LIVE_SCENE_KEYS.length) {
        obsSceneNames[TICKER_LIVE_SCENE_KEYS[i]] = (slot.scene || '').trim();
      }
    });
    const tickerSceneMap = {
      starting: cfg.starting.presetIdx,
      live: cfg.live.map((slot) => slot.presetIdx),
      intermission: cfg.intermission.presetIdx,
      ending: cfg.ending.presetIdx,
    };
    return { obs_scene_names: obsSceneNames, ticker_scene_map: tickerSceneMap };
  }

  function adjustTickerSceneMapOnPresetDelete(deletedIdx) {
    const cleared = [];
    const remap = (val, label) => {
      if (val === deletedIdx) {
        cleared.push(label);
        return null;
      }
      if (typeof val === 'number' && val > deletedIdx) {
        return val - 1;
      }
      return val;
    };
    const cfg = state.tickerSceneConfig;
    cfg.starting.presetIdx = remap(cfg.starting.presetIdx, 'Starting');
    cfg.live.forEach((slot, i) => {
      slot.presetIdx = remap(slot.presetIdx, `Live ${i + 1}`);
    });
    cfg.intermission.presetIdx = remap(cfg.intermission.presetIdx, 'Intermission');
    cfg.ending.presetIdx = remap(cfg.ending.presetIdx, 'Ending');
    if (cleared.length > 0) {
      showToast(`${cleared.join('・')} のシーン連動を解除しました（保存で確定）`);
    }
  }

  function renderTickerObsScenesStatus(kind, badgeText, detailText) {
    const badgeEl = document.getElementById('ticker-obs-scenes-badge');
    const detailEl = document.getElementById('ticker-obs-scenes-detail');
    if (badgeEl) {
      badgeEl.textContent = badgeText;
      badgeEl.className = `pill pill-${kind}`;
    }
    if (detailEl) {
      detailEl.textContent = detailText;
    }
  }

  function applyFetchedObsScenes(scenes) {
    const list = Array.isArray(scenes) ? scenes.filter((s) => typeof s === 'string') : [];
    state.tickerObsScenes = list;
    state.tickerObsScenesFetched = true;
    if (list.length > 0) {
      const defaults = ['Starting', 'Live Main', 'Live Chat', 'Ending'];
      const hasDefaultMatch = defaults.some((name) => list.includes(name));
      const guide = hasDefaultMatch
        ? '各スロットで横配信側の OBS シーンと表示する定型文を選んで保存してください。'
        : '既定のシーン名（Starting / Live Main 等）が見つかりませんでした。下のプルダウンからお使いの OBS シーンを選んでください。';
      renderTickerObsScenesStatus('ok', `OBS シーン取得済み（${list.length} 件）`, guide);
    } else {
      renderTickerObsScenesStatus(
        'warn',
        'OBS シーン 0 件',
        'OBS にシーンが見つかりません（既存設定は保持しています）。手入力での編集・保存は引き続き可能です。'
      );
    }
    renderTickerSceneConfig();
  }

  async function fetchTickerObsScenes() {
    const myEpoch = ++state.tickerObsSceneFetchEpoch;
    state.tickerObsSceneFetchingCount += 1;
    const btn = document.getElementById('btn-ticker-fetch-scenes');
    if (btn) btn.disabled = true;
    renderTickerObsScenesStatus('muted', 'OBS シーン取得中...', 'OBS WebSocket からシーン一覧を取得しています。');
    try {
      const portEl = document.getElementById('common-obs-port');
      const port = parseObsPortInput(
        (portEl && portEl.value) || (state.config && state.config.obs_ws_port) || 4455
      );
      const res = await apiTestObs(port, '');
      if (myEpoch !== state.tickerObsSceneFetchEpoch) return;
      if (res && res.ok) {
        applyFetchedObsScenes(res.scenes);
      } else {
        const msg = (res && res.message)
          ? res.message
          : 'OBS に接続できませんでした。手入力でシーン名を編集・保存するか、OBS を起動してから再取得してください。';
        renderTickerObsScenesStatus('err', 'OBS 未接続', msg);
      }
    } catch (err) {
      if (myEpoch !== state.tickerObsSceneFetchEpoch) return;
      renderTickerObsScenesStatus(
        'err',
        'シーン取得失敗',
        err.message || 'シーン一覧の取得に失敗しました。手入力でシーン名を編集・保存できます。'
      );
      showToast(err.message, true);
    } finally {
      state.tickerObsSceneFetchingCount = Math.max(0, state.tickerObsSceneFetchingCount - 1);
      const currentBtn = document.getElementById('btn-ticker-fetch-scenes');
      if (currentBtn) {
        currentBtn.disabled = state.tickerObsSceneFetchingCount > 0;
      }
    }
  }

  function createTickerSceneSlotRow(spec) {
    const {
      slotKey,
      title,
      subNote,
      placeholder,
      slotObj,
      liveIndex,
      liveTotal,
    } = spec;

    const row = document.createElement('div');
    row.className = 'scene-slot-row';
    row.dataset.sceneSlotKey = slotKey;

    const meta = document.createElement('div');
    meta.className = 'scene-slot-meta';
    const titleEl = document.createElement('div');
    titleEl.className = 'scene-slot-title';
    titleEl.textContent = title;
    meta.appendChild(titleEl);
    if (subNote) {
      const subEl = document.createElement('div');
      subEl.className = 'scene-slot-sub';
      subEl.textContent = subNote;
      meta.appendChild(subEl);
    }

    const badgeMissing = document.createElement('span');
    badgeMissing.className = 'badge badge-warn';
    badgeMissing.textContent = '現在の OBS に未検出';
    const currentTrimmed = (slotObj.scene || '').trim();
    const isMissingNow = Boolean(
      state.tickerObsScenesFetched &&
      currentTrimmed !== '' &&
      !state.tickerObsScenes.includes(currentTrimmed)
    );
    badgeMissing.hidden = !isMissingNow;
    meta.appendChild(badgeMissing);

    // OBS シーン選択 / 手入力カラム
    const sceneCol = document.createElement('div');
    sceneCol.className = 'scene-input-col';

    let selScene = null;
    const syncSceneSelectOptions = (valTrimmed) => {
      if (!selScene) return;
      selScene.innerHTML = '';

      const optNone = document.createElement('option');
      optNone.value = '';
      optNone.textContent = '（連動しない）';
      selScene.appendChild(optNone);

      if (valTrimmed !== '' && !state.tickerObsScenes.includes(valTrimmed)) {
        const optMissing = document.createElement('option');
        optMissing.value = valTrimmed;
        optMissing.textContent = `${valTrimmed}（現在の OBS に未検出）`;
        selScene.appendChild(optMissing);
      }

      for (const name of state.tickerObsScenes) {
        const opt = document.createElement('option');
        opt.value = name;
        opt.textContent = name;
        selScene.appendChild(opt);
      }
      selScene.value = valTrimmed;
    };

    const inpScene = document.createElement('input');
    inpScene.type = 'text';
    inpScene.className = 'scene-name-input';
    inpScene.maxLength = 200;
    inpScene.placeholder = placeholder || 'OBS シーン名（空で連動しない）';
    inpScene.value = slotObj.scene || '';

    if (state.tickerObsScenesFetched && state.tickerObsScenes.length > 0) {
      selScene = document.createElement('select');
      selScene.className = 'scene-name-select';
      syncSceneSelectOptions(currentTrimmed);
      selScene.addEventListener('change', () => {
        slotObj.scene = selScene.value;
        inpScene.value = selScene.value;
        const trimmed = selScene.value.trim();
        badgeMissing.hidden = !(
          state.tickerObsScenesFetched &&
          trimmed !== '' &&
          !state.tickerObsScenes.includes(trimmed)
        );
        updateTickerSceneDuplicateState();
      });
      sceneCol.appendChild(selScene);
    }

    inpScene.addEventListener('input', () => {
      slotObj.scene = inpScene.value;
      const trimmed = inpScene.value.trim();
      if (selScene) {
        syncSceneSelectOptions(trimmed);
      }
      badgeMissing.hidden = !(
        state.tickerObsScenesFetched &&
        trimmed !== '' &&
        !state.tickerObsScenes.includes(trimmed)
      );
      updateTickerSceneDuplicateState();
    });
    sceneCol.appendChild(inpScene);

    // 割り当てプリセット選択カラム
    const presetCol = document.createElement('div');
    presetCol.className = 'scene-input-col';
    const selPreset = document.createElement('select');
    selPreset.className = 'scene-preset-select';

    const optNoChange = document.createElement('option');
    optNoChange.value = '';
    optNoChange.textContent = '（変更しない）';
    selPreset.appendChild(optNoChange);

    state.tickerPresets.forEach((preset, pIdx) => {
      const opt = document.createElement('option');
      opt.value = String(pIdx);
      opt.textContent = formatTickerPresetOptionLabel(pIdx, preset);
      selPreset.appendChild(opt);
    });
    selPreset.value = (
      typeof slotObj.presetIdx === 'number' &&
      slotObj.presetIdx >= 0 &&
      slotObj.presetIdx < state.tickerPresets.length
    ) ? String(slotObj.presetIdx) : '';

    selPreset.addEventListener('change', () => {
      if (selPreset.value === '') {
        slotObj.presetIdx = null;
      } else {
        const parsed = Number(selPreset.value);
        slotObj.presetIdx = (Number.isInteger(parsed) && parsed >= 0 && parsed < state.tickerPresets.length)
          ? parsed
          : null;
      }
      renderTickerPresets();
    });
    presetCol.appendChild(selPreset);
    state.tickerPresetSelectEls.push(selPreset);

    // 操作カラム（Live 行のみ ↑ / ↓ / 削除）
    const actionsCol = document.createElement('div');
    actionsCol.className = 'scene-slot-actions';
    if (typeof liveIndex === 'number') {
      const btnUp = document.createElement('button');
      btnUp.type = 'button';
      btnUp.className = 'btn btn-sm btn-ghost scene-live-up';
      btnUp.textContent = '↑';
      btnUp.title = '上へ移動';
      btnUp.disabled = liveIndex <= 0;
      btnUp.addEventListener('click', () => {
        if (liveIndex <= 0) return;
        const arr = state.tickerSceneConfig.live;
        const tmp = arr[liveIndex - 1];
        arr[liveIndex - 1] = arr[liveIndex];
        arr[liveIndex] = tmp;
        renderTickerSceneConfig();
        renderTickerPresets();
      });

      const btnDown = document.createElement('button');
      btnDown.type = 'button';
      btnDown.className = 'btn btn-sm btn-ghost scene-live-down';
      btnDown.textContent = '↓';
      btnDown.title = '下へ移動';
      btnDown.disabled = liveIndex >= liveTotal - 1;
      btnDown.addEventListener('click', () => {
        const arr = state.tickerSceneConfig.live;
        if (liveIndex >= arr.length - 1) return;
        const tmp = arr[liveIndex + 1];
        arr[liveIndex + 1] = arr[liveIndex];
        arr[liveIndex] = tmp;
        renderTickerSceneConfig();
        renderTickerPresets();
      });

      const btnDel = document.createElement('button');
      btnDel.type = 'button';
      btnDel.className = 'btn btn-sm btn-danger scene-live-del';
      btnDel.textContent = '削除';
      btnDel.disabled = liveTotal <= MIN_TICKER_LIVE_SLOTS;
      btnDel.addEventListener('click', () => {
        if (state.tickerSceneConfig.live.length <= MIN_TICKER_LIVE_SLOTS) return;
        state.tickerSceneConfig.live.splice(liveIndex, 1);
        renderTickerSceneConfig();
        renderTickerPresets();
      });

      actionsCol.appendChild(btnUp);
      actionsCol.appendChild(btnDown);
      actionsCol.appendChild(btnDel);
    }

    state.tickerSceneSlotControls.push({
      slot: slotObj,
      inputEl: inpScene,
      selectEl: selScene,
    });

    row.appendChild(meta);
    row.appendChild(sceneCol);
    row.appendChild(presetCol);
    row.appendChild(actionsCol);
    return row;
  }

  function renderTickerSceneConfig() {
    const startingWrap = document.getElementById('ticker-scene-slot-starting');
    const liveWrap = document.getElementById('ticker-scene-slots-live');
    const intermissionWrap = document.getElementById('ticker-scene-slot-intermission');
    const endingWrap = document.getElementById('ticker-scene-slot-ending');
    if (!startingWrap || !liveWrap || !intermissionWrap || !endingWrap) return;

    state.tickerPresetSelectEls = [];
    state.tickerSceneSlotControls = [];

    startingWrap.innerHTML = '';
    startingWrap.appendChild(createTickerSceneSlotRow({
      slotKey: 'starting',
      title: 'Starting（配信開始）',
      subNote: 'キー: starting',
      placeholder: '例: Starting（空で連動しない）',
      slotObj: state.tickerSceneConfig.starting,
    }));

    liveWrap.innerHTML = '';
    const liveArr = state.tickerSceneConfig.live;
    liveArr.forEach((slotObj, i) => {
      const keyName = TICKER_LIVE_SCENE_KEYS[i];
      const roleHint = i === 0
        ? '例: 通常（liveMain）'
        : i === 1
          ? '例: 雑談（liveChat）'
          : `キー: ${keyName}`;
      const ph = i === 0
        ? '例: Live Main（空で連動しない）'
        : i === 1
          ? '例: Live Chat（空で連動しない）'
          : `例: Live ${i + 1}（空で連動しない）`;
      liveWrap.appendChild(createTickerSceneSlotRow({
        slotKey: keyName,
        title: `Live ${i + 1}`,
        subNote: roleHint,
        placeholder: ph,
        slotObj,
        liveIndex: i,
        liveTotal: liveArr.length,
      }));
    });

    const btnAddLive = document.getElementById('btn-ticker-add-live');
    if (btnAddLive) {
      btnAddLive.disabled = liveArr.length >= MAX_TICKER_LIVE_SLOTS;
    }

    intermissionWrap.innerHTML = '';
    intermissionWrap.appendChild(createTickerSceneSlotRow({
      slotKey: 'intermission',
      title: 'Intermission（中断）',
      subNote: 'CommentViewer ストリーマーモードの中断用シーン（obs_scene_names.intermission）と共通設定です',
      placeholder: '例: Intermission（空で連動しない）',
      slotObj: state.tickerSceneConfig.intermission,
    }));

    endingWrap.innerHTML = '';
    endingWrap.appendChild(createTickerSceneSlotRow({
      slotKey: 'ending',
      title: 'Ending（配信終了）',
      subNote: 'キー: ending',
      placeholder: '例: Ending（空で連動しない）',
      slotObj: state.tickerSceneConfig.ending,
    }));

    updateTickerSceneDuplicateState();
  }

  function renderTickerPresets() {
    const list = document.getElementById('ticker-presets-list');
    if (!list) return;
    list.innerHTML = '';

    state.tickerPresets.forEach((preset, idx) => {
      const row = document.createElement('div');
      row.className = 'preset-row-card';

      const labelCol = document.createElement('div');
      labelCol.className = 'preset-label-col';

      const inpLabel = document.createElement('input');
      inpLabel.type = 'text';
      inpLabel.maxLength = 40;
      inpLabel.placeholder = 'ラベル';
      inpLabel.value = preset.label || '';
      inpLabel.addEventListener('input', () => {
        state.tickerPresets[idx].label = inpLabel.value;
        refreshTickerScenePresetOptionLabels();
      });
      labelCol.appendChild(inpLabel);

      const badges = getTickerPresetSlotBadges(idx);
      if (badges.length > 0) {
        const badgeWrap = document.createElement('div');
        badgeWrap.className = 'preset-scene-badges';
        for (const labelText of badges) {
          const b = document.createElement('span');
          b.className = 'badge badge-obs';
          b.textContent = labelText;
          badgeWrap.appendChild(b);
        }
        labelCol.appendChild(badgeWrap);
      }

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
        const revAtSave = state.tickerDraftRev;
        if (textEl) textEl.value = txt;
        const speed = Number(speedEl ? speedEl.value : 80);
        try {
          await apiSaveConfig({ current_ticker: txt, ticker_speed: speed });
          if (state.config && typeof state.config === 'object') {
            state.config.current_ticker = txt;
            state.config.ticker_speed = speed;
          }
          state.tickerSyncEpoch += 1;
          const draftUnchanged = state.tickerDraftRev === revAtSave;
          if (draftUnchanged) {
            state.tickerDraftDirty = false;
          }
          syncTickerDisplayFromConfig(
            { current_ticker: txt, ticker_speed: speed },
            { forceInputs: draftUnchanged }
          );
          broadcastTicker(txt, speed);
          showToast(`「${state.tickerPresets[idx].label || '定型文'}」をお知らせバーへ反映しました`);
          refreshDashboardConfig();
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
        if (state.tickerPresets.length <= 1) return;
        state.tickerPresets.splice(idx, 1);
        adjustTickerSceneMapOnPresetDelete(idx);
        renderTickerPresets();
        renderTickerSceneConfig();
      });

      btns.appendChild(btnUse);
      btns.appendChild(btnDel);

      row.appendChild(labelCol);
      row.appendChild(inpMsg);
      row.appendChild(btns);
      list.appendChild(row);
    });
  }

  // --- Initial Load ---
  async function loadInitialConfig(options = {}) {
    const forceObsStatus = Boolean(options && options.forceObsStatus);
    const applyHash = !options || options.applyHash !== false;
    const preserveUnsavedDrafts = Boolean(options && options.preserveUnsavedDrafts);
    const skipDataMigrationAutoLoad = Boolean(options && options.skipDataMigrationAutoLoad);
    const skipUpdaterAutoCheck = Boolean(options && options.skipUpdaterAutoCheck);
    const myEpoch = ++state.initialConfigEpoch;
    state.dashboardRefreshEpoch += 1;
    const statusBadge = document.getElementById('server-status-badge');
    try {
      const doFetch = typeof window.authFetch === 'function' ? window.authFetch : fetch;
      const res = await doFetch('/api/config', { cache: 'no-store' });
      if (myEpoch !== state.initialConfigEpoch) return false;
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const cfg = await res.json();
      if (myEpoch !== state.initialConfigEpoch) return false;
      state.config = cfg;
      state.serverUnavailable = false;
      state.configuredWidgets = Object.assign({}, (cfg && cfg.configured_widgets) || {});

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
      renderAppVersionAndUpdateMode(cfg, isLocal);

      applyConfigStatusBanner(cfg);
      const btnCommonObsNamesSave = document.getElementById('btn-common-obs-names-save');
      if (btnCommonObsNamesSave) {
        btnCommonObsNamesSave.disabled = Boolean(state.configBlockedReason || state.serverUnavailable);
      }
      state.widgetStyles = JSON.parse(JSON.stringify(cfg.widget_styles || {}));
      const viewerTheme = cfg.viewer_settings && cfg.viewer_settings.theme;
      if (viewerTheme === 'comic' || viewerTheme === 'default') {
        if (!state.widgetStyles.comment_viewer || typeof state.widgetStyles.comment_viewer !== 'object') {
          state.widgetStyles.comment_viewer = { ...STYLE_PRESETS.comment_viewer.default.values, custom_css: '', preset: viewerTheme };
        } else if (!state.widgetStyles.comment_viewer.preset) {
          state.widgetStyles.comment_viewer.preset = viewerTheme;
        }
      }

      if (Array.isArray(cfg.ticker_presets) && cfg.ticker_presets.length > 0) {
        state.tickerPresets = cfg.ticker_presets.map((p) => ({
          label: String(p.label || ''),
          msg: String(p.msg || ''),
        }));
      } else {
        state.tickerPresets = DEFAULT_TICKER_PRESETS.map((p) => ({ ...p }));
      }
      initTickerSceneConfigFromConfig(cfg);

      // Common fields (NEVER populate obs_password in plain text!)
      syncCommonInputsFromConfig(cfg);

      // Ticker editor
      state.tickerSyncEpoch += 1;
      syncTickerDisplayFromConfig(
        {
          current_ticker: typeof cfg.current_ticker === 'string' ? cfg.current_ticker : '',
          ticker_speed: Number(cfg.ticker_speed) || 80,
        },
        {
          forceInputs: !state.tickerDraftDirty,
          emptyInputFallback: DEFAULT_TICKER_PRESETS[1].msg,
        }
      );

      const configuredCount = getConfiguredCount();
      state.guideOpen = (
        !cfg.wizard_completed
        && configuredCount === 0
        && !state.guideDismissedInSession
        && (window.location.hash || '') !== '#integrations'
      );

      renderDashboard();
      syncOnboardingGuideVisibility();
      renderIntegrationsFromConfig(cfg, { preserveInputs: preserveUnsavedDrafts });
      refreshYouTubeLiveStatus({ preserveInputs: preserveUnsavedDrafts });
      selectStyleWidget(state.activeStyleWidget);
      renderTickerPresets();
      renderTickerSceneConfig();
      if (applyHash) {
        applyHashTab();
      }

      if (cfg && cfg.config_status && cfg.config_status.status === 'corrupt') {
        state.obsStatusEpoch += 1;
        renderObsGlobalStatus('err', '設定破損のため確認停止', '設定ファイルが破損しているため OBS 接続確認を停止しています。');
      } else {
        refreshObsStatus({ force: forceObsStatus });
      }
      if (!skipDataMigrationAutoLoad && isLocal && !state.dataMigration.initialized) {
        loadDataMigrationCandidates({ openPanel: false, preserveSelection: false });
      }
      if (!skipUpdaterAutoCheck && isLocal && !state.updater.initialized) {
        loadUpdaterStatus({ checkRemote: Boolean(cfg.self_update_supported), silent: true });
      } else {
        renderUpdaterUi();
      }
      return true;
    } catch (err) {
      if (myEpoch !== state.initialConfigEpoch) return false;
      state.serverUnavailable = true;
      state.configBlockedReason = 'サーバー設定の読み込みに失敗したため、既存設定保護のため保存を停止しています。';
      state.obsStatusEpoch += 1;
      if (statusBadge) {
        statusBadge.textContent = '未接続';
        statusBadge.className = 'pill pill-err';
      }
      renderObsGlobalStatus('err', 'サーバー未接続のため確認不可', '統合サーバーに接続できないため OBS 状態を確認できません。');
      showToast('サーバー設定の読み込みに失敗しました', true);
      return false;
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

    document.getElementById('btn-toggle-guide').addEventListener('click', () => {
      state.guideOpen = !state.guideOpen;
      syncOnboardingGuideVisibility();
    });

    document.getElementById('btn-guide-copy-clock').addEventListener('click', () => {
      copyText(fullObsUrl('/Clock/Date.html'));
    });

    document.getElementById('btn-guide-jump-clock').addEventListener('click', () => {
      const card = document.querySelector('[data-widget-id="clock"]');
      if (card) {
        if (typeof card.scrollIntoView === 'function') {
          card.scrollIntoView({ behavior: 'smooth', block: 'center' });
        }
        card.classList.add('is-highlighted');
        setTimeout(() => card.classList.remove('is-highlighted'), 2000);
      }
    });

    document.getElementById('btn-guide-copy-ticker').addEventListener('click', () => {
      copyText(fullObsUrl('/Ticker/info.html'));
    });

    document.getElementById('btn-guide-open-ticker').addEventListener('click', () => {
      switchTab('ticker');
    });

    document.getElementById('btn-guide-dismiss').addEventListener('click', async () => {
      if (state.configBlockedReason) {
        state.guideDismissedInSession = true;
        state.guideOpen = false;
        syncOnboardingGuideVisibility();
        showToast(state.configBlockedReason, true);
        return;
      }
      try {
        await apiSaveConfig({ wizard_completed: true });
        if (state.config) state.config.wizard_completed = true;
        state.guideDismissedInSession = true;
        state.guideOpen = false;
        syncOnboardingGuideVisibility();
        showToast('はじめてガイドを非表示にしました');
      } catch (err) {
        state.guideDismissedInSession = true;
        state.guideOpen = false;
        syncOnboardingGuideVisibility();
        showToast(err.message, true);
      }
    });

    document.getElementById('btn-obs-status-refresh').addEventListener('click', async () => {
      const isCorrupt = Boolean(
        state.config && state.config.config_status && state.config.config_status.status === 'corrupt'
      );
      if (state.serverUnavailable || isCorrupt) {
        const btn = document.getElementById('btn-obs-status-refresh');
        state.obsStatusRefreshCount += 1;
        if (btn) btn.disabled = true;
        try {
          await loadInitialConfig({
            forceObsStatus: true,
            applyHash: false,
            preserveUnsavedDrafts: true,
          });
        } finally {
          state.obsStatusRefreshCount = Math.max(0, state.obsStatusRefreshCount - 1);
          if (btn) btn.disabled = state.obsStatusRefreshCount > 0;
        }
        return;
      }
      refreshObsStatus({ force: true });
    });

    document.getElementById('btn-obs-status-settings').addEventListener('click', () => {
      switchTab('common');
      const card = document.getElementById('common-obs-card');
      if (card && typeof card.scrollIntoView === 'function') {
        card.scrollIntoView({ behavior: 'smooth', block: 'start' });
      }
    });

    document.getElementById('btn-toggle-token').addEventListener('click', () => {
      const panel = document.getElementById('token-panel');
      if (panel) panel.hidden = !panel.hidden;
    });

    document.getElementById('btn-save-token').addEventListener('click', async () => {
      const btn = document.getElementById('btn-save-token');
      const inputEl = document.getElementById('api-token-input');
      const panelEl = document.getElementById('token-panel');
      const val = ((inputEl && inputEl.value) || '').trim();
      state.tokenApplyCount += 1;
      if (btn) btn.disabled = true;
      try {
        if (typeof window.setWidgetApiToken === 'function') {
          window.setWidgetApiToken(val);
        }
        if (inputEl) inputEl.value = '';
        if (panelEl) panelEl.hidden = true;
        const synced = await loadInitialConfig({
          forceObsStatus: true,
          applyHash: false,
          preserveUnsavedDrafts: true,
        });
        if (synced) {
          showToast('API トークンを適用しました');
          if (state.activeTab === 'stream-prep' || state.streamPrep.initialized || state.streamPrep.loadError) {
            loadStreamPrepState({ preserveInputs: state.streamPrep.initialized });
          }
        }
      } finally {
        state.tokenApplyCount = Math.max(0, state.tokenApplyCount - 1);
        if (btn) btn.disabled = state.tokenApplyCount > 0;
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
    const tickerTextInput = document.getElementById('ticker-text-input');
    tickerTextInput.addEventListener('input', () => {
      state.tickerDraftDirty = true;
      state.tickerDraftRev += 1;
    });

    const speedRange = document.getElementById('ticker-speed-range');
    speedRange.addEventListener('input', () => {
      state.tickerDraftDirty = true;
      state.tickerDraftRev += 1;
      document.getElementById('ticker-speed-label').textContent = speedRange.value;
    });

    document.getElementById('btn-ticker-apply').addEventListener('click', async () => {
      const text = tickerTextInput.value.trim();
      const speed = Number(speedRange.value) || 80;
      const revAtSave = state.tickerDraftRev;
      try {
        await apiSaveConfig({ current_ticker: text, ticker_speed: speed });
        if (state.config && typeof state.config === 'object') {
          state.config.current_ticker = text;
          state.config.ticker_speed = speed;
        }
        state.tickerSyncEpoch += 1;
        const draftUnchanged = state.tickerDraftRev === revAtSave;
        if (draftUnchanged) {
          state.tickerDraftDirty = false;
        }
        syncTickerDisplayFromConfig(
          { current_ticker: text, ticker_speed: speed },
          { forceInputs: draftUnchanged }
        );
        broadcastTicker(text, speed);
        showToast('お知らせバーを即時反映して保存しました');
        refreshDashboardConfig();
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
      renderTickerSceneConfig();
    });

    async function saveTickerPresetsAndSceneConfig(successMessage) {
      if (state.tickerSaving) return;
      const dups = findDuplicateTickerScenes();
      if (dups.length > 0) {
        updateTickerSceneDuplicateState();
        showToast('同じ OBS シーン名が複数スロットに設定されています。重複を解消してから保存してください。', true);
        return;
      }
      state.tickerSaving = true;
      updateTickerSaveButtonsDisabled();
      try {
        const { obs_scene_names, ticker_scene_map } = buildTickerSceneSavePayload();
        await apiSaveConfig({
          ticker_presets: state.tickerPresets,
          obs_scene_names,
          ticker_scene_map,
        });
        if (state.config) {
          state.config.ticker_presets = state.tickerPresets.map((p) => ({ ...p }));
          state.config.ticker_scene_map = {
            starting: ticker_scene_map.starting,
            live: ticker_scene_map.live.slice(),
            intermission: ticker_scene_map.intermission,
            ending: ticker_scene_map.ending,
          };
          state.config.obs_scene_names = Object.assign(
            {},
            isPlainObject(state.config.obs_scene_names) ? state.config.obs_scene_names : {},
            obs_scene_names
          );
        }
        try {
          localStorage.setItem('stream_ticker_presets_v2', JSON.stringify(state.tickerPresets));
        } catch (e) {}
        showToast(successMessage);
        refreshDashboardConfig();
      } catch (err) {
        showToast(err.message, true);
      } finally {
        state.tickerSaving = false;
        updateTickerSaveButtonsDisabled();
      }
    }

    document.getElementById('btn-ticker-save-presets').addEventListener('click', () => {
      saveTickerPresetsAndSceneConfig('定型文プリセットを保存しました');
    });

    const btnTickerAddLive = document.getElementById('btn-ticker-add-live');
    if (btnTickerAddLive) {
      btnTickerAddLive.addEventListener('click', () => {
        if (state.tickerSceneConfig.live.length >= MAX_TICKER_LIVE_SLOTS) {
          showToast(`Live シーンは最大 ${MAX_TICKER_LIVE_SLOTS} 件までです`, true);
          return;
        }
        state.tickerSceneConfig.live.push({ scene: '', presetIdx: null });
        renderTickerSceneConfig();
      });
    }

    const btnTickerFetchScenes = document.getElementById('btn-ticker-fetch-scenes');
    if (btnTickerFetchScenes) {
      btnTickerFetchScenes.addEventListener('click', () => {
        fetchTickerObsScenes();
      });
    }

    const btnTickerSaveSceneMap = document.getElementById('btn-ticker-save-scene-map');
    if (btnTickerSaveSceneMap) {
      btnTickerSaveSceneMap.addEventListener('click', () => {
        saveTickerPresetsAndSceneConfig('シーン連動設定を保存しました（OBS ブラウザソースの再読込なしで反映されます）');
      });
    }

    // Common Settings events
    document.getElementById('btn-common-obs-test').addEventListener('click', async () => {
      const port = parseObsPortInput(document.getElementById('common-obs-port').value);
      const pw = document.getElementById('common-obs-password').value;
      const resEl = document.getElementById('common-obs-result');
      const myEpoch = ++state.tickerObsSceneFetchEpoch;
      try {
        const res = await apiTestObs(port, pw);
        renderObsTestResult(resEl, res);
        if (myEpoch === state.tickerObsSceneFetchEpoch && res && res.ok && Array.isArray(res.scenes)) {
          applyFetchedObsScenes(res.scenes);
        }
        refreshObsStatus({ force: true });
      } catch (err) {
        showToast(err.message, true);
      }
    });

    const btnCommonObsSave = document.getElementById('btn-common-obs-save');
    if (btnCommonObsSave) {
      btnCommonObsSave.addEventListener('click', async () => {
        const port = parseObsPortInput(document.getElementById('common-obs-port').value);
        const pw = document.getElementById('common-obs-password').value;
        const payload = { obs_ws_port: port };
        if (pw !== '') {
          payload.obs_password = pw;
        }
        try {
          await apiSaveConfig(payload);
          document.getElementById('common-obs-password').value = '';
          if (state.config) {
            state.config.obs_ws_port = port;
            if (pw !== '') state.config.obs_password_configured = true;
          }
          state.commonSnapshot.obs_ws_port = port;
          if (pw !== '') {
            const note = '設定済みです（変更する場合のみ新しいパスワードを入力してください）';
            const elCommonPwStatus = document.getElementById('common-obs-pw-status');
            if (elCommonPwStatus) elCommonPwStatus.textContent = note;
          }
          showToast('OBS 接続設定を保存しました');
          refreshObsStatus({ force: true });
          refreshDashboardConfig();
        } catch (err) {
          showToast(err.message, true);
        }
      });
    }

    const btnCommonObsNamesSave = document.getElementById('btn-common-obs-names-save');
    if (btnCommonObsNamesSave) {
      btnCommonObsNamesSave.addEventListener('click', async () => {
        const elAudioDesktop = document.getElementById('common-obs-audio-desktop');
        const elMediaKeyboardBgm = document.getElementById('common-obs-media-keyboard-bgm');
        const elFadeOut = document.getElementById('common-kb-bgm-fade-out-ms');
        const elFadeIn = document.getElementById('common-kb-bgm-fade-in-ms');

        const desktop = String((elAudioDesktop && elAudioDesktop.value) || '').trim();
        const keyboardBgm = String((elMediaKeyboardBgm && elMediaKeyboardBgm.value) || '').trim();

        const fadeOutParsed = parseKeyboardBgmFadeMsInput(
          elFadeOut ? elFadeOut.value : '',
          'BGM フェードアウト時間'
        );
        if (!fadeOutParsed.ok) {
          showToast(fadeOutParsed.error, true);
          return;
        }
        const fadeInParsed = parseKeyboardBgmFadeMsInput(
          elFadeIn ? elFadeIn.value : '',
          'BGM フェードイン時間'
        );
        if (!fadeInParsed.ok) {
          showToast(fadeInParsed.error, true);
          return;
        }

        const snap = state.commonSnapshot || {};
        const snapFadeOut = normalizeKeyboardBgmFadeMs(snap.keyboard_bgm_fade_out_ms);
        const snapFadeIn = normalizeKeyboardBgmFadeMs(snap.keyboard_bgm_fade_in_ms);
        if (
          desktop === (snap.obs_audio_desktop || '')
          && keyboardBgm === (snap.obs_media_keyboard_bgm || '')
          && fadeOutParsed.value === snapFadeOut
          && fadeInParsed.value === snapFadeIn
        ) {
          showToast('変更された項目はありません');
          return;
        }

        // 公開側 KeyboardVisualizer のキーのみを単一リクエストで原子保存し、
        // 拡張側の bgm / obs_filter_names 等はサーバー側キー単位マージで保全する (Issue #202, #218 / ST-4)
        const payload = {
          obs_audio_sources: { desktop },
          obs_media_sources: { keyboardBgm },
          keyboard_bgm_fade_out_ms: fadeOutParsed.value,
          keyboard_bgm_fade_in_ms: fadeInParsed.value,
        };
        btnCommonObsNamesSave.disabled = true;
        try {
          await apiSaveConfig(payload);
          if (state.config) {
            state.config.obs_audio_sources = Object.assign(
              {},
              state.config.obs_audio_sources && typeof state.config.obs_audio_sources === 'object' ? state.config.obs_audio_sources : {},
              payload.obs_audio_sources
            );
            state.config.obs_media_sources = Object.assign(
              {},
              state.config.obs_media_sources && typeof state.config.obs_media_sources === 'object' ? state.config.obs_media_sources : {},
              payload.obs_media_sources
            );
            state.config.keyboard_bgm_fade_out_ms = fadeOutParsed.value;
            state.config.keyboard_bgm_fade_in_ms = fadeInParsed.value;
          }
          if (state.commonSnapshot) {
            state.commonSnapshot.obs_audio_desktop = desktop;
            state.commonSnapshot.obs_media_keyboard_bgm = keyboardBgm;
            state.commonSnapshot.keyboard_bgm_fade_out_ms = fadeOutParsed.value;
            state.commonSnapshot.keyboard_bgm_fade_in_ms = fadeInParsed.value;
          }
          if (elFadeOut) elFadeOut.value = String(fadeOutParsed.value);
          if (elFadeIn) elFadeIn.value = String(fadeInParsed.value);
          showToast('OBS ソース名・BGM 設定を保存しました（対象ウィジェットの再読込で反映されます）');
          refreshDashboardConfig();
        } catch (err) {
          showToast(err.message, true);
        } finally {
          btnCommonObsNamesSave.disabled = Boolean(state.configBlockedReason || state.serverUnavailable);
        }
      });
    }

    document.getElementById('btn-common-save').addEventListener('click', async () => {
      const port = parseObsPortInput(document.getElementById('common-obs-port').value);
      const pw = document.getElementById('common-obs-password').value;
      const current = {
        streamer_name: document.getElementById('common-streamer-name').value.trim(),
        channel_name: document.getElementById('common-channel-name').value.trim(),
        youtube_handle: document.getElementById('common-youtube-handle').value.trim(),
      };
      const snap = state.commonSnapshot || { obs_ws_port: 4455, streamer_name: '', channel_name: '', youtube_handle: '' };
      const payload = {};
      let obsChanged = false;
      if (port !== snap.obs_ws_port) {
        payload.obs_ws_port = port;
        obsChanged = true;
      }
      if (pw !== '') {
        payload.obs_password = pw;
        obsChanged = true;
      }
      for (const key of ['streamer_name', 'channel_name', 'youtube_handle']) {
        if (current[key] !== snap[key]) {
          payload[key] = current[key];
        }
      }
      if (Object.keys(payload).length === 0) {
        showToast('変更された項目はありません');
        return;
      }
      try {
        await apiSaveConfig(payload);
        if (pw !== '') {
          document.getElementById('common-obs-password').value = '';
          const note = '設定済みです（変更する場合のみ新しいパスワードを入力してください）';
          const elCommonPwStatus = document.getElementById('common-obs-pw-status');
          if (elCommonPwStatus) elCommonPwStatus.textContent = note;
        }
        if (state.config) {
          if ('obs_ws_port' in payload) state.config.obs_ws_port = port;
          if (pw !== '') state.config.obs_password_configured = true;
          if ('streamer_name' in payload) state.config.streamer_name = payload.streamer_name;
          if ('channel_name' in payload) state.config.channel_name = payload.channel_name;
          if ('youtube_handle' in payload) state.config.youtube_handle = payload.youtube_handle;
        }
        if ('obs_ws_port' in payload) state.commonSnapshot.obs_ws_port = port;
        for (const key of ['streamer_name', 'channel_name', 'youtube_handle']) {
          if (key in payload) state.commonSnapshot[key] = payload[key];
        }
        showToast('共通設定を保存しました');
        if (obsChanged) {
          refreshObsStatus({ force: true });
        }
        refreshDashboardConfig();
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
          state.commonSnapshot.channel_name = channel;
        }
        await refreshAllIntegrations({ preserveInputs: true, resetPlatforms: { twitch: true } });
        refreshDashboardConfig();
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
        refreshDashboardConfig();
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
        if (state.configBlockedReason) {
          showToast(state.configBlockedReason, true);
          return;
        }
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
          refreshDashboardConfig();
          showToast('YouTube クライアント JSON を検証して保存しました');
        } catch (err) {
          showToast(err.message, true);
        }
      });
    }

    document.getElementById('btn-ext-yt-save-manual').addEventListener('click', async () => {
      if (state.configBlockedReason) {
        showToast(state.configBlockedReason, true);
        return;
      }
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
        refreshDashboardConfig();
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
        refreshDashboardConfig();
        if (state.activeTab === 'stream-prep' || state.streamPrep.initialized) {
          loadStreamPrepState({ preserveInputs: state.streamPrep.initialized });
        }
      };
    } catch (e) {}

    try {
      const twBc = new BroadcastChannel('obs_widgets_twitch_auth_v1');
      twBc.onmessage = () => {
        refreshAllIntegrations({ preserveInputs: true });
        refreshDashboardConfig();
        if (state.activeTab === 'stream-prep' || state.streamPrep.initialized) {
          loadStreamPrepState({ preserveInputs: state.streamPrep.initialized });
        }
      };
    } catch (e) {}

    try {
      const tcBc = new BroadcastChannel('obs_widgets_twitcasting_auth_v1');
      tcBc.onmessage = () => {
        refreshAllIntegrations({ preserveInputs: true });
        refreshDashboardConfig();
        if (state.activeTab === 'stream-prep' || state.streamPrep.initialized) {
          loadStreamPrepState({ preserveInputs: state.streamPrep.initialized });
        }
      };
    } catch (e) {}

    try {
      const cfgSyncBc = new BroadcastChannel('obs_widgets_config_sync_v1');
      cfgSyncBc.onmessage = () => {
        refreshDashboardConfig();
      };
    } catch (e) {}

    try {
      const tickerBc = new BroadcastChannel('stream_ticker_broadcast_v1');
      tickerBc.onmessage = (ev) => {
        const d = ev && ev.data;
        if (!d || typeof d !== 'object') return;
        const patch = {};
        if ((d.type === 'UPDATE_TICKER' || d.type === 'UPDATE_TEXT') && typeof d.text === 'string') {
          patch.current_ticker = d.text;
        }
        if ((d.type === 'UPDATE_TICKER' || d.type === 'UPDATE_SPEED') && typeof d.speed === 'number' && Number.isFinite(d.speed) && d.speed > 0) {
          patch.ticker_speed = d.speed;
        }
        if (Object.prototype.hasOwnProperty.call(patch, 'current_ticker') || Object.prototype.hasOwnProperty.call(patch, 'ticker_speed')) {
          state.tickerSyncEpoch += 1;
          if (state.config && typeof state.config === 'object') {
            Object.assign(state.config, patch);
          }
          syncTickerDisplayFromConfig(patch);
        }
      };
    } catch (e) {}

    window.addEventListener('focus', () => {
      refreshDashboardConfig().then((refreshed) => {
        if (refreshed) refreshObsStatus({ force: false });
      });
      if (state.activeTab === 'integrations') {
        refreshAllIntegrations({ preserveInputs: true });
      }
    });

    document.addEventListener('visibilitychange', () => {
      if (!document.hidden) {
        refreshDashboardConfig().then((refreshed) => {
          if (refreshed) refreshObsStatus({ force: false });
        });
        if (state.activeTab === 'ticker') {
          startTickerLivePolling({ immediate: false });
        }
      } else {
        stopTickerLivePolling();
      }
    });

    window.addEventListener('beforeunload', () => {
      stopTickerLivePolling();
    });

    bindStreamPrepEvents();
    bindDataMigrationEvents();
    bindUpdaterEvents();
  }

  // --- App Version Badge & Legacy data/ Approval Migration UI (Issue #231 Phase 1) ---
  const FALLBACK_DM_CORE = {
    formatVersionBadge(v) {
      return typeof v === 'string' && /^[0-9]+\.[0-9]+\.[0-9]+$/.test(v.trim()) ? `v${v.trim()}` : '';
    },
    computeSelfUpdateModeBadge(cfg) {
      if (cfg && cfg.self_update_supported === false) {
        const isDev = cfg.install_mode === 'dev' || cfg.self_update_disabled_reason === 'dev_git_worktree';
        return {
          visible: true,
          text: isDev ? '開発環境: 自己更新無効' : 'ソース実行: 自己更新無効',
          title: isDev ? '開発環境のため自己更新は無効です' : '配布パッケージ以外のため自己更新は無効です',
          detail: isDev ? '開発環境のため自己更新は無効です（.git 作業ツリー保護）。' : '配布パッケージ以外の実行環境のため自己更新は無効です。',
          pillClass: 'pill-muted',
        };
      }
      return { visible: false, text: '', title: '', detail: '', pillClass: 'pill-muted' };
    },
    validateManualSourcePathInput(raw) {
      if (typeof raw !== 'string' || /[\x00-\x1f\x7f]/.test(raw)) {
        return { ok: false, path: '', error: 'フォルダパスが不正です。' };
      }
      const t = raw.trim();
      if (!t) return { ok: false, path: '', error: 'フォルダパスを入力してください。' };
      return { ok: true, path: t, error: '' };
    },
    formatUpdatedAtDisplay(iso) { return String(iso || '日時不明'); },
    formatCandidateSummaryItems() { return []; },
    mergeCandidatesWithManualPreview(a, m) { return m ? [m, ...(a || [])] : (a || []); },
    computeDataMigrationUiState(dm) {
      return {
        isLoading: (dm.loadingCount || 0) > 0,
        isPreviewing: (dm.previewingCount || 0) > 0,
        isImporting: (dm.importingCount || 0) > 0,
        localOnly: Boolean(dm.localOnly),
        targetHasExistingData: Boolean(dm.targetHasExistingData),
        allCandidates: dm.candidates || [],
        selectedCandidate: null,
        canRefresh: true,
        canPreview: true,
        canSelectCandidates: !dm.targetHasExistingData,
        canImport: false,
        importHint: '',
      };
    },
  };

  function getDmCore() {
    return window.DataMigrationCore || FALLBACK_DM_CORE;
  }

  function renderAppVersionAndUpdateMode(cfg, isLocal) {
    const core = getDmCore();
    const verLabel = core.formatVersionBadge(cfg && cfg.app_version);
    const verBadge = document.getElementById('app-version-badge');
    if (verBadge) {
      verBadge.textContent = verLabel;
      verBadge.hidden = !verLabel;
    }
    const commonVerText = document.getElementById('common-app-version-text');
    if (commonVerText) {
      commonVerText.textContent = verLabel || '-';
    }

    const modeBadgeInfo = core.computeSelfUpdateModeBadge(cfg);
    const modeBadgeEl = document.getElementById('self-update-mode-badge');
    if (modeBadgeEl) {
      modeBadgeEl.textContent = modeBadgeInfo.text;
      modeBadgeEl.title = modeBadgeInfo.title || '';
      modeBadgeEl.className = `pill ${modeBadgeInfo.pillClass || 'pill-muted'}`;
      modeBadgeEl.hidden = !modeBadgeInfo.visible;
    }
    const commonModeNote = document.getElementById('common-self-update-note');
    if (commonModeNote) {
      commonModeNote.textContent = modeBadgeInfo.detail || '';
    }

    const btnOpenTop = document.getElementById('btn-open-data-migration');
    if (btnOpenTop) {
      btnOpenTop.hidden = !isLocal;
    }
    const btnOpenCommon = document.getElementById('btn-common-open-migration');
    if (btnOpenCommon) {
      btnOpenCommon.hidden = !isLocal;
    }
  }

  async function dmApiFetch(url, options) {
    const doFetch = typeof window.authFetch === 'function' ? window.authFetch : fetch;
    const res = await doFetch(url, options);
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      const err = new Error(data.error || `リクエストに失敗しました (${res.status})`);
      err.status = res.status;
      err.code = data.code || '';
      throw err;
    }
    return data;
  }

  function syncDataMigrationControls() {
    const panel = document.getElementById('data-migration-panel');
    if (!panel) return;
    const dm = state.dataMigration;
    const ui = getDmCore().computeDataMigrationUiState(dm);

    const btnRefresh = document.getElementById('btn-dm-refresh');
    if (btnRefresh) btnRefresh.disabled = !ui.canRefresh;

    const btnPreview = document.getElementById('btn-dm-preview-manual');
    if (btnPreview) btnPreview.disabled = !ui.canPreview;

    const manualInput = document.getElementById('dm-manual-path-input');
    if (manualInput) manualInput.disabled = ui.localOnly || ui.isImporting;

    const btnImport = document.getElementById('btn-dm-import');
    if (btnImport) btnImport.disabled = !ui.canImport;

    const importHint = document.getElementById('dm-import-hint');
    if (importHint) importHint.textContent = ui.importHint;
  }

  function renderDataMigrationPanel() {
    const panel = document.getElementById('data-migration-panel');
    if (!panel) return;
    const dm = state.dataMigration;
    const core = getDmCore();
    const ui = core.computeDataMigrationUiState(dm);

    panel.hidden = !dm.panelOpen;

    const targetBox = document.getElementById('dm-target-box');
    const targetPathEl = document.getElementById('dm-target-path');
    if (targetBox && targetPathEl) {
      targetPathEl.textContent = dm.targetDataDir || '';
      targetBox.hidden = !dm.targetDataDir;
    }

    const localOnlyBanner = document.getElementById('dm-local-only-banner');
    if (localOnlyBanner) localOnlyBanner.hidden = !ui.localOnly;

    const existingBanner = document.getElementById('dm-existing-data-banner');
    if (existingBanner) existingBanner.hidden = ui.localOnly || !ui.targetHasExistingData;

    const credWarning = document.getElementById('dm-cred-warning');
    if (credWarning) credWarning.hidden = ui.localOnly || ui.targetHasExistingData;

    const loadErrBox = document.getElementById('dm-load-error');
    const loadErrDetail = document.getElementById('dm-load-error-detail');
    if (loadErrBox) loadErrBox.hidden = !dm.loadError;
    if (loadErrDetail) loadErrDetail.textContent = dm.loadError || '';

    const manualErrEl = document.getElementById('dm-manual-error');
    if (manualErrEl) {
      manualErrEl.textContent = dm.manualError || '';
      manualErrEl.hidden = !dm.manualError;
    }

    const resultBox = document.getElementById('dm-result-box');
    if (resultBox) {
      if (!dm.lastResult) {
        resultBox.hidden = true;
        resultBox.innerHTML = '';
      } else {
        resultBox.hidden = false;
        resultBox.className = `obs-result ${dm.lastResult.ok ? 'ok' : 'err'}`;
        resultBox.innerHTML = '';
        const strong = document.createElement('strong');
        strong.textContent = dm.lastResult.ok
          ? `✅ データの取り込みが完了しました（${dm.lastResult.copied_file_count || 0} 件コピー、元のフォルダはそのまま保持されています）`
          : `⚠️ ${dm.lastResult.message || 'データの取り込みに失敗しました。'}`;
        resultBox.appendChild(strong);
        if (dm.lastResult.ok && dm.lastResult.tls_certs_imported) {
          const p = document.createElement('p');
          p.className = 'hint';
          p.style.marginTop = '4px';
          p.textContent = 'TLS 証明書を取り込みました。HTTPS (ポート 8443) を有効にするには OBS からサーバーを一度再起動してください。';
          resultBox.appendChild(p);
        }
      }
    }

    const listEl = document.getElementById('dm-candidates-list');
    const emptyEl = document.getElementById('dm-candidates-empty');
    if (listEl) {
      listEl.innerHTML = '';
      for (const cand of ui.allCandidates) {
        const isSelected = dm.selectedPath === cand.path;
        const radioDisabled = !ui.canSelectCandidates || Boolean(cand.config_corrupt);

        const card = document.createElement('label');
        card.className = 'dm-candidate-card'
          + (isSelected ? ' is-selected' : '')
          + (radioDisabled ? ' is-disabled' : '');

        const head = document.createElement('div');
        head.className = 'dm-candidate-head';

        const radioWrap = document.createElement('div');
        radioWrap.className = 'dm-candidate-radio-label';

        const radio = document.createElement('input');
        radio.type = 'radio';
        radio.name = 'dm-candidate-radio';
        radio.value = cand.path;
        radio.checked = isSelected;
        radio.disabled = radioDisabled;
        radio.addEventListener('change', () => {
          if (radio.checked) {
            dm.selectedPath = cand.path;
            renderDataMigrationPanel();
          }
        });

        const pathCode = document.createElement('code');
        pathCode.className = 'dm-code-path';
        pathCode.textContent = cand.path;

        radioWrap.appendChild(radio);
        radioWrap.appendChild(pathCode);

        const badges = document.createElement('div');
        badges.className = 'dm-candidate-badges';
        if (cand.is_manual) {
          const bManual = document.createElement('span');
          bManual.className = 'pill pill-accent';
          bManual.textContent = '手動指定';
          badges.appendChild(bManual);
        }
        if (cand.already_migrated) {
          const bMig = document.createElement('span');
          bMig.className = 'badge badge-ext';
          bMig.textContent = '移行済み';
          badges.appendChild(bMig);
        }
        if (cand.has_credentials) {
          const bCred = document.createElement('span');
          bCred.className = 'pill pill-warn';
          bCred.textContent = '認証情報あり';
          badges.appendChild(bCred);
        }
        if (cand.config_corrupt) {
          const bErr = document.createElement('span');
          bErr.className = 'pill pill-err';
          bErr.textContent = '設定ファイル破損';
          badges.appendChild(bErr);
        }

        head.appendChild(radioWrap);
        head.appendChild(badges);
        card.appendChild(head);

        const meta = document.createElement('div');
        meta.className = 'dm-candidate-meta';
        const updatedSpan = document.createElement('span');
        updatedSpan.textContent = `最終更新日時: ${core.formatUpdatedAtDisplay(cand.updated_at)}`;
        meta.appendChild(updatedSpan);
        if (cand.already_migrated && cand.migrated_at) {
          const migSpan = document.createElement('span');
          migSpan.textContent = `前回移行日時: ${core.formatUpdatedAtDisplay(cand.migrated_at)}`;
          meta.appendChild(migSpan);
        }
        card.appendChild(meta);

        const chipsWrap = document.createElement('div');
        chipsWrap.className = 'dm-summary-chips';
        for (const labelText of core.formatCandidateSummaryItems(cand.summary)) {
          const chip = document.createElement('span');
          chip.className = 'dm-summary-chip';
          chip.textContent = labelText;
          chipsWrap.appendChild(chip);
        }
        card.appendChild(chipsWrap);

        if (cand.config_corrupt && cand.config_warning) {
          const warnP = document.createElement('p');
          warnP.className = 'dm-inline-err';
          warnP.textContent = `⚠️ ${cand.config_warning}（ファイルを修正してから「候補を再確認」を押すと取り込み可能になります）`;
          card.appendChild(warnP);
        }

        listEl.appendChild(card);
      }
    }

    if (emptyEl) {
      emptyEl.hidden = ui.localOnly || ui.isLoading || Boolean(dm.loadError) || ui.allCandidates.length > 0;
    }

    syncDataMigrationControls();
  }

  async function loadDataMigrationCandidates({ openPanel = false, preserveSelection = false } = {}) {
    if (!document.getElementById('data-migration-panel')) return false;
    const dm = state.dataMigration;
    const myEpoch = ++dm.loadEpoch;
    dm.loadingCount += 1;
    dm.loadError = '';
    if (openPanel) {
      dm.panelOpen = true;
    }
    renderDataMigrationPanel();
    try {
      const data = await dmApiFetch('/api/data-migration/candidates', { cache: 'no-store' });
      if (dm.loadEpoch !== myEpoch) return false;
      dm.initialized = true;
      dm.loaded = true;
      dm.loadError = '';
      dm.localOnly = Boolean(data.local_only);
      dm.targetDataDir = String(data.target_data_dir || '');
      dm.targetHasExistingData = Boolean(data.target_has_existing_data);
      dm.candidates = Array.isArray(data.candidates) ? data.candidates : [];

      if (preserveSelection && dm.selectedPath) {
        const merged = getDmCore().mergeCandidatesWithManualPreview(dm.candidates, dm.manualCandidate);
        const stillValid = merged.some((c) => c.path === dm.selectedPath && !c.config_corrupt);
        if (!stillValid) dm.selectedPath = '';
      } else {
        dm.selectedPath = '';
      }

      if (openPanel || (!dm.dismissedInSession && Boolean(data.auto_prompt))) {
        dm.panelOpen = true;
      }
      renderDataMigrationPanel();
      return true;
    } catch (err) {
      if (dm.loadEpoch !== myEpoch) return false;
      dm.initialized = true;
      dm.loadError = err.message || '移行候補の確認に失敗しました。';
      if (openPanel) dm.panelOpen = true;
      renderDataMigrationPanel();
      return false;
    } finally {
      dm.loadingCount = Math.max(0, dm.loadingCount - 1);
      renderDataMigrationPanel();
    }
  }

  async function previewManualDataMigrationPath() {
    const dm = state.dataMigration;
    const core = getDmCore();
    const rawInput = document.getElementById('dm-manual-path-input')?.value ?? '';
    const val = core.validateManualSourcePathInput(rawInput);
    if (!val.ok) {
      dm.manualError = val.error;
      renderDataMigrationPanel();
      showToast(val.error, true);
      return false;
    }

    const myEpoch = ++dm.previewEpoch;
    dm.previewingCount += 1;
    dm.manualError = '';
    syncDataMigrationControls();
    try {
      const data = await dmApiFetch('/api/data-migration/preview', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ path: val.path }),
      });
      if (dm.previewEpoch !== myEpoch) return false;
      dm.targetHasExistingData = Boolean(data.target_has_existing_data);
      dm.manualCandidate = data.candidate || null;
      dm.selectedPath = '';
      renderDataMigrationPanel();
      showToast('指定フォルダの内容を確認しました。候補を選択して承認ボタンを押すと取り込めます');
      return true;
    } catch (err) {
      if (dm.previewEpoch !== myEpoch) return false;
      dm.manualError = err.message || '指定フォルダの確認に失敗しました。';
      renderDataMigrationPanel();
      showToast(dm.manualError, true);
      return false;
    } finally {
      dm.previewingCount = Math.max(0, dm.previewingCount - 1);
      renderDataMigrationPanel();
    }
  }

  async function executeApprovedDataMigrationImport() {
    const dm = state.dataMigration;
    const ui = getDmCore().computeDataMigrationUiState(dm);
    if (!ui.canImport || !ui.selectedCandidate) {
      return false;
    }

    const sourcePath = ui.selectedCandidate.path;
    const myEpoch = ++dm.importEpoch;
    dm.loadEpoch += 1;
    dm.previewEpoch += 1;
    dm.importingCount += 1;
    dm.lastResult = null;
    syncDataMigrationControls();
    try {
      const data = await dmApiFetch('/api/data-migration/import', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ source_path: sourcePath }),
      });
      if (dm.importEpoch !== myEpoch) return false;

      dm.targetHasExistingData = true;
      dm.selectedPath = '';
      dm.lastResult = { ok: true, ...data };
      const migratedAt = String(data.migrated_at || '');
      dm.candidates = dm.candidates.map((c) => (
        c.path === sourcePath ? { ...c, already_migrated: true, migrated_at: migratedAt } : c
      ));
      if (dm.manualCandidate && dm.manualCandidate.path === sourcePath) {
        dm.manualCandidate = { ...dm.manualCandidate, already_migrated: true, migrated_at: migratedAt };
      }

      // 取り込んだ twitch_config.json の api_token へクライアントキャッシュを同期してから全画面を再読込する
      if (typeof window.refreshWidgetApiToken === 'function') {
        await window.refreshWidgetApiToken();
      } else if (typeof window.setWidgetApiToken === 'function') {
        window.setWidgetApiToken('');
      }

      await loadInitialConfig({
        forceObsStatus: true,
        applyHash: false,
        preserveUnsavedDrafts: false,
        skipDataMigrationAutoLoad: true,
      });
      if (state.streamPrep.initialized) {
        loadStreamPrepState({ preserveInputs: false });
      }
      renderDataMigrationPanel();
      showToast('旧バージョンからのデータ引き継ぎが完了しました');
      return true;
    } catch (err) {
      if (dm.importEpoch !== myEpoch) return false;
      if (err && (err.status === 409 || err.code === 'target_already_configured')) {
        dm.targetHasExistingData = true;
        dm.selectedPath = '';
      }
      dm.lastResult = {
        ok: false,
        message: (err && err.message) || 'データの取り込みに失敗しました。',
      };
      renderDataMigrationPanel();
      showToast(dm.lastResult.message, true);
      return false;
    } finally {
      dm.importingCount = Math.max(0, dm.importingCount - 1);
      renderDataMigrationPanel();
    }
  }

  function openDataMigrationPanel() {
    if (!document.getElementById('data-migration-panel')) return;
    const dm = state.dataMigration;
    dm.panelOpen = true;
    renderDataMigrationPanel();
    loadDataMigrationCandidates({ openPanel: true, preserveSelection: false });
    const panel = document.getElementById('data-migration-panel');
    if (panel && typeof panel.scrollIntoView === 'function') {
      panel.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }
  }

  function bindDataMigrationEvents() {
    document.getElementById('btn-open-data-migration')?.addEventListener('click', () => {
      const dm = state.dataMigration;
      if (dm.panelOpen) {
        dm.panelOpen = false;
        dm.dismissedInSession = true;
        renderDataMigrationPanel();
      } else {
        openDataMigrationPanel();
      }
    });

    document.getElementById('btn-common-open-migration')?.addEventListener('click', () => {
      openDataMigrationPanel();
    });

    document.getElementById('btn-dm-close')?.addEventListener('click', () => {
      const dm = state.dataMigration;
      dm.panelOpen = false;
      dm.dismissedInSession = true;
      renderDataMigrationPanel();
    });

    document.getElementById('btn-dm-refresh')?.addEventListener('click', () => {
      loadDataMigrationCandidates({ openPanel: true, preserveSelection: false });
    });

    document.getElementById('btn-dm-preview-manual')?.addEventListener('click', () => {
      previewManualDataMigrationPath();
    });

    document.getElementById('dm-manual-path-input')?.addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter') {
        ev.preventDefault();
        previewManualDataMigrationPath();
      }
    });

    document.getElementById('btn-dm-import')?.addEventListener('click', () => {
      executeApprovedDataMigrationImport();
    });
  }

  // --- Self-Updater UI (Issue #231 Phase 2) ---
  const FALLBACK_UPDATER_CORE = {
    ENDROLL_RECOPY_NOTICE:
      '統合版同梱の EndRoll/ をわんコメ（OneComme）で利用している場合は、更新後の EndRoll/ フォルダをわんコメのテンプレートフォルダへ再コピーしてください。',
    LAUNCHER_RELOAD_NOTICE:
      'obs_widgets_launcher.lua が更新されました。変更は次回の OBS Studio 再起動（またはスクリプト再読み込み）で反映されます。',
    computeUpdaterUiState() {
      return {
        localOnly: true,
        selfUpdateSupported: false,
        disabledMessage: '',
        currentVersion: '',
        latestVersion: '',
        updateAvailable: false,
        release: null,
        backups: [],
        selectedBackupId: '',
        isChecking: false,
        isApplying: false,
        isRollingBack: false,
        isReconnecting: false,
        isBusy: false,
        canCheck: false,
        canApply: false,
        canRollback: false,
        progressLabel: '',
        activeStepIndex: -1,
        bannerKind: 'none',
        bannerKey: '',
        showEndrollNotice: false,
        showLauncherNotice: false,
        endrollNoticeText: '',
        launcherNoticeText: '',
        checkError: '',
        actionError: '',
        reconnectTimedOut: false,
        corruptStateWarning: null,
        lastState: null,
      };
    },
  };

  let updaterPollTimer = null;

  function getUpdaterCore() {
    return window.UpdaterCore || FALLBACK_UPDATER_CORE;
  }

  function isCurrentPageLocal() {
    return ['localhost', '127.0.0.1', '[::1]'].includes(window.location.hostname);
  }

  function stopUpdaterProgressPolling() {
    if (updaterPollTimer) {
      clearInterval(updaterPollTimer);
      updaterPollTimer = null;
    }
  }

  function startUpdaterProgressPolling() {
    stopUpdaterProgressPolling();
    updaterPollTimer = setInterval(() => {
      loadUpdaterStatus({ checkRemote: false, silent: true });
    }, 1000);
  }

  function sanitizeReleaseHtmlUrl(rawUrl) {
    if (typeof rawUrl !== 'string') return '';
    if (rawUrl.startsWith('https://github.com/kuroyakov/OBS_Widgets/releases/')) {
      return rawUrl;
    }
    return '';
  }

  async function updaterApiFetch(url, options) {
    const doFetch = typeof window.authFetch === 'function' ? window.authFetch : fetch;
    const res = await doFetch(url, options);
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      const err = new Error(data.error || `リクエストに失敗しました (${res.status})`);
      err.status = res.status;
      err.code = data.code || '';
      err.transient = Boolean(data.transient);
      throw err;
    }
    return data;
  }

  function renderUpdaterUi() {
    const u = state.updater;
    const core = getUpdaterCore();
    const ui = core.computeUpdaterUiState(u, state.config, isCurrentPageLocal());

    const banner = document.getElementById('updater-banner');
    const titleEl = document.getElementById('updater-banner-title');
    const msgEl = document.getElementById('updater-banner-message');
    const relLink = document.getElementById('updater-banner-release-link');
    const btnApplyBanner = document.getElementById('btn-updater-apply-banner');
    const btnRetryStatus = document.getElementById('btn-updater-retry-status');
    const btnDismissBanner = document.getElementById('btn-updater-dismiss-banner');
    const stepsEl = document.getElementById('updater-progress-steps');
    const endrollNote = document.getElementById('updater-endroll-note');
    const endrollNoteText = document.getElementById('updater-endroll-note-text');
    const launcherNote = document.getElementById('updater-launcher-note');
    const launcherNoteText = document.getElementById('updater-launcher-note-text');
    const recoveryBox = document.getElementById('updater-recovery-box');
    const recoveryPath = document.getElementById('updater-recovery-backup-path');
    const recoveryInstr = document.getElementById('updater-recovery-instructions');

    if (banner) {
      banner.classList.remove('is-err', 'is-warn', 'is-ok');
      const showBanner = ui.bannerKind !== 'none' || ui.reconnectTimedOut;
      banner.hidden = !showBanner;
      if (relLink) relLink.hidden = true;
      if (btnApplyBanner) {
        btnApplyBanner.hidden = true;
        btnApplyBanner.disabled = !ui.canApply;
      }
      if (btnRetryStatus) btnRetryStatus.hidden = true;
      if (btnDismissBanner) btnDismissBanner.hidden = true;
      if (stepsEl) stepsEl.hidden = true;
      if (endrollNote) endrollNote.hidden = true;
      if (launcherNote) launcherNote.hidden = true;
      if (recoveryBox) recoveryBox.hidden = true;

      if (ui.bannerKind === 'rollback_failed') {
        banner.classList.add('is-err');
        if (titleEl) titleEl.textContent = '⚠️ 更新および自動ロールバックに失敗しました（手動復旧が必要です）';
        if (msgEl) msgEl.textContent = (ui.lastState && ui.lastState.error_message) || 'バックアップは削除せず保持されています。';
        if (recoveryBox) {
          recoveryBox.hidden = false;
          if (recoveryPath) recoveryPath.textContent = ui.lastState && ui.lastState.backup_dir ? `バックアップ先: ${ui.lastState.backup_dir}` : '';
          if (recoveryInstr) recoveryInstr.textContent = (ui.lastState && ui.lastState.recovery_instructions) || '';
        }
        if (btnRetryStatus) btnRetryStatus.hidden = false;
      } else if (ui.bannerKind === 'progress') {
        if (titleEl) titleEl.textContent = ui.progressLabel || 'アップデートを処理しています...';
        if (msgEl) {
          msgEl.textContent = (ui.lastState && ui.lastState.message)
            || '更新中は OBS やブラウザを閉じずにお待ちください。再起動後に自動で再接続します。';
        }
        if (stepsEl) {
          stepsEl.hidden = false;
          stepsEl.querySelectorAll('[data-updater-step]').forEach((pill) => {
            const idx = Number(pill.getAttribute('data-updater-step'));
            pill.classList.toggle('is-active', idx === ui.activeStepIndex);
            pill.classList.toggle('is-done', ui.activeStepIndex > idx);
          });
        }
      } else if (ui.reconnectTimedOut) {
        banner.classList.add('is-warn');
        if (titleEl) titleEl.textContent = '⚠️ サーバー再起動の確認がタイムアウトしました';
        if (msgEl) msgEl.textContent = ui.actionError || '数秒待ってから「再確認」を押すか、OBS 側でサーバー状態を確認してください。';
        if (btnRetryStatus) btnRetryStatus.hidden = false;
      } else if (ui.bannerKind === 'rolled_back') {
        banner.classList.add('is-warn');
        if (titleEl) titleEl.textContent = `⚠️ 更新に失敗したため v${(ui.lastState && ui.lastState.from_version) || ui.currentVersion} へ自動ロールバックしました`;
        if (msgEl) msgEl.textContent = (ui.lastState && ui.lastState.error_message) || '現行版のまま引き続き利用できます。';
        if (btnDismissBanner) btnDismissBanner.hidden = false;
      } else if (ui.bannerKind === 'recovered') {
        banner.classList.add('is-warn');
        if (titleEl) titleEl.textContent = '⚠️ 中断された更新から自動復旧しました';
        if (msgEl) msgEl.textContent = (ui.lastState && ui.lastState.error_message) || '前回の更新処理が中断されていたためバックアップから復旧しました。';
        if (btnDismissBanner) btnDismissBanner.hidden = false;
      } else if (ui.bannerKind === 'completed') {
        banner.classList.add('is-ok');
        if (titleEl) titleEl.textContent = `✅ v${(ui.lastState && ui.lastState.to_version) || ui.currentVersion} への更新が完了しました`;
        if (msgEl) msgEl.textContent = (ui.lastState && ui.lastState.message) || '設定・認証情報はそのまま引き継がれています。';
        if (ui.showEndrollNotice && endrollNote && endrollNoteText) {
          endrollNoteText.textContent = ui.endrollNoticeText || core.ENDROLL_RECOPY_NOTICE;
          endrollNote.hidden = false;
        }
        if (ui.showLauncherNotice && launcherNote && launcherNoteText) {
          launcherNoteText.textContent = ui.launcherNoticeText || core.LAUNCHER_RELOAD_NOTICE;
          launcherNote.hidden = false;
        }
        if (btnDismissBanner) btnDismissBanner.hidden = false;
      } else if (ui.bannerKind === 'corrupt_warning') {
        banner.classList.add('is-warn');
        if (titleEl) titleEl.textContent = '⚠️ 更新状態ファイル (state.json) の破損を検出し退避しました';
        if (msgEl) msgEl.textContent = (ui.corruptStateWarning && ui.corruptStateWarning.message) || '次回の更新確認で自動修復されます。';
        if (btnDismissBanner) btnDismissBanner.hidden = false;
      } else if (ui.bannerKind === 'available') {
        if (titleEl) titleEl.textContent = `新しいバージョン v${ui.latestVersion} が利用可能です（現在: v${ui.currentVersion}）`;
        if (msgEl) msgEl.textContent = 'ボタン 1 つで安全に更新できます（ダウンロード後に SHA-256 検証・自動バックアップ・失敗時自動ロールバックを行います）。';
        const safeUrl = sanitizeReleaseHtmlUrl(ui.release && ui.release.html_url);
        if (relLink && safeUrl) {
          relLink.href = safeUrl;
          relLink.hidden = false;
        }
        if (btnApplyBanner) {
          btnApplyBanner.hidden = false;
          btnApplyBanner.disabled = !ui.canApply;
        }
        if (btnDismissBanner) btnDismissBanner.hidden = false;
      }
    }

    // 共通設定タブのアップデート・ロールバック欄
    const btnCheck = document.getElementById('btn-updater-check');
    if (btnCheck) {
      btnCheck.hidden = ui.localOnly || !ui.selfUpdateSupported;
      btnCheck.disabled = !ui.canCheck;
      btnCheck.textContent = ui.isChecking ? '確認中...' : '更新を確認';
    }

    const commonArea = document.getElementById('updater-common-area');
    if (commonArea) {
      commonArea.hidden = ui.localOnly || !ui.selfUpdateSupported;
    }

    const commonStatus = document.getElementById('updater-common-status');
    if (commonStatus) {
      if (ui.isChecking) {
        commonStatus.textContent = 'GitHub Releases を確認しています...';
      } else if (ui.updateAvailable) {
        commonStatus.textContent = `新版 v${ui.latestVersion} が利用可能です（現在: v${ui.currentVersion}）。`;
      } else if (ui.release && ui.release.found) {
        commonStatus.textContent = `最新の状態です（v${ui.currentVersion}）。`;
      } else if (ui.disabledMessage) {
        commonStatus.textContent = ui.disabledMessage;
      } else {
        commonStatus.textContent = '「更新を確認」を押すと GitHub Releases の最新版を確認します。';
      }
    }

    const btnApplyCommon = document.getElementById('btn-updater-apply-common');
    if (btnApplyCommon) {
      btnApplyCommon.hidden = !ui.updateAvailable;
      btnApplyCommon.disabled = !ui.canApply;
      btnApplyCommon.textContent = ui.isApplying || ui.isReconnecting
        ? '更新中...'
        : `v${ui.latestVersion} へ更新する`;
    }

    const commonErr = document.getElementById('updater-common-error');
    if (commonErr) {
      const errText = ui.actionError || ui.checkError;
      commonErr.textContent = errText || '';
      commonErr.hidden = !errText;
    }

    const rollbackBox = document.getElementById('updater-rollback-box');
    const backupSelect = document.getElementById('updater-backup-select');
    const rollbackConfirm = document.getElementById('updater-rollback-confirm');
    const btnRollback = document.getElementById('btn-updater-rollback');
    if (rollbackBox && backupSelect) {
      rollbackBox.hidden = ui.backups.length === 0;
      const existingSig = Array.from(backupSelect.options || []).map((o) => o.value).join('|');
      const nextSig = ui.backups.map((b) => b.backup_id).join('|');
      if (existingSig !== nextSig) {
        backupSelect.innerHTML = '';
        for (const b of ui.backups) {
          const opt = document.createElement('option');
          opt.value = b.backup_id;
          const dateText = b.created_at ? b.created_at.replace('T', ' ').replace('Z', ' UTC') : b.backup_id;
          opt.textContent = `v${b.from_version || '?'} (${dateText})`;
          backupSelect.appendChild(opt);
        }
      }
      if (ui.selectedBackupId) {
        backupSelect.value = ui.selectedBackupId;
      }
      backupSelect.disabled = ui.isBusy;
    }
    if (rollbackConfirm) {
      rollbackConfirm.checked = Boolean(u.rollbackConfirmed);
      rollbackConfirm.disabled = ui.isBusy;
    }
    if (btnRollback) {
      btnRollback.disabled = !ui.canRollback;
    }
  }

  function applyUpdaterStatusPayload(data, { checkRemote = false } = {}) {
    const u = state.updater;
    u.initialized = true;
    u.localOnly = Boolean(data.local_only);
    u.selfUpdateSupported = Boolean(data.self_update_supported);
    u.installMode = String(data.install_mode || '');
    u.disabledReason = String(data.self_update_disabled_reason || '');
    u.disabledMessage = String(data.disabled_message || '');
    u.currentVersion = String(data.current_version || '');
    u.busy = Boolean(data.busy);
    if (checkRemote || data.release !== null) {
      u.release = data.release || null;
    }
    if (data.check_error && data.check_error.error) {
      u.checkError = String(data.check_error.error);
    } else if (checkRemote) {
      u.checkError = '';
    }
    u.lastState = data.last_state || null;
    if (data.corrupt_state_warning) {
      u.corruptStateWarning = data.corrupt_state_warning;
    } else {
      u.corruptStateWarning = null;
      u.corruptDismissed = false;
    }
    u.backups = Array.isArray(data.backups) ? data.backups : [];
    if (!u.backups.some((b) => b.backup_id === u.selectedBackupId)) {
      u.selectedBackupId = u.backups[0] ? String(u.backups[0].backup_id || '') : '';
      u.rollbackConfirmed = false;
    }
  }

  async function loadUpdaterStatus({ checkRemote = false, forceRefresh = false, silent = false } = {}) {
    if (!document.getElementById('updater-banner') && !document.getElementById('common-system-card')) {
      return false;
    }
    const u = state.updater;
    const myEpoch = checkRemote ? ++u.checkEpoch : ++u.statusEpoch;
    if (checkRemote) {
      u.checkingCount += 1;
      u.checkError = '';
    }
    renderUpdaterUi();
    try {
      const url = checkRemote
        ? (forceRefresh ? '/api/updater/status?check=1&refresh=1' : '/api/updater/status?check=1')
        : '/api/updater/status';
      const data = await updaterApiFetch(url, { cache: 'no-store' });
      if (checkRemote && u.checkEpoch !== myEpoch) return false;
      if (!checkRemote && u.statusEpoch !== myEpoch) return false;
      applyUpdaterStatusPayload(data, { checkRemote });
      if (checkRemote && !silent) {
        if (data.check_error && data.check_error.error) {
          showToast(data.check_error.error, true);
        } else if (data.release && data.release.update_available) {
          showToast(`新しいバージョン v${data.release.latest_version} が見つかりました`);
        } else {
          showToast('お使いのバージョンは最新です');
        }
      }
      return true;
    } catch (err) {
      if (checkRemote && u.checkEpoch !== myEpoch) return false;
      if (!checkRemote && u.statusEpoch !== myEpoch) return false;
      u.initialized = true;
      u.checkError = (err && err.message) || '更新確認に失敗しました。';
      if (!silent) showToast(u.checkError, true);
      return false;
    } finally {
      if (checkRemote) {
        u.checkingCount = Math.max(0, u.checkingCount - 1);
      }
      renderUpdaterUi();
    }
  }

  async function waitForServerRestartAndResync({ expectedVersion = '', timeoutMs = 45000 } = {}) {
    const u = state.updater;
    const myEpoch = ++u.reconnectEpoch;
    u.statusEpoch += 1;
    u.checkEpoch += 1;
    u.reconnectingCount += 1;
    u.reconnectTimedOut = false;
    renderUpdaterUi();
    const deadline = Date.now() + timeoutMs;
    try {
      // 旧サーバー停止が始まる短い猶予
      await new Promise((resolve) => setTimeout(resolve, 700));
      while (Date.now() < deadline) {
        if (u.reconnectEpoch !== myEpoch) return false;
        try {
          const res = await fetch('/api/config', { cache: 'no-store' });
          if (res.ok) {
            const cfg = await res.json().catch(() => null);
            if (cfg && cfg.status === 'ok') {
              if (typeof window.refreshWidgetApiToken === 'function') {
                await window.refreshWidgetApiToken();
              }
              const stData = await updaterApiFetch('/api/updater/status', { cache: 'no-store' }).catch(() => null);
              if (u.reconnectEpoch !== myEpoch) return false;
              const stillBusy = Boolean(
                !stData
                || stData.busy === true
                || (stData.last_state && stData.last_state.phase === 'applying')
              );
              if (stillBusy) {
                if (stData) {
                  applyUpdaterStatusPayload(stData, { checkRemote: false });
                  renderUpdaterUi();
                }
                await new Promise((resolve) => setTimeout(resolve, 1000));
                continue;
              }
              await loadInitialConfig({
                forceObsStatus: true,
                applyHash: false,
                preserveUnsavedDrafts: false,
                skipDataMigrationAutoLoad: true,
                skipUpdaterAutoCheck: true,
              });
              applyUpdaterStatusPayload(stData, { checkRemote: false });
              renderUpdaterUi();
              if (expectedVersion && cfg.app_version === expectedVersion) {
                showToast(`v${expectedVersion} への更新が完了しました`);
              } else if (u.lastState && u.lastState.phase === 'rolled_back') {
                showToast(u.lastState.error_message || '自動ロールバックが完了しました', true);
              }
              return true;
            }
          }
        } catch (e) {
          // 再起動過渡期は接続失敗を想定しポーリング継続
        }
        await new Promise((resolve) => setTimeout(resolve, 1000));
      }
      if (u.reconnectEpoch === myEpoch) {
        u.reconnectTimedOut = true;
        u.actionError = 'サーバー再起動後の再接続がタイムアウトしました。「再確認」ボタンを押して状態を確認してください。';
        showToast(u.actionError, true);
      }
      return false;
    } finally {
      u.reconnectingCount = Math.max(0, u.reconnectingCount - 1);
      renderUpdaterUi();
    }
  }

  async function executeSelfUpdate() {
    const u = state.updater;
    const ui = getUpdaterCore().computeUpdaterUiState(u, state.config, isCurrentPageLocal());
    if (!ui.canApply || !ui.latestVersion) return false;

    const targetVersion = ui.latestVersion;
    const myEpoch = ++u.applyEpoch;
    u.statusEpoch += 1;
    u.checkEpoch += 1;
    u.applyingCount += 1;
    u.actionError = '';
    u.reconnectTimedOut = false;
    u.dismissedKey = '';
    startUpdaterProgressPolling();
    renderUpdaterUi();
    try {
      await updaterApiFetch('/api/updater/apply', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ target_version: targetVersion }),
      });
      if (u.applyEpoch !== myEpoch) return false;
      stopUpdaterProgressPolling();
      await waitForServerRestartAndResync({ expectedVersion: targetVersion });
      return true;
    } catch (err) {
      if (u.applyEpoch !== myEpoch) return false;
      stopUpdaterProgressPolling();
      u.actionError = (err && err.message) || 'アップデートの開始に失敗しました。';
      showToast(u.actionError, true);
      await loadUpdaterStatus({ checkRemote: false, silent: true });
      return false;
    } finally {
      stopUpdaterProgressPolling();
      u.applyingCount = Math.max(0, u.applyingCount - 1);
      renderUpdaterUi();
    }
  }

  async function executeSelfRollback() {
    const u = state.updater;
    const ui = getUpdaterCore().computeUpdaterUiState(u, state.config, isCurrentPageLocal());
    if (!ui.canRollback || !ui.selectedBackupId) return false;

    const backupId = ui.selectedBackupId;
    const targetBackup = ui.backups.find((b) => b.backup_id === backupId);
    const expectedVersion = targetBackup ? String(targetBackup.from_version || '') : '';
    const myEpoch = ++u.rollbackEpoch;
    u.statusEpoch += 1;
    u.checkEpoch += 1;
    u.rollingBackCount += 1;
    u.actionError = '';
    u.reconnectTimedOut = false;
    u.rollbackConfirmed = false;
    u.dismissedKey = '';
    renderUpdaterUi();
    try {
      await updaterApiFetch('/api/updater/rollback', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ backup_id: backupId }),
      });
      if (u.rollbackEpoch !== myEpoch) return false;
      await waitForServerRestartAndResync({ expectedVersion });
      return true;
    } catch (err) {
      if (u.rollbackEpoch !== myEpoch) return false;
      u.actionError = (err && err.message) || 'ロールバックの開始に失敗しました。';
      showToast(u.actionError, true);
      return false;
    } finally {
      u.rollingBackCount = Math.max(0, u.rollingBackCount - 1);
      renderUpdaterUi();
    }
  }

  function bindUpdaterEvents() {
    document.getElementById('btn-updater-check')?.addEventListener('click', () => {
      loadUpdaterStatus({ checkRemote: true, forceRefresh: true, silent: false });
    });

    document.getElementById('btn-updater-apply-banner')?.addEventListener('click', () => {
      executeSelfUpdate();
    });

    document.getElementById('btn-updater-apply-common')?.addEventListener('click', () => {
      executeSelfUpdate();
    });

    document.getElementById('btn-updater-retry-status')?.addEventListener('click', async () => {
      state.updater.reconnectTimedOut = false;
      state.updater.actionError = '';
      await loadInitialConfig({
        forceObsStatus: true,
        applyHash: false,
        preserveUnsavedDrafts: false,
        skipDataMigrationAutoLoad: true,
        skipUpdaterAutoCheck: true,
      });
      await loadUpdaterStatus({ checkRemote: false, silent: false });
    });

    document.getElementById('btn-updater-dismiss-banner')?.addEventListener('click', () => {
      const ui = getUpdaterCore().computeUpdaterUiState(state.updater, state.config, isCurrentPageLocal());
      if (ui.bannerKind === 'corrupt_warning') {
        state.updater.corruptDismissed = true;
      } else if (ui.bannerKey) {
        state.updater.dismissedKey = ui.bannerKey;
      }
      renderUpdaterUi();
    });

    document.getElementById('updater-backup-select')?.addEventListener('change', (ev) => {
      state.updater.selectedBackupId = String(ev.target.value || '');
      state.updater.rollbackConfirmed = false;
      renderUpdaterUi();
    });

    document.getElementById('updater-rollback-confirm')?.addEventListener('change', (ev) => {
      state.updater.rollbackConfirmed = Boolean(ev.target.checked);
      renderUpdaterUi();
    });

    document.getElementById('btn-updater-rollback')?.addEventListener('click', () => {
      executeSelfRollback();
    });

    window.addEventListener('beforeunload', () => {
      stopUpdaterProgressPolling();
    });
  }

  // --- Stream Prep Board (Issue #191 Phase 1) ---
  function getSpCore() {
    return window.StreamPrepCore;
  }

  async function spApiFetch(url, options) {
    const doFetch = typeof window.authFetch === 'function' ? window.authFetch : fetch;
    const res = await doFetch(url, options);
    const data = await res.json().catch(() => ({}));
    if (res.status === 401 || res.status === 403) {
      const panel = document.getElementById('token-panel');
      if (panel) panel.hidden = false;
      throw new Error(data.error || '認証が必要です。LAN 端末の場合は API トークンを入力してください。');
    }
    if (!res.ok) {
      throw new Error(data.error || `リクエストに失敗しました (${res.status})`);
    }
    return data;
  }

  function spGetCurrentTemplates() {
    const sp = state.streamPrep;
    const vis = getSpCore().computePlatformVisibility(sp.platforms);
    if (vis.showZeroLinkedBanner) {
      return {
        twitch: (document.getElementById('sp-zero-tpl-twitch')?.value ?? sp.templates.twitch ?? '{title}'),
        youtube: (document.getElementById('sp-zero-tpl-youtube')?.value ?? sp.templates.youtube ?? '{title}'),
        twitcasting: (document.getElementById('sp-zero-tpl-twitcasting')?.value ?? sp.templates.twitcasting ?? '{title}'),
      };
    }
    return {
      twitch: vis.showTwitch ? (document.getElementById('sp-tpl-twitch')?.value ?? sp.templates.twitch ?? '{title}') : (sp.templates.twitch ?? '{title}'),
      youtube: vis.showYoutube ? (document.getElementById('sp-tpl-youtube')?.value ?? sp.templates.youtube ?? '{title}') : (sp.templates.youtube ?? '{title}'),
      twitcasting: vis.showTwitcasting ? (document.getElementById('sp-tpl-twitcasting')?.value ?? sp.templates.twitcasting ?? '{title}') : (sp.templates.twitcasting ?? '{title}'),
    };
  }

  function spPopulateYoutubeCategorySelects() {
    const sp = state.streamPrep;
    const cats = Array.isArray(sp.youtubeCategories) ? sp.youtubeCategories : [];
    for (const id of ['sp-yt-category', 'sp-preset-yt-cat']) {
      const sel = document.getElementById(id);
      if (!sel) continue;
      const prev = sel.value;
      sel.innerHTML = '';
      const emptyOpt = document.createElement('option');
      emptyOpt.value = '';
      emptyOpt.textContent = '（指定なし）';
      sel.appendChild(emptyOpt);
      for (const c of cats) {
        const opt = document.createElement('option');
        opt.value = String(c.id || '');
        opt.textContent = `${c.title || ''} (${c.id || ''})`;
        sel.appendChild(opt);
      }
      if (prev && cats.some((c) => String(c.id) === prev)) {
        sel.value = prev;
      }
    }
  }

  function spRenderPresets() {
    const sp = state.streamPrep;
    const listEl = document.getElementById('sp-preset-list');
    const emptyEl = document.getElementById('sp-preset-empty');
    const countEl = document.getElementById('sp-preset-count');
    if (!listEl) return;

    listEl.innerHTML = '';
    if (countEl) countEl.textContent = `${sp.presets.length} / 20 件`;
    if (emptyEl) emptyEl.hidden = sp.presets.length > 0;

    for (const preset of sp.presets) {
      const wrap = document.createElement('div');
      wrap.className = `sp-preset-item${sp.selectedPresetId === preset.id ? ' active' : ''}`;

      const selectBtn = document.createElement('button');
      selectBtn.type = 'button';
      selectBtn.className = 'sp-preset-select-btn';
      selectBtn.textContent = preset.label;
      selectBtn.title = preset.base_title || preset.label;
      selectBtn.addEventListener('click', () => spApplyPresetToForm(preset));

      const editBtn = document.createElement('button');
      editBtn.type = 'button';
      editBtn.className = 'sp-preset-edit-btn';
      editBtn.textContent = '編集';
      editBtn.setAttribute('aria-label', `${preset.label} を編集`);
      editBtn.addEventListener('click', () => spOpenPresetEditor(preset));

      wrap.appendChild(selectBtn);
      wrap.appendChild(editBtn);
      listEl.appendChild(wrap);
    }
  }

  function spApplyPresetToForm(preset) {
    const sp = state.streamPrep;
    sp.selectedPresetId = preset.id;
    const titleEl = document.getElementById('sp-base-title');
    const catLabelEl = document.getElementById('sp-category-label');
    const ytCatEl = document.getElementById('sp-yt-category');
    if (titleEl) titleEl.value = preset.base_title || '';
    if (catLabelEl) catLabelEl.value = preset.category_label || '';
    sp.currentTwitchCategory = preset.twitch_category ? { ...preset.twitch_category } : null;
    if (ytCatEl) ytCatEl.value = preset.youtube_category_id || '';
    spRenderPresets();
    spRenderSelectedTwitchCategory();
    spUpdatePreviews();
    showToast(`ストック「${preset.label}」を読み込みました`);
  }

  function spOpenPresetEditor(preset) {
    const sp = state.streamPrep;
    const editor = document.getElementById('sp-preset-editor');
    const titleEl = document.getElementById('sp-preset-editor-title');
    const delBtn = document.getElementById('btn-sp-preset-delete');
    if (!editor) return;

    if (preset) {
      sp.editingPresetId = preset.id;
      if (titleEl) titleEl.textContent = `ストックを編集: ${preset.label}`;
      document.getElementById('sp-preset-label').value = preset.label || '';
      document.getElementById('sp-preset-base-title').value = preset.base_title || '';
      document.getElementById('sp-preset-cat-label').value = preset.category_label || '';
      document.getElementById('sp-preset-yt-cat').value = preset.youtube_category_id || '';
      sp.editingTwitchCategory = preset.twitch_category ? { ...preset.twitch_category } : null;
      if (delBtn) delBtn.hidden = false;
    } else {
      sp.editingPresetId = null;
      if (titleEl) titleEl.textContent = 'ストックを追加';
      document.getElementById('sp-preset-label').value = '';
      document.getElementById('sp-preset-base-title').value = (document.getElementById('sp-base-title')?.value || '').trim();
      document.getElementById('sp-preset-cat-label').value = (document.getElementById('sp-category-label')?.value || '').trim();
      document.getElementById('sp-preset-yt-cat').value = document.getElementById('sp-yt-category')?.value || '';
      sp.editingTwitchCategory = sp.currentTwitchCategory ? { ...sp.currentTwitchCategory } : null;
      if (delBtn) delBtn.hidden = true;
    }
    spRenderEditorTwitchCatDisplay();
    editor.hidden = false;
  }

  function spRenderEditorTwitchCatDisplay() {
    const el = document.getElementById('sp-preset-tw-cat-display');
    if (!el) return;
    const cat = state.streamPrep.editingTwitchCategory;
    el.textContent = cat && cat.game_id ? `${cat.game_name || cat.game_id} (ID: ${cat.game_id})` : '（未設定）';
  }

  function spRenderSelectedTwitchCategory() {
    const badge = document.getElementById('sp-tw-cat-selected');
    const cardCat = document.getElementById('sp-tw-card-cat');
    const cat = state.streamPrep.currentTwitchCategory;
    if (cat && cat.game_id) {
      const label = cat.game_name ? `${cat.game_name} (${cat.game_id})` : `ID: ${cat.game_id}`;
      if (badge) {
        badge.textContent = label;
        badge.className = 'pill pill-ok';
      }
      if (cardCat) cardCat.textContent = `カテゴリ: ${label}`;
    } else {
      if (badge) {
        badge.textContent = '未選択';
        badge.className = 'pill pill-muted';
      }
      if (cardCat) cardCat.textContent = 'カテゴリ: （変更なし）';
    }
  }

  function spRenderRecentCategories() {
    const sp = state.streamPrep;
    const wrap = document.getElementById('sp-tw-recent-wrap');
    const list = document.getElementById('sp-tw-recent-cats');
    if (!wrap || !list) return;
    list.innerHTML = '';
    if (!Array.isArray(sp.recentCategories) || sp.recentCategories.length === 0) {
      wrap.hidden = true;
      return;
    }
    wrap.hidden = false;
    for (const item of sp.recentCategories) {
      const chip = document.createElement('span');
      chip.className = 'sp-chip';

      const pickBtn = document.createElement('button');
      pickBtn.type = 'button';
      pickBtn.className = 'sp-preset-select-btn';
      pickBtn.style.padding = '0';
      pickBtn.style.fontSize = '12px';
      pickBtn.textContent = item.game_name || item.game_id;
      pickBtn.addEventListener('click', () => {
        sp.currentTwitchCategory = { game_id: item.game_id, game_name: item.game_name || '' };
        spRenderSelectedTwitchCategory();
        spUpdatePreviews();
      });

      const delBtn = document.createElement('button');
      delBtn.type = 'button';
      delBtn.className = 'sp-chip-del';
      delBtn.textContent = '×';
      delBtn.title = '履歴から削除';
      delBtn.addEventListener('click', async () => {
        const nextRecent = sp.recentCategories.filter((r) => r.game_id !== item.game_id);
        await spSaveConfigAtomic({ recent_categories: nextRecent }, 'カテゴリ履歴を削除しました');
      });

      chip.appendChild(pickBtn);
      chip.appendChild(delBtn);
      list.appendChild(chip);
    }
  }

  function spRenderPlatformVisibility() {
    const sp = state.streamPrep;
    const core = getSpCore();
    const vis = core.computePlatformVisibility(sp.platforms);

    const zeroBanner = document.getElementById('sp-zero-linked-banner');
    const zeroTemplates = document.getElementById('sp-zero-templates-editor');
    const twCatGroup = document.getElementById('sp-twitch-cat-group');
    const ytCatGroup = document.getElementById('sp-youtube-cat-group');
    const cardTw = document.getElementById('sp-card-twitch');
    const cardYt = document.getElementById('sp-card-youtube');
    const cardTc = document.getElementById('sp-card-twitcasting');
    const unlinkedNotice = document.getElementById('sp-unlinked-notice');

    if (zeroBanner) zeroBanner.hidden = !vis.showZeroLinkedBanner;
    if (zeroTemplates) zeroTemplates.hidden = !vis.showZeroLinkedBanner;
    if (twCatGroup) twCatGroup.hidden = !vis.showTwitch;
    if (ytCatGroup) ytCatGroup.hidden = !vis.showYoutube;
    if (cardTw) cardTw.hidden = !vis.showTwitch;
    if (cardYt) cardYt.hidden = !vis.showYoutube;
    if (cardTc) cardTc.hidden = !vis.showTwitcasting;

    const tcSettingsLink = document.getElementById('sp-twitcasting-settings-link');
    if (tcSettingsLink) {
      const tcUserId = String(sp.platforms?.twitcasting?.user_id || '').trim();
      tcSettingsLink.href = tcUserId
        ? `https://twitcasting.tv/${encodeURIComponent(tcUserId)}/broadcastertool`
        : 'https://twitcasting.tv/';
    }

    if (unlinkedNotice) {
      unlinkedNotice.hidden = !vis.showUnlinkedNotice;
      if (vis.showUnlinkedNotice) {
        const names = vis.unlinkedPlatforms.map((p) => core.PLATFORM_LABELS[p] || p).join('・');
        const sumEl = document.getElementById('sp-unlinked-summary');
        const detEl = document.getElementById('sp-unlinked-detail');
        if (sumEl) sumEl.textContent = `未連携: ${names}（連携するとここに表示されます）`;
        if (detEl) detEl.textContent = `${names} は現在未連携のため、対応する入力欄・カードは非表示にしています。`;
      }
    }

    // YouTube stream status & duplicate warning
    if (vis.showYoutube && sp.platforms && sp.platforms.youtube) {
      const yt = sp.platforms.youtube;
      const streamBadge = document.getElementById('sp-yt-stream-badge');
      const streamWarn = document.getElementById('sp-yt-stream-warn');
      if (yt.stream_selected) {
        if (streamBadge) {
          streamBadge.textContent = `ストリーム選択済${yt.selected_stream?.title ? `: ${yt.selected_stream.title}` : ''}`;
          streamBadge.className = 'pill pill-ok';
        }
        if (streamWarn) streamWarn.hidden = true;
      } else {
        if (streamBadge) {
          streamBadge.textContent = 'ストリーム未選択';
          streamBadge.className = 'pill pill-warn';
        }
        if (streamWarn) streamWarn.hidden = false;
      }

      const dupWarn = document.getElementById('sp-yt-dup-warning');
      const dupDetail = document.getElementById('sp-yt-dup-detail');
      const dupLink = document.getElementById('sp-yt-dup-link');
      const lb = yt.last_broadcast;
      if (lb && (lb.broadcast_id || lb.watch_url)) {
        if (dupWarn) dupWarn.hidden = false;
        if (dupDetail) dupDetail.textContent = `${lb.title || '直近の枠'} (${lb.watch_url || lb.broadcast_id})`;
        if (dupLink) {
          if (lb.watch_url) {
            dupLink.href = lb.watch_url;
            dupLink.hidden = false;
          } else {
            dupLink.hidden = true;
          }
        }
      } else if (dupWarn) {
        dupWarn.hidden = true;
      }
    }

    // TwitCasting token expiry warning
    if (vis.showTwitcasting && sp.platforms && sp.platforms.twitcasting) {
      const tcWarn = document.getElementById('sp-tc-reauth-warning');
      if (tcWarn) tcWarn.hidden = !sp.platforms.twitcasting.needs_reauth;
    }
  }

  function spBuildContext() {
    const sp = state.streamPrep;
    const core = getSpCore();
    const baseTitle = (document.getElementById('sp-base-title')?.value || '').trim();
    const categoryLabel = (document.getElementById('sp-category-label')?.value || '').trim();
    const endTime = (document.getElementById('sp-end-time')?.value || '').trim();
    const ytCatId = (document.getElementById('sp-yt-category')?.value || '').trim();
    const twGameName = sp.currentTwitchCategory?.game_name || '';
    const dateStr = core.formatTodayDate();
    const dateDisp = document.getElementById('sp-date-display');
    if (dateDisp) dateDisp.textContent = dateStr;

    const category = core.resolveCategoryText(categoryLabel, twGameName, ytCatId, sp.youtubeCategories);
    return {
      baseTitle,
      categoryLabel,
      endTime,
      ytCatId,
      dateStr,
      context: {
        title: baseTitle,
        category,
        end_time: endTime,
        date: dateStr,
      },
    };
  }

  function spRenderValidationMessages(containerId, validation) {
    const el = document.getElementById(containerId);
    if (!el) return;
    el.innerHTML = '';
    const hasItems = (validation.errors.length + validation.warnings.length) > 0;
    el.hidden = !hasItems;
    for (const err of validation.errors) {
      const div = document.createElement('div');
      div.className = 'sp-msg-err';
      div.textContent = err;
      el.appendChild(div);
    }
    for (const warn of validation.warnings) {
      const div = document.createElement('div');
      div.className = 'sp-msg-warn';
      div.textContent = warn;
      el.appendChild(div);
    }
  }

  function spUpdatePreviews() {
    const sp = state.streamPrep;
    const core = getSpCore();
    const { endTime, ytCatId, context } = spBuildContext();
    const templates = spGetCurrentTemplates();

    // Twitch preview
    const twExpanded = core.expandTemplate(templates.twitch, context).trim();
    const twVal = core.validateExpandedTitle('twitch', twExpanded, { template: templates.twitch, endTime });
    const twPrevEl = document.getElementById('sp-preview-twitch');
    const twCntEl = document.getElementById('sp-count-twitch');
    if (twPrevEl) twPrevEl.textContent = twExpanded || '（空）';
    if (twCntEl) {
      twCntEl.textContent = `${twVal.length} / ${core.TWITCH_TITLE_MAX_LEN}`;
      twCntEl.className = `pill ${twVal.ok ? 'pill-muted' : 'pill-err'}`;
    }
    spRenderValidationMessages('sp-msg-twitch', twVal);

    // YouTube preview
    const ytExpanded = core.expandTemplate(templates.youtube, context).trim();
    const ytVal = core.validateExpandedTitle('youtube', ytExpanded, { template: templates.youtube, endTime });
    const ytPrevEl = document.getElementById('sp-preview-youtube');
    const ytCntEl = document.getElementById('sp-count-youtube');
    const ytCardCat = document.getElementById('sp-yt-card-cat');
    if (ytPrevEl) ytPrevEl.textContent = ytExpanded || '（空）';
    if (ytCntEl) {
      ytCntEl.textContent = `${ytVal.length} / ${core.YOUTUBE_TITLE_MAX_LEN}`;
      ytCntEl.className = `pill ${ytVal.ok ? 'pill-muted' : 'pill-err'}`;
    }
    if (ytCardCat) {
      const found = (sp.youtubeCategories || []).find((c) => String(c.id) === ytCatId);
      ytCardCat.textContent = found ? `カテゴリ: ${found.title} (${found.id})` : 'カテゴリ: （指定なし）';
    }
    spRenderValidationMessages('sp-msg-youtube', ytVal);

    // TwitCasting preview
    const tcExpanded = core.expandTemplate(templates.twitcasting, context).trim();
    const tcVal = core.validateExpandedTitle('twitcasting', tcExpanded, { template: templates.twitcasting, endTime });
    const tcPrevEl = document.getElementById('sp-preview-twitcasting');
    const tcCntEl = document.getElementById('sp-count-twitcasting');
    if (tcPrevEl) tcPrevEl.textContent = tcExpanded || '（空）';
    if (tcCntEl) tcCntEl.textContent = `${tcVal.length} 文字`;
    spRenderValidationMessages('sp-msg-twitcasting', tcVal);

    sp.latestValidations = { twitch: twVal, youtube: ytVal, twitcasting: tcVal };
    sp.latestExpanded = { twitch: twExpanded, youtube: ytExpanded, twitcasting: tcExpanded };
    syncStreamPrepControls();
  }

  function spRenderApplyResults() {
    const sp = state.streamPrep;
    const core = getSpCore();

    for (const plat of ['twitch', 'youtube']) {
      const box = document.getElementById(`sp-result-${plat}`);
      const retryBtn = document.getElementById(`btn-sp-retry-${plat}`);
      const reauthBtn = document.getElementById(`btn-sp-reauth-${plat}`);
      if (!box) continue;

      const r = sp.lastResults[plat];
      if (!r) {
        box.hidden = true;
        box.innerHTML = '';
        if (retryBtn) retryBtn.hidden = true;
        if (reauthBtn) reauthBtn.hidden = true;
        continue;
      }

      box.hidden = false;
      box.innerHTML = '';
      box.className = `sp-result-box ${r.status === 'ok' ? 'ok' : 'err'}`;

      const strong = document.createElement('strong');
      if (r.status === 'ok') {
        strong.textContent = `✅ ${r.message || '適用しました'}`;
      } else {
        const label = r.error_label ? `[${r.error_label}] ` : '';
        strong.textContent = `⚠️ ${label}${r.message || '適用に失敗しました'}`;
      }
      box.appendChild(strong);

      if (plat === 'youtube' && r.status === 'ok' && r.broadcast_url) {
        const urlRow = document.createElement('div');
        urlRow.className = 'inline-controls';
        const link = document.createElement('a');
        link.href = r.broadcast_url;
        link.target = '_blank';
        link.rel = 'noopener';
        link.className = 'btn btn-sm btn-ghost';
        link.textContent = `${r.broadcast_url} ↗`;
        const copyBtn = document.createElement('button');
        copyBtn.type = 'button';
        copyBtn.className = 'btn btn-sm btn-secondary';
        copyBtn.textContent = 'URL コピー';
        copyBtn.addEventListener('click', () => copyText(r.broadcast_url));
        urlRow.appendChild(link);
        urlRow.appendChild(copyBtn);
        box.appendChild(urlRow);
      }

      if (Array.isArray(r.warnings) && r.warnings.length > 0) {
        for (const w of r.warnings) {
          const wp = document.createElement('span');
          wp.className = 'hint';
          wp.textContent = typeof w === 'string' ? w : (w.message || JSON.stringify(w));
          box.appendChild(wp);
        }
      }

      if (retryBtn) retryBtn.hidden = r.status !== 'error';
      if (reauthBtn) reauthBtn.hidden = !(r.status === 'error' && r.needs_reauth);
    }

    const failedTargets = core.computeRetryTargets(sp.lastResults);
    const retryFailedBtn = document.getElementById('btn-sp-retry-failed');
    if (retryFailedBtn) {
      retryFailedBtn.hidden = failedTargets.length === 0;
      if (failedTargets.length > 0) {
        const labels = failedTargets.map((p) => core.PLATFORM_LABELS[p] || p).join('・');
        retryFailedBtn.textContent = `失敗分のみ再試行（${labels}）`;
      }
    }
  }

  function syncStreamPrepControls() {
    const sp = state.streamPrep;
    const core = getSpCore();
    const vis = core.computePlatformVisibility(sp.platforms);
    const vals = sp.latestValidations || {};

    const saveBusy = sp.savingCount > 0;
    const applyBusy = sp.applyingCount > 0;
    const ytSingleBusy = sp.ytSingleCount > 0;
    const searchBusy = sp.searchingCount > 0;

    const btnSaveTpl = document.getElementById('btn-sp-save-templates');
    const btnPresetSave = document.getElementById('btn-sp-preset-save');
    const btnPresetDel = document.getElementById('btn-sp-preset-delete');
    const btnCatSearch = document.getElementById('btn-sp-tw-cat-search');
    if (btnSaveTpl) btnSaveTpl.disabled = saveBusy || !sp.loaded;
    if (btnPresetSave) btnPresetSave.disabled = saveBusy || !sp.loaded;
    if (btnPresetDel) btnPresetDel.disabled = saveBusy || !sp.loaded;
    if (btnCatSearch) btnCatSearch.disabled = searchBusy || !vis.showTwitch;

    const twChecked = vis.showTwitch && Boolean(document.getElementById('sp-check-twitch')?.checked);
    const ytChecked = vis.showYoutube && Boolean(document.getElementById('sp-check-youtube')?.checked);
    const twValid = !twChecked || (vals.twitch?.ok !== false);
    const ytStreamOk = Boolean(sp.platforms?.youtube?.stream_selected);
    const ytTitleNonEmpty = Boolean((sp.latestExpanded?.youtube || '').trim());
    const ytValid = !ytChecked || (vals.youtube?.ok !== false && ytStreamOk && ytTitleNonEmpty);

    const btnApplyAll = document.getElementById('btn-sp-apply-all');
    if (btnApplyAll) {
      btnApplyAll.disabled = applyBusy || ytSingleBusy || !sp.loaded || !(twChecked || ytChecked) || !twValid || !ytValid;
    }

    const btnRetryFailed = document.getElementById('btn-sp-retry-failed');
    if (btnRetryFailed) btnRetryFailed.disabled = applyBusy || ytSingleBusy || !sp.loaded;

    const btnRetryTw = document.getElementById('btn-sp-retry-twitch');
    if (btnRetryTw) btnRetryTw.disabled = applyBusy || ytSingleBusy || !sp.loaded;

    const btnRetryYt = document.getElementById('btn-sp-retry-youtube');
    if (btnRetryYt) btnRetryYt.disabled = applyBusy || ytSingleBusy || !sp.loaded;

    const btnYtSingle = document.getElementById('btn-sp-yt-create-single');
    if (btnYtSingle) {
      btnYtSingle.disabled = ytSingleBusy || applyBusy || !sp.loaded || !vis.showYoutube || !ytStreamOk || !ytTitleNonEmpty || (vals.youtube?.ok === false);
    }

    syncPinnedCommentControls();
  }

  function spSyncTemplateInputsFromState() {
    const sp = state.streamPrep;
    for (const plat of ['twitch', 'youtube', 'twitcasting']) {
      const val = sp.templates[plat] ?? '{title}';
      const el = document.getElementById(`sp-tpl-${plat}`);
      if (el) el.value = val;
      const zel = document.getElementById(`sp-zero-tpl-${plat}`);
      if (zel) zel.value = val;
    }
  }

  async function loadStreamPrepState({ preserveInputs = false } = {}) {
    const sp = state.streamPrep;
    const myEpoch = ++sp.loadEpoch;
    const errBanner = document.getElementById('sp-load-error');
    const errDetail = document.getElementById('sp-load-error-detail');
    const corruptBanner = document.getElementById('sp-corrupt-banner');
    const corruptDetail = document.getElementById('sp-corrupt-detail');

    try {
      const data = await spApiFetch('/api/stream-prep/state', { cache: 'no-store' });
      if (sp.loadEpoch !== myEpoch) return;

      const prevZeroLinked = sp.platforms
        ? getSpCore().computePlatformVisibility(sp.platforms).showZeroLinkedBanner
        : null;

      sp.loaded = true;
      sp.initialized = true;
      sp.loadError = '';
      sp.platforms = data.platforms || {};
      sp.presets = Array.isArray(data.config?.presets) ? data.config.presets : [];
      sp.templates = { ...getSpCore().DEFAULT_TEMPLATES, ...(data.config?.templates || {}) };
      sp.recentCategories = Array.isArray(data.config?.recent_categories) ? data.config.recent_categories : [];
      sp.pinnedPresets = Array.isArray(data.config?.pinned_comment_presets) ? data.config.pinned_comment_presets : [];
      sp.pinnedComment = {
        ...getSpCore().DEFAULT_PINNED_COMMENT,
        ...(data.config?.pinned_comment || {}),
      };
      sp.youtubeCategories = Array.isArray(data.platforms?.youtube?.categories) ? data.platforms.youtube.categories : [];
      sp.corruptRecovered = Boolean(data.corrupt_recovered);
      sp.corruptMessage = data.corrupt_message || '';

      const nextZeroLinked = getSpCore().computePlatformVisibility(sp.platforms).showZeroLinkedBanner;
      const zeroModeChanged = prevZeroLinked !== null && prevZeroLinked !== nextZeroLinked;

      if (errBanner) errBanner.hidden = true;
      if (corruptBanner) {
        corruptBanner.hidden = !sp.corruptRecovered;
        if (corruptDetail) corruptDetail.textContent = sp.corruptMessage;
      }

      spPopulateYoutubeCategorySelects();
      spRenderPlatformVisibility();

      if (!preserveInputs || zeroModeChanged) {
        spSyncTemplateInputsFromState();
      }
      if (!preserveInputs) {
        spSyncPinnedInputsFromState();
      }

      spRenderPresets();
      spRenderSelectedTwitchCategory();
      spRenderRecentCategories();
      spRenderApplyResults();
      spUpdatePreviews();
      spRenderPinnedPresets();
      spRenderPinnedCommentSection();

      if (sp.platforms?.twitch?.linked) {
        loadPinnedCommentAuthStatus({ forceRefresh: false });
        if (document.getElementById('sp-pin-diag-details')?.open) {
          loadPinnedCommentDiagnostics();
        }
      } else {
        sp.pinAuthEpoch += 1;
        sp.pinAuth = {
          loaded: false,
          linked: false,
          token_valid: false,
          pinned_comment_authorized: false,
          missing_optional_scopes: [],
          error_type: '',
          error: '',
        };
        sp.pinLastResult = null;
        sp.pinPartialMessageId = '';
        spRenderPinnedCommentSection();
      }
    } catch (err) {
      if (sp.loadEpoch !== myEpoch) return;
      sp.loadError = err.message || '状態を取得できませんでした。';
      if (errBanner) errBanner.hidden = false;
      if (errDetail) errDetail.textContent = sp.loadError;
      syncStreamPrepControls();
    }
  }

  async function spSaveConfigAtomic(payload, successMsg) {
    const sp = state.streamPrep;
    const myEpoch = ++sp.saveEpoch;
    sp.savingCount += 1;
    syncStreamPrepControls();
    try {
      const data = await spApiFetch('/api/stream-prep/config', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      if (sp.saveEpoch !== myEpoch) return false;
      if (data.config) {
        sp.presets = Array.isArray(data.config.presets) ? data.config.presets : sp.presets;
        sp.templates = { ...getSpCore().DEFAULT_TEMPLATES, ...(data.config.templates || sp.templates) };
        sp.recentCategories = Array.isArray(data.config.recent_categories) ? data.config.recent_categories : sp.recentCategories;
      }
      if (payload && Object.prototype.hasOwnProperty.call(payload, 'templates')) {
        spSyncTemplateInputsFromState();
      }
      // ST-2: 保存成功で破損復帰警告をクリア
      sp.corruptRecovered = false;
      sp.corruptMessage = '';
      const corruptBanner = document.getElementById('sp-corrupt-banner');
      if (corruptBanner) corruptBanner.hidden = true;

      spRenderPresets();
      spRenderRecentCategories();
      spUpdatePreviews();
      if (successMsg) showToast(successMsg);
      return true;
    } catch (err) {
      if (sp.saveEpoch !== myEpoch) return false;
      showToast(err.message || '保存に失敗しました', true);
      return false;
    } finally {
      sp.savingCount = Math.max(0, sp.savingCount - 1);
      syncStreamPrepControls();
    }
  }

  async function spExecuteApply(targets, { isYtSingle = false } = {}) {
    const sp = state.streamPrep;
    if (!Array.isArray(targets) || targets.length === 0) return;

    const myEpoch = ++sp.applyEpoch;
    if (isYtSingle) {
      sp.ytSingleCount += 1;
    } else {
      sp.applyingCount += 1;
    }
    syncStreamPrepControls();

    const batchStatus = document.getElementById('sp-batch-status');
    if (batchStatus) batchStatus.textContent = '適用中...';

    const { baseTitle, categoryLabel, endTime, ytCatId, dateStr } = spBuildContext();
    const templates = spGetCurrentTemplates();
    const payload = {
      targets,
      base_title: baseTitle,
      category_label: categoryLabel,
      end_time: endTime,
      date: dateStr,
      templates,
      twitch: {
        game_id: sp.currentTwitchCategory?.game_id || '',
        game_name: sp.currentTwitchCategory?.game_name || '',
      },
      youtube: {
        category_id: ytCatId,
        privacy_status: document.getElementById('sp-yt-privacy')?.value || 'public',
        description: document.getElementById('sp-yt-description')?.value || '',
      },
    };

    try {
      const data = await spApiFetch('/api/stream-prep/apply', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      if (sp.applyEpoch !== myEpoch) return;

      const results = data.results || {};
      // 成功済みプラットフォームの結果を保持しつつ今回の対象だけ更新（再試行時に成功分を消さない）
      for (const plat of Object.keys(results)) {
        sp.lastResults[plat] = results[plat];
      }

      if (results.youtube?.status === 'ok' && results.youtube.broadcast && sp.platforms?.youtube) {
        sp.platforms.youtube.last_broadcast = results.youtube.broadcast;
        spRenderPlatformVisibility();
      }
      if (results.twitch?.status === 'ok' && results.twitch.game_id) {
        // カテゴリ履歴の最新化
        loadStreamPrepState({ preserveInputs: true });
      }

      spRenderApplyResults();
      if (data.status === 'ok') {
        if (batchStatus) batchStatus.textContent = '適用が完了しました。';
        showToast('適用が完了しました');
      } else if (data.status === 'partial') {
        if (batchStatus) batchStatus.textContent = '一部のプラットフォームで失敗しました。「失敗分のみ再試行」からやり直せます。';
        showToast('一部のプラットフォームで失敗しました', true);
      } else {
        if (batchStatus) batchStatus.textContent = '適用に失敗しました。各カードのエラー内容を確認してください。';
        showToast('適用に失敗しました', true);
      }
    } catch (err) {
      if (sp.applyEpoch !== myEpoch) return;
      if (batchStatus) batchStatus.textContent = err.message || '適用に失敗しました。';
      showToast(err.message || '適用に失敗しました', true);
    } finally {
      if (isYtSingle) {
        sp.ytSingleCount = Math.max(0, sp.ytSingleCount - 1);
      } else {
        sp.applyingCount = Math.max(0, sp.applyingCount - 1);
      }
      syncStreamPrepControls();
    }
  }

  function bindStreamPrepEvents() {
    const sp = state.streamPrep;
    const core = getSpCore();

    document.getElementById('btn-sp-reload')?.addEventListener('click', () => {
      loadStreamPrepState({ preserveInputs: sp.initialized });
    });
    document.getElementById('btn-sp-refresh')?.addEventListener('click', () => {
      loadStreamPrepState({ preserveInputs: true });
    });

    for (const btnId of [
      'btn-sp-zero-goto-integrations',
      'btn-sp-yt-goto-integrations',
      'btn-sp-tc-goto-integrations',
      'btn-sp-goto-integrations',
      'btn-sp-reauth-twitch',
      'btn-sp-reauth-youtube',
    ]) {
      document.getElementById(btnId)?.addEventListener('click', () => switchTab('integrations'));
    }

    // Common inputs & templates -> real-time preview
    for (const inputId of [
      'sp-base-title',
      'sp-category-label',
      'sp-end-time',
      'sp-yt-category',
      'sp-tpl-twitch',
      'sp-tpl-youtube',
      'sp-tpl-twitcasting',
      'sp-zero-tpl-twitch',
      'sp-zero-tpl-youtube',
      'sp-zero-tpl-twitcasting',
      'sp-check-twitch',
      'sp-check-youtube',
    ]) {
      document.getElementById(inputId)?.addEventListener('input', spUpdatePreviews);
      document.getElementById(inputId)?.addEventListener('change', spUpdatePreviews);
    }

    document.getElementById('btn-sp-clear-end-time')?.addEventListener('click', () => {
      const el = document.getElementById('sp-end-time');
      if (el) el.value = '';
      spUpdatePreviews();
    });

    // Save templates (ST-4 atomic)
    document.getElementById('btn-sp-save-templates')?.addEventListener('click', async () => {
      const templates = spGetCurrentTemplates();
      await spSaveConfigAtomic({ templates }, 'プラットフォーム別テンプレートを保存しました');
    });

    // Preset CRUD (ST-4 atomic)
    document.getElementById('btn-sp-preset-new')?.addEventListener('click', () => spOpenPresetEditor(null));
    document.getElementById('btn-sp-preset-cancel')?.addEventListener('click', () => {
      const editor = document.getElementById('sp-preset-editor');
      if (editor) editor.hidden = true;
    });
    document.getElementById('btn-sp-preset-use-current-tw')?.addEventListener('click', () => {
      if (!sp.currentTwitchCategory) {
        showToast('先に共通フォームでTwitchカテゴリを選択してください', true);
        return;
      }
      sp.editingTwitchCategory = { ...sp.currentTwitchCategory };
      spRenderEditorTwitchCatDisplay();
    });
    document.getElementById('btn-sp-preset-clear-tw')?.addEventListener('click', () => {
      sp.editingTwitchCategory = null;
      spRenderEditorTwitchCatDisplay();
    });

    document.getElementById('btn-sp-preset-save')?.addEventListener('click', async () => {
      const label = (document.getElementById('sp-preset-label')?.value || '').trim();
      if (!label) {
        showToast('ストック名を入力してください', true);
        return;
      }
      const nextPreset = {
        id: sp.editingPresetId || core.generatePresetId(sp.presets.map((p) => p.id)),
        label,
        base_title: (document.getElementById('sp-preset-base-title')?.value || '').trim(),
        category_label: (document.getElementById('sp-preset-cat-label')?.value || '').trim(),
        twitch_category: sp.editingTwitchCategory ? { ...sp.editingTwitchCategory } : null,
        youtube_category_id: (document.getElementById('sp-preset-yt-cat')?.value || '').trim(),
      };
      const nextPresets = sp.editingPresetId
        ? sp.presets.map((p) => (p.id === sp.editingPresetId ? nextPreset : p))
        : [...sp.presets, nextPreset];
      const ok = await spSaveConfigAtomic({ presets: nextPresets }, 'ストックを保存しました');
      if (ok) {
        const editor = document.getElementById('sp-preset-editor');
        if (editor) editor.hidden = true;
      }
    });

    document.getElementById('btn-sp-preset-delete')?.addEventListener('click', async () => {
      if (!sp.editingPresetId) return;
      const nextPresets = sp.presets.filter((p) => p.id !== sp.editingPresetId);
      const ok = await spSaveConfigAtomic({ presets: nextPresets }, 'ストックを削除しました');
      if (ok) {
        if (sp.selectedPresetId === sp.editingPresetId) sp.selectedPresetId = '';
        sp.editingPresetId = null;
        const editor = document.getElementById('sp-preset-editor');
        if (editor) editor.hidden = true;
      }
    });

    // Twitch category search (ST-3 epoch + counter)
    document.getElementById('btn-sp-tw-cat-search')?.addEventListener('click', async () => {
      const q = (document.getElementById('sp-tw-cat-query')?.value || '').trim();
      if (!q) {
        showToast('検索キーワードを入力してください', true);
        return;
      }
      const myEpoch = ++sp.searchEpoch;
      sp.searchingCount += 1;
      syncStreamPrepControls();
      const resultsEl = document.getElementById('sp-tw-cat-results');
      try {
        const data = await spApiFetch(`/api/twitch/categories?q=${encodeURIComponent(q)}&first=10`, { cache: 'no-store' });
        if (sp.searchEpoch !== myEpoch) return;
        const items = Array.isArray(data.categories) ? data.categories : (Array.isArray(data.data) ? data.data : []);
        if (resultsEl) {
          resultsEl.innerHTML = '';
          resultsEl.hidden = false;
          if (items.length === 0) {
            const span = document.createElement('span');
            span.className = 'hint';
            span.textContent = '該当するカテゴリが見つかりませんでした。';
            resultsEl.appendChild(span);
          } else {
            for (const item of items) {
              const btn = document.createElement('button');
              btn.type = 'button';
              btn.className = 'sp-chip';
              btn.textContent = item.name || item.id;
              btn.addEventListener('click', () => {
                sp.currentTwitchCategory = { game_id: String(item.id || ''), game_name: String(item.name || '') };
                resultsEl.hidden = true;
                spRenderSelectedTwitchCategory();
                spUpdatePreviews();
              });
              resultsEl.appendChild(btn);
            }
          }
        }
      } catch (err) {
        if (sp.searchEpoch !== myEpoch) return;
        showToast(err.message || 'カテゴリ検索に失敗しました', true);
      } finally {
        sp.searchingCount = Math.max(0, sp.searchingCount - 1);
        syncStreamPrepControls();
      }
    });

    document.getElementById('btn-sp-tw-cat-clear')?.addEventListener('click', () => {
      sp.currentTwitchCategory = null;
      spRenderSelectedTwitchCategory();
      spUpdatePreviews();
    });

    // Batch apply / single YouTube / partial retry / TwitCasting copy
    document.getElementById('btn-sp-apply-all')?.addEventListener('click', async () => {
      const vis = core.computePlatformVisibility(sp.platforms);
      const targets = [];
      if (vis.showTwitch && document.getElementById('sp-check-twitch')?.checked) targets.push('twitch');
      if (vis.showYoutube && document.getElementById('sp-check-youtube')?.checked) targets.push('youtube');
      if (targets.length === 0) return;
      sp.lastResults = {};
      spRenderApplyResults();
      await spExecuteApply(targets);
    });

    document.getElementById('btn-sp-retry-failed')?.addEventListener('click', async () => {
      const failed = core.computeRetryTargets(sp.lastResults);
      if (failed.length === 0) return;
      await spExecuteApply(failed);
    });

    document.getElementById('btn-sp-retry-twitch')?.addEventListener('click', async () => {
      await spExecuteApply(['twitch']);
    });

    document.getElementById('btn-sp-retry-youtube')?.addEventListener('click', async () => {
      await spExecuteApply(['youtube']);
    });

    document.getElementById('btn-sp-yt-create-single')?.addEventListener('click', async () => {
      await spExecuteApply(['youtube'], { isYtSingle: true });
    });

    document.getElementById('btn-sp-yt-dup-copy')?.addEventListener('click', () => {
      const url = sp.platforms?.youtube?.last_broadcast?.watch_url || '';
      if (url) copyText(url);
    });

    document.getElementById('btn-sp-tc-copy')?.addEventListener('click', () => {
      const text = (sp.latestExpanded?.twitcasting || '').trim();
      if (!text) {
        showToast('コピーするタイトルが空です', true);
        return;
      }
      copyText(text);
    });

    bindPinnedCommentEvents();
  }

  // --- Stream Prep Board Phase 2: Pinned Comment (ST-1 / ST-2 / ST-3 / ST-4) ---
  function spReadPinnedFormDraft() {
    const core = getSpCore();
    const sp = state.streamPrep;
    const enabled = Boolean(document.getElementById('sp-pin-mode-on')?.checked);
    const text = document.getElementById('sp-pin-text')?.value ?? '';
    const autoEnabled = Boolean(document.getElementById('sp-pin-auto-enabled')?.checked);
    const delaySec = core.clampAutoPinDelaySec(document.getElementById('sp-pin-auto-delay')?.value);
    return {
      enabled,
      selected_preset_id: sp.pinnedComment.selected_preset_id || '',
      text,
      auto_pin_on_stream_start: autoEnabled,
      auto_pin_delay_sec: delaySec,
    };
  }

  function spSyncPinnedInputsFromState() {
    const sp = state.streamPrep;
    const pc = sp.pinnedComment || getSpCore().DEFAULT_PINNED_COMMENT;
    const modeOn = document.getElementById('sp-pin-mode-on');
    const modeOff = document.getElementById('sp-pin-mode-off');
    if (modeOn) modeOn.checked = pc.enabled === true;
    if (modeOff) modeOff.checked = pc.enabled !== true;
    const textEl = document.getElementById('sp-pin-text');
    if (textEl) textEl.value = pc.text || '';
    const autoEl = document.getElementById('sp-pin-auto-enabled');
    if (autoEl) autoEl.checked = pc.auto_pin_on_stream_start === true;
    const delayEl = document.getElementById('sp-pin-auto-delay');
    if (delayEl) delayEl.value = String(getSpCore().clampAutoPinDelaySec(pc.auto_pin_delay_sec));
  }

  function spRenderPinnedPresets() {
    const sp = state.streamPrep;
    const core = getSpCore();
    const listEl = document.getElementById('sp-pin-preset-list');
    const emptyEl = document.getElementById('sp-pin-preset-empty');
    const countEl = document.getElementById('sp-pin-preset-count');
    if (!listEl) return;

    listEl.innerHTML = '';
    if (countEl) countEl.textContent = `${sp.pinnedPresets.length} / ${core.MAX_PINNED_PRESETS} 件`;
    if (emptyEl) emptyEl.hidden = sp.pinnedPresets.length > 0;

    for (const preset of sp.pinnedPresets) {
      const wrap = document.createElement('div');
      wrap.className = `sp-preset-item${sp.pinnedComment.selected_preset_id === preset.id ? ' active' : ''}`;

      const selectBtn = document.createElement('button');
      selectBtn.type = 'button';
      selectBtn.className = 'sp-preset-select-btn';
      selectBtn.textContent = preset.label;
      selectBtn.title = preset.body || preset.label;
      selectBtn.addEventListener('click', () => {
        sp.pinnedComment.selected_preset_id = preset.id;
        const textEl = document.getElementById('sp-pin-text');
        if (textEl) textEl.value = preset.body || '';
        const modeOn = document.getElementById('sp-pin-mode-on');
        if (modeOn) modeOn.checked = true;
        spRenderPinnedPresets();
        spRenderPinnedCommentSection();
        spFlushPinnedAutoSave();
        showToast(`固定コメントストック「${preset.label}」を読み込みました`);
      });

      const editBtn = document.createElement('button');
      editBtn.type = 'button';
      editBtn.className = 'sp-preset-edit-btn';
      editBtn.textContent = '編集';
      editBtn.setAttribute('aria-label', `${preset.label} を編集`);
      editBtn.addEventListener('click', () => spOpenPinnedPresetEditor(preset));

      wrap.appendChild(selectBtn);
      wrap.appendChild(editBtn);
      listEl.appendChild(wrap);
    }
  }

  function spOpenPinnedPresetEditor(preset) {
    const sp = state.streamPrep;
    const editor = document.getElementById('sp-pin-preset-editor');
    const titleEl = document.getElementById('sp-pin-preset-editor-title');
    const delBtn = document.getElementById('btn-sp-pin-preset-delete');
    const msgEl = document.getElementById('sp-pin-preset-editor-msg');
    if (!editor) return;

    if (msgEl) {
      msgEl.innerHTML = '';
      msgEl.hidden = true;
    }

    if (preset) {
      sp.editingPinnedPresetId = preset.id;
      if (titleEl) titleEl.textContent = `固定コメントストックを編集: ${preset.label}`;
      document.getElementById('sp-pin-preset-label').value = preset.label || '';
      document.getElementById('sp-pin-preset-body').value = preset.body || '';
      if (delBtn) delBtn.hidden = false;
    } else {
      sp.editingPinnedPresetId = null;
      if (titleEl) titleEl.textContent = '固定コメントストックを追加';
      document.getElementById('sp-pin-preset-label').value = '';
      document.getElementById('sp-pin-preset-body').value = (document.getElementById('sp-pin-text')?.value || '').trim();
      if (delBtn) delBtn.hidden = true;
    }
    editor.hidden = false;
    syncPinnedCommentControls();
  }

  function spRenderPinnedResult() {
    const sp = state.streamPrep;
    const box = document.getElementById('sp-pin-result');
    const retryPinBtn = document.getElementById('btn-sp-pin-retry-pin');
    if (!box) return;

    const r = sp.pinLastResult;
    if (!r) {
      box.hidden = true;
      box.innerHTML = '';
    } else {
      box.hidden = false;
      box.innerHTML = '';
      box.className = `sp-result-box ${r.status === 'ok' ? 'ok' : 'err'}`;
      const strong = document.createElement('strong');
      if (r.status === 'ok') {
        strong.textContent = `✅ ${r.message || '固定コメントを送信・ピン留めしました。'}`;
      } else if (r.status === 'partial') {
        const label = r.error_label ? `[${r.error_label}] ` : '';
        strong.textContent = `⚠️ ${label}${r.message || 'チャット投稿済みですがピン留めに失敗しました。「ピン留めのみ再試行」をお試しください。'}`;
      } else {
        const label = r.error_label ? `[${r.error_label}] ` : '';
        strong.textContent = `⚠️ ${label}${r.message || '固定コメントの送信に失敗しました。'}`;
      }
      box.appendChild(strong);
      if (r.message_id) {
        const idHint = document.createElement('span');
        idHint.className = 'hint';
        idHint.textContent = `message_id: ${r.message_id}`;
        box.appendChild(idHint);
      }
    }

    if (retryPinBtn) {
      retryPinBtn.hidden = !sp.pinPartialMessageId;
    }
  }

  function spRenderPinnedDiagnostics() {
    const sp = state.streamPrep;
    const runtimeEl = document.getElementById('sp-pin-diag-runtime');
    const errEl = document.getElementById('sp-pin-diag-error');
    const listEl = document.getElementById('sp-pin-diag-list');
    if (!listEl) return;

    if (errEl) {
      errEl.hidden = !sp.pinDiagnostics.error;
      errEl.textContent = sp.pinDiagnostics.error || '';
    }

    const rt = sp.pinDiagnostics.runtime;
    if (runtimeEl) {
      if (!rt) {
        runtimeEl.textContent = sp.diagLoadingCount > 0 ? '診断ログを取得中...' : '状態未取得';
      } else {
        const parts = [
          `セッション送信済: ${rt.session_sent ? 'はい' : 'いいえ'}`,
          `待機タイマー: ${rt.pending_timer ? `あり (${rt.pending_delay_sec ?? '-'}s)` : 'なし'}`,
          `ワーカー: ${rt.worker_started ? '稼働中' : '停止'}`,
        ];
        if (rt.last_message_id) parts.push(`最終ID: ${rt.last_message_id}`);
        runtimeEl.textContent = parts.join(' / ');
      }
    }

    listEl.innerHTML = '';
    const entries = Array.isArray(sp.pinDiagnostics.entries) ? sp.pinDiagnostics.entries : [];
    if (entries.length === 0) {
      const empty = document.createElement('div');
      empty.className = 'hint';
      empty.textContent = sp.pinDiagnostics.loaded ? '診断ログはまだありません。' : '開くか「ログを再読込」を押すと表示します。';
      listEl.appendChild(empty);
      return;
    }

    const newestFirst = [...entries].reverse();
    for (const item of newestFirst) {
      const row = document.createElement('div');
      const cls = item.outcome === 'ok' ? ' ok' : (item.outcome === 'error' || item.outcome === 'partial' ? ' err' : '');
      row.className = `sp-pin-diag-row${cls}`;
      const segs = [item.ts || '-', item.trigger || '-', item.outcome || '-'];
      if (item.skipped_reason) segs.push(`skip=${item.skipped_reason}`);
      if (item.error_category) segs.push(`err=${item.error_category}`);
      if (item.http_status !== null && item.http_status !== undefined) segs.push(`http=${item.http_status}`);
      if (item.drop_reason_code) segs.push(`drop=${item.drop_reason_code}`);
      if (item.delay_sec !== null && item.delay_sec !== undefined) segs.push(`delay=${item.delay_sec}s`);
      if (item.hub_epoch !== null && item.hub_epoch !== undefined) segs.push(`epoch=${item.hub_epoch}`);
      if (item.text_len !== null && item.text_len !== undefined) segs.push(`len=${item.text_len}`);
      if (item.message_id) segs.push(`msg=${item.message_id}`);
      row.textContent = segs.join(' | ');
      listEl.appendChild(row);
    }
  }

  function spRenderPinnedCommentSection() {
    const sp = state.streamPrep;
    const core = getSpCore();
    const draft = spReadPinnedFormDraft();
    const textVal = core.validatePinnedCommentText(draft.text, { allowEmpty: true });
    const ui = core.computePinnedCommentUiState(sp.platforms, sp.pinAuth, draft);

    // 文字数カウンタとリアルタイム検証
    const charCountEl = document.getElementById('sp-pin-char-count');
    if (charCountEl) {
      charCountEl.textContent = `${textVal.length} / ${core.PINNED_COMMENT_MAX_LEN}`;
      charCountEl.className = `pill ${textVal.ok ? 'pill-muted' : 'pill-err'}`;
    }
    spRenderValidationMessages('sp-pin-msg', { errors: textVal.errors, warnings: [] });

    const disabledAutoNote = document.getElementById('sp-pin-disabled-auto-note');
    if (disabledAutoNote) disabledAutoNote.hidden = !ui.showDisabledAutoNote;

    const copyOnlyNote = document.getElementById('sp-pin-copy-only-note');
    if (copyOnlyNote) copyOnlyNote.hidden = !ui.showCopyOnlyNote;

    // Twitch エリア（Twitch 未連携時は非表示）
    const twArea = document.getElementById('sp-pin-twitch-area');
    if (twArea) twArea.hidden = !ui.showTwitchArea;

    if (ui.showTwitchArea) {
      const badge = document.getElementById('sp-pin-auth-badge');
      if (badge) {
        if (ui.authChecking || sp.pinAuthLoadingCount > 0) {
          badge.textContent = '権限確認中';
          badge.className = 'pill pill-muted';
        } else if (ui.twitchAuthorized) {
          badge.textContent = '固定コメント認可済';
          badge.className = 'pill pill-ok';
        } else if (ui.showAuthError) {
          badge.textContent = '権限確認エラー';
          badge.className = 'pill pill-warn';
        } else {
          badge.textContent = '追加権限が必要';
          badge.className = 'pill pill-warn';
        }
      }

      const authErrBox = document.getElementById('sp-pin-auth-error');
      const authErrDetail = document.getElementById('sp-pin-auth-error-detail');
      if (authErrBox) authErrBox.hidden = !ui.showAuthError;
      if (authErrDetail && ui.showAuthError) {
        authErrDetail.textContent = sp.pinAuth.error || 'Twitch API への接続に失敗しました。時間をおいて再確認してください。';
      }

      const reauthBanner = document.getElementById('sp-pin-reauth-banner');
      if (reauthBanner) reauthBanner.hidden = !ui.showReauthBanner;
    }

    spRenderPinnedResult();
    spRenderPinnedDiagnostics();
    syncPinnedCommentControls();
  }

  function syncPinnedCommentControls() {
    const sp = state.streamPrep;
    const core = getSpCore();
    const draft = spReadPinnedFormDraft();
    const textVal = core.validatePinnedCommentText(draft.text, { allowEmpty: true });
    const ui = core.computePinnedCommentUiState(sp.platforms, sp.pinAuth, draft);

    const pinSaveBusy = sp.pinSavingCount > 0;
    const pinSendBusy = sp.pinSendingCount > 0;
    const pinAuthBusy = sp.pinAuthLoadingCount > 0;
    const diagBusy = sp.diagLoadingCount > 0;

    const btnPinPresetSave = document.getElementById('btn-sp-pin-preset-save');
    if (btnPinPresetSave) btnPinPresetSave.disabled = pinSaveBusy || !sp.loaded;

    const btnPinPresetDel = document.getElementById('btn-sp-pin-preset-delete');
    if (btnPinPresetDel) btnPinPresetDel.disabled = pinSaveBusy || !sp.loaded;

    const btnPinCopy = document.getElementById('btn-sp-pin-copy');
    if (btnPinCopy) btnPinCopy.disabled = !textVal.ok || textVal.length === 0;

    const btnPinSend = document.getElementById('btn-sp-pin-send');
    if (btnPinSend) {
      btnPinSend.disabled = pinSendBusy || !sp.loaded || !ui.canManualSend || !textVal.ok || textVal.length === 0;
    }

    const btnRetryPin = document.getElementById('btn-sp-pin-retry-pin');
    if (btnRetryPin) {
      btnRetryPin.disabled = pinSendBusy || !sp.loaded || !ui.twitchAuthorized || !sp.pinPartialMessageId;
    }

    const autoCheck = document.getElementById('sp-pin-auto-enabled');
    const autoDelay = document.getElementById('sp-pin-auto-delay');
    if (autoCheck) autoCheck.disabled = !ui.canToggleAutoPin;
    if (autoDelay) autoDelay.disabled = !ui.canToggleAutoPin;

    const btnAuthRetry = document.getElementById('btn-sp-pin-auth-retry');
    const btnAuthRefresh = document.getElementById('btn-sp-pin-auth-refresh');
    if (btnAuthRetry) btnAuthRetry.disabled = pinAuthBusy;
    if (btnAuthRefresh) btnAuthRefresh.disabled = pinAuthBusy;

    const btnDiagRefresh = document.getElementById('btn-sp-pin-diag-refresh');
    if (btnDiagRefresh) btnDiagRefresh.disabled = diagBusy;
  }

  async function loadPinnedCommentAuthStatus({ forceRefresh = false } = {}) {
    const sp = state.streamPrep;
    if (!sp.platforms?.twitch?.linked) return;
    const myEpoch = ++sp.pinAuthEpoch;
    sp.pinAuthLoadingCount += 1;
    syncPinnedCommentControls();
    try {
      const url = forceRefresh
        ? '/api/stream-prep/pinned-comment/auth-status?refresh=1'
        : '/api/stream-prep/pinned-comment/auth-status';
      const data = await spApiFetch(url, { cache: 'no-store' });
      if (sp.pinAuthEpoch !== myEpoch) return;
      sp.pinAuth = {
        loaded: true,
        linked: Boolean(data.linked),
        token_valid: Boolean(data.token_valid),
        pinned_comment_authorized: Boolean(data.pinned_comment_authorized),
        missing_optional_scopes: Array.isArray(data.missing_optional_scopes) ? data.missing_optional_scopes : [],
        error_type: String(data.error_type || ''),
        error: '',
      };
      spRenderPinnedCommentSection();
    } catch (err) {
      if (sp.pinAuthEpoch !== myEpoch) return;
      sp.pinAuth = {
        loaded: true,
        linked: true,
        token_valid: false,
        pinned_comment_authorized: false,
        missing_optional_scopes: [],
        error_type: 'network_error',
        error: err.message || '固定コメント権限の確認に失敗しました。',
      };
      spRenderPinnedCommentSection();
    } finally {
      sp.pinAuthLoadingCount = Math.max(0, sp.pinAuthLoadingCount - 1);
      syncPinnedCommentControls();
    }
  }

  async function loadPinnedCommentDiagnostics() {
    const sp = state.streamPrep;
    const myEpoch = ++sp.diagEpoch;
    sp.diagLoadingCount += 1;
    syncPinnedCommentControls();
    try {
      const data = await spApiFetch('/api/stream-prep/diagnostics', { cache: 'no-store' });
      if (sp.diagEpoch !== myEpoch) return;
      sp.pinDiagnostics = {
        loaded: true,
        runtime: data.runtime || null,
        entries: Array.isArray(data.entries) ? data.entries : [],
        error: '',
      };
      spRenderPinnedDiagnostics();
    } catch (err) {
      if (sp.diagEpoch !== myEpoch) return;
      sp.pinDiagnostics = {
        ...sp.pinDiagnostics,
        loaded: true,
        error: err.message || '診断ログの取得に失敗しました。',
      };
      spRenderPinnedDiagnostics();
    } finally {
      sp.diagLoadingCount = Math.max(0, sp.diagLoadingCount - 1);
      syncPinnedCommentControls();
    }
  }

  function spSetPinnedAutoSaveStatus(text, isError = false) {
    const el = document.getElementById('sp-pin-autosave-status');
    if (!el) return;
    el.textContent = text;
    el.className = isError ? 'sp-msg-err' : 'hint';
  }

  let spPinAutoSaveScheduler = null;

  function spGetPinnedAutoSaveScheduler() {
    if (!spPinAutoSaveScheduler) {
      const core = getSpCore();
      spPinAutoSaveScheduler = core.createAutoSaveScheduler(
        () => spSavePinnedSettingsNow(),
        { debounceMs: core.PINNED_AUTOSAVE_DEBOUNCE_MS }
      );
    }
    return spPinAutoSaveScheduler;
  }

  function spCancelPinnedAutoSave() {
    if (spPinAutoSaveScheduler) spPinAutoSaveScheduler.cancel();
  }

  function spSchedulePinnedAutoSave() {
    const sp = state.streamPrep;
    if (!sp.loaded) return;
    const core = getSpCore();
    const draft = spReadPinnedFormDraft();
    const val = core.validatePinnedCommentText(draft.text, { allowEmpty: true });
    if (!val.ok) {
      spCancelPinnedAutoSave();
      spSetPinnedAutoSaveStatus('入力エラーのため自動保存を保留中', true);
      return;
    }
    spSetPinnedAutoSaveStatus('保存待ち...');
    spGetPinnedAutoSaveScheduler().schedule();
  }

  function spFlushPinnedAutoSave() {
    const sp = state.streamPrep;
    if (!sp.loaded) return Promise.resolve(false);
    return spGetPinnedAutoSaveScheduler().flushNow();
  }

  async function spSavePinnedSettingsNow() {
    const sp = state.streamPrep;
    if (!sp.loaded) return false;
    const core = getSpCore();
    const draft = spReadPinnedFormDraft();
    const val = core.validatePinnedCommentText(draft.text, { allowEmpty: true });
    if (!val.ok) {
      spSetPinnedAutoSaveStatus('入力エラーのため自動保存を保留中', true);
      return false;
    }
    return spSavePinnedConfigAtomic(
      {
        pinned_comment: {
          enabled: draft.enabled,
          selected_preset_id: draft.selected_preset_id,
          text: val.text,
          auto_pin_on_stream_start: draft.auto_pin_on_stream_start,
          auto_pin_delay_sec: draft.auto_pin_delay_sec,
        },
      },
      '',
      { preserveInputs: true, isAutoSave: true }
    );
  }

  async function spSavePinnedConfigAtomic(payload, successMsg, options) {
    const sp = state.streamPrep;
    const core = getSpCore();
    const opts = options && typeof options === 'object' ? options : {};
    const preserveInputs = Boolean(opts.preserveInputs);
    const isAutoSave = Boolean(opts.isAutoSave);
    const myEpoch = ++sp.pinSaveEpoch;
    sp.pinSavingCount += 1;
    if (isAutoSave) spSetPinnedAutoSaveStatus('自動保存中...');
    syncPinnedCommentControls();
    try {
      const data = await spApiFetch('/api/stream-prep/config', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      if (sp.pinSaveEpoch !== myEpoch) return false;
      if (data.config) {
        sp.pinnedPresets = Array.isArray(data.config.pinned_comment_presets)
          ? data.config.pinned_comment_presets
          : sp.pinnedPresets;
        sp.pinnedComment = {
          ...core.DEFAULT_PINNED_COMMENT,
          ...(data.config.pinned_comment || sp.pinnedComment),
        };
      }
      // ST-2: 保存成功で破損復帰警告をクリア
      sp.corruptRecovered = false;
      sp.corruptMessage = '';
      const corruptBanner = document.getElementById('sp-corrupt-banner');
      if (corruptBanner) corruptBanner.hidden = true;

      if (payload && Object.prototype.hasOwnProperty.call(payload, 'pinned_comment') && !preserveInputs) {
        spSyncPinnedInputsFromState();
      }
      spRenderPinnedPresets();
      spRenderPinnedCommentSection();
      if (isAutoSave) spSetPinnedAutoSaveStatus('自動保存しました');
      if (successMsg) showToast(successMsg);
      return true;
    } catch (err) {
      if (sp.pinSaveEpoch !== myEpoch) return false;
      if (isAutoSave) spSetPinnedAutoSaveStatus('自動保存に失敗しました', true);
      showToast(err.message || '固定コメント設定の保存に失敗しました', true);
      return false;
    } finally {
      sp.pinSavingCount = Math.max(0, sp.pinSavingCount - 1);
      syncPinnedCommentControls();
    }
  }

  async function spExecutePinnedSend(payload) {
    const sp = state.streamPrep;
    const myEpoch = ++sp.pinSendEpoch;
    sp.pinSendingCount += 1;
    syncPinnedCommentControls();
    try {
      const data = await spApiFetch('/api/stream-prep/pinned-comment/send', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      if (sp.pinSendEpoch !== myEpoch) return;
      sp.pinLastResult = data;
      if (data.status === 'ok') {
        sp.pinPartialMessageId = '';
        showToast(data.message || '固定コメントをピン留めしました');
      } else if (data.status === 'partial' && data.message_id) {
        sp.pinPartialMessageId = String(data.message_id);
        showToast('投稿済みですがピン留めに失敗しました。「ピン留めのみ再試行」を試してください', true);
      } else {
        if (data.mode === 'pin_only' && data.message_id) {
          sp.pinPartialMessageId = String(data.message_id);
        }
        if (data.error_category === 'insufficient_scope' || data.needs_reauth) {
          loadPinnedCommentAuthStatus({ forceRefresh: true });
        }
        showToast(data.message || '固定コメントの送信に失敗しました', true);
      }
      spRenderPinnedCommentSection();
      if (document.getElementById('sp-pin-diag-details')?.open) {
        loadPinnedCommentDiagnostics();
      }
    } catch (err) {
      if (sp.pinSendEpoch !== myEpoch) return;
      sp.pinLastResult = {
        status: 'error',
        error_label: '通信エラー',
        message: err.message || '固定コメント送信リクエストに失敗しました。',
      };
      spRenderPinnedCommentSection();
      showToast(err.message || '固定コメントの送信に失敗しました', true);
    } finally {
      sp.pinSendingCount = Math.max(0, sp.pinSendingCount - 1);
      syncPinnedCommentControls();
    }
  }

  function bindPinnedCommentEvents() {
    const sp = state.streamPrep;
    const core = getSpCore();

    for (const id of ['sp-pin-mode-off', 'sp-pin-mode-on', 'sp-pin-text', 'sp-pin-auto-enabled', 'sp-pin-auto-delay']) {
      document.getElementById(id)?.addEventListener('input', spRenderPinnedCommentSection);
      document.getElementById(id)?.addEventListener('change', spRenderPinnedCommentSection);
    }

    for (const id of ['sp-pin-mode-off', 'sp-pin-mode-on', 'sp-pin-auto-enabled']) {
      document.getElementById(id)?.addEventListener('change', () => {
        spFlushPinnedAutoSave();
      });
    }

    for (const id of ['sp-pin-text', 'sp-pin-auto-delay']) {
      document.getElementById(id)?.addEventListener('input', spSchedulePinnedAutoSave);
      document.getElementById(id)?.addEventListener('change', () => {
        spFlushPinnedAutoSave();
      });
    }

    document.getElementById('btn-sp-pin-preset-new')?.addEventListener('click', () => spOpenPinnedPresetEditor(null));
    document.getElementById('btn-sp-pin-preset-cancel')?.addEventListener('click', () => {
      const editor = document.getElementById('sp-pin-preset-editor');
      if (editor) editor.hidden = true;
    });

    document.getElementById('btn-sp-pin-preset-save')?.addEventListener('click', async () => {
      const label = (document.getElementById('sp-pin-preset-label')?.value || '').trim();
      const rawBody = document.getElementById('sp-pin-preset-body')?.value ?? '';
      const bodyVal = core.validatePinnedCommentText(rawBody, { allowEmpty: false });
      const errs = [];
      if (!label) errs.push('ストック名を入力してください。');
      if (/[\x00-\x1f\x7f]/.test(document.getElementById('sp-pin-preset-label')?.value || '')) {
        errs.push('ストック名に改行や制御文字は使用できません。');
      }
      errs.push(...bodyVal.errors);
      spRenderValidationMessages('sp-pin-preset-editor-msg', { errors: errs, warnings: [] });
      if (errs.length > 0) {
        showToast(errs[0], true);
        return;
      }

      const nextPreset = {
        id: sp.editingPinnedPresetId || core.generatePinnedPresetId(sp.pinnedPresets.map((p) => p.id)),
        label,
        body: bodyVal.text,
      };
      const nextPresets = sp.editingPinnedPresetId
        ? sp.pinnedPresets.map((p) => (p.id === sp.editingPinnedPresetId ? nextPreset : p))
        : [...sp.pinnedPresets, nextPreset];
      const ok = await spSavePinnedConfigAtomic({ pinned_comment_presets: nextPresets }, '固定コメントストックを保存しました');
      if (ok) {
        const editor = document.getElementById('sp-pin-preset-editor');
        if (editor) editor.hidden = true;
      }
    });

    document.getElementById('btn-sp-pin-preset-delete')?.addEventListener('click', async () => {
      if (!sp.editingPinnedPresetId) return;
      const deletingId = sp.editingPinnedPresetId;
      const nextPresets = sp.pinnedPresets.filter((p) => p.id !== deletingId);
      const payload = { pinned_comment_presets: nextPresets };
      if (sp.pinnedComment.selected_preset_id === deletingId) {
        spCancelPinnedAutoSave();
        payload.pinned_comment = { selected_preset_id: '' };
      }
      const ok = await spSavePinnedConfigAtomic(payload, '固定コメントストックを削除しました');
      if (ok) {
        sp.editingPinnedPresetId = null;
        const editor = document.getElementById('sp-pin-preset-editor');
        if (editor) editor.hidden = true;
      }
    });

    document.getElementById('btn-sp-pin-copy')?.addEventListener('click', () => {
      const raw = document.getElementById('sp-pin-text')?.value ?? '';
      const val = core.validatePinnedCommentText(raw, { allowEmpty: false });
      if (!val.ok) {
        showToast(val.errors[0] || 'コピーする本文が空または不正です', true);
        return;
      }
      copyText(val.text);
    });

    document.getElementById('btn-sp-pin-reauth')?.addEventListener('click', () => {
      window.open('/api/twitch/auth', '_blank', 'noopener');
    });

    document.getElementById('btn-sp-pin-auth-retry')?.addEventListener('click', () => {
      loadPinnedCommentAuthStatus({ forceRefresh: true });
    });

    document.getElementById('btn-sp-pin-auth-refresh')?.addEventListener('click', () => {
      loadPinnedCommentAuthStatus({ forceRefresh: true });
    });

    document.getElementById('btn-sp-pin-send')?.addEventListener('click', async () => {
      const draft = spReadPinnedFormDraft();
      if (!draft.enabled) {
        showToast('「今回の配信で使う」を選択してから送信してください', true);
        return;
      }
      const val = core.validatePinnedCommentText(draft.text, { allowEmpty: false });
      if (!val.ok) {
        showToast(val.errors[0] || '固定コメント本文を確認してください', true);
        return;
      }
      await spExecutePinnedSend({ mode: 'send_and_pin', text: val.text });
    });

    document.getElementById('btn-sp-pin-retry-pin')?.addEventListener('click', async () => {
      if (!sp.pinPartialMessageId) return;
      await spExecutePinnedSend({ mode: 'pin_only', message_id: sp.pinPartialMessageId });
    });

    document.getElementById('btn-sp-pin-diag-refresh')?.addEventListener('click', () => {
      loadPinnedCommentDiagnostics();
    });

    document.getElementById('sp-pin-diag-details')?.addEventListener('toggle', (ev) => {
      if (ev.target && ev.target.open) {
        loadPinnedCommentDiagnostics();
      }
    });
  }

  bindEvents();
  loadInitialConfig();
})();
