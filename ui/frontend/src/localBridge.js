import { apiFetch } from './api';

export const COMPANION_URL = 'http://127.0.0.1:8046';

let _readyMeta = null;

if (typeof window !== 'undefined') {
  window.addEventListener('message', (ev) => {
    if (ev.source !== window) return;
    if (ev.data?.source === 'agui-browser-bridge' && ev.data?.type === 'AGUI_BRIDGE_READY') {
      _readyMeta = ev.data.payload || { ok: true };
    }
  });
}

export function pingExtension(timeoutMs = 600) {
  if (_readyMeta?.ok) return Promise.resolve(_readyMeta);
  if (typeof window === 'undefined') return Promise.resolve({ ok: false });
  return new Promise((resolve) => {
    const reqId = `ping-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
    const timer = setTimeout(() => {
      window.removeEventListener('message', onMsg);
      resolve({ ok: false });
    }, timeoutMs);
    function onMsg(ev) {
      if (ev.source !== window) return;
      if (ev.data?.source === 'agui-browser-bridge' && ev.data?.type === 'AGUI_BRIDGE_RESP' && ev.data?.reqId === reqId) {
        clearTimeout(timer);
        window.removeEventListener('message', onMsg);
        const p = ev.data.payload || { ok: false };
        if (p.ok) _readyMeta = p;
        resolve(p);
      }
    }
    window.addEventListener('message', onMsg);
    window.postMessage({ source: 'agui-page', type: 'AGUI_BRIDGE_PING', reqId }, '*');
  });
}

export function callExtension(type, payload = {}, timeoutMs = 15000) {
  return new Promise((resolve, reject) => {
    const reqId = `ext-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
    const timer = setTimeout(() => {
      window.removeEventListener('message', onMsg);
      reject(new Error(`浏览器桥接扩展响应超时 (${type})`));
    }, timeoutMs);
    function onMsg(ev) {
      if (ev.source !== window) return;
      if (ev.data?.source === 'agui-browser-bridge' && ev.data?.type === 'AGUI_BRIDGE_RESP' && ev.data?.reqId === reqId) {
        clearTimeout(timer);
        window.removeEventListener('message', onMsg);
        const resp = ev.data.payload;
        if (!resp || resp.ok === false) {
          reject(new Error(resp?.error || `Extension action failed: ${type}`));
        } else {
          resolve(resp);
        }
      }
    }
    window.addEventListener('message', onMsg);
    window.postMessage({ source: 'agui-page', type, reqId, payload }, '*');
  });
}

export async function callCompanion(path, method = 'GET', body = null, timeoutMs = 12000) {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    const opts = {
      method,
      headers: {
        'X-Local-UI-Request': '1',
        ...(body !== null ? { 'Content-Type': 'application/json' } : {}),
      },
      signal: ctrl.signal,
      ...(body !== null ? { body: JSON.stringify(body) } : {}),
    };
    const resp = await fetch(`${COMPANION_URL}${path}`, opts);
    const data = await resp.json().catch(() => ({ ok: false, error: `HTTP ${resp.status}` }));
    if (!resp.ok || data?.ok === false) {
      throw new Error(data?.error?.message || data?.error || `Companion HTTP ${resp.status}`);
    }
    return data;
  } finally {
    clearTimeout(timer);
  }
}

async function fetchDshStatusWithTimeout(timeoutMs = 18000) {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    return await apiFetch('/api/local-host/status', { signal: ctrl.signal });
  } catch (e) {
    return { ok: false, error: e?.name === 'AbortError' ? 'DSH status timeout' : e.message };
  } finally {
    clearTimeout(timer);
  }
}

export async function probeAllLocalBridges({ includeDsh = true, onFastReady = null, dshTimeoutMs = 18000 } = {}) {
  const fsAccessApi = typeof window !== 'undefined' && typeof window.showOpenFilePicker === 'function';
  const extP = pingExtension().catch(() => ({ ok: false }));
  const compP = callCompanion('/local/agent-info', 'GET', null, 2500).catch((e) => ({ ok: false, error: e.message }));
  const dshP = includeDsh ? fetchDshStatusWithTimeout(dshTimeoutMs) : Promise.resolve({ ok: false, skipped: true });

  const [extension, companion] = await Promise.all([extP, compP]);
  const fastState = { extension, companion, dsh: { ok: false, loading: includeDsh }, fsAccessApi };
  if (typeof onFastReady === 'function') {
    onFastReady(fastState);
  }
  const dsh = await dshP;
  return { extension, companion, dsh, fsAccessApi };
}

export async function extractBrowserCookiesSmart(
  pool,
  { profile = '', cookies_path = '', browser = '', email = '', note = '', account = '', mode = 'auto' } = {}
) {
  const bridges = await probeAllLocalBridges({ includeDsh: mode === 'dsh' || mode === 'auto' });

  if ((mode === 'extension' || (mode === 'auto' && !profile)) && bridges.extension?.ok) {
    const extRes = await callExtension('EXTRACT_POOL_COOKIES', { pool });
    if (extRes?.cookies_count > 0 && extRes?.storage_state) {
      return { via: 'extension', ...extRes };
    }
    if (mode === 'extension') {
      throw new Error('扩展未在当前 Chrome 读取到该站 Cookie，请先在当前浏览器标签页登录');
    }
  }

  if ((mode === 'companion' || mode === 'auto') && bridges.companion?.ok) {
    const compRes = await callCompanion('/local/web-pool/extract-chrome-cookies', 'POST', {
      pool,
      profile,
      cookies_path,
      browser,
    });
    return { via: 'companion', ...compRes };
  }

  if ((mode === 'dsh' || mode === 'auto') && bridges.dsh?.thinkbook_reachable) {
    const dshRes = await apiFetch('/api/local-host/extract-chrome-cookies', {
      method: 'POST',
      body: JSON.stringify({ pool, profile, email, note, account }),
    });
    return { via: 'dsh_imported', imported: true, ...dshRes };
  }

  throw new Error('未检测到本机扩展 / Companion (:8046) / DSH ThinkBook 通道；请先启用扩展或运行 companion.sh');
}

export async function execLocalCommandSmart(cmd, cwd = '~', mode = 'auto') {
  const ext = mode === 'extension' || mode === 'auto' ? await pingExtension() : { ok: false };
  if (ext?.ok && mode !== 'companion' && mode !== 'dsh') {
    try {
      const r = await callExtension('HOST_EXEC', { cmd, cwd, timeout_sec: 30 }, 35000);
      return { via: r.transport || 'extension', ...r };
    } catch {
      if (mode === 'extension') throw new Error('Chrome Extension Native Host 不可用');
    }
  }
  if (mode !== 'dsh') {
    try {
      const r = await callCompanion('/local/exec', 'POST', { cmd, cwd, timeout_sec: 30 }, 35000);
      return { via: 'companion_8046', ...r };
    } catch (e) {
      if (mode === 'companion') throw e;
    }
  }
  const dshR = await apiFetch('/api/local-host/exec', {
    method: 'POST',
    body: JSON.stringify({ cmd, cwd, timeout_sec: 30 }),
  });
  return { via: 'dsh_8791', ...dshR };
}

export async function fsListSmart(path = '~', mode = 'auto') {
  if (mode !== 'dsh') {
    try {
      const r = await callCompanion('/local/fs/list', 'POST', { path, limit: 200 }, 10000);
      return { via: 'companion_8046', ...r };
    } catch (e) {
      if (mode === 'companion') throw e;
    }
  }
  const dshR = await apiFetch('/api/local-host/fs/list', { method: 'POST', body: JSON.stringify({ path, limit: 200 }) });
  return { via: 'dsh_8791', ...dshR };
}

export async function fsReadSmart(path, mode = 'auto') {
  if (mode !== 'dsh') {
    try {
      const r = await callCompanion('/local/fs/read', 'POST', { path }, 10000);
      return { via: 'companion_8046', ...r };
    } catch (e) {
      if (mode === 'companion') throw e;
    }
  }
  const dshR = await apiFetch('/api/local-host/fs/read', { method: 'POST', body: JSON.stringify({ path }) });
  return { via: 'dsh_8791', ...dshR };
}

export async function fsWriteSmart(path, content, mode = 'auto') {
  if (mode !== 'dsh') {
    try {
      const r = await callCompanion('/local/fs/write', 'POST', { path, content, backup: true }, 10000);
      return { via: 'companion_8046', ...r };
    } catch (e) {
      if (mode === 'companion') throw e;
    }
  }
  const dshR = await apiFetch('/api/local-host/fs/write', { method: 'POST', body: JSON.stringify({ path, content, backup: true }) });
  return { via: 'dsh_8791', ...dshR };
}

export async function pickLocalFileViaFsApi() {
  if (typeof window === 'undefined' || typeof window.showOpenFilePicker !== 'function') {
    throw new Error('当前浏览器环境不支持 File System Access API (showOpenFilePicker)');
  }
  const [handle] = await window.showOpenFilePicker({ multiple: false });
  const file = await handle.getFile();
  const content = await file.text();
  return { ok: true, name: file.name, size: file.size, content, via: 'file_system_access_api' };
}

export const WEB_BRIDGE_POOLS = new Set(['chatgpt-web', 'gemini-web', 'deepseek-web', 'google-web', 'google-media', 'gmail']);

export async function getLocalAgentInfoSmart() {
  try {
    const info = await callCompanion('/local/agent-info', 'GET', null, 3000);
    if (info?.ok) return { via: 'companion_8046', ...info };
  } catch {
    // Fallback to browser extension native host
  }
  const ext = await pingExtension(700);
  if (ext?.ok) {
    const r = await callExtension('AGENT_INFO', {}, 8000);
    return { via: r.transport || 'extension', ...r };
  }
  throw new Error('本机 Companion (:8046) 与 Chrome 桥接扩展均未就绪');
}

export async function applyAppSwitchSmart(bundle, opts = {}) {
  if (!bundle || typeof bundle !== 'object') {
    throw new Error('缺少有效的切号凭据包 (bundle)');
  }
  const app = String(bundle.app || bundle.pool || '').toLowerCase();
  const mode = opts.mode || 'auto';

  if (WEB_BRIDGE_POOLS.has(app)) {
    const ext = await pingExtension(800);
    if (ext?.ok && mode !== 'companion') {
      const res = await callExtension('INJECT_POOL_COOKIES', {
        pool: bundle.pool || app,
        cookies: bundle.cookies || [],
        clear_existing: bundle.clear_existing !== false,
        open_tab: bundle.open_tab !== false,
        focus_tab: opts.focusTab !== false,
        login_url: bundle.login_url || '',
      }, 20000);
      return { via: 'chrome_extension', ...res };
    }
    const comp = await callCompanion('/local/apps/apply', 'POST', { bundle }, 25000);
    return { via: 'companion_isolated_browser', ...comp };
  }

  const applyTimeoutMs = app === 'antigravity' ? 65000 : 45000;
  let compErr = null;
  if (mode !== 'extension') {
    try {
      const comp = await callCompanion('/local/apps/apply', 'POST', { bundle }, applyTimeoutMs);
      return { via: 'companion_8046', ...comp };
    } catch (e) {
      compErr = e;
    }
  }

  const ext = await pingExtension(800);
  if (ext?.ok) {
    const res = await callExtension('APPLY_APP_SWITCH', { bundle }, applyTimeoutMs);
    return { via: res.transport || 'extension', ...res };
  }

  throw new Error(
    compErr
      ? `本机 Companion (:8046) 不可用 (${compErr.message})，且 Chrome 扩展未激活；可切换上方目标主机为「ThinkBook (DSH)」或安装本机 Companion`
      : '未检测到本机 Companion (:8046) 或 Chrome 桥接扩展'
  );
}

export async function batchExtractAllGoogleSmart({
  browser = '',
  includeAppCookies = true,
  verifyOnline = true,
  propagatePools = true,
  cleanShells = true,
  forceOverwrite = false,
  autoOnboardPlatforms = true,
  skipEmails = [],
  asyncJob = true,
} = {}) {
  let companionErr = '';
  const cleanSkip = Array.isArray(skipEmails) ? skipEmails.filter(Boolean) : [];
  const comp = await callCompanion('/local/agent-info', 'GET', null, 2500).catch(() => ({ ok: false }));
  if (comp?.ok) {
    try {
      const ext = await callCompanion('/local/web-pool/extract-all-google', 'POST', {
        browser,
        include_app_cookies: includeAppCookies,
        skip_emails: cleanSkip,
        compact: true,
        compressed: true,
      }, 90000);
      const hasAccounts = Boolean(ext?.zlib_b64) || Array.isArray(ext?.accounts);
      if (ext?.ok && hasAccounts) {
        const upPayload = ext?.zlib_b64
          ? {
              compressed: true,
              zlib_b64: ext.zlib_b64,
              hostname: ext.hostname,
              browser: ext.browser,
              total_scanned: ext.total_scanned,
              extracted_count: ext.extracted_count,
            }
          : ext;
        if (asyncJob) {
          const jobRes = await apiFetch('/api/emails/gmail/seal-job', {
            method: 'POST',
            body: JSON.stringify({
              mode: 'thinkbook_batch',
              ...upPayload,
              verify_online: verifyOnline,
              propagate_pools: propagatePools,
              clean_shells: cleanShells,
              force_overwrite: forceOverwrite,
              auto_onboard_platforms: autoOnboardPlatforms,
            }),
          });
          return { via: 'companion', ...ext, ...jobRes };
        }
        const imp = await apiFetch('/api/emails/gmail/batch-import', {
          method: 'POST',
          body: JSON.stringify({
            ...upPayload,
            verify_online: verifyOnline,
            propagate_pools: propagatePools,
            clean_shells: cleanShells,
            force_overwrite: forceOverwrite,
            auto_onboard_platforms: autoOnboardPlatforms,
          }),
        });
        return { via: 'companion', ...ext, ...imp };
      }
      companionErr = ext?.error || 'Companion extract-all-google returned no accounts';
    } catch (e) {
      companionErr = e?.message || 'Companion error';
    }
  }
  try {
    const dshRes = await apiFetch('/api/local-host/batch-extract-google-chrome', {
      method: 'POST',
      body: JSON.stringify({
        browser,
        include_app_cookies: includeAppCookies,
        verify_online: verifyOnline,
        propagate_pools: propagatePools,
        clean_shells: cleanShells,
        force_overwrite: forceOverwrite,
        auto_onboard_platforms: autoOnboardPlatforms,
        skip_emails: cleanSkip,
        async_job: asyncJob,
      }),
    });
    return { via: 'dsh', ...dshRes };
  } catch (e) {
    const msg = companionErr ? `本机 Companion(${companionErr}) 与 DSH 均失败: ${e.message}` : e.message;
    throw new Error(msg);
  }
}

