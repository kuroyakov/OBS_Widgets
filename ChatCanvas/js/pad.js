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

  const wsHost = (location.hostname && location.hostname !== '') ? location.hostname : 'localhost';
  const OBS_CONFIG = {
    address: (window.OBSWidgetsEnv && window.OBSWidgetsEnv.OBS_DEFAULT_ADDRESS) || `ws://${wsHost}:4455`,
    password: (window.OBSWidgetsEnv && window.OBSWidgetsEnv.OBS_DEFAULT_PASSWORD) || '',
    screenshotMaxWidth: 1920,
    screenshotMaxHeight: 1080,
    screenshotQuality: 90,
    shareMimeType: 'image/jpeg',
    shareQuality: 0.9
  };

  // WebCanvas (telestrator_*) と衝突しない専用 localStorage キー
  const SOURCE_STORAGE_KEYS = {
    selected: 'chatcanvas_selected_source',
    favorites: 'chatcanvas_favorite_sources_v1',
    filterCaptureOnly: 'chatcanvas_filter_capture_only_v1'
  };

  const selectSource = document.getElementById('select-source');
  const btnFavSource = document.getElementById('btn-fav-source');
  const btnFilterSource = document.getElementById('btn-filter-source');
  const btnCapture = document.getElementById('btn-capture');
  const statusPill = document.getElementById('status-pill');
  const btnApiToken = document.getElementById('btn-api-token');

  const btnModeHide = document.getElementById('btn-mode-hide');
  const btnModeReveal = document.getElementById('btn-mode-reveal');
  const selectBlurStyle = document.getElementById('select-blur-style');
  const btnUndo = document.getElementById('btn-undo');
  const btnRedo = document.getElementById('btn-redo');
  const btnClearBlur = document.getElementById('btn-clear-blur');
  const blurCountEl = document.getElementById('blur-count');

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

  const tokenModal = document.getElementById('token-modal');
  const tokenModalForm = document.getElementById('token-modal-form');
  const apiTokenInput = document.getElementById('api-token-input');
  const tokenModalMsg = document.getElementById('token-modal-msg');
  const btnTokenClose = document.getElementById('btn-token-close');

  let obs = null;
  let isConnected = false;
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

  // 非同期操作の排他・世代管理
  let isFetchingScreenshot = false;
  let captureSeq = 0;
  let isShareBusy = false;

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
    const hasDraft = Boolean(draftBaseImage);
    const activeHistory = getActiveHistory();
    const rectCount = activeHistory.count();
    const isReveal = blurMode === Blur.BLUR_MODES.REVEAL;
    const revealEmpty = isRevealEmpty();
    const isUnblurredHide = hasDraft && !isReveal && blurHistories[Blur.BLUR_MODES.HIDE].count() === 0;
    const isBusy = isShareBusy || isFetchingScreenshot;

    if (btnCapture) {
      btnCapture.disabled = !isConnected || !selectSource.value || isBusy;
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
      const isLive = Boolean(liveState && liveState.active);
      shareStatusPill.textContent = isLive ? '配信中（共有中）' : '未共有';
      shareStatusPill.classList.toggle('live', isLive);
    }
    if (draftDirtyBadge) {
      draftDirtyBadge.hidden = !(hasDraft && draftDirty);
    }
    if (btnShare) {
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
      btnUnshare.disabled = !(liveState && liveState.active) || isShareBusy;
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

  function renderPreview() {
    if (!draftBaseImage) {
      if (canvasStage) canvasStage.hidden = true;
      if (emptyGuide) emptyGuide.hidden = false;
      updateActionButtons();
      return;
    }

    if (canvasStage) canvasStage.hidden = false;
    if (emptyGuide) emptyGuide.hidden = true;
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
    if (draftBaseImage) {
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

  async function captureSourceScreenshot() {
    if (!isConnected || !obs) {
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
    if (cancelActiveDrag()) {
      renderPreview();
    } else {
      updateActionButtons();
    }

    try {
      const res = await obs.call('GetSourceScreenshot', {
        sourceName: targetSource,
        imageFormat: 'jpeg',
        imageWidth: OBS_CONFIG.screenshotMaxWidth,
        imageHeight: OBS_CONFIG.screenshotMaxHeight,
        imageCompressionQuality: OBS_CONFIG.screenshotQuality
      });
      if (mySeq !== captureSeq) return;
      if (!res || !res.imageData) {
        showNotice('ソースから画像を取得できませんでした（ソースが非表示または未準備の可能性があります）。', 'error');
        return;
      }
      const decodedImg = await loadImageElement(res.imageData);
      if (mySeq !== captureSeq) return;

      // 下書きのみ更新する。公開中 (liveState / overlay) は一切変更しない
      cancelActiveDrag();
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
      showNotice('共有を解除し、配信（overlay）を空白に戻しました。', 'info');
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
    if (err.code === 4009) return true;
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

  const obsClient = window.OBSWidgetsClient.createManagedObsClient({
    addresses: (window.OBSWidgetsEnv && window.OBSWidgetsEnv.OBS_FALLBACK_ADDRESSES) || [OBS_CONFIG.address],
    password: OBS_CONFIG.password,
    reconnectDelayMs: 3000,
    onConnected: async (connectedObs) => {
      obs = connectedObs;
      isConnected = true;
      tokenApplyPending = false;
      tokenModalAutoShown = false;
      closeTokenModal();
      statusPill.textContent = '接続完了';
      statusPill.className = 'connected';
      updateActionButtons();

      const res = await obs.call('GetInputList').catch(() => null);
      if (res && Array.isArray(res.inputs)) {
        populateSourceDropdown(res.inputs);
      }
    },
    onDisconnected: (err) => {
      isConnected = false;
      statusPill.textContent = '切断 (再接続中)';
      statusPill.className = '';
      updateActionButtons();
      maybeShowTokenModalOnFailure(err);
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
      obsClient.connect();
    });
  }

  selectSource.addEventListener('change', () => {
    if (selectSource.value) {
      try {
        localStorage.setItem(SOURCE_STORAGE_KEYS.selected, selectSource.value);
      } catch (_) {}
      updateSourceFilterUI();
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
    if (!document.hidden) {
      fetchServerShareState();
    }
  });

  // 初期化: サーバーの公開状態を取得し、OBS へ接続する（自動キャプチャは行わない）
  updateActionButtons();
  fetchServerShareState();
  obsClient.connect();
})();
