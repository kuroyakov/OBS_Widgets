/**
 * shared/widget-style.js
 * 統合管理画面の「見た目設定 (widget_styles)」を各ウィジェットへ即時反映する共通モジュール (Issue #154)
 * - 起動時 /api/config 読込 + BroadcastChannel 即時受信 + 4秒ポーリング
 * - サーバー未接続・未設定時は何もしない（各ウィジェットの既定 CSS へフォールバック）
 * - 世代カウンタ (epoch) により古い非同期応答が新しい即時更新を上書きしない (T1)
 */
(function () {
  'use strict';

  const CHANNEL_NAME = 'obs_widgets_style_v1';
  const CUSTOM_STYLE_EL_ID = 'obs-widget-custom-css';
  const MAX_CUSTOM_CSS_LEN = 4000;
  const HEX_RE = /^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$/;
  const DANGEROUS_CSS_RES = [
    /@\s*import\b/gi,
    /\burl\s*\(/gi,
    /\bexpression\s*\(/gi,
    /\bjavascript\s*:/gi,
    /\bvbscript\s*:/gi,
    /\bbehavior\s*:/gi,
    /-moz-binding\s*:/gi,
    /<\s*\/\s*style/gi,
    /<\s*script/gi,
  ];

  function resolveApiBase() {
    if (window.OBSWidgetsEnv && typeof window.OBSWidgetsEnv.API_BASE === 'string') {
      return window.OBSWidgetsEnv.API_BASE;
    }
    if (window.location.protocol === 'http:' || window.location.protocol === 'https:') {
      return '';
    }
    return '';
  }

  function hexToRgba(hex, opacity) {
    if (typeof hex !== 'string' || !HEX_RE.test(hex.trim())) return null;
    let h = hex.trim().slice(1);
    if (h.length === 3) {
      h = h[0] + h[0] + h[1] + h[1] + h[2] + h[2];
    }
    const r = parseInt(h.slice(0, 2), 16);
    const g = parseInt(h.slice(2, 4), 16);
    const b = parseInt(h.slice(4, 6), 16);
    const a = clampNumber(opacity, 0, 1, 1);
    return `rgba(${r}, ${g}, ${b}, ${a})`;
  }

  function clampNumber(val, min, max, fallback) {
    if (typeof val !== 'number' || !Number.isFinite(val)) return fallback;
    return Math.min(max, Math.max(min, val));
  }

  function sanitizeHex(val) {
    if (typeof val !== 'string') return null;
    const s = val.trim();
    return HEX_RE.test(s) ? s.toLowerCase() : null;
  }

  function sanitizeCustomCss(raw) {
    if (typeof raw !== 'string') return '';
    let css = raw.slice(0, MAX_CUSTOM_CSS_LEN);
    for (let i = 0; i < DANGEROUS_CSS_RES.length; i += 1) {
      if (DANGEROUS_CSS_RES[i].test(css)) {
        return '';
      }
    }
    return css;
  }

  function applyCustomCss(rawCss) {
    const safeCss = sanitizeCustomCss(rawCss);
    let styleEl = document.getElementById(CUSTOM_STYLE_EL_ID);
    if (!safeCss.trim()) {
      if (styleEl && styleEl.parentNode) {
        styleEl.parentNode.removeChild(styleEl);
      }
      return;
    }
    if (!styleEl) {
      styleEl = document.createElement('style');
      styleEl.id = CUSTOM_STYLE_EL_ID;
      document.head.appendChild(styleEl);
    }
    styleEl.textContent = safeCss;
  }

  function applyClockStyle(style) {
    const root = document.documentElement.style;
    const textColor = sanitizeHex(style.text_color);
    const accentColor = sanitizeHex(style.accent_color);
    const bgRgba = hexToRgba(style.bg_color, style.bg_opacity);
    if (textColor) root.setProperty('--text-color', textColor);
    if (accentColor) root.setProperty('--accent-color', accentColor);
    if (bgRgba) root.setProperty('--bg-color', bgRgba);
    if (typeof style.date_font_size === 'number') {
      root.setProperty('--date-font-size', `${clampNumber(style.date_font_size, 12, 96, 28)}px`);
    }
    if (typeof style.time_font_size === 'number') {
      root.setProperty('--time-font-size', `${clampNumber(style.time_font_size, 16, 140, 46)}px`);
    }
    if (typeof style.border_radius === 'number') {
      root.setProperty('--border-radius', `${clampNumber(style.border_radius, 0, 48, 14)}px`);
    }
    const pos = style.position || 'center';
    if (document.body) {
      const map = {
        'center': ['center', 'center', '0px'],
        'top-left': ['flex-start', 'flex-start', '16px'],
        'top-right': ['flex-start', 'flex-end', '16px'],
        'bottom-left': ['flex-end', 'flex-start', '16px'],
        'bottom-right': ['flex-end', 'flex-end', '16px'],
      };
      const cfg = map[pos] || map.center;
      document.body.style.alignItems = cfg[0];
      document.body.style.justifyContent = cfg[1];
      document.body.style.padding = cfg[2];
    }
    applyCustomCss(style.custom_css);
  }

  function applyTickerStyle(style, onApplied) {
    const root = document.documentElement.style;
    const textColor = sanitizeHex(style.text_color);
    const accentColor = sanitizeHex(style.accent_color);
    const bgRgba = hexToRgba(style.bg_color, style.bg_opacity);
    if (textColor) root.setProperty('--text-color', textColor);
    if (accentColor) root.setProperty('--accent-color', accentColor);
    if (bgRgba) root.setProperty('--bar-background', bgRgba);
    if (typeof style.font_size === 'number') {
      root.setProperty('--font-size', `${clampNumber(style.font_size, 16, 96, 46)}px`);
    }
    if (typeof style.bar_height === 'number') {
      root.setProperty('--bar-height', `${clampNumber(style.bar_height, 32, 140, 56)}px`);
    }
    const wrap = document.getElementById('ticker-wrap') || document.querySelector('.ticker-wrap');
    if (wrap) {
      if (style.position === 'top') {
        wrap.style.top = '0';
        wrap.style.bottom = 'auto';
      } else {
        wrap.style.top = 'auto';
        wrap.style.bottom = '0';
      }
    }
    const badge = document.querySelector('.ticker-badge');
    if (badge && typeof style.badge_text === 'string') {
      const label = style.badge_text.trim();
      if (label) {
        badge.textContent = label;
        badge.style.display = '';
      } else {
        badge.style.display = 'none';
      }
    }
    applyCustomCss(style.custom_css);
    if (typeof onApplied === 'function') {
      try { onApplied(style); } catch (e) {}
    }
  }

  function applyStampAlertStyle(style) {
    const root = document.documentElement.style;
    if (typeof style.stamp_size === 'number') {
      root.setProperty('--stamp-size', `${clampNumber(style.stamp_size, 48, 360, 130)}px`);
    }
    if (typeof style.stop_left === 'number') {
      root.setProperty('--stop-left', `${clampNumber(style.stop_left, 0, 600, 60)}px`);
    }
    if (typeof style.duration_sec === 'number') {
      root.setProperty('--stamp-duration', `${clampNumber(style.duration_sec, 2, 15, 6.2)}s`);
    }
    if (typeof style.shadow_opacity === 'number') {
      const op = clampNumber(style.shadow_opacity, 0, 1, 0.85);
      root.setProperty('--stamp-shadow', `drop-shadow(0 6px 14px rgba(0, 0, 0, ${op}))`);
    }
    if (document.body) {
      document.body.classList.toggle('stamp-pos-right', style.position === 'right');
    }
    applyCustomCss(style.custom_css);
  }

  function applyCommentViewerStyle(style, onApplied) {
    const root = document.documentElement.style;
    if (typeof style.font_size === 'number') {
      root.setProperty('--cv-font-size', `${clampNumber(style.font_size, 12, 48, 18)}px`);
    }
    const textColor = sanitizeHex(style.text_color);
    const accentColor = sanitizeHex(style.accent_color);
    const bgRgba = hexToRgba(style.bg_color, style.bg_opacity);
    if (textColor) root.setProperty('--cv-text-color', textColor);
    if (accentColor) root.setProperty('--cv-accent-color', accentColor);
    if (bgRgba) root.setProperty('--cv-bg-color', bgRgba);
    applyCustomCss(style.custom_css);
    if (typeof onApplied === 'function') {
      try { onApplied(style); } catch (e) {}
    }
  }

  function applyWidgetStyle(widgetKey, styleObj, onApplied) {
    if (!styleObj || typeof styleObj !== 'object') return;
    if (widgetKey === 'clock') {
      applyClockStyle(styleObj);
    } else if (widgetKey === 'ticker') {
      applyTickerStyle(styleObj, onApplied);
    } else if (widgetKey === 'stamp_alert') {
      applyStampAlertStyle(styleObj);
    } else if (widgetKey === 'comment_viewer') {
      applyCommentViewerStyle(styleObj, onApplied);
    }
  }

  function initWidgetStyleSync(widgetKey, options) {
    const opts = options || {};
    const pollMs = typeof opts.pollMs === 'number' ? opts.pollMs : 4000;
    const onApplied = typeof opts.onApplied === 'function' ? opts.onApplied : null;
    const apiBase = resolveApiBase();
    let epoch = 0;
    let lastJson = '';

    function applyIfChanged(styleObj) {
      if (!styleObj || typeof styleObj !== 'object') return;
      let serialized = '';
      try { serialized = JSON.stringify(styleObj); } catch (e) { return; }
      if (serialized === lastJson) return;
      lastJson = serialized;
      applyWidgetStyle(widgetKey, styleObj, onApplied);
    }

    async function fetchAndApply() {
      if (window.location.protocol !== 'http:' && window.location.protocol !== 'https:' && !apiBase) {
        return;
      }
      const myEpoch = ++epoch;
      try {
        const res = await fetch(`${apiBase}/api/config`, { cache: 'no-store' });
        if (!res.ok) return;
        const data = await res.json();
        if (myEpoch !== epoch) return;
        if (data && data.widget_styles && data.widget_styles[widgetKey]) {
          applyIfChanged(data.widget_styles[widgetKey]);
        }
      } catch (e) {
        // サーバー未接続時は既定 CSS へフォールバック
      }
    }

    try {
      const ch = new BroadcastChannel(CHANNEL_NAME);
      ch.onmessage = (ev) => {
        const msg = ev && ev.data;
        if (!msg || msg.type !== 'widget_style_updated') return;
        if (msg.widget === widgetKey && msg.style) {
          epoch += 1;
          applyIfChanged(msg.style);
        } else if (msg.widget === 'all' && msg.styles && msg.styles[widgetKey]) {
          epoch += 1;
          applyIfChanged(msg.styles[widgetKey]);
        }
      };
    } catch (e) {}

    fetchAndApply();
    if (pollMs > 0) {
      setInterval(fetchAndApply, pollMs);
    }
  }

  function broadcastStyleUpdate(widgetKey, styleObj) {
    try {
      const ch = new BroadcastChannel(CHANNEL_NAME);
      ch.postMessage({
        type: 'widget_style_updated',
        widget: widgetKey,
        style: styleObj,
        timestamp: Date.now(),
      });
      ch.close();
    } catch (e) {}
  }

  window.OBSWidgetStyle = {
    CHANNEL_NAME,
    applyWidgetStyle,
    initWidgetStyleSync,
    broadcastStyleUpdate,
    sanitizeCustomCss,
  };
})();
