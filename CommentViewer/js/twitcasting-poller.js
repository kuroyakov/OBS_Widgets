// ========================================================
// ツイキャス（TwitCasting）コメント取得ポーリング (js/twitcasting-poller.js)
// ========================================================
'use strict';

let tcLatestSeq = -1;
let tcInitialSynced = false;
let tcPollTimer = null;
let isPollingTc = false;
let tcUnavailable = false;

async function pollTwitCastingChat() {
  if (isPollingTc || tcUnavailable) return;
  isPollingTc = true;

  const controller = new AbortController();
  const timeoutId = setTimeout(() => controller.abort(), 6000);

  try {
    const sinceParam = tcInitialSynced ? tcLatestSeq : -1;
    const res = await fetch(`${API_BASE}/api/twitcasting/poll?since=${sinceParam}`, {
      cache: 'no-store',
      signal: controller.signal
    });
    if (res.status === 404) {
      // twitcasting_chat.py 不在構成では静かに停止する
      tcUnavailable = true;
      if (tcPollTimer) {
        clearInterval(tcPollTimer);
        tcPollTimer = null;
      }
      if (window.StreamerMode && typeof window.StreamerMode.onTwitCastingStatus === 'function') {
        try {
          window.StreamerMode.onTwitCastingStatus({
            status: 'disabled',
            movieId: '',
            userId: '',
            error: '',
            serverOk: true
          });
        } catch (e) {}
      }
      return;
    }
    if (res.ok) {
      const data = await res.json();
      const isFirstSync = !tcInitialSynced;
      if (typeof data.latest_seq === 'number') {
        // サーバー再起動や再接続で latest_seq が巻き戻った場合も自動追従
        if (isFirstSync || data.latest_seq > tcLatestSeq || data.latest_seq < tcLatestSeq) {
          tcLatestSeq = data.latest_seq;
        }
        tcInitialSynced = true;
      }

      if (window.StreamerMode && typeof window.StreamerMode.onTwitCastingStatus === 'function') {
        try {
          window.StreamerMode.onTwitCastingStatus({
            status: data.status || 'unknown',
            movieId: data.movie_id || '',
            userId: data.twitcasting_user_id || '',
            error: data.error || '',
            serverOk: true
          });
        } catch (e) {}
      }

      // リロード直後の初回同期時は過去ログを再描画・再読み上げせず、以降の新着イベントのみ処理する
      if (!isFirstSync && Array.isArray(data.events)) {
        for (const ev of data.events) {
          if (ev.event_type === 'chat') {
            handleIncomingChat({
              platform: 'twitcasting',
              messageId: ev.messageId,
              movieId: ev.movieId || data.movie_id || '',
              userId: ev.userId || '',
              userLogin: ev.userLogin || '',
              userName: ev.userName,
              userColor: ev.userColor || '#38bdf8',
              avatarUrl: ev.avatarUrl || '',
              badges: ev.badges || [],
              fragments: ev.fragments || [],
              rawText: ev.rawText || ''
            });
          }
        }
      }
    } else {
      throw new Error(`HTTP ${res.status}`);
    }
  } catch (e) {
    if (window.StreamerMode && typeof window.StreamerMode.onTwitCastingStatus === 'function') {
      try {
        window.StreamerMode.onTwitCastingStatus({
          status: 'error',
          error: (e && e.message) || 'server_unreachable',
          serverOk: false
        });
      } catch (err) {}
    }
  } finally {
    clearTimeout(timeoutId);
    isPollingTc = false;
  }
}

function startTwitCastingPolling() {
  if (tcPollTimer) clearInterval(tcPollTimer);
  tcUnavailable = false;
  tcInitialSynced = false;
  tcLatestSeq = -1;
  pollTwitCastingChat();
  tcPollTimer = setInterval(pollTwitCastingChat, 5000);
}

startTwitCastingPolling();
