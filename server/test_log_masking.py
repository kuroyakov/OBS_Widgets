import contextlib
import io
import unittest

from server.handler import UnifiedWidgetHandler


class LogMaskingTests(unittest.TestCase):
    def _capture_log_message(self, request_line, status="302", size="-"):
        dummy = UnifiedWidgetHandler.__new__(UnifiedWidgetHandler)
        dummy.client_address = ("127.0.0.1", 12345)
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            dummy.log_message('"%s" %s %s', request_line, status, size)
        return buf.getvalue()

    def test_twitch_callback_query_is_redacted(self):
        out = self._capture_log_message(
            "GET /api/twitch/callback?code=secret_code&state=secret_state HTTP/1.1"
        )
        self.assertIn("/api/twitch/callback?<redacted>", out)
        self.assertNotIn("secret_code", out)
        self.assertNotIn("secret_state", out)

    def test_youtube_callback_query_is_redacted(self):
        out = self._capture_log_message(
            "GET /api/youtube/callback?code=yt_secret&state=yt_state HTTP/1.1"
        )
        self.assertIn("/api/youtube/callback?<redacted>", out)
        self.assertNotIn("yt_secret", out)
        self.assertNotIn("yt_state", out)

    def test_twitcasting_callback_query_is_redacted(self):
        out = self._capture_log_message(
            "GET /api/twitcasting/callback?code=tc_secret&state=tc_state HTTP/1.1"
        )
        self.assertIn("/api/twitcasting/callback?<redacted>", out)
        self.assertNotIn("tc_secret", out)
        self.assertNotIn("tc_state", out)

    def test_non_callback_paths_preserve_query(self):
        out = self._capture_log_message(
            "GET /api/status?channel=kuroyakov&verbose=1 HTTP/1.1",
            status="200",
        )
        self.assertIn("/api/status?channel=kuroyakov&verbose=1", out)
        self.assertNotIn("<redacted>", out)

    def test_callback_prefix_path_without_trailing_callback_is_not_masked(self):
        out = self._capture_log_message(
            "GET /api/callback/info?detail=ok HTTP/1.1",
            status="200",
        )
        self.assertIn("/api/callback/info?detail=ok", out)
        self.assertNotIn("<redacted>", out)


if __name__ == "__main__":
    unittest.main()
