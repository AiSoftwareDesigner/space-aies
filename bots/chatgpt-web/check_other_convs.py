from web import ChatGPT

bot = ChatGPT("acct2", mode="xvfb")
bot.start()

# Click on one of the conversations in the sidebar
# Find sidebar links
links = bot.page.locator("nav a[href*=/c/]").all()
print("Found sidebar conv links:", len(links))
for i in range(min(5, len(links))):
    href = links[i].get_attribute("href")
    title = links[i].inner_text().replace("\n", " ")
    print(f"[{i}] {title} -> {href}")

if len(links) > 1:
    target_link = links[1].get_attribute("href") # e.g. "回复数字999"
    full_url = "https://chatgpt.com" + target_link
    print("Navigating to:", full_url)
    bot.page.goto(full_url, wait_until="domcontentloaded")
    bot.page.wait_for_timeout(6000)
    
    # Check text of messages
    msgs = bot.page.locator("[data-message-author-role], [data-markdown-text-style=assistant-message], .MarkdownRoot-rZKhxa, [class*=MarkdownRoot]").all()
    print("Found message nodes in this conversation:", len(msgs))
    for m in msgs:
        print("  role/class:", m.get_attribute("data-message-author-role"), m.get_attribute("class"))
        print("  text:", repr(m.inner_text()[:200]))

bot.close()
