import React from 'react';
import { X, Loader2 } from 'lucide-react';

const BADGE_STYLES = {
  valid: 'bg-emerald-500/15 text-emerald-300 border-emerald-500/30',
  limited: 'bg-amber-500/15 text-amber-300 border-amber-500/30',
  ok: 'bg-emerald-500/15 text-emerald-300 border-emerald-500/30',
  ok_200: 'bg-emerald-500/15 text-emerald-300 border-emerald-500/30',
  active: 'bg-emerald-500/15 text-emerald-300 border-emerald-500/30',
  idle: 'bg-emerald-500/15 text-emerald-300 border-emerald-500/30',
  working: 'bg-cyan-500/15 text-cyan-300 border-cyan-500/30',
  busy: 'bg-cyan-500/15 text-cyan-300 border-cyan-500/30',
  bound: 'bg-cyan-500/15 text-cyan-300 border-cyan-500/30',
  cooldown: 'bg-amber-500/15 text-amber-300 border-amber-500/30',
  quota: 'bg-amber-500/15 text-amber-300 border-amber-500/30',
  rate_429: 'bg-amber-500/15 text-amber-300 border-amber-500/30',
  quota_429: 'bg-amber-500/15 text-amber-300 border-amber-500/30',
  stuck: 'bg-amber-500/15 text-amber-300 border-amber-500/30',
  disabled: 'bg-slate-600/20 text-slate-400 border-slate-600/40',
  provider_banned: 'bg-rose-500/20 text-rose-200 border-rose-500/50',
  inactive: 'bg-slate-600/20 text-slate-400 border-slate-600/40',
  paused_desktop_exclusive: 'bg-amber-500/15 text-amber-200 border-amber-500/40',
  offline: 'bg-rose-500/15 text-rose-300 border-rose-500/30',
  failed: 'bg-rose-500/15 text-rose-300 border-rose-500/30',
  error: 'bg-rose-500/15 text-rose-300 border-rose-500/30',
  invalid: 'bg-rose-500/15 text-rose-300 border-rose-500/30',
  logged_out: 'bg-rose-500/15 text-rose-300 border-rose-500/30',
  ticket: 'bg-rose-500/15 text-rose-300 border-rose-500/30',
  auth_401: 'bg-rose-500/15 text-rose-300 border-rose-500/30',
  auth_403: 'bg-rose-500/15 text-rose-300 border-rose-500/30',
  auth_403_illegal: 'bg-rose-500/15 text-rose-300 border-rose-500/30',
  restricted_403: 'bg-rose-500/15 text-rose-300 border-rose-500/30',
  pending_desktop_token: 'bg-rose-500/15 text-rose-300 border-rose-500/30',
  pending_login: 'bg-rose-500/15 text-rose-300 border-rose-500/30',
  awaiting_recaptcha: 'bg-rose-500/15 text-rose-300 border-rose-500/30',
  blocked: 'bg-rose-500/15 text-rose-300 border-rose-500/30',
  unlogged: 'bg-rose-500/15 text-rose-300 border-rose-500/30',
  missing_token: 'bg-rose-500/15 text-rose-300 border-rose-500/30',
  x_skipped_locked: 'bg-rose-500/15 text-rose-300 border-rose-500/30',
};

export function StatusBadge({ status, label }) {
  const key = String(status || '').toLowerCase();
  const cls = BADGE_STYLES[key] || 'bg-slate-700/30 text-slate-300 border-slate-600/40';
  return (
    <span className={`inline-flex items-center gap-1.5 rounded-full border px-2 py-0.5 text-[11px] font-medium tabular-nums ${cls}`}>
      <span className="h-1.5 w-1.5 rounded-full bg-current opacity-85" />
      {label || status || '-'}
    </span>
  );
}

export function KpiCard({ title, value, sub, icon: Icon, accent = 'cyan', onClick }) {
  const accentMap = {
    cyan: 'text-cyan-400 bg-cyan-500/10 border-cyan-500/20',
    emerald: 'text-emerald-400 bg-emerald-500/10 border-emerald-500/20',
    amber: 'text-amber-400 bg-amber-500/10 border-amber-500/20',
    indigo: 'text-indigo-400 bg-indigo-500/10 border-indigo-500/20',
    rose: 'text-rose-400 bg-rose-500/10 border-rose-500/20',
  };
  return (
    <div
      onClick={onClick}
      className={`rounded-xl border border-slate-800/90 bg-[#0e1422] p-4 transition-colors ${
        onClick ? 'cursor-pointer hover:border-slate-700 hover:bg-[#11192a]' : ''
      }`}
    >
      <div className="flex items-start justify-between gap-2">
        <div>
          <p className="text-xs font-medium text-slate-400">{title}</p>
          <p className="mt-1.5 text-2xl font-semibold tracking-tight text-slate-50 tabular-nums">{value}</p>
          {sub && <p className="mt-1 text-xs text-slate-400 tabular-nums">{sub}</p>}
        </div>
        {Icon && (
          <div className={`rounded-lg border p-2 ${accentMap[accent] || accentMap.cyan}`}>
            <Icon className="h-4 w-4" />
          </div>
        )}
      </div>
    </div>
  );
}

export function ActionBtn({ children, onClick, loading, disabled, variant = 'default', size = 'sm', className = '', title = '', type = 'button' }) {
  const styles = {
    default: 'border-slate-700 bg-slate-800/80 text-slate-200 hover:bg-slate-700/80 hover:border-slate-600',
    primary: 'border-cyan-500/40 bg-cyan-500/15 text-cyan-200 hover:bg-cyan-500/25',
    success: 'border-emerald-500/40 bg-emerald-500/15 text-emerald-200 hover:bg-emerald-500/25',
    warning: 'border-amber-500/40 bg-amber-500/15 text-amber-200 hover:bg-amber-500/25',
    danger: 'border-rose-500/40 bg-rose-500/15 text-rose-200 hover:bg-rose-500/25',
  };
  const sizes = {
    xs: 'gap-1 rounded-md px-2 py-0.5 text-[11px]',
    sm: 'gap-1.5 rounded-lg px-2.5 py-1 text-xs',
    md: 'gap-1.5 rounded-lg px-3 py-1.5 text-xs',
  };
  const spinnerCls = size === 'xs' ? 'h-3 w-3 animate-spin' : 'h-3.5 w-3.5 animate-spin';
  return (
    <button
      type={type}
      title={title}
      disabled={disabled || loading}
      onClick={onClick}
      className={`inline-flex items-center border font-medium transition disabled:cursor-not-allowed disabled:opacity-45 ${sizes[size] || sizes.sm} ${styles[variant] || styles.default} ${className}`}
    >
      {loading && <Loader2 className={spinnerCls} />}
      {children}
    </button>
  );
}

export function DrawerModal({ open, title, subtitle, onClose, maxWidthClass = 'max-w-3xl', children }) {
  if (!open) return null;
  return (
    <div className="fixed inset-0 z-[70] flex justify-end bg-black/70 backdrop-blur-xs" onClick={onClose}>
      <div
        className={`flex h-full w-full ${maxWidthClass} flex-col border-l border-slate-800 bg-[#0b101b] shadow-2xl transition-all duration-200`}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-start justify-between border-b border-slate-800 px-5 py-4">
          <div className="min-w-0">
            <h3 className="truncate text-sm font-semibold text-slate-100">{title}</h3>
            {subtitle && <p className="mt-0.5 truncate text-xs text-slate-400">{subtitle}</p>}
          </div>
          <button
            onClick={onClose}
            className="rounded-lg p-1.5 text-slate-400 hover:bg-slate-800 hover:text-slate-100"
          >
            <X className="h-4 w-4" />
          </button>
        </div>
        <div className="flex-1 overflow-auto p-5">{children}</div>
      </div>
    </div>
  );
}
