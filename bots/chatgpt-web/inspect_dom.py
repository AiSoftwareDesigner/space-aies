import json, time
from web import ChatGPT

bot = ChatGPT("acct2", mode="xvfb")
bot.start()
print("Navigating to conv...")
bot.page.goto("https://chatgpt.com/c/6ae68e92-6824-83ec-bd73-7e74d151dc8c", wait_until="commit")
time.sleep(5)

# Evaluate DOM
js = """() => {
    const res = [];
    // Check all articles
    const articles = Array.from(document.querySelectorAll("article"));
    for (const a of articles) {
        res.push({
            type: "article",
            role: a.getAttribute("data-message-author-role"),
            html: a.outerHTML.slice(0, 500)
        });
    }
    // Check all divs with data-message-author-role
    const msgs = Array.from(document.querySelectorAll("[data-message-author-role]"));
    for (const m of msgs) {
        res.push({
            type: "role_div",
            role: m.getAttribute("data-message-author-role"),
            html: m.outerHTML.slice(0, 500)
        });
    }
    // Check all divs with class containing MarkdownRoot or markdown
    const mds = Array.from(document.querySelectorAll("[class*=MarkdownRoot i], [class*=markdown i]"));
    for (const md of mds) {
        res.push({
            type: "markdown_class",
            cls: md.className,
            text: md.innerText.slice(0, 300),
            html: md.outerHTML.slice(0, 500)
        });
    }
    // Check copy button
    const copyBtns = Array.from(document.querySelectorAll("button[aria-label*=Copy i], button[aria-label*=复制 i]"));
    for (const cb of copyBtns) {
        let parent = cb.parentElement;
        let p3 = parent ? parent.parentElement : null;
        let p4 = p3 ? p3.parentElement : null;
        res.push({
            type: "copy_btn_context",
            aria: cb.getAttribute("aria-label"),
            parent_html: p4 ? p4.outerHTML.slice(0, 1000) : "no p4"
        });
    }
    return res;
}"""

data = bot.page.evaluate(js)
with open("/home/ubuntu/ai-group-chat-deploy/chatgptweb/dom_inspect.json", "w", encoding="utf-8") as f:
    json.dump(data, f, ensure_ascii=False, indent=2)

print("Found elements:", len(data))
for idx, d in enumerate(data):
    print(f"[{idx}] type={d.get(type)} role={d.get(role)} cls={d.get(cls)}")
    print("  text/html snippet:", repr(d.get(text) or d.get(html) or d.get(parent_html))[:200])

bot.close()
