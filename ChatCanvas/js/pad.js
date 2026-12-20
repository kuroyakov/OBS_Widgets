/**
 * ChatCanvas/js/pad.js
 * 雑談配信向け確認付き画面共有の編集ページ（Mac / iPad 両対応）。
 *
 * 最優先不変条件:
 * - 生キャプチャはブラウザメモリ (draftBaseImage) にのみ保持し、サーバーや OBS へ送信しない。
 * - 共有時は必ず ChatCanvasBlur.composeFinalCanvas() でボカシを焼き込んだ出力 Canvas のみを送信する。
 * - 下書き (draft) と配信中 (liveState) を完全分離し、共有ボタンを押すまで配信状態を変更しない。
 */
(() => {
  'use strict';

  const Blur = window.ChatCanvasBlur;
  if (!Blur) {
    throw new Error('ChatCanvasBlur is not loaded');
  }
  const Pii = window.ChatCanvasPii || null;
  const Annotate = window.ChatCanvasAnnotate || null;

  const wsHost = (location.hostname && location.hostname !== '') ? location.hostname : 'localhost';
  const OBS_CONFIG = {
    address: (window.OBSWidgetsEnv && window.OBSWidgetsEnv.OBS_DEFAULT_ADDRESS) || `ws://${wsHost}:4455`,
    password: (window.OBSWidgetsEnv && window.OBSWidgetsEnv.OBS_DEFAULT_PASSWORD) || '',
    screenshotMaxWidth: 1920,
    screenshotMaxHeight: 1080,
    screenshotQuality: 90,
    annotateAutoSyncIntervalMs: 1000,
    annotateScreenshotMaxWidth: 960,
    annotateScreenshotMaxHeight: 540,
    annotateScreenshotQuality: 75,
    shareMimeType: 'image/jpeg',
    shareQuality: 0.9
  };

  // WebCanvas (telestrator_*) と衝突しない専用 localStorage キー
  const SOURCE_STORAGE_KEYS = {
    selected: 'chatcanvas_selected_source',
    favorites: 'chatcanvas_favorite_sources_v1',
    filterCaptureOnly: 'chatcanvas_filter_capture_only_v1'
  };

  const btnPadShare = document.getElementById('btn-pad-share');
  const btnPadAnnotate = document.getElementById('btn-pad-annotate');
  const shareToolsGroup = document.getElementById('share-tools-group');
  const annotateToolsGroup = document.getElementById('annotate-tools-group');

  const selectSource = document.getElementById('select-source');
  const btnFavSource = document.getElementById('btn-fav-source');
  const btnFilterSource = document.getElementById('btn-filter-source');
  const btnCapture = document.getElementById('btn-capture');
  const btnAutoSync = document.getElementById('btn-auto-sync');
  const btnAnnotateCapture = document.getElementById('btn-annotate-capture');
  const statusPill = document.getElementById('status-pill');
  const btnApiToken = document.getElementById('btn-api-token');

  const btnModeHide = document.getElementById('btn-mode-hide');
  const btnModeReveal = document.getElementById('btn-mode-reveal');
  const selectBlurStyle = document.getElementById('select-blur-style');
  const btnUndo = document.getElementById('btn-undo');
  const btnRedo = document.getElementById('btn-redo');
  const btnClearBlur = document.getElementById('btn-clear-blur');
  const btnPiiCheck = document.getElementById('btn-pii-check');
  const blurCountEl = document.getElementById('blur-count');

  const annotateToolBtns = Array.from(document.querySelectorAll('.btn-annotate-tool'));
  const annotateWidthBtns = Array.from(document.querySelectorAll('.btn-width'));
  const annotateColorBtns = Array.from(document.querySelectorAll('.color-btn'));
  const btnAnnotateUndo = document.getElementById('btn-annotate-undo');
  const btnAnnotateRedo = document.getElementById('btn-annotate-redo');
  const btnAnnotateClear = document.getElementById('btn-annotate-clear');

  const piiBar = document.getElementById('pii-bar');
  const piiSummary = document.getElementById('pii-summary');
  const piiRevealWarning = document.getElementById('pii-reveal-warning');
  const btnPiiWeak = document.getElementById('btn-pii-weak');
  const btnPiiClear = document.getElementById('btn-pii-clear');

  const shareStatusPill = document.getElementById('share-status-pill');
  const draftDirtyBadge = document.getElementById('draft-dirty-badge');
  const btnShare = document.getElementById('btn-share');
  const btnUnshare = document.getElementById('btn-unshare');

  const noticeBar = document.getElementById('notice-bar');
  const canvasContainer = document.getElementById('canvas-container');
  const canvasStage = document.getElementById('canvas-stage');
  const previewCanvas = document.getElementById('preview-canvas');
  const previewCtx = previewCanvas.getContext('2d');
  const emptyGuide = document.getElementById('empty-guide');
  const annotateStage = document.getElementById('annotate-stage');
  const annotateBgImage = document.getElementById('annotate-bg-image');
  const annotateDrawCanvas = document.getElementById('annotate-draw-canvas');
  const annotateDrawCtx = annotateDrawCanvas ? annotateDrawCanvas.getContext('2d') : null;
  const annotatePreviewCanvas = document.getElementById('annotate-preview-canvas');
  const annotatePreviewCtx = annotatePreviewCanvas ? annotatePreviewCanvas.getContext('2d') : null;

  const tokenModal = document.getElementById('token-modal');
  const tokenModalForm = document.getElementById('token-modal-form');
  const apiTokenInput = document.getElementById('api-token-input');
  const tokenModalMsg = document.getElementById('token-modal-msg');
  const btnTokenClose = document.getElementById('btn-token-close');

  let obs = null;
  let isConnected = false;
  let obsTransportMode = 'pending'; // 'pending' | 'hub' | 'direct'
  let obsTransportInitEpoch = 0;
  let hubClient = null;
  let hubClientStarted = false;
  let directClientStarted = false;
  let hubInputsEpoch = 0;
  let hubInputsInFlightCount = 0;
  let hubConnectedEpoch = -1;
  let rawObsInputs = [];
  let tokenModalAutoShown = false;
  let tokenApplyPending = false;

  // 下書きレイヤー（土台画像 + モード別矩形履歴 + マスク方式 + 将来のオーバーレイ要素）
  // 既定モードは安全側の 'reveal'、既定方式は 'mosaic'（いずれも非永続化）
  let draftBaseImage = null;
  let blurMode = Blur.BLUR_MODES.REVEAL;
  let blurStyle = Blur.BLUR_STYLES.MOSAIC;
  const blurHistories = {
    [Blur.BLUR_MODES.HIDE]: Blur.createBlurHistory(),
    [Blur.BLUR_MODES.REVEAL]: Blur.createBlurHistory()
  };
  const overlayItems = [];
  let draftRevision = 0;
  let draftDirty = false;

  // 確定済み合成結果のオフスクリーンキャッシュ（ドラッグ中ガイド枠の再描画から分離）
  const composedCacheCanvas = document.createElement('canvas');
  let composedCacheRevision = -1;

  function getActiveHistory() {
    return blurHistories[blurMode];
  }

  function isRevealEmpty() {
    return blurMode === Blur.BLUR_MODES.REVEAL && blurHistories[Blur.BLUR_MODES.REVEAL].count() === 0;
  }

  // 公開中状態（サーバーの /api/chatcanvas/state と同期）
  let liveState = { active: false, seq: 0, width: 0, height: 0, updated_at: 0 };
  let shareStateEpoch = 0;

  // 統合 pad 機能モード（既定: 'share'、?mode=annotate 時のみ 'annotate'）
  let padMode = Annotate
    ? Annotate.parseInitialPadMode(window.location ? window.location.search : '')
    : 'share';

  // 注記モード状態（共有モードの下書き・マスク履歴とは完全分離）
  const annotateHistory = Annotate ? Annotate.createAnnotateHistory() : null;
  let annotateTool = Annotate ? Annotate.TOOLS.PEN : 'pen';
  let annotateColor = Annotate ? Annotate.DEFAULT_COLOR : '#ef4444';
  let annotateWidth = Annotate ? Annotate.DEFAULT_WIDTH : 8;
  let isAnnotateDrawing = false;
  let annotateStrokePoints = [];
  let annotateStartPoint = null;
  let annotateLastPoint = null;
  let isAutoSyncEnabled = true;
  let isFetchingAnnotateScreenshot = false;
  let annotateSharedBgKey = null;
  let annotateSharedBgUrl = null;
  let annotateShowingSharedBg = false;
  let annotateBgEpoch = 0;
  let annotatePreviewSeq = 0;
  let lastStylusTouchTime = 0;

  // 非同期操作の排他・世代管理
  let isFetchingScreenshot = false;
  let captureSeq = 0;
  let draftImageSeq = 0;
  let isShareBusy = false;

  // 個人情報チェック補助（編集ブラウザ内 OCR・非永続・プレビュー重ね描き専用）
  let ocrSeq = 0;
  let isOcrRunning = false;
  let ocrProgressText = '';
  let piiHasResult = false;
  let piiErrorMessage = '';
  let piiCandidates = [];
  let piiStrongCount = 0;
  let piiWeakCount = 0;
  let showWeakCandidates = false;
  let piiOverlayVisible = false;
  let tesseractScriptPromise = null;
  let tesseractWorkerPromise = null;
  let tesseractWorkerInstance = null;
  let ocrWorkerChain = Promise.resolve();

  function markDraftChanged() {
    draftRevision += 1;
    draftDirty = true;
  }

  // Pointer Events 矩形選択状態
  let activePointerId = null;
  let dragStartNorm = null;
  let dragCurrentNorm = null;

  let noticeTimer = null;

  function showNotice(message, kind = 'info') {
    if (!noticeBar) return;
    if (noticeTimer !== null) {
      clearTimeout(noticeTimer);
      noticeTimer = null;
    }
    if (!message) {
      noticeBar.hidden = true;
      noticeBar.textContent = '';
      noticeBar.className = '';
      return;
    }
    noticeBar.textContent = message;
    noticeBar.className = kind === 'error' ? 'error' : (kind === 'success' ? 'success' : '');
    noticeBar.hidden = false;
    if (kind !== 'error') {
      noticeTimer = setTimeout(() => {
        noticeBar.hidden = true;
        noticeTimer = null;
      }, 4000);
    }
  }

  /* ========================================================
   * キャプチャソースの絞り込み・お気に入り管理 (WebCanvas 同型)
   * ======================================================== */
  function loadFavoriteSources() {
    try {
      const raw = localStorage.getItem(SOURCE_STORAGE_KEYS.favorites);
      if (raw) {
        const parsed = JSON.parse(raw);
        if (Array.isArray(parsed)) {
          return parsed.filter(x => typeof x === 'string' && x.trim() !== '');
        }
      }
    } catch (_) {}
    return [];
  }

  function saveFavoriteSources(list) {
    try {
      localStorage.setItem(SOURCE_STORAGE_KEYS.favorites, JSON.stringify(Array.from(new Set(list))));
    } catch (_) {}
  }

  function loadFilterCaptureOnly() {
    try {
      const val = localStorage.getItem(SOURCE_STORAGE_KEYS.filterCaptureOnly);
      return val === null ? true : val === '1';
    } catch (_) {
      return true;
    }
  }

  function saveFilterCaptureOnly(enabled) {
    try {
      localStorage.setItem(SOURCE_STORAGE_KEYS.filterCaptureOnly, enabled ? '1' : '0');
    } catch (_) {}
  }

  let favoriteSources = loadFavoriteSources();
  let filterCaptureOnly = loadFilterCaptureOnly();

  function isVideoCaptureSource(input) {
    if (!input || !input.inputName) return false;
    const name = String(input.inputName);
    const nameLower = name.toLowerCase();
    const kindLower = String(input.inputKind || '').toLowerCase();
    const uKindLower = String(input.unversionedInputKind || '').toLowerCase();
    const combinedKind = `${kindLower} ${uKindLower}`;

    const pngtuberName = ((window.OBSWidgetsEnv && window.OBSWidgetsEnv.PNGTUBER_SOURCE_NAME) || 'pngtuber').toLowerCase();
    if (
      nameLower === pngtuberName ||
      /veadotube|pngtuber|avatar|アバター|bgm|マイク|mic|audio|音声|commentviewer|コメビュ|ticker|ティッカー|keyboardvisualizer|overlay|オーバーレイ|stamp|スタンプ|endroll|エンドロール|clock|時計|chatcanvas/.test(nameLower)
    ) {
      return false;
    }

    if (
      combinedKind.includes('coreaudio') ||
      combinedKind.includes('wasapi') ||
      combinedKind.includes('pulse_') ||
      combinedKind.includes('browser_source') ||
      combinedKind.includes('text_') ||
      combinedKind.includes('color_source') ||
      combinedKind.includes('image_source')
    ) {
      return false;
    }

    if (
      combinedKind.includes('av_capture') ||
      combinedKind.includes('avcapture') ||
      combinedKind.includes('screen_capture') ||
      combinedKind.includes('window_capture') ||
      combinedKind.includes('game_capture') ||
      combinedKind.includes('dshow_input') ||
      combinedKind.includes('syphon') ||
      combinedKind.includes('decklink') ||
      combinedKind.includes('ndi_source') ||
      combinedKind.includes('v4l2_input') ||
      combinedKind.includes('display_capture') ||
      combinedKind.includes('monitor_capture')
    ) {
      return true;
    }

    if (/capture|キャプチャ|game|ゲーム|display|ディスプレイ|window|ウィンドウ|screen|画面|映像|main|メイン/.test(nameLower)) {
      return true;
    }

    return false;
  }

  function updateSourceFilterUI() {
    if (btnFilterSource) {
      btnFilterSource.classList.toggle('active', filterCaptureOnly);
      btnFilterSource.textContent = filterCaptureOnly ? '🎯 映像のみ' : '📋 全ソース';
    }
    if (btnFavSource) {
      const currentVal = selectSource.value;
      const isFav = Boolean(currentVal && favoriteSources.includes(currentVal));
      btnFavSource.classList.toggle('active', isFav);
      btnFavSource.textContent = isFav ? '★' : '☆';
    }
    updateActionButtons();
  }

  function populateSourceDropdown(inputs) {
    if (!Array.isArray(inputs)) return;
    rawObsInputs = inputs;

    const savedSource = localStorage.getItem(SOURCE_STORAGE_KEYS.selected) || selectSource.value || '';
    const favItems = [];
    const captureItems = [];
    const otherItems = [];

    inputs.forEach(inp => {
      if (!inp || !inp.inputName) return;
      const name = inp.inputName;
      if (favoriteSources.includes(name)) {
        favItems.push(inp);
      } else if (isVideoCaptureSource(inp)) {
        captureItems.push(inp);
      } else {
        otherItems.push(inp);
      }
    });

    selectSource.innerHTML = '';

    const hasPrimaryCandidates = (favItems.length + captureItems.length) > 0;
    const showAll = !filterCaptureOnly || !hasPrimaryCandidates;

    const appendOption = (parent, name, prefix = '') => {
      const opt = document.createElement('option');
      opt.value = name;
      opt.textContent = prefix ? `${prefix}${name}` : name;
      parent.appendChild(opt);
    };

    favItems.forEach(inp => appendOption(selectSource, inp.inputName, '★ '));
    captureItems.forEach(inp => appendOption(selectSource, inp.inputName, '🖥️ '));

    if (!showAll && savedSource) {
      const savedInOther = otherItems.find(inp => inp.inputName === savedSource);
      if (savedInOther) {
        appendOption(selectSource, savedInOther.inputName, '📌 ');
      }
    }

    if (showAll && otherItems.length > 0) {
      if (hasPrimaryCandidates) {
        const group = document.createElement('optgroup');
        group.label = 'その他のソース (音声・ブラウザ等)';
        otherItems.forEach(inp => appendOption(group, inp.inputName, ''));
        selectSource.appendChild(group);
      } else {
        otherItems.forEach(inp => appendOption(selectSource, inp.inputName, ''));
      }
    }

    const allOptionValues = Array.from(selectSource.options).map(o => o.value);
    if (savedSource && allOptionValues.includes(savedSource)) {
      selectSource.value = savedSource;
    } else if (favItems.length > 0) {
      selectSource.value = favItems[0].inputName;
    } else if (captureItems.length > 0) {
      selectSource.value = captureItems[0].inputName;
    } else if (allOptionValues.length > 0) {
      selectSource.value = allOptionValues[0];
    }

    if (selectSource.value) {
      try {
        localStorage.setItem(SOURCE_STORAGE_KEYS.selected, selectSource.value);
      } catch (_) {}
    }

    updateSourceFilterUI();
  }

  /* ========================================================
   * UI ステータス・ボタン状態更新
   * ======================================================== */
  function updateActionButtons() {
    const isAnnotate = padMode === 'annotate';
    const isLive = Boolean(liveState && liveState.active);
    const hasDraft = Boolean(draftBaseImage);
    const activeHistory = getActiveHistory();
    const rectCount = activeHistory.count();
    const isReveal = blurMode === Blur.BLUR_MODES.REVEAL;
    const revealEmpty = isRevealEmpty();
    const isUnblurredHide = hasDraft && !isReveal && blurHistories[Blur.BLUR_MODES.HIDE].count() === 0;
    const isBusy = isShareBusy || isFetchingScreenshot;

    if (btnPadShare) {
      btnPadShare.classList.toggle('active-share', !isAnnotate);
      btnPadShare.setAttribute('aria-pressed', String(!isAnnotate));
    }
    if (btnPadAnnotate) {
      btnPadAnnotate.disabled = !Annotate;
      btnPadAnnotate.classList.toggle('active-annotate', isAnnotate);
      btnPadAnnotate.setAttribute('aria-pressed', String(isAnnotate));
    }
    if (shareToolsGroup) {
      shareToolsGroup.hidden = isAnnotate;
    }
    if (annotateToolsGroup) {
      annotateToolsGroup.hidden = !isAnnotate;
    }
    if (btnCapture) {
      btnCapture.hidden = isAnnotate;
      btnCapture.disabled = !isConnected || !selectSource.value || isBusy;
    }
    if (btnAutoSync) {
      btnAutoSync.hidden = !isAnnotate;
      btnAutoSync.disabled = isLive;
      const histCount = annotateHistory ? annotateHistory.count() : 0;
      if (isLive) {
        btnAutoSync.textContent = '🔒 共有中';
        btnAutoSync.className = 'btn-toggle paused annotate-only-control';
        btnAutoSync.title = '共有中は共有済み画像（マスク焼き込み済み）を背景表示します';
      } else if (!isAutoSyncEnabled) {
        btnAutoSync.textContent = '⏸️ 停止';
        btnAutoSync.className = 'btn-toggle annotate-only-control';
        btnAutoSync.title = '未共有時の背景プレビュー自動更新を再開';
      } else if (histCount > 0) {
        btnAutoSync.textContent = '🔒 ロック';
        btnAutoSync.className = 'btn-toggle paused annotate-only-control';
        btnAutoSync.title = '注記があるため背景更新を一時停止中（全消去で再開）';
      } else {
        btnAutoSync.textContent = '🔄 自動';
        btnAutoSync.className = 'btn-toggle active annotate-only-control';
        btnAutoSync.title = '未共有時の背景プレビュー自動更新を停止';
      }
    }
    if (btnAnnotateCapture) {
      btnAnnotateCapture.hidden = !isAnnotate;
      btnAnnotateCapture.disabled = isLive || !isConnected || !selectSource.value || isFetchingAnnotateScreenshot;
      btnAnnotateCapture.title = isLive
        ? '共有中は共有済み画像が背景に表示されます'
        : '背景プレビューを今すぐ手動更新（未共有時のみ）';
    }
    if (btnModeHide) {
      btnModeHide.disabled = isBusy;
      btnModeHide.classList.toggle('active-hide', !isReveal);
      btnModeHide.setAttribute('aria-pressed', String(!isReveal));
    }
    if (btnModeReveal) {
      btnModeReveal.disabled = isBusy;
      btnModeReveal.classList.toggle('active-reveal', isReveal);
      btnModeReveal.setAttribute('aria-pressed', String(isReveal));
    }
    if (selectBlurStyle) {
      selectBlurStyle.disabled = isBusy;
      if (selectBlurStyle.value !== blurStyle) {
        selectBlurStyle.value = blurStyle;
      }
    }
    if (canvasStage) {
      canvasStage.classList.toggle('mode-hide', !isReveal);
      canvasStage.classList.toggle('mode-reveal', isReveal);
    }
    if (btnUndo) {
      btnUndo.disabled = !hasDraft || !activeHistory.canUndo() || isBusy;
    }
    if (btnRedo) {
      btnRedo.disabled = !hasDraft || !activeHistory.canRedo() || isBusy;
    }
    if (btnClearBlur) {
      const clearLabel = isReveal ? '下書きの表示領域をすべて解除' : '下書きのマスクをすべて解除';
      btnClearBlur.title = clearLabel;
      btnClearBlur.setAttribute('aria-label', clearLabel);
      btnClearBlur.disabled = !hasDraft || rectCount === 0 || isBusy;
    }
    if (btnPiiCheck) {
      btnPiiCheck.disabled = !Pii || !hasDraft || isOcrRunning || isBusy;
      btnPiiCheck.classList.toggle('running', isOcrRunning);
      btnPiiCheck.classList.toggle('has-strong', !isOcrRunning && piiOverlayVisible && piiStrongCount > 0);
      btnPiiCheck.textContent = isOcrRunning ? '🔍 解析中' : '🔍 確認';
    }
    if (btnAnnotateUndo) {
      btnAnnotateUndo.disabled = !annotateHistory || !annotateHistory.canUndo();
    }
    if (btnAnnotateRedo) {
      btnAnnotateRedo.disabled = !annotateHistory || !annotateHistory.canRedo();
    }
    if (btnAnnotateClear) {
      // リロード直後や別端末の注記を緊急消去できるよう、OBS 接続中は履歴 0 件でも押下可能にする
      btnAnnotateClear.disabled = !Annotate || !annotateHistory || (!isConnected && annotateHistory.count() === 0);
    }
    updatePiiBar();
    if (blurCountEl) {
      if (isReveal) {
        blurCountEl.textContent = `見せる: ${rectCount}`;
        blurCountEl.title = rectCount === 0
          ? '見せる矩形数（1 個以上選択するまで共有できません）'
          : '見せる矩形数';
      } else {
        blurCountEl.textContent = `隠す: ${rectCount}`;
        blurCountEl.title = isUnblurredHide ? '隠す矩形が 0 個のため無加工になります' : '隠す矩形数';
      }
      blurCountEl.classList.toggle('warn', isUnblurredHide);
    }
    if (shareStatusPill) {
      shareStatusPill.textContent = isLive ? '共有中' : '未共有';
      shareStatusPill.classList.toggle('live', isLive);
    }
    if (draftDirtyBadge) {
      draftDirtyBadge.hidden = isAnnotate || !(hasDraft && draftDirty);
    }
    if (btnShare) {
      btnShare.hidden = isAnnotate;
      btnShare.disabled = !hasDraft || revealEmpty || isBusy;
      btnShare.classList.toggle('warn-unblurred', isUnblurredHide);
      btnShare.textContent = isUnblurredHide ? '⚠️ 無加工' : '📺 共有';
      if (isUnblurredHide) {
        btnShare.title = 'マスクが 0 個のため無加工のまま配信に共有されます';
      } else if (revealEmpty) {
        btnShare.title = '見せる領域を 1 個以上選択すると共有できます';
      } else {
        btnShare.title = 'マスク焼き込み済みの画像を配信（overlay）に反映';
      }
    }
    if (btnUnshare) {
      btnUnshare.disabled = !isLive || isShareBusy;
    }
  }

  /* ========================================================
   * キャンバスレイアウト＆プレビュー描画 (WYSIWYG)
   * ======================================================== */
  function layoutStage() {
    if (!draftBaseImage || !canvasContainer || !canvasStage) return;
    const imgW = draftBaseImage.naturalWidth || draftBaseImage.width || 1920;
    const imgH = draftBaseImage.naturalHeight || draftBaseImage.height || 1080;

    const style = window.getComputedStyle(canvasContainer);
    const padX = (parseFloat(style.paddingLeft) || 0) + (parseFloat(style.paddingRight) || 0);
    const padY = (parseFloat(style.paddingTop) || 0) + (parseFloat(style.paddingBottom) || 0);
    const availW = Math.max(1, canvasContainer.clientWidth - padX);
    const availH = Math.max(1, canvasContainer.clientHeight - padY);

    const scale = Math.min(availW / imgW, availH / imgH);
    const dispW = Math.max(1, Math.floor(imgW * scale));
    const dispH = Math.max(1, Math.floor(imgH * scale));

    canvasStage.style.width = `${dispW}px`;
    canvasStage.style.height = `${dispH}px`;
  }

  function ensureComposedCache() {
    if (!draftBaseImage) return;
    if (composedCacheRevision === draftRevision) return;
    // プレビューにも共有時と完全に同一の合成パイプラインを適用する (WYSIWYG)
    Blur.composeFinalCanvas(
      {
        baseImage: draftBaseImage,
        blurRects: getActiveHistory().getRects(),
        mode: blurMode,
        style: blurStyle,
        overlayItems
      },
      { targetCanvas: composedCacheCanvas }
    );
    composedCacheRevision = draftRevision;
  }

  function updatePiiBar() {
    if (!piiBar) return;
    const hasDraft = Boolean(draftBaseImage);
    const hasDisplayableState = isOcrRunning || Boolean(piiErrorMessage) || piiHasResult;
    const shouldShow = padMode === 'share' && hasDraft && piiOverlayVisible && hasDisplayableState;
    piiBar.hidden = !shouldShow;
    if (!shouldShow) {
      piiBar.classList.remove('has-strong', 'has-error');
      return;
    }

    const isReveal = blurMode === Blur.BLUR_MODES.REVEAL;
    const revealHits = (!isOcrRunning && piiHasResult && isReveal && Pii)
      ? Pii.findStrongCandidatesInRevealRects(piiCandidates, blurHistories[Blur.BLUR_MODES.REVEAL].getRects())
      : [];

    piiBar.classList.toggle('has-strong', !isOcrRunning && !piiErrorMessage && piiHasResult && piiStrongCount > 0);
    piiBar.classList.toggle('has-error', !isOcrRunning && Boolean(piiErrorMessage));

    if (piiSummary) {
      if (isOcrRunning) {
        const progressLabel = ocrProgressText ? `（${ocrProgressText}）` : '';
        piiSummary.textContent = `🔍 編集ブラウザ内で確認中${progressLabel}...（初回は認識データの読み込みに数秒かかります）`;
      } else if (piiErrorMessage) {
        piiSummary.textContent = `⚠️ ${piiErrorMessage}`;
      } else if (piiHasResult && piiStrongCount > 0) {
        const tapHint = isReveal
          ? '見せる領域を確認してください'
          : '枠タップで隠す追加可';
        piiSummary.textContent = `⚠️ 個人情報候補を ${piiStrongCount} 件検出（${tapHint}・検出漏れあり・必ず目視確認してください）`;
      } else if (piiHasResult) {
        piiSummary.textContent = '🔍 強パターン未検出（検出漏れあり・必ず目視確認してください）';
      } else {
        piiSummary.textContent = '';
      }
    }

    if (piiRevealWarning) {
      if (revealHits.length > 0) {
        piiRevealWarning.textContent = `⚠️ 見せる領域内に個人情報候補が ${revealHits.length} 件含まれています`;
        piiRevealWarning.hidden = false;
      } else {
        piiRevealWarning.textContent = '';
        piiRevealWarning.hidden = true;
      }
    }

    if (btnPiiWeak) {
      const canToggleWeak = !isOcrRunning && piiHasResult && piiWeakCount > 0;
      btnPiiWeak.hidden = !canToggleWeak;
      if (canToggleWeak) {
        btnPiiWeak.textContent = `文字領域も表示 (${piiWeakCount})`;
        btnPiiWeak.classList.toggle('active', showWeakCandidates);
        btnPiiWeak.setAttribute('aria-pressed', String(showWeakCandidates));
      }
    }

    if (btnPiiClear) {
      btnPiiClear.disabled = isOcrRunning;
    }
  }

  function resetPiiState() {
    ocrSeq += 1;
    isOcrRunning = false;
    ocrProgressText = '';
    piiHasResult = false;
    piiErrorMessage = '';
    piiCandidates = [];
    piiStrongCount = 0;
    piiWeakCount = 0;
    showWeakCandidates = false;
    piiOverlayVisible = false;
  }

  function renderPiiOverlay() {
    // 候補枠はプレビュー重ね描き専用（composeFinalCanvas の出力へは一切焼き込まない）
    if (!Pii || !piiOverlayVisible || piiCandidates.length === 0) return;

    const w = previewCanvas.width;
    const h = previewCanvas.height;
    const isReveal = blurMode === Blur.BLUR_MODES.REVEAL;
    const hideRects = isReveal ? [] : blurHistories[Blur.BLUR_MODES.HIDE].getRects();
    const revealHitIds = new Set(
      isReveal
        ? Pii.findStrongCandidatesInRevealRects(piiCandidates, blurHistories[Blur.BLUR_MODES.REVEAL].getRects()).map(c => c.id)
        : []
    );

    const baseLineWidth = Math.max(2, Math.round(Math.min(w, h) / 360));
    const fontSize = Math.max(12, Math.round(Math.min(w, h) / 55));

    // 1. 弱候補（既定 OFF、トグルでシアン破線表示）
    if (showWeakCandidates) {
      for (let i = 0; i < piiCandidates.length; i++) {
        const cand = piiCandidates[i];
        if (cand.kind !== 'weak') continue;
        const covered = !isReveal && Pii.isCandidateCoveredByRects(cand, hideRects);
        const x = cand.rect.x * w;
        const y = cand.rect.y * h;
        const rw = cand.rect.width * w;
        const rh = cand.rect.height * h;

        previewCtx.save();
        previewCtx.strokeStyle = covered ? '#94a3b8' : '#38bdf8';
        previewCtx.fillStyle = covered ? 'rgba(148, 163, 184, 0.06)' : 'rgba(56, 189, 248, 0.08)';
        previewCtx.lineWidth = Math.max(1.5, baseLineWidth * 0.75);
        previewCtx.setLineDash([6, 5]);
        previewCtx.fillRect(x, y, rw, rh);
        previewCtx.strokeRect(x, y, rw, rh);
        previewCtx.restore();
      }
    }

    // 2. 強候補（赤枠 + ラベル、隠すモード採用済みはグレー破線）
    for (let i = 0; i < piiCandidates.length; i++) {
      const cand = piiCandidates[i];
      if (cand.kind !== 'strong') continue;
      const covered = !isReveal && Pii.isCandidateCoveredByRects(cand, hideRects);
      const inRevealWarning = isReveal && revealHitIds.has(cand.id);
      const x = cand.rect.x * w;
      const y = cand.rect.y * h;
      const rw = cand.rect.width * w;
      const rh = cand.rect.height * h;

      previewCtx.save();
      if (covered) {
        previewCtx.strokeStyle = '#94a3b8';
        previewCtx.fillStyle = 'rgba(148, 163, 184, 0.08)';
        previewCtx.lineWidth = baseLineWidth;
        previewCtx.setLineDash([8, 6]);
      } else {
        previewCtx.strokeStyle = inRevealWarning ? '#f97316' : '#ef4444';
        previewCtx.fillStyle = inRevealWarning ? 'rgba(249, 115, 22, 0.18)' : 'rgba(239, 68, 68, 0.14)';
        previewCtx.lineWidth = inRevealWarning ? Math.round(baseLineWidth * 1.5) : baseLineWidth;
        previewCtx.setLineDash([]);
      }
      previewCtx.fillRect(x, y, rw, rh);
      previewCtx.strokeRect(x, y, rw, rh);

      const labelText = covered ? `${cand.label}（済）` : cand.label;
      previewCtx.setLineDash([]);
      previewCtx.font = `bold ${fontSize}px -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif`;
      const textMetrics = previewCtx.measureText(labelText);
      const padX = Math.max(5, Math.round(fontSize * 0.35));
      const tagH = Math.round(fontSize * 1.35);
      const tagW = Math.ceil(textMetrics.width + padX * 2);
      const tagX = Math.max(0, Math.min(w - tagW, x));
      const tagY = (y - tagH >= 0) ? (y - tagH) : Math.min(h - tagH, y);

      previewCtx.fillStyle = covered ? '#475569' : (inRevealWarning ? '#ea580c' : '#dc2626');
      previewCtx.fillRect(tagX, tagY, tagW, tagH);
      previewCtx.fillStyle = '#ffffff';
      previewCtx.textBaseline = 'middle';
      previewCtx.fillText(labelText, tagX + padX, tagY + tagH / 2);
      previewCtx.restore();
    }
  }

  function renderPreview() {
    if (padMode === 'annotate') {
      if (canvasStage) canvasStage.hidden = true;
      if (emptyGuide) emptyGuide.hidden = true;
      if (annotateStage) annotateStage.hidden = false;
      updatePiiBar();
      layoutAnnotateStage();
      redrawAnnotateCanvas();
      updateActionButtons();
      return;
    }

    if (annotateStage) annotateStage.hidden = true;

    if (!draftBaseImage) {
      if (canvasStage) canvasStage.hidden = true;
      if (emptyGuide) emptyGuide.hidden = false;
      updateActionButtons();
      return;
    }

    if (canvasStage) canvasStage.hidden = false;
    if (emptyGuide) emptyGuide.hidden = true;
    // サブバー表示状態による高さ変化を反映してからステージサイズを算出
    updatePiiBar();
    layoutStage();

    if (isRevealEmpty()) {
      // 見せるモード × 矩形 0 個: 見せる領域を選べるようプレビューは無加工表示とし、共有ボタンを無効化する
      // （composedCacheCanvas には無加工画像を書き込まず、共有経路は常に composeFinalCanvas() を直接呼ぶ）
      const imgW = draftBaseImage.naturalWidth || draftBaseImage.width || 1920;
      const imgH = draftBaseImage.naturalHeight || draftBaseImage.height || 1080;
      if (previewCanvas.width !== imgW) previewCanvas.width = imgW;
      if (previewCanvas.height !== imgH) previewCanvas.height = imgH;
      previewCtx.clearRect(0, 0, previewCanvas.width, previewCanvas.height);
      previewCtx.drawImage(draftBaseImage, 0, 0, imgW, imgH);
    } else {
      ensureComposedCache();
      if (previewCanvas.width !== composedCacheCanvas.width) {
        previewCanvas.width = composedCacheCanvas.width;
      }
      if (previewCanvas.height !== composedCacheCanvas.height) {
        previewCanvas.height = composedCacheCanvas.height;
      }
      previewCtx.clearRect(0, 0, previewCanvas.width, previewCanvas.height);
      previewCtx.drawImage(composedCacheCanvas, 0, 0);
    }

    // 個人情報チェック補助の候補枠を重ね描き（プレビュー専用）
    renderPiiOverlay();

    // ドラッグ中の矩形ガイド枠を重ね描き（モード別に色分け）
    if (dragStartNorm && dragCurrentNorm) {
      const w = previewCanvas.width;
      const h = previewCanvas.height;
      const x = Math.min(dragStartNorm.x, dragCurrentNorm.x) * w;
      const y = Math.min(dragStartNorm.y, dragCurrentNorm.y) * h;
      const rw = Math.abs(dragCurrentNorm.x - dragStartNorm.x) * w;
      const rh = Math.abs(dragCurrentNorm.y - dragStartNorm.y) * h;
      const isReveal = blurMode === Blur.BLUR_MODES.REVEAL;

      previewCtx.save();
      previewCtx.fillStyle = isReveal ? 'rgba(167, 139, 250, 0.25)' : 'rgba(59, 130, 246, 0.25)';
      previewCtx.strokeStyle = isReveal ? '#a78bfa' : '#60a5fa';
      previewCtx.lineWidth = Math.max(2, Math.round(Math.min(w, h) / 360));
      previewCtx.setLineDash([10, 6]);
      previewCtx.fillRect(x, y, rw, rh);
      previewCtx.strokeRect(x, y, rw, rh);
      previewCtx.restore();
    }

    updateActionButtons();
  }

  window.addEventListener('resize', () => {
    if (padMode === 'annotate') {
      layoutAnnotateStage();
    } else if (draftBaseImage) {
      layoutStage();
    }
  });

  /* ========================================================
   * Pointer Events による矩形ボカシ指定（マウス / ペン / 指 統一）
   * ======================================================== */
  function clientToNormalized(clientX, clientY) {
    const rect = previewCanvas.getBoundingClientRect();
    if (!rect.width || !rect.height) return { x: 0, y: 0 };
    const x = Math.max(0, Math.min(1, (clientX - rect.left) / rect.width));
    const y = Math.max(0, Math.min(1, (clientY - rect.top) / rect.height));
    return { x, y };
  }

  previewCanvas.addEventListener('pointerdown', (e) => {
    if (!draftBaseImage || isShareBusy || isFetchingScreenshot) return;
    if (e.pointerType === 'mouse' && e.button !== 0) return;
    if (activePointerId !== null) return;
    e.preventDefault();
    activePointerId = e.pointerId;
    try {
      previewCanvas.setPointerCapture(e.pointerId);
    } catch (_) {}
    dragStartNorm = clientToNormalized(e.clientX, e.clientY);
    dragCurrentNorm = dragStartNorm;
    renderPreview();
  });

  previewCanvas.addEventListener('pointermove', (e) => {
    if (activePointerId === null || e.pointerId !== activePointerId) return;
    e.preventDefault();
    dragCurrentNorm = clientToNormalized(e.clientX, e.clientY);
    renderPreview();
  });

  function cancelActiveDrag() {
    const hadDrag = activePointerId !== null || dragStartNorm !== null || dragCurrentNorm !== null;
    if (activePointerId !== null) {
      try {
        if (previewCanvas.hasPointerCapture(activePointerId)) {
          previewCanvas.releasePointerCapture(activePointerId);
        }
      } catch (_) {}
    }
    activePointerId = null;
    dragStartNorm = null;
    dragCurrentNorm = null;
    return hadDrag;
  }

  function finishPointerDrag(e, commit) {
    if (activePointerId === null || e.pointerId !== activePointerId) return;
    e.preventDefault();
    const shouldCommit = commit && !isShareBusy && !isFetchingScreenshot;
    const start = dragStartNorm;
    const end = shouldCommit ? clientToNormalized(e.clientX, e.clientY) : null;
    cancelActiveDrag();

    if (shouldCommit && start && end) {
      const rect = Blur.normalizeRect(start.x, start.y, end.x, end.y);
      if (rect) {
        getActiveHistory().push(rect);
        markDraftChanged();
      } else if (
        Pii &&
        !isOcrRunning &&
        piiHasResult &&
        piiOverlayVisible &&
        piiCandidates.length > 0 &&
        Pii.isTapGesture(start, end, Blur.DEFAULT_MIN_RECT_NORM)
      ) {
        // X・Y 両軸とも極小移動かつ OCR 非実行中の場合のみタップと判定し、候補ヒットテストを行う
        const hit = Pii.hitTestCandidate(end.x, end.y, piiCandidates, {
          includeWeak: showWeakCandidates
        });
        if (hit) {
          if (blurMode === Blur.BLUR_MODES.HIDE) {
            const hideHistory = blurHistories[Blur.BLUR_MODES.HIDE];
            if (Pii.isCandidateCoveredByRects(hit, hideHistory.getRects())) {
              showNotice('この候補領域はすでにマスク済みです。', 'info');
            } else if (hideHistory.push(hit.rect)) {
              markDraftChanged();
              showNotice(`候補（${hit.label}）を「隠す」マスクに追加しました（↩️ で元に戻せます）。`, 'info');
            }
          } else {
            // 確定仕様: 見せるモードでは候補タップ採用せず案内のみ
            showNotice('「見せる」モードでは候補タップでマスク追加できません。見せる領域を調整するか「隠す」モードに切り替えてください。', 'info');
          }
        }
      }
    }
    renderPreview();
  }

  previewCanvas.addEventListener('pointerup', (e) => finishPointerDrag(e, true));
  previewCanvas.addEventListener('pointercancel', (e) => finishPointerDrag(e, false));

  /* ========================================================
   * モード切替・Undo / Redo / 全解除
   * ======================================================== */
  function setBlurMode(nextMode) {
    if (isShareBusy || isFetchingScreenshot) return;
    if (nextMode !== Blur.BLUR_MODES.HIDE && nextMode !== Blur.BLUR_MODES.REVEAL) return;
    if (nextMode === blurMode) return;
    cancelActiveDrag();
    blurMode = nextMode;
    if (draftBaseImage) {
      markDraftChanged();
    }
    renderPreview();
  }

  if (btnModeHide) {
    btnModeHide.addEventListener('click', () => setBlurMode(Blur.BLUR_MODES.HIDE));
  }
  if (btnModeReveal) {
    btnModeReveal.addEventListener('click', () => setBlurMode(Blur.BLUR_MODES.REVEAL));
  }

  function setBlurStyle(nextStyle) {
    if (isShareBusy || isFetchingScreenshot) {
      if (selectBlurStyle) selectBlurStyle.value = blurStyle;
      return;
    }
    if (
      nextStyle !== Blur.BLUR_STYLES.MOSAIC &&
      nextStyle !== Blur.BLUR_STYLES.BLUR &&
      nextStyle !== Blur.BLUR_STYLES.SOLID
    ) {
      if (selectBlurStyle) selectBlurStyle.value = blurStyle;
      return;
    }
    if (nextStyle === blurStyle) return;
    cancelActiveDrag();
    blurStyle = nextStyle;
    if (draftBaseImage) {
      markDraftChanged();
    }
    renderPreview();
  }

  if (selectBlurStyle) {
    selectBlurStyle.addEventListener('change', () => {
      setBlurStyle(selectBlurStyle.value);
    });
  }

  btnUndo.addEventListener('click', () => {
    if (!draftBaseImage || isShareBusy || isFetchingScreenshot) return;
    if (getActiveHistory().undo()) {
      markDraftChanged();
      renderPreview();
    }
  });

  btnRedo.addEventListener('click', () => {
    if (!draftBaseImage || isShareBusy || isFetchingScreenshot) return;
    if (getActiveHistory().redo()) {
      markDraftChanged();
      renderPreview();
    }
  });

  btnClearBlur.addEventListener('click', () => {
    if (!draftBaseImage || isShareBusy || isFetchingScreenshot) return;
    if (getActiveHistory().clear()) {
      markDraftChanged();
      renderPreview();
    }
  });

  /* ========================================================
   * 手動キャプチャ（生キャプチャはブラウザメモリ内のみに保持）
   * ======================================================== */
  function loadImageElement(dataUrl) {
    return new Promise((resolve, reject) => {
      const img = new Image();
      img.onload = () => resolve(img);
      img.onerror = () => reject(new Error('キャプチャ画像のデコードに失敗しました'));
      img.src = dataUrl;
    });
  }

  function isObsReady() {
    if (obsTransportMode === 'hub') {
      return Boolean(isConnected && hubClient);
    }
    return Boolean(isConnected && obs);
  }

  async function requestSourceScreenshot({
    sourceName,
    imageWidth,
    imageHeight,
    imageCompressionQuality
  }) {
    if (obsTransportMode === 'hub') {
      const doFetch = typeof window.authFetch === 'function' ? window.authFetch : fetch;
      const res = await doFetch('/api/obs/screenshot', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          source_name: sourceName,
          image_format: 'jpeg',
          image_width: imageWidth,
          image_height: imageHeight,
          image_compression_quality: imageCompressionQuality
        })
      });
      let parsed = null;
      if (res && typeof res.json === 'function') {
        try {
          parsed = await res.json();
        } catch (_) {
          parsed = null;
        }
      }
      if (!res || res.status === 401 || res.status === 403) {
        const err = new Error('OBS screenshot authentication failed');
        err.auth = true;
        err.status = res ? res.status : 0;
        throw err;
      }
      if (!res.ok || !parsed || parsed.ok !== true || !parsed.image_data) {
        const errInfo = (parsed && parsed.error) || {};
        const err = new Error(errInfo.message || 'スクリーンショット取得に失敗しました');
        err.category = errInfo.category || 'http_error';
        err.code = errInfo.obs_code || errInfo.close_code || null;
        err.status = res.status;
        if (errInfo.category === 'auth_failed') {
          err.auth = true;
        }
        throw err;
      }
      return { imageData: parsed.image_data };
    }
    if (!obs) {
      throw new Error('OBS に接続されていません');
    }
    return await obs.call('GetSourceScreenshot', {
      sourceName,
      imageFormat: 'jpeg',
      imageWidth,
      imageHeight,
      imageCompressionQuality
    });
  }

  async function captureSourceScreenshot() {
    if (!isObsReady()) {
      showNotice('OBS に接続されていません。', 'error');
      return;
    }
    const targetSource = selectSource.value;
    if (!targetSource) {
      showNotice('キャプチャするソースを選択してください。', 'error');
      return;
    }
    if (isFetchingScreenshot || isShareBusy) return;
    isFetchingScreenshot = true;
    const mySeq = ++captureSeq;
    const myMode = obsTransportMode;
    if (cancelActiveDrag()) {
      renderPreview();
    } else {
      updateActionButtons();
    }

    try {
      const res = await requestSourceScreenshot({
        sourceName: targetSource,
        imageWidth: OBS_CONFIG.screenshotMaxWidth,
        imageHeight: OBS_CONFIG.screenshotMaxHeight,
        imageCompressionQuality: OBS_CONFIG.screenshotQuality
      });
      if (mySeq !== captureSeq || myMode !== obsTransportMode) return;
      if (!res || !res.imageData) {
        showNotice('ソースから画像を取得できませんでした（ソースが非表示または未準備の可能性があります）。', 'error');
        return;
      }
      const decodedImg = await loadImageElement(res.imageData);
      if (mySeq !== captureSeq || myMode !== obsTransportMode) return;

      // 下書きのみ更新する。公開中 (liveState / overlay) は一切変更しない
      cancelActiveDrag();
      draftImageSeq += 1;
      resetPiiState();
      draftBaseImage = decodedImg;
      blurHistories[Blur.BLUR_MODES.HIDE].clear();
      blurHistories[Blur.BLUR_MODES.REVEAL].clear();
      markDraftChanged();
      renderPreview();
      showNotice(`「${targetSource}」をキャプチャしました（配信にはまだ反映されていません）。`, 'info');
    } catch (err) {
      if (mySeq !== captureSeq) return;
      if (isAuthFailure(err)) {
        openTokenModal('OBS 認証エラーが発生しました。API トークンを確認してください。');
      } else {
        showNotice('キャプチャの取得に失敗しました。OBS ソースの状態を確認して再試行してください。', 'error');
      }
    } finally {
      isFetchingScreenshot = false;
      updateActionButtons();
    }
  }

  btnCapture.addEventListener('click', () => {
    captureSourceScreenshot();
  });

  /* ========================================================
   * 個人情報チェック補助（Tesseract.js 7.0.0 CDN 遅延ロード・ブラウザ内 OCR）
   * ======================================================== */
  function loadTesseractGlobal() {
    if (window.Tesseract && typeof window.Tesseract.createWorker === 'function') {
      return Promise.resolve(window.Tesseract);
    }
    if (tesseractScriptPromise) {
      return tesseractScriptPromise;
    }
    tesseractScriptPromise = new Promise((resolve, reject) => {
      const script = document.createElement('script');
      script.src = Pii.TESSERACT_CDN_URL;
      if (Pii.TESSERACT_CDN_INTEGRITY) {
        script.integrity = Pii.TESSERACT_CDN_INTEGRITY;
      }
      script.crossOrigin = 'anonymous';
      script.async = true;
      script.onload = () => {
        if (window.Tesseract && typeof window.Tesseract.createWorker === 'function') {
          resolve(window.Tesseract);
        } else {
          tesseractScriptPromise = null;
          script.remove();
          reject(new Error('Tesseract.js の初期化に失敗しました'));
        }
      };
      script.onerror = () => {
        tesseractScriptPromise = null;
        script.remove();
        reject(new Error('Tesseract.js の読み込みに失敗しました'));
      };
      document.head.appendChild(script);
    });
    return tesseractScriptPromise;
  }

  async function disposeTesseractWorker(targetWorker) {
    const worker = targetWorker || tesseractWorkerInstance;
    if (worker && worker === tesseractWorkerInstance) {
      tesseractWorkerInstance = null;
      tesseractWorkerPromise = null;
    } else if (!targetWorker) {
      tesseractWorkerInstance = null;
      tesseractWorkerPromise = null;
    }
    if (worker && typeof worker.terminate === 'function') {
      try {
        await worker.terminate();
      } catch (_) {}
    }
  }

  async function getTesseractWorker() {
    if (tesseractWorkerInstance) {
      return tesseractWorkerInstance;
    }
    if (tesseractWorkerPromise) {
      return tesseractWorkerPromise;
    }
    tesseractWorkerPromise = (async () => {
      const Tesseract = await loadTesseractGlobal();
      const worker = await Tesseract.createWorker(Pii.TESSERACT_LANG);
      tesseractWorkerInstance = worker;
      return worker;
    })().catch((err) => {
      tesseractWorkerPromise = null;
      tesseractWorkerInstance = null;
      throw err;
    });
    return tesseractWorkerPromise;
  }

  function createInvertedOcrCanvas(sourceCanvas) {
    const w = sourceCanvas.width;
    const h = sourceCanvas.height;
    const invCanvas = document.createElement('canvas');
    invCanvas.width = w;
    invCanvas.height = h;
    const invCtx = invCanvas.getContext('2d');
    invCtx.drawImage(sourceCanvas, 0, 0, w, h);
    const imgData = invCtx.getImageData(0, 0, w, h);
    const data = imgData.data;
    for (let i = 0; i < data.length; i += 4) {
      data[i] = 255 - data[i];
      data[i + 1] = 255 - data[i + 1];
      data[i + 2] = 255 - data[i + 2];
      data[i + 3] = 255;
    }
    invCtx.putImageData(imgData, 0, 0);
    return invCanvas;
  }

  function createUpscaledHeaderCanvas(invertedCanvas, scale) {
    const w = invertedCanvas.width;
    const h = invertedCanvas.height;
    const headerH = Math.max(1, Math.min(h, Math.round(h * 0.20)));
    const upW = Math.max(1, Math.round(w * scale));
    const upH = Math.max(1, Math.round(headerH * scale));
    const headerCanvas = document.createElement('canvas');
    headerCanvas.width = upW;
    headerCanvas.height = upH;
    const headerCtx = headerCanvas.getContext('2d');
    headerCtx.imageSmoothingEnabled = true;
    headerCtx.drawImage(invertedCanvas, 0, 0, w, headerH, 0, 0, upW, upH);
    return headerCanvas;
  }

  async function runPiiCheck() {
    if (!Pii || !draftBaseImage || isOcrRunning || isFetchingScreenshot || isShareBusy) return;

    const myOcrSeq = ++ocrSeq;
    const myDraftImageSeq = draftImageSeq;
    isOcrRunning = true;
    ocrProgressText = '1/3: 通常画像';
    piiHasResult = false;
    piiErrorMessage = '';
    piiOverlayVisible = true;
    renderPreview();

    let activeWorker = null;
    let recognizeFailed = false;
    const tempCanvases = [];

    function isStale() {
      return myOcrSeq !== ocrSeq || myDraftImageSeq !== draftImageSeq || !draftBaseImage;
    }

    async function runRecognizePass(canvas, coordW, coordH, progressLabel) {
      if (isStale()) return null;
      ocrProgressText = progressLabel;
      updatePiiBar();

      const recognizePromise = ocrWorkerChain
        .catch(() => {})
        .then(() => {
          if (isStale()) return null;
          return activeWorker.recognize(canvas, {}, { blocks: true }).catch((err) => {
            recognizeFailed = true;
            throw err;
          });
        });
      // OCR 結果オブジェクト（生テキスト含む）をチェーン上に保持し続けないよう戻り値を破棄する
      ocrWorkerChain = recognizePromise.then(() => undefined, () => undefined);
      const result = await recognizePromise;
      if (!result || isStale()) return null;
      return Pii.detectPiiCandidates(result.data, coordW, coordH);
    }

    try {
      // 未加工キャプチャのスナップショットをブラウザ内メモリだけで作成し OCR へ渡す
      const imgW = draftBaseImage.naturalWidth || draftBaseImage.width || 1920;
      const imgH = draftBaseImage.naturalHeight || draftBaseImage.height || 1080;
      const ocrCanvas = document.createElement('canvas');
      ocrCanvas.width = imgW;
      ocrCanvas.height = imgH;
      const ocrCtx = ocrCanvas.getContext('2d');
      ocrCtx.drawImage(draftBaseImage, 0, 0, imgW, imgH);
      tempCanvases.push(ocrCanvas);

      activeWorker = await getTesseractWorker();
      if (isStale()) return;

      const passResults = [];

      // Pass 1: 通常画像（明背景の黒文字等）
      const normalRes = await runRecognizePass(ocrCanvas, imgW, imgH, '1/3: 通常画像');
      if (!normalRes || isStale()) return;
      passResults.push(normalRes);

      // Pass 2: 反転画像（暗背景の白文字・ダーク UI 等）
      const invertedCanvas = createInvertedOcrCanvas(ocrCanvas);
      tempCanvases.push(invertedCanvas);
      const invertedRes = await runRecognizePass(invertedCanvas, imgW, imgH, '2/3: 反転画像');
      if (!invertedRes || isStale()) return;
      passResults.push(invertedRes);

      // Pass 3: 上部ヘッダー帯（上位 20%）の反転 2 倍拡大（EC サイト等の小文字白抜きヘッダー対策）
      const headerScale = 2;
      const headerCanvas = createUpscaledHeaderCanvas(invertedCanvas, headerScale);
      tempCanvases.push(headerCanvas);
      const headerRes = await runRecognizePass(
        headerCanvas,
        imgW * headerScale,
        imgH * headerScale,
        '3/3: ヘッダー拡大'
      );
      if (!headerRes || isStale()) return;
      passResults.push(headerRes);

      const merged = Pii.mergePiiCandidateResults(passResults);
      piiCandidates = merged.candidates;
      piiStrongCount = merged.strongCount;
      piiWeakCount = merged.weakCount;
      piiHasResult = true;
      piiErrorMessage = '';
      piiOverlayVisible = true;
    } catch (_) {
      if (recognizeFailed && activeWorker) {
        await disposeTesseractWorker(activeWorker);
      }
      if (myOcrSeq !== ocrSeq || myDraftImageSeq !== draftImageSeq) return;
      piiHasResult = false;
      piiCandidates = [];
      piiStrongCount = 0;
      piiWeakCount = 0;
      piiErrorMessage = 'チェックを実行できませんでした（通信環境を確認してください・必ず目視確認を行ってください）';
      piiOverlayVisible = true;
    } finally {
      for (let i = 0; i < tempCanvases.length; i++) {
        tempCanvases[i].width = 0;
        tempCanvases[i].height = 0;
      }
      if (myOcrSeq === ocrSeq) {
        isOcrRunning = false;
        ocrProgressText = '';
        if (!piiHasResult && !piiErrorMessage) {
          piiOverlayVisible = false;
        }
        renderPreview();
      }
    }
  }

  if (btnPiiCheck) {
    btnPiiCheck.addEventListener('click', () => {
      runPiiCheck();
    });
  }

  if (btnPiiWeak) {
    btnPiiWeak.addEventListener('click', () => {
      if (isOcrRunning || !piiHasResult) return;
      showWeakCandidates = !showWeakCandidates;
      renderPreview();
    });
  }

  if (btnPiiClear) {
    btnPiiClear.addEventListener('click', () => {
      if (isOcrRunning) return;
      piiOverlayVisible = false;
      renderPreview();
    });
  }

  window.addEventListener('beforeunload', () => {
    revokeAnnotateSharedBgUrl();
    if (tesseractWorkerInstance && typeof tesseractWorkerInstance.terminate === 'function') {
      try {
        tesseractWorkerInstance.terminate();
      } catch (_) {}
      tesseractWorkerInstance = null;
    }
  });

  /* ========================================================
   * 注記モード（ChatCanvasAnnotate 連携・16:9 ステージ・生キャプチャ隔離）
   * ======================================================== */
  function sendAnnotateEvent(rawPayload) {
    if (!Annotate || !isObsReady()) return;
    const safePayload = Annotate.validateCustomEventPayload(rawPayload);
    if (!safePayload) return;
    const reqName = 'BroadcastCustomEvent';
    if (obsTransportMode === 'hub') {
      hubClient.sendCommand(reqName, { eventData: safePayload }).catch(() => {});
      return;
    }
    obs.call(reqName, { eventData: safePayload }).catch(() => {});
  }

  function syncAnnotateHistoryToOBS() {
    if (!Annotate || !annotateHistory) return;
    sendAnnotateEvent(Annotate.buildSyncHistoryPayload(annotateHistory.getItems()));
  }

  function redrawAnnotateCanvas() {
    if (!Annotate || !annotateDrawCanvas || !annotateDrawCtx || !annotateHistory) return;
    if (annotatePreviewCtx && annotatePreviewCanvas) {
      annotatePreviewCtx.clearRect(0, 0, annotatePreviewCanvas.width, annotatePreviewCanvas.height);
    }
    Annotate.renderAnnotateHistory(
      annotateDrawCtx,
      annotateDrawCanvas.width,
      annotateDrawCanvas.height,
      annotateHistory.getItems()
    );
  }

  function layoutAnnotateStage() {
    if (!Annotate || !canvasContainer || !annotateStage) return;
    const style = window.getComputedStyle(canvasContainer);
    const padX = (parseFloat(style.paddingLeft) || 0) + (parseFloat(style.paddingRight) || 0);
    const padY = (parseFloat(style.paddingTop) || 0) + (parseFloat(style.paddingBottom) || 0);
    const availW = Math.max(1, canvasContainer.clientWidth - padX);
    const availH = Math.max(1, canvasContainer.clientHeight - padY);
    const dims = Annotate.computeStageLayout(availW, availH, 16, 9);
    annotateStage.style.width = `${dims.width}px`;
    annotateStage.style.height = `${dims.height}px`;
  }

  function cancelAnnotateStroke({ syncOverlay = true } = {}) {
    const hadStroke = isAnnotateDrawing || annotateStrokePoints.length > 0 || annotateStartPoint !== null;
    isAnnotateDrawing = false;
    annotateStrokePoints = [];
    annotateStartPoint = null;
    annotateLastPoint = null;
    if (annotatePreviewCtx && annotatePreviewCanvas) {
      annotatePreviewCtx.clearRect(0, 0, annotatePreviewCanvas.width, annotatePreviewCanvas.height);
    }
    if (hadStroke) {
      // ペン描画途中でキャンセルされた場合は確定済み履歴のみへ巻き戻し、OBS Overlay 側とも整合させる
      redrawAnnotateCanvas();
      if (syncOverlay) {
        syncAnnotateHistoryToOBS();
      }
    }
    return hadStroke;
  }

  function clearAnnotateLayer({ broadcast = true } = {}) {
    if (!Annotate || !annotateHistory) return;
    cancelAnnotateStroke({ syncOverlay: false });
    annotateHistory.clear();
    redrawAnnotateCanvas();
    if (broadcast) {
      sendAnnotateEvent(Annotate.buildClearPayload());
    }
    updateActionButtons();
  }

  function revokeAnnotateSharedBgUrl() {
    if (annotateSharedBgUrl) {
      try {
        URL.revokeObjectURL(annotateSharedBgUrl);
      } catch (_) {}
      annotateSharedBgUrl = null;
    }
    annotateSharedBgKey = null;
  }

  function makeLiveImageKey(state) {
    if (!state || !state.active) return '';
    return `${state.seq || 0}:${state.updated_at || ''}`;
  }

  async function syncAnnotateBackground() {
    if (!annotateBgImage) return;
    const isLive = Boolean(liveState && liveState.active);
    const myEpoch = ++annotateBgEpoch;

    if (!isLive) {
      const wasShared = annotateShowingSharedBg;
      annotateShowingSharedBg = false;
      revokeAnnotateSharedBgUrl();
      if (wasShared) {
        annotateBgImage.hidden = true;
        annotateBgImage.removeAttribute('src');
        if (
          padMode === 'annotate' &&
          Annotate &&
          annotateHistory &&
          Annotate.shouldRunAnnotateAutoSync({
            padMode,
            liveActive: false,
            isAutoSyncEnabled,
            documentHidden: document.hidden,
            isDrawing: isAnnotateDrawing,
            historyCount: annotateHistory.count(),
            isConnected,
            hasSource: Boolean(selectSource.value),
            isFetchingScreenshot: isFetchingAnnotateScreenshot
          })
        ) {
          fetchAnnotatePreviewScreenshot();
        }
      }
      return;
    }

    // 共有中 (liveState.active === true): 注記モードの背景は必ず共有済み（マスク焼き込み済み）画像のみ
    const desiredKey = makeLiveImageKey(liveState);
    if (annotateShowingSharedBg && annotateSharedBgKey === desiredKey && annotateSharedBgUrl) {
      annotateBgImage.hidden = false;
      return;
    }

    // 未共有のライブプレビュー表示が残らないよう即座に隠してから共有画像を読み込む
    annotateShowingSharedBg = true;
    annotateBgImage.hidden = true;
    annotateBgImage.removeAttribute('src');

    const qs = `seq=${encodeURIComponent(String(liveState.seq || 0))}&t=${encodeURIComponent(String(liveState.updated_at || ''))}`;
    let blobUrl = null;
    try {
      const res = await fetch(`/api/chatcanvas/image?${qs}`, { cache: 'no-store' });
      if (myEpoch !== annotateBgEpoch || !(liveState && liveState.active)) return;
      if (!res.ok) return;
      const blob = await res.blob();
      if (myEpoch !== annotateBgEpoch || !(liveState && liveState.active)) return;
      blobUrl = URL.createObjectURL(blob);
      await loadImageElement(blobUrl);
      if (myEpoch !== annotateBgEpoch || !(liveState && liveState.active)) {
        try { URL.revokeObjectURL(blobUrl); } catch (_) {}
        return;
      }
      const prevUrl = annotateSharedBgUrl;
      annotateSharedBgUrl = blobUrl;
      annotateSharedBgKey = desiredKey;
      blobUrl = null;
      annotateBgImage.src = annotateSharedBgUrl;
      annotateBgImage.hidden = false;
      if (prevUrl) {
        try { URL.revokeObjectURL(prevUrl); } catch (_) {}
      }
    } catch (_) {
      if (blobUrl) {
        try { URL.revokeObjectURL(blobUrl); } catch (_) {}
      }
    }
  }

  async function fetchAnnotatePreviewScreenshot() {
    // 共有モード中または共有中は注記用ライブプレビューを取得しない
    if (padMode !== 'annotate') return;
    if (liveState && liveState.active) return;
    if (!isObsReady() || !annotateBgImage) return;
    const targetSource = selectSource.value;
    if (!targetSource || isFetchingAnnotateScreenshot) return;

    isFetchingAnnotateScreenshot = true;
    const myPreviewSeq = ++annotatePreviewSeq;
    const myMode = obsTransportMode;
    updateActionButtons();

    try {
      const res = await requestSourceScreenshot({
        sourceName: targetSource,
        imageWidth: OBS_CONFIG.annotateScreenshotMaxWidth,
        imageHeight: OBS_CONFIG.annotateScreenshotMaxHeight,
        imageCompressionQuality: OBS_CONFIG.annotateScreenshotQuality
      });
      if (
        myPreviewSeq !== annotatePreviewSeq ||
        myMode !== obsTransportMode ||
        padMode !== 'annotate' ||
        (liveState && liveState.active)
      ) {
        return;
      }
      if (res && res.imageData) {
        annotateShowingSharedBg = false;
        annotateBgImage.src = res.imageData;
        annotateBgImage.hidden = false;
      }
    } catch (_) {
      // 自動更新での一時的な取得失敗は無害に無視する
    } finally {
      isFetchingAnnotateScreenshot = false;
      updateActionButtons();
    }
  }

  setInterval(() => {
    if (!Annotate || !annotateHistory) return;
    if (
      Annotate.shouldRunAnnotateAutoSync({
        padMode,
        liveActive: Boolean(liveState && liveState.active),
        isAutoSyncEnabled,
        documentHidden: document.hidden,
        isDrawing: isAnnotateDrawing,
        historyCount: annotateHistory.count(),
        isConnected,
        hasSource: Boolean(selectSource.value),
        isFetchingScreenshot: isFetchingAnnotateScreenshot
      })
    ) {
      fetchAnnotatePreviewScreenshot();
    }
  }, OBS_CONFIG.annotateAutoSyncIntervalMs);

  function getStylusTouch(touchList) {
    if (!touchList) return null;
    for (let i = 0; i < touchList.length; i++) {
      const t = touchList.item(i);
      if (t && t.touchType === 'stylus') {
        return t;
      }
    }
    return null;
  }

  function getAnnotateCoords(clientX, clientY) {
    if (!Annotate || !annotateDrawCanvas) return null;
    return Annotate.clientToNormalizedStage(
      clientX,
      clientY,
      annotateDrawCanvas.getBoundingClientRect(),
      annotateDrawCanvas.width,
      annotateDrawCanvas.height
    );
  }

  function startAnnotateStroke(pt) {
    if (!Annotate || !annotateDrawCtx || !pt) return;
    isAnnotateDrawing = true;
    annotateStartPoint = pt;
    annotateLastPoint = pt;
    annotateStrokePoints = [{ normX: pt.normX, normY: pt.normY }];
  }

  function moveAnnotateStroke(pt) {
    if (!isAnnotateDrawing || !Annotate || !annotateDrawCtx || !pt) return;

    if (annotateTool === Annotate.TOOLS.PEN) {
      if (annotateLastPoint) {
        Annotate.drawPenSegment(
          annotateDrawCtx,
          annotateLastPoint.pxX,
          annotateLastPoint.pxY,
          pt.pxX,
          pt.pxY,
          annotateColor,
          annotateWidth
        );
        sendAnnotateEvent(
          Annotate.buildDrawLinePayload(
            annotateLastPoint.normX,
            annotateLastPoint.normY,
            pt.normX,
            pt.normY,
            annotateColor,
            annotateWidth
          )
        );
      }
      annotateStrokePoints.push({ normX: pt.normX, normY: pt.normY });
      annotateLastPoint = pt;
    } else if (annotateStartPoint && annotatePreviewCtx && annotatePreviewCanvas) {
      annotatePreviewCtx.clearRect(0, 0, annotatePreviewCanvas.width, annotatePreviewCanvas.height);
      if (annotateTool === Annotate.TOOLS.ARROW) {
        Annotate.drawArrow(
          annotatePreviewCtx,
          annotateStartPoint.pxX,
          annotateStartPoint.pxY,
          pt.pxX,
          pt.pxY,
          annotateColor,
          annotateWidth
        );
      } else if (annotateTool === Annotate.TOOLS.RECT) {
        Annotate.drawRect(
          annotatePreviewCtx,
          annotateStartPoint.pxX,
          annotateStartPoint.pxY,
          pt.pxX,
          pt.pxY,
          annotateColor,
          annotateWidth
        );
      } else if (annotateTool === Annotate.TOOLS.ELLIPSE) {
        Annotate.drawEllipse(
          annotatePreviewCtx,
          annotateStartPoint.pxX,
          annotateStartPoint.pxY,
          pt.pxX,
          pt.pxY,
          annotateColor,
          annotateWidth
        );
      }
    }
  }

  function endAnnotateStroke(pt) {
    if (!isAnnotateDrawing || !Annotate || !annotateHistory) return;
    isAnnotateDrawing = false;

    const endPt = pt || annotateLastPoint;
    if (annotatePreviewCtx && annotatePreviewCanvas) {
      annotatePreviewCtx.clearRect(0, 0, annotatePreviewCanvas.width, annotatePreviewCanvas.height);
    }

    let pushed = false;
    if (annotateTool === Annotate.TOOLS.PEN) {
      if (endPt) {
        annotateStrokePoints.push({ normX: endPt.normX, normY: endPt.normY });
      }
      pushed = annotateHistory.push({
        type: Annotate.TOOLS.PEN,
        color: annotateColor,
        width: annotateWidth,
        points: annotateStrokePoints
      });
    } else if (annotateStartPoint && endPt) {
      pushed = annotateHistory.push({
        type: annotateTool,
        color: annotateColor,
        width: annotateWidth,
        x1: annotateStartPoint.normX,
        y1: annotateStartPoint.normY,
        x2: endPt.normX,
        y2: endPt.normY
      });
    }

    annotateStrokePoints = [];
    annotateStartPoint = null;
    annotateLastPoint = null;

    redrawAnnotateCanvas();
    if (pushed) {
      syncAnnotateHistoryToOBS();
    }
    updateActionButtons();
  }

  if (annotateDrawCanvas) {
    // iPad Apple Pencil（スタイラス限定・パームリジェクション）
    annotateDrawCanvas.addEventListener('touchstart', (e) => {
      if (padMode !== 'annotate') return;
      const stylus = getStylusTouch(e.touches);
      if (!stylus) return;
      lastStylusTouchTime = Date.now();
      e.preventDefault();
      if (isAnnotateDrawing) {
        endAnnotateStroke(annotateLastPoint);
      }
      const pt = getAnnotateCoords(stylus.clientX, stylus.clientY);
      if (pt) startAnnotateStroke(pt);
    }, { passive: false });

    annotateDrawCanvas.addEventListener('touchmove', (e) => {
      if (padMode !== 'annotate' || !isAnnotateDrawing) return;
      const stylus = getStylusTouch(e.touches);
      if (!stylus) return;
      lastStylusTouchTime = Date.now();
      e.preventDefault();
      const pt = getAnnotateCoords(stylus.clientX, stylus.clientY);
      if (pt) moveAnnotateStroke(pt);
    }, { passive: false });

    annotateDrawCanvas.addEventListener('touchend', (e) => {
      if (padMode !== 'annotate' || !isAnnotateDrawing) return;
      lastStylusTouchTime = Date.now();
      const stylus = getStylusTouch(e.changedTouches);
      const pt = stylus ? getAnnotateCoords(stylus.clientX, stylus.clientY) : annotateLastPoint;
      endAnnotateStroke(pt);
    }, { passive: false });

    annotateDrawCanvas.addEventListener('touchcancel', () => {
      if (isAnnotateDrawing) {
        cancelAnnotateStroke();
      }
    });

    // PC マウス操作
    annotateDrawCanvas.addEventListener('mousedown', (e) => {
      if (padMode !== 'annotate' || e.button !== 0) return;
      if (Date.now() - lastStylusTouchTime < 500) return;
      const pt = getAnnotateCoords(e.clientX, e.clientY);
      if (pt) startAnnotateStroke(pt);
    });
  }

  window.addEventListener('mousemove', (e) => {
    if (padMode !== 'annotate' || !isAnnotateDrawing) return;
    if (Date.now() - lastStylusTouchTime < 500) return;
    const pt = getAnnotateCoords(e.clientX, e.clientY);
    if (pt) moveAnnotateStroke(pt);
  });

  window.addEventListener('mouseup', (e) => {
    if (padMode !== 'annotate' || !isAnnotateDrawing) return;
    if (Date.now() - lastStylusTouchTime < 500) return;
    const pt = getAnnotateCoords(e.clientX, e.clientY);
    endAnnotateStroke(pt);
  });

  function setAnnotateTool(nextTool) {
    if (!Annotate || !Annotate.ALLOWED_TOOLS.includes(nextTool)) return;
    cancelAnnotateStroke();
    annotateTool = nextTool;
    annotateToolBtns.forEach((btn) => {
      const active = btn.dataset.tool === nextTool;
      btn.classList.toggle('active', active);
      btn.setAttribute('aria-pressed', String(active));
    });
  }

  annotateToolBtns.forEach((btn) => {
    btn.addEventListener('click', () => {
      setAnnotateTool(btn.dataset.tool);
    });
  });

  annotateWidthBtns.forEach((btn) => {
    btn.addEventListener('click', () => {
      if (!Annotate) return;
      annotateWidth = Annotate.sanitizeWidth(Number(btn.dataset.width));
      annotateWidthBtns.forEach((b) => {
        const active = b === btn;
        b.classList.toggle('active', active);
        b.setAttribute('aria-pressed', String(active));
      });
    });
  });

  annotateColorBtns.forEach((btn) => {
    btn.addEventListener('click', () => {
      if (!Annotate) return;
      annotateColor = Annotate.sanitizeColor(btn.dataset.color);
      annotateColorBtns.forEach((b) => {
        b.classList.toggle('active', b === btn);
      });
    });
  });

  if (btnAnnotateUndo) {
    btnAnnotateUndo.addEventListener('click', () => {
      if (!annotateHistory) return;
      cancelAnnotateStroke();
      if (annotateHistory.undo()) {
        redrawAnnotateCanvas();
        syncAnnotateHistoryToOBS();
        updateActionButtons();
      }
    });
  }

  if (btnAnnotateRedo) {
    btnAnnotateRedo.addEventListener('click', () => {
      if (!annotateHistory) return;
      cancelAnnotateStroke();
      if (annotateHistory.redo()) {
        redrawAnnotateCanvas();
        syncAnnotateHistoryToOBS();
        updateActionButtons();
      }
    });
  }

  if (btnAnnotateClear) {
    btnAnnotateClear.addEventListener('click', () => {
      clearAnnotateLayer({ broadcast: true });
      if (
        !(liveState && liveState.active) &&
        isAutoSyncEnabled &&
        padMode === 'annotate'
      ) {
        fetchAnnotatePreviewScreenshot();
      }
    });
  }

  if (btnAutoSync) {
    btnAutoSync.addEventListener('click', () => {
      if (liveState && liveState.active) return;
      isAutoSyncEnabled = !isAutoSyncEnabled;
      updateActionButtons();
      if (
        isAutoSyncEnabled &&
        annotateHistory &&
        annotateHistory.count() === 0 &&
        padMode === 'annotate'
      ) {
        fetchAnnotatePreviewScreenshot();
      }
    });
  }

  if (btnAnnotateCapture) {
    btnAnnotateCapture.addEventListener('click', () => {
      fetchAnnotatePreviewScreenshot();
    });
  }

  function setPadMode(nextMode) {
    if (!Annotate) return;
    if (nextMode !== Annotate.PAD_MODES.SHARE && nextMode !== Annotate.PAD_MODES.ANNOTATE) return;
    if (nextMode === padMode) return;

    // 進行中操作を安全にキャンセルし、別モードへのリスナー・未確定描画漏れを防ぐ
    cancelActiveDrag();
    cancelAnnotateStroke();
    padMode = nextMode;
    renderPreview();

    if (padMode === Annotate.PAD_MODES.ANNOTATE) {
      fetchServerShareState();
      syncAnnotateBackground();
      if (
        !(liveState && liveState.active) &&
        isAutoSyncEnabled &&
        annotateHistory &&
        annotateHistory.count() === 0 &&
        annotateBgImage &&
        !annotateBgImage.getAttribute('src')
      ) {
        fetchAnnotatePreviewScreenshot();
      }
    }
  }

  if (btnPadShare) {
    btnPadShare.addEventListener('click', () => setPadMode('share'));
  }
  if (btnPadAnnotate) {
    btnPadAnnotate.addEventListener('click', () => setPadMode('annotate'));
  }

  /* ========================================================
   * 共有 / 共有解除（焼き込み済み合成 Canvas のみ送信）
   * ======================================================== */
  function canvasToBlob(canvas, mimeType, quality) {
    return new Promise((resolve, reject) => {
      canvas.toBlob((blob) => {
        if (blob) resolve(blob);
        else reject(new Error('画像のエンコードに失敗しました'));
      }, mimeType, quality);
    });
  }

  async function fetchServerShareState() {
    const myEpoch = ++shareStateEpoch;
    try {
      const res = await fetch('/api/chatcanvas/state', { cache: 'no-store' });
      if (myEpoch !== shareStateEpoch) return;
      if (!res.ok) return;
      const data = await res.json();
      if (myEpoch !== shareStateEpoch) return;
      if (data && typeof data === 'object') {
        liveState = data;
        updateActionButtons();
        syncAnnotateBackground();
      }
    } catch (_) {}
  }

  async function shareComposedImage() {
    if (!draftBaseImage || isRevealEmpty() || isShareBusy || isFetchingScreenshot) return;
    isShareBusy = true;
    const sharedRevision = draftRevision;
    if (cancelActiveDrag()) {
      renderPreview();
    } else {
      updateActionButtons();
    }

    try {
      let blob;
      try {
        // 最優先不変条件: キャッシュを経由せず必ず composeFinalCanvas() の出力のみを送信する
        const composedCanvas = Blur.composeFinalCanvas({
          baseImage: draftBaseImage,
          blurRects: getActiveHistory().getRects(),
          mode: blurMode,
          style: blurStyle,
          overlayItems
        });
        blob = await canvasToBlob(
          composedCanvas,
          OBS_CONFIG.shareMimeType,
          OBS_CONFIG.shareQuality
        );
      } catch (_) {
        showNotice('画像のマスク合成またはエンコードに失敗しました。安全のため共有を中止しました。', 'error');
        return;
      }

      const doFetch = typeof window.authFetch === 'function' ? window.authFetch : fetch;
      const res = await doFetch('/api/chatcanvas/share', {
        method: 'POST',
        headers: { 'Content-Type': OBS_CONFIG.shareMimeType },
        body: blob
      });

      if (res.status === 401 || res.status === 403) {
        openTokenModal('共有の認証に失敗しました。API トークンを入力してください。');
        showNotice('共有には API トークン認証が必要です。', 'error');
        return;
      }
      if (!res.ok) {
        const errData = await res.json().catch(() => ({}));
        showNotice(`共有に失敗しました (${res.status}): ${errData.error || 'サーバーエラー'}`, 'error');
        return;
      }
      const data = await res.json();
      if (data && data.state) {
        shareStateEpoch += 1;
        liveState = data.state;
      } else {
        await fetchServerShareState();
      }
      if (draftRevision === sharedRevision) {
        draftDirty = false;
      }
      // 別画像への再共有時に旧注記が残存しないよう注記レイヤーを連動クリアする (REQ-06 / A9)
      clearAnnotateLayer({ broadcast: true });
      syncAnnotateBackground();
      showNotice('マスク焼き込み済みの画像を配信（overlay）へ共有しました。', 'success');
    } catch (_) {
      showNotice('共有の送信に失敗しました。サーバー接続を確認してください。', 'error');
    } finally {
      isShareBusy = false;
      updateActionButtons();
    }
  }

  async function unshareOverlay() {
    if (isShareBusy) return;
    isShareBusy = true;
    updateActionButtons();

    try {
      const doFetch = typeof window.authFetch === 'function' ? window.authFetch : fetch;
      const res = await doFetch('/api/chatcanvas/unshare', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: '{}'
      });

      if (res.status === 401 || res.status === 403) {
        openTokenModal('共有解除の認証に失敗しました。API トークンを入力してください。');
        showNotice('共有解除には API トークン認証が必要です。', 'error');
        return;
      }
      if (!res.ok) {
        const errData = await res.json().catch(() => ({}));
        showNotice(`共有解除に失敗しました (${res.status}): ${errData.error || 'サーバーエラー'}`, 'error');
        return;
      }
      const data = await res.json();
      if (data && data.state) {
        shareStateEpoch += 1;
        liveState = data.state;
      } else {
        await fetchServerShareState();
      }
      // 下書きは残したままにする（修正して再共有可能）
      if (draftBaseImage) {
        draftDirty = true;
      }
      // 緊急共有解除時は注記レイヤーも同時クリアする (Fail-Closed, REQ-06 / A3)
      clearAnnotateLayer({ broadcast: true });
      syncAnnotateBackground();
      showNotice('共有を解除し、配信（overlay）の共有画像と注記を消去しました。', 'info');
    } catch (_) {
      showNotice('共有解除の送信に失敗しました。サーバー接続を確認してください。', 'error');
    } finally {
      isShareBusy = false;
      updateActionButtons();
    }
  }

  btnShare.addEventListener('click', () => {
    shareComposedImage();
  });

  btnUnshare.addEventListener('click', () => {
    unshareOverlay();
  });

  /* ========================================================
   * API トークンモーダル & OBS WebSocket 接続
   * ======================================================== */
  function isAuthFailure(err) {
    if (!err) return false;
    if (err.auth === true || err.category === 'auth_failed' || err.code === 4009) return true;
    const msg = String(err.message || err).toLowerCase();
    return msg.includes('authentication') || msg.includes('password');
  }

  function openTokenModal(message = '') {
    if (!tokenModal) return;
    if (tokenModalMsg) {
      tokenModalMsg.textContent = message;
      tokenModalMsg.hidden = !message;
    }
    tokenModal.hidden = false;
    if (apiTokenInput) {
      apiTokenInput.focus();
    }
  }

  function closeTokenModal() {
    if (!tokenModal) return;
    tokenModal.hidden = true;
    if (tokenModalMsg) {
      tokenModalMsg.textContent = '';
      tokenModalMsg.hidden = true;
    }
  }

  async function maybeShowTokenModalOnFailure(err) {
    if (location.protocol === 'file:') return;
    if (!tokenModal || !tokenModal.hidden) return;
    const authErr = isAuthFailure(err);
    const token = typeof window.getWidgetApiToken === 'function'
      ? await window.getWidgetApiToken()
      : '';
    if (tokenApplyPending) {
      tokenApplyPending = false;
      openTokenModal(authErr
        ? 'OBS 接続の認証に失敗しました。API トークンを確認して再入力してください。'
        : 'OBS へ接続できませんでした。トークンやサーバー状態を確認してください。');
      return;
    }
    if (!tokenModalAutoShown && (!token || authErr)) {
      tokenModalAutoShown = true;
      openTokenModal(authErr
        ? 'OBS WebSocket の認証に失敗しました。API トークンを入力してください。'
        : 'LAN 経由で接続するには API トークンの入力が必要です。');
    }
  }

  function maybeStartAnnotatePreviewAfterConnect() {
    if (
      padMode === 'annotate' &&
      Annotate &&
      annotateHistory &&
      Annotate.shouldRunAnnotateAutoSync({
        padMode,
        liveActive: Boolean(liveState && liveState.active),
        isAutoSyncEnabled,
        documentHidden: document.hidden,
        isDrawing: isAnnotateDrawing,
        historyCount: annotateHistory.count(),
        isConnected,
        hasSource: Boolean(selectSource.value),
        isFetchingScreenshot: isFetchingAnnotateScreenshot
      })
    ) {
      fetchAnnotatePreviewScreenshot();
    }
  }

  async function syncHubInputs() {
    if (obsTransportMode !== 'hub' || !hubClient || !isConnected) return;
    // ST-3: await 開始前に epoch 採番し、inFlight カウンタは接続状態と独立管理する
    const myInputsEpoch = ++hubInputsEpoch;
    const myServerEpoch = hubClient.serverEpoch;
    hubInputsInFlightCount += 1;
    try {
      const res = await hubClient.sendCommand('GetInputList', {});
      if (
        myInputsEpoch !== hubInputsEpoch ||
        obsTransportMode !== 'hub' ||
        !hubClient ||
        !isConnected ||
        (myServerEpoch !== hubClient.serverEpoch && res && !res.stale)
      ) {
        return;
      }
      if (res && res.ok && res.data && Array.isArray(res.data.inputs)) {
        populateSourceDropdown(res.data.inputs);
      }
      maybeStartAnnotatePreviewAfterConnect();
    } catch (_) {
      // 次回再接続時に再取得する
    } finally {
      hubInputsInFlightCount = Math.max(0, hubInputsInFlightCount - 1);
    }
  }

  function applyHubConnectedState(epoch) {
    const wasConnected = isConnected;
    const epochChanged = Number.isInteger(epoch) && epoch !== hubConnectedEpoch;
    if (Number.isInteger(epoch)) {
      hubConnectedEpoch = epoch;
    }
    isConnected = true;
    tokenApplyPending = false;
    tokenModalAutoShown = false;
    closeTokenModal();
    statusPill.textContent = '接続完了';
    statusPill.className = 'connected';
    updateActionButtons();
    if (!wasConnected || epochChanged) {
      syncHubInputs();
    }
  }

  function applyHubDisconnectedState(nextState, errInfo) {
    isConnected = false;
    hubInputsEpoch += 1;
    if (nextState === 'config_corrupt') {
      statusPill.textContent = '設定破損';
    } else if (nextState === 'auth_failed') {
      statusPill.textContent = '認証エラー';
    } else {
      statusPill.textContent = '切断 (再接続中)';
    }
    statusPill.className = '';
    updateActionButtons();
    if (nextState === 'auth_failed') {
      maybeShowTokenModalOnFailure({ code: 4009, category: 'auth_failed', message: 'authentication failed' });
    } else if (errInfo && errInfo.category === 'unauthorized') {
      maybeShowTokenModalOnFailure({ auth: true, message: errInfo.message || 'unauthorized' });
    }
  }

  const obsClient = window.OBSWidgetsClient.createManagedObsClient({
    addresses: (window.OBSWidgetsEnv && window.OBSWidgetsEnv.OBS_FALLBACK_ADDRESSES) || [OBS_CONFIG.address],
    password: OBS_CONFIG.password,
    reconnectDelayMs: 3000,
    onConnected: async (connectedObs) => {
      if (obsTransportMode !== 'direct') return;
      obs = connectedObs;
      isConnected = true;
      tokenApplyPending = false;
      tokenModalAutoShown = false;
      closeTokenModal();
      statusPill.textContent = '接続完了';
      statusPill.className = 'connected';
      updateActionButtons();

      const res = await obs.call('GetInputList').catch(() => null);
      if (obsTransportMode !== 'direct' || !isConnected) return;
      if (res && Array.isArray(res.inputs)) {
        populateSourceDropdown(res.inputs);
      }
      maybeStartAnnotatePreviewAfterConnect();
    },
    onDisconnected: (err) => {
      if (obsTransportMode !== 'direct') return;
      isConnected = false;
      statusPill.textContent = '切断 (再接続中)';
      statusPill.className = '';
      updateActionButtons();
      maybeShowTokenModalOnFailure(err);
    }
  });

  function startDirectObsClient() {
    if (directClientStarted) return;
    obsTransportMode = 'direct';
    directClientStarted = true;
    obsClient.connect();
  }

  function startHubObsClient() {
    if (hubClientStarted) return;
    const hubApi = window.OBSWidgetsHubClient;
    if (!hubApi || typeof hubApi.createObsHubClient !== 'function') {
      startDirectObsClient();
      return;
    }
    obsTransportMode = 'hub';
    hubClientStarted = true;
    const hc = hubApi.createObsHubClient({
      events: [],
      onSnapshot: (snap) => {
        if (hubClient !== hc || obsTransportMode !== 'hub') return;
        const ui = typeof hc.getUiState === 'function' ? hc.getUiState() : null;
        const snapState = snap && snap.state;
        if (snapState === 'connected' && (!ui || ui.transportConnected !== false)) {
          applyHubConnectedState(snap.epoch);
        } else {
          applyHubDisconnectedState(snapState, snap && snap.last_error);
        }
      },
      onStateChange: (nextState, meta) => {
        if (hubClient !== hc || obsTransportMode !== 'hub') return;
        const ui = typeof hc.getUiState === 'function' ? hc.getUiState() : null;
        if (nextState === 'connected' && (!ui || ui.transportConnected !== false)) {
          const ep = meta && meta.snapshot && Number.isInteger(meta.snapshot.epoch)
            ? meta.snapshot.epoch
            : hc.serverEpoch;
          applyHubConnectedState(ep);
        } else {
          applyHubDisconnectedState(nextState, meta && meta.error);
        }
      },
      onUiStateChange: (ui) => {
        if (hubClient !== hc || obsTransportMode !== 'hub') return;
        if (!ui.hubConnected && isConnected) {
          applyHubDisconnectedState(ui.hubState, ui.lastError);
        }
      },
      onError: (errInfo) => {
        if (hubClient !== hc || obsTransportMode !== 'hub') return;
        if (errInfo && errInfo.category === 'unauthorized') {
          applyHubDisconnectedState('auth_failed', errInfo);
        }
      },
      onFallback: (info) => {
        const reason = (info && info.reason) || 'unknown';
        const detail = info && info.message ? `: ${info.message}` : '';
        try {
          console.warn(`[ChatCanvas Pad] OBS Hub fallback (${reason})${detail}`);
        } catch (_) {}
        if (info && info.recoverable === false) {
          if (reason === 'unauthorized') {
            if (hubClient === hc) {
              hc.disconnect();
            }
            applyHubDisconnectedState('auth_failed', {
              category: 'unauthorized',
              message: info.message || 'unauthorized'
            });
            return;
          }
          if (hubClient === hc) {
            hc.disconnect();
            hubClient = null;
          }
          startDirectObsClient();
        }
      }
    });
    hubClient = hc;
    hc.connect();
  }

  window.addEventListener('beforeunload', () => {
    obsTransportInitEpoch += 1;
    hubInputsEpoch += 1;
    if (hubClient && typeof hubClient.disconnect === 'function') {
      try { hubClient.disconnect(); } catch (_) {}
      hubClient = null;
    }
  });

  if (btnApiToken) {
    btnApiToken.addEventListener('click', async () => {
      if (apiTokenInput && typeof window.getWidgetApiToken === 'function') {
        const current = await window.getWidgetApiToken();
        if (current && !apiTokenInput.value) {
          apiTokenInput.value = current;
        }
      }
      openTokenModal('');
    });
  }

  if (btnTokenClose) {
    btnTokenClose.addEventListener('click', () => {
      tokenApplyPending = false;
      closeTokenModal();
    });
  }

  if (tokenModalForm) {
    tokenModalForm.addEventListener('submit', (e) => {
      e.preventDefault();
      const token = (apiTokenInput && apiTokenInput.value || '').trim();
      if (typeof window.setWidgetApiToken === 'function') {
        window.setWidgetApiToken(token);
      }
      if (typeof obsClient.resetPasswordCache === 'function') {
        obsClient.resetPasswordCache();
      }
      tokenApplyPending = true;
      closeTokenModal();
      if (obsTransportMode === 'hub' && hubClient) {
        hubClient.disconnect();
        hubClient.connect();
      } else {
        obsClient.connect();
      }
    });
  }

  selectSource.addEventListener('change', () => {
    cancelAnnotateStroke();
    if (selectSource.value) {
      try {
        localStorage.setItem(SOURCE_STORAGE_KEYS.selected, selectSource.value);
      } catch (_) {}
      updateSourceFilterUI();
      if (padMode === 'annotate' && !(liveState && liveState.active)) {
        fetchAnnotatePreviewScreenshot();
      }
    }
  });

  if (btnFavSource) {
    btnFavSource.addEventListener('click', () => {
      const cur = selectSource.value;
      if (!cur) return;
      if (favoriteSources.includes(cur)) {
        favoriteSources = favoriteSources.filter(s => s !== cur);
      } else {
        favoriteSources.push(cur);
      }
      saveFavoriteSources(favoriteSources);
      populateSourceDropdown(rawObsInputs);
    });
  }

  if (btnFilterSource) {
    btnFilterSource.addEventListener('click', () => {
      filterCaptureOnly = !filterCaptureOnly;
      saveFilterCaptureOnly(filterCaptureOnly);
      populateSourceDropdown(rawObsInputs);
    });
  }

  // 他端末からの共有・共有解除を反映するため、タブ復帰・フォーカス時に再同期する
  window.addEventListener('focus', () => {
    fetchServerShareState();
  });
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) {
      if (cancelActiveDrag()) {
        renderPreview();
      }
      cancelAnnotateStroke();
    } else {
      fetchServerShareState();
    }
  });

  // 初期化: サーバーの公開状態を取得し、OBS Hub (既定 ON) または直接接続へ接続する
  // (?obs_hub=0 / obs_hub_enabled: false / 非回復フォールバック時のみ旧直接接続へ切り戻し)
  renderPreview();
  fetchServerShareState();

  const hubApi = window.OBSWidgetsHubClient;
  const hasHubClient = Boolean(
    hubApi &&
    typeof hubApi.createObsHubClient === 'function' &&
    typeof hubApi.resolveObsHubEnabled === 'function'
  );
  const explicitHubOptIn = hasHubClient ? hubApi.resolveObsHubEnabled({ defaultEnabled: null }) : false;
  const env = window.OBSWidgetsEnv || {};

  if (!hasHubClient || explicitHubOptIn === false) {
    startDirectObsClient();
  } else if (explicitHubOptIn === true) {
    startHubObsClient();
  } else if (env.configReady && typeof env.configReady.then === 'function') {
    const initEpoch = ++obsTransportInitEpoch;
    env.configReady
      .then((sData) => {
        if (initEpoch !== obsTransportInitEpoch) return;
        if (hubApi.resolveObsHubEnabled({ serverConfig: sData, defaultEnabled: true })) {
          startHubObsClient();
        } else {
          startDirectObsClient();
        }
      })
      .catch(() => {
        if (initEpoch !== obsTransportInitEpoch) return;
        startHubObsClient();
      });
  } else {
    startHubObsClient();
  }
})();
