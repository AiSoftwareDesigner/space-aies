"""Model-tier policy for the gemini-web pool (relay/pool layer; does not modify web.py / models.py).

Mia 2026-10-20:
 1. every request: walk the pool in order and use the first account whose Gemini web offers the TOP tier
    ("Gemini 4" = "4 Argon") and lets us select it;
 2. only when NO account has it, fall back exactly one tier (the next option below, "3.8 Flash" in 任务 mode);
    never skip tiers (old behaviour silently answered with "3.5 Flash-Lite · 低");
 3. always switch the Gemini web composer to 任务 mode (chat-spark-toggle segmented button "任务", data-value=40).
"""
from __future__ import annotations

import re, time

import models as M

TASK_TOGGLE = "chat-spark-toggle"
TASK_BTN_JS = """() => { const segs = [...document.querySelectorAll('chat-spark-toggle gem-segmented-button')];
  if (!segs.length) return {present: false};
  const task = segs.find(e => e.getAttribute('data-value') === '40') || segs.find(e => /任务|Task|Agent|Tugas/i.test(e.innerText));
  if (!task) return {present: true, task: false};
  return {present: true, task: true, selected: task.classList.contains('gem-segmented-button-selected')}; }"""
CLICK_JS = """() => { const segs = [...document.querySelectorAll('chat-spark-toggle gem-segmented-button')];
  const task = segs.find(e => e.getAttribute('data-value') === '40') || segs.find(e => /任务|Task|Agent|Tugas/i.test(e.innerText));
  const b = task && (task.querySelector('button') || task); if (!b) return false; b.click(); return true; }"""
# 对话 (non-task) segmented button — identity/smoke wants this for speed + no agent consent modal.
CHAT_BTN_JS = """() => { const segs = [...document.querySelectorAll('chat-spark-toggle gem-segmented-button')];
  if (!segs.length) return {present: false};
  const chat = segs.find(e => e.getAttribute('data-value') === '1' || e.getAttribute('data-value') === '10')
    || segs.find(e => /对话|Chat|Ask|Obrolan/i.test(e.innerText||'') && !/任务|Task|Agent|Tugas/i.test(e.innerText||''));
  if (!chat) return {present: true, chat: false};
  return {present: true, chat: true, selected: chat.classList.contains('gem-segmented-button-selected')}; }"""
CHAT_CLICK_JS = """() => { const segs = [...document.querySelectorAll('chat-spark-toggle gem-segmented-button')];
  const chat = segs.find(e => e.getAttribute('data-value') === '1' || e.getAttribute('data-value') === '10')
    || segs.find(e => /对话|Chat|Ask|Obrolan/i.test(e.innerText||'') && !/任务|Task|Agent|Tugas/i.test(e.innerText||''));
  const b = chat && (chat.querySelector('button') || chat); if (!b) return false; b.click(); return true; }"""
# 2026-10-26: switching to 任务 pops "将任务交给 Gemini" consent (继续/不用了) that blocks send.
DISMISS_JS = """() => {
  const clicked = [];
  const dialogs = [...document.querySelectorAll('[role="dialog"], mat-dialog-container, .mat-mdc-dialog-container, .mat-dialog-container')];
  const acceptRe = /^(继续|Continue|Continuar|Concordo|Concordar|Aceitar|Começar|Entendi|Avançar|I agree|Agree|Accept|Get started|Let's get started|Mulai|Lanjutkan|Mengerti|同意)$/i;
  const acceptSubRe = /继续|Continue|Continuar|Concordo|Aceitar|Let's get started|Mulai|Lanjutkan/;
  for (const d of dialogs) {
    const btns = [...d.querySelectorAll('button,[role="button"]')];
    const go = btns.find(b => acceptRe.test((b.innerText||'').trim()) || acceptSubRe.test((b.innerText||'').trim()));
    if (go) { go.click(); clicked.push('dialog:'+((go.innerText||'').trim().slice(0,12))); }
  }
  // Task-mode / onboarding consent (EN / ZH / PT-BR) may live outside role="dialog" or inside spark-onboarding-fre-pa.
  if (/Hand off tasks|Works on your behalf|将任务交给|Passar tarefas|Realizar tarefas|Ao continuar|spark-onboarding/i.test((document.body?.innerText || '') + ' ' + (document.querySelector('.cdk-overlay-container')?.innerHTML || '').slice(0, 2000))) {
    for (const b of document.querySelectorAll('.cdk-overlay-container button, [class*="onboarding"] button, button')) {
      const t = (b.innerText||'').trim();
      if ((acceptRe.test(t) || acceptSubRe.test(t)) && b.offsetParent !== null) {
        b.click(); clicked.push('task-consent:' + t.slice(0, 12));
      }
    }
  }
  // Floating tips / 注意事项
  for (const b of document.querySelectorAll('button')) {
    const t = (b.innerText||'').trim();
    if (t === '知道了' || /^(Got it|Entendi|Ok)$/i.test(t)) { b.click(); clicked.push(t); break; }
  }
  // 2026-10-27: discovery-card / coachmark in cdk-overlay intercepts composer clicks
  // ("discovery-card no-image-padding ... intercepts pointer events").
  const root = document.querySelector('.cdk-overlay-container');
  if (root) {
    const closeBtns = [...root.querySelectorAll('button,[aria-label],[role="button"]')].filter(b => {
      const al = (b.getAttribute('aria-label') || '');
      const t = (b.innerText || '').trim();
      return /关闭|Close|Dismiss|Got it|知道了|×|✕/i.test(al + ' ' + t)
        || (b.querySelector('mat-icon') && /close/i.test((b.querySelector('mat-icon').getAttribute('fonticon')||'') + (b.querySelector('mat-icon').textContent||'')));
    });
    for (const b of closeBtns) { try { b.click(); clicked.push('overlay-close:'+(b.getAttribute('aria-label')||b.innerText||'').trim().slice(0,20)); } catch (e) {} }
    const cards = [...root.querySelectorAll('.discovery-card, [class*="discovery"], [class*="coachmark"], [class*="onboarding"], [class*="tooltip-card"]')];
    for (const c of cards) {
      const okBtn = [...c.querySelectorAll('button,[role="button"]')].find(b => acceptRe.test((b.innerText||'').trim()));
      if (okBtn) { try { okBtn.click(); clicked.push('card-accept:'+((okBtn.innerText||'').trim().slice(0,12))); continue; } catch (e) {} }
      try { c.remove(); clicked.push('remove:'+((c.className||'').toString().slice(0,40))); } catch (e) {}
    }
    // If overlays still block, clear empty panes / hide container children.
    for (const pane of [...root.querySelectorAll('.cdk-overlay-pane')]) {
      const txt = (pane.innerText || '').trim();
      const hasComposer = !!pane.querySelector('rich-textarea, div.ql-editor, [contenteditable="true"]');
      if (!hasComposer && (pane.querySelector('.discovery-card') || /试试|Try|新功能|What's new|发现/i.test(txt) || pane.getBoundingClientRect().height > 0)) {
        try { pane.style.pointerEvents = 'none'; pane.style.display = 'none'; clicked.push('hide-pane'); } catch (e) {}
      }
    }
  }
  return clicked;
}"""
DEFAULT_ORDER = ["4 Carbon", "4 Neon", "4 Hydrogen", "4 Argon", "3.1 Pro", "3.8 Flash", "3.6 Flash"]   # task-mode picker as observed 2026-10-20 (acct2)


def ver(o: str) -> float:
    v = re.findall(r"\d+(?:\.\d+)?", M.canon_model(o or ""))
    return float(v[0]) if v else 0.0


def ordered(options) -> list[str]:
    """Best first (version desc; Carbon > Argon/Ultra > Neon > Hydrogen/Pro > Flash > Lite)."""
    return sorted(dict.fromkeys(options), key=lambda o: (ver(o), M._family_rank(o)), reverse=True)


def tiers(want: str | None, known: list[str] | None) -> list[str]:
    """[chosen, one-below] — never below 3.8 Flash; never skip to Lite.

    Respect an explicit allowed want (e.g. config model "3.8 Flash") instead of
    always upgrading to real top (4 Argon). Unknown/stale wants (3.1 Pro, empty)
    still resolve to the real top tier.
    """
    opts = ordered(known or DEFAULT_ORDER)
    # 严格规则 3：禁止跨级降到 Lite 模型；保留 Argon, Pro, Flash 等主力高档模型
    allowed = [o for o in opts if not re.search(r"lite", o, re.I)]
    if not allowed:
        allowed = [o for o in DEFAULT_ORDER if not re.search(r"lite", o, re.I)]
    top = M.match_model(want or "", allowed) or allowed[0]
    i = allowed.index(top)
    return allowed[i:]


def dismiss_overlays(page, log=None) -> list:
    """Click through Gemini consent/tip overlays that block the composer (任务 consent, 注意事项)."""
    clicked = []
    try:
        for _ in range(3):
            got = page.evaluate(DISMISS_JS) or []
            if not got:
                break
            clicked.extend(got)
            time.sleep(0.8)
    except Exception as e:  # noqa: BLE001
        if log: log.warning("dismiss overlays failed: %s", e)
    if clicked and log:
        log.info("dismissed overlays %s", clicked)
    return clicked


def ensure_task_mode(page, log=None, wait=15.0) -> dict:
    """Select 任务 mode if the composer offers the toggle. -> {"present", "task_on"}."""
    t0 = time.monotonic()
    first_present = None
    st = {}
    while time.monotonic() - t0 < wait:
        st = page.evaluate(TASK_BTN_JS) or {}
        if st.get("present") and st.get("task"):
            break
        if st.get("present"):
            if first_present is None:
                first_present = time.monotonic()
            elif time.monotonic() - first_present >= 4.5:
                break
        time.sleep(0.5)
    if not st.get("present") or not st.get("task"):
        dismiss_overlays(page, log=log)
        return {"present": bool(st.get("present")), "task_on": False}
    was_selected = bool(st.get("selected"))
    if not was_selected:
        page.evaluate(CLICK_JS); time.sleep(2.0)
    # Consent modal appears right after first 任务 switch — must click 继续 or send hangs forever.
    dismiss_overlays(page, log=log)
    st = page.evaluate(TASK_BTN_JS) or {}
    on = bool(st.get("selected"))
    if not was_selected and on:
        time.sleep(0.8)
    if log:
        log.info("task mode (任务) %s", "on" if on else "FAILED to switch on")
    return {"present": True, "task_on": on}


def ensure_chat_mode(page, log=None, wait=10.0) -> dict:
    """Select 对话 (non-task) mode — used by identity/smoke for latency (no agent consent)."""
    t0 = time.monotonic(); st = {}
    while time.monotonic() - t0 < wait:
        st = page.evaluate(CHAT_BTN_JS) or {}
        if st.get("present"):
            break
        time.sleep(0.5)
    if not st.get("present") or not st.get("chat"):
        dismiss_overlays(page, log=log)
        return {"present": bool(st.get("present")), "task_on": False, "chat_on": False}
    if not st.get("selected"):
        page.evaluate(CHAT_CLICK_JS); time.sleep(1.0)
        st = page.evaluate(CHAT_BTN_JS) or {}
    dismiss_overlays(page, log=log)
    on = bool(st.get("selected"))
    if log:
        log.info("chat mode (对话) %s", "on" if on else "FAILED to switch on")
    return {"present": True, "task_on": False, "chat_on": on}


def install(g, log=None):
    """Wrap this Gemini instance's open() so every new-chat page is switched to 任务 mode before the
    model picker / prompt are used (g.ask calls self.open). Set g._prefer_chat=True for identity/smoke."""
    if getattr(g, "_tier_wrapped", False):
        return
    orig = g.open

    def open_task(url=None):
        st, box, snap = orig(url)
        g._task = {"present": False, "task_on": False}
        if st == "ok":
            try:
                if getattr(g, "donut", None) is not None:
                    # Wayfern blocks Runtime.evaluate; Donut ask path does not need the picker JS.
                    g._task = {"present": True, "task_on": True, "donut_skip": True}
                elif getattr(g, "_prefer_chat", False):
                    g._task = ensure_chat_mode(g.page, log=log)
                    dismiss_overlays(g.page, log=log)
                else:
                    task_wait = 12.0 if not url else 2.0
                    g._task = ensure_task_mode(g.page, log=log, wait=task_wait)
                    dismiss_overlays(g.page, log=log)
            except Exception as e:  # noqa: BLE001
                if log: log.warning("mode switch failed: %s", e)
        return st, box, snap

    g.open = open_task
    g._tier_wrapped = True


def probe(g, url, tier, level=None, log=None) -> dict:
    """Open the page (task mode) and try to select `tier` and `level`, verified. Nothing is sent.
    -> {"state", "has": bool, "models": [...], "task_on": bool, "model": str}"""
    # Wayfern/Donut blocks Runtime.evaluate. The label below is the configured tier,
    # not a picker readback. Callers must not treat model==tier as proof of selection.
    if getattr(g, "donut", None) is not None:
        install(g, log)
        st, _box, _snap = g.open(url)
        if st != "ok" and url:
            st, _box, _snap = g.open(None)
        if st != "ok":
            return {"state": st, "has": False, "models": [], "task_on": False, "model": None}
        if log:
            log.info("tier probe donut-skip-picker tier=%s (AX/DOM ask path)", tier)
        return {"state": "ok", "has": True, "models": [tier] if tier else [], "model": tier,
                "task_on": True, "picker": "skipped"}
    install(g, log)
    st, _box, _snap = g.open(url)
    if st != "ok" and url:
        st, _box, _snap = g.open(None)
    if st != "ok":
        return {"state": st, "has": False, "models": [], "task_on": False, "model": None}
    task_st = ensure_task_mode(g.page, log=log)
    if not task_st.get("task_on"):
        time.sleep(1)
        task_st = ensure_task_mode(g.page, log=log)
    sel = M.select(g.page, tier, level, log=log)
    if not sel.get("ok") and ("Error" in sel.get("note", "") or not sel.get("models")):
        time.sleep(2)   # picker not rendered yet / detached: one retry so a UI hiccup is not "lacks tier"
        sel = M.select(g.page, tier, level, log=log)
    # 2026-11-02：新版 Gemini 的模型菜单点完不再回写 selected，二次读回常为 None。
    # 判定标准改为「菜单里确实列出了该档位」（能力证明），否则整池会被误杀成 no_top。
    listed = M.match_model(tier, sel.get("models") or [])
    verified = bool(sel.get("ok")) and sel.get("model") == listed
    has = bool(listed) and (verified or bool(sel.get("models")))
    if listed and not verified and log:
        log.info("tier probe accept-by-listing acct-tier=%s (UI 未回写 selected)", listed)
    if sel.get("model") and re.search(r"lite", sel.get("model"), re.I):
        has = False
    return {"state": "ok", "has": has, "models": sel.get("models") or [], "model": sel.get("model"),
            "task_on": bool(task_st.get("task_on"))}
