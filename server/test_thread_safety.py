import json
import os
import tempfile
import threading
import unittest
from datetime import datetime, timezone

from server import feed_log, subtitle_lang, translator, youtube_chat


class ThreadSafetyTests(unittest.TestCase):
    def test_translator_cache_concurrent_access(self):
        orig_cache = translator._TRANSLATION_CACHE.copy()
        orig_max = translator._TRANSLATION_CACHE_MAX
        errors = []
        try:
            with translator._CACHE_LOCK:
                translator._TRANSLATION_CACHE.clear()
                translator._TRANSLATION_CACHE_MAX = 20

            def worker(tid):
                try:
                    for i in range(100):
                        key = f"hello-{tid}-{i % 30}"
                        translator._save_cache(
                            key,
                            {
                                "original_text": key,
                                "translated_text": f"こんにちは-{tid}-{i}",
                                "detected_lang": "en",
                                "is_translated": True,
                            },
                        )
                        with translator._CACHE_LOCK:
                            if key in translator._TRANSLATION_CACHE:
                                translator._TRANSLATION_CACHE.move_to_end(key)
                                _ = translator._TRANSLATION_CACHE[key]
                except Exception as exc:
                    errors.append(exc)

            threads = [threading.Thread(target=worker, args=(t,)) for t in range(8)]
            for th in threads:
                th.start()
            for th in threads:
                th.join(timeout=10)

            self.assertEqual(errors, [])
            self.assertLessEqual(len(translator._TRANSLATION_CACHE), 20)
        finally:
            with translator._CACHE_LOCK:
                translator._TRANSLATION_CACHE.clear()
                translator._TRANSLATION_CACHE.update(orig_cache)
                translator._TRANSLATION_CACHE_MAX = orig_max

    def test_subtitle_lang_concurrent_get_set_reset(self):
        with subtitle_lang._STATE_LOCK:
            orig_state = dict(subtitle_lang.SUBTITLE_LANG_STATE)
        errors = []
        try:
            def worker(tid):
                try:
                    for i in range(100):
                        if i % 5 == 0:
                            res = subtitle_lang.update_subtitle_lang_state({"reset": True})
                        elif i % 2 == 0:
                            res = subtitle_lang.update_subtitle_lang_state({"lang": "ko" if tid % 2 == 0 else "en"})
                        else:
                            res = subtitle_lang.get_current_subtitle_lang_status()
                        self.assertIn("lang", res)
                        self.assertIn("remaining_sec", res)
                        self.assertIn("last_foreign_comment_ts", res)
                        if res["lang"] == "en":
                            self.assertFalse(res["is_switched"])
                except Exception as exc:
                    errors.append(exc)

            threads = [threading.Thread(target=worker, args=(t,)) for t in range(8)]
            for th in threads:
                th.start()
            for th in threads:
                th.join(timeout=10)

            self.assertEqual(errors, [])
            final_status = subtitle_lang.get_current_subtitle_lang_status()
            self.assertIsInstance(final_status, dict)
            self.assertIn(final_status["lang"], subtitle_lang.SUBTITLE_LANG_NAMES_JA)
        finally:
            with subtitle_lang._STATE_LOCK:
                subtitle_lang.SUBTITLE_LANG_STATE.clear()
                subtitle_lang.SUBTITLE_LANG_STATE.update(orig_state)

    def test_youtube_chat_mark_seen_concurrent_bounds(self):
        mgr = youtube_chat.YouTubeLiveChatManager.__new__(youtube_chat.YouTubeLiveChatManager)
        mgr.lock = threading.Lock()
        mgr.seen_ids = set()
        mgr.seen_order = []
        errors = []

        def worker(tid):
            try:
                for i in range(250):
                    mgr._mark_seen(f"msg-{tid}-{i}")
                    mgr._mark_seen(f"shared-{i % 40}")
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(t,)) for t in range(8)]
        for th in threads:
            th.start()
        for th in threads:
            th.join(timeout=10)

        self.assertEqual(errors, [])
        self.assertLessEqual(len(mgr.seen_order), 500)
        self.assertEqual(len(mgr.seen_ids), len(mgr.seen_order))

    def test_feed_log_restore_releases_lock_during_twitch_check(self):
        orig_log_dir = feed_log.LOG_DIR
        orig_session_open = feed_log._session_open
        orig_state_restored = feed_log._state_restored
        orig_seen_ids = set(feed_log._seen_ids)
        orig_is_live = feed_log._twitch_stream_is_live

        lock_acquired_during_api = []
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                feed_log.LOG_DIR = tmpdir
                feed_log._session_open = False
                feed_log._state_restored = False
                feed_log._seen_ids.clear()

                now_iso = datetime.now(timezone.utc).isoformat()
                log_path = os.path.join(tmpdir, "feed-20261206.jsonl")
                with open(log_path, "w", encoding="utf-8") as f:
                    f.write(json.dumps({"kind": "stream", "event": "start", "ts": now_iso}) + "\n")
                    f.write(json.dumps({"kind": "comment", "id": "c-1", "ts": now_iso}) + "\n")

                def fake_is_live():
                    acquired = feed_log._lock.acquire(blocking=False)
                    lock_acquired_during_api.append(acquired)
                    if acquired:
                        feed_log._lock.release()
                    return True

                feed_log._twitch_stream_is_live = fake_is_live
                self.assertTrue(feed_log.session_open())
                self.assertEqual(lock_acquired_during_api, [True])
                self.assertIn("c-1", feed_log._seen_ids)
        finally:
            feed_log.LOG_DIR = orig_log_dir
            feed_log._session_open = orig_session_open
            feed_log._state_restored = orig_state_restored
            feed_log._seen_ids.clear()
            feed_log._seen_ids.update(orig_seen_ids)
            feed_log._twitch_stream_is_live = orig_is_live


if __name__ == "__main__":
    unittest.main()
