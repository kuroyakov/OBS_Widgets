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

  return {
    PLATFORMS,
    PLACEHOLDERS,
    PLATFORM_LABELS,
    DEFAULT_TEMPLATES,
    TWITCH_TITLE_MAX_LEN,
    YOUTUBE_TITLE_MAX_LEN,
    formatTodayDate,
    resolveCategoryText,
    expandTemplate,
    validateExpandedTitle,
    computePlatformVisibility,
    computeRetryTargets,
    generatePresetId,
  };
});
