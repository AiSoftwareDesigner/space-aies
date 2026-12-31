import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  ChevronDown, ChevronUp, Columns2, Globe, Laptop, Layers, Monitor,
  Power, RefreshCw, Search, Server, Terminal, Zap,
} from "lucide-react";
import { apiFetch } from "../api";
import BotAvatar from "./BotAvatar";
import { ActionBtn } from "./UiPrimitives";

const CORE_BOTS = [
  "antigravity", "cursor", "workbuddy", "claude", "chatgpt",
  "geminiweb", "chatgptweb", "deepseekweb", "googleweb", "grokbot",
];

export default function BotDesktopMatrixCard({ isActive = true, currentTarget = "", onSelectTarget, notify }) {
  const [catalog, setCatalog] = useState(null);
  const [hostFilter, setHostFilter] = useState("auto"); // auto | thinkbook | leishen
  const [activeCatFilter, setActiveCatFilter] = useState("all"); // all | ide_term | browser | thinkbook | leishen
  const [searchQuery, setSearchQuery] = useState("");
  const [collapsed, setCollapsed] = useState(false);
  const [showLauncherGrid, setShowLauncherGrid] = useState(true);
  const [busyKey, setBusyKey] = useState("");

  const loadCatalog = useCallback(async () => {
    try {
      const res = await apiFetch("/api/bot-desktops", { timeoutMs: 6500 });
      if (res?.ok) setCatalog(res);
    } catch {
      // ignore transient poll jitter
    }
  }, []);

  useEffect(() => {
    if (!isActive) return undefined;
    loadCatalog();
    const timer = setInterval(loadCatalog, 4800);
    return () => clearInterval(timer);
  }, [isActive, loadCatalog]);

  const tbReach = Boolean(catalog?.hosts?.thinkbook?.reachable);

  const byHost = useMemo(() => {
    const out = { leishen: {}, thinkbook: {} };
    for (const h of ["leishen", "thinkbook"]) {
      for (const item of (catalog?.hosts?.[h]?.bots || [])) {
        if (item?.bot_id) out[h][item.bot_id] = item;
      }
    }
    return out;
  }, [catalog]);

  const allActiveDesktops = useMemo(() => {
    if (Array.isArray(catalog?.all_active_desktops)) return catalog.all_active_desktops;
    const rows = [];
    for (const h of ["thinkbook", "leishen"]) {
      for (const ab of (catalog?.hosts?.[h]?.active_desktops || catalog?.hosts?.[h]?.active_browsers || [])) {
        rows.push({ ...ab, host_id: h });
      }
    }
    return rows;
  }, [catalog]);

  const filteredActiveDesktops = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return allActiveDesktops.filter((d) => {
      if (activeCatFilter === "thinkbook" && d.host_id !== "thinkbook") return false;
      if (activeCatFilter === "leishen" && d.host_id !== "leishen") return false;
      if (activeCatFilter === "ide_term" && !d.is_managed && d.category !== "ide" && d.category !== "terminal") return false;
      if (activeCatFilter === "browser" && d.category !== "browser") return false;
      if (!q) return true;
      const hay = String(d.search_text || `${d.badge_label} ${d.title_label} ${d.window_title} ${d.account} ${d.display}`).toLowerCase();
      return hay.includes(q);
    });
  }, [allActiveDesktops, activeCatFilter, searchQuery]);

  const resolveHostForBot = (bid) => {
    if (hostFilter === "thinkbook" && tbReach) return "thinkbook";
    if (hostFilter === "leishen") return "leishen";
    const rec = catalog?.recommended_hosts?.[bid];
    if (rec === "thinkbook" && tbReach) return "thinkbook";
    return "leishen";
  };

  const triggerBotDesktop = async (hostId, botId, action = "ensure", selectMode = "isolated") => {
    const key = `${hostId}:${botId}:${action}`;
    setBusyKey(key);
    try {
      const targetStr = `bot:${hostId}:${botId}:${selectMode}`;
      if (action !== "view_only") {
        const isFreefall = action === "freefall_run";
        const res = await apiFetch("/api/bot-desktops/action", {
          method: "POST",
          timeoutMs: isFreefall ? 65000 : 18000,
          body: JSON.stringify({ target: targetStr, host: hostId, bot: botId, action }),
        });
        if (res?.ok === false) {
          notify?.(
            isFreefall
              ? `Freefall 代点提示: ${res.error || res.summary || action}`
              : `虚拟桌面操作失败: ${res.error || action}`,
            res?.captcha_blocked ? "warning" : "error"
          );
          return;
        }
        if (isFreefall) {
          notify?.(`⚡ Freefall 已完成代点 (${hostId}/${botId}): ${res?.summary || "已处理画面"}`, "success");
        }
      }
      if (action !== "stop") {
        onSelectTarget?.(targetStr);
      }
      await loadCatalog();
    } catch (err) {
      notify?.(`虚拟桌面操作失败: ${err.message}`, "error");
    } finally {
      setBusyKey("");
    }
  };

  return (
    <div className="rounded-xl border border-cyan-500/35 bg-[#0b111e] p-3.5 text-xs">
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() => setCollapsed((v) => !v)}
            className="inline-flex items-center gap-1.5 font-semibold text-cyan-200 hover:text-cyan-100"
          >
            {collapsed ? <ChevronDown className="h-4 w-4" /> : <ChevronUp className="h-4 w-4" />}
            <Layers className="h-4 w-4 text-cyan-400" />
            <span>双机 Bot 虚拟桌面导航台（运行中 {allActiveDesktops.length} 个桌面）</span>
          </button>
          <span className={`rounded border px-1.5 py-0.5 text-[10px] ${tbReach ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-200" : "border-slate-700 bg-slate-800 text-slate-400"}`}>
            💻 本机 ThinkBook: {tbReach ? "在线" : "未连接"}
          </span>
          <span className="rounded border border-indigo-500/40 bg-indigo-500/15 px-1.5 py-0.5 text-[10px] text-indigo-200">
            🖥️ 雷神 Leishen: 在线
          </span>
          {catalog?.freefall?.reachable && (
            <span className="rounded border border-cyan-500/40 bg-cyan-500/15 px-1.5 py-0.5 text-[10px] text-cyan-200">
              ⚡ Freefall v0.5: 自动代点就绪
            </span>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          {tbReach && (
            <ActionBtn
              size="xs"
              variant={currentTarget === "bot:thinkbook:display0" ? "primary" : "default"}
              onClick={() => onSelectTarget?.("bot:thinkbook:display0")}
              title="查看本机 ThinkBook 物理桌面 (:0)"
            >
              <Laptop className="h-3 w-3" /> 本机物理桌面(:0)
            </ActionBtn>
          )}
          <ActionBtn
            size="xs"
            variant={currentTarget === "bot:leishen:display0" || currentTarget === "display0" ? "primary" : "default"}
            onClick={() => onSelectTarget?.("bot:leishen:display0")}
            title="查看雷神服务器物理桌面 (:0)"
          >
            <Server className="h-3 w-3" /> 雷神物理桌面(:0)
          </ActionBtn>
          <ActionBtn size="xs" onClick={loadCatalog}>
            <RefreshCw className="h-3 w-3" /> 刷新列表
          </ActionBtn>
        </div>
      </div>

      {!collapsed && (
        <div className="mt-3 space-y-3">
          {/* Section 1: Running Virtual Desktops Search & Instant Switcher */}
          <div className="rounded-xl border border-slate-800/95 bg-[#070b14] p-2.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-1.5">
                <span className="font-semibold text-[11px] text-emerald-300">
                  🟢 正在运行的虚拟桌面 ({filteredActiveDesktops.length}/{allActiveDesktops.length})
                </span>
                <div className="inline-flex flex-wrap items-center gap-1 rounded-lg border border-slate-800 bg-[#0b111e] p-0.5 text-[10px]">
                  {[
                    { id: "all", label: "全部" },
                    { id: "ide_term", label: "原生软件 / 终端" },
                    { id: "browser", label: "受控浏览器" },
                    { id: "thinkbook", label: "本机" },
                    { id: "leishen", label: "雷神" },
                  ].map((f) => (
                    <button
                      key={f.id}
                      type="button"
                      onClick={() => setActiveCatFilter(f.id)}
                      className={`rounded px-2 py-0.5 transition ${
                        activeCatFilter === f.id
                          ? "bg-cyan-500/25 font-semibold text-cyan-200"
                          : "text-slate-400 hover:text-slate-200"
                      }`}
                    >
                      {f.label}
                    </button>
                  ))}
                </div>
              </div>

              <div className="relative min-w-[230px] flex-1 max-w-[360px]">
                <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-400" />
                <input
                  type="text"
                  value={searchQuery}
                  onChange={(e) => setSearchQuery(e.target.value)}
                  placeholder="搜 Bot / 账号(如 acct12) / 窗口标题 / :屏幕号..."
                  className="w-full rounded-lg border border-slate-700/90 bg-[#0b111e] py-1 pl-8 pr-2.5 text-[11px] text-slate-100 placeholder:text-slate-500 focus:border-cyan-400 focus:outline-none"
                />
              </div>
            </div>

            {filteredActiveDesktops.length === 0 ? (
              <div className="mt-2 rounded-lg border border-dashed border-slate-800 py-4 text-center text-[11px] text-slate-400">
                {allActiveDesktops.length === 0
                  ? "当前暂无已启动的虚拟桌面，可在下方点击任意 Bot 的「打开软件」一键拉起"
                  : "没有匹配搜索条件的虚拟桌面"}
              </div>
            ) : (
              <div className="mt-2.5 grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
                {filteredActiveDesktops.map((d) => {
                  const isCur = currentTarget === d.target || currentTarget === d.raw_target;
                  return (
                    <div
                      key={`${d.host_id}:${d.display}`}
                      onClick={() => onSelectTarget?.(d.target)}
                      role="button"
                      tabIndex={0}
                      onKeyDown={(e) => {
                        if (e.key === "Enter" || e.key === " ") {
                          e.preventDefault();
                          onSelectTarget?.(d.target);
                        }
                      }}
                      title={`点击切到该虚拟桌面\n主机: ${d.host_label} (${d.display})\n归属: ${d.title_label}\n当前窗口: ${d.window_title}`}
                      className={`group flex cursor-pointer flex-col justify-between rounded-lg border p-2 transition ${
                        isCur
                          ? "border-emerald-400 bg-emerald-500/15 shadow-[0_0_12px_rgba(16,185,129,0.18)]"
                          : "border-slate-800 bg-[#0c1322] hover:border-cyan-500/55 hover:bg-[#101a2e]"
                      }`}
                    >
                      <div>
                        <div className="flex items-center justify-between gap-1.5">
                          <div className="flex min-w-0 items-center gap-1.5">
                            {d.owner_bot && d.owner_bot !== "recovery" ? (
                              <BotAvatar bot={d.owner_bot} size="xs" />
                            ) : (
                              <Monitor className="h-3.5 w-3.5 shrink-0 text-cyan-400" />
                            )}
                            <span className="truncate font-semibold text-[11px] text-slate-100">
                              {d.title_label}
                            </span>
                          </div>
                          <span className={`shrink-0 rounded px-1.5 py-0.2 font-mono text-[10px] ${
                            d.host_id === "thinkbook"
                              ? "bg-emerald-500/20 text-emerald-200"
                              : "bg-indigo-500/20 text-indigo-200"
                          }`}>
                            {d.host_label} {d.display}
                          </span>
                        </div>

                        <div className="mt-1.5 flex items-center gap-1 text-[10.5px] text-slate-300">
                          <span className="shrink-0 text-slate-500">窗口:</span>
                          <span className="truncate font-medium text-cyan-100/90">
                            {d.window_title || "待命"}
                          </span>
                        </div>
                      </div>

                      <div className="mt-2 flex items-center justify-between border-t border-slate-800/80 pt-1.5 text-[10px]">
                        <span className={`rounded px-1.5 py-0.2 ${
                          d.is_managed
                            ? "bg-cyan-500/15 text-cyan-200"
                            : d.category === "system"
                            ? "bg-amber-500/15 text-amber-200"
                            : "bg-slate-800 text-slate-300"
                        }`}>
                          {d.is_managed ? "独立软件桌面" : d.category === "system" ? "系统恢复桌面" : "账号浏览器桌面"}
                        </span>

                        <div className="flex items-center gap-1.5">
                          {isCur ? (
                            <span className="font-semibold text-emerald-300">● 当前正在查看</span>
                          ) : (
                            <span className="text-cyan-300 opacity-80 group-hover:opacity-100">点击打开画面 →</span>
                          )}
                          <button
                            type="button"
                            disabled={Boolean(busyKey)}
                            onClick={async (e) => {
                              e.stopPropagation();
                              const k = `${d.host_id}:${d.display}:ff`;
                              setBusyKey(k);
                              try {
                                const res = await apiFetch("/api/pools/remote-desktop/freefall", {
                                  method: "POST",
                                  timeoutMs: 65000,
                                  body: JSON.stringify({ target: d.target, timeout_sec: 45 }),
                                });
                                if (res?.ok) {
                                  notify?.(`⚡ Freefall 已自动处理 ${d.title_label}: ${res.summary || "完成"}`, "success");
                                } else {
                                  notify?.(`Freefall 提示 (${d.title_label}): ${res?.error || res?.summary || "未执行"}`, res?.captcha_blocked ? "warning" : "error");
                                }
                                onSelectTarget?.(d.target);
                              } catch (err) {
                                notify?.(`Freefall 调用失败: ${err.message}`, "error");
                              } finally {
                                setBusyKey("");
                              }
                            }}
                            title="让 Freefall v0.5 自动观察该虚拟桌面并代点确认/授权弹窗"
                            className="inline-flex items-center gap-0.5 rounded border border-cyan-500/45 bg-cyan-500/15 px-1.5 py-0.5 text-[10px] font-medium text-cyan-100 hover:bg-cyan-500/30 disabled:opacity-50"
                          >
                            <Zap className="h-2.5 w-2.5 text-amber-300" />
                            {busyKey === `${d.host_id}:${d.display}:ff` ? "代点中" : "AI代点"}
                          </button>
                          {d.is_managed && d.owner_bot && (
                            <button
                              type="button"
                              onClick={(e) => {
                                e.stopPropagation();
                                triggerBotDesktop(d.host_id, d.owner_bot, "stop", "isolated");
                              }}
                              title="关闭并回收该独立虚拟桌面"
                              className="rounded border border-rose-500/35 bg-rose-500/10 p-0.5 text-rose-300 hover:bg-rose-500/25"
                            >
                              <Power className="h-3 w-3" />
                            </button>
                          )}
                        </div>
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </div>

          {/* Section 2: Per-Bot Software / Split-Browser Launcher Grid */}
          <div>
            <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
              <button
                type="button"
                onClick={() => setShowLauncherGrid((v) => !v)}
                className="inline-flex items-center gap-1 text-[11px] font-semibold text-slate-200 hover:text-cyan-200"
              >
                {showLauncherGrid ? <ChevronUp className="h-3.5 w-3.5" /> : <ChevronDown className="h-3.5 w-3.5" />}
                <span>按 Bot 启动或管理原生软件虚拟桌面（10 类 Bot）</span>
              </button>

              {showLauncherGrid && (
                <div className="inline-flex items-center rounded-lg border border-slate-700 bg-[#070b14] p-0.5 text-[10px]">
                  <button
                    type="button"
                    onClick={() => setHostFilter("auto")}
                    className={`rounded px-2 py-0.5 transition ${hostFilter === "auto" ? "bg-cyan-500/25 font-semibold text-cyan-200" : "text-slate-400 hover:text-slate-200"}`}
                  >
                    自动匹配运行主机
                  </button>
                  <button
                    type="button"
                    onClick={() => setHostFilter("thinkbook")}
                    className={`inline-flex items-center gap-1 rounded px-2 py-0.5 transition ${hostFilter === "thinkbook" ? "bg-emerald-500/25 font-semibold text-emerald-200" : "text-slate-400 hover:text-slate-200"}`}
                  >
                    <Laptop className="h-3 w-3" /> 本机 ThinkBook
                  </button>
                  <button
                    type="button"
                    onClick={() => setHostFilter("leishen")}
                    className={`inline-flex items-center gap-1 rounded px-2 py-0.5 transition ${hostFilter === "leishen" ? "bg-indigo-500/25 font-semibold text-indigo-200" : "text-slate-400 hover:text-slate-200"}`}
                  >
                    <Server className="h-3 w-3" /> 雷神 Leishen
                  </button>
                </div>
              )}
            </div>

            {showLauncherGrid && (
              <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 xl:grid-cols-5">
                {CORE_BOTS.map((bid) => {
                  const hId = resolveHostForBot(bid);
                  const meta = byHost[hId]?.[bid] || catalog?.specs?.[bid] || { bot_id: bid, display_name: bid };
                  const botDesks = Array.isArray(meta.desktops) ? meta.desktops : [];
                  const isSelected = String(currentTarget || "").startsWith(`bot:${hId}:${bid}`)
                    || botDesks.some((bd) => bd.target === currentTarget || bd.raw_target === currentTarget);
                  return (
                    <div
                      key={bid}
                      className={`flex flex-col justify-between rounded-lg border p-2.5 transition ${
                        isSelected
                          ? "border-cyan-400/75 bg-cyan-950/25"
                          : "border-slate-800 bg-[#080d18] hover:border-slate-700"
                      }`}
                    >
                      <div>
                        <div className="flex items-center justify-between gap-1.5">
                          <div className="flex min-w-0 items-center gap-1.5">
                            <BotAvatar bot={bid} size="xs" />
                            <span className="truncate font-mono text-[11px] font-bold text-slate-100">
                              {meta.display_name || bid}
                            </span>
                          </div>
                          <span className={`shrink-0 rounded px-1.5 py-0.2 font-mono text-[9px] ${
                            hId === "thinkbook" ? "bg-emerald-500/20 text-emerald-200" : "bg-indigo-500/20 text-indigo-200"
                          }`}>
                            {hId === "thinkbook" ? "本机" : "雷神"}{meta.display ? ` ${meta.display}` : ""}
                          </span>
                        </div>
                        <div className="mt-1 truncate text-[10px] text-slate-400" title={meta.software || ""}>
                          {meta.software || bid}
                        </div>
                        {(meta.ready || botDesks.length > 0 || meta.executing_now) && (
                          <div className="mt-1 flex flex-wrap items-center gap-1 text-[9px]">
                            {meta.ready && (
                              <span className="rounded bg-emerald-500/20 px-1 py-0.2 text-emerald-300">
                                独立屏 {meta.display}
                              </span>
                            )}
                            {botDesks.length > 0 && (
                              <span className="rounded bg-amber-500/20 px-1 py-0.2 text-amber-200">
                                {botDesks.length} 个运行中桌面
                              </span>
                            )}
                            {meta.executing_now && (
                              <span className="rounded bg-cyan-500/20 px-1 py-0.2 text-cyan-200">
                                活跃
                              </span>
                            )}
                          </div>
                        )}
                      </div>

                      <div className="mt-2 flex flex-wrap items-center gap-1 border-t border-slate-800/80 pt-1.5">
                        <button
                          type="button"
                          disabled={Boolean(busyKey)}
                          onClick={() => triggerBotDesktop(hId, bid, meta.ready ? "view_only" : "ensure", "isolated")}
                          className="inline-flex flex-1 items-center justify-center gap-1 rounded border border-cyan-500/45 bg-cyan-500/15 px-1.5 py-1 text-[10px] font-medium text-cyan-100 hover:bg-cyan-500/25 disabled:opacity-50"
                        >
                          {meta.kind === "web_browser" ? <Globe className="h-3 w-3" /> : <Terminal className="h-3 w-3" />}
                          {busyKey === `${hId}:${bid}:ensure` ? "启动中..." : (meta.ready ? "查看软件桌面" : "打开软件桌面")}
                        </button>
                        <button
                          type="button"
                          disabled={Boolean(busyKey)}
                          onClick={() => triggerBotDesktop(hId, bid, "open_browser_split", "isolated")}
                          title="同屏左窗软件 + 右窗浏览器并排分屏"
                          className="inline-flex items-center justify-center gap-0.5 rounded border border-emerald-500/40 bg-emerald-500/10 px-1.5 py-1 text-[10px] text-emerald-200 hover:bg-emerald-500/20 disabled:opacity-50"
                        >
                          <Columns2 className="h-3 w-3" />
                          分屏
                        </button>
                        {botDesks.length > 0 && !meta.ready && (
                          <button
                            type="button"
                            onClick={() => onSelectTarget?.(botDesks[0].target)}
                            title={`查看 ${botDesks[0].title_label} (${botDesks[0].display})`}
                            className="inline-flex items-center justify-center rounded border border-amber-500/45 bg-amber-500/15 px-1.5 py-1 text-[10px] text-amber-200 hover:bg-amber-500/25"
                          >
                            看浏览器({botDesks.length})
                          </button>
                        )}
                        {meta.ready && (
                          <button
                            type="button"
                            disabled={Boolean(busyKey)}
                            onClick={() => triggerBotDesktop(hId, bid, "stop", "isolated")}
                            title="关闭并回收该隔离虚拟桌面"
                            className="inline-flex items-center justify-center rounded border border-rose-500/35 bg-rose-500/10 p-1 text-rose-300 hover:bg-rose-500/20"
                          >
                            <Power className="h-3 w-3" />
                          </button>
                        )}
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
