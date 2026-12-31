import React, { useCallback, useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Check, ChevronDown, Monitor, RefreshCw, Smartphone } from 'lucide-react';
import { apiFetch } from '../api';

export const DEFAULT_FALLBACK_TARGETS = {
  hosts: [
    {
      id: 'leishen',
      kind: 'host',
      name: '雷神主机 (leishen · 主控)',
      short_label: '雷神主机',
      online: true,
      status: 'online',
      status_label: '在线',
      meta: '独立虚拟桌面 + Chrome',
      recommended: true,
      default_viewer_target: 'recovery',
    },
    {
      id: 'thinkbook',
      kind: 'host',
      name: 'ThinkBook (本机 DSH)',
      short_label: 'ThinkBook',
      online: true,
      status: 'online',
      status_label: '检测中',
      meta: 'DSH :8791 · 本机 Chrome',
      recommended: false,
      default_viewer_target: 'bot:thinkbook:display0',
    },
  ],
  phones: [
    {
      id: 'cloud:isolated',
      kind: 'phone',
      group: 'cloud',
      group_label: '云手机 (Redroid 13)',
      name: '专属隔离云手机 (Redroid 13 · 自动分配机型)',
      short_label: '专属云手机',
      online: true,
      status: 'ready',
      status_label: '按需创建',
      meta: '独立指纹 + 同号同代理 · 固化后自动冷备 0 内存',
      recommended: true,
      viewer_target: '',
    },
    {
      id: 'cloud:minimal',
      kind: 'phone',
      group: 'cloud',
      group_label: '云手机 (Redroid 13)',
      name: '极简恢复手机 (Redroid :15556)',
      short_label: '极简手机 :15556',
      online: true,
      status: 'standby',
      status_label: '按需拉起',
      meta: '共享快速槽 · 适合临时登录与验证固化',
      recommended: false,
      viewer_target: 'emulator',
    },
  ],
  updated_at: 0,
  _isFallback: true,
};

let _SHARED_TARGETS_CACHE = null;
let _SHARED_TARGETS_TS = 0;
let _SHARED_TARGETS_PROMISE = null;
const TARGETS_CACHE_TTL_MS = 12000;

export async function fetchSealTargets(force = false) {
  const now = Date.now();
  if (!force && _SHARED_TARGETS_CACHE && (now - _SHARED_TARGETS_TS) < TARGETS_CACHE_TTL_MS) {
    return _SHARED_TARGETS_CACHE;
  }
  if (!force && _SHARED_TARGETS_PROMISE) {
    return _SHARED_TARGETS_PROMISE;
  }
  const url = force ? '/api/seal-targets?force=1' : '/api/seal-targets';
  _SHARED_TARGETS_PROMISE = apiFetch(url, { timeoutMs: 15000 })
    .then((res) => {
      const hosts = Array.isArray(res?.hosts) && res.hosts.length > 0 ? res.hosts : DEFAULT_FALLBACK_TARGETS.hosts;
      const phones = Array.isArray(res?.phones) && res.phones.length > 0 ? res.phones : DEFAULT_FALLBACK_TARGETS.phones;
      const normalized = {
        hosts,
        phones,
        updated_at: res?.updated_at || Math.floor(Date.now() / 1000),
        _isFallback: false,
      };
      _SHARED_TARGETS_CACHE = normalized;
      _SHARED_TARGETS_TS = Date.now();
      return normalized;
    })
    .catch((err) => {
      if (_SHARED_TARGETS_CACHE) return _SHARED_TARGETS_CACHE;
      throw err;
    })
    .finally(() => {
      _SHARED_TARGETS_PROMISE = null;
    });
  return _SHARED_TARGETS_PROMISE;
}

export function useSealTargets({ autoLoad = true } = {}) {
  const [targets, setTargets] = useState(_SHARED_TARGETS_CACHE || DEFAULT_FALLBACK_TARGETS);
  const [loading, setLoading] = useState(false);

  const refresh = useCallback(async (force = false) => {
    setLoading(true);
    try {
      const data = await fetchSealTargets(force);
      setTargets(data);
      return data;
    } catch {
      return null;
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (!autoLoad) return;
    refresh(false);
  }, [autoLoad, refresh]);

  return { targets, loading, refresh };
}

export function DualSealBadges({ seals = {}, compact = false, hostFallbackSealed = false, hostFallbackLabel = '雷神主机' }) {
  const hostsMap = seals?.hosts && typeof seals.hosts === 'object' ? seals.hosts : {};
  const phonesMap = seals?.phones && typeof seals.phones === 'object' ? seals.phones : {};
  const hostEntries = Object.entries(hostsMap).filter(([, v]) => v && String(v.status || '').startsWith('sealed'));
  const phoneEntries = Object.entries(phonesMap).filter(([, v]) => v && String(v.status || '').startsWith('sealed'));
  const padCls = compact ? 'px-1.5 py-0.5 text-[10px]' : 'px-2 py-0.5 text-[11px]';

  return (
    <div className="flex flex-wrap items-center gap-1.5">
      {hostEntries.length > 0 ? (
        hostEntries.map(([hid, meta]) => (
          <span
            key={`h:${hid}`}
            className={`inline-flex items-center gap-1 rounded-md border border-emerald-500/40 bg-emerald-500/15 font-medium text-emerald-200 ${padCls}`}
            title={`已固化到主机 ${meta.host_label || hid}${meta.proxy_port ? ` · 代理 :${meta.proxy_port}` : ''}`}
          >
            <Monitor className="h-3 w-3 shrink-0" />
            <span>{meta.host_label || hid} · 已固化</span>
          </span>
        ))
      ) : hostFallbackSealed ? (
        <span className={`inline-flex items-center gap-1 rounded-md border border-emerald-500/40 bg-emerald-500/15 font-medium text-emerald-200 ${padCls}`}>
          <Monitor className="h-3 w-3 shrink-0" />
          <span>{hostFallbackLabel} · 已固化</span>
        </span>
      ) : (
        <span className={`inline-flex items-center gap-1 rounded-md border border-slate-700/80 bg-slate-900/80 text-slate-400 ${padCls}`}>
          <Monitor className="h-3 w-3 shrink-0 opacity-70" />
          <span>主机 · 未固化</span>
        </span>
      )}

      {phoneEntries.length > 0 ? (
        phoneEntries.map(([pid, meta]) => {
          const isCold = meta.status === 'sealed_cold';
          const isPhysical = meta.group === 'physical' || String(pid).startsWith('physical');
          const lbl = meta.phone_label || pid;
          const isGms = meta.gms_bound === true || meta.seal_tier === 'gms_system';
          const isPromptReady = Boolean(meta.can_receive_google_prompt);
          const isBrowserOnly = meta.seal_tier === 'browser_only' && meta.gms_bound === false;
          const modelTag = meta.device_model ? ` ${meta.device_model}` : '';
          const portTag = meta.adb_port ? `:${meta.adb_port}` : '';
          const badgeTone = (isGms && isPromptReady)
            ? 'border-cyan-500/45 bg-cyan-500/15 text-cyan-200'
            : isGms
              ? 'border-amber-500/45 bg-amber-500/15 text-amber-200'
              : 'border-slate-600/70 bg-slate-800/70 text-slate-200';
          const suffix = isGms
            ? (isPromptReady
              ? (isCold ? 'GMS已写入(冷备)' : 'GMS已写入')
              : (isCold ? 'GMS已写入·待补锁屏/Gmail(冷备)' : 'GMS已写入·待补锁屏/Gmail'))
            : isBrowserOnly
              ? (isCold ? '仅浏览器态(冷备)' : '仅浏览器态')
              : (isCold ? '已固化(冷备)' : '已固化');
          return (
            <span
              key={`p:${pid}`}
              className={`inline-flex items-center gap-1 rounded-md border font-medium ${badgeTone} ${padCls}`}
              title={`已固化到${isPhysical ? '个人真机' : '云手机'} ${lbl}${modelTag}${portTag} (${suffix})${meta.slot_id ? ` · 槽位 ${meta.slot_id}` : ''}${meta.proxy_port ? ` · 代理 :${meta.proxy_port}` : ''}`}
            >
              <Smartphone className="h-3 w-3 shrink-0" />
              <span>{lbl}{modelTag}{portTag} · {suffix}</span>
            </span>
          );
        })
      ) : (
        <span className={`inline-flex items-center gap-1 rounded-md border border-slate-700/80 bg-slate-900/80 text-slate-400 ${padCls}`}>
          <Smartphone className="h-3 w-3 shrink-0 opacity-70" />
          <span>手机 · 未固化</span>
        </span>
      )}
    </div>
  );
}

export default function SealTargetButtons({
  seals = {},
  proxyPort = 0,
  busyKind = '',
  size = 'sm',
  hostLabel = '固化到主机',
  phoneLabel = '固化到手机',
  targets: targetsProp = null,
  onSelectHost,
  onSelectPhone,
  onRefreshTargets,
  className = '',
}) {
  const [openKind, setOpenKind] = useState(''); // '' | 'host' | 'phone'
  const [popPos, setPopPos] = useState({ top: 0, left: 0 });
  const [localTargets, setLocalTargets] = useState(targetsProp || _SHARED_TARGETS_CACHE || DEFAULT_FALLBACK_TARGETS);
  const [loadingList, setLoadingList] = useState(false);
  const [loadErr, setLoadErr] = useState('');
  const hostBtnRef = useRef(null);
  const phoneBtnRef = useRef(null);
  const popRef = useRef(null);

  const effectiveTargets = (targetsProp && !targetsProp._isFallback && (targetsProp.hosts?.length || targetsProp.phones?.length))
    ? targetsProp
    : (localTargets && (localTargets.hosts?.length || localTargets.phones?.length) ? localTargets : DEFAULT_FALLBACK_TARGETS);

  const hostsMap = seals?.hosts && typeof seals.hosts === 'object' ? seals.hosts : {};
  const phonesMap = seals?.phones && typeof seals.phones === 'object' ? seals.phones : {};

  const computePos = useCallback((el) => {
    if (!el) return { top: 80, left: 24 };
    const rect = el.getBoundingClientRect();
    const menuW = 336;
    const menuH = 360;
    let left = rect.right - menuW;
    if (left < 12) left = 12;
    if (left + menuW > window.innerWidth - 12) left = Math.max(12, window.innerWidth - menuW - 12);
    let top = rect.bottom + 6;
    if (top + menuH > window.innerHeight - 12 && rect.top > menuH) {
      top = Math.max(12, rect.top - menuH - 6);
    }
    return { top, left };
  }, []);

  const toggleMenu = async (kind, e) => {
    e?.stopPropagation?.();
    if (openKind === kind) {
      setOpenKind('');
      return;
    }
    const anchor = kind === 'host' ? hostBtnRef.current : phoneBtnRef.current;
    setPopPos(computePos(anchor));
    setOpenKind(kind);
    setLoadErr('');
    if (!targetsProp || targetsProp._isFallback || localTargets._isFallback) {
      setLoadingList(true);
      try {
        const fresh = onRefreshTargets ? await onRefreshTargets(false) : await fetchSealTargets(false);
        if (fresh) setLocalTargets(fresh);
      } catch (err) {
        setLoadErr(`实时刷新设备失败（已显示内置选项）：${err?.message || '超时'}`);
      } finally {
        setLoadingList(false);
      }
    }
  };

  useEffect(() => {
    if (!openKind) return undefined;
    const onDocClick = (e) => {
      if (popRef.current?.contains(e.target)) return;
      if (hostBtnRef.current?.contains(e.target)) return;
      if (phoneBtnRef.current?.contains(e.target)) return;
      setOpenKind('');
    };
    const onKey = (e) => {
      if (e.key === 'Escape') setOpenKind('');
    };
    const onScrollOrResize = (e) => {
      if (e?.target && popRef.current?.contains(e.target)) return;
      setOpenKind('');
    };
    document.addEventListener('mousedown', onDocClick);
    document.addEventListener('keydown', onKey);
    window.addEventListener('resize', onScrollOrResize);
    window.addEventListener('scroll', onScrollOrResize, true);
    return () => {
      document.removeEventListener('mousedown', onDocClick);
      document.removeEventListener('keydown', onKey);
      window.removeEventListener('resize', onScrollOrResize);
      window.removeEventListener('scroll', onScrollOrResize, true);
    };
  }, [openKind]);

  const handleManualRefresh = async (e) => {
    e.stopPropagation();
    setLoadingList(true);
    setLoadErr('');
    try {
      const fresh = onRefreshTargets ? await onRefreshTargets(true) : await fetchSealTargets(true);
      if (fresh) setLocalTargets(fresh);
    } catch (err) {
      setLoadErr(`刷新失败：${err?.message || '超时'}`);
    } finally {
      setLoadingList(false);
    }
  };

  const btnSizeCls = size === 'xs'
    ? 'px-2 py-1 text-[11px] rounded-md gap-1'
    : 'px-2.5 py-1.5 text-xs rounded-lg gap-1.5';

  const hosts = Array.isArray(effectiveTargets?.hosts) && effectiveTargets.hosts.length > 0
    ? effectiveTargets.hosts
    : DEFAULT_FALLBACK_TARGETS.hosts;
  const phones = Array.isArray(effectiveTargets?.phones) && effectiveTargets.phones.length > 0
    ? effectiveTargets.phones
    : DEFAULT_FALLBACK_TARGETS.phones;
  const cloudPhones = phones.filter((p) => p.group === 'cloud');
  const physicalPhones = phones.filter((p) => p.group === 'physical');

  const popoverNode = openKind ? createPortal(
    <div
      ref={popRef}
      onClick={(e) => e.stopPropagation()}
      style={{ position: 'fixed', top: `${popPos.top}px`, left: `${popPos.left}px`, width: '336px', maxWidth: 'calc(100vw - 24px)', zIndex: 9999 }}
      className="overflow-hidden rounded-xl border border-slate-700/90 bg-[#0d1424] text-slate-100 shadow-2xl shadow-black/70"
    >
      <div className="flex items-center justify-between gap-2 border-b border-slate-800 bg-[#090f1b] px-3 py-2">
        <div className="min-w-0">
          <div className="text-xs font-semibold text-slate-100">
            {openKind === 'host' ? '选择目标主机' : '选择目标手机'}
          </div>
          <div className="text-[10.5px] text-slate-400 truncate">
            {openKind === 'host'
              ? `桌面浏览器固化${proxyPort > 0 ? ` · 复用代理 :${proxyPort}` : ''}`
              : `云手机与个人真机统一选择${proxyPort > 0 ? ` · 复用代理 :${proxyPort}` : ''}`}
          </div>
        </div>
        <button
          type="button"
          onClick={handleManualRefresh}
          className="rounded-md border border-slate-700/80 bg-slate-900 p-1 text-slate-400 transition hover:border-cyan-500/50 hover:text-cyan-200"
          title="刷新设备在线状态"
        >
          <RefreshCw className={`h-3 w-3 ${loadingList ? 'animate-spin' : ''}`} />
        </button>
      </div>

      {loadErr && (
        <div className="border-b border-amber-500/30 bg-amber-500/10 px-3 py-1.5 text-[10.5px] text-amber-200">
          {loadErr}
        </div>
      )}

      <div className="max-h-72 overflow-y-auto p-2 space-y-1.5">
        {openKind === 'host' && hosts.map((h) => {
          const sealed = Boolean(hostsMap[h.id] && String(hostsMap[h.id].status || '').startsWith('sealed'));
          const dotCls = h.online ? 'bg-emerald-400' : 'bg-slate-500';
          return (
            <button
              key={h.id}
              type="button"
              onClick={() => { setOpenKind(''); onSelectHost?.(h); }}
              className="w-full cursor-pointer rounded-lg border border-transparent px-2.5 py-2 text-left transition hover:border-cyan-500/50 hover:bg-slate-800/80"
            >
              <div className="flex items-center justify-between gap-2">
                <span className="flex min-w-0 items-center gap-1.5 text-xs font-medium text-slate-100">
                  <span className={`h-2 w-2 shrink-0 rounded-full ${dotCls}`} />
                  <span className="truncate">{h.name}</span>
                </span>
                {sealed ? (
                  <span className="shrink-0 rounded border border-emerald-500/40 bg-emerald-500/15 px-1.5 py-0.5 text-[10px] font-medium text-emerald-200">
                    <Check className="mr-0.5 inline h-2.5 w-2.5" />已固化
                  </span>
                ) : h.recommended ? (
                  <span className="shrink-0 rounded border border-cyan-500/40 bg-cyan-500/15 px-1.5 py-0.5 text-[10px] font-medium text-cyan-200">
                    推荐默认
                  </span>
                ) : (
                  <span className="shrink-0 rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 text-[10px] text-slate-400">
                    {h.status_label}
                  </span>
                )}
              </div>
              <div className="mt-0.5 pl-3.5 text-[10.5px] text-slate-400">
                {h.status_label} · {h.meta}
              </div>
            </button>
          );
        })}

        {openKind === 'phone' && (
          <>
            <div className="px-2 pt-0.5 text-[10.5px] font-medium text-slate-400">云手机 (Redroid 13)</div>
            {cloudPhones.map((p) => {
              const sealed = Boolean(phonesMap[p.id] && String(phonesMap[p.id].status || '').startsWith('sealed'));
              const isCold = phonesMap[p.id]?.status === 'sealed_cold';
              return (
                <button
                  key={p.id}
                  type="button"
                  onClick={() => { setOpenKind(''); onSelectPhone?.(p); }}
                  className="w-full cursor-pointer rounded-lg border border-transparent px-2.5 py-2 text-left transition hover:border-amber-500/50 hover:bg-slate-800/80"
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="flex min-w-0 items-center gap-1.5 text-xs font-medium text-slate-100">
                      <span className="h-2 w-2 shrink-0 rounded-full bg-emerald-400" />
                      <span className="truncate">{p.name}</span>
                    </span>
                    {sealed ? (
                      <span className="shrink-0 rounded border border-emerald-500/40 bg-emerald-500/15 px-1.5 py-0.5 text-[10px] font-medium text-emerald-200">
                        {isCold ? '冷备/重固化' : '已固化'}
                      </span>
                    ) : p.recommended ? (
                      <span className="shrink-0 rounded border border-amber-500/40 bg-amber-500/15 px-1.5 py-0.5 text-[10px] font-medium text-amber-200">
                        推荐
                      </span>
                    ) : null}
                  </div>
                  <div className="mt-0.5 pl-3.5 text-[10.5px] text-slate-400">
                    {p.status_label} · {p.meta}
                  </div>
                </button>
              );
            })}

            <div className="mt-1 border-t border-slate-800 pt-2 px-2 text-[10.5px] font-medium text-slate-400">
              个人真机 (LAN / Tailscale ADB)
            </div>
            {physicalPhones.length > 0 ? physicalPhones.map((p) => {
              const offline = !p.online;
              const sealed = Boolean(phonesMap[p.id] && String(phonesMap[p.id].status || '').startsWith('sealed'));
              return (
                <button
                  key={p.id}
                  type="button"
                  disabled={offline}
                  onClick={() => { setOpenKind(''); onSelectPhone?.(p); }}
                  className={`w-full rounded-lg border border-transparent px-2.5 py-2 text-left transition ${
                    offline ? 'cursor-not-allowed opacity-45' : 'cursor-pointer hover:border-amber-500/50 hover:bg-slate-800/80'
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="flex min-w-0 items-center gap-1.5 text-xs font-medium text-slate-100">
                      <span className={`h-2 w-2 shrink-0 rounded-full ${offline ? 'bg-slate-500' : 'bg-emerald-400'}`} />
                      <span className="truncate">{p.name}</span>
                    </span>
                    {offline ? (
                      <span className="shrink-0 rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 text-[10px] text-slate-400">离线</span>
                    ) : sealed ? (
                      <span className="shrink-0 rounded border border-emerald-500/40 bg-emerald-500/15 px-1.5 py-0.5 text-[10px] text-emerald-200">已固化</span>
                    ) : p.needs_connect ? (
                      <span className="shrink-0 rounded border border-cyan-500/40 bg-cyan-500/15 px-1.5 py-0.5 text-[10px] text-cyan-200">自动连接</span>
                    ) : null}
                  </div>
                  <div className="mt-0.5 pl-3.5 text-[10.5px] text-slate-400">
                    {p.status_label} · {p.meta}
                  </div>
                </button>
              );
            }) : (
              <div className="px-2 py-2.5 text-[11px] text-slate-500">
                暂未发现已配对或在线的个人真机（可在「远程桌面 → 个人真机」配对后自动出现）
              </div>
            )}
          </>
        )}
      </div>
    </div>,
    document.body,
  ) : null;

  return (
    <div className={`inline-flex flex-wrap items-center gap-1.5 ${className}`}>
      <button
        ref={hostBtnRef}
        type="button"
        disabled={Boolean(busyKind)}
        onClick={(e) => toggleMenu('host', e)}
        className={`inline-flex cursor-pointer items-center whitespace-nowrap border border-cyan-500/45 bg-cyan-500/15 font-medium text-cyan-100 transition hover:bg-cyan-500/25 disabled:opacity-50 ${btnSizeCls}`}
        title="选择要固化的目标主机（自动沿用同号同代理）"
      >
        <Monitor className="h-3 w-3 shrink-0" />
        <span>{busyKind === 'host' ? '启动主机中…' : hostLabel}</span>
        <ChevronDown className="h-3 w-3 shrink-0 opacity-80" />
      </button>

      <button
        ref={phoneBtnRef}
        type="button"
        disabled={Boolean(busyKind)}
        onClick={(e) => toggleMenu('phone', e)}
        className={`inline-flex cursor-pointer items-center whitespace-nowrap border border-amber-500/45 bg-amber-500/15 font-medium text-amber-100 transition hover:bg-amber-500/25 disabled:opacity-50 ${btnSizeCls}`}
        title="选择要固化的目标手机（云手机 Redroid 与个人真机统一选择）"
      >
        <Smartphone className="h-3 w-3 shrink-0" />
        <span>{busyKind === 'phone' ? '启动手机中…' : phoneLabel}</span>
        <ChevronDown className="h-3 w-3 shrink-0 opacity-80" />
      </button>

      {popoverNode}
    </div>
  );
}
