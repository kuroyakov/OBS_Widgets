/**
 * 管理画面 バージョン表示・自己更新可否表示・旧 data/ 承認制移行 UI コアロジック (Issue #231 Phase 1)
 * - DOM 非依存の純粋関数として分離し、Node 単体テスト (Admin/test/data-migration.test.js) と
 *   ブラウザ (Admin/js/admin.js) で同一ロジックを共有する。
 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) {
    module.exports = factory();
  } else {
    root.DataMigrationCore = factory();
  }
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';

  const SEMVER_ASCII_RE = /^[0-9]+\.[0-9]+\.[0-9]+$/;
  const CONTROL_CHAR_RE = /[\x00-\x1f\x7f]/;
  const ABS_OR_TILDE_PATH_RE = /^(?:[A-Za-z]:[/\\]|[/\\]|~(?:[/\\]|$))/;
  const MAX_MANUAL_PATH_LEN = 1024;

  function formatVersionBadge(appVersion) {
    if (typeof appVersion !== 'string') return '';
    const trimmed = appVersion.trim();
    if (!SEMVER_ASCII_RE.test(trimmed)) return '';
    return `v${trimmed}`;
  }

  function computeSelfUpdateModeBadge(cfg) {
    if (!cfg || typeof cfg !== 'object') {
      return {
        visible: false,
        text: '',
        title: '',
        detail: '',
        pillClass: 'pill-muted',
      };
    }
    if (cfg.self_update_supported === false) {
      if (cfg.install_mode === 'dev' || cfg.self_update_disabled_reason === 'dev_git_worktree') {
        return {
          visible: true,
          text: '開発環境: 自己更新無効',
          title: '開発環境のため自己更新は無効です（データ保存先: 展開フォルダ内 data/）',
          detail: '開発環境のため自己更新は無効です（.git 作業ツリー保護）。',
          pillClass: 'pill-muted',
        };
      }
      return {
        visible: true,
        text: 'ソース実行: 自己更新無効',
        title: '配布パッケージ以外の実行環境のため自己更新は無効です',
        detail: '配布パッケージ以外の実行環境のため自己更新は無効です。',
        pillClass: 'pill-muted',
      };
    }
    return {
      visible: false,
      text: '',
      title: '',
      detail: '配布パッケージ環境（OS 標準データ領域を使用）',
      pillClass: 'pill-muted',
    };
  }

  function validateManualSourcePathInput(rawPath) {
    if (typeof rawPath !== 'string') {
      return { ok: false, path: '', error: 'フォルダパスは文字列で指定してください。' };
    }
    if (CONTROL_CHAR_RE.test(rawPath)) {
      return { ok: false, path: '', error: 'フォルダパスに改行や制御文字は使用できません。' };
    }
    const trimmed = rawPath.trim();
    if (!trimmed) {
      return {
        ok: false,
        path: '',
        error: '旧 data/ フォルダ（または旧展開フォルダ）のフルパスを入力してください。',
      };
    }
    if (trimmed.length > MAX_MANUAL_PATH_LEN) {
      return { ok: false, path: '', error: 'フォルダパスが長すぎます。' };
    }
    const segments = trimmed.split(/[/\\]+/).filter(Boolean);
    if (segments.includes('..')) {
      return { ok: false, path: '', error: "相対参照 ('..') を含むパスは指定できません。" };
    }
    if (!ABS_OR_TILDE_PATH_RE.test(trimmed)) {
      return { ok: false, path: '', error: 'フォルダはフルパス（絶対パス）で指定してください。' };
    }
    return { ok: true, path: trimmed, error: '' };
  }

  function formatUpdatedAtDisplay(isoText) {
    if (typeof isoText !== 'string' || !isoText.trim()) {
      return '日時不明';
    }
    const d = new Date(isoText);
    if (Number.isNaN(d.getTime())) {
      return isoText.trim();
    }
    const pad = (n) => String(n).padStart(2, '0');
    return (
      `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ` +
      `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`
    );
  }

  function formatCandidateSummaryItems(summary) {
    const s = summary && typeof summary === 'object' ? summary : {};
    const items = [];
    items.push(s.has_twitch_config ? '基本設定: あり' : '基本設定: なし');
    items.push(s.has_credentials ? '認証情報: 含む' : '認証情報: なし');
    const imgCount = Number.isFinite(Number(s.pngtuber_image_count))
      ? Math.max(0, Math.trunc(Number(s.pngtuber_image_count)))
      : 0;
    if (imgCount > 0 || s.has_pngtuber_config) {
      items.push(`PNGアバター画像: ${imgCount} 枚`);
    } else {
      items.push('PNGアバター画像: 0 枚');
    }
    items.push(s.has_stream_prep ? '配信準備設定: あり' : '配信準備設定: なし');
    items.push(s.has_youtube_integration ? 'YouTube連携: あり' : 'YouTube連携: なし');
    items.push(s.has_tls_certs ? 'TLS証明書: あり' : 'TLS証明書: なし');
    if (s.has_voice_command) items.push('音声コマンド設定: あり');
    if (s.has_comment_viewer_users) items.push('リスナー台帳: あり');
    const logCount = Number.isFinite(Number(s.log_file_count))
      ? Math.max(0, Math.trunc(Number(s.log_file_count)))
      : 0;
    items.push(`ログ: ${logCount} 件`);
    return items;
  }

  function mergeCandidatesWithManualPreview(autoCandidates, manualCandidate) {
    const list = Array.isArray(autoCandidates) ? autoCandidates.filter((c) => c && typeof c.path === 'string' && c.path) : [];
    if (!manualCandidate || typeof manualCandidate.path !== 'string' || !manualCandidate.path) {
      return list.map((c) => ({ ...c, is_manual: Boolean(c.is_manual) }));
    }
    const manualPath = manualCandidate.path;
    const foundIdx = list.findIndex((c) => c.path === manualPath);
    if (foundIdx !== -1) {
      return list.map((c, idx) => (
        idx === foundIdx ? { ...c, ...manualCandidate, is_manual: true } : { ...c, is_manual: Boolean(c.is_manual) }
      ));
    }
    return [
      { ...manualCandidate, is_manual: true },
      ...list.map((c) => ({ ...c, is_manual: Boolean(c.is_manual) })),
    ];
  }

  function computeDataMigrationUiState(dmState) {
    const dm = dmState && typeof dmState === 'object' ? dmState : {};
    const loadingCount = Math.max(0, Math.trunc(Number(dm.loadingCount) || 0));
    const previewingCount = Math.max(0, Math.trunc(Number(dm.previewingCount) || 0));
    const importingCount = Math.max(0, Math.trunc(Number(dm.importingCount) || 0));
    const isLoading = loadingCount > 0;
    const isPreviewing = previewingCount > 0;
    const isImporting = importingCount > 0;
    const localOnly = Boolean(dm.localOnly);
    const targetHasExistingData = Boolean(dm.targetHasExistingData);

    const allCandidates = mergeCandidatesWithManualPreview(dm.candidates, dm.manualCandidate);
    const selectedPath = typeof dm.selectedPath === 'string' ? dm.selectedPath : '';
    const selectedCandidate = selectedPath
      ? (allCandidates.find((c) => c.path === selectedPath) || null)
      : null;

    const canRefresh = !isLoading && !isImporting;
    const canPreview = !localOnly && !isPreviewing && !isImporting;
    const canSelectCandidates = !localOnly && !targetHasExistingData && !isImporting;
    const canImport = Boolean(
      !localOnly
      && !targetHasExistingData
      && !isLoading
      && !isImporting
      && selectedCandidate
      && !selectedCandidate.config_corrupt
    );

    let importHint = '取り込む候補を 1 つ選択してください（デフォルト未選択）。';
    if (localOnly) {
      importHint = 'サーバーを実行している PC（localhost）の管理画面から操作してください。';
    } else if (targetHasExistingData) {
      importHint = '現在のデータ保存先には既に設定が存在するため取り込みできません（上書き防止）。';
    } else if (isImporting) {
      importHint = 'データを安全にコピーしています...';
    } else if (selectedCandidate && selectedCandidate.config_corrupt) {
      importHint = '選択中の候補は設定ファイルが破損しているため取り込めません。修復後に「候補を再確認」を押してください。';
    } else if (selectedCandidate) {
      importHint = 'パスと更新日時を確認のうえ、承認ボタンを押すとコピーを開始します（元のフォルダは消えません）。';
    }

    return {
      isLoading,
      isPreviewing,
      isImporting,
      localOnly,
      targetHasExistingData,
      allCandidates,
      selectedCandidate,
      canRefresh,
      canPreview,
      canSelectCandidates,
      canImport,
      importHint,
    };
  }

  return {
    MAX_MANUAL_PATH_LEN,
    formatVersionBadge,
    computeSelfUpdateModeBadge,
    validateManualSourcePathInput,
    formatUpdatedAtDisplay,
    formatCandidateSummaryItems,
    mergeCandidatesWithManualPreview,
    computeDataMigrationUiState,
  };
});
