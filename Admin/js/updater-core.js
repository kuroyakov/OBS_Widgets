/**
 * 管理画面 自己アップデーター UI コアロジック (Issue #231 Phase 2)
 * - DOM 非依存の純粋関数として分離し、Node 単体テスト (Admin/test/updater.test.js) と
 *   ブラウザ (Admin/js/admin.js) で同一ロジックを共有する。
 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) {
    module.exports = factory();
  } else {
    root.UpdaterCore = factory();
  }
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';

  const SEMVER_ASCII_RE = /^[0-9]+\.[0-9]+\.[0-9]+$/;

  const ENDROLL_RECOPY_NOTICE =
    '統合版同梱の EndRoll/ をわんコメ（OneComme）で利用している場合は、更新後の EndRoll/ フォルダをわんコメのテンプレートフォルダ（例: templates/custom/EndRoll/）へ再コピーしてください。';

  const LAUNCHER_RELOAD_NOTICE =
    'obs_widgets_launcher.lua が更新されました。変更は次回の OBS Studio 再起動（またはスクリプト再読み込み）で反映されます。';

  const PROGRESS_STEPS = [
    { id: 'downloading', label: 'ダウンロード中' },
    { id: 'verifying', label: 'SHA-256検証中' },
    { id: 'applying', label: '適用・再起動中' },
    { id: 'completed', label: '完了' },
  ];

  function parseSemverString(value) {
    if (typeof value !== 'string') return null;
    const trimmed = value.trim();
    if (!SEMVER_ASCII_RE.test(trimmed)) return null;
    const parts = trimmed.split('.');
    return [Number(parts[0]), Number(parts[1]), Number(parts[2])];
  }

  function compareSemverStrings(a, b) {
    const pa = parseSemverString(a);
    const pb = parseSemverString(b);
    if (!pa || !pb) return null;
    for (let i = 0; i < 3; i += 1) {
      if (pa[i] < pb[i]) return -1;
      if (pa[i] > pb[i]) return 1;
    }
    return 0;
  }

  function formatUpdaterPhaseLabel(phase, subphase) {
    if (phase === 'checking' || subphase === 'checking') return '更新を確認中...';
    if (phase === 'downloading' || subphase === 'downloading') return '配布パッケージをダウンロード中...';
    if (phase === 'verifying' || subphase === 'verifying') return 'SHA-256 ハッシュを検証中...';
    if (phase === 'staging' || subphase === 'staging') return '展開・整合確認中...';
    if (phase === 'reconnecting') return 'サーバー再起動・接続復帰を確認中...';
    if (phase === 'applying') {
      if (subphase === 'waiting_lock') return '旧サーバーの終了待ち...';
      if (subphase === 'backing_up') return '現行版のバックアップを作成中...';
      if (subphase === 'replacing') return 'ファイルを置き換え中...';
      if (subphase === 'health_check') return '新版サーバーの動作確認中...';
      if (subphase === 'rolling_back') return '自動ロールバックを実行中...';
      return '適用・サーバー再起動中...';
    }
    if (phase === 'completed') return '更新完了';
    if (phase === 'rolled_back') return 'ロールバック済み';
    if (phase === 'rollback_failed') return 'ロールバック失敗（要手動復旧）';
    if (phase === 'recovered') return '中断更新から自動復旧済み';
    if (phase === 'failed') return '更新中止';
    return '待機中';
  }

  function computeActiveStepIndex(phase, subphase) {
    if (phase === 'completed') return 3;
    if (phase === 'reconnecting' || phase === 'applying' || subphase === 'staging' || subphase === 'backing_up' || subphase === 'replacing' || subphase === 'health_check' || subphase === 'waiting_lock' || subphase === 'rolling_back') {
      return 2;
    }
    if (subphase === 'verifying' || phase === 'verifying') return 1;
    if (subphase === 'downloading' || phase === 'downloading' || subphase === 'checking' || phase === 'preparing') return 0;
    return -1;
  }

  function computeUpdaterUiState(uState, cfg, isLocal) {
    const u = uState && typeof uState === 'object' ? uState : {};
    const c = cfg && typeof cfg === 'object' ? cfg : {};

    const checkingCount = Math.max(0, Math.trunc(Number(u.checkingCount) || 0));
    const applyingCount = Math.max(0, Math.trunc(Number(u.applyingCount) || 0));
    const rollingBackCount = Math.max(0, Math.trunc(Number(u.rollingBackCount) || 0));
    const reconnectingCount = Math.max(0, Math.trunc(Number(u.reconnectingCount) || 0));

    const isChecking = checkingCount > 0;
    const isApplying = applyingCount > 0;
    const isRollingBack = rollingBackCount > 0;
    const isReconnecting = reconnectingCount > 0;
    const isBusy = Boolean(u.busy) || isApplying || isRollingBack || isReconnecting;

    const localOnly = !isLocal || Boolean(u.localOnly);
    const selfUpdateSupported = !localOnly && Boolean(
      typeof u.selfUpdateSupported === 'boolean' ? u.selfUpdateSupported : c.self_update_supported
    );
    const installMode = String(u.installMode || c.install_mode || '');
    const disabledReason = String(u.disabledReason || c.self_update_disabled_reason || '');

    let disabledMessage = '';
    if (localOnly) {
      disabledMessage = '自己アップデートはサーバーを実行している PC（localhost）からのみ操作できます。';
    } else if (!selfUpdateSupported) {
      if (installMode === 'dev' || disabledReason === 'dev_git_worktree') {
        disabledMessage = '開発環境（.git 存在）のため自己更新は無効化されています。';
      } else {
        disabledMessage = String(u.disabledMessage || '配布パッケージ以外の実行環境のため自己更新は無効化されています。');
      }
    }

    const currentVersion = String(u.currentVersion || c.app_version || '');
    const release = u.release && typeof u.release === 'object' ? u.release : null;
    const latestVersion = release && typeof release.latest_version === 'string' ? release.latest_version : '';
    const cmp = (currentVersion && latestVersion) ? compareSemverStrings(latestVersion, currentVersion) : null;
    const updateAvailable = Boolean(
      selfUpdateSupported
      && release
      && release.found
      && release.update_available === true
      && cmp === 1
    );

    const lastState = u.lastState && typeof u.lastState === 'object' ? u.lastState : null;
    const corruptStateWarning = u.corruptStateWarning && typeof u.corruptStateWarning === 'object'
      ? u.corruptStateWarning
      : null;
    const backups = Array.isArray(u.backups) ? u.backups : [];
    const selectedBackupId = typeof u.selectedBackupId === 'string' && u.selectedBackupId
      ? u.selectedBackupId
      : (backups[0] ? String(backups[0].backup_id || '') : '');
    const rollbackConfirmed = Boolean(u.rollbackConfirmed);

    // 操作ボタンの可否を独立カウンタで算出 (ST-1 / ST-3)
    const canCheck = !localOnly && selfUpdateSupported && !isChecking && !isApplying && !isRollingBack && !isReconnecting;
    const canApply = !localOnly && selfUpdateSupported && updateAvailable && !isBusy && !isApplying && !isRollingBack && !isReconnecting;
    const canRollback = !localOnly && selfUpdateSupported && backups.length > 0 && Boolean(selectedBackupId) && rollbackConfirmed && !isBusy && !isApplying && !isRollingBack && !isReconnecting;

    let progressPhase = '';
    let progressSubphase = '';
    if (isReconnecting) {
      progressPhase = 'reconnecting';
      progressSubphase = lastState ? String(lastState.subphase || '') : '';
    } else if (isApplying || isRollingBack || (lastState && (lastState.phase === 'preparing' || lastState.phase === 'applying'))) {
      progressPhase = lastState ? String(lastState.phase || 'applying') : 'applying';
      progressSubphase = lastState ? String(lastState.subphase || '') : '';
    } else if (isChecking) {
      progressPhase = 'checking';
    }

    const activeStepIndex = computeActiveStepIndex(progressPhase, progressSubphase);
    const progressLabel = progressPhase
      ? formatUpdaterPhaseLabel(progressPhase, progressSubphase)
      : '';

    const lastPhase = lastState ? String(lastState.phase || '') : '';
    const dismissedKey = String(u.dismissedKey || '');

    let bannerKind = 'none';
    let showEndrollNotice = false;
    let showLauncherNotice = false;
    let bannerKey = '';

    if (lastPhase === 'rollback_failed') {
      bannerKind = 'rollback_failed';
      bannerKey = `rollback_failed:${lastState.updated_at || ''}`;
    } else if (isReconnecting || isApplying || isRollingBack || lastPhase === 'preparing' || lastPhase === 'applying') {
      bannerKind = 'progress';
      bannerKey = 'progress';
    } else if (lastPhase === 'rolled_back' && dismissedKey !== `rolled_back:${lastState.updated_at || ''}`) {
      bannerKind = 'rolled_back';
      bannerKey = `rolled_back:${lastState.updated_at || ''}`;
    } else if (lastPhase === 'recovered' && dismissedKey !== `recovered:${lastState.updated_at || ''}`) {
      bannerKind = 'recovered';
      bannerKey = `recovered:${lastState.updated_at || ''}`;
    } else if (lastPhase === 'completed' && dismissedKey !== `completed:${lastState.to_version || ''}:${lastState.completed_at || lastState.updated_at || ''}`) {
      bannerKind = 'completed';
      bannerKey = `completed:${lastState.to_version || ''}:${lastState.completed_at || lastState.updated_at || ''}`;
      showEndrollNotice = true;
      showLauncherNotice = Boolean(lastState.launcher_changed);
    } else if (corruptStateWarning && !u.corruptDismissed) {
      bannerKind = 'corrupt_warning';
      bannerKey = `corrupt:${corruptStateWarning.quarantined_file || ''}`;
    } else if (updateAvailable && dismissedKey !== `available:${latestVersion}`) {
      bannerKind = 'available';
      bannerKey = `available:${latestVersion}`;
    }

    return {
      localOnly,
      selfUpdateSupported,
      disabledMessage,
      currentVersion,
      latestVersion,
      updateAvailable,
      release,
      backups,
      selectedBackupId,
      isChecking,
      isApplying,
      isRollingBack,
      isReconnecting,
      isBusy,
      canCheck,
      canApply,
      canRollback,
      progressLabel,
      activeStepIndex,
      bannerKind,
      bannerKey,
      showEndrollNotice,
      showLauncherNotice,
      endrollNoticeText: ENDROLL_RECOPY_NOTICE,
      launcherNoticeText: LAUNCHER_RELOAD_NOTICE,
      checkError: String(u.checkError || ''),
      actionError: String(u.actionError || ''),
      reconnectTimedOut: Boolean(u.reconnectTimedOut),
      corruptStateWarning,
      lastState,
    };
  }

  return {
    ENDROLL_RECOPY_NOTICE,
    LAUNCHER_RELOAD_NOTICE,
    PROGRESS_STEPS,
    parseSemverString,
    compareSemverStrings,
    formatUpdaterPhaseLabel,
    computeActiveStepIndex,
    computeUpdaterUiState,
  };
});
