import json
from web import ChatGPT

bot = ChatGPT("acct2", mode="xvfb")
bot.start()
bot.page.goto("https://chatgpt.com/c/6ae68e92-6824-83ec-bd73-7e74d151dc8c", wait_until="domcontentloaded")
bot.page.wait_for_timeout(6000)

info = bot.page.evaluate("""() => {
    const copyBtn = document.querySelector("button[aria-label*=Copy i], button[aria-label*=复制 i]");
    let turn = copyBtn ? copyBtn.closest("[data-message-id], [data-testid*=conversation-turn], div.group") : null;
    return {
        hasCopy: !!copyBtn,
        turnTag: turn ? turn.tagName : null,
        turnClass: turn ? turn.className : null,
        turnHTML: turn ? turn.outerHTML : null,
        mainHTML: document.querySelector("main") ? document.querySelector("main").innerHTML : ""
    };
}""")

print("hasCopy:", info.get("hasCopy"))
print("turnTag:", info.get("turnTag"))
print("turnClass:", info.get("turnClass"))

content = info.get("turnHTML") or info.get("mainHTML") or ""
print("Saving content len:", len(content))
with open("/home/ubuntu/ai-group-chat-deploy/chatgptweb/turn.html", "w", encoding="utf-8") as f:
    f.write(content)

bot.close()
