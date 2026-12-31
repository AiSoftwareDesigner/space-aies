import React, { useCallback, useEffect, useRef, useState } from 'react';
import {
  CheckCircle2, ExternalLink, Eye, EyeOff, Image as ImageIcon, Info, Keyboard, Loader2,
  Mail, Maximize2, Minimize2, Play, Power, QrCode, RefreshCw, RotateCw, Save, Send,
  Smartphone, Sun, Upload, UserPlus, X,
} from 'lucide-react';
import { apiFetch } from '../api';
import RemoteDesktopViewer from './RemoteDesktopViewer';

export default function PhoneChassisCard({
  phone,
  isActive = true,
  focused = false,
  onFocus,
  layoutMode = 'multi',
  mobileBusy = '',
  onCaptureSeal,
  onRestoreSnapshot,
  onLaunchApp,
  onStartPhone,
  onStopPhone,
  onRefreshMeta,
}) {
  const [sheet, setSheet] = useState(null); // null | 'qr' | 'seal' | 'about'
  const [dragOverQr, setDragOverQr] = useState(false);
  const [qrState, setQrState] = useState({
    busy: false,
    scanning: false,
    dataUrl: '',
    filename: '',
    results: [],
    primary: null,
    savedToGallery: false,
    galleryPath: '',
    message: '',
    error: '',
  });
  const qrFileInputRef = useRef(null);
  const dragCounterRef = useRef(0);
  const [showInputBar, setShowInputBar] = useState(false);
  const [inputText, setInputText] = useState('');
  const [maskInput, setMaskInput] = useState(false);
  const [enterAfterSend, setEnterAfterSend] = useState(true);
  const [fullscreen, setFullscreen] = useState(false);
  const [viewerStatus, setViewerStatus] = useState({
    connState: 'connecting',
    fps: 0,
    hasFrame: false,
    meta: { width: 540, height: 960, device_width: 540, device_height: 960 },
    focused: false,
    paused: false,
    presetKey: 'fast',
    streamBackend: '',
    errorMsg: '',
    snapshotMode: false,
  });

  const viewerApiRef = useRef(null);
  const inputBarRef = useRef(null);

  const handleApiReady = useCallback((api) => {
    viewerApiRef.current = api;
  }, []);

  const handleStatusChange = useCallback((next) => {
    setViewerStatus((prev) => {
      if (
        prev.connState === next.connState
        && prev.fps === next.fps
        && prev.hasFrame === next.hasFrame
        && prev.focused === next.focused
        && prev.paused === next.paused
        && prev.presetKey === next.presetKey
        && prev.streamBackend === next.streamBackend
        && prev.errorMsg === next.errorMsg
        && prev.snapshotMode === next.snapshotMode
        && prev.meta?.width === next.meta?.width
        && prev.meta?.height === next.meta?.height
      ) {
        return prev;
      }
      return next;
    });
  }, []);

  useEffect(() => {
    if (!fullscreen) return undefined;
    const onKeyDown = (e) => {
      if (e.key === 'Escape') {
        const tag = document.activeElement?.tagName;
        if (tag === 'INPUT' || tag === 'TEXTAREA') {
          document.activeElement.blur();
          return;
        }
        setFullscreen(false);
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [fullscreen]);

  const submitQrImageToBackend = useCallback(async (dataUrl, filename = 'qr.png', mode = 'decode_and_save') => {
    if (!phone?.target || !phone?.online) {
      setQrState((prev) => ({ ...prev, busy: false, scanning: false, error: '当前手机不在线，请先启动或唤醒手机' }));
      return;
    }
    setQrState((prev) => ({
      ...prev,
      busy: mode === 'decode_and_save' || mode === 'decode_only' || mode === 'save_gallery',
      scanning: mode === 'auto' || mode === 'open' || mode === 'type_text',
      dataUrl: dataUrl || prev.dataUrl,
      filename: filename || prev.filename || 'qr.png',
      error: '',
    }));
    try {
      const res = await apiFetch('/api/pools/remote-desktop/phone-qr', {
        method: 'POST',
        timeoutMs: 30000,
        body: JSON.stringify({
          target: phone.target,
          image_base64: dataUrl || undefined,
          filename: filename || 'qr.png',
          mode,
        }),
      });
      setQrState((prev) => ({
        ...prev,
        busy: false,
        scanning: false,
        results: Array.isArray(res?.results) ? res.results : prev.results,
        primary: res?.primary || prev.primary,
        savedToGallery: Boolean(res?.saved_to_gallery || prev.savedToGallery),
        galleryPath: res?.gallery_path || prev.galleryPath,
        message: res?.message || '已处理二维码图片',
        error: '',
      }));
    } catch (err) {
      setQrState((prev) => ({
        ...prev,
        busy: false,
        scanning: false,
        error: err?.message || '二维码识别/推送失败',
      }));
    }
  }, [phone?.online, phone?.target]);

  const ingestQrFile = useCallback((file, autoScan = false) => {
    if (!file || !String(file.type || '').startsWith('image/')) return;
    onFocus?.();
    setSheet('qr');
    setShowInputBar(false);
    const reader = new FileReader();
    reader.onload = () => {
      const dataUrl = String(reader.result || '');
      if (dataUrl) {
        setQrState({
          busy: true,
          scanning: false,
          dataUrl,
          filename: file.name || 'clipboard_qr.png',
          results: [],
          primary: null,
          savedToGallery: false,
          galleryPath: '',
          message: '正在推送图片至手机相册并自动识别二维码...',
          error: '',
        });
        submitQrImageToBackend(dataUrl, file.name || 'clipboard_qr.png', autoScan ? 'auto' : 'decode_and_save');
      }
    };
    reader.readAsDataURL(file);
  }, [onFocus, submitQrImageToBackend]);

  const runQrAction = useCallback(async (mode, payload = '') => {
    if (!phone?.target) return;
    setQrState((prev) => ({ ...prev, scanning: true, error: '' }));
    try {
      const chosen = payload || qrState.primary?.text || '';
      const res = await apiFetch('/api/pools/remote-desktop/phone-qr', {
        method: 'POST',
        timeoutMs: 30000,
        body: JSON.stringify({
          target: phone.target,
          mode,
          qr_payload: chosen || undefined,
          image_base64: !chosen && qrState.dataUrl ? qrState.dataUrl : undefined,
          filename: qrState.filename || 'qr.png',
        }),
      });
      setQrState((prev) => ({
        ...prev,
        scanning: false,
        savedToGallery: Boolean(res?.saved_to_gallery || prev.savedToGallery),
        galleryPath: res?.gallery_path || prev.galleryPath,
        primary: res?.primary || prev.primary,
        results: Array.isArray(res?.results) && res.results.length ? res.results : prev.results,
        message: res?.message || '已执行扫码操作',
        error: '',
      }));
    } catch (err) {
      setQrState((prev) => ({ ...prev, scanning: false, error: err?.message || '执行扫码失败' }));
    }
  }, [phone?.target, qrState.dataUrl, qrState.filename, qrState.primary]);

  const handleCardPaste = useCallback((ev) => {
    const items = ev.clipboardData?.items;
    if (!items) return;
    for (let i = 0; i < items.length; i += 1) {
      const it = items[i];
      if (it && it.kind === 'file' && String(it.type || '').startsWith('image/')) {
        const file = it.getAsFile();
        if (file) {
          ev.preventDefault();
          ev.stopPropagation();
          ingestQrFile(file, false);
          return;
        }
      }
    }
  }, [ingestQrFile]);

  const handleCardDragEnter = useCallback((ev) => {
    if (!Array.from(ev.dataTransfer?.types || []).includes('Files')) return;
    ev.preventDefault();
    ev.stopPropagation();
    dragCounterRef.current += 1;
    setDragOverQr(true);
  }, []);

  const handleCardDragOver = useCallback((ev) => {
    if (!Array.from(ev.dataTransfer?.types || []).includes('Files')) return;
    ev.preventDefault();
    ev.stopPropagation();
    if (!dragOverQr) setDragOverQr(true);
  }, [dragOverQr]);

  const handleCardDragLeave = useCallback((ev) => {
    if (!Array.from(ev.dataTransfer?.types || []).includes('Files')) return;
    ev.preventDefault();
    ev.stopPropagation();
    dragCounterRef.current = Math.max(0, dragCounterRef.current - 1);
    if (dragCounterRef.current === 0) setDragOverQr(false);
  }, []);

  const handleCardDrop = useCallback((ev) => {
    ev.preventDefault();
    ev.stopPropagation();
    dragCounterRef.current = 0;
    setDragOverQr(false);
    const files = Array.from(ev.dataTransfer?.files || []);
    const imgFile = files.find((f) => String(f.type || '').startsWith('image/'));
    if (imgFile) {
      ingestQrFile(imgFile, false);
    }
  }, [ingestQrFile]);

  useEffect(() => {
    if (!isFocusedActive && sheet !== 'qr') return undefined;
    const onWinPaste = (ev) => {
      handleCardPaste(ev);
    };
    window.addEventListener('paste', onWinPaste);
    return () => window.removeEventListener('paste', onWinPaste);
  }, [handleCardPaste, isFocusedActive, sheet]);

  const sendKey = (key) => {
    onFocus?.();
    viewerApiRef.current?.sendEvent({ type: 'key', key });
    viewerApiRef.current?.focusIme();
  };

  const toggleTab = (tabId, ev) => {
    if (ev) ev.stopPropagation();
    onFocus?.();
    if (tabId === 'screen') {
      setSheet(null);
      viewerApiRef.current?.focusIme();
    } else {
      setSheet((cur) => (cur === tabId ? null : tabId));
    }
  };

  const toggleInputBar = (ev) => {
    if (ev) ev.stopPropagation();
    onFocus?.();
    setShowInputBar((prev) => {
      const next = !prev;
      if (next) {
        setSheet(null);
        setTimeout(() => inputBarRef.current?.focus(), 20);
      }
      return next;
    });
  };

  const handleSubmitInput = (ev) => {
    ev.preventDefault();
    ev.stopPropagation();
    if (!inputText) return;
    viewerApiRef.current?.sendText(inputText, enterAfterSend, 'paste_text');
    setInputText('');
    setTimeout(() => viewerApiRef.current?.focusIme(), 30);
  };

  const handleRefresh = (ev) => {
    if (ev) ev.stopPropagation();
    viewerApiRef.current?.refresh();
    onRefreshMeta?.();
  };

  const isFocusedActive = focused || viewerStatus.focused;
  const isEmulator = phone.kind === 'emulator';
  const isPhysical = phone.kind === 'physical';
  const memUsed = Number(phone.memUsedMb || 0);
  const memLimit = Number(phone.memLimitMb || (isEmulator ? 2048 : 1536));
  const memPct = memLimit > 0 ? Math.min(100, Math.round((memUsed / memLimit) * 100)) : 0;
  const snapshots = Array.isArray(phone.snapshots) ? phone.snapshots : [];
  const components = Array.isArray(phone.components) ? phone.components : [];
  const liveRes = viewerStatus.meta?.device_width && viewerStatus.meta?.device_height
    ? `${viewerStatus.meta.device_width} × ${viewerStatus.meta.device_height}`
    : (phone.resolution || '-');

  const statusLabel = !phone.online
    ? (phone.paused ? '已冻结' : '离线')
    : viewerStatus.connState === 'connected'
      ? (viewerStatus.fps > 0 ? `实时 ${viewerStatus.fps}fps` : (viewerStatus.hasFrame ? '实时 · 静止' : '连接中'))
      : viewerStatus.snapshotMode
        ? '快照保底'
        : '连接中';

  // Keep a SINGLE JSX tree so toggling fullscreen NEVER unmounts/reconnects RemoteDesktopViewer!
  const outerCls = fullscreen
    ? 'fixed inset-0 z-50 flex flex-col items-center justify-center bg-[#03060d]/95 p-3 backdrop-blur-md sm:p-5'
    : `${layoutMode === 'single' ? 'w-full max-w-[380px]' : 'w-[304px]'} shrink-0 flex flex-col gap-2 cursor-pointer transition`;

  const bezelCls = fullscreen
    ? 'flex h-[calc(100vh-76px)] max-h-[960px] aspect-[9/17.4] max-w-[94vw] flex-col rounded-[42px] border-2 border-cyan-400/70 bg-gradient-to-b from-slate-700/80 via-slate-900 to-slate-950 p-[10px] shadow-[0_24px_80px_rgba(0,0,0,0.8)]'
    : `rounded-[40px] border-2 p-[9px] shadow-2xl transition ${
        isFocusedActive
          ? 'border-cyan-400/85 shadow-[0_0_0_1px_rgba(34,211,238,0.25),0_18px_40px_rgba(0,0,0,0.55)]'
          : 'border-slate-700/80 hover:border-slate-600'
      } bg-gradient-to-b from-slate-700/60 via-slate-900 to-slate-950`;

  const screenBoxHeightCls = fullscreen
    ? 'flex-1 min-h-0'
    : (layoutMode === 'single' ? 'h-[650px]' : 'h-[584px]');

  return (
    <div
      tabIndex={0}
      className={`${outerCls} outline-none`}
      onPaste={handleCardPaste}
      onDragEnter={handleCardDragEnter}
      onDragOver={handleCardDragOver}
      onDragLeave={handleCardDragLeave}
      onDrop={handleCardDrop}
      onClick={() => {
        onFocus?.();
      }}
    >
      <input
        ref={qrFileInputRef}
        type="file"
        accept="image/*"
        className="hidden"
        onChange={(ev) => {
          const f = ev.target.files?.[0];
          if (f) ingestQrFile(f, false);
          ev.target.value = '';
        }}
      />
      {/* Top owner / fullscreen bar (prevents ambiguity across multiple phones) */}
      <div className={`flex items-center justify-between gap-2 px-1.5 text-xs ${fullscreen ? 'mb-2.5 w-full max-w-[540px]' : ''}`}>
        <div className="flex min-w-0 items-center gap-1.5">
          <span
            className={`h-2 w-2 shrink-0 rounded-full ${
              phone.online
                ? 'bg-emerald-400 shadow-[0_0_8px_rgba(52,211,153,0.8)]'
                : (phone.paused ? 'bg-amber-400' : 'bg-slate-500')
            }`}
          />
          <span className="truncate font-semibold text-slate-100" title={phone.name}>
            {phone.name}
          </span>
          {phone.proxyPort ? (
            <span className="hidden shrink-0 rounded bg-slate-900/90 px-1.5 py-0.5 font-mono text-[10px] text-slate-400 sm:inline">
              :{phone.proxyPort}
            </span>
          ) : null}
        </div>
        <div className="flex shrink-0 items-center gap-1.5">
          <button
            type="button"
            onClick={(ev) => {
              ev.stopPropagation();
              onFocus?.();
              viewerApiRef.current?.focusIme();
            }}
            className={`rounded-full px-2 py-0.5 text-[10px] font-medium transition ${
              isFocusedActive
                ? 'bg-cyan-500 text-slate-950'
                : 'border border-slate-700 bg-slate-900/90 text-slate-300 hover:border-cyan-500/50'
            }`}
            title="点击此手机即可用电脑鼠标与键盘直接操控"
          >
            {isFocusedActive ? '⌨ 键鼠已接管' : '点击接管'}
          </button>
          <button
            type="button"
            onClick={(ev) => {
              ev.stopPropagation();
              onFocus?.();
              setFullscreen((v) => !v);
            }}
            className="inline-flex items-center gap-1 rounded-full border border-slate-700 bg-slate-900/90 px-2 py-0.5 text-[10px] font-medium text-slate-200 transition hover:border-cyan-400/70 hover:text-cyan-100"
            title={fullscreen ? '退出全屏 (Esc)' : '全屏操作此手机'}
          >
            {fullscreen ? <Minimize2 className="h-3 w-3" /> : <Maximize2 className="h-3 w-3" />}
            <span>{fullscreen ? '退出全屏' : '全屏'}</span>
          </button>
        </div>
      </div>

      {/* iPhone Titanium Bezel */}
      <div className={bezelCls}>
        <div className={`flex flex-col overflow-hidden rounded-[31px] bg-[#05080f] ${screenBoxHeightCls}`}>
          {/* Dynamic Island Status Bar */}
          <div className="flex shrink-0 items-center justify-between bg-[#070c16] px-4 pb-1.5 pt-2.5 font-mono text-[10px] text-slate-300">
            <span className={`inline-flex items-center gap-1 ${phone.online ? 'text-emerald-300' : 'text-slate-400'}`}>
              <span className={`h-1.5 w-1.5 rounded-full ${phone.online ? 'bg-emerald-400' : 'bg-slate-600'}`} />
              {statusLabel}
            </span>
            <div className="flex h-4 w-[74px] items-center justify-center rounded-full border border-slate-800 bg-black">
              <span className={`h-1.5 w-1.5 rounded-full transition ${isFocusedActive ? 'bg-cyan-400 shadow-[0_0_6px_rgba(34,211,238,0.9)]' : 'bg-slate-700'}`} />
            </div>
            <div className="flex items-center gap-1.5">
              <button
                type="button"
                onClick={handleRefresh}
                title="刷新画面与状态"
                className="rounded p-0.5 text-slate-400 transition hover:bg-white/10 hover:text-white"
              >
                <RefreshCw className="h-3 w-3" />
              </button>
              <button
                type="button"
                onClick={(ev) => {
                  ev.stopPropagation();
                  onFocus?.();
                  setFullscreen((v) => !v);
                }}
                title={fullscreen ? '退出全屏 (Esc)' : '全屏操作'}
                className="rounded p-0.5 text-slate-400 transition hover:bg-white/10 hover:text-cyan-200"
              >
                {fullscreen ? <Minimize2 className="h-3 w-3" /> : <Maximize2 className="h-3 w-3" />}
              </button>
            </div>
          </div>

          {/* LIVE SCREEN AREA (never unmounted or replaced by tab switch!) */}
          <div
            className="relative min-h-0 flex-1 overflow-hidden bg-black"
            onClick={(ev) => {
              ev.stopPropagation();
              onFocus?.();
              if (sheet) {
                setSheet(null);
              }
              viewerApiRef.current?.focusIme();
            }}
          >
            {phone.online ? (
              <RemoteDesktopViewer
                embedMode="phone"
                target={phone.target}
                active={isActive && phone.online}
                defaultPreset="fast"
                onApiReady={handleApiReady}
                onStatusChange={handleStatusChange}
              />
            ) : (
              <div className="flex h-full flex-col items-center justify-center gap-3 bg-gradient-to-b from-[#0b1222] to-[#05080f] p-5 text-center">
                <div className="flex h-12 w-12 items-center justify-center rounded-2xl border border-slate-700/80 bg-slate-900/90 text-slate-400">
                  <Smartphone className="h-6 w-6" />
                </div>
                <div className="space-y-1">
                  <div className="text-xs font-semibold text-slate-200">
                    {phone.paused ? '容器已冻结省内存' : '当前手机未启动 (0MB 内存)'}
                  </div>
                  <div className="font-mono text-[10px] text-slate-500">{phone.serial || phone.target}</div>
                </div>
                {isEmulator && onStartPhone && (
                  <button
                    type="button"
                    disabled={Boolean(mobileBusy)}
                    onClick={(ev) => {
                      ev.stopPropagation();
                      onStartPhone();
                    }}
                    className="inline-flex items-center gap-1.5 rounded-full bg-cyan-500 px-4 py-1.5 text-xs font-semibold text-slate-950 transition hover:bg-cyan-400 disabled:opacity-50"
                  >
                    {mobileBusy === 'launch' ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Play className="h-3.5 w-3.5" />}
                    {mobileBusy === 'launch' ? '启动中...' : '启动极简手机'}
                  </button>
                )}
              </div>
            )}

            {/* Floating 1-Line Text / URL Input Bar (keeps >85% of live screen visible!) */}
            {showInputBar && !sheet && phone.online && (
              <form
                onClick={(ev) => ev.stopPropagation()}
                onSubmit={handleSubmitInput}
                className="absolute inset-x-2 bottom-2 z-10 flex items-center gap-1 rounded-xl border border-cyan-400/45 bg-[#0b1222]/92 px-2 py-1.5 shadow-xl backdrop-blur-md"
              >
                <div className="relative flex min-w-0 flex-1 items-center">
                  <input
                    ref={inputBarRef}
                    type={maskInput ? 'password' : 'text'}
                    value={inputText}
                    onChange={(e) => setInputText(e.target.value)}
                    onKeyDown={(e) => e.stopPropagation()}
                    placeholder={isPhysical ? '中英文/粘贴直输手机...' : '输入英文/URL 发送到手机...'}
                    className="min-w-0 flex-1 bg-transparent pr-5 font-mono text-[11px] text-white placeholder-slate-400 outline-none"
                  />
                  <button
                    type="button"
                    onClick={() => setMaskInput((v) => !v)}
                    className="absolute right-0 text-slate-400 hover:text-slate-200"
                    title={maskInput ? '显示内容' : '隐藏密码'}
                  >
                    {maskInput ? <EyeOff className="h-3 w-3" /> : <Eye className="h-3 w-3" />}
                  </button>
                </div>
                <label className="flex shrink-0 cursor-pointer items-center gap-0.5 text-[9.5px] text-slate-300" title="发送后自动回车">
                  <input
                    type="checkbox"
                    checked={enterAfterSend}
                    onChange={(e) => setEnterAfterSend(e.target.checked)}
                    className="h-3 w-3 accent-cyan-400"
                  />
                  ↵
                </label>
                <button
                  type="submit"
                  className="inline-flex shrink-0 items-center gap-0.5 rounded-lg bg-cyan-400 px-2 py-1 text-[10px] font-semibold text-slate-950 hover:bg-cyan-300"
                >
                  <Send className="h-2.5 w-2.5" /> 发送
                </button>
              </form>
            )}

            {dragOverQr && (
              <div className="pointer-events-none absolute inset-0 z-30 flex flex-col items-center justify-center gap-2 rounded-[26px] border-2 border-dashed border-cyan-400 bg-cyan-950/85 p-4 text-center backdrop-blur-sm">
                <QrCode className="h-10 w-10 text-cyan-300" />
                <div className="text-xs font-bold text-cyan-100">松开图片即可发送到此手机</div>
                <div className="text-[10.5px] text-cyan-200/80">自动存入相册并识别二维码，一键自动扫码</div>
              </div>
            )}

            {/* Translucent Half-Height iOS Bottom Sheet (upper ~42% live screen stays visible!) */}
            {sheet && (
              <div
                onClick={(ev) => ev.stopPropagation()}
                className={`absolute inset-x-0 bottom-0 z-20 flex ${sheet === 'qr' ? 'max-h-[76%]' : 'max-h-[58%]'} flex-col rounded-t-[24px] border-t border-white/15 bg-[#0b1222]/95 shadow-2xl backdrop-blur-xl`}
              >
                <button
                  type="button"
                  onClick={() => setSheet(null)}
                  title="点击收起面板，查看完整屏幕"
                  className="flex w-full shrink-0 justify-center pb-1.5 pt-2"
                >
                  <span className="h-1 w-10 rounded-full bg-white/30" />
                </button>

                <div className="flex-1 space-y-2.5 overflow-y-auto px-3 pb-3 text-[11px] text-slate-100">
                  {sheet === 'qr' ? (
                    <>
                      <div className="flex items-center justify-between gap-2">
                        <div className="flex min-w-0 items-center gap-1.5">
                          <QrCode className="h-4 w-4 shrink-0 text-cyan-300" />
                          <div className="min-w-0">
                            <div className="truncate text-xs font-semibold text-white">图片扫码 · {phone.name}</div>
                            <div className="truncate text-[9.5px] text-slate-400">支持拖拽图片 / Ctrl+V 粘贴 / 选择文件</div>
                          </div>
                        </div>
                        <button
                          type="button"
                          onClick={() => setSheet(null)}
                          className="shrink-0 rounded-full bg-white/10 px-2.5 py-0.5 text-[10.5px] font-medium text-cyan-200 hover:bg-white/20"
                        >
                          收起
                        </button>
                      </div>

                      {!qrState.dataUrl ? (
                        <button
                          type="button"
                          onClick={() => qrFileInputRef.current?.click()}
                          className="flex w-full flex-col items-center justify-center gap-1.5 rounded-xl border border-dashed border-cyan-500/45 bg-cyan-950/20 px-3 py-5 text-center transition hover:bg-cyan-950/35"
                        >
                          <Upload className="h-5 w-5 text-cyan-300" />
                          <span className="text-[11px] font-semibold text-cyan-100">拖入 / Ctrl+V 粘贴 / 点击选二维码图</span>
                          <span className="text-[9.5px] text-slate-400">自动存手机相册并解析，支持网址 / App深链 / 2FA / 文本</span>
                        </button>
                      ) : (
                        <div className="space-y-2">
                          <div className="flex items-start gap-2.5 rounded-xl border border-slate-700/80 bg-black/45 p-2">
                            <img
                              src={qrState.dataUrl}
                              alt="QR"
                              className="h-16 w-16 shrink-0 rounded-lg border border-slate-700 bg-white object-contain"
                            />
                            <div className="min-w-0 flex-1 space-y-1">
                              <div className="flex flex-wrap items-center gap-1">
                                {qrState.busy ? (
                                  <span className="inline-flex items-center gap-1 text-[10px] text-cyan-300">
                                    <Loader2 className="h-3 w-3 animate-spin" /> 识别推送中...
                                  </span>
                                ) : qrState.primary ? (
                                  <span className="rounded bg-emerald-500/20 px-1.5 py-0.5 text-[9.5px] font-semibold text-emerald-300">
                                    ✓ {qrState.primary.kind_label}
                                  </span>
                                ) : (
                                  <span className="rounded bg-amber-500/20 px-1.5 py-0.5 text-[9.5px] text-amber-200">
                                    未检出二维码
                                  </span>
                                )}
                                {qrState.savedToGallery && (
                                  <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[9.5px] text-slate-300">
                                    已存相册
                                  </span>
                                )}
                              </div>
                              {qrState.primary && (
                                <div className="line-clamp-2 break-all font-mono text-[10px] text-slate-200" title={qrState.primary.display}>
                                  {qrState.primary.display}
                                </div>
                              )}
                              <div className="flex items-center gap-2 text-[9.5px]">
                                <button
                                  type="button"
                                  onClick={() => qrFileInputRef.current?.click()}
                                  className="text-cyan-400 hover:underline"
                                >
                                  换一张图
                                </button>
                                <button
                                  type="button"
                                  onClick={() => setQrState({ busy: false, scanning: false, dataUrl: '', filename: '', results: [], primary: null, savedToGallery: false, galleryPath: '', message: '', error: '' })}
                                  className="text-slate-400 hover:text-slate-200"
                                >
                                  清空
                                </button>
                              </div>
                            </div>
                          </div>

                          {qrState.message && (
                            <div className="rounded-lg border border-cyan-500/30 bg-cyan-500/10 px-2.5 py-1.5 text-[10px] leading-snug text-cyan-100">
                              {qrState.message}
                            </div>
                          )}
                          {qrState.error && (
                            <div className="rounded-lg border border-rose-500/40 bg-rose-500/15 px-2.5 py-1.5 text-[10px] text-rose-200">
                              {qrState.error}
                            </div>
                          )}

                          <div className="grid grid-cols-2 gap-1.5">
                            <button
                              type="button"
                              disabled={qrState.busy || qrState.scanning || !phone.online}
                              onClick={() => runQrAction('auto')}
                              className="col-span-2 inline-flex items-center justify-center gap-1.5 rounded-xl bg-cyan-500 px-3 py-2 text-[11px] font-bold text-slate-950 transition hover:bg-cyan-400 disabled:opacity-50"
                            >
                              {qrState.scanning ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <QrCode className="h-3.5 w-3.5" />}
                              {qrState.scanning ? '正在自动扫码...' : (qrState.primary ? '一键自动扫码打开' : '重新识别并存相册')}
                            </button>
                            <button
                              type="button"
                              disabled={qrState.busy || qrState.scanning || !qrState.primary?.text}
                              onClick={() => runQrAction('type_text')}
                              className="inline-flex items-center justify-center gap-1 rounded-xl border border-slate-700 bg-slate-900/90 px-2 py-1.5 text-[10.5px] font-medium text-slate-200 hover:bg-slate-800 disabled:opacity-40"
                            >
                              <Keyboard className="h-3 w-3" /> 填入输入框
                            </button>
                            <button
                              type="button"
                              disabled={qrState.busy || qrState.scanning || !phone.online}
                              onClick={() => runQrAction('save_gallery')}
                              className="inline-flex items-center justify-center gap-1 rounded-xl border border-slate-700 bg-slate-900/90 px-2 py-1.5 text-[10.5px] font-medium text-slate-200 hover:bg-slate-800 disabled:opacity-40"
                            >
                              <ImageIcon className="h-3 w-3" /> 仅存相册
                            </button>
                          </div>
                        </div>
                      )}
                    </>
                  ) : sheet === 'seal' ? (
                    <>
                      <div className="flex items-center justify-between gap-2">
                        <div className="min-w-0">
                          <div className="truncate text-xs font-semibold text-white">固化 · {phone.name}</div>
                          <div className="truncate font-mono text-[10px] text-slate-400">
                            {phone.serial || phone.target}
                            {phone.proxyPort ? ` · :${phone.proxyPort}` : ''}
                          </div>
                        </div>
                        <button
                          type="button"
                          onClick={() => setSheet(null)}
                          className="shrink-0 rounded-full bg-white/10 px-2.5 py-0.5 text-[10.5px] font-medium text-cyan-200 hover:bg-white/20"
                        >
                          完成
                        </button>
                      </div>

                      {isEmulator && (
                        <>
                          <div className="grid grid-cols-2 gap-1.5">
                            <button
                              type="button"
                              disabled={!phone.online || Boolean(mobileBusy)}
                              onClick={() => onCaptureSeal?.()}
                              className="inline-flex items-center justify-center gap-1 rounded-xl bg-amber-400 py-2 text-[11px] font-semibold text-slate-950 transition hover:bg-amber-300 disabled:opacity-50"
                            >
                              {mobileBusy === 'capture' ? <Loader2 className="h-3 w-3 animate-spin" /> : <Save className="h-3 w-3" />}
                              固化此手机
                            </button>
                            <button
                              type="button"
                              disabled={!phone.online || Boolean(mobileBusy)}
                              onClick={() => onLaunchApp?.('add_google_account')}
                              className="inline-flex items-center justify-center gap-1 rounded-xl border border-white/10 bg-white/10 py-2 text-[11px] font-semibold text-slate-100 transition hover:bg-white/15 disabled:opacity-50"
                            >
                              <UserPlus className="h-3 w-3" /> 加 Google 号
                            </button>
                          </div>

                          <div className="space-y-1.5">
                            <div className="text-[10px] text-slate-400">
                              本机快照 ({snapshots.length}) · 点切换后可直接在上方屏幕看到变化
                            </div>
                            {snapshots.length === 0 ? (
                              <div className="rounded-xl border border-white/10 bg-black/30 px-3 py-2 text-center text-[10.5px] text-slate-400">
                                暂无已固化快照，登录完成后点上方「固化此手机」
                              </div>
                            ) : (
                              snapshots.map((sv) => (
                                <div
                                  key={sv.key}
                                  className={`flex items-center justify-between gap-2 rounded-xl border px-2.5 py-2 ${
                                    sv.active ? 'border-emerald-500/50 bg-emerald-950/35' : 'border-white/10 bg-black/35'
                                  }`}
                                >
                                  <div className="min-w-0">
                                    <div className="truncate font-mono text-[10.5px] font-semibold text-white">{sv.label}</div>
                                    <div className="font-mono text-[9.5px] text-slate-400">
                                      :{sv.proxyPort || 7890} · {sv.cookieCount || 0} Cookie
                                    </div>
                                  </div>
                                  {sv.active ? (
                                    <span className="shrink-0 text-[10px] font-medium text-emerald-400">● 当前</span>
                                  ) : (
                                    <button
                                      type="button"
                                      disabled={Boolean(mobileBusy)}
                                      onClick={() => onRestoreSnapshot?.(sv.key)}
                                      className="shrink-0 rounded-md bg-cyan-500 px-2 py-0.5 text-[10px] font-semibold text-slate-950 hover:bg-cyan-400 disabled:opacity-50"
                                    >
                                      {mobileBusy === `restore:${sv.key}` ? '切换中' : '切换'}
                                    </button>
                                  )}
                                </div>
                              ))
                            )}
                          </div>
                        </>
                      )}

                      {!isEmulator && isPhysical && (
                        <div className="space-y-2">
                          <div className="rounded-xl border border-white/10 bg-black/35 px-3 py-2 text-[10.5px] text-slate-300">
                            个人真机直连投屏（{viewerStatus.streamBackend || 'adb'}）。快捷系统键：
                          </div>
                          <div className="grid grid-cols-2 gap-1.5">
                            <button type="button" onClick={() => sendKey('Notifications')} className="rounded-xl border border-white/10 bg-white/10 py-1.5 text-[10.5px] hover:bg-white/15">下拉通知栏</button>
                            <button type="button" onClick={() => sendKey('Rotate')} className="inline-flex items-center justify-center gap-1 rounded-xl border border-white/10 bg-white/10 py-1.5 text-[10.5px] hover:bg-white/15"><RotateCw className="h-3 w-3" /> 旋转屏幕</button>
                            <button type="button" onClick={() => sendKey('ScreenOff')} className="rounded-xl border border-white/10 bg-white/10 py-1.5 text-[10.5px] hover:bg-white/15">息屏省电</button>
                            <button type="button" onClick={() => sendKey('Wake')} className="inline-flex items-center justify-center gap-1 rounded-xl border border-white/10 bg-white/10 py-1.5 text-[10.5px] hover:bg-white/15"><Sun className="h-3 w-3" /> 唤醒屏幕</button>
                          </div>
                        </div>
                      )}

                      {!isEmulator && !isPhysical && (
                        <div className="space-y-1.5 rounded-xl border border-emerald-500/35 bg-emerald-950/25 p-3">
                          <div className="text-[11px] font-semibold text-emerald-200">独立容器隔离态（自动持久化）</div>
                          <div className="text-[10.5px] text-slate-300">
                            该社媒手机使用独立数据卷与专属网络命名空间，账号登录态自动落盘，无需手动固化。
                          </div>
                          {phone.handle ? (
                            <div className="font-mono text-[10px] text-emerald-300">账号: {phone.handle}</div>
                          ) : null}
                        </div>
                      )}
                    </>
                  ) : (
                    <>
                      <div className="flex items-center justify-between gap-2">
                        <div className="min-w-0">
                          <div className="truncate text-xs font-semibold text-white">关于本机 · {phone.name}</div>
                          <div className="truncate text-[10px] text-slate-400">{phone.model || phone.subtitle || '-'}</div>
                        </div>
                        <button
                          type="button"
                          onClick={() => setSheet(null)}
                          className="shrink-0 rounded-full bg-white/10 px-2.5 py-0.5 text-[10.5px] font-medium text-cyan-200 hover:bg-white/20"
                        >
                          完成
                        </button>
                      </div>

                      <div className="divide-y divide-white/10 overflow-hidden rounded-xl border border-white/10 bg-black/35 text-[10.5px]">
                        <div className="flex justify-between gap-2 px-2.5 py-1.5"><span className="text-slate-400">设备名称</span><span className="truncate font-medium text-white">{phone.name}</span></div>
                        <div className="flex justify-between gap-2 px-2.5 py-1.5"><span className="text-slate-400">ADB 序列号</span><span className="font-mono text-cyan-200">{phone.serial || '-'}</span></div>
                        <div className="flex justify-between gap-2 px-2.5 py-1.5"><span className="text-slate-400">分辨率</span><span className="font-mono text-white">{liveRes}</span></div>
                        {phone.proxyPort ? (
                          <div className="flex justify-between gap-2 px-2.5 py-1.5"><span className="text-slate-400">代理端口</span><span className="font-mono text-emerald-300">:{phone.proxyPort}</span></div>
                        ) : null}
                      </div>

                      {memUsed > 0 && (
                        <div className="space-y-1 rounded-xl border border-white/10 bg-black/35 p-2.5 text-[10.5px]">
                          <div className="flex justify-between"><span className="text-slate-400">内存占用</span><span className="font-mono text-white">{memUsed} / {memLimit} MB</span></div>
                          <div className="h-1.5 overflow-hidden rounded-full bg-slate-800">
                            <div className="h-full rounded-full bg-cyan-400" style={{ width: `${memPct}%` }} />
                          </div>
                        </div>
                      )}

                      {phone.online && (
                        <div className="space-y-1.5 rounded-xl border border-white/10 bg-black/35 p-2.5">
                          <div className="text-[10px] text-slate-400">推流画质（仅本机）</div>
                          <div className="grid grid-cols-3 gap-1 rounded-lg bg-slate-950/90 p-0.5 text-[10.5px]">
                            {[
                              { id: 'fast', label: '极速' },
                              { id: 'balanced', label: '均衡' },
                              { id: 'hd', label: '原画' },
                            ].map((q) => (
                              <button
                                key={q.id}
                                type="button"
                                onClick={() => viewerApiRef.current?.setQuality(q.id)}
                                className={`rounded-md py-1 transition ${
                                  viewerStatus.presetKey === q.id
                                    ? 'bg-slate-700 font-semibold text-white'
                                    : 'text-slate-400 hover:text-slate-200'
                                }`}
                              >
                                {q.label}
                              </button>
                            ))}
                          </div>
                        </div>
                      )}

                      {components.length > 0 && (
                        <div className="flex flex-wrap gap-1.5 text-[10px]">
                          {components.map((c) => (
                            <span
                              key={c.k}
                              className={`rounded-full border px-2 py-0.5 ${
                                c.ok === false
                                  ? 'border-amber-500/35 bg-amber-950/35 text-amber-200'
                                  : 'border-emerald-500/25 bg-emerald-950/35 text-emerald-300'
                              }`}
                            >
                              {c.k} · {c.v}
                            </span>
                          ))}
                        </div>
                      )}

                      {isEmulator && phone.online && onStopPhone && (
                        <button
                          type="button"
                          disabled={Boolean(mobileBusy)}
                          onClick={() => onStopPhone()}
                          className="inline-flex w-full items-center justify-center gap-1.5 rounded-xl border border-rose-500/40 bg-rose-950/35 py-1.5 text-[11px] font-semibold text-rose-200 transition hover:bg-rose-950/55 disabled:opacity-50"
                        >
                          <Power className="h-3.5 w-3.5" />
                          {mobileBusy === 'stop' ? '停机固化中...' : '停机省内存'}
                        </button>
                      )}
                    </>
                  )}
                </div>
              </div>
            )}
          </div>

          {/* Always-Visible Slim Quick-Control Dock (ZERO page switch!) */}
          <div
            onClick={(ev) => ev.stopPropagation()}
            className={`grid shrink-0 ${isEmulator ? 'grid-cols-6' : 'grid-cols-5'} gap-0.5 border-t border-slate-800/80 bg-[#080e1a] px-1.5 py-1 text-[10px] text-slate-300`}
          >
            <button type="button" onClick={() => sendKey('Back')} title="返回 (Back)" className="flex items-center justify-center rounded-md py-1 transition hover:bg-white/10">◀</button>
            <button type="button" onClick={() => sendKey('Home')} title="主页 (Home)" className="flex items-center justify-center rounded-md py-1 transition hover:bg-white/10">●</button>
            <button type="button" onClick={() => sendKey('AppSwitch')} title="多任务 (AppSwitch)" className="flex items-center justify-center rounded-md py-1 transition hover:bg-white/10">▢</button>
            <button
              type="button"
              onClick={toggleInputBar}
              title="切换底部悬浮单行文字/URL输入条"
              className={`flex items-center justify-center rounded-md py-1 transition ${
                showInputBar ? 'bg-cyan-500/20 text-cyan-300 ring-1 ring-cyan-400/40' : 'hover:bg-white/10'
              }`}
            >
              <Keyboard className="h-3.5 w-3.5" />
            </button>
            {isEmulator && (
              <button
                type="button"
                disabled={!phone.online || Boolean(mobileBusy)}
                onClick={() => onLaunchApp?.('gmail')}
                title="打开 Gmail"
                className="flex items-center justify-center rounded-md py-1 transition hover:bg-white/10 disabled:opacity-40"
              >
                <Mail className="h-3.5 w-3.5" />
              </button>
            )}
            <button
              type="button"
              onClick={() => sendKey('Wake')}
              title="唤醒屏幕"
              className="flex items-center justify-center rounded-md py-1 transition hover:bg-white/10"
            >
              <Sun className="h-3.5 w-3.5" />
            </button>
          </div>

          {/* Clean 3-Item iOS Bottom Tab Bar (NO full-page 操控 tab!) */}
          <nav
            onClick={(ev) => ev.stopPropagation()}
            className="grid shrink-0 grid-cols-4 border-t border-slate-800/90 bg-[#0b1120]/95 px-2 pb-2 pt-1.5 text-[10.5px]"
          >
            {[
              { id: 'screen', icon: Smartphone, label: '屏幕', active: !sheet },
              { id: 'qr', icon: QrCode, label: '扫码', active: sheet === 'qr' },
              { id: 'seal', icon: Save, label: '固化', active: sheet === 'seal' },
              { id: 'about', icon: Info, label: '本机', active: sheet === 'about' },
            ].map((t) => {
              const Icon = t.icon;
              return (
                <button
                  key={t.id}
                  type="button"
                  onClick={(ev) => toggleTab(t.id, ev)}
                  className={`flex flex-col items-center gap-0.5 rounded-lg py-0.5 transition ${
                    t.active ? 'font-semibold text-cyan-300' : 'text-slate-400 hover:text-slate-200'
                  }`}
                >
                  <Icon className="h-3.5 w-3.5" />
                  <span>{t.label}</span>
                </button>
              );
            })}
          </nav>
        </div>
      </div>
    </div>
  );
}
