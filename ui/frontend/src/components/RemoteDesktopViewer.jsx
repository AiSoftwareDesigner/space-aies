import React, { useEffect, useRef, useState } from 'react';
import {
  ChevronDown, Eye, EyeOff, Globe, Keyboard, Laptop, Layers, Maximize2, Minimize2,
  Monitor, Pause, Play, RefreshCw, Search, Send, Server, Smartphone, Sparkles, Terminal, X, Zap,
} from 'lucide-react';
import { apiFetch } from '../api';
import BotAvatar from './BotAvatar';
import { ActionBtn } from './UiPrimitives';

const TARGET_OPTIONS = [
  { id: 'recovery', label: '恢复桌面 (:98 · Chromium+Automa)', icon: Monitor },
  { id: 'display0', label: '物理桌面 (:0)', icon: Monitor },
  { id: 'emulator', label: '极简手机 (:15556 · Chrome)', icon: Smartphone },
];

const isEmulatorTarget = (t) => t === 'emulator' || String(t || '').startsWith('emulator:');
const isPhoneTarget = (t) => String(t || '').startsWith('phone:');
const isBotTarget = (t) => String(t || '').startsWith('bot:');
const isVdeskTarget = (t) => String(t || '').startsWith('vdesk:');

const QUALITY_PRESETS = {
  fast: { label: '极速流畅', scale: 0.75, quality: 55 },
  balanced: { label: '均衡', scale: 0.9, quality: 68 },
  hd: { label: '原画', scale: 1.0, quality: 82 },
};

export default function RemoteDesktopViewer({
  target = 'recovery',
  active = true,
  defaultPreset = 'fast',
  tall = false,
  hideTargetBar = false,
  lockedTarget = false,
  fillHeight = false,
  embedMode = 'default',
  onApiReady = null,
  onStatusChange = null,
  onTargetChange,
  onClose,
}) {
  const isPhoneEmbed = embedMode === 'phone';
  const [curTarget, setCurTarget] = useState(target);
  const [presetKey, setPresetKey] = useState(QUALITY_PRESETS[defaultPreset] ? defaultPreset : 'fast');
  const [connState, setConnState] = useState('connecting');
  const [paused, setPaused] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const [meta, setMeta] = useState({ width: 1440, height: 900, device_width: 1440, device_height: 900 });
  const [fps, setFps] = useState(0);
  const [hasFrame, setHasFrame] = useState(false);
  const [errorMsg, setErrorMsg] = useState('');
  const [textInput, setTextInput] = useState('');
  const [maskInput, setMaskInput] = useState(false);
  const [enterAfterSend, setEnterAfterSend] = useState(false);
  const [focused, setFocused] = useState(false);
  const [composingText, setComposingText] = useState('');
  const [imePos, setImePos] = useState({ left: 24, top: 24 });
  const [windowsList, setWindowsList] = useState([]);
  const [activeWin, setActiveWin] = useState({ id: '', title: '' });
  const [imeEngine, setImeEngine] = useState('');
  const [inputFeedback, setInputFeedback] = useState('');
  const [ffPrompt, setFfPrompt] = useState('');
  const [ffBusy, setFfBusy] = useState(false);
  const [ffResult, setFfResult] = useState(null);

  const [snapshotMode, setSnapshotMode] = useState(false);
  const [emulatorTargets, setEmulatorTargets] = useState([]);
  const [phoneTargets, setPhoneTargets] = useState([]);
  const [virtualDesktops, setVirtualDesktops] = useState([]);
  const [vdeskTargets, setVdeskTargets] = useState([]);
  const [vdeskOwner, setVdeskOwner] = useState(null);
  const [botDesktopMeta, setBotDesktopMeta] = useState(null);
  const effectiveHideTargetBar = Boolean(hideTargetBar || lockedTarget);
  const curIsVdesk = isVdeskTarget(curTarget);
  const [deskPickerOpen, setDeskPickerOpen] = useState(false);
  const [deskSearch, setDeskSearch] = useState('');
  const [deskHostFilter, setDeskHostFilter] = useState('all');
  const deskPickerRef = useRef(null);
  const [streamBackend, setStreamBackend] = useState('');
  const curIsEmulator = isEmulatorTarget(curTarget);
  const curIsPhone = isPhoneTarget(curTarget);
  const curIsBot = isBotTarget(curTarget);
  const curIsMobile = curIsEmulator || curIsPhone;
  const [localTbFastLane, setLocalTbFastLane] = useState(false);
  const localTbFastLaneRef = useRef(false);
  const wsModeRef = useRef('gateway');

  const wsRef = useRef(null);
  const canvasRef = useRef(null);
  const viewportRef = useRef(null);
  const imeRef = useRef(null);
  const dragRef = useRef(null);
  const metaRef = useRef(meta);
  const curTargetRef = useRef(curTarget);
  const presetKeyRef = useRef(presetKey);
  const pausedRef = useRef(paused);
  const hasFrameRef = useRef(hasFrame);
  const connStateRef = useRef(connState);
  const lastFrameTsRef = useRef(0);
  const lastWsAliveTsRef = useRef(0);
  const snapshotBusyRef = useRef(false);
  const refreshWindowsBusyRef = useRef(false);
  const forceReconnectRef = useRef(null);
  const isComposingRef = useRef(false);
  const ignoreNextInputRef = useRef(false);
  const ignoreInputTimerRef = useRef(null);
  const feedbackTimerRef = useRef(null);
  const lastMoveSentRef = useRef(0);
  const frameTimesRef = useRef([]);
  const lastFpsUiTsRef = useRef(0);
  const lastRenderedPerfTsRef = useRef(0);
  const wsFrameSeqRef = useRef(0);
  const activeRef = useRef(active);
  const drawingRef = useRef(false);
  const pendingBlobRef = useRef(null);

  const isLocalTbTarget = (tgt) => localTbFastLaneRef.current && String(tgt || '').startsWith('bot:thinkbook:');
  const isWsHealthy = () => {
    const ws = wsRef.current;
    if (!ws || ws.readyState !== WebSocket.OPEN) return false;
    const aliveTs = lastWsAliveTsRef.current || 0;
    return aliveTs > 0 && (Date.now() - aliveTs) <= 4800;
  };

  useEffect(() => {
    activeRef.current = active;
  }, [active]);

  useEffect(() => {
    if (typeof window === 'undefined' || window.location.protocol === 'https:') return undefined;
    let cancelled = false;
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), 700);
    fetch('http://127.0.0.1:8049/health', { signal: ctrl.signal, cache: 'no-store' })
      .then((r) => (r.ok ? r.json() : null))
      .then((d) => {
        if (!cancelled && d && d.ok && d.host_id === 'thinkbook') {
          localTbFastLaneRef.current = true;
          setLocalTbFastLane(true);
          if (String(curTargetRef.current || '').startsWith('bot:thinkbook:') && wsModeRef.current !== 'local_tb' && forceReconnectRef.current) {
            forceReconnectRef.current();
          }
        }
      })
      .catch(() => {})
      .finally(() => clearTimeout(timer));
    return () => {
      cancelled = true;
      clearTimeout(timer);
      ctrl.abort();
    };
  }, []);

  useEffect(() => {
    metaRef.current = meta;
  }, [meta]);

  useEffect(() => {
    curTargetRef.current = curTarget;
  }, [curTarget]);

  useEffect(() => {
    presetKeyRef.current = presetKey;
  }, [presetKey]);

  useEffect(() => {
    pausedRef.current = paused;
  }, [paused]);

  useEffect(() => {
    hasFrameRef.current = hasFrame;
  }, [hasFrame]);

  useEffect(() => {
    connStateRef.current = connState;
  }, [connState]);

  async function fetchSnapshotFrame(tgt = curTargetRef.current) {
    if (snapshotBusyRef.current || pausedRef.current) return false;
    snapshotBusyRef.current = true;
    try {
      const p = QUALITY_PRESETS[presetKeyRef.current] || QUALITY_PRESETS.balanced;
      const useDirectTb = isLocalTbTarget(tgt);
      const url = useDirectTb
        ? `http://127.0.0.1:8049/local/bot-desktop/snapshot?target=${encodeURIComponent(tgt)}&quality=${p.quality}&scale=${p.scale}&_t=${Date.now()}`
        : `/api/pools/remote-desktop/snapshot?target=${encodeURIComponent(tgt)}&quality=${p.quality}&scale=${p.scale}&_t=${Date.now()}`;
      const resp = await fetch(url, { credentials: useDirectTb ? 'omit' : 'include', cache: 'no-store' });
      if (resp.status === 409 && tgt === curTargetRef.current) {
        let errTxt = '虚拟桌面会话已结束或令牌不匹配，已拦截跨任务串台';
        try {
          const j = await resp.json();
          if (j?.error) errTxt = String(j.error);
        } catch {}
        setErrorMsg(errTxt);
        setHasFrame(false);
        hasFrameRef.current = false;
        return false;
      }
      if (!resp.ok) return false;
      const respTgt = resp.headers.get('X-Desktop-Target') || '';
      if (respTgt && respTgt !== curTargetRef.current) {
        return false;
      }
      const respDisp = resp.headers.get('X-Desktop-Display') || '';
      const w = Number(resp.headers.get('X-Desktop-Width') || 0);
      const h = Number(resp.headers.get('X-Desktop-Height') || 0);
      const dw = Number(resp.headers.get('X-Device-Width') || w || 0);
      const dh = Number(resp.headers.get('X-Device-Height') || h || 0);
      const sb = resp.headers.get('X-Stream-Backend') || '';
      if (sb && tgt === curTargetRef.current) setStreamBackend(sb);
      if (w > 0 && h > 0 && tgt === curTargetRef.current) {
        const nextMeta = { width: w, height: h, device_width: dw || w, device_height: dh || h, display: respDisp || '' };
        metaRef.current = nextMeta;
        setMeta(nextMeta);
      }
      const blob = await resp.blob();
      if (blob && blob.size > 0 && tgt === curTargetRef.current && (!respTgt || respTgt === curTargetRef.current)) {
        lastFrameTsRef.current = Date.now();
        await renderBlobToCanvas(blob);
        if (connStateRef.current !== 'connected') {
          setSnapshotMode(true);
        }
        setErrorMsg('');
        return true;
      }
    } catch {
      // ignore transient snapshot poll error
    } finally {
      snapshotBusyRef.current = false;
    }
    return false;
  }

  useEffect(() => {
    if (target && target !== curTarget) {
      setCurTarget(target);
      setVdeskOwner(null);
      setHasFrame(false);
      hasFrameRef.current = false;
      pendingBlobRef.current = null;
      const c = canvasRef.current;
      if (c) {
        try {
          const ctx = c.getContext('2d');
          if (ctx) ctx.clearRect(0, 0, c.width, c.height);
        } catch {}
      }
    }
  }, [target]);

  function flashFeedback(msg) {
    setInputFeedback(msg);
    if (feedbackTimerRef.current) clearTimeout(feedbackTimerRef.current);
    feedbackTimerRef.current = setTimeout(() => setInputFeedback(''), 3200);
  }

  function selectTarget(nextTarget) {
    if (lockedTarget && nextTarget !== curTargetRef.current) {
      return;
    }
    dragRef.current = null;
    pendingBlobRef.current = null;
    const prevTarget = curTargetRef.current;
    curTargetRef.current = nextTarget;
    setCurTarget(nextTarget);
    setVdeskOwner(null);
    setErrorMsg('');
    setHasFrame(false);
    hasFrameRef.current = false;
    setFps(0);
    frameTimesRef.current = [];
    setSnapshotMode(false);
    setStreamBackend('');
    setInputFeedback('');
    setFfResult(null);
    const c = canvasRef.current;
    if (c) {
      try {
        const ctx = c.getContext('2d');
        if (ctx) ctx.clearRect(0, 0, c.width, c.height);
      } catch {}
    }
    if (onTargetChange) onTargetChange(nextTarget);
    const wantMode = isLocalTbTarget(nextTarget) ? 'local_tb' : 'gateway';
    const crossVdesk = isVdeskTarget(prevTarget) || isVdeskTarget(nextTarget);
    const ws = wsRef.current;
    if ((crossVdesk || wantMode !== wsModeRef.current) && forceReconnectRef.current) {
      forceReconnectRef.current();
    } else if (ws && ws.readyState === WebSocket.OPEN) {
      try {
        ws.send(JSON.stringify({ type: 'switch_target', target: nextTarget }));
      } catch {}
    }
    fetchSnapshotFrame(nextTarget);
  }

  async function runFreefallTask(customPrompt = '') {
    if (ffBusy) return;
    const tgt = curTargetRef.current;
    const promptText = String(customPrompt || '').trim();
    setFfBusy(true);
    setFfResult({
      status: 'running',
      summary: promptText ? `Freefall 正在执行：${promptText}` : 'Freefall v0.5 正在观察画面并自动点击待处理弹窗/授权...',
    });
    try {
      let res = null;
      if (isLocalTbTarget(tgt)) {
        try {
          const r = await fetch('http://127.0.0.1:8049/local/bot-desktop/freefall', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ target: tgt, prompt: promptText, timeout_sec: 48 }),
          });
          res = await r.json();
        } catch {
          res = null;
        }
      }
      if (!res) {
        res = await apiFetch('/api/pools/remote-desktop/freefall', {
          method: 'POST',
          timeoutMs: 65000,
          body: JSON.stringify({ target: tgt, prompt: promptText, timeout_sec: 48 }),
        });
      }
      setFfResult(res || { ok: false, status: 'error', error: 'Freefall 未返回结果' });
      if (res?.ok) {
        flashFeedback(`⚡ Freefall 已完成 (${res.mutating_count || 0} 步操作)`);
        if (promptText && promptText === ffPrompt.trim()) {
          setFfPrompt('');
        }
      } else if (res?.captcha_blocked) {
        flashFeedback('🛡️ 检测到人机验证，请人工完成该步');
      }
      await fetchSnapshotFrame(curTargetRef.current);
      refreshWindows(curTargetRef.current);
    } catch (err) {
      setFfResult({
        ok: false,
        status: 'error',
        error: err?.message || 'Freefall 调用失败',
      });
    } finally {
      setFfBusy(false);
    }
  }

  function applyPreset(nextKey) {
    presetKeyRef.current = nextKey;
    setPresetKey(nextKey);
    const p = QUALITY_PRESETS[nextKey] || QUALITY_PRESETS.balanced;
    const ws = wsRef.current;
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify({ type: 'set_options', quality: p.quality, scale: p.scale }));
    } else {
      fetchSnapshotFrame(curTargetRef.current);
    }
  }

  async function refreshWindows(tgt = curTargetRef.current) {
    if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return;
    if (refreshWindowsBusyRef.current) return;
    refreshWindowsBusyRef.current = true;
    try {
      if (isLocalTbTarget(tgt)) {
        const ctrl = new AbortController();
        const timer = setTimeout(() => ctrl.abort(), 3500);
        try {
          const r = await fetch(`http://127.0.0.1:8049/local/bot-desktop/info?target=${encodeURIComponent(tgt)}`, {
            signal: ctrl.signal,
            cache: 'no-store',
          });
          if (r.ok) {
            const d = await r.json();
            if (tgt === curTargetRef.current) {
              setBotDesktopMeta(d || null);
              setWindowsList(Array.isArray(d?.windows) ? d.windows : []);
              setActiveWin(d?.active_window && typeof d.active_window === 'object' ? d.active_window : { id: '', title: '' });
              setImeEngine('');
            }
            return;
          }
        } catch {
          // fall back to gateway info
        } finally {
          clearTimeout(timer);
        }
      }
      const res = await apiFetch(`/api/pools/remote-desktop/info?target=${encodeURIComponent(tgt)}`, { timeoutMs: 6000 });
      if (Array.isArray(res?.emulator_targets)) {
        setEmulatorTargets(res.emulator_targets);
      }
      if (Array.isArray(res?.phone_targets)) {
        setPhoneTargets(res.phone_targets);
      }
      if (Array.isArray(res?.vdesk_targets)) {
        setVdeskTargets(res.vdesk_targets);
      }
      if (res?.vdesk_owner && tgt === curTargetRef.current) {
        setVdeskOwner(res.vdesk_owner);
      } else if (res?.lease_expired && tgt === curTargetRef.current) {
        setErrorMsg(String(res.error || '虚拟桌面会话已结束或令牌不匹配'));
        setVdeskOwner(null);
      }
      if (res?.phone_stream_backend && tgt === curTargetRef.current) {
        setStreamBackend(String(res.phone_stream_backend));
      }
      if (tgt === curTargetRef.current) {
        setBotDesktopMeta(res?.bot_desktop || null);
      }
      if (isEmulatorTarget(tgt) || isPhoneTarget(tgt)) {
        setWindowsList([]);
        setActiveWin({ id: '', title: '' });
        setImeEngine('');
      } else {
        setWindowsList(Array.isArray(res?.windows) ? res.windows : []);
        setActiveWin(res?.active_window && typeof res.active_window === 'object' ? res.active_window : { id: '', title: '' });
        setImeEngine(String(res?.ime_engine || ''));
      }
    } catch {
      // preserve previous window list on transient jitter
    } finally {
      refreshWindowsBusyRef.current = false;
    }
  }

  const loadVirtualDesktopCatalog = async () => {
    try {
      const res = await apiFetch('/api/bot-desktops', { timeoutMs: 8000 });
      if (Array.isArray(res?.all_active_desktops)) {
        setVirtualDesktops(res.all_active_desktops);
      }
    } catch {
      // ignore transient poll jitter
    }
  };

  useEffect(() => {
    if (!active || effectiveHideTargetBar || isPhoneEmbed) return undefined;
    loadVirtualDesktopCatalog();
    const timer = setInterval(loadVirtualDesktopCatalog, 6000);
    return () => clearInterval(timer);
  }, [active, effectiveHideTargetBar, isPhoneEmbed]);

  useEffect(() => {
    if (!deskPickerOpen) return undefined;
    const onDocDown = (ev) => {
      if (deskPickerRef.current && !deskPickerRef.current.contains(ev.target)) {
        setDeskPickerOpen(false);
      }
    };
    document.addEventListener('mousedown', onDocDown);
    return () => document.removeEventListener('mousedown', onDocDown);
  }, [deskPickerOpen]);

  useEffect(() => {
    if (!active) return undefined;
    refreshWindows(curTarget);
    if (isEmulatorTarget(curTarget)) return undefined;
    const timer = setInterval(() => {
      refreshWindows(curTarget);
    }, isPhoneTarget(curTarget) ? 5000 : 2600);
    return () => clearInterval(timer);
  }, [curTarget, active]);

  async function renderBlobToCanvas(blob, ackOverWs = false) {
    const canvas = canvasRef.current;
    if (!canvas) return;
    if (drawingRef.current) {
      pendingBlobRef.current = { blob, ackOverWs };
      return;
    }
    drawingRef.current = true;
    try {
      let item = { blob, ackOverWs };
      while (item && item.blob) {
        pendingBlobRef.current = null;
        const current = item.blob;
        const shouldAck = item.ackOverWs;
        if (typeof window.createImageBitmap === 'function') {
          const bmp = await window.createImageBitmap(current);
          if (canvas.width !== bmp.width || canvas.height !== bmp.height) {
            canvas.width = bmp.width;
            canvas.height = bmp.height;
          }
          const ctx = canvas.getContext('2d', { alpha: false, desynchronized: true }) || canvas.getContext('2d');
          if (ctx) ctx.drawImage(bmp, 0, 0);
          if (typeof bmp.close === 'function') bmp.close();
        } else {
          const url = URL.createObjectURL(current);
          await new Promise((resolve) => {
            const img = new Image();
            img.onload = () => {
              if (canvas.width !== img.naturalWidth || canvas.height !== img.naturalHeight) {
                canvas.width = img.naturalWidth;
                canvas.height = img.naturalHeight;
              }
              const ctx = canvas.getContext('2d');
              if (ctx) ctx.drawImage(img, 0, 0);
              URL.revokeObjectURL(url);
              resolve();
            };
            img.onerror = () => {
              URL.revokeObjectURL(url);
              resolve();
            };
            img.src = url;
          });
        }
        if (!hasFrameRef.current) {
          hasFrameRef.current = true;
          setHasFrame(true);
        }
        const now = performance.now();
        lastRenderedPerfTsRef.current = now;
        const times = frameTimesRef.current;
        times.push(now);
        while (times.length > 0 && now - times[0] > 1000) times.shift();
        if (now - lastFpsUiTsRef.current >= 360) {
          lastFpsUiTsRef.current = now;
          setFps(times.length);
        }
        if (shouldAck) {
          const wsOpen = wsRef.current;
          if (wsOpen && wsOpen.readyState === WebSocket.OPEN) {
            try {
              wsOpen.send(JSON.stringify({ type: 'frame_ack', seq: wsFrameSeqRef.current }));
            } catch {}
          }
        }
        item = pendingBlobRef.current;
      }
    } finally {
      drawingRef.current = false;
    }
  }

  useEffect(() => {
    if (!active) {
      if (wsRef.current) {
        try {
          wsRef.current.onclose = null;
          wsRef.current.onerror = null;
          wsRef.current.close();
        } catch {}
        wsRef.current = null;
      }
      return undefined;
    }
    let closedByUser = false;
    let reconnectTimer = null;
    let handshakeTimer = null;

    function clearTimers() {
      if (reconnectTimer) {
        clearTimeout(reconnectTimer);
        reconnectTimer = null;
      }
      if (handshakeTimer) {
        clearTimeout(handshakeTimer);
        handshakeTimer = null;
      }
    }

    function connect() {
      if (closedByUser) return;
      clearTimers();
      if (wsRef.current && wsRef.current.readyState !== WebSocket.CLOSED) {
        try {
          wsRef.current.onclose = null;
          wsRef.current.onerror = null;
          wsRef.current.close();
        } catch {}
      }
      setConnState('connecting');
      wsFrameSeqRef.current = 0;
      const p = QUALITY_PRESETS[presetKeyRef.current] || QUALITY_PRESETS.balanced;
      const tgt = curTargetRef.current || 'recovery';
      const useDirectTb = isLocalTbTarget(tgt);
      wsModeRef.current = useDirectTb ? 'local_tb' : 'gateway';
      const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
      const wsUrl = useDirectTb
        ? `ws://127.0.0.1:8049/local/bot-desktop/ws?target=${encodeURIComponent(tgt)}&quality=${p.quality}&scale=${p.scale}`
        : `${proto}//${window.location.host}/api/pools/remote-desktop/ws?target=${encodeURIComponent(tgt)}&quality=${p.quality}&scale=${p.scale}`;
      const ws = new WebSocket(wsUrl);
      ws.binaryType = 'blob';
      wsRef.current = ws;

      handshakeTimer = setTimeout(() => {
        if (closedByUser || wsRef.current !== ws) return;
        if (ws.readyState === WebSocket.CONNECTING) {
          if (useDirectTb) {
            localTbFastLaneRef.current = false;
            setLocalTbFastLane(false);
          }
          try { ws.close(); } catch {}
        }
      }, 6500);

      ws.onopen = () => {
        if (closedByUser || wsRef.current !== ws) return;
        if (handshakeTimer) {
          clearTimeout(handshakeTimer);
          handshakeTimer = null;
        }
        lastWsAliveTsRef.current = Date.now();
        setConnState('connected');
        setSnapshotMode(false);
        setErrorMsg('');
      };

      ws.onmessage = (ev) => {
        if (wsRef.current !== ws) return;
        lastWsAliveTsRef.current = Date.now();
        if (typeof ev.data === 'string') {
          try {
            const msg = JSON.parse(ev.data);
            if (msg.type === 'keepalive') {
              if (typeof msg.seq === 'number') wsFrameSeqRef.current = msg.seq;
              return;
            } else if (msg.type === 'meta') {
              if (msg.target && msg.target !== curTargetRef.current) {
                return;
              }
              if (typeof msg.seq === 'number') wsFrameSeqRef.current = msg.seq;
              const nextMeta = {
                width: msg.width || 1440,
                height: msg.height || 900,
                device_width: msg.device_width || msg.width || 1440,
                device_height: msg.device_height || msg.height || 900,
                display: msg.display || '',
              };
              metaRef.current = nextMeta;
              setMeta(nextMeta);
              if (msg.vdesk_owner) setVdeskOwner(msg.vdesk_owner);
              if (msg.stream_backend) setStreamBackend(String(msg.stream_backend));
              setErrorMsg('');
            } else if (msg.type === 'input_ack') {
              if (msg.ime_engine) setImeEngine(msg.ime_engine);
              if (msg.active_window && msg.active_window.title) setActiveWin(msg.active_window);
              const via = msg.fast === 'clipboard' ? '剪贴板粘贴' : (msg.fast === 'xtest' ? '按键直输' : msg.action || '已发送');
              const detail = msg.chars > 0 ? `${via} ${msg.chars} 字符` : (msg.combo ? `${via} ${msg.combo}` : via);
              flashFeedback(`已送达 · ${detail}`);
            } else if (msg.type === 'error' || msg.type === 'input_error') {
              setErrorMsg(msg.error || '桌面画面读取失败');
            }
          } catch {
            // ignore malformed control frame
          }
          return;
        }
        wsFrameSeqRef.current += 1;
        lastFrameTsRef.current = Date.now();
        setSnapshotMode(false);
        renderBlobToCanvas(ev.data, true);
      };

      ws.onerror = () => {
        if (!closedByUser && wsRef.current === ws) {
          setConnState('reconnecting');
        }
      };

      ws.onclose = () => {
        if (handshakeTimer) {
          clearTimeout(handshakeTimer);
          handshakeTimer = null;
        }
        if (closedByUser || wsRef.current !== ws) return;
        setConnState('reconnecting');
        reconnectTimer = setTimeout(connect, 1200);
      };
    }

    forceReconnectRef.current = () => {
      if (!closedByUser) connect();
    };

    // Fast-start first frame over HTTP snapshot while WebSocket connects, plus zombie-WS watchdog & FPS decay
    fetchSnapshotFrame(curTargetRef.current);
    const fallbackTimer = setInterval(() => {
      if (closedByUser) return;
      if (lastRenderedPerfTsRef.current > 0 && (performance.now() - lastRenderedPerfTsRef.current) > 1250) {
        frameTimesRef.current = [];
        setFps((prev) => (prev !== 0 ? 0 : prev));
      }
      if (pausedRef.current) return;
      if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return;
      const ws = wsRef.current;
      const wsOpen = ws && ws.readyState === WebSocket.OPEN;
      const lastAlive = lastWsAliveTsRef.current || lastFrameTsRef.current || 0;
      const wsSilentMs = lastAlive > 0 ? (Date.now() - lastAlive) : 0;
      if (wsOpen && wsSilentMs > 5200) {
        // Half-open zombie WebSocket detected (backend sends keepalive every 2.0s): force clean reconnect
        setConnState('reconnecting');
        setSnapshotMode(true);
        fetchSnapshotFrame(curTargetRef.current);
        connect();
        return;
      }
      if (!wsOpen || !hasFrameRef.current) {
        fetchSnapshotFrame(curTargetRef.current);
      }
    }, 900);

    connect();
    return () => {
      closedByUser = true;
      forceReconnectRef.current = null;
      clearTimers();
      clearInterval(fallbackTimer);
      if (feedbackTimerRef.current) clearTimeout(feedbackTimerRef.current);
      if (ignoreInputTimerRef.current) clearTimeout(ignoreInputTimerRef.current);
      if (wsRef.current) {
        try {
          wsRef.current.onclose = null;
          wsRef.current.onerror = null;
          wsRef.current.close();
        } catch {}
        wsRef.current = null;
      }
    };
  }, [active]);

  useEffect(() => {
    if (!active) return;
    const wantMode = isLocalTbTarget(curTarget) ? 'local_tb' : 'gateway';
    const ws = wsRef.current;
    if ((isVdeskTarget(curTarget) || wantMode !== wsModeRef.current) && forceReconnectRef.current) {
      forceReconnectRef.current();
      return;
    }
    if (ws && ws.readyState === WebSocket.OPEN) {
      try {
        ws.send(JSON.stringify({ type: 'switch_target', target: curTarget }));
      } catch {}
    }
  }, [curTarget, active]);

  function sendEvent(payload) {
    const tgt = curTargetRef.current;
    const m = metaRef.current;
    const el = canvasRef.current;
    const streamW = Math.max(1, Number(el?.width) || Number(m.width) || 1440);
    const streamH = Math.max(1, Number(el?.height) || Number(m.height) || 900);
    const full = {
      ...payload,
      target: tgt,
      stream_width: streamW,
      stream_height: streamH,
      device_width: Math.max(1, Number(m.device_width) || streamW),
      device_height: Math.max(1, Number(m.device_height) || streamH),
    };
    const ws = wsRef.current;
    if (isWsHealthy() && ws && ws.bufferedAmount < 262144) {
      try {
        ws.send(JSON.stringify(full));
        return;
      } catch {
        // fall through to HTTP input fallback
      }
    }
    if (ws && ws.readyState === WebSocket.OPEN && (Date.now() - (lastWsAliveTsRef.current || 0)) > 4800) {
      if (forceReconnectRef.current) forceReconnectRef.current();
    }
    if (payload?.type === 'mousemove' || payload?.type === 'refresh') {
      return;
    }
    if (isLocalTbTarget(tgt)) {
      fetch('http://127.0.0.1:8049/local/bot-desktop/input', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ target: tgt, event: full }),
      })
        .then(() => { setTimeout(() => fetchSnapshotFrame(tgt), 90); })
        .catch(() => {});
      return;
    }
    apiFetch('/api/pools/remote-desktop/input', {
      method: 'POST',
      body: JSON.stringify({ target: tgt, event: full }),
    }).then((res) => {
      if (res?.ok && res?.ime_engine) setImeEngine(res.ime_engine);
      setTimeout(() => fetchSnapshotFrame(tgt), 110);
    }).catch(() => {});
  }

  function getRenderedCanvasMetrics() {
    const el = canvasRef.current;
    const m = metaRef.current;
    if (!el) return null;
    const rect = el.getBoundingClientRect();
    if (!rect.width || !rect.height) return null;
    const bmpW = Math.max(1, el.width || Number(m.width) || 1440);
    const bmpH = Math.max(1, el.height || Number(m.height) || 900);
    const scale = Math.min(rect.width / bmpW, rect.height / bmpH);
    const renderW = Math.max(1, bmpW * scale);
    const renderH = Math.max(1, bmpH * scale);
    const offsetX = (rect.width - renderW) / 2;
    const offsetY = (rect.height - renderH) / 2;
    return {
      left: rect.left + offsetX,
      top: rect.top + offsetY,
      width: renderW,
      height: renderH,
      targetW: bmpW,
      targetH: bmpH,
    };
  }

  function mapCoords(clientX, clientY) {
    const metrics = getRenderedCanvasMetrics();
    if (!metrics) return { x: 0, y: 0, inside: false };
    const relX = clientX - metrics.left;
    const relY = clientY - metrics.top;
    const inside = relX >= 0 && relX <= metrics.width && relY >= 0 && relY <= metrics.height;
    const x = Math.max(0, Math.min(Math.round((relX / metrics.width) * metrics.targetW), metrics.targetW - 1));
    const y = Math.max(0, Math.min(Math.round((relY / metrics.height) * metrics.targetH), metrics.targetH - 1));
    return { x, y, inside };
  }

  function focusImeSink() {
    const el = imeRef.current;
    if (el && document.activeElement !== el) {
      try {
        el.focus({ preventScroll: true });
      } catch {
        el.focus();
      }
    }
    setFocused(true);
  }

  function updateImeSpot(clientX, clientY) {
    const vp = viewportRef.current?.getBoundingClientRect();
    if (vp) {
      setImePos({
        left: Math.max(8, Math.min(Math.round(clientX - vp.left), Math.max(8, vp.width - 60))),
        top: Math.max(8, Math.min(Math.round(clientY - vp.top), Math.max(8, vp.height - 32))),
      });
    }
  }

  function handleMouseDown(e) {
    if (e.button !== 0 && e.button !== 1 && e.button !== 2) return;
    e.preventDefault();
    const pt = mapCoords(e.clientX, e.clientY);
    updateImeSpot(e.clientX, e.clientY);
    focusImeSink();
    if (!pt.inside) {
      dragRef.current = null;
      return;
    }
    const useLivePointer = !curIsMobile || (curIsPhone && streamBackend === 'scrcpy');
    const downSent = Boolean(useLivePointer && e.button === 0);
    dragRef.current = { x: pt.x, y: pt.y, button: e.button, ts: performance.now(), moved: false, downSent };
    if (downSent) {
      sendEvent({ type: 'mousedown', x: pt.x, y: pt.y, button: 1 });
    }
  }

  function handleMouseMove(e) {
    if (curIsEmulator) return;
    if (curIsPhone && (streamBackend !== 'scrcpy' || !dragRef.current)) return;
    const now = performance.now();
    const activeDrag = dragRef.current;
    const dragging = Boolean(activeDrag);
    const minGap = dragging ? 16 : 32;
    if (now - lastMoveSentRef.current < minGap) return;
    const pt = mapCoords(e.clientX, e.clientY);
    if (!pt.inside && !dragging) return;
    if (activeDrag) {
      const dist = Math.hypot(pt.x - activeDrag.x, pt.y - activeDrag.y);
      if (dist <= 3 && (now - activeDrag.ts) < 160) {
        // Suppress sub-3px click micro-tremor without delaying normal drags
        return;
      }
      if (dist > 3) {
        activeDrag.moved = true;
      }
    }
    lastMoveSentRef.current = now;
    sendEvent({ type: 'mousemove', x: pt.x, y: pt.y });
  }

  function handleMouseUp(e) {
    e.preventDefault();
    const start = dragRef.current;
    dragRef.current = null;
    const end = mapCoords(e.clientX, e.clientY);
    focusImeSink();
    if (!end.inside && !start) {
      return;
    }
    const useLivePointer = !curIsMobile || (curIsPhone && streamBackend === 'scrcpy');
    if (!useLivePointer && start) {
      const dist = Math.hypot(end.x - start.x, end.y - start.y);
      if (dist > 14) {
        sendEvent({ type: 'swipe', x1: start.x, y1: start.y, x2: end.x, y2: end.y, duration_ms: 240 });
        return;
      }
    }
    const relX = (start && !start.moved) ? start.x : end.x;
    const relY = (start && !start.moved) ? start.y : end.y;
    if (e.button === 2) {
      if (curIsPhone) {
        sendEvent({ type: 'key', key: 'Back' });
      } else {
        sendEvent({ type: 'rightclick', x: relX, y: relY });
      }
    } else if (useLivePointer && e.button === 0) {
      if (start?.downSent) {
        sendEvent({ type: 'mouseup', x: relX, y: relY, button: 1 });
      } else {
        sendEvent({ type: 'click', x: relX, y: relY, button: 1 });
      }
      if (!curIsPhone) {
        setTimeout(() => refreshWindows(curTargetRef.current), 200);
      }
    } else {
      sendEvent({ type: 'click', x: relX, y: relY, button: e.button === 1 ? 2 : 1 });
    }
  }

  useEffect(() => {
    if (!active) return undefined;
    const onGlobalMouseUp = (ev) => {
      const start = dragRef.current;
      if (!start) return;
      if (canvasRef.current && (ev.target === canvasRef.current || canvasRef.current.contains(ev.target))) {
        return;
      }
      dragRef.current = null;
      if (start.downSent) {
        const end = mapCoords(ev.clientX, ev.clientY);
        sendEvent({ type: 'mouseup', x: start.moved ? end.x : start.x, y: start.moved ? end.y : start.y, button: 1 });
      }
    };
    const onWindowBlur = () => {
      const start = dragRef.current;
      if (!start) return;
      dragRef.current = null;
      if (start.downSent) {
        sendEvent({ type: 'mouseup', x: start.x, y: start.y, button: 1 });
      }
    };
    window.addEventListener('mouseup', onGlobalMouseUp);
    window.addEventListener('blur', onWindowBlur);
    return () => {
      window.removeEventListener('mouseup', onGlobalMouseUp);
      window.removeEventListener('blur', onWindowBlur);
    };
  }, [active]);

  function handleDoubleClick(e) {
    const useLivePointer = !curIsMobile || (curIsPhone && streamBackend === 'scrcpy');
    // When live pointer streaming is active, two real mousedown+mouseup pairs were already delivered to X11/scrcpy;
    // sending an extra synthetic dblclick would fire 4 clicks (quadruple-click) and cancel/deselect double-clicks.
    if (useLivePointer || curIsMobile) return;
    const pt = mapCoords(e.clientX, e.clientY);
    if (!pt.inside) return;
    sendEvent({ type: 'dblclick', x: pt.x, y: pt.y });
  }

  function handleWheel(e) {
    e.preventDefault();
    const pt = mapCoords(e.clientX, e.clientY);
    sendEvent({ type: 'wheel', x: pt.x, y: pt.y, delta_y: e.deltaY });
  }

  function flushTextToRemote(raw) {
    if (!raw) return;
    const hasNonAscii = /[^\x20-\x7e]/.test(raw);
    if (!hasNonAscii && raw.length <= 2) {
      sendEvent({ type: 'type', text: raw });
    } else {
      sendEvent({ type: 'paste_text', text: raw });
    }
  }

  function handleImeKeyDown(e) {
    const imeActive = focused || document.activeElement === imeRef.current;
    if (!imeActive) return;
    // Allow local OS IME toggle shortcuts (Ctrl+Space / Shift / Meta) to pass directly to fcitx5/ibus
    if ((e.ctrlKey || e.metaKey) && !e.altKey && (e.code === 'Space' || e.key === ' ')) {
      return;
    }
    // Never intercept keys while OS IME is composing (中文拼音/五笔/候选词阶段)
    if (
      isComposingRef.current
      || e.nativeEvent?.isComposing
      || e.key === 'Process'
      || e.keyCode === 229
    ) {
      return;
    }
    if (['Meta', 'Control', 'Shift', 'Alt', 'CapsLock', 'NumLock'].includes(e.key)) {
      return;
    }
    // Allow Ctrl+V / Cmd+V to flow into onPaste so local clipboard content pastes cleanly
    if ((e.ctrlKey || e.metaKey) && !e.altKey && (e.key === 'v' || e.key === 'V')) {
      return;
    }
    // Navigation / shortcut / function keys are sent directly
    if (e.ctrlKey || e.altKey || e.metaKey || e.key.length > 1) {
      e.preventDefault();
      e.stopPropagation();
      sendEvent({
        type: 'key',
        key: e.key,
        ctrl: e.ctrlKey,
        alt: e.altKey,
        shift: e.shiftKey,
      });
    }
    // Normal printable single keys fall through to the textarea's onInput / IME composition
  }

  function handleImeCompositionStart() {
    isComposingRef.current = true;
    ignoreNextInputRef.current = false;
    setComposingText('');
  }

  function handleImeCompositionUpdate(e) {
    setComposingText(e.data || imeRef.current?.value || '');
  }

  function handleImeCompositionEnd(e) {
    isComposingRef.current = false;
    setComposingText('');
    const committed = e.data || imeRef.current?.value || '';
    if (imeRef.current) imeRef.current.value = '';
    ignoreNextInputRef.current = Boolean(committed);
    if (ignoreInputTimerRef.current) clearTimeout(ignoreInputTimerRef.current);
    ignoreInputTimerRef.current = setTimeout(() => {
      ignoreNextInputRef.current = false;
    }, 30);
    if (committed) {
      flushTextToRemote(committed);
    }
  }

  function handleImeInput(e) {
    const val = e.currentTarget.value;
    if (isComposingRef.current || e.nativeEvent?.isComposing) {
      return;
    }
    if (ignoreNextInputRef.current) {
      ignoreNextInputRef.current = false;
      e.currentTarget.value = '';
      return;
    }
    e.currentTarget.value = '';
    if (val) {
      flushTextToRemote(val);
    }
  }

  function handleImePaste(e) {
    const txt = e.clipboardData?.getData('text');
    if (txt) {
      e.preventDefault();
      if (imeRef.current) imeRef.current.value = '';
      flushTextToRemote(txt);
    }
  }

  function sendQuickText(mode = 'paste_text', withEnter = enterAfterSend) {
    if (!textInput) return;
    const payload = mode === 'type_exact'
      ? { type: 'type_exact', text: textInput, press_enter: withEnter }
      : { type: 'paste_text', text: textInput, press_enter: withEnter };
    sendEvent(payload);
    setTextInput('');
  }

  function submitText(e) {
    e.preventDefault();
    sendQuickText('paste_text', enterAfterSend);
  }

  function togglePause() {
    const next = !paused;
    setPaused(next);
    const ws = wsRef.current;
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify({ type: 'pause', paused: next }));
    }
  }

  const remoteNonAsciiIme = Boolean(imeEngine && !imeEngine.startsWith('xkb:'));
  const focusIsDesktopShell = activeWin?.title === '@!0,0;BDHF';

  const managedDesktops = virtualDesktops.filter((d) => d.is_managed);
  const matchedCurDesk = virtualDesktops.find(
    (d) => d.target === curTarget || d.raw_target === curTarget
      || (curIsBot && meta.display && d.display === meta.display && curTarget.includes(`:${d.host_id}:`))
  );
  const humanBotTargetLabel = (() => {
    if (matchedCurDesk?.badge_label) return matchedCurDesk.badge_label;
    if (botDesktopMeta?.badge_label) return botDesktopMeta.badge_label;
    if (!curIsBot) return curTarget;
    const parts = String(curTarget || '').split(':');
    const hLbl = parts[1] === 'thinkbook' ? '本机' : '雷神';
    const bLbl = parts[2] === 'display0' ? '物理桌面 (:0)' : (parts[2] || '虚拟桌面');
    return `${hLbl} · ${bLbl}${meta.display ? ` (${meta.display})` : ''}`;
  })();

  const filteredVirtualDesktops = virtualDesktops.filter((d) => {
    if (deskHostFilter !== 'all' && d.host_id !== deskHostFilter) return false;
    const q = deskSearch.trim().toLowerCase();
    if (!q) return true;
    return String(d.search_text || `${d.badge_label} ${d.window_title} ${d.account}`).toLowerCase().includes(q);
  });

  const onApiReadyRef = useRef(onApiReady);
  const onStatusChangeRef = useRef(onStatusChange);
  useEffect(() => { onApiReadyRef.current = onApiReady; }, [onApiReady]);
  useEffect(() => { onStatusChangeRef.current = onStatusChange; }, [onStatusChange]);

  const sendEventRef = useRef(sendEvent);
  const focusImeSinkRef = useRef(focusImeSink);
  const togglePauseRef = useRef(togglePause);
  const applyPresetRef = useRef(applyPreset);
  const fetchSnapshotFrameRef = useRef(fetchSnapshotFrame);
  const refreshWindowsRef = useRef(refreshWindows);
  sendEventRef.current = sendEvent;
  focusImeSinkRef.current = focusImeSink;
  togglePauseRef.current = togglePause;
  applyPresetRef.current = applyPreset;
  fetchSnapshotFrameRef.current = fetchSnapshotFrame;
  refreshWindowsRef.current = refreshWindows;

  useEffect(() => {
    if (!onApiReadyRef.current) return undefined;
    const api = {
      sendEvent: (payload) => sendEventRef.current(payload),
      focusIme: () => focusImeSinkRef.current(),
      togglePause: () => togglePauseRef.current(),
      setQuality: (q) => {
        if (QUALITY_PRESETS[q]) applyPresetRef.current(q);
      },
      sendText: (text, withEnter = false, mode = 'paste_text') => {
        const val = String(text || '');
        if (!val) return;
        const payload = mode === 'type_exact'
          ? { type: 'type_exact', text: val, press_enter: Boolean(withEnter) }
          : { type: 'paste_text', text: val, press_enter: Boolean(withEnter) };
        sendEventRef.current(payload);
      },
      refresh: () => {
        sendEventRef.current({ type: 'refresh' });
        if (!isPhoneEmbed) refreshWindowsRef.current(curTargetRef.current);
        fetchSnapshotFrameRef.current(curTargetRef.current);
        if (connStateRef.current !== 'connected' && forceReconnectRef.current) {
          forceReconnectRef.current();
        }
      },
    };
    onApiReadyRef.current(api);
    return undefined;
  }, [isPhoneEmbed]);

  useEffect(() => {
    if (!onStatusChangeRef.current) return;
    onStatusChangeRef.current({
      connState,
      fps,
      hasFrame,
      meta,
      focused,
      paused,
      presetKey,
      streamBackend,
      errorMsg,
      snapshotMode,
    });
  }, [connState, fps, hasFrame, meta, focused, paused, presetKey, streamBackend, errorMsg, snapshotMode]);

  if (isPhoneEmbed) {
    return (
      <div
        ref={viewportRef}
        onClick={focusImeSink}
        onContextMenu={(e) => e.preventDefault()}
        className={`relative flex h-full w-full items-center justify-center overflow-hidden bg-black outline-none select-none ${
          focused ? 'ring-1 ring-inset ring-cyan-400/50' : ''
        }`}
      >
        <textarea
          ref={imeRef}
          rows={1}
          aria-label="Remote phone IME input"
          autoComplete="off"
          autoCorrect="off"
          autoCapitalize="off"
          spellCheck={false}
          onFocus={() => setFocused(true)}
          onBlur={() => {
            setFocused(false);
            isComposingRef.current = false;
            setComposingText('');
          }}
          onKeyDown={handleImeKeyDown}
          onCompositionStart={handleImeCompositionStart}
          onCompositionUpdate={handleImeCompositionUpdate}
          onCompositionEnd={handleImeCompositionEnd}
          onInput={handleImeInput}
          onPaste={handleImePaste}
          style={{ left: `${imePos.left}px`, top: `${imePos.top}px` }}
          className="pointer-events-none absolute z-10 h-6 w-24 resize-none overflow-hidden border-0 bg-transparent p-0 text-xs text-transparent opacity-[0.02] caret-transparent outline-none"
        />
        <canvas
          ref={canvasRef}
          draggable={false}
          onDragStart={(e) => e.preventDefault()}
          onMouseDown={handleMouseDown}
          onMouseMove={handleMouseMove}
          onMouseUp={handleMouseUp}
          onDoubleClick={handleDoubleClick}
          onWheel={handleWheel}
          style={meta.width && meta.height ? { aspectRatio: `${meta.width} / ${meta.height}` } : undefined}
          className={`max-h-full max-w-full h-auto w-auto cursor-crosshair object-contain ${hasFrame ? 'block' : 'hidden'}`}
        />
        {!hasFrame && (
          <div className="px-4 text-center text-[11px] text-slate-400">
            <div className="mx-auto mb-2 h-5 w-5 animate-spin rounded-full border-2 border-cyan-500/30 border-t-cyan-400" />
            <div>正在连接画面...</div>
            <div className="mt-0.5 font-mono text-[10px] text-slate-500">{humanBotTargetLabel}</div>
          </div>
        )}
        {errorMsg && (
          <div className="pointer-events-none absolute inset-x-2 top-2 z-10 rounded-lg border border-amber-500/40 bg-slate-950/88 px-2.5 py-1 text-center text-[10px] text-amber-200 backdrop-blur-md">
            {errorMsg}
          </div>
        )}
        {composingText && (
          <div className="pointer-events-none absolute bottom-3 left-2 z-10 rounded border border-cyan-500/50 bg-slate-950/90 px-2 py-0.5 text-[11px] text-cyan-200 shadow-lg">
            输入法: {composingText}
          </div>
        )}
        {inputFeedback && (
          <div className="pointer-events-none absolute right-2 top-2 z-10 rounded border border-emerald-500/40 bg-slate-950/85 px-2 py-0.5 text-[10px] text-emerald-300">
            {inputFeedback}
          </div>
        )}
      </div>
    );
  }

  return (
    <div
      className={`rounded-xl border border-cyan-500/40 bg-[#050811] p-2.5 text-xs shadow-2xl ${
        expanded ? 'fixed inset-4 z-50 flex flex-col' : (fillHeight ? 'flex h-full min-h-0 flex-col' : '')
      }`}
    >
      {/* Header & Target Switcher */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 pb-2">
        {effectiveHideTargetBar ? (
          <div className="flex min-w-0 flex-wrap items-center gap-1.5 text-[11px] font-medium text-cyan-200">
            <Monitor className="h-3.5 w-3.5 shrink-0 text-cyan-400" />
            {curIsVdesk ? (
              <span className="inline-flex items-center gap-1 rounded border border-emerald-500/50 bg-emerald-500/15 px-2 py-0.5 text-[10px] font-semibold text-emerald-200" title={`锁定独立虚拟桌面租约 ${curTarget}（防串台保护）`}>
                🔒 独立虚拟桌面 {vdeskOwner?.display || meta?.display || `:${String(curTarget).split(':')[1] || ''}`}
                {(vdeskOwner?.pool || vdeskOwner?.account || vdeskOwner?.email)
                  ? ` · ${[vdeskOwner?.pool, vdeskOwner?.account || vdeskOwner?.email].filter(Boolean).join(' / ')}`
                  : ''}
              </span>
            ) : (
              <span className="truncate">{humanBotTargetLabel}</span>
            )}
            {activeWin?.title && !focusIsDesktopShell && (
              <span className="hidden max-w-[240px] truncate rounded bg-slate-900 px-1.5 py-0.2 font-normal text-[10px] text-slate-300 sm:inline">
                窗口: {activeWin.title}
              </span>
            )}
            {localTbFastLane && String(curTarget || '').startsWith('bot:thinkbook:') && (
              <span className="rounded border border-emerald-500/40 bg-emerald-500/15 px-1.5 py-0.2 text-[10px] text-emerald-200" title="浏览器直连本机 ThinkBook :8049 零跳变高速通道">
                ⚡ 本机直连
              </span>
            )}
          </div>
        ) : (
        <div className="flex flex-wrap items-center gap-1.5">
          {TARGET_OPTIONS.map((opt) => {
            const Icon = opt.icon;
            const active = curTarget === opt.id;
            return (
              <button
                key={opt.id}
                type="button"
                onClick={() => selectTarget(opt.id)}
                className={`inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1 text-[11px] font-medium transition ${
                  active
                    ? 'border-cyan-500/60 bg-cyan-500/15 text-cyan-200'
                    : 'border-slate-800 bg-[#0a101d] text-slate-400 hover:text-slate-200'
                }`}
              >
                <Icon className="h-3.5 w-3.5" />
                {opt.label}
              </button>
            );
          })}
          {vdeskTargets.map((vt) => {
            const active = curTarget === vt.target;
            const ownerLbl = [vt.pool, vt.account || vt.email].filter(Boolean).join('/');
            return (
              <button
                key={vt.target}
                type="button"
                onClick={() => selectTarget(vt.target)}
                title={`独立并发虚拟桌面 ${vt.display} · ${vt.job_kind_label || ''} · ${vt.email || vt.account || ''} (${vt.target})`}
                className={`inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1 text-[11px] font-medium transition ${active ? 'border-emerald-400/75 bg-emerald-500/20 text-emerald-100' : 'border-emerald-500/35 bg-emerald-950/25 text-emerald-200 hover:border-emerald-400/60'}`}
              >
                <Monitor className="h-3.5 w-3.5 text-emerald-300" />
                <span>{vt.display}</span>
                {ownerLbl && <span className="max-w-[140px] truncate opacity-90">{ownerLbl}</span>}
              </button>
            );
          })}
          {emulatorTargets.map((et) => {
            const active = curTarget === et.target;
            return (
              <button
                key={et.target}
                type="button"
                onClick={() => selectTarget(et.target)}
                title={`ADB:${et.adb_port} · 代理:${et.proxy_port} (${et.container_state})`}
                className={`inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1 text-[11px] font-medium transition ${active ? 'border-emerald-400/70 bg-emerald-500/20 text-emerald-100' : 'border-slate-800 bg-[#0a101d] text-slate-300 hover:border-emerald-500/40'}`}
              >
                <Smartphone className="h-3.5 w-3.5 text-emerald-400" />
                <span>{et.name}{et.platform_label ? ` (${et.platform_label})` : ''}</span>
                {et.container_state === 'paused' && (
                  <span className="rounded bg-amber-500/20 px-1 text-[9px] text-amber-200">冻结</span>
                )}
              </button>
            );
          })}
          {String(curTarget || '').startsWith('emulator:') && !emulatorTargets.some((et) => et.target === curTarget) && (
            <span className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-400/70 bg-emerald-500/20 px-2.5 py-1 text-[11px] font-medium text-emerald-100">
              <Smartphone className="h-3.5 w-3.5" /> {curTarget}
            </span>
          )}
          {phoneTargets.map((pt) => {
            const activeBtn = curTarget === pt.target;
            return (
              <button
                key={pt.target}
                type="button"
                onClick={() => selectTarget(pt.target)}
                title={`${pt.serial} · ${pt.stream_backend || (pt.online ? 'adb' : 'offline')}`}
                className={`inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1 text-[11px] font-medium transition ${
                  activeBtn
                    ? 'border-cyan-400/75 bg-cyan-500/20 text-cyan-100'
                    : 'border-slate-800 bg-[#0a101d] text-slate-300 hover:border-cyan-500/40'
                }`}
              >
                <Smartphone className={`h-3.5 w-3.5 ${pt.online ? 'text-cyan-400' : 'text-slate-500'}`} />
                <span>{pt.label}</span>
                <span className={`rounded px-1 text-[9px] ${pt.stream_backend === 'scrcpy' ? 'bg-emerald-500/25 text-emerald-200' : pt.online ? 'bg-cyan-500/20 text-cyan-200' : 'bg-slate-800 text-slate-400'}`}>
                  {pt.stream_backend === 'scrcpy' ? 'scrcpy' : pt.online ? '真机' : '离线'}
                </span>
              </button>
            );
          })}
          {curIsPhone && !phoneTargets.some((pt) => pt.target === curTarget) && (
            <span className="inline-flex items-center gap-1.5 rounded-lg border border-cyan-400/70 bg-cyan-500/20 px-2.5 py-1 text-[11px] font-medium text-cyan-100">
              <Smartphone className="h-3.5 w-3.5" /> {curTarget}
            </span>
          )}
          {/* Direct Pinned Pills for Opened Bot Software / Terminal Virtual Desktops */}
          {managedDesktops.map((md) => {
            const isCur = curTarget === md.target || curTarget === md.raw_target;
            return (
              <button
                key={`${md.host_id}:${md.display}`}
                type="button"
                onClick={() => selectTarget(md.target)}
                title={`窗口: ${md.window_title || '已就绪'} · 目标: ${md.target}`}
                className={`inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1 text-[11px] font-medium transition ${
                  isCur
                    ? 'border-emerald-400/80 bg-emerald-500/20 font-semibold text-emerald-100'
                    : 'border-slate-800 bg-[#0a101d] text-slate-200 hover:border-emerald-500/45'
                }`}
              >
                <BotAvatar bot={md.owner_bot || md.bot_id} size="xs" />
                <span>{md.badge_label}</span>
              </button>
            );
          })}

          {/* Active Non-Managed Virtual Desktop Pill (Account Browser / Physical :0) */}
          {curIsBot && !managedDesktops.some((md) => md.target === curTarget || md.raw_target === curTarget) && (
            <button
              type="button"
              onClick={() => {
                loadVirtualDesktopCatalog();
                setDeskPickerOpen((v) => !v);
              }}
              title="点击切换或搜索其他虚拟桌面"
              className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-400/75 bg-emerald-500/20 px-2.5 py-1 text-[11px] font-semibold text-emerald-100 hover:bg-emerald-500/30"
            >
              {matchedCurDesk?.owner_bot ? (
                <BotAvatar bot={matchedCurDesk.owner_bot} size="xs" />
              ) : (
                <Monitor className="h-3.5 w-3.5 text-emerald-300" />
              )}
              <span>{humanBotTargetLabel}</span>
            </button>
          )}

          {/* Searchable Multi-Virtual-Desktop Quick Switcher Dropdown */}
          <div ref={deskPickerRef} className="relative">
            <button
              type="button"
              onClick={() => {
                loadVirtualDesktopCatalog();
                setDeskPickerOpen((v) => !v);
              }}
              className={`inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1 text-[11px] font-medium transition ${
                deskPickerOpen
                  ? 'border-cyan-400 bg-cyan-500/20 text-cyan-100'
                  : 'border-cyan-500/35 bg-[#0a1222] text-cyan-200 hover:border-cyan-400/70'
              }`}
              title="按 Bot 名称、账号名、窗口标题或屏幕号搜索并切换任意虚拟桌面"
            >
              <Layers className="h-3.5 w-3.5 text-cyan-400" />
              <span>切换虚拟桌面 ({virtualDesktops.length})</span>
              <ChevronDown className="h-3 w-3 opacity-80" />
            </button>

            {deskPickerOpen && (
              <div className="absolute left-0 top-full z-50 mt-1.5 w-[440px] max-w-[92vw] rounded-xl border border-cyan-500/45 bg-[#080d19] p-2.5 shadow-2xl">
                <div className="flex items-center gap-1.5 border-b border-slate-800 pb-2">
                  <div className="relative flex-1">
                    <Search className="pointer-events-none absolute left-2 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-400" />
                    <input
                      type="text"
                      autoFocus
                      value={deskSearch}
                      onChange={(e) => setDeskSearch(e.target.value)}
                      placeholder="搜索 Bot / 账号 / 窗口标题 / :屏幕号..."
                      className="w-full rounded-lg border border-slate-700 bg-[#050811] py-1 pl-7 pr-2 text-[11px] text-slate-100 placeholder:text-slate-500 focus:border-cyan-400 focus:outline-none"
                    />
                  </div>
                  <div className="inline-flex rounded-lg border border-slate-700 bg-[#050811] p-0.5 text-[10px]">
                    {[
                      { id: 'all', label: '全部' },
                      { id: 'thinkbook', label: '本机' },
                      { id: 'leishen', label: '雷神' },
                    ].map((hf) => (
                      <button
                        key={hf.id}
                        type="button"
                        onClick={() => setDeskHostFilter(hf.id)}
                        className={`rounded px-1.5 py-0.5 ${
                          deskHostFilter === hf.id ? 'bg-cyan-500/25 font-semibold text-cyan-200' : 'text-slate-400 hover:text-slate-200'
                        }`}
                      >
                        {hf.label}
                      </button>
                    ))}
                  </div>
                </div>

                <div className="mt-2 max-h-[340px] space-y-1 overflow-y-auto pr-0.5">
                  {filteredVirtualDesktops.length === 0 ? (
                    <div className="py-6 text-center text-[11px] text-slate-400">
                      未找到匹配的运行中虚拟桌面（可在上方工作台点击任意 Bot 启动）
                    </div>
                  ) : (
                    filteredVirtualDesktops.map((d) => {
                      const isSel = curTarget === d.target || curTarget === d.raw_target;
                      return (
                        <button
                          key={`${d.host_id}:${d.display}`}
                          type="button"
                          onClick={() => {
                            selectTarget(d.target);
                            setDeskPickerOpen(false);
                          }}
                          className={`flex w-full items-start justify-between gap-2 rounded-lg border px-2.5 py-1.5 text-left transition ${
                            isSel
                              ? 'border-emerald-400/75 bg-emerald-500/15 text-emerald-100'
                              : 'border-slate-800/90 bg-[#0b1222] text-slate-200 hover:border-cyan-500/50 hover:bg-[#101a30]'
                          }`}
                        >
                          <div className="flex min-w-0 items-start gap-2">
                            <div className="mt-0.5 shrink-0">
                              {d.owner_bot && d.owner_bot !== 'recovery' ? (
                                <BotAvatar bot={d.owner_bot} size="xs" />
                              ) : (
                                <Globe className="h-3.5 w-3.5 text-cyan-400" />
                              )}
                            </div>
                            <div className="min-w-0">
                              <div className="flex flex-wrap items-center gap-1.5">
                                <span className="font-semibold text-[11px] text-slate-100">
                                  {d.title_label}
                                </span>
                                {d.is_managed && (
                                  <span className="rounded bg-cyan-500/20 px-1 py-0.2 text-[9px] text-cyan-200">
                                    独立软件桌面
                                  </span>
                                )}
                              </div>
                              <div className="mt-0.5 truncate text-[10px] text-slate-400">
                                窗口: {d.window_title || '待命'}
                              </div>
                            </div>
                          </div>
                          <div className="flex shrink-0 flex-col items-end gap-0.5">
                            <span className={`rounded px-1.5 py-0.2 font-mono text-[10px] ${
                              d.host_id === 'thinkbook'
                                ? 'bg-emerald-500/20 text-emerald-200'
                                : 'bg-indigo-500/20 text-indigo-200'
                            }`}>
                              {d.host_label} {d.display}
                            </span>
                            {isSel && <span className="text-[9px] font-semibold text-emerald-300">● 当前画面</span>}
                          </div>
                        </button>
                      );
                    })
                  )}
                </div>
              </div>
            )}
          </div>
        </div>
        )}

        <div className="flex flex-wrap items-center gap-1.5">
          <div className="inline-flex overflow-hidden rounded border border-slate-700 bg-[#0a101d]">
            {Object.entries(QUALITY_PRESETS).map(([k, info]) => (
              <button
                key={k}
                type="button"
                onClick={() => applyPreset(k)}
                className={`px-2 py-0.5 text-[10px] transition ${
                  presetKey === k
                    ? 'bg-cyan-500/25 font-semibold text-cyan-200'
                    : 'text-slate-400 hover:text-slate-200'
                }`}
              >
                {info.label}
              </button>
            ))}
          </div>

          <span
            className={`rounded border px-2 py-0.5 text-[10px] font-medium ${
              connState === 'connected'
                ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-300'
                : snapshotMode
                ? 'border-cyan-500/40 bg-cyan-500/15 text-cyan-200'
                : 'border-amber-500/40 bg-amber-500/15 text-amber-300'
            }`}
          >
            {connState === 'connected'
              ? `${localTbFastLane && String(curTarget || '').startsWith('bot:thinkbook:') ? '⚡直连' : '实时'}${curIsPhone && streamBackend ? `(${streamBackend})` : ''} · ${meta.width}×${meta.height} · ${fps > 0 ? `${fps}fps` : (hasFrame ? '画面静止' : '加载中')}`
              : snapshotMode
              ? `快照保底 · ${meta.width}×${meta.height} (WS重连中)`
              : connState === 'reconnecting'
              ? 'WS重连中'
              : connState}
          </span>
          <ActionBtn
            size="xs"
            variant="primary"
            loading={ffBusy}
            onClick={() => runFreefallTask('')}
            title="使用 Freefall v0.5 (Skydive) 自动观察当前画面并点击授权/确认/继续/选号弹窗（遇到 CAPTCHA 自动停机保护）"
          >
            <Zap className="h-3 w-3 text-amber-300" />
            {ffBusy ? 'AI代点中...' : 'Freefall自动解卡'}
          </ActionBtn>
          <ActionBtn size="xs" onClick={togglePause}>
            {paused ? <Play className="h-3 w-3" /> : <Pause className="h-3 w-3" />}
            {paused ? '继续' : '暂停'}
          </ActionBtn>
          <ActionBtn
            size="xs"
            onClick={() => {
              sendEvent({ type: 'refresh' });
              refreshWindows(curTarget);
              fetchSnapshotFrame(curTargetRef.current);
              if (connStateRef.current !== 'connected' && forceReconnectRef.current) {
                forceReconnectRef.current();
              }
            }}
          >
            <RefreshCw className="h-3 w-3" /> 刷新
          </ActionBtn>
          <ActionBtn size="xs" onClick={() => setExpanded((v) => !v)}>
            {expanded ? <Minimize2 className="h-3 w-3" /> : <Maximize2 className="h-3 w-3" />}
            {expanded ? '还原' : '全屏'}
          </ActionBtn>
          {onClose && (
            <button
              type="button"
              onClick={onClose}
              className="rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-slate-100"
              title="关闭实时画面"
            >
              <X className="h-4 w-4" />
            </button>
          )}
        </div>
      </div>

      {/* X11 Window Switcher + Focus & Remote IME Guard */}
      {!curIsMobile && (
        <div className="mt-2 flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-400">
          <div className="flex flex-wrap items-center gap-1.5">
            <span>窗口置顶:</span>
            {windowsList.length > 0 ? windowsList.map((w) => {
              const isCur = activeWin?.id && activeWin.id.toLowerCase() === w.id.toLowerCase();
              return (
                <button
                  key={w.id}
                  type="button"
                  onClick={() => {
                    sendEvent({ type: 'focus_window', window_id: w.id });
                    setTimeout(() => refreshWindows(curTarget), 200);
                  }}
                  className={`rounded border px-2 py-0.5 text-[10px] transition ${
                    isCur
                      ? 'border-cyan-500/70 bg-cyan-500/20 font-semibold text-cyan-200'
                      : 'border-slate-700 bg-slate-900 text-slate-200 hover:border-cyan-500'
                  }`}
                >
                  {w.title || w.id}
                </button>
              );
            }) : (
              <span className="text-[10px] text-slate-500">暂无应用窗口</span>
            )}
          </div>

          <div className="flex flex-wrap items-center gap-1.5">
            {activeWin?.title && (
              <span
                className={`rounded border px-2 py-0.5 text-[10px] ${
                  focusIsDesktopShell
                    ? 'border-amber-500/50 bg-amber-500/15 text-amber-200'
                    : 'border-slate-700 bg-slate-900 text-slate-300'
                }`}
              >
                {focusIsDesktopShell ? '⚠️ 焦点在桌面壁纸，请点击下方浏览器窗口' : `焦点: ${activeWin.title}`}
              </span>
            )}
            {curTarget === 'display0' && (
              <button
                type="button"
                onClick={() => sendEvent({ type: 'switch_ascii_ime' })}
                className={`inline-flex items-center gap-1 rounded border px-2 py-0.5 text-[10px] transition ${
                  remoteNonAsciiIme
                    ? 'border-amber-500/60 bg-amber-500/15 text-amber-200 hover:bg-amber-500/25'
                    : 'border-emerald-500/40 bg-emerald-500/10 text-emerald-300'
                }`}
                title="防止远端中文输入法吞掉英文密码按键"
              >
                <Keyboard className="h-3 w-3" />
                {remoteNonAsciiIme ? `远端IME:${imeEngine} · 点此切英文` : '远端键盘: 英文直通'}
              </button>
            )}
          </div>
        </div>
      )}

      {errorMsg && (
        <div className="mt-2 rounded-lg border border-amber-500/35 bg-amber-500/10 px-3 py-1.5 text-[11px] text-amber-200">
          {errorMsg}
        </div>
      )}

      {/* Freefall v0.5 (Skydive) Visual Auto-Click Bar */}
      {!isPhoneEmbed && (
        <div className="mt-2 rounded-lg border border-cyan-500/30 bg-[#08101f] px-2.5 py-1.5 text-[11px]">
          <form
            onSubmit={(e) => {
              e.preventDefault();
              runFreefallTask(ffPrompt);
            }}
            className="flex flex-wrap items-center gap-1.5"
          >
            <span className="inline-flex items-center gap-1 rounded border border-cyan-500/40 bg-cyan-500/15 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-cyan-200">
              <Sparkles className="h-3 w-3 text-amber-300" />
              Freefall v0.5
            </span>
            <input
              type="text"
              value={ffPrompt}
              disabled={ffBusy}
              onChange={(e) => setFfPrompt(e.target.value)}
              placeholder="输入让 Freefall 自动代点的指令（留空直接点右侧「一键解卡」可自动点同意/继续/授权/选账号/关弹窗）..."
              className="min-w-[210px] flex-1 rounded border border-slate-700/90 bg-[#050912] px-2 py-0.5 text-[11px] text-slate-100 placeholder:text-slate-500 focus:border-cyan-400 focus:outline-none disabled:opacity-60"
            />
            <ActionBtn type="submit" size="xs" variant="primary" loading={ffBusy}>
              <Zap className="h-3 w-3" />
              {ffPrompt.trim() ? '执行指令' : '一键解卡'}
            </ActionBtn>
            <div className="hidden flex-wrap items-center gap-1 xl:flex">
              {[
                { label: '过授权/同意', prompt: 'Click Authorize, Allow, Accept, Agree, Trust, or Confirm on the visible dialog or OAuth page.' },
                { label: '点继续/下一步', prompt: 'Click Continue, Next, Got it, OK, or Proceed on the current screen.' },
                { label: '选号继续', prompt: 'Select the visible account in the account chooser or click Sign in / Continue with the signed-in account.' },
                { label: '关遮罩弹窗', prompt: 'Close or dismiss any blocking popup, modal, tour, or notification banner without closing the main app.' },
              ].map((preset) => (
                <button
                  key={preset.label}
                  type="button"
                  disabled={ffBusy}
                  onClick={() => runFreefallTask(preset.prompt)}
                  className="rounded border border-slate-700/80 bg-slate-900/90 px-1.5 py-0.5 text-[10px] text-slate-300 transition hover:border-cyan-500/60 hover:text-cyan-200 disabled:opacity-50"
                >
                  {preset.label}
                </button>
              ))}
            </div>
          </form>
          {ffResult && (
            <div
              className={`mt-1.5 flex items-center justify-between gap-2 rounded border px-2 py-1 text-[10.5px] ${
                ffResult.status === 'running'
                  ? 'border-cyan-500/35 bg-cyan-500/10 text-cyan-200'
                  : ffResult.ok
                  ? 'border-emerald-500/40 bg-emerald-500/10 text-emerald-200'
                  : ffResult.captcha_blocked
                  ? 'border-amber-500/45 bg-amber-500/12 text-amber-200'
                  : 'border-rose-500/40 bg-rose-500/10 text-rose-200'
              }`}
            >
              <span className="truncate">
                {ffResult.status === 'running'
                  ? `⏳ ${ffResult.summary}`
                  : ffResult.ok
                  ? `✅ ${ffResult.summary || 'Freefall 已完成代点'}（执行 ${ffResult.mutating_count ?? ffResult.command_count ?? 0} 步 · ${ffResult.duration_sec || 0}s）`
                  : `⚠️ ${ffResult.error || ffResult.summary || 'Freefall 未能完成操作'}`}
              </span>
              {ffResult.status !== 'running' && (
                <button
                  type="button"
                  onClick={() => setFfResult(null)}
                  className="shrink-0 text-[10px] text-slate-400 hover:text-slate-200"
                >
                  关闭
                </button>
              )}
            </div>
          )}
        </div>
      )}

      {/* Interactive Canvas Viewport + Local OS IME Sink */}
      <div
        ref={viewportRef}
        onClick={focusImeSink}
        onContextMenu={(e) => e.preventDefault()}
        className={`relative mt-2 flex items-center justify-center overflow-hidden rounded-lg border bg-black outline-none select-none ${
          focused ? 'border-cyan-400 ring-1 ring-cyan-400/50' : 'border-slate-800'
        } ${(expanded || fillHeight) ? 'flex-1 min-h-[340px]' : (tall ? 'h-[68vh] min-h-[500px] max-h-[760px]' : 'h-[56vh] min-h-[360px] max-h-[620px]')}`}
      >
        {/* Editable textarea with tiny non-zero opacity so Linux fcitx5/ibus & Windows/macOS IME bind cleanly */}
        <textarea
          ref={imeRef}
          rows={1}
          aria-label="Remote desktop IME input"
          autoComplete="off"
          autoCorrect="off"
          autoCapitalize="off"
          spellCheck={false}
          onFocus={() => setFocused(true)}
          onBlur={() => {
            setFocused(false);
            isComposingRef.current = false;
            setComposingText('');
          }}
          onKeyDown={handleImeKeyDown}
          onCompositionStart={handleImeCompositionStart}
          onCompositionUpdate={handleImeCompositionUpdate}
          onCompositionEnd={handleImeCompositionEnd}
          onInput={handleImeInput}
          onPaste={handleImePaste}
          style={{ left: `${imePos.left}px`, top: `${imePos.top}px` }}
          className="pointer-events-none absolute z-10 h-6 w-24 resize-none overflow-hidden border-0 bg-transparent p-0 text-xs text-transparent opacity-[0.02] caret-transparent outline-none"
        />

        <canvas
          ref={canvasRef}
          draggable={false}
          onDragStart={(e) => e.preventDefault()}
          onMouseDown={handleMouseDown}
          onMouseMove={handleMouseMove}
          onMouseUp={handleMouseUp}
          onDoubleClick={handleDoubleClick}
          onWheel={handleWheel}
          style={meta.width && meta.height ? { aspectRatio: `${meta.width} / ${meta.height}` } : undefined}
          className={`cursor-crosshair object-contain ${
            hasFrame ? 'block' : 'hidden'
          } ${curIsMobile ? 'max-h-[580px] max-w-full w-auto h-auto' : 'max-h-full max-w-full w-auto h-auto'}`}
        />
        {!hasFrame && (
          <div className="py-16 text-center text-xs text-slate-400">
            正在连接画面 ({humanBotTargetLabel})...
          </div>
        )}
        {hasFrame && curTarget === 'recovery' && windowsList.length === 0 && !errorMsg && (
          <div className="pointer-events-none absolute inset-x-0 top-6 flex justify-center px-4">
            <div className="max-w-md rounded-xl border border-cyan-500/35 bg-slate-950/90 px-4 py-2.5 text-center text-[11px] text-slate-300 shadow-xl">
              <div className="font-semibold text-cyan-200">当前桌面 ({meta?.display || (curIsVdesk ? `:${String(curTarget).split(':')[1] || ''}` : ':98')}) 暂无打开的浏览器窗口</div>
              <div className="mt-1 text-[10.5px] text-slate-400">
                实时链路已就绪（纯黑为虚拟屏幕空闲背景）。请在上方选择账号打开桌面浏览器，或点击其他运行中的虚拟桌面切换画面。
              </div>
            </div>
          </div>
        )}

        {composingText && (
          <div className="pointer-events-none absolute bottom-8 left-3 rounded border border-cyan-500/50 bg-slate-950/90 px-2.5 py-1 text-xs text-cyan-200 shadow-lg">
            本机输入法: {composingText}
          </div>
        )}

        {inputFeedback && (
          <div className="pointer-events-none absolute top-2 right-2 rounded border border-emerald-500/40 bg-slate-950/85 px-2 py-0.5 text-[10px] text-emerald-300">
            {inputFeedback}
          </div>
        )}

        <div className="pointer-events-none absolute bottom-2 right-2 rounded bg-black/75 px-2 py-0.5 text-[10px] text-slate-300">
          {curIsPhone
            ? '📱 真机实时投屏 · 左键点击/拖拽滑动 · 右键返回 · 下方支持中英文直输与快捷按键'
            : curIsEmulator
            ? '📱 手机画面 · 左键点击/拖拽滑动 · 下方支持英文/URL输入与快捷按键'
            : focused
            ? '⌨️ 已连接本机输入法 · 若密码打不出请用下方「密码/文本直输」栏或点上方窗口置顶'
            : '🖱️ 点击浏览器画面激活控制（支持本机输入法 / 下方密码直输）'}
        </div>
      </div>

      {/* Bottom Quick Input & Shortcut Bar */}
      <div className="mt-2 flex flex-wrap items-center justify-between gap-2 border-t border-slate-800 pt-2">
        <form onSubmit={submitText} className="flex min-w-[280px] flex-1 flex-wrap items-center gap-1.5">
          <div className="relative flex flex-1 items-center min-w-[200px]">
            <input
              type={maskInput ? 'password' : 'text'}
              value={textInput}
              onChange={(e) => setTextInput(e.target.value)}
              placeholder={curIsPhone ? '输入英文/中文或粘贴内容直接上屏到手机（scrcpy 剪贴板直贴）...' : '在此输入/粘贴密码或文本直传远端（无视中文输入法/支持直输与粘贴）...'}
              className="w-full rounded-lg border border-slate-700 bg-[#090e1a] py-1 pl-2.5 pr-7 text-xs text-slate-100 placeholder:text-slate-500 focus:border-cyan-400 focus:outline-none"
            />
            <button
              type="button"
              onClick={() => setMaskInput((v) => !v)}
              className="absolute right-2 text-slate-400 hover:text-slate-200"
              title={maskInput ? '显示内容' : '隐藏密码'}
            >
              {maskInput ? <EyeOff className="h-3.5 w-3.5" /> : <Eye className="h-3.5 w-3.5" />}
            </button>
          </div>
          <label className="inline-flex cursor-pointer items-center gap-1 text-[10px] text-slate-400 select-none">
            <input
              type="checkbox"
              checked={enterAfterSend}
              onChange={(e) => setEnterAfterSend(e.target.checked)}
              className="h-3 w-3 accent-cyan-500"
            />
            +回车
          </label>
          <ActionBtn type="submit" size="xs" variant="primary">
            <Send className="h-3 w-3" /> 粘贴发送
          </ActionBtn>
          {!curIsMobile && (
            <ActionBtn
              type="button"
              size="xs"
              variant="default"
              onClick={() => sendQuickText('type_exact', enterAfterSend)}
              title="按纯ASCII逐键直敲进远端焦点框，无视禁粘贴"
            >
              逐字直输(密码)
            </ActionBtn>
          )}
        </form>

        <div className="flex flex-wrap items-center gap-1">
          {curIsPhone ? (
            <>
              <ActionBtn size="xs" onClick={() => sendEvent({ type: 'key', key: 'Back' })}>返回</ActionBtn>
              <ActionBtn size="xs" onClick={() => sendEvent({ type: 'key', key: 'Home' })}>桌面</ActionBtn>
              <ActionBtn size="xs" onClick={() => sendEvent({ type: 'key', key: 'AppSwitch' })}>多任务</ActionBtn>
              <ActionBtn size="xs" onClick={() => sendEvent({ type: 'key', key: 'Enter' })}>回车</ActionBtn>
              <ActionBtn size="xs" onClick={() => sendEvent({ type: 'key', key: 'Backspace' })}>退格</ActionBtn>
              <ActionBtn size="xs" onClick={() => sendEvent({ type: 'key', key: 'Notifications' })}>通知栏</ActionBtn>
              <ActionBtn size="xs" onClick={() => sendEvent({ type: 'key', key: 'Rotate' })}>旋转</ActionBtn>
              <ActionBtn size="xs" onClick={() => sendEvent({ type: 'key', key: 'ScreenOff' })}>息屏</ActionBtn>
              <ActionBtn size="xs" onClick={() => sendEvent({ type: 'key', key: 'Wake' })}>唤醒</ActionBtn>
            </>
          ) : curIsEmulator ? (
            <>
              <ActionBtn size="xs" onClick={() => sendEvent({ type: 'key', key: 'Back' })}>返回</ActionBtn>
              <ActionBtn size="xs" onClick={() => sendEvent({ type: 'key', key: 'Home' })}>桌面</ActionBtn>
              <ActionBtn size="xs" onClick={() => sendEvent({ type: 'key', key: 'Enter' })}>回车</ActionBtn>
              <ActionBtn size="xs" onClick={() => sendEvent({ type: 'key', key: 'Backspace' })}>退格</ActionBtn>
              <ActionBtn size="xs" onClick={() => sendEvent({ type: 'key', key: 'Wake' })}>唤醒</ActionBtn>
            </>
          ) : (
            <>
              <ActionBtn size="xs" onClick={() => sendEvent({ type: 'key', key: 'Enter' })}>Enter</ActionBtn>
              <ActionBtn size="xs" onClick={() => sendEvent({ type: 'key', key: 'Tab' })}>Tab</ActionBtn>
              <ActionBtn size="xs" onClick={() => sendEvent({ type: 'key', key: 'Escape' })}>Esc</ActionBtn>
              <ActionBtn size="xs" onClick={() => sendEvent({ type: 'key', key: 'Backspace' })}>退格</ActionBtn>
              <ActionBtn size="xs" onClick={() => sendEvent({ type: 'key', key: 'v', ctrl: true })}>Ctrl+V</ActionBtn>
              <ActionBtn size="xs" onClick={() => sendEvent({ type: 'key', key: 'r', ctrl: true })}>Ctrl+R</ActionBtn>
              <ActionBtn size="xs" onClick={() => sendEvent({ type: 'key', key: 'F5' })}>F5</ActionBtn>
            </>
          )}
        </div>
      </div>
    </div>
  );
}
