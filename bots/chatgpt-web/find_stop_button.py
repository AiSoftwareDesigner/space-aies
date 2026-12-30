import time
from web import ChatGPT

bot = ChatGPT("acct2", mode="xvfb")
bot.start()
st, box, snap = bot.open(None) # fresh new chat
print("Opened fresh chat st:", st)

# Type a prompt that takes some time to answer, e.g. write a 500 word poem
prompt = "请写一首关于秋天落叶的500字长诗，详细描绘四季变换。"
box.fill(prompt, force=True)
time.sleep(1)

# Click send button
send_btn = bot.page.locator("button[data-testid=send-button], button[aria-label*=Send i], button[aria-label*=发送]").first
print("Clicking send...")
send_btn.click()

# Check buttons immediately and for next 10 seconds
print("Watching for stop button...")
for sec in range(10):
    time.sleep(1)
    btns = bot.page.evaluate("""() => {
        return Array.from(document.querySelectorAll("button")).map(b => {
            const svg = b.querySelector("svg");
            return {
                text: (b.innerText || "").trim(),
                aria: b.getAttribute("aria-label"),
                testid: b.getAttribute("data-testid"),
                cls: b.className,
                rectCount: svg ? svg.querySelectorAll("rect").length : 0,
                pathCount: svg ? svg.querySelectorAll("path").length : 0,
                html: b.outerHTML.slice(0, 300)
            };
        }).filter(b => b.rectCount > 0 || (b.aria && b.aria.includes("停止")) || (b.testid && b.testid.includes("stop")) || b.cls.includes("stop"));
    }""")
    print(f"[{sec}s] Matched stop-like buttons: {len(btns)}")
    for b in btns:
        print("  ->", b)
    if btns:
        break

bot.page.screenshot(path="/home/ubuntu/ai-group-chat-deploy/chatgptweb/stop_test.png")
bot.close()
