(() => {
  'use strict';

  const DEFAULT_PORT = 8080;

  function parseValidPort(raw) {
    const str = String(raw == null ? '' : raw).trim();
    if (!/^[0-9]+$/.test(str)) return null;
    const port = Number(str);
    if (!Number.isInteger(port) || port < 1 || port > 65535) return null;
    return port;
  }

  document.addEventListener('DOMContentLoaded', () => {
    const portInput = document.getElementById('server-port');
    const tokenInput = document.getElementById('api-token');
    const btnSave = document.getElementById('btn-save');
    const btnReset = document.getElementById('btn-reset');
    const statusEl = document.getElementById('status');

    function showStatus(msg, isError) {
      statusEl.textContent = msg;
      statusEl.className = isError ? 'status-err' : 'status-ok';
    }

    chrome.storage.local.get({ serverPort: DEFAULT_PORT, apiToken: '' }, (items) => {
      const port = parseValidPort(items.serverPort) || DEFAULT_PORT;
      portInput.value = String(port);
      tokenInput.value = typeof items.apiToken === 'string' ? items.apiToken : '';
    });

    btnSave.addEventListener('click', () => {
      const port = parseValidPort(portInput.value);
      if (port === null) {
        showStatus('1〜65535 の整数を入力してください。', true);
        return;
      }
      const apiToken = String(tokenInput.value || '').trim();
      chrome.storage.local.set({ serverPort: port, apiToken }, () => {
        if (chrome.runtime && chrome.runtime.lastError) {
          showStatus(`保存に失敗しました: ${chrome.runtime.lastError.message}`, true);
          return;
        }
        portInput.value = String(port);
        tokenInput.value = apiToken;
        showStatus(`保存しました（ポート: ${port}${apiToken ? ' / トークン設定済み' : ' / トークン未設定'}）`, false);
      });
    });

    btnReset.addEventListener('click', () => {
      portInput.value = String(DEFAULT_PORT);
      tokenInput.value = '';
      chrome.storage.local.set({ serverPort: DEFAULT_PORT, apiToken: '' }, () => {
        if (chrome.runtime && chrome.runtime.lastError) {
          showStatus(`リセットに失敗しました: ${chrome.runtime.lastError.message}`, true);
          return;
        }
        showStatus(`デフォルト (${DEFAULT_PORT} / トークン空) に戻しました。`, false);
      });
    });
  });
})();
