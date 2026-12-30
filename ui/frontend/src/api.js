export async function apiFetch(path, options = {}) {
  const { timeoutMs = 0, headers: extraHeaders, signal: userSignal, ...restOpts } = options;
  let ctrl = null;
  let timer = null;
  let signal = userSignal;
  if (timeoutMs > 0 && !userSignal && typeof AbortController !== 'undefined') {
    ctrl = new AbortController();
    signal = ctrl.signal;
    timer = setTimeout(() => ctrl.abort(), timeoutMs);
  }
  let res;
  try {
    res = await fetch(path, {
      credentials: 'include',
      headers: {
        'Content-Type': 'application/json',
        ...(extraHeaders || {}),
      },
      signal,
      ...restOpts,
    });
  } catch (e) {
    if (timer) clearTimeout(timer);
    if (e && e.name === 'AbortError') {
      throw new Error(`请求超时 (${Math.round(timeoutMs / 1000)}s): ${path}`);
    }
    throw e;
  }
  if (timer) clearTimeout(timer);
  let data = null;
  try {
    data = await res.json();
  } catch {
    data = null;
  }
  if (!res.ok) {
    const err = new Error((data && data.error) || `HTTP ${res.status}`);
    err.status = res.status;
    err.data = data;
    throw err;
  }
  return data;
}

export function fmtSec(sec) {
  const s = Number(sec || 0);
  if (s <= 0) return '-';
  if (s < 60) return `${s}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m ${s % 60}s`;
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  return `${h}h ${m}m`;
}

export function fmtTs(epochSec) {
  if (!epochSec) return '-';
  const d = new Date(Number(epochSec) * 1000);
  if (Number.isNaN(d.getTime())) return '-';
  return d.toLocaleString('zh-CN', { hour12: false });
}

export function fmtUptime(sec) {
  const s = Number(sec || 0);
  const d = Math.floor(s / 86400);
  const h = Math.floor((s % 86400) / 3600);
  const m = Math.floor((s % 3600) / 60);
  if (d > 0) return `${d}d ${h}h`;
  return `${h}h ${m}m`;
}

export function naturalCompare(a, b) {
  const sa = String(a || '').toLowerCase();
  const sb = String(b || '').toLowerCase();
  const pa = sa.split(/(\d+)/).filter(Boolean);
  const pb = sb.split(/(\d+)/).filter(Boolean);
  const len = Math.max(pa.length, pb.length);
  for (let i = 0; i < len; i += 1) {
    if (i >= pa.length) return -1;
    if (i >= pb.length) return 1;
    const xa = pa[i];
    const xb = pb[i];
    const na = /^\d+$/.test(xa);
    const nb = /^\d+$/.test(xb);
    if (na && nb) {
      const diff = Number(xa) - Number(xb);
      if (diff !== 0) return diff;
    } else if (na !== nb) {
      return na ? -1 : 1;
    } else if (xa !== xb) {
      return xa < xb ? -1 : 1;
    }
  }
  return 0;
}

export const MCP_CLIENT_META = {
  agy: { id: 'agy', label: 'Antigravity', short: 'AGY', rank: 0, prefix: 'agy-mcp-', badgeCls: 'border-emerald-500/40 bg-emerald-500/15 text-emerald-200' },
  cursor: { id: 'cursor', label: 'Cursor', short: 'Cursor', rank: 1, prefix: 'cursor-mcp-', badgeCls: 'border-cyan-500/40 bg-cyan-500/15 text-cyan-200' },
  codex: { id: 'codex', label: 'Codex', short: 'Codex', rank: 2, prefix: 'codex-mcp-', badgeCls: 'border-violet-500/40 bg-violet-500/15 text-violet-200' },
  workbuddy: { id: 'workbuddy', label: 'WorkBuddy AI', short: 'WorkBuddy', rank: 3, prefix: 'wb-mcp-', badgeCls: 'border-amber-500/40 bg-amber-500/15 text-amber-200' },
  vscode: { id: 'vscode', label: 'VS Code', short: 'VS Code', rank: 4, prefix: 'vscode-mcp-', badgeCls: 'border-sky-500/40 bg-sky-500/15 text-sky-200' },
  webui_solo: { id: 'webui_solo', label: 'WebUI 单聊', short: 'Web 单聊', rank: 5, prefix: 'webui-mcp-', badgeCls: 'border-teal-500/40 bg-teal-500/15 text-teal-200' },
  webui_group: { id: 'webui_group', label: 'WebUI 群聊', short: 'Web 群聊', rank: 6, prefix: 'webui-grp_', badgeCls: 'border-indigo-500/40 bg-indigo-500/15 text-indigo-200' },
  webui_probe: { id: 'webui_probe', label: '临时探活', short: '探活', rank: 7, prefix: 'webui-probe-', badgeCls: 'border-slate-600/50 bg-slate-700/30 text-slate-300' },
  custom: { id: 'custom', label: '历史 / 自定义', short: '自定义', rank: 8, prefix: '', badgeCls: 'border-slate-600/50 bg-slate-800/70 text-slate-300' },
};

export const MCP_CLIENT_ORDER = ['agy', 'cursor', 'codex', 'workbuddy', 'vscode', 'webui_solo', 'webui_group', 'webui_probe', 'custom'];

export const MCP_CHANNEL_PREFIX_PRESETS = [
  { id: 'agy', label: 'AGY', prefix: 'agy-mcp-' },
  { id: 'cursor', label: 'Cursor', prefix: 'cursor-mcp-' },
  { id: 'codex', label: 'Codex', prefix: 'codex-mcp-' },
  { id: 'workbuddy', label: 'WorkBuddy', prefix: 'wb-mcp-' },
  { id: 'vscode', label: 'VS Code', prefix: 'vscode-mcp-' },
  { id: 'webui_solo', label: 'WebUI', prefix: 'webui-mcp-' },
];

export function classifyChannelClient(channel, info = null) {
  if (info && info.client_id && MCP_CLIENT_META[info.client_id]) {
    const base = MCP_CLIENT_META[info.client_id];
    return {
      ...base,
      is_legacy: Boolean(info.is_legacy),
      channel_slot: info.channel_slot || '',
      room_id: info.room_id || '',
      room_title: info.room_title || '',
    };
  }
  const raw = String(channel || '').trim();
  const low = raw.toLowerCase();
  const pack = (cid, isLegacy = false, slot = '', roomId = '') => ({
    ...MCP_CLIENT_META[cid],
    is_legacy: isLegacy,
    channel_slot: slot,
    room_id: roomId,
    room_title: info?.room_title || '',
  });
  let m = low.match(/^agy-mcp-(\d+)$/);
  if (m) return pack('agy', false, `#${Number(m[1])}`);
  m = low.match(/^(?:gpt|gemini|ds|deepseek|google)-(\d+)$/);
  if (m) return pack('agy', true, `#${Number(m[1])}`);
  m = low.match(/^cursor-mcp-(\d+)$/);
  if (m) return pack('cursor', false, `#${Number(m[1])}`);
  m = low.match(/^cursor-(?:gpt|gemini|ds|deepseek|google)-(\d+)$/);
  if (m) return pack('cursor', true, `#${Number(m[1])}`);
  m = low.match(/^codex-mcp-(\d+)$/);
  if (m) return pack('codex', false, `#${Number(m[1])}`);
  m = low.match(/^codex-(?:gpt|gemini|ds|deepseek|google)-(\d+)$/);
  if (m) return pack('codex', true, `#${Number(m[1])}`);
  m = low.match(/^wb-mcp-(\d+)$/);
  if (m) return pack('workbuddy', false, `#${Number(m[1])}`);
  m = low.match(/^wb-(?:gpt|gemini|ds|deepseek|google)-(\d+)$/);
  if (m) return pack('workbuddy', true, `#${Number(m[1])}`);
  m = low.match(/^vscode-mcp-(\d+)$/);
  if (m) return pack('vscode', false, `#${Number(m[1])}`);
  m = low.match(/^vscode-(?:gpt|gemini|ds|deepseek|google)-(\d+)$/);
  if (m) return pack('vscode', true, `#${Number(m[1])}`);
  m = low.match(/^webui-((?:grp|sub|rep|ret|rpt)_[a-z0-9]+)-mcp-(.+)$/);
  if (m) return pack('webui_group', false, m[2], m[1]);
  m = low.match(/^ui-((?:grp|sub|rep|ret|rpt)_[a-z0-9]+)-(?:chatgptweb|geminiweb|deepseekweb|googleweb)-(.+)$/);
  if (m) return pack('webui_group', true, m[2], m[1]);
  m = low.match(/^(?:webui-probe|probe|ui-test)-(.+)$/);
  if (m) return pack('webui_probe', low.startsWith('probe-'), m[1]);
  m = low.match(/^webui-mcp-(.+)$/);
  if (m) return pack('webui_solo', false, m[1]);
  m = low.match(/^ui-(?:chatgptweb|geminiweb|deepseekweb|googleweb)-(.+)$/);
  if (m) return pack('webui_solo', true, m[1]);
  return pack('custom', true, raw);
}

export function channelGroupRank(channel, info = null) {
  return classifyChannelClient(channel, info).rank;
}

export function sortBindingEntries(bindings, mode = 'group') {
  const entries = Object.entries(bindings || {});
  return entries.sort(([chA, infoA], [chB, infoB]) => {
    if (mode === 'account') {
      const d = naturalCompare(infoA?.account, infoB?.account);
      return d !== 0 ? d : naturalCompare(chA, chB);
    }
    if (mode === 'updated') {
      const d = Number(infoB?.updated_at || 0) - Number(infoA?.updated_at || 0);
      return d !== 0 ? d : naturalCompare(chA, chB);
    }
    const g = channelGroupRank(chA, infoA) - channelGroupRank(chB, infoB);
    return g !== 0 ? g : naturalCompare(chA, chB);
  });
}

export function groupBindingEntries(bindings, mode = 'group') {
  const sorted = sortBindingEntries(bindings, mode);
  const buckets = new Map();
  sorted.forEach(([ch, info]) => {
    const meta = classifyChannelClient(ch, info);
    if (!buckets.has(meta.id)) {
      buckets.set(meta.id, { meta, entries: [] });
    }
    buckets.get(meta.id).entries.push([ch, info, meta]);
  });
  return MCP_CLIENT_ORDER.filter((cid) => buckets.has(cid)).map((cid) => buckets.get(cid));
}