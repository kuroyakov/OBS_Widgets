'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const uCore = require('../js/updater-core.js');

const ADMIN_HTML_PATH = path.join(__dirname, '..', 'index.html');
const ADMIN_JS_PATH = path.join(__dirname, '..', 'js', 'admin.js');

test('compareSemverStrings compares strict ASCII X.Y.Z versions', () => {
  assert.equal(uCore.compareSemverStrings('1.4.0', '1.3.1'), 1);
  assert.equal(uCore.compareSemverStrings('1.3.1', '1.3.1'), 0);
  assert.equal(uCore.compareSemverStrings('1.2.9', '1.3.1'), -1);
  assert.equal(uCore.compareSemverStrings('1.10.0', '1.9.9'), 1);
  assert.equal(uCore.compareSemverStrings('v1.4.0', '1.3.1'), null);
  assert.equal(uCore.compareSemverStrings('1.4', '1.3.1'), null);
});

test('formatUpdaterPhaseLabel maps all updater phases and subphases', () => {
  assert.match(uCore.formatUpdaterPhaseLabel('checking'), /確認中/);
  assert.match(uCore.formatUpdaterPhaseLabel('preparing', 'downloading'), /ダウンロード中/);
  assert.match(uCore.formatUpdaterPhaseLabel('preparing', 'verifying'), /SHA-256/);
  assert.match(uCore.formatUpdaterPhaseLabel('applying', 'replacing'), /置き換え中/);
  assert.match(uCore.formatUpdaterPhaseLabel('applying', 'rolling_back'), /ロールバック/);
  assert.match(uCore.formatUpdaterPhaseLabel('reconnecting'), /接続復帰/);
  assert.match(uCore.formatUpdaterPhaseLabel('completed'), /完了/);
  assert.match(uCore.formatUpdaterPhaseLabel('rollback_failed'), /手動復旧/);
  assert.match(uCore.formatUpdaterPhaseLabel('recovered'), /自動復旧/);
});

test('computeUpdaterUiState disables dev (.git), source, and LAN clients', () => {
  const devUi = uCore.computeUpdaterUiState(
    { installMode: 'dev', selfUpdateSupported: false, disabledReason: 'dev_git_worktree' },
    { app_version: '1.3.1', install_mode: 'dev', self_update_supported: false },
    true
  );
  assert.equal(devUi.selfUpdateSupported, false);
  assert.equal(devUi.canCheck, false);
  assert.equal(devUi.canApply, false);
  assert.equal(devUi.canRollback, false);
  assert.match(devUi.disabledMessage, /開発環境/);

  const lanUi = uCore.computeUpdaterUiState(
    { selfUpdateSupported: true, release: { found: true, latest_version: '1.4.0', update_available: true } },
    { app_version: '1.3.1', self_update_supported: true },
    false
  );
  assert.equal(lanUi.localOnly, true);
  assert.equal(lanUi.canCheck, false);
  assert.equal(lanUi.canApply, false);
  assert.equal(lanUi.canRollback, false);
});

test('computeUpdaterUiState shows available banner only for strict upgrades and ignores downgrades', () => {
  const cfg = { app_version: '1.3.1', self_update_supported: true };

  const upgradeUi = uCore.computeUpdaterUiState(
    {
      selfUpdateSupported: true,
      currentVersion: '1.3.1',
      release: { found: true, latest_version: '1.4.0', update_available: true },
    },
    cfg,
    true
  );
  assert.equal(upgradeUi.updateAvailable, true);
  assert.equal(upgradeUi.canApply, true);
  assert.equal(upgradeUi.bannerKind, 'available');

  const downgradeUi = uCore.computeUpdaterUiState(
    {
      selfUpdateSupported: true,
      currentVersion: '1.3.1',
      release: { found: true, latest_version: '1.2.0', update_available: true },
    },
    cfg,
    true
  );
  assert.equal(downgradeUi.updateAvailable, false);
  assert.equal(downgradeUi.canApply, false);
  assert.equal(downgradeUi.bannerKind, 'none');
});

test('computeUpdaterUiState separates counters, supports retry after failure (ST-1/ST-3) and corrupt state warning (ST-2)', () => {
  const cfg = { app_version: '1.3.1', self_update_supported: true };

  // ST-1: initial check error does not lock retry button
  const errUi = uCore.computeUpdaterUiState(
    {
      selfUpdateSupported: true,
      currentVersion: '1.3.1',
      checkError: 'GitHub API timeout',
      checkingCount: 0,
      applyingCount: 0,
    },
    cfg,
    true
  );
  assert.equal(errUi.canCheck, true);
  assert.equal(errUi.checkError, 'GitHub API timeout');

  // ST-3: checkingCount disables check, does NOT report applying
  const checkingUi = uCore.computeUpdaterUiState(
    {
      selfUpdateSupported: true,
      currentVersion: '1.3.1',
      checkingCount: 1,
      applyingCount: 0,
      rollingBackCount: 0,
      reconnectingCount: 0,
      release: { found: true, latest_version: '1.4.0', update_available: true },
    },
    cfg,
    true
  );
  assert.equal(checkingUi.canCheck, false);
  assert.equal(checkingUi.isApplying, false);
  assert.equal(checkingUi.canApply, true);

  // ST-2: corrupt state.json warning surfaces and clears when dismissed
  const corruptUi = uCore.computeUpdaterUiState(
    {
      selfUpdateSupported: true,
      currentVersion: '1.3.1',
      corruptStateWarning: { quarantined_file: 'state.json.corrupt.1', message: 'broken' },
      corruptDismissed: false,
    },
    cfg,
    true
  );
  assert.equal(corruptUi.bannerKind, 'corrupt_warning');

  const clearedUi = uCore.computeUpdaterUiState(
    {
      selfUpdateSupported: true,
      currentVersion: '1.3.1',
      corruptStateWarning: { quarantined_file: 'state.json.corrupt.1', message: 'broken' },
      corruptDismissed: true,
    },
    cfg,
    true
  );
  assert.equal(clearedUi.bannerKind, 'none');
});

test('computeUpdaterUiState renders completion EndRoll notice, launcher notice, rolled_back, recovered and rollback_failed', () => {
  const cfg = { app_version: '1.4.0', self_update_supported: true };

  const doneWithLauncher = uCore.computeUpdaterUiState(
    {
      selfUpdateSupported: true,
      currentVersion: '1.4.0',
      lastState: { phase: 'completed', to_version: '1.4.0', launcher_changed: true, completed_at: '2026-12-26T00:00:00Z' },
    },
    cfg,
    true
  );
  assert.equal(doneWithLauncher.bannerKind, 'completed');
  assert.equal(doneWithLauncher.showEndrollNotice, true);
  assert.match(doneWithLauncher.endrollNoticeText, /EndRoll\//);
  assert.match(doneWithLauncher.endrollNoticeText, /わんコメ/);
  assert.equal(doneWithLauncher.showLauncherNotice, true);
  assert.match(doneWithLauncher.launcherNoticeText, /obs_widgets_launcher\.lua/);

  const doneNoLauncher = uCore.computeUpdaterUiState(
    {
      selfUpdateSupported: true,
      currentVersion: '1.4.0',
      lastState: { phase: 'completed', to_version: '1.4.0', launcher_changed: false, completed_at: '2026-12-26T00:00:00Z' },
    },
    cfg,
    true
  );
  assert.equal(doneNoLauncher.showEndrollNotice, true);
  assert.equal(doneNoLauncher.showLauncherNotice, false);

  const rbUi = uCore.computeUpdaterUiState(
    {
      selfUpdateSupported: true,
      currentVersion: '1.3.1',
      lastState: { phase: 'rolled_back', from_version: '1.3.1', error_message: 'health failed' },
    },
    cfg,
    true
  );
  assert.equal(rbUi.bannerKind, 'rolled_back');

  const recUi = uCore.computeUpdaterUiState(
    {
      selfUpdateSupported: true,
      currentVersion: '1.3.1',
      lastState: { phase: 'recovered', error_message: 'restored from backup' },
    },
    cfg,
    true
  );
  assert.equal(recUi.bannerKind, 'recovered');

  const rbFailUi = uCore.computeUpdaterUiState(
    {
      selfUpdateSupported: true,
      currentVersion: '1.3.1',
      lastState: {
        phase: 'rollback_failed',
        backup_dir: 'C:\\OBS_Widgets\\backups\\v1.3.1',
        recovery_instructions: 'copy manually',
      },
    },
    cfg,
    true
  );
  assert.equal(rbFailUi.bannerKind, 'rollback_failed');
});

test('rollback button requires explicit confirmation checkbox and backup selection', () => {
  const cfg = { app_version: '1.4.0', self_update_supported: true };
  const backups = [{ backup_id: 'v1.3.1_20261226', from_version: '1.3.1' }];

  const unconfirmed = uCore.computeUpdaterUiState(
    { selfUpdateSupported: true, backups, selectedBackupId: 'v1.3.1_20261226', rollbackConfirmed: false },
    cfg,
    true
  );
  assert.equal(unconfirmed.canRollback, false);

  const confirmed = uCore.computeUpdaterUiState(
    { selfUpdateSupported: true, backups, selectedBackupId: 'v1.3.1_20261226', rollbackConfirmed: true },
    cfg,
    true
  );
  assert.equal(confirmed.canRollback, true);
});

test('Admin HTML and admin.js wire updater-core, epochs, finally re-renders, and token resync', () => {
  const html = fs.readFileSync(ADMIN_HTML_PATH, 'utf8');
  assert.match(html, /id="updater-banner"/);
  assert.match(html, /id="updater-progress-steps"/);
  assert.match(html, /id="updater-endroll-note"/);
  assert.match(html, /id="updater-launcher-note"/);
  assert.match(html, /id="updater-recovery-box"/);
  assert.match(html, /id="btn-updater-check"/);
  assert.match(html, /id="btn-updater-rollback"[^>]*disabled/);
  assert.match(html, /<script src="js\/updater-core\.js"><\/script>/);

  const src = fs.readFileSync(ADMIN_JS_PATH, 'utf8');
  assert.match(src, /\+\+u\.statusEpoch/);
  assert.match(src, /\+\+u\.checkEpoch/);
  assert.match(src, /\+\+u\.applyEpoch/);
  assert.match(src, /\+\+u\.rollbackEpoch/);
  assert.match(src, /\+\+u\.reconnectEpoch/);
  assert.match(src, /u\.checkingCount = Math\.max\(0, u\.checkingCount - 1\);/);
  assert.match(src, /u\.applyingCount = Math\.max\(0, u\.applyingCount - 1\);/);
  assert.match(src, /u\.rollingBackCount = Math\.max\(0, u\.rollingBackCount - 1\);/);
  assert.match(src, /u\.reconnectingCount = Math\.max\(0, u\.reconnectingCount - 1\);/);
  assert.match(src, /refreshWidgetApiToken/);
  // Carbon Mid-Review regressions: wait while busy/applying and bypass cache on manual check
  assert.match(src, /\/api\/updater\/status\?check=1&refresh=1/);
  assert.match(src, /loadUpdaterStatus\(\{ checkRemote: true, forceRefresh: true, silent: false \}\)/);
  assert.match(src, /stData\.last_state\.phase === 'applying'/);
  // Round 1 medium regressions: epoch invalidation on reconnect/rollback and continue polling when !stData
  assert.match(src, /const myEpoch = \+\+u\.reconnectEpoch;\s*u\.statusEpoch \+= 1;\s*u\.checkEpoch \+= 1;/);
  assert.match(src, /const myEpoch = \+\+u\.rollbackEpoch;\s*u\.statusEpoch \+= 1;\s*u\.checkEpoch \+= 1;/);
  assert.match(src, /!stData\s*\|\|\s*stData\.busy === true/);
});
