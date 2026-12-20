'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const ENV_CONFIG_CODE = fs.readFileSync(
  path.resolve(__dirname, '..', 'env-config.js'),
  'utf8'
);

function runEnvConfig({ fetchImpl, localEnv = {}, protocol = 'http:', host = 'localhost:8080' } = {}) {
  const warns = [];
  const sandbox = {
    console: {
      log() {},
      warn(...args) { warns.push(args.join(' ')); },
      error() {},
    },
    Promise,
    Date,
    Object,
    Array,
    Number,
    String,
    Boolean,
    Set,
    AbortController: globalThis.AbortController,
    setTimeout: globalThis.setTimeout,
    clearTimeout: globalThis.clearTimeout,
    localStorage: { getItem: () => null },
    location: { protocol, host, hostname: host.replace(/:\d+$/, '') },
    OBS_LOCAL_ENV: Object.assign({}, localEnv),
    fetch: fetchImpl,
  };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;
  vm.runInNewContext(ENV_CONFIG_CODE, sandbox, { filename: 'shared/env-config.js' });
  return { sandbox, warns };
}

test('Issue #197: env-config records success metrics and merges server config', async () => {
  let receivedSignal = null;
  const { sandbox, warns } = runEnvConfig({
    fetchImpl: async (_url, opts) => {
      receivedSignal = opts && opts.signal;
      return {
        ok: true,
        status: 200,
        json: async () => ({
          status: 'ok',
          obs_ws_port: 4466,
          obs_scene_names: { liveMain: 'Main' },
        }),
      };
    },
  });

  const cfg = await sandbox.OBSWidgetsEnv.configReady;
  assert.ok(receivedSignal, 'AbortController signal must be passed to /api/config fetch');
  assert.equal(cfg.obs_ws_port, 4466);
  assert.equal(sandbox.OBSWidgetsEnv.configStatus, 'ok');
  assert.equal(sandbox.OBSWidgetsEnv.configError, null);
  assert.equal(sandbox.__obsWidgetsConfigMetrics.attempts, 1);
  assert.equal(sandbox.__obsWidgetsConfigMetrics.failures, 0);
  assert.equal(sandbox.__obsWidgetsConfigMetrics.timeouts, 0);
  assert.equal(sandbox.__obsWidgetsConfigMetrics.lastStatus, 'ok');
  assert.equal(warns.length, 0);
});

test('Issue #197: env-config aborts hanging /api/config fetch on timeout, records metrics & warns, and resolves configReady', async () => {
  let aborted = false;
  const { sandbox, warns } = runEnvConfig({
    localEnv: { CONFIG_FETCH_TIMEOUT_MS: 40 },
    fetchImpl: (_url, opts) => new Promise((_resolve, reject) => {
      if (opts && opts.signal) {
        opts.signal.addEventListener('abort', () => {
          aborted = true;
          const err = new Error('The operation was aborted');
          err.name = 'AbortError';
          reject(err);
        });
      }
    }),
  });

  const cfg = await sandbox.OBSWidgetsEnv.configReady;
  assert.equal(aborted, true);
  assert.equal(cfg, null);
  assert.equal(sandbox.OBSWidgetsEnv.configStatus, 'timeout');
  assert.equal(sandbox.OBSWidgetsEnv.configError.reason, 'timeout');
  assert.equal(sandbox.OBSWidgetsEnv.configError.timeoutMs, 40);
  assert.equal(sandbox.__obsWidgetsConfigMetrics.attempts, 1);
  assert.equal(sandbox.__obsWidgetsConfigMetrics.failures, 1);
  assert.equal(sandbox.__obsWidgetsConfigMetrics.timeouts, 1);
  assert.equal(sandbox.__obsWidgetsConfigMetrics.lastStatus, 'timeout');
  assert.ok(warns.some((w) => w.includes('timeout')));
});

test('Issue #197: env-config records HTTP 500 and 401 failures without hanging configReady', async () => {
  const h500 = runEnvConfig({
    fetchImpl: async () => ({ ok: false, status: 500 }),
  });
  await h500.sandbox.OBSWidgetsEnv.configReady;
  assert.equal(h500.sandbox.OBSWidgetsEnv.configStatus, 'error');
  assert.equal(h500.sandbox.OBSWidgetsEnv.configError.reason, 'http_error');
  assert.equal(h500.sandbox.OBSWidgetsEnv.configError.status, 500);
  assert.equal(h500.sandbox.__obsWidgetsConfigMetrics.failures, 1);
  assert.equal(h500.sandbox.__obsWidgetsConfigMetrics.timeouts, 0);
  assert.ok(h500.warns.some((w) => w.includes('HTTP 500')));

  const h401 = runEnvConfig({
    fetchImpl: async () => ({ ok: false, status: 401 }),
  });
  await h401.sandbox.OBSWidgetsEnv.configReady;
  assert.equal(h401.sandbox.OBSWidgetsEnv.configStatus, 'unauthorized');
  assert.equal(h401.sandbox.OBSWidgetsEnv.configError.reason, 'unauthorized');
  assert.equal(h401.sandbox.__obsWidgetsConfigMetrics.failures, 1);
  assert.ok(h401.warns.some((w) => w.includes('HTTP 401')));
});
