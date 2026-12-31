import React, { useEffect, useState } from 'react';
import { CheckCircle2, ExternalLink, RefreshCw, Smartphone } from 'lucide-react';
import { apiFetch } from '../api';
import PhoneChassisCard from './PhoneChassisCard';

export default function StandalonePhonePopup() {
  const params = new URLSearchParams(window.location.search);
  const target = params.get('target') || 'emulator';
  const email = params.get('email') || '';
  const label = params.get('label') || target;
  const shortLabel = params.get('shortLabel') || label;
  const mode = params.get('mode') || (target === 'emulator' ? 'minimal' : target.startsWith('phone:') ? 'physical' : 'isolated');
  const phoneId = params.get('phoneId') || (mode === 'minimal' ? 'cloud:minimal' : mode === 'isolated' ? 'cloud:isolated' : target);
  const slotId = params.get('slotId') || '';
  const proxyPort = Number(params.get('proxyPort') || 0);
  const jobId = params.get('jobId') || '';

  const [busy, setBusy] = useState('');
  const [statusMsg, setStatusMsg] = useState(params.get('msg') || '');
  const [job, setJob] = useState(null);

  useEffect(() => {
    document.title = `手机模拟器 · ${shortLabel}${email ? ` (${email})` : ''}`;
  }, [shortLabel, email]);

  useEffect(() => {
    if (!jobId) return undefined;
    let stop = false;
    const poll = async () => {
      try {
        const res = await apiFetch(`/api/emails/gmail/seal-phone/job/${encodeURIComponent(jobId)}`);
        if (!stop && res?.job) {
          setJob(res.job);
          if (res.job.message) setStatusMsg(res.job.message);
        }
      } catch {
        // ignore transient poll error
      }
    };
    poll();
    const timer = setInterval(poll, 2200);
    return () => {
      stop = true;
      clearInterval(timer);
    };
  }, [jobId]);

  const handleComplete = async () => {
    setBusy('complete');
    try {
      if (jobId) {
        await apiFetch(`/api/emails/gmail/seal-phone/job/${encodeURIComponent(jobId)}/action`, {
          method: 'POST',
          timeoutMs: 90000,
          body: JSON.stringify({ action: 'complete_now', auto_sleep_cloud: true }),
        });
      } else if (email) {
        await apiFetch('/api/emails/gmail/seal-phone/complete', {
          method: 'POST',
          timeoutMs: 90000,
          body: JSON.stringify({
            email,
            target_id: phoneId,
            slot_id: slotId,
            auto_sleep_cloud: mode === 'isolated',
            phone_label: shortLabel,
          }),
        });
      }
      setStatusMsg('✅ 已完成 GMS 核验与手机固化');
      try {
        window.opener?.postMessage({ type: 'agui-phone-seal-done', email, jobId }, '*');
      } catch {}
    } catch (err) {
      setStatusMsg(`❌ 固化失败: ${err.message}`);
    } finally {
      setBusy('');
    }
  };

  return (
    <div className="flex h-screen w-screen flex-col items-center justify-between overflow-hidden bg-[#04070f] p-2.5 text-xs text-slate-100">
      {/* Compact Simulator Top Bar */}
      <div className="flex w-full max-w-[400px] items-center justify-between gap-2 rounded-2xl border border-slate-800/90 bg-[#0c1322] px-3 py-2">
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-1.5 font-semibold text-slate-100">
            <Smartphone className="h-3.5 w-3.5 shrink-0 text-cyan-400" />
            <span className="truncate">{shortLabel}</span>
            {proxyPort > 0 && (
              <span className="shrink-0 rounded bg-emerald-500/15 px-1.5 py-0.5 font-mono text-[10px] text-emerald-300">
                :{proxyPort}
              </span>
            )}
          </div>
          {email && <div className="truncate font-mono text-[10.5px] text-slate-400">{email}</div>}
        </div>
        {email && (
          <button
            type="button"
            disabled={busy === 'complete'}
            onClick={handleComplete}
            className="inline-flex shrink-0 items-center gap-1 rounded-full bg-emerald-500 px-3 py-1.5 text-[11px] font-semibold text-slate-950 transition hover:bg-emerald-400 disabled:opacity-60"
          >
            {busy === 'complete' ? <RefreshCw className="h-3 w-3 animate-spin" /> : <CheckCircle2 className="h-3 w-3" />}
            核验固化
          </button>
        )}
      </div>

      {statusMsg && (
        <div className="mt-1.5 w-full max-w-[400px] truncate rounded-xl border border-cyan-500/30 bg-cyan-950/30 px-3 py-1 text-[10.5px] text-cyan-200" title={statusMsg}>
          {statusMsg}
        </div>
      )}

      {/* Portrait Phone Chassis filling standalone simulator window */}
      <div className="flex min-h-0 flex-1 w-full items-center justify-center py-2">
        <PhoneChassisCard
          layoutMode="single"
          isActive
          focused
          mobileBusy={busy}
          phone={{
            id: phoneId,
            target,
            name: shortLabel,
            subtitle: email || target,
            model: mode === 'physical' ? 'Android 真机' : 'Android 13 GMS · Redroid',
            serial: job?.adb_serial || slotId || target,
            proxyPort,
            resolution: '540 × 960',
            kind: mode === 'isolated' ? 'social-emulator' : (mode === 'minimal' ? 'emulator' : 'physical'),
            online: true,
            paused: false,
            memUsedMb: 0,
            memLimitMb: 1536,
            snapshots: [],
            components: [
              { k: 'GMS', v: job?.gms_bound ? '已绑定' : '待核验', ok: Boolean(job?.gms_bound) },
              { k: 'Chrome', v: job?.chrome_injected ? '已同步' : '就绪', ok: true },
            ],
          }}
          onCaptureSeal={email ? handleComplete : undefined}
        />
      </div>
    </div>
  );
}
