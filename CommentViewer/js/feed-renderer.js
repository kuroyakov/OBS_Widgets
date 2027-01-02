// ========================================================
// コメント・アラートカード描画 ＆ テスト発火機能 (js/feed-renderer.js)
// ========================================================
'use strict';

/* ========================================================
 * STEP 3: 画面へのカード追加・上限管理・URL検証
 * ======================================================== */
function isSafeImageUrl(url) {
  return typeof url === 'string' && /^https?:\/\//i.test(url.trim());
}

function formatTimestampHHMM(date = new Date()) {
  const h = String(date.getHours()).padStart(2, '0');
  const m = String(date.getMinutes()).padStart(2, '0');
  return `${h}:${m}`;
}

function appendFeedElement(el) {
  stage.appendChild(el);
  const isStreamer = (typeof VIEWER_MODE !== 'undefined' && VIEWER_MODE.isStreamer);
  const maxItems = (typeof VIEWER_MODE !== 'undefined' && VIEWER_MODE.maxComments !== null)
    ? VIEWER_MODE.maxComments
    : (settings.max_comments || 8);
  if (isStreamer) {
    const feedItems = stage.querySelectorAll('.feed-item');
    let excess = feedItems.length - maxItems;
    let idx = 0;
    while (excess > 0 && idx < feedItems.length) {
      const oldest = feedItems[idx++];
      if (oldest && oldest.parentNode === stage) {
        stage.removeChild(oldest);
        excess -= 1;
      }
    }
  } else {
    while (stage.children.length > maxItems) {
      stage.removeChild(stage.firstElementChild);
    }
  }
  const allowAutoHide = (typeof VIEWER_MODE === 'undefined' || VIEWER_MODE.allowAutoHide);
  if (allowAutoHide && settings.hide_after_sec && settings.hide_after_sec > 0) {
    setTimeout(() => {
      el.classList.add('fading-out');
      setTimeout(() => {
        if (el.parentNode) el.remove();
      }, 420);
    }, settings.hide_after_sec * 1000);
  }
  if (window.StreamerMode && typeof window.StreamerMode.onItemAppended === 'function') {
    try {
      window.StreamerMode.onItemAppended(el);
    } catch (e) {}
  }
}

function appendSystemEvent({ kind = 'system', badgeLabel = 'SYSTEM', title = '', detail = '' } = {}) {
  if (typeof VIEWER_MODE === 'undefined' || !VIEWER_MODE.isStreamer) return null;
  if (!stage) return null;
  const card = document.createElement('div');
  card.className = `feed-item system-event-card event-card${kind ? ` system-${kind}` : ''}`;

  const header = document.createElement('div');
  header.className = 'system-event-header';

  const timeEl = document.createElement('span');
  timeEl.className = 'msg-time';
  timeEl.textContent = formatTimestampHHMM();
  header.appendChild(timeEl);

  const badgeEl = document.createElement('span');
  badgeEl.className = 'system-event-badge';
  badgeEl.textContent = badgeLabel;
  header.appendChild(badgeEl);

  const titleEl = document.createElement('span');
  titleEl.className = 'system-event-title';
  titleEl.textContent = title;
  header.appendChild(titleEl);

  card.appendChild(header);

  if (detail) {
    const detailEl = document.createElement('div');
    detailEl.className = 'system-event-detail';
    detailEl.textContent = detail;
    card.appendChild(detailEl);
  }

  appendFeedElement(card);
  return card;
}

// プラットフォーム識別アイコンバッジ生成 (Twitch: 紫グリッチロゴ / YouTube: 赤再生ロゴ / TwitCasting: 水色配信ロゴ)
function createPlatformIconBadge(platform) {
  const badge = document.createElement('span');
  const plat = String(platform || 'twitch').toLowerCase();
  if (plat === 'youtube') {
    badge.className = 'platform-badge platform-youtube';
    badge.title = 'YouTube Live';
    badge.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M23.5 6.2a3 3 0 0 0-2.1-2.1C19.5 3.5 12 3.5 12 3.5s-7.5 0-9.4.6A3 3 0 0 0 .5 6.2 31.4 31.4 0 0 0 0 12a31.4 31.4 0 0 0 .5 5.8 3 3 0 0 0 2.1 2.1c1.9.6 9.4.6 9.4.6s7.5 0 9.4-.6a3 3 0 0 0 2.1-2.1A31.4 31.4 0 0 0 24 12a31.4 31.4 0 0 0-.5-5.8zM9.6 15.6V8.4l6.3 3.6-6.3 3.6z"/></svg>';
  } else if (plat === 'twitcasting') {
    badge.className = 'platform-badge platform-twitcasting';
    badge.title = 'ツイキャス (TwitCasting)';
    badge.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 2C6.48 2 2 6.03 2 11c0 2.75 1.38 5.21 3.55 6.86L4.5 22l4.42-1.85C9.89 20.43 10.93 20.6 12 20.6c5.52 0 10-4.03 10-9.6S17.52 2 12 2zm3.2 11.4c-.68 1.25-1.92 2.02-3.42 2.02-2.25 0-3.93-1.69-3.93-3.92s1.68-3.92 3.93-3.92c1.49 0 2.74.77 3.42 2.02l-1.7.92c-.34-.65-.97-1.08-1.72-1.08-1.14 0-1.95.88-1.95 2.06s.81 2.06 1.95 2.06c.75 0 1.38-.43 1.72-1.08l1.7.92z"/></svg>';
  } else {
    badge.className = 'platform-badge platform-twitch';
    badge.title = 'Twitch';
    badge.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M11.6 6.4h1.9v5.6h-1.9V6.4zm5.1 0h1.9v5.6h-1.9V6.4zM4.7 1L1 4.7v14.9h5.6V23l3.7-3.4h2.8L22 10.3V1H4.7zm15.4 8.5l-3.2 3.3h-3.8l-3.2 3.2v-3.2H5.7V2.9h14.4v6.6z"/></svg>';
  }
  return badge;
}

function resolveEmoteSrc(fragment) {
  if (fragment.emoteUrl && isSafeImageUrl(fragment.emoteUrl)) {
    return fragment.emoteUrl.trim();
  }
  if (fragment.emoteId) {
    return `https://static-cdn.jtvnw.net/emoticons/v2/${encodeURIComponent(String(fragment.emoteId))}/default/dark/3.0`;
  }
  return null;
}

// スタンプ(エモート)のみのコメントかを判定する単一純粋関数 (Issue #239)
// 対象: Twitch (IRC/EventSub) のエモートのみコメント、YouTube カスタム絵文字 (type: 'emote') のみコメント
// 対象外: テキスト混在コメント、Unicode 標準絵文字のみ、TwitCasting (type: 'emote' なし)、アラート (handleIncomingAlert)
function isEmoteOnlyComment(fragments) {
  if (!Array.isArray(fragments) || fragments.length === 0) return false;
  let hasRenderableEmote = false;
  for (const f of fragments) {
    if (f && f.type === 'emote') {
      if (resolveEmoteSrc(f)) {
        hasRenderableEmote = true;
      }
    } else {
      const txt = String((f && f.text) || '').trim();
      if (txt !== '') {
        return false;
      }
    }
  }
  return hasRenderableEmote;
}

// 通常オーバーレイでスタンプのみコメントを非表示にするかの単一ゲート (Issue #239)
// 配信者モード (?mode=streamer) では VIEWER_MODE.allowHideEmoteOnly === false のため非表示対象外
function shouldHideEmoteOnlyComment(fragments) {
  if (typeof VIEWER_MODE !== 'undefined' && !VIEWER_MODE.allowHideEmoteOnly) {
    return false;
  }
  if (typeof settings === 'undefined' || !settings || settings.hide_emote_only !== true) {
    return false;
  }
  return isEmoteOnlyComment(fragments);
}

// アバター用フォールバックカラーパレット
const AVATAR_PALETTE = [
  '#f97316', // オレンジ
  '#8b5cf6', // パープル
  '#10b981', // エメラルド
  '#06b6d4', // シアン
  '#ec4899', // ピンク
  '#3b82f6', // ブルー
  '#eab308', // イエロー
  '#ef4444', // レッド
  '#6366f1', // インディゴ
  '#14b8a6'  // ティール
];

function getAvatarColor(name, preferredColor) {
  if (preferredColor && /^#[0-9a-f]{6}$/i.test(preferredColor)) {
    return preferredColor;
  }
  if (!name) return '#6b7280';
  let hash = 0;
  for (let i = 0; i < name.length; i++) {
    hash = (hash << 5) - hash + name.charCodeAt(i);
    hash |= 0;
  }
  return AVATAR_PALETTE[Math.abs(hash) % AVATAR_PALETTE.length];
}

function getAvatarInitial(name) {
  if (!name) return '?';
  const clean = String(name).replace(/^[@_\s]+/, '');
  return clean ? Array.from(clean)[0] : String(name).charAt(0);
}

// Twitch ユーザーのアバター画像キャッシュ (login -> { url, expiresAt }) と in-flight 共有
const TWITCH_AVATAR_CACHE_MAX = 500;
const TWITCH_AVATAR_POS_TTL_MS = 6 * 60 * 60 * 1000;
const TWITCH_AVATAR_NEG_TTL_MS = 10 * 60 * 1000;
const twitchAvatarCache = new Map();
const twitchAvatarInflight = new Map();

function getCachedTwitchAvatar(login) {
  if (!twitchAvatarCache.has(login)) {
    return { hit: false, url: null };
  }
  const entry = twitchAvatarCache.get(login);
  if (!entry || Date.now() >= entry.expiresAt) {
    twitchAvatarCache.delete(login);
    return { hit: false, url: null };
  }
  return { hit: true, url: entry.url };
}

function setCachedTwitchAvatar(login, url) {
  if (twitchAvatarCache.has(login)) {
    twitchAvatarCache.delete(login);
  }
  const ttlMs = url ? TWITCH_AVATAR_POS_TTL_MS : TWITCH_AVATAR_NEG_TTL_MS;
  twitchAvatarCache.set(login, { url: url || null, expiresAt: Date.now() + ttlMs });
  while (twitchAvatarCache.size > TWITCH_AVATAR_CACHE_MAX) {
    const oldestKey = twitchAvatarCache.keys().next().value;
    if (oldestKey === undefined) break;
    twitchAvatarCache.delete(oldestKey);
  }
}

async function getTwitchUserAvatarUrl(userLogin) {
  if (!userLogin) return null;
  const login = String(userLogin).trim().toLowerCase().replace(/^@/, '');
  if (!login || login === 'anonymous' || login === 'user' || !/^[a-z0-9_]{1,25}$/.test(login)) {
    return null;
  }

  const cached = getCachedTwitchAvatar(login);
  if (cached.hit) {
    return cached.url;
  }
  if (twitchAvatarInflight.has(login)) {
    return twitchAvatarInflight.get(login);
  }

  const promise = (async () => {
    try {
      const fetcher = (typeof authFetch === 'function') ? authFetch : fetch;
      const res = await fetcher(`${API_BASE}/api/twitch/avatar?login=${encodeURIComponent(login)}`, {
        cache: 'no-store',
        signal: AbortSignal.timeout(2500)
      });
      if (!res.ok) return null;
      const data = await res.json();
      if (!data || data.status !== 'ok') return null;
      if (data.found === false) {
        setCachedTwitchAvatar(login, null);
        return null;
      }
      const url = typeof data.avatar_url === 'string' ? data.avatar_url.trim() : '';
      if (url && isSafeImageUrl(url)) {
        setCachedTwitchAvatar(login, url);
        return url;
      }
    } catch (e) {}
    return null;
  })().finally(() => {
    twitchAvatarInflight.delete(login);
  });

  twitchAvatarInflight.set(login, promise);
  return promise;
}

function createUserAvatarElement(userName, userColor, avatarUrl, userLogin, platform) {
  const avatarEl = document.createElement('div');
  avatarEl.className = 'user-avatar';
  const bgColor = getAvatarColor(userName, userColor);
  avatarEl.style.backgroundColor = bgColor;

  function renderImage(src) {
    if (!src || !isSafeImageUrl(src)) return;
    avatarEl.textContent = '';
    const img = document.createElement('img');
    img.className = 'avatar-img';
    img.src = src;
    img.alt = userName;
    img.onerror = () => {
      img.remove();
      avatarEl.textContent = getAvatarInitial(userName);
    };
    avatarEl.appendChild(img);
  }

  if (avatarUrl && isSafeImageUrl(avatarUrl)) {
    renderImage(avatarUrl);
  } else {
    avatarEl.textContent = getAvatarInitial(userName);
    // Twitch の場合のみ、ユーザーID/ログイン名から公式アバターアイコンを非同期取得して自動差し替え
    const login = userLogin || userName;
    if (login && platform === 'twitch') {
      getTwitchUserAvatarUrl(login).then(url => {
        if (url) renderImage(url);
      }).catch(() => {});
    }
  }
  return avatarEl;
}

// コミック吹き出しの上部テール (名前ピル左端から左上のアバターへ向かって突き刺さる上左向きベクターSVG)
function createBubbleTailSvg() {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('class', 'bubble-tail');
  svg.setAttribute('viewBox', '0 0 28 14');
  svg.setAttribute('aria-hidden', 'true');
  const fillPath = document.createElementNS('http://www.w3.org/2000/svg', 'path');
  fillPath.setAttribute('class', 'bubble-tail-fill');
  fillPath.setAttribute('d', 'M 12,11 L 1,1 L 25,11 Z');
  const strokePath = document.createElementNS('http://www.w3.org/2000/svg', 'path');
  strokePath.setAttribute('class', 'bubble-tail-stroke');
  strokePath.setAttribute('d', 'M 12,12 L 1,1 L 25,12');
  svg.appendChild(fillPath);
  svg.appendChild(strokePath);
  return svg;
}

// 既存コメントカードのDOMを確定済みデータから純粋再構築する（副作用なし）
function renderCommentCardContent(card, data, themeName, { isRerender = false } = {}) {
  const wasFadingOut = Boolean(
    card && card.classList && typeof card.classList.contains === 'function'
      ? card.classList.contains('fading-out')
      : (card && typeof card.className === 'string' && card.className.split(/\s+/).includes('fading-out'))
  );
  if (card && typeof card.removeChild === 'function') {
    while (card.firstChild) {
      card.removeChild(card.firstChild);
    }
  } else if (card && Array.isArray(card.children)) {
    card.children.length = 0;
  }
  const classes = ['feed-item', 'comment-card'];
  if (isRerender) classes.push('no-pop-in');
  if (wasFadingOut) classes.push('fading-out');
  card.className = classes.join(' ');

  const effectiveTheme = (themeName === 'comic') ? 'comic' : 'default';
  const {
    platform,
    userLogin,
    userName,
    userColor,
    avatarUrl,
    badges,
    fragments,
    japaneseResult,
    finalJapaneseText
  } = data;

  if (effectiveTheme === 'comic') {
    // コミック吹き出しスタイル（スト6風）
    if (userName) {
      const header = document.createElement('div');
      header.className = 'comment-header';

      header.appendChild(createUserAvatarElement(userName, userColor, avatarUrl, userLogin, platform));

      const pill = document.createElement('div');
      pill.className = 'author-pill';

      pill.appendChild(createPlatformIconBadge(platform));

      badges.forEach(b => {
        const span = document.createElement('span');
        span.className = `role-badge ${b.cls}`;
        span.textContent = b.label;
        pill.appendChild(span);
      });

      const nameEl = document.createElement('span');
      nameEl.className = 'user-name';
      nameEl.style.color = userColor || '#a970ff';
      nameEl.textContent = (userName && !userName.startsWith('@')) ? `@${userName}` : userName;
      pill.appendChild(nameEl);

      if (japaneseResult.isTranslated) {
        const langBadge = document.createElement('span');
        langBadge.className = 'lang-badge';
        langBadge.textContent = `🌐 ${japaneseResult.lang}→JA`;
        pill.appendChild(langBadge);
      }

      header.appendChild(pill);
      card.appendChild(header);
    }

    const bubble = document.createElement('div');
    bubble.className = 'comment-bubble';
    if (!userName) {
      bubble.classList.add('no-header');
    }

    const body = document.createElement('div');
    body.className = 'comment-body';
    appendChatFragmentsToBody(body, japaneseResult, fragments, finalJapaneseText);

    bubble.appendChild(body);
    if (userName) {
      bubble.appendChild(createBubbleTailSvg());
    }
    card.appendChild(bubble);
    return;
  }

  // 元のスタンダード（ダークグラス）スタイル
  const header = document.createElement('div');
  header.className = 'comment-header';

  header.appendChild(createPlatformIconBadge(platform));

  badges.forEach(b => {
    const span = document.createElement('span');
    span.className = `role-badge ${b.cls}`;
    span.textContent = b.label;
    header.appendChild(span);
  });

  const nameEl = document.createElement('span');
  nameEl.className = 'user-name';
  nameEl.style.color = userColor || '#a970ff';
  nameEl.textContent = userName || '匿名ユーザー';
  header.appendChild(nameEl);

  if (japaneseResult.isTranslated) {
    const langBadge = document.createElement('span');
    langBadge.className = 'lang-badge';
    langBadge.textContent = `🌐 ${japaneseResult.lang}→JA`;
    header.appendChild(langBadge);
  }

  const body = document.createElement('div');
  body.className = 'comment-body';
  appendChatFragmentsToBody(body, japaneseResult, fragments, finalJapaneseText);

  card.appendChild(header);
  card.appendChild(body);
}

// 既存アラートカードのDOMを確定済みデータから純粋再構築する（副作用なし）
function renderAlertCardContent(card, data, themeName, { isRerender = false } = {}) {
  const wasFadingOut = Boolean(
    card && card.classList && typeof card.classList.contains === 'function'
      ? card.classList.contains('fading-out')
      : (card && typeof card.className === 'string' && card.className.split(/\s+/).includes('fading-out'))
  );
  if (card && typeof card.removeChild === 'function') {
    while (card.firstChild) {
      card.removeChild(card.firstChild);
    }
  } else if (card && Array.isArray(card.children)) {
    card.children.length = 0;
  }

  const effectiveTheme = (themeName === 'comic') ? 'comic' : 'default';
  const {
    platform,
    kind,
    typeLabel,
    titleText,
    finalInputJa,
    effectiveUserName,
    userLogin,
    userColor,
    avatarUrl,
    badges
  } = data;

  if (effectiveTheme === 'comic') {
    const classes = ['feed-item', 'comment-card', 'alert-card-comic', `alert-${kind}`];
    if (isRerender) classes.push('no-pop-in');
    if (wasFadingOut) classes.push('fading-out');
    card.className = classes.join(' ');

    if (effectiveUserName) {
      const header = document.createElement('div');
      header.className = 'comment-header';

      header.appendChild(createUserAvatarElement(effectiveUserName, userColor, avatarUrl, userLogin, platform));

      const pill = document.createElement('div');
      pill.className = 'author-pill';

      pill.appendChild(createPlatformIconBadge(platform));

      const alertBadge = document.createElement('span');
      alertBadge.className = `role-badge alert-badge-${kind}`;
      alertBadge.textContent = typeLabel;
      pill.appendChild(alertBadge);

      badges.forEach(b => {
        const span = document.createElement('span');
        span.className = `role-badge ${b.cls}`;
        span.textContent = b.label;
        pill.appendChild(span);
      });

      const nameEl = document.createElement('span');
      nameEl.className = 'user-name';
      nameEl.style.color = userColor || (kind === 'cheer' ? '#f59e0b' : (kind === 'redemption' ? '#10b981' : (kind === 'milestone' ? '#f97316' : '#a970ff')));
      nameEl.textContent = (effectiveUserName && !effectiveUserName.startsWith('@')) ? `@${effectiveUserName}` : effectiveUserName;
      pill.appendChild(nameEl);

      header.appendChild(pill);
      card.appendChild(header);
    }

    const bubble = document.createElement('div');
    bubble.className = `comment-bubble alert-bubble alert-bubble-${kind}`;
    if (!effectiveUserName) {
      bubble.classList.add('no-header');
    }

    const alertActionLine = document.createElement('div');
    alertActionLine.className = 'alert-action-line';
    alertActionLine.textContent = titleText;
    bubble.appendChild(alertActionLine);

    if (finalInputJa) {
      const body = document.createElement('div');
      body.className = 'comment-body alert-comment-body';
      body.textContent = finalInputJa;
      bubble.appendChild(body);
    }

    if (effectiveUserName) {
      bubble.appendChild(createBubbleTailSvg());
    }
    card.appendChild(bubble);
    return;
  }

  // 元のスタンダード（ダークグラス）スタイル
  const classes = ['feed-item', 'alert-card', `alert-${kind}`];
  if (isRerender) classes.push('no-pop-in');
  if (wasFadingOut) classes.push('fading-out');
  card.className = classes.join(' ');

  const top = document.createElement('div');
  top.className = 'alert-top';

  const pill = document.createElement('span');
  pill.className = 'alert-type-label';
  pill.appendChild(createPlatformIconBadge(platform));
  const pillText = document.createElement('span');
  pillText.textContent = typeLabel;
  pill.appendChild(pillText);
  top.appendChild(pill);

  const title = document.createElement('div');
  title.className = 'alert-title';
  title.textContent = titleText;

  card.appendChild(top);
  card.appendChild(title);

  if (finalInputJa) {
    const msg = document.createElement('div');
    msg.className = 'alert-message';
    msg.textContent = finalInputJa;
    card.appendChild(msg);
  }
}

// テーマ切替時に表示中の既存コメント・アラートDOMを純粋再描画する（配信者モード対象外）
function rerenderExistingFeedForTheme(themeName) {
  if (typeof VIEWER_MODE !== 'undefined' && VIEWER_MODE.isStreamer) return;
  if (!stage) return;
  const effectiveTheme = (themeName === 'comic') ? 'comic' : 'default';
  const children = Array.from(stage.children || []);
  for (const card of children) {
    const data = card && card._feedRenderData;
    if (!data) continue;
    if (data.itemKind === 'comment') {
      renderCommentCardContent(card, data, effectiveTheme, { isRerender: true });
    } else if (data.itemKind === 'alert') {
      renderAlertCardContent(card, data, effectiveTheme, { isRerender: true });
    }
  }
}

// チャットテキストおよび絵文字要素を body に展開する共通ヘルパー
function appendChatFragmentsToBody(body, japaneseResult, fragments, finalJapaneseText) {
  if (japaneseResult.isTranslated || fragments.length === 0) {
    if (finalJapaneseText) {
      const textSpan = document.createElement('span');
      textSpan.textContent = finalJapaneseText + ' ';
      body.appendChild(textSpan);
    }
    fragments.filter(f => f.type === 'emote').forEach(f => {
      const src = resolveEmoteSrc(f);
      if (!src) return;
      const img = document.createElement('img');
      img.className = 'chat-emote';
      img.src = src;
      img.alt = f.text || 'emote';
      body.appendChild(img);
    });
  } else {
    fragments.forEach(f => {
      if (f.type === 'emote') {
        const src = resolveEmoteSrc(f);
        if (!src) return;
        const img = document.createElement('img');
        img.className = 'chat-emote';
        img.src = src;
        img.alt = f.text || 'emote';
        body.appendChild(img);
      } else if (f.text) {
        const span = document.createElement('span');
        span.textContent = f.text;
        body.appendChild(span);
      }
    });
  }
}

// ユーザー台帳キャッシュ（呼び方解決用・読み上げ専用、画面表示名には使わない）
const userLedgerMap = new Map();

function resolveLedgerUserId(platform, userLogin, authorChannelId, userId) {
  const plat = String(platform || '').trim().toLowerCase();
  if (plat === 'twitch') {
    return String(userLogin || '').trim().toLowerCase();
  }
  if (plat === 'youtube') {
    return String(authorChannelId || '').trim();
  }
  if (plat === 'twitcasting') {
    return String(userId || userLogin || '').trim();
  }
  return '';
}

function resolveSpokenUserName(platform, userId, fallbackDisplayName) {
  const plat = String(platform || '').trim().toLowerCase();
  if (plat && userId) {
    const entry = userLedgerMap.get(`${plat}:${userId}`);
    if (entry && typeof entry.call_name === 'string' && entry.call_name.trim()) {
      return { name: entry.call_name.trim(), hasCallName: true };
    }
  }
  return { name: sanitizeUsernameForSpeech(fallbackDisplayName), hasCallName: false };
}

function formatSpokenUserNameForComment(platform, userId, fallbackDisplayName) {
  const { name, hasCallName } = resolveSpokenUserName(platform, userId, fallbackDisplayName);
  return hasCallName ? name : `${name}さん`;
}

function replaceAlertUserName(text, userName, callName) {
  if (!text || !callName || !userName) return text;
  for (const pat of [`${userName} さん`, `${userName}さん`, userName]) {
    const idx = text.indexOf(pat);
    if (idx !== -1) {
      return text.slice(0, idx) + callName + text.slice(idx + pat.length);
    }
  }
  return text;
}

async function refreshUserLedger() {
  if (typeof VIEWER_MODE !== 'undefined' && !VIEWER_MODE.allowUserLedger) return false;
  try {
    const fetcher = (typeof authFetch === 'function') ? authFetch : fetch;
    const res = await fetcher(`${API_BASE}/api/comment-viewer/users`, { cache: 'no-store' });
    if (!res.ok) return false;
    const data = await res.json();
    if (!Array.isArray(data.users)) return false;
    userLedgerMap.clear();
    for (const u of data.users) {
      if (u && u.platform && u.user_id) {
        userLedgerMap.set(`${u.platform}:${u.user_id}`, u);
      }
    }
    return true;
  } catch (e) {
    // 台帳取得失敗時もコメント表示・読み上げは継続する
    return false;
  }
}

if (typeof VIEWER_MODE === 'undefined' || VIEWER_MODE.allowUserLedger) {
  refreshUserLedger();
  setInterval(refreshUserLedger, 60000);
}

function reportUserVisitAsync(platform, userId, displayName, messageId) {
  if (typeof VIEWER_MODE !== 'undefined' && !VIEWER_MODE.allowUserLedger) return;
  if (!platform || !userId || typeof authFetch !== 'function') return;
  authFetch(`${API_BASE}/api/comment-viewer/users/visit`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      platform,
      user_id: userId,
      display_name: displayName || '',
      message_id: messageId || ''
    })
  })
    .then((res) => (res && res.ok ? res.json() : null))
    .then((data) => {
      if (data && data.user && data.user.platform && data.user.user_id) {
        userLedgerMap.set(`${data.user.platform}:${data.user.user_id}`, data.user);
      }
    })
    .catch(() => {});
}

// 非同期翻訳待ちによるコメント表示順の逆転を防ぐ直列処理チェーン
let chatProcessingChain = Promise.resolve();

function handleIncomingChat(chatPayload) {
  chatProcessingChain = chatProcessingChain
    .then(() => processIncomingChatInternal(chatPayload))
    .catch((err) => console.warn('handleIncomingChat error:', err));
  return chatProcessingChain;
}

async function processIncomingChatInternal({
  platform = 'twitch',
  messageId,
  movieId = '',
  userId = '',
  userLogin,
  authorChannelId,
  userName,
  userColor,
  avatarUrl,
  badges = [],
  fragments = [],
  rawText = ''
}) {
  if (messageId && markProcessed(messageId)) return;

  const ledgerUserId = resolveLedgerUserId(platform, userLogin, authorChannelId, userId);
  reportUserVisitAsync(platform, ledgerUserId, userName, messageId);

  // 1. テキスト部分を抽出（スタンプ以外のテキスト）
  const extractedText = fragments
    .filter(f => f.type === 'text')
    .map(f => f.text)
    .join(' ')
    .trim() || (rawText || '').trim();

  // 履歴への記録 (UC-09 / Issue #131): 原文のまま送る（スタンプのみ非表示時も履歴は維持）
  if (window.FeedLog) {
    const feedRec = {
      kind: 'comment',
      id: messageId || undefined,
      source: platform,
      platform: platform,
      user: userName || '',
      userLogin: userLogin || '',
      text: extractedText
    };
    if (movieId) {
      feedRec.movie_id = String(movieId);
    }
    FeedLog.record(feedRec);
  }

  // 単一ゲート (Issue #239): スタンプのみコメントを非表示にする設定が有効な通常オーバーレイでは
  // ここで早期 return し、アバター取得・翻訳・字幕連動・DOM描画・TTS読み上げを一括で止める
  if (shouldHideEmoteOnlyComment(fragments)) return;

  // Twitch でアバター未取得ならキャッシュ済みURLのみ即適用（未キャッシュ時は createUserAvatarElement で非同期取得）
  if (platform === 'twitch' && !avatarUrl) {
    const login = String(userLogin || userName || '').trim().toLowerCase().replace(/^@/, '');
    if (login) {
      const cached = getCachedTwitchAvatar(login);
      if (cached.hit && cached.url) {
        avatarUrl = cached.url;
      }
    }
  }

  // 2. 先に日本語へ変換する（外国語の場合はここで日本語テキストに置き換わる）
  const japaneseResult = extractedText
    ? await convertCommentToJapanese(extractedText)
    : { text: '', isTranslated: false, lang: 'JA' };

  const finalJapaneseText = japaneseResult.text;

  // 3A. 日本語変換後のテキストを使ってビュワーのカードDOMを生成・表示
  const card = document.createElement('div');
  card.className = 'feed-item comment-card';
  if (messageId) card.dataset.messageId = String(messageId);
  if (userLogin) card.dataset.userLogin = String(userLogin).trim().toLowerCase();

  if (typeof VIEWER_MODE !== 'undefined' && VIEWER_MODE.isStreamer) {
    // ========================================================
    // 配信者モード用コンパクトカード（時刻・プラットフォーム・バッジ・翻訳原文併記）
    // ========================================================
    card.className = 'feed-item comment-card streamer-comment-card';

    const header = document.createElement('div');
    header.className = 'comment-header';

    const timeEl = document.createElement('span');
    timeEl.className = 'msg-time';
    timeEl.textContent = formatTimestampHHMM();
    header.appendChild(timeEl);

    header.appendChild(createPlatformIconBadge(platform));

    badges.forEach(b => {
      const span = document.createElement('span');
      span.className = `role-badge ${b.cls}`;
      span.textContent = b.label;
      header.appendChild(span);
    });

    const nameEl = document.createElement('span');
    nameEl.className = 'user-name';
    nameEl.style.color = userColor || '#a970ff';
    nameEl.textContent = userName || '匿名ユーザー';
    header.appendChild(nameEl);

    if (japaneseResult.isTranslated) {
      const langBadge = document.createElement('span');
      langBadge.className = 'lang-badge';
      langBadge.textContent = `🌐 ${japaneseResult.lang}→JA`;
      header.appendChild(langBadge);
    }

    const body = document.createElement('div');
    body.className = 'comment-body';
    appendChatFragmentsToBody(body, japaneseResult, fragments, finalJapaneseText);

    card.appendChild(header);
    card.appendChild(body);

    if (japaneseResult.isTranslated && extractedText && extractedText !== finalJapaneseText) {
      const origEl = document.createElement('div');
      origEl.className = 'comment-original';
      origEl.textContent = extractedText;
      card.appendChild(origEl);
    }

  } else {
    const commentRenderData = {
      itemKind: 'comment',
      platform,
      userLogin: userLogin || '',
      userName: userName || '',
      userColor: userColor || '',
      avatarUrl: avatarUrl || '',
      badges: Array.isArray(badges) ? badges.map(b => ({ label: b.label, cls: b.cls })) : [],
      fragments: Array.isArray(fragments) ? fragments.map(f => Object.assign({}, f)) : [],
      japaneseResult: {
        text: finalJapaneseText,
        isTranslated: Boolean(japaneseResult.isTranslated),
        lang: japaneseResult.lang || 'JA'
      },
      finalJapaneseText
    };
    card._feedRenderData = commentRenderData;
    renderCommentCardContent(card, commentRenderData, settings.theme, { isRerender: false });
    if (japaneseResult.isTranslated) {
      notifyForeignCommentToJimakuChan(japaneseResult.lang);
    }
  }

  appendFeedElement(card);

  // 3B. 変換済みの日本語テキストを VOICEVOX 読み上げへ流す
  if (finalJapaneseText) {
    const spokenName = formatSpokenUserNameForComment(platform, ledgerUserId, userName);
    const speech = settings.read_username
      ? `${spokenName}。${finalJapaneseText}`
      : finalJapaneseText;
    enqueueTts(speech);
  }
}

/* ========================================================
 * 各種アラート処理本体（userInput / messageText 両対応）
 * ======================================================== */
async function handleIncomingAlert({
  platform = 'twitch',
  alertId,
  kind,       // 'redemption' | 'follow' | 'sub' | 'cheer' | 'raid' | 'milestone'
  typeLabel,
  titleText,
  userInput = '',
  messageText = '',
  ttsText = '',
  userName = '',
  userLogin = '',
  authorChannelId = '',
  userColor = '',
  avatarUrl = '',
  badges = []
}) {
  if (alertId && markProcessed(alertId)) return;

  // 履歴への記録 (UC-09): 表示が確定したアラートを送る
  if (window.FeedLog) {
    FeedLog.record({
      kind: 'alert',
      id: alertId || undefined,
      source: platform,
      alertKind: kind,
      label: typeLabel || '',
      user: userName || '',
      userLogin: userLogin || '',
      title: titleText || '',
      text: (userInput || messageText || '').trim()
    });
  }

  const rawAlertMessage = (userInput || messageText || '').trim();
  let finalInputJa = rawAlertMessage;
  let alertTranslated = false;
  let alertLang = 'JA';
  if (rawAlertMessage) {
    const trans = await convertCommentToJapanese(rawAlertMessage);
    finalInputJa = trans.text;
    alertTranslated = Boolean(trans.isTranslated);
    alertLang = trans.lang || 'JA';
  }

  // ユーザー名の抽出フォールバック
  let effectiveUserName = userName;
  if (!effectiveUserName && titleText) {
    const m = titleText.match(/^(.+?)\s*さんが/);
    if (m) effectiveUserName = m[1].trim();
  }

  // Twitch でアバター未取得ならキャッシュ済みURLのみ即適用（未キャッシュ時は createUserAvatarElement で非同期取得）
  if (platform === 'twitch' && !avatarUrl) {
    const login = String(userLogin || effectiveUserName || '').trim().toLowerCase().replace(/^@/, '');
    if (login) {
      const cached = getCachedTwitchAvatar(login);
      if (cached.hit && cached.url) {
        avatarUrl = cached.url;
      }
    }
  }

  const card = document.createElement('div');

  if (typeof VIEWER_MODE !== 'undefined' && VIEWER_MODE.isStreamer) {
    // ========================================================
    // 配信者モード用イベントカード（時刻・原文併記・.event-card 付与）
    // ========================================================
    card.className = `feed-item alert-card event-card alert-${kind}`;

    const top = document.createElement('div');
    top.className = 'alert-top';

    const timeEl = document.createElement('span');
    timeEl.className = 'msg-time';
    timeEl.textContent = formatTimestampHHMM();
    top.appendChild(timeEl);

    const pill = document.createElement('span');
    pill.className = 'alert-type-label';
    pill.appendChild(createPlatformIconBadge(platform));
    const pillText = document.createElement('span');
    pillText.textContent = typeLabel;
    pill.appendChild(pillText);
    top.appendChild(pill);

    if (alertTranslated) {
      const langBadge = document.createElement('span');
      langBadge.className = 'lang-badge';
      langBadge.textContent = `🌐 ${alertLang}→JA`;
      top.appendChild(langBadge);
    }

    const title = document.createElement('div');
    title.className = 'alert-title';
    title.textContent = titleText;

    card.appendChild(top);
    card.appendChild(title);

    if (finalInputJa) {
      const msg = document.createElement('div');
      msg.className = 'alert-message';
      msg.textContent = finalInputJa;
      card.appendChild(msg);
      if (alertTranslated && rawAlertMessage && rawAlertMessage !== finalInputJa) {
        const origEl = document.createElement('div');
        origEl.className = 'comment-original';
        origEl.textContent = rawAlertMessage;
        card.appendChild(origEl);
      }
    }

  } else {
    const alertRenderData = {
      itemKind: 'alert',
      platform,
      kind,
      typeLabel: typeLabel || '',
      titleText: titleText || '',
      finalInputJa: finalInputJa || '',
      effectiveUserName: effectiveUserName || '',
      userLogin: userLogin || '',
      userColor: userColor || '',
      avatarUrl: avatarUrl || '',
      badges: Array.isArray(badges) ? badges.map(b => ({ label: b.label, cls: b.cls })) : []
    };
    card._feedRenderData = alertRenderData;
    renderAlertCardContent(card, alertRenderData, settings.theme, { isRerender: false });
  }

  appendFeedElement(card);

  if (settings.read_alerts) {
    const alertUserId = resolveLedgerUserId(platform, userLogin, authorChannelId);
    const entry = alertUserId ? userLedgerMap.get(`${String(platform || '').toLowerCase()}:${alertUserId}`) : null;
    const callName = (entry && typeof entry.call_name === 'string') ? entry.call_name.trim() : '';
    let speech = ttsText
      ? replaceAlertUserName(ttsText, userName, callName)
      : (() => {
          const baseTitle = replaceAlertUserName(titleText, userName, callName);
          return finalInputJa ? `${baseTitle}。${finalInputJa}` : baseTitle;
        })();
    enqueueTts(speech);
  }
}

/* ========================================================
 * テスト発火機能（生パケットの重複受信→重複排除パイプラインを一貫検証）
 * ======================================================== */
async function runTestTrigger(kind) {
  // 0. サンプル一括表示テスト（架空のサンプルコメント7件を描画）
  if (kind === 'sf6-demo') {
    const samples = [
      {
        userName: '',
        userColor: '#ffffff',
        text: 'サンプルコメント（名前なし）'
      },
      {
        userName: 'サンプルリスナー1',
        userColor: '#f97316',
        text: 'がんばれー！'
      },
      {
        userName: 'サンプルリスナー2',
        userColor: '#8b5cf6',
        text: 'いまのコンボすごかった'
      },
      {
        userName: 'サンプルリスナー3',
        userColor: '#eab308',
        text: '初見です、よろしくお願いします'
      },
      {
        userName: 'サンプルリスナー4',
        userColor: '#38bdf8',
        text: 'その技どうやって出すんですか？'
      },
      {
        userName: 'サンプルリスナー5',
        userColor: '#f43f5e',
        text: 'ナイスファイトでした'
      },
      {
        userName: 'サンプルリスナー6',
        userColor: '#10b981',
        text: '次も見に来ます'
      }
    ];

    setLog('⚡ サンプルコメント例（7件）を順番にテスト描画中...');
    samples.forEach((s, idx) => {
      setTimeout(() => {
        handleIncomingChat({
          platform: 'youtube',
          messageId: `sf6-demo-${idx}-${Date.now()}`,
          userName: s.userName,
          userColor: s.userColor,
          avatarUrl: s.avatarUrl || '',
          badges: s.badges || [],
          fragments: [{ type: 'text', text: s.text }]
        });
      }, idx * 320);
    });
    return;
  }

  // 1. YouTube 系イベント: server.py 側の InnerTube パーサー (_ingest_actions) に3重重複アクションを注入し、
  //    実際の /api/youtube/poll ポーリング経由で CommentViewer に拾わせる（サーバー未起動時のみローカルフォールバック）
  if (kind.startsWith('yt-')) {
    try {
      const res = await authFetch(`${API_BASE}/api/youtube/test`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ kind })
      });
      if (res.ok) {
        const info = await res.json();
        setLog(`🔴 YTテスト発火 (${kind}): 生アクション${info.simulated_raw_count}件注入 → 重複${info.duplicates_blocked}件ブロック`);
        if (typeof pollYouTubeLiveChat === 'function') {
          await pollYouTubeLiveChat();
        }
        return;
      }
    } catch (e) {}

    // サーバー未起動時のフォールバック（同一IDで3回呼び出してクライアント側の markProcessed 重複排除を検証）
    const dupId = `test-${kind}-${Date.now()}`;
    for (let i = 0; i < 3; i++) {
      if (kind === 'yt-jp-chat') {
        handleIncomingChat({
          platform: 'youtube',
          messageId: dupId,
          userName: 'サンプルリスナーYT',
          userColor: '#ff4e45',
          avatarUrl: 'https://images.unsplash.com/photo-1535713875002-d1d0cf377fde?auto=format&fit=crop&w=80&q=80',
          badges: [{ label: 'MEMBER', cls: 'badge-sub' }],
          fragments: [{ type: 'text', text: 'YouTubeから観てます！高画質で鍵盤もスプラも見やすいです！' }]
        });
      } else if (kind === 'yt-en-chat') {
        handleIncomingChat({
          platform: 'youtube',
          messageId: dupId,
          userName: 'Alex_From_YouTube',
          userColor: '#ff4e45',
          avatarUrl: 'https://images.unsplash.com/photo-1570295999919-56ceb5ecca61?auto=format&fit=crop&w=80&q=80',
          badges: [],
          fragments: [{ type: 'text', text: 'Watching from YouTube Live! Your stream setup is awesome!' }]
        });
      } else if (kind === 'yt-superchat') {
        handleIncomingAlert({
          platform: 'youtube',
          alertId: dupId,
          kind: 'cheer',
          typeLabel: '💴 SUPER CHAT (￥1,000)',
          titleText: 'YouTubeサポーター さんがスパチャを送りました！ ￥1,000',
          messageText: 'いつも楽しい配信ありがとうございます！応援してます！',
          ttsText: 'YouTubeで、YouTubeサポーターさんが、1000円のスーパーチャットを送りました！いつも楽しい配信ありがとうございます！応援してます！'
        });
      } else if (kind === 'yt-member') {
        handleIncomingAlert({
          platform: 'youtube',
          alertId: dupId,
          kind: 'sub',
          typeLabel: '⭐ YOUTUBE MEMBER',
          titleText: 'サンプルメンバーYT さん (新規メンバーシップ加入)',
          messageText: 'YouTubeメンバーシップ入りました！スタンプ使うの楽しみです！',
          ttsText: 'YouTubeで、サンプルメンバーYTさんがメンバーシップに加入しました！YouTubeメンバーシップ入りました！スタンプ使うの楽しみです！'
        });
      }
    }
    return;
  }

  // 1-B. ツイキャス系イベント: server.py 側のコメントパーサー (_ingest_comments) に3重重複コメントを注入し、
  //      実際の /api/twitcasting/poll ポーリング経由で CommentViewer に拾わせる（サーバー未起動時のみローカルフォールバック）
  if (kind.startsWith('tc-')) {
    try {
      const res = await authFetch(`${API_BASE}/api/twitcasting/test`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ kind })
      });
      if (res.ok) {
        const info = await res.json();
        setLog(`🔵 TCテスト発火 (${kind}): 生コメント${info.simulated_raw_count}件注入 → 重複${info.duplicates_blocked}件ブロック`);
        if (typeof pollTwitCastingChat === 'function') {
          await pollTwitCastingChat();
        }
        return;
      }
    } catch (e) {}

    const dupId = `test-${kind}-${Date.now()}`;
    for (let i = 0; i < 3; i++) {
      if (kind === 'tc-jp-chat') {
        handleIncomingChat({
          platform: 'twitcasting',
          messageId: dupId,
          movieId: 'test_movie_tc',
          userId: 'tc_test_user_jp',
          userLogin: 'sample_listener_tc',
          userName: 'サンプルリスナーTC',
          userColor: '#38bdf8',
          avatarUrl: 'https://images.unsplash.com/photo-1535713875002-d1d0cf377fde?auto=format&fit=crop&w=80&q=80',
          badges: [],
          fragments: [{ type: 'text', text: 'ツイキャスから観てます！音も映像もバッチリです！' }]
        });
      } else if (kind === 'tc-en-chat') {
        handleIncomingChat({
          platform: 'twitcasting',
          messageId: dupId,
          movieId: 'test_movie_tc',
          userId: 'tc_test_user_en',
          userLogin: 'alex_from_tc',
          userName: 'Alex_From_TC',
          userColor: '#38bdf8',
          avatarUrl: 'https://images.unsplash.com/photo-1570295999919-56ceb5ecca61?auto=format&fit=crop&w=80&q=80',
          badges: [],
          fragments: [{ type: 'text', text: 'Watching from TwitCasting! Great stream today!' }]
        });
      }
    }
    return;
  }

  // 2. Twitch 系イベント: IRC 生行パーサー (processRawIrcData) と EventSub ハンドラ (handleEventSubNotification) の
  //    両方に本番さながらの重複パケット群を同時注入して、1枚だけに制御されることを検証
  if (typeof simulateTwitchEventPacketBurst === 'function') {
    simulateTwitchEventPacketBurst(kind);
    setLog(`🟣 TW重複耐性テスト発火 (${kind}): IRC＋EventSub複数パケット同時注入 → 1枚に統合`);
  }
}

document.querySelectorAll('[data-test]').forEach(btn => {
  btn.addEventListener('click', () => runTestTrigger(btn.getAttribute('data-test')));
});
if (btnClearFeed) btnClearFeed.addEventListener('click', () => { stage.innerHTML = ''; });
