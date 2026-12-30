import time, subprocess
from web import ChatGPT

subprocess.run(['systemctl', '--user', 'stop', 'openab-chatgptweb@chatgpt-web1.service'], check=False)
time.sleep(1)

bot = ChatGPT('acct2', mode='xvfb')
bot.start()
print('Page URL after start:', bot.page.url)

prompt = '请说一个字：好'
print('Calling ask()...')

# 记录 ask 前的 snapshot
snap0 = bot.snapshot()
print('Before ask: count=%s, html_len=%d' % (snap0.get('count'), len(snap0.get('html') or '')))

st, md, conv = bot.ask(prompt, timeout=40)
print('Result st=%s, md_len=%d, conv=%s' % (st, len(md), conv))
print('Reply text:', repr(md))

# 截图保存
bot.page.screenshot(path='/home/ubuntu/ai-group-chat-deploy/chatgptweb/after_ask.png')
print('Screenshot saved.')

bot.close()
subprocess.run(['systemctl', '--user', 'start', 'openab-chatgptweb@chatgpt-web1.service'], check=False)
