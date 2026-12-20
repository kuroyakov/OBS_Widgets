// ========================================================
// 配信者モード専用コントローラ (js/streamer-mode.js / Issue #118)
// 通常モード (?mode=streamer 以外) では先頭で即 return し完全に不活性。
// ========================================================
(() => {
  'use strict';

  if (typeof VIEWER_MODE === 'undefined' || !VIEWER_MODE.isStreamer) {
    return;
  }

  const SCROLL_BOTTOM_THRESHOLD_PX = 40;
  const AWAY_POLL_INTERVAL_MS = 5000;
  const OBS_RESYNC_INTERVAL_MS = 10000;
  const INTERMISSION_CONFIRM_MS = 3000;
  const DROPPED_FRAME_WARN_RATIO = 0.02;

  const attachedObsInstances = new WeakSet();

  const state = {
    // タイムライン状態
    isFollowing: true,
    unreadCount: 0,
    filterMode: 'all', // 'all' | 'events'
    readMarkerEl: null,

    // OBS 状態
    obsTransportMode: 'pending', // 'pending' | 'hub' | 'direct'
    obsTransportInitEpoch: 0,
    hubClient: null,
    hubClientBorrowed: false,
    hubClientUnsub: null,
    hubClientStarted: false,
    obsConnected: false,
    obsGen: 0,
    isStreaming: false,
    streamDurationMs: 0,
    streamDurationSyncedAt: 0,
    currentScene: '',
    availableScenes: [],
    verticalActive: false,
    extraStreamOutputs: [],
    healthWarnText: '',

    // 離席状態 (GET/POST /api/away-state)
    awaySupported: true,
    awayLoaded: false,
    awayActive: false,
    awayGen: 0,
    awayInFlight: false,

    // サーバー到達性
    ytServerOk: true,
    tcServerOk: true,
    awayServerOk: true,

    // タイマー参照
    elapsedTimer: null,
    obsResyncTimer: null,
    awayPollTimer: null,
    intermissionConfirmTimer: null,
    intermissionConfirming: false,
    intermissionInFlight: false,
    drawerOpen: false,
    stopInFlight: false
  };

  // DOM 要素参照
  const dom = {};

  function getApiBase() {
    if (typeof API_BASE === 'string') return API_BASE;
    return '';
  }

  function getAuthFetch() {
    if (typeof authFetch === 'function') return authFetch;
    if (typeof window !== 'undefined' && typeof window.authFetch === 'function') return window.authFetch;
    return fetch;
  }

  function getIntermissionSceneName() {
    const envNames = (window.OBSWidgetsEnv && window.OBSWidgetsEnv.OBS_SCENE_NAMES) || {};
    const localNames = (window.OBS_LOCAL_ENV && window.OBS_LOCAL_ENV.OBS_SCENE_NAMES) || {};
    const raw = (localNames.intermission !== undefined && localNames.intermission !== null && String(localNames.intermission).trim() !== '')
      ? localNames.intermission
      : (envNames.intermission || '');
    return String(raw || '').trim();
  }

  function formatDurationHHMMSS(ms) {
    const totalSec = Math.max(0, Math.floor(Number(ms || 0) / 1000));
    const h = Math.floor(totalSec / 3600);
    const m = Math.floor((totalSec % 3600) / 60);
    const s = totalSec % 60;
    return `${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
  }

  function isExtraStreamOutput(output) {
    if (!output || typeof output !== 'object') return false;
    const name = String(output.outputName || '');
    const kind = String(output.outputKind || '');
    if (!name || name === 'adv_stream' || name === 'simple_stream') return false;
    const combined = `${name} ${kind}`;
    if (/virtualcam|replay|backtrack|record|file_output|archive/i.test(combined)) {
      return false;
    }
    const flags = output.outputFlags || {};
    if (flags.OBS_OUTPUT_SERVICE) return true;
    return /vertical|aitum|multi|rtmp/i.test(combined);
  }

  function buildDom() {
    const stageEl = document.getElementById('viewer-stage');
    if (!document.body || !stageEl) return;

    // 1. ステータスヘッダー
    const header = document.createElement('header');
    header.id = 'streamer-header';

    const statusGroup = document.createElement('div');
    statusGroup.className = 'sm-header-group sm-header-status';

    const liveBadge = document.createElement('span');
    liveBadge.id = 'sm-live-badge';
    liveBadge.className = 'sm-badge';
    liveBadge.textContent = '--';

    const elapsedEl = document.createElement('span');
    elapsedEl.id = 'sm-elapsed';
    elapsedEl.className = 'sm-elapsed';
    elapsedEl.textContent = '--:--:--';

    const sceneEl = document.createElement('span');
    sceneEl.id = 'sm-scene';
    sceneEl.className = 'sm-scene';
    sceneEl.textContent = 'Scene: --';

    const verticalEl = document.createElement('span');
    verticalEl.id = 'sm-vertical';
    verticalEl.className = 'sm-badge';
    verticalEl.textContent = '縦: --';

    const healthWarnEl = document.createElement('span');
    healthWarnEl.id = 'sm-health-warn';
    healthWarnEl.className = 'sm-badge is-warn';
    healthWarnEl.hidden = true;

    const dotsWrap = document.createElement('div');
    dotsWrap.id = 'sm-dots';
    dotsWrap.className = 'sm-dots';

    const dotDefs = [
      { key: 'obs', label: 'OBS' },
      { key: 'irc', label: 'IRC' },
      { key: 'eventsub', label: 'ES' },
      { key: 'yt', label: 'YT' },
      { key: 'tc', label: 'TC' },
      { key: 'server', label: 'SRV' }
    ];
    dom.dots = {};
    for (const def of dotDefs) {
      const item = document.createElement('span');
      item.className = 'sm-dot-item';
      const dot = document.createElement('span');
      dot.className = 'sm-dot';
      dot.id = `sm-dot-${def.key}`;
      const lbl = document.createElement('span');
      lbl.textContent = def.label;
      item.appendChild(dot);
      item.appendChild(lbl);
      dotsWrap.appendChild(item);
      dom.dots[def.key] = dot;
    }

    statusGroup.appendChild(liveBadge);
    statusGroup.appendChild(elapsedEl);
    statusGroup.appendChild(sceneEl);
    statusGroup.appendChild(verticalEl);
    statusGroup.appendChild(healthWarnEl);
    statusGroup.appendChild(dotsWrap);

    const actionsGroup = document.createElement('div');
    actionsGroup.className = 'sm-header-group sm-header-actions';

    const filterGroup = document.createElement('div');
    filterGroup.className = 'sm-filter-group';

    const btnFilterAll = document.createElement('button');
    btnFilterAll.type = 'button';
    btnFilterAll.id = 'sm-filter-all';
    btnFilterAll.className = 'sm-btn';
    btnFilterAll.textContent = 'すべて';
    btnFilterAll.setAttribute('aria-pressed', 'true');

    const btnFilterEvents = document.createElement('button');
    btnFilterEvents.type = 'button';
    btnFilterEvents.id = 'sm-filter-events';
    btnFilterEvents.className = 'sm-btn';
    btnFilterEvents.textContent = 'イベントのみ';
    btnFilterEvents.setAttribute('aria-pressed', 'false');

    filterGroup.appendChild(btnFilterAll);
    filterGroup.appendChild(btnFilterEvents);

    const btnReadMarker = document.createElement('button');
    btnReadMarker.type = 'button';
    btnReadMarker.id = 'sm-btn-read-marker';
    btnReadMarker.className = 'sm-btn';
    btnReadMarker.textContent = '既読ライン';

    const linkController = document.createElement('a');
    linkController.id = 'sm-link-controller';
    linkController.className = 'sm-btn';
    linkController.href = '/Controller/';
    linkController.textContent = 'Controller';
    linkController.hidden = true;

    const btnDrawer = document.createElement('button');
    btnDrawer.type = 'button';
    btnDrawer.id = 'sm-btn-drawer';
    btnDrawer.className = 'sm-btn sm-btn-danger-outline';
    btnDrawer.textContent = '緊急操作';
    btnDrawer.setAttribute('aria-expanded', 'false');

    actionsGroup.appendChild(filterGroup);
    actionsGroup.appendChild(btnReadMarker);
    actionsGroup.appendChild(linkController);
    actionsGroup.appendChild(btnDrawer);

    header.appendChild(statusGroup);
    header.appendChild(actionsGroup);

    // 2. ローカルサーバー警告バナー
    const serverBanner = document.createElement('div');
    serverBanner.id = 'sm-server-banner';
    serverBanner.setAttribute('role', 'alert');
    serverBanner.textContent = 'ローカルサーバーに接続できません（再起動後に自動復帰します）';
    serverBanner.hidden = true;

    // 3. メイン領域（既存 #viewer-stage を移動＋最新へ戻るピル）
    const main = document.createElement('main');
    main.id = 'streamer-main';

    const scrollLatestBtn = document.createElement('button');
    scrollLatestBtn.type = 'button';
    scrollLatestBtn.id = 'sm-scroll-latest';
    scrollLatestBtn.textContent = '最新へ戻る';
    scrollLatestBtn.hidden = true;

    // 4. 緊急操作ドロワー（折りたたみ式、通常時は閉じる）
    const drawerBackdrop = document.createElement('div');
    drawerBackdrop.id = 'sm-drawer-backdrop';
    drawerBackdrop.hidden = true;

    const drawer = document.createElement('aside');
    drawer.id = 'sm-drawer';
    drawer.setAttribute('aria-label', '緊急操作ドロワー');
    drawer.hidden = true;

    const drawerHeader = document.createElement('div');
    drawerHeader.className = 'sm-drawer-header';
    const drawerTitle = document.createElement('span');
    drawerTitle.className = 'sm-drawer-title';
    drawerTitle.textContent = '緊急操作';
    const btnCloseDrawer = document.createElement('button');
    btnCloseDrawer.type = 'button';
    btnCloseDrawer.id = 'sm-btn-drawer-close';
    btnCloseDrawer.className = 'sm-btn';
    btnCloseDrawer.textContent = '閉じる';
    drawerHeader.appendChild(drawerTitle);
    drawerHeader.appendChild(btnCloseDrawer);
    drawer.appendChild(drawerHeader);

    // 緊急操作 1: 離席トグル
    const awaySection = document.createElement('section');
    awaySection.id = 'sm-away-section';
    awaySection.className = 'sm-drawer-section';
    const awayLabel = document.createElement('div');
    awayLabel.className = 'sm-drawer-section-label';
    awayLabel.textContent = '離席モード';
    const btnAway = document.createElement('button');
    btnAway.type = 'button';
    btnAway.id = 'sm-btn-away';
    btnAway.className = 'sm-action-btn';
    btnAway.textContent = '離席状態を確認中...';
    btnAway.disabled = true;
    awaySection.appendChild(awayLabel);
    awaySection.appendChild(btnAway);
    drawer.appendChild(awaySection);

    // 緊急操作 2: 中断用シーン切替（2段階確認）
    const intermissionSection = document.createElement('section');
    intermissionSection.id = 'sm-intermission-section';
    intermissionSection.className = 'sm-drawer-section';
    const intermissionLabel = document.createElement('div');
    intermissionLabel.className = 'sm-drawer-section-label';
    intermissionLabel.textContent = '中断用シーン切替';
    const btnIntermission = document.createElement('button');
    btnIntermission.type = 'button';
    btnIntermission.id = 'sm-btn-intermission';
    btnIntermission.className = 'sm-action-btn';
    btnIntermission.textContent = '中断用シーンへ切替';
    btnIntermission.disabled = true;
    const intermissionHint = document.createElement('div');
    intermissionHint.id = 'sm-intermission-hint';
    intermissionHint.className = 'sm-drawer-hint';
    intermissionHint.textContent = '2回タップで切替を実行します';
    intermissionSection.appendChild(intermissionLabel);
    intermissionSection.appendChild(btnIntermission);
    intermissionSection.appendChild(intermissionHint);
    drawer.appendChild(intermissionSection);

    // 緊急操作 3: 緊急配信停止（2段階確認モーダル）
    const stopSection = document.createElement('section');
    stopSection.id = 'sm-stop-stream-section';
    stopSection.className = 'sm-drawer-section';
    const stopLabel = document.createElement('div');
    stopLabel.className = 'sm-drawer-section-label';
    stopLabel.textContent = '緊急配信停止';
    const btnStopStream = document.createElement('button');
    btnStopStream.type = 'button';
    btnStopStream.id = 'sm-btn-stop-stream';
    btnStopStream.className = 'sm-action-btn is-danger';
    btnStopStream.textContent = '緊急配信停止...';
    btnStopStream.disabled = true;
    const stopHint = document.createElement('div');
    stopHint.className = 'sm-drawer-hint';
    stopHint.textContent = '縦型・追加出力を停止した後に本配信を停止します（確認モーダルあり）';
    stopSection.appendChild(stopLabel);
    stopSection.appendChild(btnStopStream);
    stopSection.appendChild(stopHint);
    drawer.appendChild(stopSection);

    // 5. 緊急配信停止 2段階確認モーダル
    const stopModal = document.createElement('div');
    stopModal.id = 'sm-stop-modal';
    stopModal.setAttribute('role', 'dialog');
    stopModal.setAttribute('aria-modal', 'true');
    stopModal.hidden = true;

    const modalCard = document.createElement('div');
    modalCard.className = 'sm-modal-card';
    const modalTitle = document.createElement('div');
    modalTitle.className = 'sm-modal-title';
    modalTitle.textContent = '緊急配信停止の確認';
    const modalDesc = document.createElement('div');
    modalDesc.className = 'sm-modal-desc';
    modalDesc.textContent = '実行すると稼働中の縦型・追加出力を停止し、続けて OBS の配信を停止します。';

    const modalCheckLabel = document.createElement('label');
    modalCheckLabel.className = 'sm-modal-check';
    const modalCheck = document.createElement('input');
    modalCheck.type = 'checkbox';
    modalCheck.id = 'sm-stop-confirm-chk';
    const modalCheckText = document.createElement('span');
    modalCheckText.textContent = '横型・縦型ストリームを停止する';
    modalCheckLabel.appendChild(modalCheck);
    modalCheckLabel.appendChild(modalCheckText);

    const modalActions = document.createElement('div');
    modalActions.className = 'sm-modal-actions';
    const btnModalCancel = document.createElement('button');
    btnModalCancel.type = 'button';
    btnModalCancel.id = 'sm-stop-confirm-cancel';
    btnModalCancel.className = 'sm-btn';
    btnModalCancel.textContent = 'キャンセル';
    const btnModalExec = document.createElement('button');
    btnModalExec.type = 'button';
    btnModalExec.id = 'sm-stop-confirm-exec';
    btnModalExec.className = 'sm-action-btn is-danger';
    btnModalExec.style.width = 'auto';
    btnModalExec.textContent = '配信を停止する';
    btnModalExec.disabled = true;

    modalActions.appendChild(btnModalCancel);
    modalActions.appendChild(btnModalExec);

    modalCard.appendChild(modalTitle);
    modalCard.appendChild(modalDesc);
    modalCard.appendChild(modalCheckLabel);
    modalCard.appendChild(modalActions);
    stopModal.appendChild(modalCard);

    // body へマウント
    document.body.insertBefore(header, document.body.firstChild);
    document.body.insertBefore(serverBanner, header.nextSibling);
    document.body.insertBefore(main, serverBanner.nextSibling);
    main.appendChild(stageEl);
    main.appendChild(scrollLatestBtn);
    document.body.appendChild(drawerBackdrop);
    document.body.appendChild(drawer);
    document.body.appendChild(stopModal);

    Object.assign(dom, {
      stage: stageEl,
      header,
      liveBadge,
      elapsedEl,
      sceneEl,
      verticalEl,
      healthWarnEl,
      btnFilterAll,
      btnFilterEvents,
      btnReadMarker,
      linkController,
      btnDrawer,
      serverBanner,
      scrollLatestBtn,
      drawerBackdrop,
      drawer,
      btnCloseDrawer,
      awaySection,
      btnAway,
      intermissionSection,
      btnIntermission,
      intermissionHint,
      stopSection,
      btnStopStream,
      stopModal,
      modalCheck,
      btnModalCancel,
      btnModalExec
    });
  }

  function setDot(key, status) {
    const el = dom.dots && dom.dots[key];
    if (!el) return;
    el.className = status ? `sm-dot ${status}` : 'sm-dot';
  }

  function updateServerBanner() {
    const serverOk = state.ytServerOk && state.tcServerOk && state.awayServerOk;
    if (dom.serverBanner) {
      dom.serverBanner.hidden = serverOk;
    }
    setDot('server', serverOk ? 'ok' : 'err');
  }

  function updateScrollPill() {
    if (!dom.scrollLatestBtn) return;
    if (state.isFollowing) {
      dom.scrollLatestBtn.hidden = true;
    } else {
      dom.scrollLatestBtn.hidden = false;
      dom.scrollLatestBtn.textContent = state.unreadCount > 0
        ? `最新へ戻る（未読 ${state.unreadCount} 件）`
        : '最新へ戻る';
    }
  }

  function scrollToLatest() {
    state.isFollowing = true;
    state.unreadCount = 0;
    if (dom.stage) {
      dom.stage.scrollTop = dom.stage.scrollHeight;
    }
    updateScrollPill();
  }

  function setFilter(mode) {
    const next = (mode === 'events') ? 'events' : 'all';
    state.filterMode = next;
    if (dom.stage) {
      dom.stage.classList.toggle('filter-events-only', next === 'events');
    }
    if (dom.btnFilterAll) {
      dom.btnFilterAll.setAttribute('aria-pressed', next === 'all' ? 'true' : 'false');
    }
    if (dom.btnFilterEvents) {
      dom.btnFilterEvents.setAttribute('aria-pressed', next === 'events' ? 'true' : 'false');
    }
    if (state.isFollowing && dom.stage) {
      dom.stage.scrollTop = dom.stage.scrollHeight;
    }
  }

  function insertReadMarker() {
    if (!dom.stage) return null;
    if (!state.readMarkerEl) {
      const marker = document.createElement('div');
      marker.id = 'sm-read-marker';
      marker.className = 'read-marker';
      const span = document.createElement('span');
      span.textContent = 'ここまで既読';
      marker.appendChild(span);
      state.readMarkerEl = marker;
    }
    // 既存の 1 本を最新位置（末尾）へ移動する
    dom.stage.appendChild(state.readMarkerEl);
    if (state.isFollowing) {
      dom.stage.scrollTop = dom.stage.scrollHeight;
    }
    return state.readMarkerEl;
  }

  function markCardDeleted(card) {
    if (!card) return;
    card.classList.add('is-deleted');
    const header = card.querySelector('.comment-header');
    const targetParent = header || card;
    if (!card.querySelector('.deleted-tag')) {
      const tag = document.createElement('span');
      tag.className = 'deleted-tag';
      tag.textContent = '[削除済]';
      targetParent.appendChild(tag);
    }
  }

  function setDrawerOpen(open) {
    state.drawerOpen = Boolean(open);
    if (dom.drawer) dom.drawer.hidden = !state.drawerOpen;
    if (dom.drawerBackdrop) dom.drawerBackdrop.hidden = !state.drawerOpen;
    if (dom.btnDrawer) dom.btnDrawer.setAttribute('aria-expanded', state.drawerOpen ? 'true' : 'false');
    if (!state.drawerOpen) {
      resetIntermissionConfirm();
    }
  }

  function resetIntermissionConfirm() {
    if (state.intermissionConfirmTimer !== null) {
      clearTimeout(state.intermissionConfirmTimer);
      state.intermissionConfirmTimer = null;
    }
    state.intermissionConfirming = false;
    updateIntermissionUi();
  }

  function updateIntermissionUi() {
    if (!dom.intermissionSection || !dom.btnIntermission) return;
    const sceneName = getIntermissionSceneName();
    if (!sceneName) {
      dom.intermissionSection.hidden = true;
      return;
    }
    const sceneExistsInObs = state.obsConnected && (
      state.availableScenes.length === 0 || state.availableScenes.includes(sceneName)
    );
    if (state.obsConnected && state.availableScenes.length > 0 && !sceneExistsInObs) {
      dom.intermissionSection.hidden = true;
      return;
    }
    dom.intermissionSection.hidden = false;
    dom.btnIntermission.disabled = !state.obsConnected || state.intermissionInFlight;
    dom.btnIntermission.classList.toggle('is-confirming', state.intermissionConfirming);
    if (state.intermissionConfirming) {
      dom.btnIntermission.textContent = `もう一度タップで「${sceneName}」へ切替 (3秒以内)`;
    } else {
      dom.btnIntermission.textContent = `「${sceneName}」へ切替`;
    }
  }

  function updateStopStreamUi() {
    if (!dom.btnStopStream) return;
    const canStop = state.obsConnected && (state.isStreaming || state.verticalActive) && !state.stopInFlight;
    dom.btnStopStream.disabled = !canStop;
  }

  function closeStopModal() {
    if (dom.stopModal) dom.stopModal.hidden = true;
    if (dom.modalCheck) dom.modalCheck.checked = false;
    if (dom.btnModalExec) dom.btnModalExec.disabled = true;
  }

  function renderElapsed() {
    if (!dom.elapsedEl) return;
    if (!state.obsConnected || !state.isStreaming) {
      dom.elapsedEl.textContent = '--:--:--';
      return;
    }
    const delta = state.streamDurationSyncedAt > 0
      ? Math.max(0, Date.now() - state.streamDurationSyncedAt)
      : 0;
    dom.elapsedEl.textContent = formatDurationHHMMSS(state.streamDurationMs + delta);
  }

  function stopElapsedTimer() {
    if (state.elapsedTimer !== null) {
      clearInterval(state.elapsedTimer);
      state.elapsedTimer = null;
    }
  }

  function startElapsedTimer() {
    stopElapsedTimer();
    renderElapsed();
    state.elapsedTimer = setInterval(renderElapsed, 1000);
  }

  function renderObsHeader() {
    setDot('obs', state.obsConnected ? 'ok' : 'err');
    if (dom.liveBadge) {
      if (!state.obsConnected) {
        dom.liveBadge.textContent = '--';
        dom.liveBadge.className = 'sm-badge';
      } else if (state.isStreaming) {
        dom.liveBadge.textContent = 'ON AIR';
        dom.liveBadge.className = 'sm-badge is-live';
      } else {
        dom.liveBadge.textContent = 'OFFLINE';
        dom.liveBadge.className = 'sm-badge is-offline';
      }
    }
    if (dom.sceneEl) {
      dom.sceneEl.textContent = state.obsConnected && state.currentScene
        ? `Scene: ${state.currentScene}`
        : 'Scene: --';
    }
    if (dom.verticalEl) {
      if (!state.obsConnected) {
        dom.verticalEl.textContent = '縦: --';
        dom.verticalEl.className = 'sm-badge';
      } else if (state.verticalActive) {
        dom.verticalEl.textContent = '縦: ON';
        dom.verticalEl.className = 'sm-badge is-on';
      } else {
        dom.verticalEl.textContent = '縦: OFF';
        dom.verticalEl.className = 'sm-badge';
      }
    }
    if (dom.healthWarnEl) {
      if (state.obsConnected && state.healthWarnText) {
        dom.healthWarnEl.textContent = state.healthWarnText;
        dom.healthWarnEl.hidden = false;
      } else {
        dom.healthWarnEl.hidden = true;
      }
    }
    renderElapsed();
    updateIntermissionUi();
    updateStopStreamUi();
  }

  function evaluateHealthWarning(streamStatus, stats) {
    if (!state.isStreaming) return '';
    const total = Number((streamStatus && streamStatus.outputTotalFrames) || (stats && stats.outputTotalFrames) || 0);
    const skipped = Number((streamStatus && streamStatus.outputSkippedFrames) || (stats && stats.outputSkippedFrames) || 0);
    const congestion = Number((streamStatus && streamStatus.outputCongestion) || 0);
    if (total >= 60 && (skipped / total) >= DROPPED_FRAME_WARN_RATIO) {
      const pct = ((skipped / total) * 100).toFixed(1);
      return `⚠ ドロップ ${pct}%`;
    }
    if (congestion >= 0.5) {
      return `⚠ 回線輻輳`;
    }
    return '';
  }

  async function callObsCommand(requestType, requestData) {
    if (state.obsTransportMode === 'hub') {
      const hc = state.hubClient;
      if (!hc || !hc.connected || typeof hc.sendCommand !== 'function') {
        return null;
      }
      const res = await hc.sendCommand(requestType, requestData || {});
      if (!res || res.stale) return null;
      if (res.ok !== true) {
        const msg = (res.error && res.error.message) || `OBS Hub command failed: ${requestType}`;
        throw new Error(msg);
      }
      return res.data || {};
    }
    const client = window.CommentViewerObsClient;
    if (!client || !client.connected) return null;
    return client.call(requestType, requestData);
  }

  async function syncObsStatus(expectedGen) {
    if (!state.obsConnected) return;
    if (state.obsTransportMode === 'hub') {
      if (!state.hubClient || !state.hubClient.connected) return;
      try {
        const [streamRes, outputRes, statsRes] = await Promise.all([
          callObsCommand('GetStreamStatus').catch(() => null),
          callObsCommand('GetOutputList').catch(() => null),
          callObsCommand('GetStats').catch(() => null)
        ]);
        if (expectedGen !== state.obsGen || !state.obsConnected || state.obsTransportMode !== 'hub') return;

        if (streamRes) {
          state.isStreaming = Boolean(streamRes.outputActive);
          state.streamDurationMs = Number(streamRes.outputDuration || 0);
          state.streamDurationSyncedAt = Date.now();
          if (state.isStreaming) {
            startElapsedTimer();
          } else {
            stopElapsedTimer();
          }
        }
        if (outputRes && Array.isArray(outputRes.outputs)) {
          const extra = outputRes.outputs.filter(isExtraStreamOutput);
          state.extraStreamOutputs = extra;
          state.verticalActive = extra.some(o => Boolean(o.outputActive));
        }
        state.healthWarnText = evaluateHealthWarning(streamRes, statsRes);
        renderObsHeader();
      } catch (e) {}
      return;
    }

    const client = window.CommentViewerObsClient;
    if (!client || !client.connected) return;
    try {
      const [streamRes, sceneRes, outputRes, sceneListRes, statsRes] = await Promise.all([
        client.call('GetStreamStatus').catch(() => null),
        client.call('GetCurrentProgramScene').catch(() => null),
        client.call('GetOutputList').catch(() => null),
        client.call('GetSceneList').catch(() => null),
        client.call('GetStats').catch(() => null)
      ]);
      if (expectedGen !== state.obsGen || !state.obsConnected || state.obsTransportMode !== 'direct') return;

      if (streamRes) {
        state.isStreaming = Boolean(streamRes.outputActive);
        state.streamDurationMs = Number(streamRes.outputDuration || 0);
        state.streamDurationSyncedAt = Date.now();
        if (state.isStreaming) {
          startElapsedTimer();
        } else {
          stopElapsedTimer();
        }
      }
      if (sceneRes && typeof sceneRes.currentProgramSceneName === 'string') {
        state.currentScene = sceneRes.currentProgramSceneName;
      }
      if (outputRes && Array.isArray(outputRes.outputs)) {
        const extra = outputRes.outputs.filter(isExtraStreamOutput);
        state.extraStreamOutputs = extra;
        state.verticalActive = extra.some(o => Boolean(o.outputActive));
      }
      if (sceneListRes && Array.isArray(sceneListRes.scenes)) {
        state.availableScenes = sceneListRes.scenes
          .map(s => (s && typeof s.sceneName === 'string') ? s.sceneName : '')
          .filter(Boolean);
      }
      state.healthWarnText = evaluateHealthWarning(streamRes, statsRes);
      renderObsHeader();
    } catch (e) {}
  }

  function attachObsListeners(instance) {
    if (!instance || typeof instance.on !== 'function' || attachedObsInstances.has(instance)) return;
    attachedObsInstances.add(instance);

    instance.on('StreamStateChanged', (ev) => {
      if (state.obsTransportMode !== 'direct' || !state.obsConnected) return;
      const active = Boolean(ev && ev.outputActive);
      state.isStreaming = active;
      if (active) {
        state.streamDurationMs = 0;
        state.streamDurationSyncedAt = Date.now();
        startElapsedTimer();
      } else {
        state.streamDurationMs = 0;
        state.streamDurationSyncedAt = 0;
        state.healthWarnText = '';
        stopElapsedTimer();
      }
      renderObsHeader();
      syncObsStatus(state.obsGen);
    });

    instance.on('CurrentProgramSceneChanged', (ev) => {
      if (state.obsTransportMode !== 'direct' || !state.obsConnected) return;
      if (ev && typeof ev.sceneName === 'string') {
        state.currentScene = ev.sceneName;
        renderObsHeader();
      }
    });

    instance.on('SceneListChanged', () => {
      if (state.obsTransportMode !== 'direct' || !state.obsConnected) return;
      syncObsStatus(state.obsGen);
    });
  }

  function stopObsResyncTimer() {
    if (state.obsResyncTimer !== null) {
      clearInterval(state.obsResyncTimer);
      state.obsResyncTimer = null;
    }
  }

  function startObsResyncTimer(gen) {
    stopObsResyncTimer();
    state.obsResyncTimer = setInterval(() => {
      if (state.obsConnected && state.obsGen === gen) {
        syncObsStatus(gen);
      }
    }, OBS_RESYNC_INTERVAL_MS);
  }

  function handleObsConnected(instance) {
    if (state.obsTransportMode !== 'direct') return;
    state.obsGen += 1;
    const gen = state.obsGen;
    state.obsConnected = true;
    attachObsListeners(instance);
    renderObsHeader();
    syncObsStatus(gen);
    startObsResyncTimer(gen);
  }

  function handleHubSnapshot(snap) {
    if (state.obsTransportMode !== 'hub') return;
    if (!snap || snap.state !== 'connected') {
      handleObsDisconnectedInternal();
      return;
    }
    const wasConnected = state.obsConnected;
    if (!wasConnected) {
      state.obsGen += 1;
      state.obsConnected = true;
    }
    const gen = state.obsGen;
    if (typeof snap.current_program_scene === 'string') {
      state.currentScene = snap.current_program_scene;
    }
    if (Array.isArray(snap.scenes)) {
      state.availableScenes = snap.scenes.filter(s => typeof s === 'string' && s);
    }
    if (snap.stream && typeof snap.stream === 'object') {
      const active = Boolean(snap.stream.active);
      state.isStreaming = active;
      state.streamDurationMs = active ? Number(snap.stream.duration_ms || 0) : 0;
      state.streamDurationSyncedAt = active ? Date.now() : 0;
      if (active) {
        startElapsedTimer();
      } else {
        state.healthWarnText = '';
        stopElapsedTimer();
      }
    }
    renderObsHeader();
    if (!wasConnected) {
      startObsResyncTimer(gen);
    }
    syncObsStatus(gen);
  }

  function handleObsDisconnectedInternal() {
    state.obsGen += 1;
    state.obsConnected = false;
    state.isStreaming = false;
    state.streamDurationMs = 0;
    state.streamDurationSyncedAt = 0;
    state.currentScene = '';
    state.availableScenes = [];
    state.verticalActive = false;
    state.extraStreamOutputs = [];
    state.healthWarnText = '';
    stopElapsedTimer();
    stopObsResyncTimer();
    resetIntermissionConfirm();
    closeStopModal();
    renderObsHeader();
  }

  function handleObsDisconnected() {
    if (state.obsTransportMode !== 'direct') return;
    handleObsDisconnectedInternal();
  }

  function activateDirectMode() {
    if (state.obsTransportMode === 'direct') return;
    state.obsTransportMode = 'direct';
    if (window.CommentViewerObsClient) {
      if (window.CommentViewerObsClient.instance) {
        attachObsListeners(window.CommentViewerObsClient.instance);
      }
      if (window.CommentViewerObsClient.connected) {
        handleObsConnected(window.CommentViewerObsClient.instance);
      }
    }
  }

  function activateHubMode() {
    if (state.hubClientStarted) return;
    const sharedHub = (typeof window !== 'undefined' && window.CommentViewerSharedHub) || null;
    if (
      sharedHub &&
      typeof sharedHub.isActive === 'function' &&
      sharedHub.isActive() &&
      sharedHub.client &&
      typeof sharedHub.subscribe === 'function'
    ) {
      state.obsTransportMode = 'hub';
      state.hubClientStarted = true;
      const hc = sharedHub.client;
      state.hubClient = hc;
      state.hubClientBorrowed = true;
      state.hubClientUnsub = sharedHub.subscribe({
        onSnapshot: (snap) => {
          if (state.hubClient !== hc || state.obsTransportMode !== 'hub') return;
          handleHubSnapshot(snap);
        },
        onStateChange: (nextState, meta) => {
          if (state.hubClient !== hc || state.obsTransportMode !== 'hub') return;
          if (nextState !== 'connected') {
            handleObsDisconnectedInternal();
          } else if (!meta || !meta.snapshot) {
            if (!state.obsConnected) {
              state.obsGen += 1;
              state.obsConnected = true;
              startObsResyncTimer(state.obsGen);
              renderObsHeader();
            }
            syncObsStatus(state.obsGen);
          }
        },
        onUiStateChange: (ui) => {
          if (state.hubClient !== hc || state.obsTransportMode !== 'hub') return;
          if (!ui.sseConnected && state.obsConnected) {
            handleObsDisconnectedInternal();
          }
        },
        onSceneChanged: (data) => {
          if (state.hubClient !== hc || state.obsTransportMode !== 'hub' || !state.obsConnected) return;
          if (data && typeof data.scene_name === 'string') {
            state.currentScene = data.scene_name;
            renderObsHeader();
          }
        },
        onSceneListChanged: (data) => {
          if (state.hubClient !== hc || state.obsTransportMode !== 'hub' || !state.obsConnected) return;
          if (data && Array.isArray(data.scenes)) {
            state.availableScenes = data.scenes.filter(s => typeof s === 'string' && s);
            updateIntermissionUi();
          }
          syncObsStatus(state.obsGen);
        },
        onStreamStateChanged: (data) => {
          if (state.hubClient !== hc || state.obsTransportMode !== 'hub' || !state.obsConnected) return;
          const active = Boolean(data && data.active);
          state.isStreaming = active;
          if (active) {
            state.streamDurationMs = 0;
            state.streamDurationSyncedAt = Date.now();
            startElapsedTimer();
          } else {
            state.streamDurationMs = 0;
            state.streamDurationSyncedAt = 0;
            state.healthWarnText = '';
            stopElapsedTimer();
          }
          renderObsHeader();
          syncObsStatus(state.obsGen);
        },
        onFallback: (info) => {
          if (info && info.recoverable === false) {
            if (typeof state.hubClientUnsub === 'function') {
              try { state.hubClientUnsub(); } catch (_) {}
              state.hubClientUnsub = null;
            }
            if (state.hubClient === hc) state.hubClient = null;
            state.hubClientBorrowed = false;
            handleObsDisconnectedInternal();
            activateDirectMode();
          }
        }
      });
      const existingSnap = typeof sharedHub.getLastSnapshot === 'function' ? sharedHub.getLastSnapshot() : null;
      if (existingSnap) {
        handleHubSnapshot(existingSnap);
      }
      return;
    }

    const hubApi = window.OBSWidgetsHubClient;
    if (!hubApi || typeof hubApi.createObsHubClient !== 'function') {
      activateDirectMode();
      return;
    }
    state.obsTransportMode = 'hub';
    state.hubClientStarted = true;
    state.hubClientBorrowed = false;
    state.hubClientUnsub = null;
    const hc = hubApi.createObsHubClient({
      events: ['scene_changed', 'scene_list_changed', 'stream_state_changed'],
      onSnapshot: (snap) => {
        if (state.hubClient !== hc || state.obsTransportMode !== 'hub') return;
        handleHubSnapshot(snap);
      },
      onStateChange: (nextState, meta) => {
        if (state.hubClient !== hc || state.obsTransportMode !== 'hub') return;
        if (nextState !== 'connected') {
          handleObsDisconnectedInternal();
        } else if (!meta || !meta.snapshot) {
          if (!state.obsConnected) {
            state.obsGen += 1;
            state.obsConnected = true;
            startObsResyncTimer(state.obsGen);
            renderObsHeader();
          }
          syncObsStatus(state.obsGen);
        }
      },
      onUiStateChange: (ui) => {
        if (state.hubClient !== hc || state.obsTransportMode !== 'hub') return;
        if (!ui.sseConnected && state.obsConnected) {
          handleObsDisconnectedInternal();
        }
      },
      onSceneChanged: (data) => {
        if (state.hubClient !== hc || state.obsTransportMode !== 'hub' || !state.obsConnected) return;
        if (data && typeof data.scene_name === 'string') {
          state.currentScene = data.scene_name;
          renderObsHeader();
        }
      },
      onSceneListChanged: (data) => {
        if (state.hubClient !== hc || state.obsTransportMode !== 'hub' || !state.obsConnected) return;
        if (data && Array.isArray(data.scenes)) {
          state.availableScenes = data.scenes.filter(s => typeof s === 'string' && s);
          updateIntermissionUi();
        }
        syncObsStatus(state.obsGen);
      },
      onStreamStateChanged: (data) => {
        if (state.hubClient !== hc || state.obsTransportMode !== 'hub' || !state.obsConnected) return;
        const active = Boolean(data && data.active);
        state.isStreaming = active;
        if (active) {
          state.streamDurationMs = 0;
          state.streamDurationSyncedAt = Date.now();
          startElapsedTimer();
        } else {
          state.streamDurationMs = 0;
          state.streamDurationSyncedAt = 0;
          state.healthWarnText = '';
          stopElapsedTimer();
        }
        renderObsHeader();
        syncObsStatus(state.obsGen);
      },
      onFallback: (info) => {
        const reason = (info && info.reason) || 'unknown';
        const detail = info && info.message ? `: ${info.message}` : '';
        try {
          console.warn(`[StreamerMode] OBS Hub fallback (${reason})${detail}`);
        } catch (_) {}
        if (info && info.recoverable === false) {
          hc.disconnect();
          if (state.hubClient === hc) state.hubClient = null;
          handleObsDisconnectedInternal();
          activateDirectMode();
        }
      }
    });
    state.hubClient = hc;
    hc.connect();
  }

  // 離席状態 (GET /api/away-state + POST /api/away-state)
  function updateAwayUi() {
    if (!dom.awaySection || !dom.btnAway) return;
    if (!state.awaySupported) {
      dom.awaySection.hidden = true;
      return;
    }
    dom.awaySection.hidden = false;
    dom.btnAway.disabled = !state.awayLoaded || state.awayInFlight;
    dom.btnAway.classList.toggle('is-active', state.awayActive);
    if (!state.awayLoaded) {
      dom.btnAway.textContent = '離席状態を確認中...';
    } else if (state.awayActive) {
      dom.btnAway.textContent = '離席中: ON（タップで解除）';
    } else {
      dom.btnAway.textContent = '離席中: OFF（タップで離席）';
    }
  }

  function stopAwayPolling() {
    if (state.awayPollTimer !== null) {
      clearInterval(state.awayPollTimer);
      state.awayPollTimer = null;
    }
  }

  function disableAwaySupportOn404() {
    if (!state.awaySupported) return;
    state.awaySupported = false;
    stopAwayPolling();
    if (typeof console !== 'undefined' && typeof console.info === 'function') {
      console.info('[streamer-mode] /api/away-state returned 404; disabling away toggle UI and stopping polling.');
    }
  }

  async function pollAwayState() {
    if (!state.awaySupported || state.awayInFlight) return;
    const myGen = state.awayGen;
    try {
      const res = await getAuthFetch()(`${getApiBase()}/api/away-state`, { cache: 'no-store' });
      if (myGen !== state.awayGen) return;
      if (res.status === 404) {
        disableAwaySupportOn404();
        state.awayServerOk = true;
        updateAwayUi();
        updateServerBanner();
        return;
      }
      if (!res.ok) {
        state.awayServerOk = false;
        updateServerBanner();
        return;
      }
      const data = await res.json();
      if (myGen !== state.awayGen) return;
      state.awayServerOk = true;
      state.awayLoaded = true;
      state.awayActive = Boolean(data && data.active);
      updateAwayUi();
      updateServerBanner();
    } catch (e) {
      state.awayServerOk = false;
      updateServerBanner();
    }
  }

  async function toggleAwayState() {
    if (!state.awaySupported || state.awayInFlight) return;
    state.awayInFlight = true;
    state.awayGen += 1;
    const myGen = state.awayGen;
    const nextActive = !state.awayActive;
    updateAwayUi();
    try {
      const res = await getAuthFetch()(`${getApiBase()}/api/away-state`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ active: nextActive, source: 'streamer-mode' })
      });
      if (res.status === 404) {
        disableAwaySupportOn404();
      } else if (res.ok) {
        const data = await res.json().catch(() => null);
        if (myGen === state.awayGen) {
          state.awayActive = data && typeof data.active === 'boolean' ? data.active : nextActive;
          state.awayLoaded = true;
        }
        state.awayServerOk = true;
      } else {
        state.awayServerOk = false;
      }
    } catch (e) {
      state.awayServerOk = false;
    } finally {
      state.awayInFlight = false;
      updateAwayUi();
      updateServerBanner();
    }
  }

  // Controller リンク初回プローブ（GET /api/launcher/status で 1 回のみ判定、ポーリングなし）
  async function probeControllerLink() {
    if (!dom.linkController) return;
    try {
      const res = await getAuthFetch()(`${getApiBase()}/api/launcher/status`, { cache: 'no-store' });
      dom.linkController.hidden = !(res && res.ok);
    } catch (e) {
      dom.linkController.hidden = true;
    }
  }

  // 中断用シーン切替（2段階確認）
  async function handleIntermissionClick() {
    if (!state.obsConnected) return;
    const sceneName = getIntermissionSceneName();
    if (!sceneName) return;

    if (!state.intermissionConfirming) {
      state.intermissionConfirming = true;
      updateIntermissionUi();
      state.intermissionConfirmTimer = setTimeout(() => {
        resetIntermissionConfirm();
      }, INTERMISSION_CONFIRM_MS);
      return;
    }

    resetIntermissionConfirm();
    if (!state.obsConnected || state.intermissionInFlight) return;
    if (state.obsTransportMode === 'direct') {
      const client = window.CommentViewerObsClient;
      if (!client || !client.connected) return;
    } else if (state.obsTransportMode === 'hub') {
      if (!state.hubClient || !state.hubClient.connected) return;
    } else {
      return;
    }
    state.intermissionInFlight = true;
    updateIntermissionUi();
    try {
      await callObsCommand('SetCurrentProgramScene', { sceneName });
    } catch (e) {}
    finally {
      state.intermissionInFlight = false;
      updateIntermissionUi();
    }
  }

  // 緊急配信停止（GetOutputList → StopOutput → StopStream）
  async function executeEmergencyStopStream() {
    if (!state.obsConnected || state.stopInFlight) return;
    if (state.obsTransportMode === 'direct') {
      const client = window.CommentViewerObsClient;
      if (!client || !client.connected) return;
    } else if (state.obsTransportMode === 'hub') {
      if (!state.hubClient || !state.hubClient.connected) return;
    } else {
      return;
    }
    if (!dom.modalCheck || !dom.modalCheck.checked) return;

    const expectedGen = state.obsGen;
    state.stopInFlight = true;
    updateStopStreamUi();
    closeStopModal();
    try {
      const outputRes = await callObsCommand('GetOutputList').catch(() => null);
      if (expectedGen !== state.obsGen || !state.obsConnected) return;
      const outputs = (outputRes && Array.isArray(outputRes.outputs)) ? outputRes.outputs : [];
      const activeExtra = outputs.filter(o => isExtraStreamOutput(o) && o.outputActive);
      for (const out of activeExtra) {
        if (expectedGen !== state.obsGen || !state.obsConnected) return;
        try {
          await callObsCommand('StopOutput', { outputName: out.outputName });
        } catch (e) {}
      }
      if (expectedGen !== state.obsGen || !state.obsConnected) return;
      try {
        await callObsCommand('StopStream');
      } catch (e) {}
    } finally {
      state.stopInFlight = false;
      updateStopStreamUi();
      if (state.obsConnected) syncObsStatus(state.obsGen);
    }
  }

  function bindEvents() {
    if (dom.stage) {
      dom.stage.addEventListener('scroll', () => {
        const dist = dom.stage.scrollHeight - dom.stage.scrollTop - dom.stage.clientHeight;
        if (dist <= SCROLL_BOTTOM_THRESHOLD_PX) {
          if (!state.isFollowing || state.unreadCount > 0) {
            state.isFollowing = true;
            state.unreadCount = 0;
            updateScrollPill();
          }
        } else if (state.isFollowing) {
          state.isFollowing = false;
          updateScrollPill();
        }
      });
    }

    if (dom.scrollLatestBtn) {
      dom.scrollLatestBtn.addEventListener('click', scrollToLatest);
    }
    if (dom.btnFilterAll) {
      dom.btnFilterAll.addEventListener('click', () => setFilter('all'));
    }
    if (dom.btnFilterEvents) {
      dom.btnFilterEvents.addEventListener('click', () => setFilter('events'));
    }
    if (dom.btnReadMarker) {
      dom.btnReadMarker.addEventListener('click', insertReadMarker);
    }
    if (dom.btnDrawer) {
      dom.btnDrawer.addEventListener('click', () => setDrawerOpen(!state.drawerOpen));
    }
    if (dom.btnCloseDrawer) {
      dom.btnCloseDrawer.addEventListener('click', () => setDrawerOpen(false));
    }
    if (dom.drawerBackdrop) {
      dom.drawerBackdrop.addEventListener('click', () => setDrawerOpen(false));
    }
    if (dom.btnAway) {
      dom.btnAway.addEventListener('click', toggleAwayState);
    }
    if (dom.btnIntermission) {
      dom.btnIntermission.addEventListener('click', handleIntermissionClick);
    }
    if (dom.btnStopStream) {
      dom.btnStopStream.addEventListener('click', () => {
        if (!state.obsConnected || !(state.isStreaming || state.verticalActive)) return;
        if (dom.modalCheck) dom.modalCheck.checked = false;
        if (dom.btnModalExec) dom.btnModalExec.disabled = true;
        if (dom.stopModal) dom.stopModal.hidden = false;
      });
    }
    if (dom.modalCheck) {
      dom.modalCheck.addEventListener('change', () => {
        if (dom.btnModalExec) {
          dom.btnModalExec.disabled = !dom.modalCheck.checked;
        }
      });
    }
    if (dom.btnModalCancel) {
      dom.btnModalCancel.addEventListener('click', closeStopModal);
    }
    if (dom.btnModalExec) {
      dom.btnModalExec.addEventListener('click', executeEmergencyStopStream);
    }
  }

  function handleSystemEvent(ev) {
    if (!ev || typeof appendSystemEvent !== 'function') return;
    const type = String(ev.type || '');
    if (type === 'stream.online') {
      appendSystemEvent({
        kind: 'stream-online',
        badgeLabel: 'STREAM',
        title: '配信が開始されました (stream.online)'
      });
    } else if (type === 'stream.offline') {
      appendSystemEvent({
        kind: 'stream-offline',
        badgeLabel: 'STREAM',
        title: '配信が終了しました (stream.offline)'
      });
    } else if (type.startsWith('channel.hype_train.')) {
      const phase = ev.phase || type.slice('channel.hype_train.'.length);
      const phaseLabels = {
        begin: 'ハイプトレイン開始',
        progress: 'ハイプトレイン進行中',
        end: 'ハイプトレイン終了'
      };
      const title = `${phaseLabels[phase] || 'ハイプトレイン'} (Lv.${ev.level || 1})`;
      const detail = ev.goal
        ? `進捗: ${ev.progress || 0} / ${ev.goal} (合計 ${ev.total || 0})`
        : (ev.total ? `合計 ${ev.total}` : '');
      appendSystemEvent({
        kind: 'hype-train',
        badgeLabel: 'HYPE TRAIN',
        title,
        detail
      });
    }
  }

  function destroy() {
    state.obsTransportInitEpoch += 1;
    stopElapsedTimer();
    stopObsResyncTimer();
    stopAwayPolling();
    resetIntermissionConfirm();
    if (typeof state.hubClientUnsub === 'function') {
      try { state.hubClientUnsub(); } catch (_) {}
      state.hubClientUnsub = null;
    }
    if (state.hubClient && !state.hubClientBorrowed && typeof state.hubClient.disconnect === 'function') {
      try { state.hubClient.disconnect(); } catch (_) {}
    }
    state.hubClient = null;
    state.hubClientBorrowed = false;
  }

  // 公開フック API
  window.StreamerMode = {
    onItemAppended(el) {
      if (!el || !dom.stage) return;
      const hiddenByFilter = (state.filterMode === 'events' && !el.classList.contains('event-card'));
      if (state.isFollowing) {
        dom.stage.scrollTop = dom.stage.scrollHeight;
      } else if (!hiddenByFilter) {
        state.unreadCount += 1;
        updateScrollPill();
      }
    },

    onMessageDeleted({ targetId } = {}) {
      if (!targetId || !dom.stage) return;
      const cards = dom.stage.querySelectorAll('.comment-card');
      for (const card of cards) {
        if (card.dataset && card.dataset.messageId === String(targetId)) {
          markCardDeleted(card);
        }
      }
    },

    onChatCleared({ targetUser } = {}) {
      if (!dom.stage) return;
      const normalizedUser = String(targetUser || '').trim().toLowerCase();
      if (normalizedUser) {
        const cards = dom.stage.querySelectorAll('.comment-card');
        for (const card of cards) {
          if (card.dataset && card.dataset.userLogin === normalizedUser) {
            markCardDeleted(card);
          }
        }
      } else if (typeof appendSystemEvent === 'function') {
        appendSystemEvent({
          kind: 'clearchat',
          badgeLabel: 'CLEAR',
          title: 'チャットが全消去されました'
        });
      }
    },

    onSystemEvent: handleSystemEvent,

    onViewerStatusChanged(vs) {
      if (!vs) return;
      if (vs.irc) setDot('irc', vs.irc === 'ok' ? 'ok' : (vs.irc === 'warn' ? 'warn' : (vs.irc === 'err' ? 'err' : '')));
      if (vs.eventsub) setDot('eventsub', vs.eventsub === 'ok' ? 'ok' : (vs.eventsub === 'warn' ? 'warn' : (vs.eventsub === 'err' ? 'err' : '')));
    },

    onYouTubeStatus(info) {
      if (!info) return;
      state.ytServerOk = Boolean(info.serverOk);
      if (!info.serverOk) {
        setDot('yt', 'err');
      } else if (info.status === 'live') {
        setDot('yt', 'ok');
      } else if (info.status === 'offline' || info.status === 'connecting' || info.status === 'idle') {
        setDot('yt', 'warn');
      } else {
        setDot('yt', '');
      }
      updateServerBanner();
    },

    onTwitCastingStatus(info) {
      if (!info) return;
      state.tcServerOk = Boolean(info.serverOk);
      if (!info.serverOk || info.status === 'auth_error' || info.status === 'error') {
        setDot('tc', 'err');
      } else if (info.status === 'live') {
        setDot('tc', 'ok');
      } else if (info.status === 'offline' || info.status === 'idle') {
        setDot('tc', 'warn');
      } else {
        setDot('tc', '');
      }
      updateServerBanner();
    },

    onObsSetupListeners: attachObsListeners,
    onObsConnected: handleObsConnected,
    onObsDisconnected: handleObsDisconnected,

    setFilter,
    insertReadMarker,
    scrollToLatest,
    setDrawerOpen,
    pollAwayState,
    probeControllerLink,
    getState() {
      return Object.assign({}, state);
    },
    destroy
  };

  // 初期化
  buildDom();
  bindEvents();
  renderObsHeader();
  updateAwayUi();
  updateServerBanner();

  if (typeof viewerStatus !== 'undefined') {
    window.StreamerMode.onViewerStatusChanged(viewerStatus);
  }

  // OBS トランスポート解決:
  // - 既定 ON で Hub 独立接続（translator-jimaku.js の共有クライアント通知を遮断し二重発火防止 = T1）
  // - ?obs_hub=0 / obs_hub_enabled: false / 非回復フォールバック / obs-hub-client.js 未読込時は共有クライアント経路へ切替
  const hubApi = window.OBSWidgetsHubClient;
  const hasHubClient = Boolean(
    hubApi &&
    typeof hubApi.createObsHubClient === 'function' &&
    typeof hubApi.resolveObsHubEnabled === 'function'
  );
  const explicitHubOptIn = hasHubClient ? hubApi.resolveObsHubEnabled({ defaultEnabled: null }) : false;
  const env = window.OBSWidgetsEnv || {};

  if (!hasHubClient || explicitHubOptIn === false) {
    activateDirectMode();
  } else if (explicitHubOptIn === true) {
    activateHubMode();
  } else if (env.configReady && typeof env.configReady.then === 'function') {
    const initEpoch = ++state.obsTransportInitEpoch;
    env.configReady
      .then((sData) => {
        if (initEpoch !== state.obsTransportInitEpoch) return;
        if (hubApi.resolveObsHubEnabled({ serverConfig: sData, defaultEnabled: true })) {
          activateHubMode();
        } else {
          activateDirectMode();
        }
      })
      .catch(() => {
        if (initEpoch !== state.obsTransportInitEpoch) return;
        activateHubMode();
      });
  } else {
    activateHubMode();
  }

  // /api/config の非同期解決後に OBS_SCENE_NAMES.intermission を再評価
  if (env.configReady && typeof env.configReady.then === 'function') {
    env.configReady.then(() => {
      updateIntermissionUi();
    }).catch(() => {});
  }

  // 初回プローブと定期ポーリング開始
  probeControllerLink();
  pollAwayState();
  state.awayPollTimer = setInterval(pollAwayState, AWAY_POLL_INTERVAL_MS);

  if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
    window.addEventListener('beforeunload', destroy);
  }
})();
