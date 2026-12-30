"""Model / thinking-strength selection: pure helpers (command parsing, fuzzy matching) +
UI driver for the Gemini web model picker (button data-test-id=bard-mode-menu-button).

Observed 2026-10-16 (acct1, Vietnamese UI): models "3.5 Flash-Lite", "3.8 Flash", "3.1 Pro", "4 Argon";
submenu "Cấp độ tư duy" (thinking level) with "Thấp" / "Trung bình" / "Cao" (low / medium / high).
"""
from __future__ import annotations

import re
import time

LEVELS = ["low", "medium", "high"]
LEVEL_ALIASES = {
    "low": ["低", "短", "low", "short", "thấp", "thap", "l", "fast"],
    "medium": ["中", "medium", "med", "mid", "trung bình", "trung binh", "m", "balanced"],
    "high": ["高", "high", "cao", "h", "max", "deep"],
}
LEVEL_ZH = {"low": "低", "medium": "中", "high": "高"}
# zh-CN Gemini UI machine-translates model names ("Flash-Lite" -> 手电筒, "Argon" -> 氩气 ...).
# Map them back so reports, matching and ranking use the real names. Longest first.
MODEL_ZH = [("手电筒", "Flash-Lite"), ("闪光灯", "Flash"), ("闪电", "Flash"), ("专业版", "Pro"),
            ("碳", "Carbon"), ("氖", "Neon"), ("氢", "Hydrogen"), ("氦", "Helium"),
            ("氩气", "Argon"), ("超级版", "Ultra"),
            ("Ajuda no dia a dia", "Hydrogen"), ("Análise mais profunda", "Neon"), ("Analise mais profunda", "Neon")]
LEVEL_UI_ZH = [("短的", "低"), ("低的", "低"), ("中等的", "中"), ("中等", "中"), ("高的", "高")]


def canon_model(s: str | None) -> str:
    s = s or ""
    for zh, en in MODEL_ZH:
        s = s.replace(zh, en)
    return re.sub(r"\s+", " ", s).strip()


def canon_level_text(s: str | None) -> str:
    s = (s or "").strip()
    for zh, rep in LEVEL_UI_ZH:
        if s.startswith(zh):
            return rep + s[len(zh):]
    return s
CMD_MODEL = re.compile(r"^\s*模型\s*[:：]\s*(.+?)\s*$", re.M)
CMD_LEVEL = re.compile(r"^\s*(?:强度|思考强度|思考)\s*[:：]\s*(.+?)\s*$", re.M)
CMD_LIST = re.compile(r"^\s*模型列表\s*$", re.M)
CMD_SET = re.compile(r"^\s*(?:请|请你|请您)?\s*(?:把|将)?\s*(?:模型|思考|思考强度|思考等级|强度)\s*(?:调整|修改|切换|设|设置|调)?\s*(?:为|成|到|:：)\s*(.+?)\s*$", re.M)


def norm_level(s: str | None) -> str | None:
    t = (s or "").strip().lower()
    for k, al in LEVEL_ALIASES.items():
        if t in al or t == k:
            return k
    for k, al in LEVEL_ALIASES.items():   # "中等", "高强度", "Trung bình Độ sâu cân bằng"
        if any(len(a) > 1 and a in t for a in al) or (t[:1] in ("低", "中", "高") and LEVEL_ZH[k] == t[:1]):
            return k
    return None


def parse_commands(text: str) -> dict:
    """-> {"model": str|None, "level": str|None, "bad_level": str|None, "list": bool, "rest": str}"""
    t = re.sub(r"<@[A-Z0-9]+>", "", text or "")
    out = {"model": None, "level": None, "bad_level": None, "list": bool(CMD_LIST.search(t))}
    m = CMD_MODEL.search(t)
    if m:
        out["model"] = m.group(1).strip()
    m = CMD_LEVEL.search(t)
    if m:
        out["level"] = norm_level(m.group(1))
        if not out["level"]:
            out["bad_level"] = m.group(1).strip()
    if not out["model"] and not out["level"] and not out["bad_level"]:
        m = CMD_SET.search(t)
        if m:
            val = m.group(1).strip()
            lvl = norm_level(val)
            if lvl:
                out["level"] = lvl
            else:
                out["model"] = val
    rest = CMD_LIST.sub("", CMD_SET.sub("", CMD_LEVEL.sub("", CMD_MODEL.sub("", t))))
    out["rest"] = rest.strip()
    return out


def _key(s: str) -> str:
    s = canon_model(s).lower().replace("gemini", " ")
    return re.sub(r"[\s_\-]+", " ", s).strip()


_MODEL_LINE_RE = re.compile(
    r"(?:\b(?:hydrogen|helium|neon|carbon|argon|ultra|pro|flash(?:-lite)?|lite|auto)\b|\d+(?:\.\d+)?\s+[a-z])",
    re.I,
)


def _looks_like_model(s: str | None) -> bool:
    return bool(_MODEL_LINE_RE.search(canon_model(s or "")))


def _same_model(a: str | None, b: str | None) -> bool:
    if not a or not b:
        return False
    ka, kb = _key(a), _key(b)
    if ka == kb:
        return True
    va, vb = re.findall(r"\d+(?:\.\d+)?", ka), re.findall(r"\d+(?:\.\d+)?", kb)
    wa, wb = set(re.findall(r"[a-z]+", ka)), set(re.findall(r"[a-z]+", kb))
    return bool(wa and wa == wb and (not va or not vb or va == vb))


def _family_rank(o: str) -> int:
    s = canon_model(o)
    if re.search(r"\bauto\b", s, re.I):
        return -1
    if re.search(r"lite", s, re.I):
        return 0
    if re.search(r"flash", s, re.I):
        return 1
    if re.search(r"\bcarbon\b", s, re.I):
        return 5
    if re.search(r"\b(argon|ultra)\b", s, re.I):
        return 4
    if re.search(r"\bneon\b", s, re.I):
        return 3
    return 2


def match_model(query: str, options: list[str]) -> str | None:
    """Fuzzy: exact > same family words > version+words > query inside label > major version.
    "Gemini 4" -> "4 Argon", "pro" -> "3.1 Pro", "flash" -> "3.8 Flash" (not Flash-Lite)."""
    if not query or not options:
        return None
    q = _key(query)
    ver = lambda k: re.findall(r"\d+(?:\.\d+)?", k)
    words = lambda k: set(re.findall(r"[a-z]+", k))
    keys = {o: _key(o) for o in options}
    qv, qw = ver(q), words(q)
    for o, k in keys.items():
        if k == q:
            return o
    if qw:
        same = [o for o, k in keys.items() if words(k) == qw and (not qv or not ver(k) or ver(k)[:1] == qv[:1] or
                                                                   ver(k)[0].split(".")[0] == qv[0].split(".")[0])]
        if same:
            return same[0]
    for o, k in keys.items():
        if qv and ver(k) and ver(k)[0] == qv[0] and (not qw or qw & words(k)):
            return o
    for o, k in keys.items():
        if q in k:
            return o
    if qv:
        for o, k in keys.items():
            if ver(k) and ver(k)[0].split(".")[0] == qv[0].split(".")[0] and (not qw or qw & words(k)):
                return o
    return None


def top_model(options: list[str]) -> str | None:
    """Highest version; on ties prefer Carbon > Argon/Ultra > Neon > Hydrogen/Pro > Flash > Lite."""
    def score(o):
        o = canon_model(o)
        v = re.findall(r"\d+(?:\.\d+)?", o)
        return (float(v[0]) if v else 0.0, _family_rank(o))
    return max(options, key=score) if options else None


def fallback_model(cur: str | None, options: list[str]) -> str | None:
    """Next best model below `cur` (by the top_model ordering), e.g. 4 Argon -> 3.1 Pro. Never Lite/Flash
    when a Pro-class option exists below."""
    rest = [o for o in options if o != cur]
    if cur in options:
        order = sorted(options, key=lambda o: (float((re.findall(r"\d+(?:\.\d+)?", o) or ["0"])[0]), _family_rank(o)))
        lower = order[:order.index(cur)]
        pro = [o for o in lower if not re.search(r"flash|lite|\bauto\b", o, re.I)]
        return (pro or [None])[-1]
    return top_model(rest)


def resolve_default(want: str, options: list[str]) -> tuple[str | None, bool]:
    """-> (option, exact). Falls back to the top model when `want` is not offered."""
    m = match_model(want, options)
    return (m, True) if m else (top_model(options), False)


# ---------------- UI driver ----------------
_VIS_JS = (
    "el => { "
    "const r = el.getBoundingClientRect(); "
    "if (!r || r.width <= 0 || r.height <= 0 || r.x < -100) return false; "
    "if (typeof el.checkVisibility === 'function' && "
    "!el.checkVisibility({checkOpacity: true, checkVisibilityCSS: true})) return false; "
    "const cs = getComputedStyle(el); "
    "return cs.display !== 'none' && cs.visibility !== 'hidden' && parseFloat(cs.opacity || '1') > 0; }"
)


def loc_visible(loc) -> bool:
    """Visibility check immune to Chrome 145 `display: contents` ancestor false-negatives."""
    try:
        if loc.is_visible():
            return True
    except Exception:
        return False
    try:
        return bool(loc.evaluate(_VIS_JS, timeout=500))
    except Exception:
        return False

PICKER = "[data-test-id=bard-mode-menu-button]"
OPTION = "[data-test-id^=bard-mode-option]"
MENU_ITEM_SEL = "gem-menu-item, [role=menuitem], [role=menuitemradio], [data-test-id^=bard-mode-option]"
ITEMS_JS = f"""() => Array.from(document.querySelectorAll({MENU_ITEM_SEL!r}))
  .filter(e => e.offsetParent !== null || (e.getBoundingClientRect && e.getBoundingClientRect().width > 0 && e.getBoundingClientRect().height > 0))
  .map((e, i) => {{ const l = e.querySelector('.label');
     const lines = (e.innerText || '').split('\\n').map(s => s.trim()).filter(Boolean);
     const dt = e.getAttribute('data-test-id') || '';
     const locked = !!(e.disabled || e.hasAttribute('disabled') || e.getAttribute('aria-disabled') === 'true' || /upsell/i.test(dt));
     return {{i, dt, label: (l ? l.innerText : (lines[0] || '')).trim(),
             text: e.innerText.trim().replace(/\\s+/g, ' '),
             lines, locked,
             selected: /(^|\\s)selected(\\s|$)/.test(e.className || '') || e.getAttribute('aria-checked') === 'true'}}; }})"""


def _items(page):
    out = page.evaluate(ITEMS_JS)
    for x in out:
        is_mod = x.get("dt", "").startswith("bard-mode-option")
        f = canon_model if is_mod else canon_level_text
        x["label"], x["text"] = f(x.get("label")), f(x.get("text"))
        x["locked"] = bool(x.get("locked"))
        if is_mod and not _looks_like_model(x["label"]):
            cand_lines = [canon_model(ln) for ln in (x.get("lines") or []) if ln and ln.strip()]
            picked = next((ln for ln in cand_lines if _looks_like_model(ln) and re.search(r"\d", ln)), None)
            if not picked:
                picked = next((ln for ln in cand_lines if _looks_like_model(ln)), None)
            if picked:
                x["label"] = picked
    return out


def _force_click(loc, timeout_ms: int) -> None:
    try:
        loc.click(timeout=timeout_ms, force=True)
    except TypeError:
        loc.click(timeout=timeout_ms)


def _open(page, timeout=3):
    page.keyboard.press("Escape")
    btn = page.locator(PICKER)
    t0 = time.monotonic()
    while not (btn.count() and loc_visible(btn.first)):
        if time.monotonic() - t0 > 1.2:
            return False
        time.sleep(0.2)
    try:
        _force_click(btn.first, 5000)
    except Exception:  # noqa: BLE001
        time.sleep(1); _force_click(btn.first, 5000)
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if page.locator(OPTION).count():
            return True
        time.sleep(0.3)
    return False


MARK_JS = f"""(i) => {{ document.querySelectorAll('[data-gw-pick]').forEach(e => e.removeAttribute('data-gw-pick'));
  const a = Array.from(document.querySelectorAll({MENU_ITEM_SEL!r}))
    .filter(e => e.offsetParent !== null || (e.getBoundingClientRect && e.getBoundingClientRect().width > 0 && e.getBoundingClientRect().height > 0));
  if (!a[i]) return false; a[i].setAttribute('data-gw-pick', '1'); return true; }}"""


def _click_item(page, idx):
    for attempt in range(3):   # menus re-render (element detached) right after navigation
        try:
            if page.evaluate(MARK_JS, idx):
                _force_click(page.locator("[data-gw-pick]").first, 3500)
            break
        except Exception:  # noqa: BLE001
            time.sleep(0.4)
    time.sleep(0.45)


def read_state(page, *, read_levels: bool = True) -> dict:
    """Open the picker and read {models, model, level_toggle, levels, level}. Leaves menu closed."""
    st = {"models": [], "model": None, "levels": [], "level": None, "picker": False}
    btn = page.locator(PICKER)
    btn_text = ""
    try:
        if btn.count() and loc_visible(btn.first):
            btn_text = canon_model(btn.first.inner_text().strip())
    except Exception:
        pass
    if not _open(page):
        return st
    st["picker"] = True
    items = _items(page)
    mods = [x for x in items if x["dt"].startswith("bard-mode-option")]
    unlocked = [x for x in mods if not x.get("locked")]
    st["models"] = [x["label"] for x in unlocked]
    st["locked_models"] = [x["label"] for x in mods if x.get("locked")]
    st["model"] = next((x["label"] for x in mods if x["selected"]), None)
    if not st["model"] and btn_text and st["models"]:
        st["model"] = match_model(btn_text, st["models"]) or next((o for o in st["models"] if _same_model(btn_text, o)), None)
    toggles = [x for x in items if not x["dt"].startswith("bard-mode-option")]
    if read_levels and toggles:
        _click_item(page, toggles[-1]["i"])
        after = _items(page)
        lv = [x for x in after if not x["dt"].startswith("bard-mode-option") and x["i"] > toggles[-1]["i"]]
        st["levels"] = [x["text"] for x in lv]
        sel = next((x for x in lv if x["selected"]), None)
        st["level"] = norm_level(sel["label"]) if sel else None
        st["level_items"] = lv
    page.keyboard.press("Escape"); time.sleep(0.15)
    return st


def _button_label(page) -> str:
    """First line of the picker button, canonicalized. Empty if the button is not on screen."""
    btn = page.locator(PICKER)
    if not (btn.count() and loc_visible(btn.first)):
        return ""
    raw = btn.first.inner_text(timeout=1500) or ""
    return canon_model(raw.split("\n")[0].strip())


def select(page, model: str | None, level: str | None, log=None) -> dict:
    """Select model and thinking level, then re-read to verify. Never raises for UI drift."""
    res = {"ok": False, "model": None, "level": None, "models": [], "levels": [], "note": "", "assumed": False}
    clicked = None
    target = None
    try:
        # Button already shows the exact model we want: skip the menu. Opening it
        # three times costs ~40s and the new UI often never writes `selected`.
        shown = ""
        try:
            shown = _button_label(page)
        except Exception:
            shown = ""
        if model and shown and _same_model(shown, model) and (level not in LEVELS):
            norm_shown = canon_model(model) if (not re.search(r"\d", shown) and re.search(r"\d", model)) else shown
            res.update(ok=True, model=norm_shown, level=None, models=[norm_shown], assumed=True, note="button-already")
            if log:
                log.info("model select want=%s/%s got=%s/%s ok=%s %s",
                         model, level, res["model"], res["level"], res["ok"], res["note"])
            return res
        need_lvl = level in LEVELS
        st = read_state(page, read_levels=need_lvl)
        res.update(models=st["models"], levels=st["levels"], model=st["model"], level=st["level"])
        if not st["picker"]:
            res["note"] = "no model picker"; return res
        if model:
            target = match_model(model, st["models"])
            if not target:
                res["note"] = f"model {model!r} not offered"
            elif target != st["model"] and _open(page):
                items = _items(page)
                it = next(x for x in items if x["dt"].startswith("bard-mode-option") and not x.get("locked") and x["label"] == target)
                _click_item(page, it["i"]); clicked = target; page.keyboard.press("Escape")
        if need_lvl and st["levels"]:
            st2 = read_state(page, read_levels=True)
            if st2["level"] != level and _open(page):
                items = _items(page)
                toggles = [x for x in items if not x["dt"].startswith("bard-mode-option")]
                _click_item(page, toggles[-1]["i"])
                lv = [x for x in _items(page) if not x["dt"].startswith("bard-mode-option") and x["i"] > toggles[-1]["i"]]
                pick = next((x for x in lv if norm_level(x["label"]) == level), None)
                if pick is None and len(lv) == 3:
                    pick = lv[LEVELS.index(level)]
                if pick:
                    _click_item(page, pick["i"])
                page.keyboard.press("Escape")
        # Fast-path verification when no level tuning is needed: check button label directly
        # instead of paying a 3rd menu open+close round-trip (~3-5s saved).
        if not need_lvl:
            shown2 = ""
            try:
                shown2 = _button_label(page)
            except Exception:
                shown2 = ""
            opts_all = res["models"] or st["models"]
            matched_fast = match_model(shown2, opts_all) if shown2 else None
            if matched_fast and (not model or (target and (_same_model(matched_fast, target) or matched_fast == target))):
                res["model"] = matched_fast
                res["ok"] = True
                res["note"] = "fast-button-verified"
                if log:
                    log.info("model select want=%s/%s got=%s/%s ok=%s %s",
                             model, level, res["model"], res["level"], res["ok"], res["note"])
                return res
            if clicked and clicked in opts_all and (not model or (target and (_same_model(clicked, target) or clicked == target))):
                res["model"] = clicked
                res["assumed"] = True
                res["ok"] = True
                res["note"] = "fast-assumed-by-click"
                if log:
                    log.info("model select want=%s/%s got=%s/%s ok=%s %s",
                             model, level, res["model"], res["level"], res["ok"], res["note"])
                return res
        fin = read_state(page, read_levels=need_lvl)
        res.update(model=fin["model"], level=fin["level"], models=fin["models"] or res["models"],
                   levels=fin["levels"] or res["levels"])
        # 2026-11-02: 新版 Gemini 选择器点完后常常不再给 selected 标记，二次读回 model=None。
        # 先用选择器按钮上的文字兜底，再退回「刚点成功的目标」并标记 assumed。
        if not res["model"]:
            try:
                btn = page.locator(PICKER)
                if btn.count():
                    txt = canon_model(btn.first.inner_text().strip())
                    opts = res["models"] or st["models"]
                    m2 = match_model(txt, opts) or next((o for o in opts if _same_model(txt, o)), None)
                    if m2:
                        res["model"] = m2
                        res["note"] = (res["note"] + " " if res["note"] else "") + "verified-by-button"
            except Exception:
                pass
        if not res["model"] and target and st.get("model") == target:
            # 选择器本来就停在该档位：二次读回失败不应判成「没有该档位」
            res["model"] = target
            res["assumed"] = True
            res["note"] = (res["note"] + " " if res["note"] else "") + "already-selected"
        if not res["model"] and clicked and clicked in (res["models"] or st["models"]):
            res["model"] = clicked
            res["assumed"] = True
            res["note"] = (res["note"] + " " if res["note"] else "") + "assumed-by-click"
        want_opt = match_model(model, fin["models"]) if model else None
        model_ok = (not model) or (bool(want_opt) and bool(res["model"]) and (_same_model(res["model"], want_opt) or res["model"] == want_opt))
        level_ok = (level not in LEVELS or not fin["levels"] or fin["level"] == level)
        res["ok"] = bool(model_ok and level_ok)
    except Exception as e:  # noqa: BLE001
        res["note"] = f"{type(e).__name__}: {str(e)[:150]}"
        try: page.keyboard.press("Escape")
        except Exception: pass
    if log:
        log.info("model select want=%s/%s got=%s/%s ok=%s %s", model, level, res["model"], res["level"], res["ok"], res["note"])
    return res
