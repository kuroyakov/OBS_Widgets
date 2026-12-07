#!/usr/bin/env python3
"""CommentViewer/js/twitch-client.js の IRC コマンドトークン厳密一致テスト (Issue #110)。"""

import os
import shutil
import subprocess
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TWITCH_CLIENT_JS = os.path.join(REPO_ROOT, "CommentViewer", "js", "twitch-client.js")


class TestTwitchIrcParser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not shutil.which("node"):
            raise unittest.SkipTest("node binary is required for IRC parser JS test")

    def test_command_tokens_strict_and_body_not_misinterpreted(self):
        script = f"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

const code = fs.readFileSync({TWITCH_CLIENT_JS!r}, 'utf8');
const chatCalls = [];
const alertCalls = [];
const feedLogCalls = [];
const statusCalls = [];
const logCalls = [];
const dotIrc = {{ className: 'dot' }};

const feedLogApi = {{
  record: (entry) => feedLogCalls.push(entry)
}};
const sandbox = {{
  console,
  Date,
  String,
  RegExp,
  channelName: 'mych',
  ircWs: null,
  WebSocket: {{ OPEN: 1 }},
  dotIrc,
  btnOauthUpgrade: null,
  document: {{ addEventListener: () => {{}} }},
  setInterval: () => 0,
  setLog: (msg) => logCalls.push(msg),
  updateViewerStatus: (st) => statusCalls.push(st),
  parseIrcTags: (tagPart) => {{
    const out = {{}};
    if (!tagPart) return out;
    for (const pair of tagPart.split(';')) {{
      const eq = pair.indexOf('=');
      if (eq !== -1) out[pair.slice(0, eq)] = pair.slice(eq + 1);
    }}
    return out;
  }},
  markProcessed: () => {{}},
  recordSuppressedAlertChat: () => {{}},
  cancelPendingChatTimer: () => {{}},
  isSuppressedAlertChat: () => false,
  buildFragmentsFromIrc: (text) => [{{ type: 'text', text }}],
  extractRoleBadgesFromIrc: () => [],
  isDuplicateAlertSignature: () => false,
  handleIncomingChat: (ev) => chatCalls.push(ev),
  handleIncomingAlert: (ev) => alertCalls.push(ev),
  FeedLog: feedLogApi,
  window: {{
    FeedLog: feedLogApi
  }}
}};
sandbox.globalThis = sandbox;
vm.runInNewContext(code, sandbox);

// 1) 本文にコマンド文字列を含む PRIVMSG で誤発火しないこと
const malicious = [
  '@id=m1;display-name=Viewer1 :viewer1!viewer1@viewer1.tmi.twitch.tv PRIVMSG #mych :CLEARMSG #mych',
  '@id=m2;display-name=Viewer2 :viewer2!viewer2@viewer2.tmi.twitch.tv PRIVMSG #mych :CLEARCHAT #mych :victim',
  '@id=m3;display-name=Viewer3 :viewer3!viewer3@viewer3.tmi.twitch.tv PRIVMSG #mych :USERNOTICE #mych :hi',
  '@id=m4;display-name=Viewer4 :viewer4!viewer4@viewer4.tmi.twitch.tv PRIVMSG #mych :JOIN #mych :End of /NAMES list'
].join('\\r\\n');

sandbox.processRawIrcData(malicious, 'mych');
assert.strictEqual(chatCalls.length, 4);
assert.strictEqual(alertCalls.length, 0);
assert.strictEqual(feedLogCalls.length, 0);
assert.strictEqual(statusCalls.length, 0);
assert.strictEqual(dotIrc.className, 'dot');

// 2) 正規の JOIN / 366 / USERNOTICE / CLEARMSG / CLEARCHAT が動作すること
sandbox.processRawIrcData(':bot!bot@bot.tmi.twitch.tv JOIN #mych', 'mych');
assert.strictEqual(dotIrc.className, 'dot ok');
assert.strictEqual(statusCalls.length, 1);

dotIrc.className = 'dot';
sandbox.processRawIrcData(':tmi.twitch.tv 366 bot #mych :End of /NAMES list', 'mych');
assert.strictEqual(dotIrc.className, 'dot ok');
assert.strictEqual(statusCalls.length, 2);

sandbox.processRawIrcData('@id=u1;msg-id=sub;login=subuser;display-name=SubUser :tmi.twitch.tv USERNOTICE #mych :hello', 'mych');
assert.strictEqual(alertCalls.length, 1);

sandbox.processRawIrcData('@target-msg-id=m1;login=viewer1 :tmi.twitch.tv CLEARMSG #mych :CLEARMSG #mych', 'mych');
assert.strictEqual(feedLogCalls.length, 1);
assert.strictEqual(feedLogCalls[0].kind, 'deletion');
assert.strictEqual(feedLogCalls[0].targetId, 'm1');

sandbox.processRawIrcData('@room-id=1 :tmi.twitch.tv CLEARCHAT #mych :victim', 'mych');
assert.strictEqual(feedLogCalls.length, 2);
assert.strictEqual(feedLogCalls[1].kind, 'deletion');
assert.strictEqual(feedLogCalls[1].targetUser, 'victim');
"""
        proc = subprocess.run(
            ["node", "-e", script],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr or proc.stdout)


if __name__ == "__main__":
    unittest.main()
