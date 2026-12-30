import time
from web import ChatGPT

bot = ChatGPT("acct2", mode="xvfb")
bot.start()
st, box, snap = bot.open(None)
print("Opened st:", st)

print("Waiting 10s for full hydration...")
time.sleep(10)

# Check composer elements
eval_res = bot.page.evaluate("""() => {
    const res = {};
    const textareas = Array.from(document.querySelectorAll("textarea, div[contenteditable=true]"));
    res.inputs = textareas.map(t => ({
        tag: t.tagName,
        id: t.id,
        cls: t.className,
        visible: !!(t.offsetWidth || t.offsetHeight)
    }));
    const btns = Array.from(document.querySelectorAll("button"));
    res.buttons = btns.map(b => ({
        aria: b.getAttribute("aria-label"),
        testid: b.getAttribute("data-testid"),
        disabled: b.disabled,
        ariaDisabled: b.getAttribute("aria-disabled"),
        hasSvg: !!b.querySelector("svg"),
        svgSnippet: b.querySelector("svg") ? b.querySelector("svg").outerHTML.slice(0, 80) : null
    })).filter(b => b.aria || b.testid || b.hasSvg);
    return res;
}""")

import json
print(json.dumps(eval_res, indent=2, ensure_ascii=False))

# Now test typing into the visible input
vis_input = [inp for inp in eval_res.get("inputs", []) if inp.get("visible")]
print("Visible inputs:", vis_input)

if vis_input:
    inp_sel = "#" + vis_input[0]["id"] if vis_input[0].get("id") else vis_input[0]["tag"].lower()
    print("Typing into:", inp_sel)
    loc = bot.page.locator(inp_sel).first
    loc.fill("你好，请只回复数字 888", force=True)
    time.sleep(1)
    # Check buttons again
    btns_after = bot.page.evaluate("""() => {
        return Array.from(document.querySelectorAll("button")).map(b => ({
            aria: b.getAttribute("aria-label"),
            testid: b.getAttribute("data-testid"),
            disabled: b.disabled,
            ariaDisabled: b.getAttribute("aria-disabled")
        })).filter(b => b.aria && (b.aria.includes("发送") || b.aria.toLowerCase().includes("send")));
    }""")
    print("Send buttons after fill:", btns_after)

bot.page.screenshot(path="/home/ubuntu/ai-group-chat-deploy/chatgptweb/after_fill_check.png")
bot.close()
