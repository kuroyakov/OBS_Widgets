/**
 * 配信準備補助ボード (Issue #191 Phase 1) 純粋ロジックモジュール。
 * ブラウザ（window.StreamPrepCore）と Node テスト（module.exports）の両方で動作する。
 */
((root, factory) => {
  const api = factory();
  if (typeof module === 'object' && module.exports) {
    module.exports = api;
  }
  if (root && typeof root === 'object') {
    root.StreamPrepCore = api;
  }
})(typeof globalThis !== 'undefined' ? globalThis : this, () => {
  'use strict';

  const PLATFORMS = Object.freeze(['twitch', 'youtube', 'twitcasting']);
  const PLACEHOLDERS = Object.freeze(['title', 'category', 'end_time', 'date']);
  const PLATFORM_LABELS = Object.freeze({
    twitch: 'Twitch',
    youtube: 'YouTube Live',
    twitcasting: 'ツイキャスライブ',
  });
  const DEFAULT_TEMPLATES = Object.freeze({
    twitch: '{title}',
    youtube: '{title}',
    twitcasting: '{title}',
  });
  const TWITCH_TITLE_MAX_LEN = 140;
  const YOUTUBE_TITLE_MAX_LEN = 100;
  const PINNED_COMMENT_MAX_LEN = 500;
  const MAX_PINNED_PRESETS = 20;
  const AUTO_PIN_DELAY_DEFAULT = 5;
  const AUTO_PIN_DELAY_MIN = 0;
  const AUTO_PIN_DELAY_MAX = 60;
  const PINNED_AUTOSAVE_DEBOUNCE_MS = 500;
  const DEFAULT_PINNED_COMMENT = Object.freeze({
    enabled: false,
    selected_preset_id: '',
    text: '',
    auto_pin_on_stream_start: false,
    auto_pin_delay_sec: AUTO_PIN_DELAY_DEFAULT,
  });
  const PLACEHOLDER_RE = /\{(title|category|end_time|date)\}/g;
  const CONTROL_CHAR_RE = /[\x00-\x1f\x7f]/;

  function formatTodayDate(dateObj) {
    const d = dateObj instanceof Date ? dateObj : new Date();
    const yyyy = String(d.getFullYear());
    const mm = String(d.getMonth() + 1).padStart(2, '0');
    const dd = String(d.getDate()).padStart(2, '0');
    return `${yyyy}/${mm}/${dd}`;
  }

  function resolveCategoryText(categoryLabel, twitchGameName, youtubeCategoryId, youtubeCategories) {
    const label = typeof categoryLabel === 'string' ? categoryLabel.trim() : '';
    if (label) return label;
    const tw = typeof twitchGameName === 'string' ? twitchGameName.trim() : '';
    if (tw) return tw;
    const ytId = typeof youtubeCategoryId === 'string' ? youtubeCategoryId.trim() : '';
    if (ytId && Array.isArray(youtubeCategories)) {
      const found = youtubeCategories.find((c) => c && String(c.id) === ytId);
      if (found && typeof found.title === 'string' && found.title.trim()) {
        return found.title.trim();
      }
    }
    return '';
  }

  function expandTemplate(template, context) {
    const tpl = typeof template === 'string' ? template : '';
    const ctx = context && typeof context === 'object' ? context : {};
    return tpl.replace(PLACEHOLDER_RE, (_match, key) => {
      const val = ctx[key];
      return typeof val === 'string' ? val : '';
    });
  }

  function validateExpandedTitle(platform, expandedTitle, options) {
    const opts = options && typeof options === 'object' ? options : {};
    const template = typeof opts.template === 'string' ? opts.template : '';
    const endTime = typeof opts.endTime === 'string' ? opts.endTime.trim() : '';
    const title = typeof expandedTitle === 'string' ? expandedTitle.trim() : '';
    const errors = [];
    const warnings = [];

    if (CONTROL_CHAR_RE.test(title)) {
      errors.push('タイトルに改行や制御文字は使用できません。');
    }

    let maxLength = null;
    if (platform === 'twitch') {
      maxLength = TWITCH_TITLE_MAX_LEN;
      if (title.length > TWITCH_TITLE_MAX_LEN) {
        errors.push(`Twitch タイトルは ${TWITCH_TITLE_MAX_LEN} 文字以内にしてください（現在 ${title.length} 文字）。`);
      }
    } else if (platform === 'youtube') {
      maxLength = YOUTUBE_TITLE_MAX_LEN;
      if (title.length > YOUTUBE_TITLE_MAX_LEN) {
        errors.push(`YouTube タイトルは ${YOUTUBE_TITLE_MAX_LEN} 文字以内にしてください（現在 ${title.length} 文字）。`);
      }
      if (title.includes('<') || title.includes('>')) {
        errors.push("YouTube タイトルに '<' および '>' は使用できません。");
      }
    }

    if (template.includes('{end_time}') && !endTime) {
      warnings.push('{end_time} が空で展開されます。');
    }

    return {
      ok: errors.length === 0,
      title,
      length: title.length,
      maxLength,
      errors,
      warnings,
    };
  }

  function computePlatformVisibility(platforms) {
    const map = platforms && typeof platforms === 'object' ? platforms : {};
    const linkedPlatforms = [];
    const unlinkedPlatforms = [];
    for (const plat of PLATFORMS) {
      if (map[plat] && map[plat].linked === true) {
        linkedPlatforms.push(plat);
      } else {
        unlinkedPlatforms.push(plat);
      }
    }
    const showTwitch = linkedPlatforms.includes('twitch');
    const showYoutube = linkedPlatforms.includes('youtube');
    const showTwitcasting = linkedPlatforms.includes('twitcasting');
    return {
      linkedPlatforms,
      unlinkedPlatforms,
      hasAnyLinked: linkedPlatforms.length > 0,
      hasApiTargets: showTwitch || showYoutube,
      showTwitch,
      showYoutube,
      showTwitcasting,
      showZeroLinkedBanner: linkedPlatforms.length === 0,
      showUnlinkedNotice: linkedPlatforms.length > 0 && unlinkedPlatforms.length > 0,
    };
  }

  function computeRetryTargets(results) {
    if (!results || typeof results !== 'object') return [];
    const failed = [];
    for (const plat of PLATFORMS) {
      const r = results[plat];
      if (r && r.status === 'error') {
        failed.push(plat);
      }
    }
    return failed;
  }

  function generatePresetId(existingIds) {
    const used = new Set(Array.isArray(existingIds) ? existingIds : []);
    const base = `preset_${Date.now().toString(36)}`;
    if (!used.has(base)) return base;
    for (let i = 1; i < 1000; i += 1) {
      const candidate = `${base}_${i}`;
      if (!used.has(candidate)) return candidate;
    }
    return `${base}_${Math.floor(Math.random() * 100000)}`;
  }

  function generatePinnedPresetId(existingIds) {
    const used = new Set(Array.isArray(existingIds) ? existingIds : []);
    const base = `pin_${Date.now().toString(36)}`;
    if (!used.has(base)) return base;
    for (let i = 1; i < 1000; i += 1) {
      const candidate = `${base}_${i}`;
      if (!used.has(candidate)) return candidate;
    }
    return `${base}_${Math.floor(Math.random() * 100000)}`;
  }

  function validatePinnedCommentText(rawText, options) {
    const opts = options && typeof options === 'object' ? options : {};
    const allowEmpty = opts.allowEmpty !== false;
    const raw = typeof rawText === 'string' ? rawText : '';
    const errors = [];

    if (typeof rawText !== 'string') {
      errors.push('固定コメントは文字列で指定してください。');
    } else if (CONTROL_CHAR_RE.test(raw)) {
      errors.push('固定コメントに改行や制御文字は使用できません。');
    }

    const cleaned = raw.trim();
    if (!allowEmpty && cleaned.length === 0) {
      errors.push('固定コメント本文を入力してください。');
    }
    if (cleaned.length > PINNED_COMMENT_MAX_LEN) {
      errors.push(`固定コメントは ${PINNED_COMMENT_MAX_LEN} 文字以内にしてください（現在 ${cleaned.length} 文字）。`);
    }

    return {
      ok: errors.length === 0,
      text: cleaned,
      length: cleaned.length,
      maxLength: PINNED_COMMENT_MAX_LEN,
      errors,
    };
  }

  function clampAutoPinDelaySec(rawValue) {
    if (typeof rawValue === 'boolean' || rawValue === null || rawValue === undefined || rawValue === '') {
      return AUTO_PIN_DELAY_DEFAULT;
    }
    const num = Number(rawValue);
    if (!Number.isFinite(num)) return AUTO_PIN_DELAY_DEFAULT;
    const intVal = Math.trunc(num);
    return Math.max(AUTO_PIN_DELAY_MIN, Math.min(AUTO_PIN_DELAY_MAX, intVal));
  }

  function createAutoSaveScheduler(saveFn, options) {
    const opts = options && typeof options === 'object' ? options : {};
    const debounceMs = Number.isFinite(opts.debounceMs) ? Math.max(0, opts.debounceMs) : PINNED_AUTOSAVE_DEBOUNCE_MS;
    const setTimer = typeof opts.setTimer === 'function' ? opts.setTimer : setTimeout;
    const clearTimer = typeof opts.clearTimer === 'function' ? opts.clearTimer : clearTimeout;
    let timerId = null;
    let pending = false;

    function cancel() {
      if (timerId !== null) {
        clearTimer(timerId);
        timerId = null;
      }
      pending = false;
    }

    function schedule(arg) {
      cancel();
      pending = true;
      timerId = setTimer(() => {
        timerId = null;
        pending = false;
        saveFn(arg);
      }, debounceMs);
    }

    function flushNow(arg) {
      cancel();
      return saveFn(arg);
    }

    function isPending() {
      return pending;
    }

    return {
      schedule,
      flushNow,
      cancel,
      isPending,
    };
  }

  function computePinnedCommentUiState(platforms, authStatus, pinnedComment) {
    const map = platforms && typeof platforms === 'object' ? platforms : {};
    const showTwitchArea = Boolean(map.twitch && map.twitch.linked === true);
    const showCopyOnlyNote = Boolean(
      (map.youtube && map.youtube.linked === true) ||
      (map.twitcasting && map.twitcasting.linked === true)
    );
    const pc = pinnedComment && typeof pinnedComment === 'object' ? pinnedComment : DEFAULT_PINNED_COMMENT;
    const enabledForStream = pc.enabled === true;
    const autoPinEnabled = pc.auto_pin_on_stream_start === true;

    let twitchAuthorized = false;
    let showReauthBanner = false;
    let showAuthError = false;
    let authChecking = false;

    if (showTwitchArea) {
      if (!authStatus || !authStatus.loaded) {
        authChecking = true;
      } else if (authStatus.error) {
        showAuthError = true;
      } else if (authStatus.token_valid && authStatus.pinned_comment_authorized) {
        twitchAuthorized = true;
      } else if (
        !authStatus.token_valid &&
        (authStatus.error_type === 'network_error' || authStatus.error_type === 'http_error')
      ) {
        showAuthError = true;
      } else {
        showReauthBanner = true;
      }
    }

    return {
      showTwitchArea,
      showCopyOnlyNote,
      enabledForStream,
      autoPinEnabled,
      twitchAuthorized,
      showReauthBanner,
      showAuthError,
      authChecking,
      showDisabledAutoNote: showTwitchArea && !enabledForStream && autoPinEnabled,
      canManualSend: showTwitchArea && twitchAuthorized && enabledForStream,
      canToggleAutoPin: showTwitchArea && twitchAuthorized,
    };
  }

  return {
    PLATFORMS,
    PLACEHOLDERS,
    PLATFORM_LABELS,
    DEFAULT_TEMPLATES,
    TWITCH_TITLE_MAX_LEN,
    YOUTUBE_TITLE_MAX_LEN,
    PINNED_COMMENT_MAX_LEN,
    MAX_PINNED_PRESETS,
    AUTO_PIN_DELAY_DEFAULT,
    AUTO_PIN_DELAY_MIN,
    AUTO_PIN_DELAY_MAX,
    PINNED_AUTOSAVE_DEBOUNCE_MS,
    DEFAULT_PINNED_COMMENT,
    formatTodayDate,
    resolveCategoryText,
    expandTemplate,
    validateExpandedTitle,
    computePlatformVisibility,
    computeRetryTargets,
    generatePresetId,
    generatePinnedPresetId,
    validatePinnedCommentText,
    clampAutoPinDelaySec,
    createAutoSaveScheduler,
    computePinnedCommentUiState,
  };
});
