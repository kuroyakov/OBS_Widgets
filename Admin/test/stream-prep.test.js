'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const core = require('../js/stream-prep-core.js');

const ADMIN_JS_PATH = path.join(__dirname, '..', 'js', 'admin.js');

test('expandTemplate performs single-pass substitution and preserves unknown placeholders', () => {
  const ctx = {
    title: 'テスト {date} {category}',
    category: 'スプラ3 {end_time}',
    end_time: '23:00',
    date: '2026/12/23',
  };
  const out = core.expandTemplate('【{category}】{title} ({end_time}) {date} {unknown}', ctx);
  assert.equal(out, '【スプラ3 {end_time}】テスト {date} {category} (23:00) 2026/12/23 {unknown}');
});

test('resolveCategoryText follows category_label -> twitch -> youtube -> empty priority', () => {
  const ytCats = [{ id: '20', title: 'ゲーム' }, { id: '10', title: '音楽' }];
  assert.equal(core.resolveCategoryText('スプラトゥーン3', 'Splatoon 3', '20', ytCats), 'スプラトゥーン3');
  assert.equal(core.resolveCategoryText('', 'Splatoon 3', '20', ytCats), 'Splatoon 3');
  assert.equal(core.resolveCategoryText('', '', '20', ytCats), 'ゲーム');
  assert.equal(core.resolveCategoryText('', '', '999', ytCats), '');
  assert.equal(core.resolveCategoryText('', '', '', ytCats), '');
});

test('validateExpandedTitle checks Twitch 140, YouTube 100 and < >, end_time warning', () => {
  assert.equal(core.validateExpandedTitle('twitch', 'a'.repeat(140)).ok, true);
  assert.equal(core.validateExpandedTitle('twitch', 'a'.repeat(141)).ok, false);

  assert.equal(core.validateExpandedTitle('youtube', 'あ'.repeat(100)).ok, true);
  assert.equal(core.validateExpandedTitle('youtube', 'あ'.repeat(101)).ok, false);
  assert.equal(core.validateExpandedTitle('youtube', '配信 <テスト>').ok, false);
  assert.equal(core.validateExpandedTitle('youtube', '配信 > テスト').ok, false);

  const warnRes = core.validateExpandedTitle('twitch', '雑談（）', {
    template: '{title}（{end_time}）',
    endTime: '',
  });
  assert.equal(warnRes.ok, true);
  assert.equal(warnRes.warnings.length, 1);

  assert.equal(core.validateExpandedTitle('twitcasting', 'a'.repeat(200)).ok, true);
  assert.equal(core.validateExpandedTitle('twitcasting', 'a\nb').ok, false);
});

test('computePlatformVisibility covers all 7 linked combinations plus 0 linked', () => {
  for (const tw of [false, true]) {
    for (const yt of [false, true]) {
      for (const tc of [false, true]) {
        const vis = core.computePlatformVisibility({
          twitch: { linked: tw },
          youtube: { linked: yt },
          twitcasting: { linked: tc },
        });
        assert.equal(vis.showTwitch, tw);
        assert.equal(vis.showYoutube, yt);
        assert.equal(vis.showTwitcasting, tc);
        const count = Number(tw) + Number(yt) + Number(tc);
        assert.equal(vis.linkedPlatforms.length, count);
        assert.equal(vis.unlinkedPlatforms.length, 3 - count);
        assert.equal(vis.showZeroLinkedBanner, count === 0);
        assert.equal(vis.showUnlinkedNotice, count > 0 && count < 3);
        assert.equal(vis.hasApiTargets, tw || yt);
      }
    }
  }
});

test('computeRetryTargets returns only failed platforms', () => {
  const retry = core.computeRetryTargets({
    twitch: { status: 'ok' },
    youtube: { status: 'error', error_category: 'quota_exceeded' },
    twitcasting: { status: 'skipped', copy_only: true },
  });
  assert.deepEqual(retry, ['youtube']);
  assert.deepEqual(core.computeRetryTargets({ twitch: { status: 'ok' } }), []);
});

test('generatePresetId avoids collisions', () => {
  const id1 = core.generatePresetId([]);
  assert.match(id1, /^preset_[a-z0-9_]+$/);
  const id2 = core.generatePresetId([id1]);
  assert.notEqual(id2, id1);
});

test('admin.js regression (PR #220 R1): all applyEpoch-sharing buttons disable on both applyBusy and ytSingleBusy', () => {
  const src = fs.readFileSync(ADMIN_JS_PATH, 'utf8');
  const start = src.indexOf('function syncStreamPrepControls()');
  const end = src.indexOf('function spSyncTemplateInputsFromState()');
  assert.ok(start !== -1 && end > start, 'syncStreamPrepControls block not found');
  const body = src.slice(start, end);

  for (const varName of ['btnApplyAll', 'btnRetryFailed', 'btnRetryTw', 'btnRetryYt', 'btnYtSingle']) {
    const match = body.match(new RegExp(`${varName}\\.disabled\\s*=\\s*([^;]+);`));
    assert.ok(match, `${varName}.disabled assignment not found`);
    const expr = match[1];
    assert.match(expr, /\bapplyBusy\b/, `${varName}.disabled must include applyBusy`);
    assert.match(expr, /\bytSingleBusy\b/, `${varName}.disabled must include ytSingleBusy`);
  }
});

test('admin.js regression (PR #220 R1): OAuth BroadcastChannel handlers respect initialized flag and sync template inputs', () => {
  const src = fs.readFileSync(ADMIN_JS_PATH, 'utf8');

  for (const channel of [
    'obs_widgets_youtube_auth_v1',
    'obs_widgets_twitch_auth_v1',
    'obs_widgets_twitcasting_auth_v1',
  ]) {
    const idx = src.indexOf(`new BroadcastChannel('${channel}')`);
    assert.ok(idx !== -1, `BroadcastChannel ${channel} not found`);
    const block = src.slice(idx, idx + 450);
    assert.match(
      block,
      /loadStreamPrepState\(\{\s*preserveInputs:\s*state\.streamPrep\.initialized\s*\}\)/,
      `${channel} must pass preserveInputs: state.streamPrep.initialized`
    );
    assert.doesNotMatch(
      block,
      /loadStreamPrepState\(\{\s*preserveInputs:\s*true\s*\}\)/,
      `${channel} must not hardcode preserveInputs: true`
    );
  }

  // spSyncTemplateInputsFromState syncs both sp-tpl-* and sp-zero-tpl-*
  const syncStart = src.indexOf('function spSyncTemplateInputsFromState()');
  const syncEnd = src.indexOf('async function loadStreamPrepState(');
  assert.ok(syncStart !== -1 && syncEnd > syncStart, 'spSyncTemplateInputsFromState block not found');
  const syncBody = src.slice(syncStart, syncEnd);
  assert.match(syncBody, /sp-tpl-\$\{plat\}/);
  assert.match(syncBody, /sp-zero-tpl-\$\{plat\}/);

  // loadStreamPrepState calls spSyncTemplateInputsFromState on !preserveInputs || zeroModeChanged
  const loadStart = src.indexOf('async function loadStreamPrepState(');
  const loadEnd = src.indexOf('async function spSaveConfigAtomic(');
  assert.ok(loadStart !== -1 && loadEnd > loadStart, 'loadStreamPrepState block not found');
  const loadBody = src.slice(loadStart, loadEnd);
  assert.match(loadBody, /if\s*\(\s*!preserveInputs\s*\|\|\s*zeroModeChanged\s*\)\s*\{\s*spSyncTemplateInputsFromState\(\);/);

  // spSaveConfigAtomic calls spSyncTemplateInputsFromState when templates are saved
  const saveStart = src.indexOf('async function spSaveConfigAtomic(');
  const saveEnd = src.indexOf('async function spExecuteApply(');
  assert.ok(saveStart !== -1 && saveEnd > saveStart, 'spSaveConfigAtomic block not found');
  const saveBody = src.slice(saveStart, saveEnd);
  assert.match(saveBody, /hasOwnProperty\.call\(payload,\s*'templates'\)/);
  assert.match(saveBody, /spSyncTemplateInputsFromState\(\);/);
});

test('admin regression (PR #220 Gate 3): TwitCasting settings link uses user_id and falls back to root URL', () => {
  const htmlPath = path.join(__dirname, '..', 'index.html');
  const html = fs.readFileSync(htmlPath, 'utf8');
  assert.match(html, /id="sp-twitcasting-settings-link"[^>]*href="https:\/\/twitcasting\.tv\/"/);
  assert.doesNotMatch(html, /href="https:\/\/twitcasting\.tv\/broadcastertool\.php"/);

  const src = fs.readFileSync(ADMIN_JS_PATH, 'utf8');
  const start = src.indexOf('function spRenderPlatformVisibility()');
  const end = src.indexOf('function spSyncTemplateInputsFromState()');
  assert.ok(start !== -1 && end > start, 'spRenderPlatformVisibility block not found');
  const body = src.slice(start, end);
  assert.match(body, /getElementById\('sp-twitcasting-settings-link'\)/);
  assert.match(body, /sp\.platforms\?\.twitcasting\?\.user_id/);
  assert.match(body, /https:\/\/twitcasting\.tv\/\$\{encodeURIComponent\(tcUserId\)\}\/broadcastertool/);
  assert.match(body, /'https:\/\/twitcasting\.tv\/'/);
});

test('admin.js regression (PR #220 Gate 3): preset Twitch category button shows toast when unset', () => {
  const src = fs.readFileSync(ADMIN_JS_PATH, 'utf8');
  const idx = src.indexOf("getElementById('btn-sp-preset-use-current-tw')");
  assert.ok(idx !== -1, 'btn-sp-preset-use-current-tw handler not found');
  const block = src.slice(idx, idx + 350);
  assert.match(block, /if\s*\(\s*!sp\.currentTwitchCategory\s*\)/);
  assert.match(block, /showToast\('先に共通フォームでTwitchカテゴリを選択してください',\s*true\)/);
});

// --- Phase 2: Pinned Comment unit & regression tests ---
test('validatePinnedCommentText enforces 500 char limit, plain text, and rejects newlines/control chars', () => {
  assert.equal(core.validatePinnedCommentText('a'.repeat(500)).ok, true);
  assert.equal(core.validatePinnedCommentText('a'.repeat(501)).ok, false);
  assert.equal(core.validatePinnedCommentText('初見歓迎 {title} {date}').text, '初見歓迎 {title} {date}');
  assert.equal(core.validatePinnedCommentText('line1\nline2').ok, false);
  assert.equal(core.validatePinnedCommentText('trailing\n').ok, false);
  assert.equal(core.validatePinnedCommentText('cr\rtest').ok, false);
  assert.equal(core.validatePinnedCommentText('tab\ttest').ok, false);
  assert.equal(core.validatePinnedCommentText('', { allowEmpty: true }).ok, true);
  assert.equal(core.validatePinnedCommentText('   ', { allowEmpty: false }).ok, false);
});

test('clampAutoPinDelaySec clamps 0..60 and falls back to 5 for invalid inputs', () => {
  assert.equal(core.clampAutoPinDelaySec(0), 0);
  assert.equal(core.clampAutoPinDelaySec(5), 5);
  assert.equal(core.clampAutoPinDelaySec(60), 60);
  assert.equal(core.clampAutoPinDelaySec(-5), 0);
  assert.equal(core.clampAutoPinDelaySec(120), 60);
  assert.equal(core.clampAutoPinDelaySec('15'), 15);
  assert.equal(core.clampAutoPinDelaySec(true), 5);
  assert.equal(core.clampAutoPinDelaySec(false), 5);
  assert.equal(core.clampAutoPinDelaySec(''), 5);
  assert.equal(core.clampAutoPinDelaySec('abc'), 5);
});

test('computePinnedCommentUiState covers all 7 linked combinations + 0 linked and auth/disabled states', () => {
  const authorizedAuth = {
    loaded: true,
    linked: true,
    token_valid: true,
    pinned_comment_authorized: true,
    missing_optional_scopes: [],
    error_type: '',
    error: '',
  };
  const missingScopeAuth = {
    loaded: true,
    linked: true,
    token_valid: true,
    pinned_comment_authorized: false,
    missing_optional_scopes: ['user:write:chat', 'moderator:manage:chat_messages'],
    error_type: '',
    error: '',
  };
  const transientErrAuth = {
    loaded: true,
    linked: true,
    token_valid: false,
    pinned_comment_authorized: false,
    missing_optional_scopes: [],
    error_type: 'network_error',
    error: '',
  };

  for (const tw of [false, true]) {
    for (const yt of [false, true]) {
      for (const tc of [false, true]) {
        const platforms = {
          twitch: { linked: tw },
          youtube: { linked: yt },
          twitcasting: { linked: tc },
        };
        const ui = core.computePinnedCommentUiState(platforms, authorizedAuth, {
          enabled: true,
          auto_pin_on_stream_start: true,
        });
        assert.equal(ui.showTwitchArea, tw);
        assert.equal(ui.showCopyOnlyNote, yt || tc);
        assert.equal(ui.canManualSend, tw);
        assert.equal(ui.canToggleAutoPin, tw);
        assert.equal(ui.showReauthBanner, false);
      }
    }
  }

  // Twitch linked + missing optional scopes -> reauth banner shown, send & auto-pin disabled
  const reauthUi = core.computePinnedCommentUiState(
    { twitch: { linked: true } },
    missingScopeAuth,
    { enabled: true, auto_pin_on_stream_start: false }
  );
  assert.equal(reauthUi.showTwitchArea, true);
  assert.equal(reauthUi.showReauthBanner, true);
  assert.equal(reauthUi.canManualSend, false);
  assert.equal(reauthUi.canToggleAutoPin, false);

  // Twitch linked + transient error -> auth error shown instead of permanent reauth banner
  const errUi = core.computePinnedCommentUiState(
    { twitch: { linked: true } },
    transientErrAuth,
    { enabled: true, auto_pin_on_stream_start: false }
  );
  assert.equal(errUi.showAuthError, true);
  assert.equal(errUi.showReauthBanner, false);
  assert.equal(errUi.canManualSend, false);

  // Twitch linked + authorized + enabled=false ("付けない") + auto_pin=true
  const offUi = core.computePinnedCommentUiState(
    { twitch: { linked: true } },
    authorizedAuth,
    { enabled: false, auto_pin_on_stream_start: true }
  );
  assert.equal(offUi.canManualSend, false);
  assert.equal(offUi.canToggleAutoPin, true);
  assert.equal(offUi.showDisabledAutoNote, true);
});

test('generatePinnedPresetId avoids collisions', () => {
  const id1 = core.generatePinnedPresetId([]);
  assert.match(id1, /^pin_[a-z0-9_]+$/);
  const id2 = core.generatePinnedPresetId([id1]);
  assert.notEqual(id2, id1);
});

test('Phase 2 UI wiring: admin.js uses isolated epochs/counters (ST-3) and index.html has pinned card', () => {
  const htmlPath = path.join(__dirname, '..', 'index.html');
  const html = fs.readFileSync(htmlPath, 'utf8');
  for (const id of [
    'sp-pinned-card',
    'sp-pin-mode-off',
    'sp-pin-mode-on',
    'sp-pin-preset-list',
    'sp-pin-text',
    'btn-sp-pin-copy',
    'sp-pin-autosave-status',
    'sp-pin-twitch-area',
    'sp-pin-reauth-banner',
    'btn-sp-pin-reauth',
    'btn-sp-pin-send',
    'btn-sp-pin-retry-pin',
    'sp-pin-auto-enabled',
    'sp-pin-auto-delay',
    'sp-pin-diag-details',
  ]) {
    assert.match(html, new RegExp(`id="${id}"`), `Missing #${id} in Admin/index.html`);
  }

  const src = fs.readFileSync(ADMIN_JS_PATH, 'utf8');
  for (const sym of [
    'pinSaveEpoch',
    'pinSendEpoch',
    'pinAuthEpoch',
    'diagEpoch',
    'pinSavingCount',
    'pinSendingCount',
    'pinAuthLoadingCount',
    'diagLoadingCount',
  ]) {
    assert.ok(src.includes(sym), `Missing ST-3 symbol ${sym} in Admin/js/admin.js`);
  }
});

test('createAutoSaveScheduler debounces rapid schedule calls and supports flushNow/cancel', () => {
  const timers = new Map();
  let nextId = 1;
  const calls = [];
  const scheduler = core.createAutoSaveScheduler((v) => calls.push(v), {
    debounceMs: 500,
    setTimer(fn, ms) {
      assert.equal(ms, 500);
      const id = nextId++;
      timers.set(id, fn);
      return id;
    },
    clearTimer(id) {
      timers.delete(id);
    },
  });

  assert.equal(scheduler.isPending(), false);
  scheduler.schedule('first');
  assert.equal(scheduler.isPending(), true);
  assert.equal(timers.size, 1);

  scheduler.schedule('second');
  assert.equal(timers.size, 1);
  assert.deepEqual(calls, []);

  // Trigger the single remaining debounced timer
  const [onlyFn] = timers.values();
  timers.clear();
  onlyFn();
  assert.equal(scheduler.isPending(), false);
  assert.deepEqual(calls, ['second']);

  // flushNow cancels pending timer and executes immediately
  scheduler.schedule('pending');
  assert.equal(timers.size, 1);
  scheduler.flushNow('immediate');
  assert.equal(timers.size, 0);
  assert.equal(scheduler.isPending(), false);
  assert.deepEqual(calls, ['second', 'immediate']);

  // cancel prevents scheduled callback from running
  scheduler.schedule('cancelled');
  assert.equal(timers.size, 1);
  scheduler.cancel();
  assert.equal(timers.size, 0);
  assert.equal(scheduler.isPending(), false);
  assert.deepEqual(calls, ['second', 'immediate']);
});

test('Phase 2 Gate 3 regression: save settings button removed and auto-save wired without clobbering inputs', () => {
  const htmlPath = path.join(__dirname, '..', 'index.html');
  const html = fs.readFileSync(htmlPath, 'utf8');

  assert.doesNotMatch(html, /id="btn-sp-pin-save-settings"/);
  assert.doesNotMatch(html, /設定変更後は「固定コメント設定を保存」を押してください/);
  assert.match(html, /id="sp-pin-autosave-status"/);
  assert.match(html, /設定変更は自動で保存されます/);
  assert.match(html, /id="btn-sp-pin-preset-save"/);
  assert.match(html, /id="btn-sp-pin-preset-delete"/);

  const src = fs.readFileSync(ADMIN_JS_PATH, 'utf8');
  assert.doesNotMatch(src, /btn-sp-pin-save-settings/);
  assert.match(src, /createAutoSaveScheduler\(/);
  assert.match(src, /preserveInputs:\s*true,\s*isAutoSave:\s*true/);
  assert.match(src, /hasOwnProperty\.call\(payload,\s*'pinned_comment'\)\s*&&\s*!preserveInputs/);

  // auto-save listeners for immediate controls and debounced text/delay controls
  const bindStart = src.indexOf('function bindPinnedCommentEvents()');
  const bindEnd = src.indexOf('bindEvents();', bindStart);
  assert.ok(bindStart !== -1 && bindEnd > bindStart, 'bindPinnedCommentEvents block not found');
  const bindBody = src.slice(bindStart, bindEnd);
  assert.match(bindBody, /\['sp-pin-mode-off',\s*'sp-pin-mode-on',\s*'sp-pin-auto-enabled'\]/);
  assert.match(bindBody, /addEventListener\('change',\s*\(\)\s*=>\s*\{\s*spFlushPinnedAutoSave\(\);/);
  assert.match(bindBody, /\['sp-pin-text',\s*'sp-pin-auto-delay'\]/);
  assert.match(bindBody, /addEventListener\('input',\s*spSchedulePinnedAutoSave\)/);

  // auto-pin controls must not be disabled during background auto-save
  const syncStart = src.indexOf('function syncPinnedCommentControls()');
  const syncEnd = src.indexOf('async function loadPinnedCommentAuthStatus(', syncStart);
  assert.ok(syncStart !== -1 && syncEnd > syncStart, 'syncPinnedCommentControls block not found');
  const syncBody = src.slice(syncStart, syncEnd);
  assert.match(syncBody, /autoCheck\.disabled\s*=\s*!ui\.canToggleAutoPin;/);
  assert.match(syncBody, /autoDelay\.disabled\s*=\s*!ui\.canToggleAutoPin;/);
});
