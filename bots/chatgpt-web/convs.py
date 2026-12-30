"""Slack 线程 ↔ ChatGPT 网页会话 的绑定关系（一个线程一个会话，换号也不丢上下文）。

为什么要按账号分别保存：
    网页会话是绑在 ChatGPT 账号上的，acct4 的 /c/xxx 在 acct5 里打不开。所以线程在哪个账号上
    聊过，就把那条会话记在那个账号名下；号额度用完换到下个号时，用本机 memory/ 里的记录给新号
    补一段「复述」，之后新号也有自己的会话，再切回来还能接着用它原来的会话。

threads.json 里每个 key 的结构（向后兼容旧的 {"url", "last_ts", "acct"}）：
    {
      "acct": "acct4",                       # 最近一次成功回答的账号
      "url": "https://chatgpt.com/c/...",    # 最近一次成功回答的会话（兼容老字段）
      "last_ts": "1793...",                  # 最近一次成功回答时已消费到的 Slack 消息 ts
      "at": 1793...,
      "convs": {
        "acct4": {"url": "https://chatgpt.com/c/...", "last_ts": "1793...", "at": 1793..., "turns": 3}
      },
      "model_used": {"model": "GPT-5 Thinking", "level": "high"}
    }
"""
from __future__ import annotations

import time


def entry(info: dict | None, acct: str):
    """(conv_url, last_ts) —— 该线程在 `acct` 上已有的会话；没有则 (None, None)。"""
    info = info or {}
    convs = info.get("convs") or {}
    got = convs.get(acct)
    if isinstance(got, str):                       # 早期只存 url 的格式
        return got, info.get("last_ts")
    if isinstance(got, dict) and got.get("url"):
        return got.get("url"), got.get("last_ts")
    # 兼容旧数据：只有单个 url + 单个 acct 时，说明这条会话属于那个账号
    if not convs and info.get("url") and info.get("acct") == acct:
        return info.get("url"), info.get("last_ts")
    return None, None


def known(info: dict | None) -> dict:
    """{acct: (url, last_ts)} —— 该线程在所有账号上的会话。"""
    info = info or {}
    out = {}
    for acct in (info.get("convs") or {}):
        url, ts = entry(info, acct)
        if url:
            out[acct] = (url, ts)
    if not out and info.get("url") and info.get("acct"):
        out[info["acct"]] = (info["url"], info.get("last_ts"))
    return out


def update(rec: dict, acct: str, url: str | None, ts: str, ok: bool = True,
           model_used: dict | None = None, now: float | None = None) -> dict:
    """把本轮结果写进 threads.json 的线程记录里（就地在 `rec` 上改并返回）。

    ok=False（超时/额度/未就绪）：保留原有会话和 last_ts —— 这一条消息还没答，
    下次换号或重试时必须还能看到它；绝不能像旧实现那样把 url 清空。
    """
    now = now or time.time()
    rec = rec if isinstance(rec, dict) else {}
    convs = rec.get("convs")
    if not isinstance(convs, dict):
        convs = {}
        # 迁移旧结构
        if rec.get("url") and rec.get("acct"):
            convs[rec["acct"]] = {"url": rec["url"], "last_ts": rec.get("last_ts"), "at": rec.get("at") or now}
    rec["convs"] = convs
    if ok and url:
        prev = convs.get(acct) if isinstance(convs.get(acct), dict) else {}
        rec["convs"] = convs = dict(convs)
        convs[acct] = {"url": url, "last_ts": str(ts), "at": now,
                       "turns": int(prev.get("turns") or 0) + 1}
        rec["url"] = url
        rec["last_ts"] = str(ts)
        rec["acct"] = acct
    elif ok and not url:
        # 老接口偶尔拿不到会话 URL：保留旧会话，只推进 ts
        rec["last_ts"] = str(ts)
        rec["acct"] = acct
    rec["at"] = now
    if model_used:
        rec["model_used"] = dict(model_used)
    return rec


def drop(rec: dict, acct: str) -> dict:
    """丢掉某个账号上被证实坏掉的会话（保留其它账号的）。"""
    convs = (rec or {}).get("convs")
    if isinstance(convs, dict) and acct in convs:
        convs = dict(convs)
        convs.pop(acct, None)
        rec["convs"] = convs
    if (rec or {}).get("acct") == acct:
        rec["url"] = None
    return rec


def summary(rec: dict | None) -> str:
    """给日志/看板看的一行摘要。"""
    convs = known(rec)
    if not convs:
        return "无会话"
    return "、".join(f"{a}:{u.rsplit('/', 1)[-1][:8]}" for a, (u, _t) in convs.items())
