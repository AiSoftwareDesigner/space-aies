import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Columns2, ExternalLink, Globe, Laptop, Monitor,
  Play, Power, RefreshCw, RotateCw, Server, Terminal, X, Zap,
} from "lucide-react";
import { apiFetch } from "../api";
import BotAvatar from "./BotAvatar";
import RemoteDesktopViewer from "./RemoteDesktopViewer";
import { ActionBtn } from "./UiPrimitives";

const BOT_ID_ALIASES = {
  agy: "antigravity",
  antigravity: "antigravity",
  cursor: "cursor",
  workbuddy: "workbuddy",
  wb: "workbuddy",
  claude: "claude",
  "claude-code": "claude",
  chatgpt: "chatgpt",
  codex: "chatgpt",
  "chatgpt-codex-new": "chatgpt-codex-new",
  gemini: "geminiweb",
  "gemini-web": "geminiweb",
  geminiweb: "geminiweb",
  "chatgpt-web": "chatgptweb",
  chatgptweb: "chatgptweb",
  deepseek: "deepseekweb",
  "deepseek-web": "deepseekweb",
  deepseekweb: "deepseekweb",
  google: "googleweb",
  "google-web": "googleweb",
  googleweb: "googleweb",
  grok: "grokbot",
  grokbot: "grokbot",
};

export function normalizeDesktopBotId(raw) {
  const k = String(raw || "").trim().toLowerCase();
  if (!k) return "antigravity";
  return BOT_ID_ALIASES[k] || k.replace(/[^a-z0-9_-]+/g, "") || "antigravity";
}

const KIND_BADGE = {
  native_ide: { label: "原生桌面软件", cls: "border-cyan-500/45 bg-cyan-500/15 text-cyan-200" },
  cli_agent: { label: "图形终端 + 进程监控", cls: "border-violet-500/45 bg-violet-500/15 text-violet-200" },
  web_browser: { label: "受控浏览器工作区", cls: "border-emerald-500/45 bg-emerald-500/15 text-emerald-200" },
  physical_desktop: { label: "宿主物理桌面 :0", cls: "border-amber-500/45 bg-amber-500/15 text-amber-200" },
};

export default function BotVirtualDesktopPane({
  botId = "antigravity",
  active = true,
  workspacePath = "",
  roomMembers = [],
  onSelectBot,
  onClose,
  notify,
  fillHeight = true,
}) {
  const normBot = normalizeDesktopBotId(botId);
  const [hostChoice, setHostChoice] = useState("auto"); // auto | thinkbook | leishen
  const [surface, setSurface] = useState("isolated"); // isolated | live | split | display0
  const [pickedRawBrowser, setPickedRawBrowser] = useState("");
  const [catalog, setCatalog] = useState(null);
  const [busyAction, setBusyAction] = useState("");
  const [customUrl, setCustomUrl] = useState("");
  const autoWokenRef = useRef({});

  const fetchCatalog = useCallback(async () => {
    try {
      const res = await apiFetch("/api/bot-desktops", { timeoutMs: 6500 });
      if (res?.ok) setCatalog(res);
    } catch {
      // ignore transient poll jitter
    }
  }, []);

  useEffect(() => {
    if (!active) return undefined;
    fetchCatalog();
    const timer = setInterval(fetchCatalog, 4800);
    return () => clearInterval(timer);
  }, [active, fetchCatalog]);

  const tbReachable = Boolean(catalog?.hosts?.thinkbook?.reachable);
  const recommendedHost = useMemo(() => {
    const rec = catalog?.recommended_hosts?.[normBot];
    if (rec === "thinkbook" && !tbReachable) return "leishen";
    if (rec) return rec;
    return ["antigravity", "cursor", "workbuddy"].includes(normBot) && tbReachable ? "thinkbook" : "leishen";
  }, [catalog, normBot, tbReachable]);

  const effectiveHost = useMemo(() => {
    if (hostChoice === "thinkbook") return "thinkbook";
    if (hostChoice === "leishen") return "leishen";
    return recommendedHost;
  }, [hostChoice, recommendedHost]);

  const hostBotMap = useMemo(() => {
    const out = { leishen: {}, thinkbook: {} };
    for (const hid of ["leishen", "thinkbook"]) {
      const list = catalog?.hosts?.[hid]?.bots || [];
      for (const b of list) {
        if (b?.bot_id) out[hid][b.bot_id] = b;
      }
    }
    return out;
  }, [catalog]);

  const botMeta = hostBotMap[effectiveHost]?.[normBot] || catalog?.specs?.[normBot] || {};
  const lsBotMeta = hostBotMap.leishen?.[normBot] || {};
  const tbBotMeta = hostBotMap.thinkbook?.[normBot] || {};

  // Prioritize desktops belonging to the selected bot at the top of the list
  const hostDesktops = useMemo(() => {
    const raw = catalog?.hosts?.[effectiveHost]?.active_desktops
      || catalog?.hosts?.[effectiveHost]?.active_browsers
      || [];
    const mine = raw.filter((d) => d.owner_bot === normBot || (d.related_bots || []).includes(normBot));
    const others = raw.filter((d) => !(d.owner_bot === normBot || (d.related_bots || []).includes(normBot)));
    return [...mine, ...others];
  }, [catalog, effectiveHost, normBot]);

  const ownBrowserDesktops = useMemo(
    () => hostDesktops.filter((d) => !d.is_managed && (d.owner_bot === normBot || (d.related_bots || []).includes(normBot))),
    [hostDesktops, normBot]
  );

  const effectiveTarget = useMemo(() => {
    if (surface === "display0") {
      return `bot:${effectiveHost}:display0`;
    }
    if (surface === "live") {
      if (pickedRawBrowser) return pickedRawBrowser;
      if (ownBrowserDesktops.length > 0) return ownBrowserDesktops[0].target;
      if (botMeta?.live_display) return `bot:${effectiveHost}:${normBot}:live`;
      if (hostDesktops.length > 0) return hostDesktops[0].target;
      return `bot:${effectiveHost}:${normBot}:isolated`;
    }
    return `bot:${effectiveHost}:${normBot}:isolated`;
  }, [surface, effectiveHost, normBot, pickedRawBrowser, ownBrowserDesktops, botMeta?.live_display, hostDesktops]);

  const runBotAction = useCallback(async (action, extra = {}) => {
    const targetForAction = extra.targetOverride || `bot:${effectiveHost}:${normBot}:isolated`;
    const isFreefall = action === "freefall_run";
    setBusyAction(action);
    try {
      const res = await apiFetch("/api/bot-desktops/action", {
        method: "POST",
        timeoutMs: isFreefall ? 65000 : 18000,
        body: JSON.stringify({
          target: targetForAction,
          host: effectiveHost,
          bot: normBot,
          action,
          workspace: workspacePath || "",
          ...extra,
        }),
      });
      if (res?.ok === false) {
        notify?.(
          isFreefall
            ? `Freefall 代点提示: ${res.error || res.summary || action}`
            : `虚拟桌面操作失败: ${res.error || action}`,
          res?.captcha_blocked ? "warning" : "error"
        );
      } else if (isFreefall) {
        notify?.(`⚡ Freefall 已完成代点: ${res?.summary || "已处理当前画面"}`, "success");
      }
      await fetchCatalog();
      return res;
    } catch (err) {
      notify?.(`虚拟桌面操作失败: ${err.message}`, "error");
      return null;
    } finally {
      setBusyAction("");
    }
  }, [effectiveHost, normBot, workspacePath, fetchCatalog, notify]);

  // Auto-wake when viewing isolated/split surface of a sleeping bot
  useEffect(() => {
    if (!active || !catalog) return;
    if (surface !== "isolated" && surface !== "split") return;
    if (effectiveHost === "thinkbook" && !tbReachable) return;
    const key = `${effectiveHost}:${normBot}`;
    const cur = hostBotMap[effectiveHost]?.[normBot];
    if (cur && !cur.ready && !autoWokenRef.current[key]) {
      autoWokenRef.current[key] = true;
      runBotAction(surface === "split" ? "open_browser_split" : "ensure");
    }
  }, [active, catalog, surface, effectiveHost, normBot, tbReachable, hostBotMap, runBotAction]);

  const handleSelectSurface = async (nextSurface) => {
    setSurface(nextSurface);
    if (nextSurface === "split") {
      await runBotAction("open_browser_split", customUrl.trim() ? { url: customUrl.trim() } : {});
    } else if (nextSurface === "isolated") {
      if (botMeta?.tile_mode === "split") {
        await runBotAction("tile_maximize");
      } else if (!botMeta?.ready) {
        await runBotAction("ensure");
      }
    } else if (nextSurface === "live" && !botMeta?.live_display && hostDesktops.length === 0) {
      await runBotAction("open_browser", customUrl.trim() ? { url: customUrl.trim() } : {});
    }
  };

  const handleOpenUrl = async (e) => {
    e?.preventDefault?.();
    const u = customUrl.trim();
    if (!u) {
      await runBotAction(surface === "split" ? "open_browser_split" : "open_browser");
      return;
    }
    const normalizedUrl = /^https?:\/\//i.test(u) ? u : `http://${u}`;
    if (surface === "split") {
      await runBotAction("open_browser_split", { url: normalizedUrl });
    } else {
      setSurface("isolated");
      await runBotAction("open_browser", { url: normalizedUrl });
    }
  };

  const kindInfo = KIND_BADGE[botMeta?.kind] || KIND_BADGE.cli_agent;

  return (
    <div className={`flex min-w-0 flex-col rounded-xl border border-cyan-500/35 bg-[#0a0f1c] p-2.5 text-xs shadow-xl ${fillHeight ? "min-h-0 lg:h-full" : ""}`}>
      {/* Top Bar: Bot Identity + Host Auto/Manual Switcher */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800/90 pb-2">
        <div className="flex min-w-0 flex-wrap items-center gap-1.5">
          <BotAvatar bot={normBot} size="sm" />
          <span className="font-mono text-xs font-bold text-cyan-200">
            {botMeta?.display_name || normBot}
          </span>
          <span className={`rounded border px-1.5 py-0.2 text-[10px] font-medium ${kindInfo.cls}`}>
            {kindInfo.label}
          </span>
          <span className="hidden truncate font-mono text-[10px] text-slate-400 xl:inline" title={botMeta?.software || ""}>
            {botMeta?.software || ""}
          </span>
          {botMeta?.ready && botMeta?.display && (
            <span className="rounded border border-emerald-500/40 bg-emerald-500/15 px-1.5 py-0.2 font-mono text-[10px] text-emerald-200">
              ● 独立屏 {botMeta.display}
            </span>
          )}
          {catalog?.freefall?.reachable && (
            <span className="rounded border border-cyan-500/40 bg-cyan-500/10 px-1.5 py-0.2 font-mono text-[10px] text-cyan-200" title="Freefall v0.5 (Skydive) 视觉自动代点引擎在线">
              ⚡ Freefall 在线
            </span>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-1">
          {/* Host Selector: Auto / ThinkBook / Leishen */}
          <div className="inline-flex items-center rounded-lg border border-slate-700/90 bg-[#060a13] p-0.5 text-[10px]">
            <button
              type="button"
              onClick={() => { setPickedRawBrowser(""); setHostChoice("auto"); }}
              title={`自动跟随当前 Bot 执行主机（当前推荐: ${recommendedHost === "thinkbook" ? "本机 ThinkBook" : "雷神 Leishen"}）`}
              className={`inline-flex items-center gap-1 rounded px-1.5 py-0.5 transition ${
                hostChoice === "auto"
                  ? "bg-cyan-500/25 font-semibold text-cyan-200"
                  : "text-slate-400 hover:text-slate-200"
              }`}
            >
              <Zap className="h-3 w-3 text-amber-300" />
              自动({recommendedHost === "thinkbook" ? "本机" : "雷神"})
            </button>
            <button
              type="button"
              onClick={() => { setPickedRawBrowser(""); setHostChoice("thinkbook"); }}
              title={tbReachable ? `本机 ThinkBook ${tbBotMeta?.activity_summary || ""}` : "ThinkBook 守护进程未连接"}
              className={`inline-flex items-center gap-1 rounded px-1.5 py-0.5 transition ${
                hostChoice === "thinkbook"
                  ? "bg-emerald-500/25 font-semibold text-emerald-200"
                  : "text-slate-400 hover:text-slate-200"
              }`}
            >
              <Laptop className="h-3 w-3" />
              本机
              {(tbBotMeta?.executing_now || tbBotMeta?.ready) && (
                <span className={`h-1.5 w-1.5 rounded-full ${tbBotMeta?.executing_now ? "bg-emerald-400 animate-pulse" : "bg-cyan-400"}`} />
              )}
            </button>
            <button
              type="button"
              onClick={() => { setPickedRawBrowser(""); setHostChoice("leishen"); }}
              title={`远程服务器 Leishen ${lsBotMeta?.activity_summary || ""}`}
              className={`inline-flex items-center gap-1 rounded px-1.5 py-0.5 transition ${
                hostChoice === "leishen"
                  ? "bg-indigo-500/25 font-semibold text-indigo-200"
                  : "text-slate-400 hover:text-slate-200"
              }`}
            >
              <Server className="h-3 w-3" />
              雷神
              {(lsBotMeta?.executing_now || lsBotMeta?.ready) && (
                <span className={`h-1.5 w-1.5 rounded-full ${lsBotMeta?.executing_now ? "bg-emerald-400 animate-pulse" : "bg-cyan-400"}`} />
              )}
            </button>
          </div>

          {onClose && (
            <button
              type="button"
              onClick={onClose}
              title="关闭虚拟桌面分屏"
              className="rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-slate-100"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          )}
        </div>
      </div>

      {/* Group Chat Room Member Quick Switcher */}
      {Array.isArray(roomMembers) && roomMembers.length > 0 && onSelectBot && (
        <div className="mt-1.5 flex flex-wrap items-center gap-1 border-b border-slate-800/75 pb-1.5">
          <span className="text-[10px] text-slate-400">群成员桌面:</span>
          {roomMembers.map((m) => {
            const nm = normalizeDesktopBotId(m);
            const isSel = nm === normBot;
            const mLs = hostBotMap.leishen?.[nm];
            const mTb = hostBotMap.thinkbook?.[nm];
            const isLive = Boolean(mLs?.ready || mTb?.ready || mLs?.live_display || mTb?.live_display);
            return (
              <button
                key={m}
                type="button"
                onClick={() => {
                  setPickedRawBrowser("");
                  onSelectBot(m);
                }}
                className={`inline-flex items-center gap-1 rounded-md border px-1.5 py-0.5 font-mono text-[10px] transition ${
                  isSel
                    ? "border-cyan-400/75 bg-cyan-500/20 font-semibold text-cyan-100"
                    : "border-slate-800 bg-[#070b14] text-slate-300 hover:border-cyan-500/45"
                }`}
              >
                <BotAvatar bot={m} size="xs" />
                <span>{m}</span>
                {isLive && <span className="h-1.5 w-1.5 rounded-full bg-emerald-400" title="桌面已就绪" />}
              </button>
            );
          })}
        </div>
      )}

      {/* Surface Tabs + Software / Browser Controls */}
      <div className="mt-1.5 flex flex-wrap items-center justify-between gap-1.5">
        <div className="flex flex-wrap items-center gap-1">
          <button
            type="button"
            onClick={() => handleSelectSurface("isolated")}
            className={`inline-flex items-center gap-1 rounded-lg border px-2 py-0.5 text-[11px] font-medium transition ${
              surface === "isolated"
                ? "border-cyan-400/70 bg-cyan-500/20 text-cyan-100"
                : "border-slate-800 bg-[#070b14] text-slate-400 hover:text-slate-200"
            }`}
            title="在独立虚拟屏幕中运行并展示该 Bot 的原生桌面软件（不抢占物理主屏幕焦点）"
          >
            <Terminal className="h-3 w-3" />
            原生软件桌面
          </button>
          <button
            type="button"
            onClick={() => handleSelectSurface("split")}
            className={`inline-flex items-center gap-1 rounded-lg border px-2 py-0.5 text-[11px] font-medium transition ${
              surface === "split"
                ? "border-emerald-400/70 bg-emerald-500/20 text-emerald-100"
                : "border-slate-800 bg-[#070b14] text-slate-400 hover:text-slate-200"
            }`}
            title="同屏双窗模式：左侧运行原生软件 / 终端，右侧并排展示伴随 Chromium 浏览器"
          >
            <Columns2 className="h-3 w-3" />
            软件+浏览器分屏
          </button>
          <button
            type="button"
            onClick={() => handleSelectSurface("live")}
            className={`inline-flex items-center gap-1 rounded-lg border px-2 py-0.5 text-[11px] font-medium transition ${
              surface === "live"
                ? "border-amber-400/70 bg-amber-500/20 text-amber-100"
                : "border-slate-800 bg-[#070b14] text-slate-400 hover:text-slate-200"
            }`}
            title="查看并切换当前主机上运行中的账号受控浏览器虚拟桌面"
          >
            <Globe className="h-3 w-3" />
            受控浏览器
            {hostDesktops.length > 0 && (
              <span className="rounded bg-amber-500/25 px-1 font-mono text-[9px] text-amber-200">
                {ownBrowserDesktops.length > 0 ? `${ownBrowserDesktops.length}/${hostDesktops.length}` : hostDesktops.length}
              </span>
            )}
          </button>
          <button
            type="button"
            onClick={() => handleSelectSurface("display0")}
            className={`inline-flex items-center gap-1 rounded-lg border px-2 py-0.5 text-[11px] font-medium transition ${
              surface === "display0"
                ? "border-violet-400/70 bg-violet-500/20 text-violet-100"
                : "border-slate-800 bg-[#070b14] text-slate-400 hover:text-slate-200"
            }`}
            title="切换到该主机的物理主屏幕 (:0)"
          >
            <Monitor className="h-3 w-3" />
            物理桌面(:0)
          </button>

          {surface === "live" && hostDesktops.length > 0 && (
            <select
              value={pickedRawBrowser}
              onChange={(e) => setPickedRawBrowser(e.target.value)}
              className="max-w-[260px] rounded border border-amber-500/45 bg-[#070b14] px-2 py-0.5 text-[10.5px] text-amber-100"
              title="按归属 Bot、账号与窗口标题选择要查看的虚拟桌面"
            >
              <option value="">
                自动匹配 ({ownBrowserDesktops[0]?.title_label || hostDesktops[0]?.title_label})
              </option>
              {hostDesktops.map((ab) => (
                <option key={ab.target} value={ab.target}>
                  [{ab.display}] {ab.title_label} — {String(ab.window_title || "待命").slice(0, 26)}
                </option>
              ))}
            </select>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-1">
          <ActionBtn
            size="xs"
            variant="primary"
            loading={busyAction === "freefall_run"}
            onClick={() => runBotAction("freefall_run", { targetOverride: effectiveTarget })}
            title="调用 Freefall v0.5 自动识别并点击当前虚拟桌面上的弹窗/授权/确认步骤"
          >
            <Zap className="h-3 w-3 text-amber-300" /> AI代点解卡
          </ActionBtn>
          <ActionBtn
            size="xs"
            loading={busyAction === "ensure"}
            onClick={() => runBotAction("ensure")}
            title="启动或唤醒该 Bot 的独立虚拟桌面与原生软件"
          >
            <Play className="h-3 w-3" /> 唤醒
          </ActionBtn>
          <ActionBtn
            size="xs"
            loading={busyAction === "open_browser"}
            onClick={() => runBotAction("open_browser", customUrl.trim() ? { url: customUrl.trim() } : {})}
            title="在该 Bot 的虚拟桌面内打开伴随浏览器"
          >
            <ExternalLink className="h-3 w-3" /> +浏览器
          </ActionBtn>
          <ActionBtn
            size="xs"
            loading={busyAction === "restart"}
            onClick={() => runBotAction("restart")}
            title="重启该 Bot 的独立虚拟桌面实例"
          >
            <RotateCw className="h-3 w-3" /> 重启
          </ActionBtn>
          {botMeta?.ready && surface !== "display0" && (
            <ActionBtn
              size="xs"
              variant="danger"
              loading={busyAction === "stop"}
              onClick={() => {
                autoWokenRef.current[`${effectiveHost}:${normBot}`] = true;
                runBotAction("stop");
              }}
              title="停止并回收该 Bot 的虚拟桌面与进程"
            >
              <Power className="h-3 w-3" /> 回收
            </ActionBtn>
          )}
        </div>
      </div>

      {/* Quick URL / Localhost Preview Launcher */}
      <form onSubmit={handleOpenUrl} className="mt-1.5 flex items-center gap-1.5">
        <input
          type="text"
          value={customUrl}
          onChange={(e) => setCustomUrl(e.target.value)}
          placeholder={`在 ${effectiveHost === "thinkbook" ? "本机" : "雷神"} ${botMeta?.display_name || normBot} 虚拟桌面打开网址或 localhost:端口...`}
          className="min-w-0 flex-1 rounded-lg border border-slate-800 bg-[#060a13] px-2.5 py-1 font-mono text-[11px] text-slate-100 placeholder:font-sans placeholder:text-slate-500 focus:border-cyan-500 focus:outline-none"
        />
        <ActionBtn size="xs" type="submit" loading={busyAction === "open_browser" || busyAction === "open_browser_split"}>
          <Globe className="h-3 w-3" /> 浏览器打开
        </ActionBtn>
        <ActionBtn size="xs" type="button" onClick={fetchCatalog} title="刷新双机 Bot 虚拟桌面状态">
          <RefreshCw className="h-3 w-3" />
        </ActionBtn>
      </form>

      {/* Embedded Real-Time Interactive Stream */}
      <div className={`mt-2 ${fillHeight ? "min-h-0 flex-1" : ""}`}>
        <RemoteDesktopViewer
          active={active}
          target={effectiveTarget}
          defaultPreset="balanced"
          hideTargetBar
          fillHeight={fillHeight}
        />
      </div>
    </div>
  );
}
