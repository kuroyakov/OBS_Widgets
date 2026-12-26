'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const dmCore = require('../js/data-migration-core.js');

const ADMIN_HTML_PATH = path.join(__dirname, '..', 'index.html');
const ADMIN_JS_PATH = path.join(__dirname, '..', 'js', 'admin.js');

test('formatVersionBadge formats strict ASCII X.Y.Z versions and rejects malformed strings', () => {
  assert.equal(dmCore.formatVersionBadge('1.3.1'), 'v1.3.1');
  assert.equal(dmCore.formatVersionBadge(' 0.0.0 '), 'v0.0.0');
  assert.equal(dmCore.formatVersionBadge('v1.3.1'), '');
  assert.equal(dmCore.formatVersionBadge('1.3'), '');
  assert.equal(dmCore.formatVersionBadge('１.３.１'), '');
  assert.equal(dmCore.formatVersionBadge(null), '');
  assert.equal(dmCore.formatVersionBadge(131), '');
});

test('computeSelfUpdateModeBadge distinguishes dev (.git), source, and packaged modes', () => {
  const devBadge = dmCore.computeSelfUpdateModeBadge({
    install_mode: 'dev',
    self_update_supported: false,
    self_update_disabled_reason: 'dev_git_worktree',
  });
  assert.equal(devBadge.visible, true);
  assert.equal(devBadge.text, '開発環境: 自己更新無効');
  assert.match(devBadge.detail, /開発環境のため自己更新は無効/);

  const srcBadge = dmCore.computeSelfUpdateModeBadge({
    install_mode: 'source',
    self_update_supported: false,
    self_update_disabled_reason: 'not_packaged_build',
  });
  assert.equal(srcBadge.visible, true);
  assert.equal(srcBadge.text, 'ソース実行: 自己更新無効');

  const pkgBadge = dmCore.computeSelfUpdateModeBadge({
    install_mode: 'package',
    self_update_supported: true,
    self_update_disabled_reason: '',
  });
  assert.equal(pkgBadge.visible, false);
  assert.equal(pkgBadge.text, '');
});

test('validateManualSourcePathInput checks control chars before trim, traversal, and absolute paths (T3)', () => {
  assert.equal(dmCore.validateManualSourcePathInput('C:\\OBS_Widgets_old\\data').ok, true);
  assert.equal(dmCore.validateManualSourcePathInput('/opt/obs_widgets_old/data').ok, true);
  assert.equal(dmCore.validateManualSourcePathInput('~/OBS_Widgets/data').ok, true);

  assert.equal(dmCore.validateManualSourcePathInput('').ok, false);
  assert.equal(dmCore.validateManualSourcePathInput('   ').ok, false);
  assert.equal(dmCore.validateManualSourcePathInput('/opt/obs_widgets_old/data\n').ok, false);
  assert.equal(dmCore.validateManualSourcePathInput('/opt/obs_widgets_old/data\x00').ok, false);
  assert.equal(dmCore.validateManualSourcePathInput('relative/data').ok, false);
  assert.equal(dmCore.validateManualSourcePathInput('C:relative\\data').ok, false);
  assert.equal(dmCore.validateManualSourcePathInput('/opt/obs_widgets_old/../other/data').ok, false);
  assert.equal(dmCore.validateManualSourcePathInput('C:\\OBS\\..\\secret\\data').ok, false);
  assert.equal(dmCore.validateManualSourcePathInput('/' + 'a'.repeat(1025)).ok, false);
});

test('formatCandidateSummaryItems includes all required data categories without secrets', () => {
  const chips = dmCore.formatCandidateSummaryItems({
    has_twitch_config: true,
    has_credentials: true,
    has_pngtuber_config: true,
    pngtuber_image_count: 4,
    has_stream_prep: true,
    has_youtube_integration: true,
    has_tls_certs: true,
    has_voice_command: true,
    has_comment_viewer_users: true,
    log_file_count: 3,
  });
  assert.ok(chips.includes('基本設定: あり'));
  assert.ok(chips.includes('認証情報: 含む'));
  assert.ok(chips.includes('PNGアバター画像: 4 枚'));
  assert.ok(chips.includes('配信準備設定: あり'));
  assert.ok(chips.includes('YouTube連携: あり'));
  assert.ok(chips.includes('TLS証明書: あり'));
  assert.ok(chips.includes('音声コマンド設定: あり'));
  assert.ok(chips.includes('リスナー台帳: あり'));
  assert.ok(chips.includes('ログ: 3 件'));
});

test('computeDataMigrationUiState enforces default unselected, corrupt block, 409 block, and separated counters (ST-1/2/3)', () => {
  const candGood = { path: '/old/v1.3.1/data', config_corrupt: false, already_migrated: false };
  const candCorrupt = { path: '/old/corrupt/data', config_corrupt: true, already_migrated: false };

  // 1. Default unselected -> canImport is false (no silent or accidental default import)
  const uiUnselected = dmCore.computeDataMigrationUiState({
    candidates: [candGood, candCorrupt],
    selectedPath: '',
    loadingCount: 0,
    previewingCount: 0,
    importingCount: 0,
  });
  assert.equal(uiUnselected.canImport, false);
  assert.equal(uiUnselected.canRefresh, true);
  assert.equal(uiUnselected.canPreview, true);

  // 2. Explicit selection of valid candidate -> canImport is true
  const uiSelected = dmCore.computeDataMigrationUiState({
    candidates: [candGood, candCorrupt],
    selectedPath: '/old/v1.3.1/data',
  });
  assert.equal(uiSelected.canImport, true);

  // 3. Corrupt candidate selected -> canImport is false, refresh remains enabled (ST-2)
  const uiCorrupt = dmCore.computeDataMigrationUiState({
    candidates: [candGood, candCorrupt],
    selectedPath: '/old/corrupt/data',
  });
  assert.equal(uiCorrupt.canImport, false);
  assert.equal(uiCorrupt.canRefresh, true);

  // 4. previewingCount > 0 disables only preview button, NOT refresh or import (ST-3 counter separation)
  const uiPreviewing = dmCore.computeDataMigrationUiState({
    candidates: [candGood],
    selectedPath: '/old/v1.3.1/data',
    previewingCount: 1,
    loadingCount: 0,
    importingCount: 0,
  });
  assert.equal(uiPreviewing.canPreview, false);
  assert.equal(uiPreviewing.canRefresh, true);
  assert.equal(uiPreviewing.canImport, true);

  // 5. targetHasExistingData -> canImport and canSelectCandidates are false
  const uiExisting = dmCore.computeDataMigrationUiState({
    candidates: [candGood],
    selectedPath: '/old/v1.3.1/data',
    targetHasExistingData: true,
  });
  assert.equal(uiExisting.canImport, false);
  assert.equal(uiExisting.canSelectCandidates, false);
});

test('Admin HTML & admin.js wire version badge, self-update mode badge, and epoch-guarded migration handlers', () => {
  const html = fs.readFileSync(ADMIN_HTML_PATH, 'utf8');
  assert.match(html, /id="app-version-badge"/);
  assert.match(html, /id="self-update-mode-badge"/);
  assert.match(html, /id="data-migration-panel"/);
  assert.match(html, /id="dm-manual-path-input"/);
  assert.match(html, /id="btn-dm-import"[^>]*disabled/);
  assert.match(html, /<script src="js\/data-migration-core\.js"><\/script>/);

  const src = fs.readFileSync(ADMIN_JS_PATH, 'utf8');
  assert.match(src, /\+\+dm\.loadEpoch/);
  assert.match(src, /\+\+dm\.previewEpoch/);
  assert.match(src, /\+\+dm\.importEpoch/);
  assert.match(src, /refreshWidgetApiToken/);
});

test('migration handlers re-render after counter decrement in finally (ST-3 regression)', () => {
  const src = fs.readFileSync(ADMIN_JS_PATH, 'utf8');
  for (const counter of ['loadingCount', 'previewingCount', 'importingCount']) {
    const pattern = new RegExp(
      'dm\\.' + counter + ' = Math\\.max\\(0, dm\\.' + counter + ' - 1\\);\\s*renderDataMigrationPanel\\(\\);'
    );
    assert.match(src, pattern, counter + ' finally must re-render after decrement');
  }
});
