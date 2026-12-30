#!/usr/bin/env python3
"""Diagnose login.live.com page: dump DOM inputs/title/html head (no screenshots)."""
import json
import os
import sys
import time
from pathlib import Path

PROXY = "http://127.0.0.1:7890"


def main():
    from playwright.sync_api import sync_playwright

    url = sys.argv[1] if len(sys.argv) > 1 else "https://login.live.com/"
    with sync_playwright() as pw:
        b = pw.chromium.launch(
            headless=True,
            proxy={"server": PROXY, "bypass": "127.0.0.1,localhost"},
            args=["--disable-blink-features=AutomationControlled", "--no-sandbox", "--disable-dev-shm-usage"],
            ignore_default_args=["--enable-automation"],
        )
        ctx = b.new_context(locale="en-US", user_agent=None)
        page = ctx.new_page()
        page.add_init_script("Object.defineProperty(navigator,'webdriver',{get:()=>undefined});")
        try:
            r = page.goto(url, timeout=45000, wait_until="commit")
            print("resp", r.status if r else None, "->", page.url, flush=True)
            page.wait_for_timeout(6000)
            print("url", page.url, flush=True)
            print("title", (page.title() or "")[:100], flush=True)
            frames=[{"url":f.url,"name":f.name,"inputs":len(f.query_selector_all("input"))} for f in page.frames]
            print("frames", json.dumps(frames, ensure_ascii=False), flush=True)
            for f in page.frames:
                try:
                    n=f.query_selector_all("input")
                    if n:
                        print("frame",f.url,"inputs",[ (i.get_attribute('type'),i.get_attribute('name')) for i in n[:6]], flush=True)
                except Exception: pass
            info = page.evaluate(
                """() => ({
                    inputs: [...document.querySelectorAll('input')].map(i => i.type+':'+(i.name||i.id||'')),
                    forms: document.forms.length,
                    bodyLen: (document.body?.innerText||'').length,
                    text: (document.body?.innerText||'').slice(0,300),
                    htmlHead: document.documentElement.outerHTML.slice(0, 400)
                })"""
            )
            print(json.dumps(info, ensure_ascii=False), flush=True)
        finally:
            ctx.close()
            b.close()


if __name__ == "__main__":
    main()
