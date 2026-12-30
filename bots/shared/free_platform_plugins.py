#!/usr/bin/env python3
"""Modular Plugin Registry & Lifecycle Manager for Free-Quota AI Model Platforms.

Each free-quota platform (`aistudio`, `onemin`, `apinex`, `zemith`, `parallax`, `overchat`)
is packaged as an optional plugin with its own manifest (`plugins/free-platforms/<id>/plugin.json`)
and persisted installation state (`state/free_platform_plugins.json`).

When a plugin is NOT installed:
  - It is excluded from active `PoolsTab` pool tabs (`list_all_pools`) and automatic Gmail onboarding.
  - Its models are hidden from `free-pool-gateway (:8048)` and `wb-gateway (:8046)` `/v1/models` & `/routing`.
  - Any previously saved account tokens/profiles remain intact on disk so re-installing restores them immediately.

When a plugin IS installed:
  - Its account pool appears in `PoolsTab` and `EmailDirectoryTab`.
  - Its free models immediately mount into `:8048` and `:8046` via hot reload.
"""
from __future__ import annotations

import contextlib
import json
import os
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any

FREE_PLUGIN_ORDER: tuple[str, ...] = (
    "aistudio",
    "onemin",
    "apinex",
    "zemith",
    "parallax",
    "overchat",
)

PLUGIN_CATALOG: dict[str, dict[str, Any]] = {
    "aistudio": {
        "id": "aistudio",
        "name": "Google AI Studio",
        "short_label": "AI Studio",
        "pool_label": "Google AI Studio",
        "short_desc": "Google 官方免费 API，含 Gemini 4 / 2.5 Pro 等 10 个模型",
        "route_badge": "Google 官方免费 API",
        "category": "official_api",
        "recommended": True,
        "gateway_api_supported": True,
        "has_desktop_app": False,
        "web_only": False,
        "scheduling_mode": "api",
        "scheduling_badge": "API 直连调度 · 无独立 App",
        "app_support_note": "支持 HTTP API 接入网关 (:8048 -> :8046)，可调度给 Codex / Claude Code / Cursor / VS Code 等客户端使用（平台本身无独立桌面 App）",
        "web_only_warning": "",
        "models_count": 10,
        "gateway_prefix": "aistudio_",
        "tagline": "每个 Gmail 免费签发永久 AIzaSy... 密钥，直连官方 OpenAI 兼容接口调用 Gemini 4 Hydrogen / 3.8 Flash / 2.5 Pro",
        "daily_quota": "单号独立享有官方免费层 RPM/RPD 额度（每日太平洋午夜重置，多 Gmail 轮询线性叠加）",
        "auth_mode": "api_key",
        "auth_mode_label": "永久 API Key (AIzaSy...) · Google 一方直通",
        "urls": {
            "home_url": "https://aistudio.google.com/",
            "login_url": "https://aistudio.google.com/apikey",
            "api_key_url": "https://aistudio.google.com/apikey",
            "quota_url": "https://aistudio.google.com/rate-limit",
            "docs_url": "https://ai.google.dev/gemini-api/docs/pricing",
        },
        "gmail_import": {
            "supported": True,
            "supports_sealed_gmail": True,
            "supports_password_2fa": True,
            "supports_manual_api_key": True,
            "cookie_weaning": False,
            "cookie_policy_note": "Google 官方一方站点，共用并刷新 Master Vault 固化 Google 会话",
            "email_restriction": "支持全部个人 @gmail.com（受限企业/未成年号需开通 AI Studio 权限）",
            "automation_level": "全自动免人工：已固化 Gmail 一键打开 /apikey 自动同意条款并创建/提取 AIzaSy... 密钥",
        },
        "how_to_add_steps": [
            "方式1（最推荐）：安装插件后点击「导入已固化 Gmail」，勾选邮箱总览里已固化的 Gmail，全自动提取 AIzaSy... Key 入池。",
            "方式2（手动填 Key）：点「一键打开 API Key 网页」登录复制 AIzaSy... 密钥 -> 点「新增账号」填入邮箱与 API Key。",
            "方式3（账密自动登）：在「导入已固化 Gmail -> 账密批量导入」输入 邮箱----密码----2FA 自动登录取 Key。",
        ],
        "account_fields": [
            "绑定 Gmail 邮箱（自动分配 17901..17959 独立 Clash 代理端口）",
            "AI Studio API Key（AIzaSy 开头 39 位密钥，0600 权限加密落盘）",
            "Google SSO 固化锚点状态 & /v1beta/openai/models 探活状态",
        ],
        "free_models": [
            "aistudio_gemini-4-hydrogen",
            "aistudio_gemini-3.8-flash",
            "aistudio_gemini-3.7-flash",
            "aistudio_gemini-3.6-flash",
            "aistudio_gemini-3.5-flash",
            "aistudio_gemini-3.5-flash-lite",
            "aistudio_gemini-2.5-pro",
            "aistudio_gemini-2.5-flash",
            "aistudio_gemma-4-31b-it",
            "aistudio_gemma-4-26b-a4b-it",
        ],
    },
    "onemin": {
        "id": "onemin",
        "name": "1min.AI",
        "short_label": "1min.AI",
        "pool_label": "1min.AI",
        "short_desc": "⚠️ 极低额度 · 仅够1~3轮（不推荐，无实用意义，已默认卸载）",
        "route_badge": "极低额度 · 不推荐",
        "category": "daily_credits_api",
        "recommended": False,
        "low_quota": True,
        "low_quota_badge": "⚠️ 极低额度 · 仅够1~3轮",
        "low_quota_warning": "⚠️ 提示：模型额度太低，单号每日仅 15,000 分（Gemini Carbon 等高消耗模型输入 12 分/token、输出 60 分/token），实测重度对话仅够约 1~3 轮即耗尽或截断，没有实用意义；建议保持卸载。",
        "gateway_api_supported": True,
        "has_desktop_app": False,
        "web_only": False,
        "scheduling_mode": "api",
        "scheduling_badge": "API 可调度 · ⚠️ 极低额度仅够1~3轮",
        "app_support_note": "⚠️ 极低额度警告：该平台虽支持 HTTP API 接入 (:8048 -> :8046)，但免费积分极低，重度 Agent/Codex 对话单号仅够 1~3 轮即耗尽或被上游截断，没有实用意义，建议卸载改用高额度平台。",
        "web_only_warning": "",
        "models_count": 19,
        "gateway_prefix": "onemin_",
        "tagline": "⚠️ 不推荐（极低额度，仅够两三轮对话）：每日访问仅送 15,000 分，高阶模型按 12/60 分/token 扣费，几轮即耗尽",
        "daily_quota": "⚠️ 极低额度（不推荐）：新号仅一次 265k，日常每天首次打开网页仅送 15,000 Credits，Codex/多轮开发仅够 1~3 轮即耗尽，没有实用意义",
        "auth_mode": "api_key_or_jwt",
        "auth_mode_label": "API Key + Web JWT（取票后自动剥离 Google Cookie 防连坐）",
        "urls": {
            "home_url": "https://app.1min.ai/",
            "login_url": "https://app.1min.ai/",
            "api_key_url": "https://app.1min.ai/api",
            "quota_url": "https://app.1min.ai/free-credits",
            "docs_url": "https://docs.1min.ai/",
        },
        "gmail_import": {
            "supported": True,
            "supports_sealed_gmail": True,
            "supports_password_2fa": True,
            "supports_manual_api_key": True,
            "cookie_weaning": True,
            "cookie_policy_note": "第三方站点：完成 Google OAuth 提取持久 Key/JWT 后自动清除 *.google.* Cookie，绝不连坐 Gmail 主号",
            "email_restriction": "支持全部 @gmail.com 账号一键 Google 快捷登录",
            "automation_level": "全自动：自动点击 Log In -> Log in with Google，提取 JWT/API Key 并触发每日免费积分领取",
        },
        "how_to_add_steps": [
            "方式1（最推荐）：点击「导入已固化 Gmail」勾选任意已固化 Gmail，自动完成 Google OAuth、领每日积分并固化凭证。",
            "方式2（手动填 Key）：点「一键打开 API Key 网页」创建密钥 -> 在「新增账号」填入邮箱与 1min.AI API Key。",
            "方式3（远程桌面看网页）：点「在 :98 隔离浏览器打开网页」直接在可视化浏览器里查看积分与模型。",
        ],
        "account_fields": [
            "绑定 Gmail 邮箱（自动绑定独立 Clash 代理端口）",
            "1min.AI API Key 或 Web Bearer JWT（同时支持 /openai/v1 与 UNIFY_CHAT_WITH_AI Gemini/Claude 通道）",
            "第三方 Google Cookie 断奶状态 & 每日积分访问状态",
        ],
        "free_models": [
            "onemin_gemini-4-carbon",
            "onemin_gemini-4-argon",
            "onemin_gemini-4-neon",
            "onemin_gemini-4-hydrogen",
            "onemin_gemini-3.8-flash",
            "onemin_gemini-3.5-flash",
            "onemin_gemini-2.5-pro",
            "onemin_claude-fable-5.2",
            "onemin_claude-opus-5.5",
            "onemin_claude-sonnet-5.5",
            "onemin_claude-haiku-5.5",
            "onemin_grok-4.7",
            "onemin_gpt-6.3-astra",
            "onemin_gpt-6.2-sol",
            "onemin_gpt-6-luna",
            "onemin_deepseek-v4-pro",
            "onemin_deepseek-flash",
            "onemin_qwen4-max",
            "onemin_glm-5.3",
        ],
    },
    "apinex": {
        "id": "apinex",
        "name": "APInex",
        "short_label": "APInex",
        "pool_label": "APInex",
        "short_desc": "OpenAI 兼容免费网关，Google 登录领每日免费模型额度",
        "route_badge": "OpenAI 兼容免费网关",
        "category": "official_api",
        "recommended": True,
        "gateway_api_supported": True,
        "has_desktop_app": False,
        "web_only": False,
        "scheduling_mode": "api",
        "scheduling_badge": "API 直连调度 · 无独立 App",
        "app_support_note": "支持 OpenAI 兼容 HTTP API 接入网关 (:8048 -> :8046)，拿到 Key 后可调度给 Codex / Claude Code / Cursor / VS Code 使用（平台本身无独立桌面 App）",
        "web_only_warning": "",
        "models_count": 11,
        "gateway_prefix": "apinex_",
        "tagline": "原生 OpenAI 兼容聚合网关：Google 一键登录自动签发 sk-apx-... 密钥，提供 free/* 免费 Gemini 4 / GPT-6 / DeepSeek 模型",
        "daily_quota": "free/* 模型免费调用 + 每日签到领取额外额度",
        "auth_mode": "api_key",
        "auth_mode_label": "永久 API Key (sk-apx-...)（取票后自动剥离 Google Cookie）",
        "urls": {
            "home_url": "https://apinex.bond/overview",
            "login_url": "https://apinex.bond/login",
            "api_key_url": "https://apinex.bond/keys",
            "quota_url": "https://apinex.bond/overview",
            "docs_url": "https://apinex.bond/models",
        },
        "gmail_import": {
            "supported": True,
            "supports_sealed_gmail": True,
            "supports_password_2fa": True,
            "supports_manual_api_key": True,
            "cookie_weaning": True,
            "cookie_policy_note": "第三方站点：调用 /api/user/keys 提取 sk-apx-... 后立即剥离 *.google.* Cookie",
            "email_restriction": "仅支持个人 @gmail.com 后缀邮箱（平台限制自定义企业域名邮箱登录）",
            "automation_level": "全自动：自动勾选隐私条款 -> Continue with Google -> 自动创建/提取 sk-apx-... Key 并每日签到",
        },
        "how_to_add_steps": [
            "方式1（最推荐）：点击「导入已固化 Gmail」选择 @gmail.com 账号，自动登录并提取 sk-apx-... 密钥与签到。",
            "方式2（手动填 Key）：点「一键打开 API Key 网页」登录后复制 sk-apx-... -> 点「新增账号」填入邮箱与 API Key。",
        ],
        "account_fields": [
            "个人 @gmail.com 邮箱（自动绑定独立 Clash 代理端口 + 浏览器 UA 穿透 Cloudflare）",
            "APInex API Key（sk-apx-... 明文提取，0600 落盘）",
            "第三方 Google Cookie 断奶标记 & /v1/models 探活状态",
        ],
        "free_models": [
            "apinex_free/gemini-4-hydrogen",
            "apinex_free/gemini-3.8-flash",
            "apinex_free/gpt-6-luna",
            "apinex_free/deepseek-v4.1-flash",
            "apinex_free/deepseek-v4-pro-0813",
            "apinex_free/glm-5.3",
            "apinex_free/glm-5.3-flash",
            "apinex_free/qwen-3.8-max",
            "apinex_free/kimi-k3",
            "apinex_free/minimax-m3.1-flash",
            "apinex_free/hy4-flash",
        ],
    },
    "zemith": {
        "id": "zemith",
        "name": "Zemith",
        "short_label": "Zemith",
        "pool_label": "Zemith",
        "short_desc": "⚠️ 极低额度+仅限网页：每日 1,100 积分（仅够两三轮）",
        "route_badge": "极低额度 · 仅限网页",
        "category": "daily_web_session",
        "recommended": False,
        "low_quota": True,
        "low_quota_badge": "⚠️ 极低额度 · 仅够1~3轮",
        "low_quota_warning": "⚠️ 提示：每日仅 1,100 积分且仅限网页会话，实测仅够 1~3 轮对话，没有实用意义，建议保持卸载。",
        "gateway_api_supported": False,
        "has_desktop_app": False,
        "web_only": True,
        "scheduling_mode": "web_session",
        "scheduling_badge": "仅限网页对话 · 无 API / 无 App",
        "app_support_note": "仅限网页对话：Zemith 无官方开发者 API，也无桌面客户端 App；不支持 API 模型调度，只能通过 :98 隔离浏览器打开网页或 Web 会话 DOM 转发（易受人机验证阻断）",
        "web_only_warning": "提醒：Zemith 只能基于网页使用，无法通过官网 API Key 或厂商 App 调度模型。卸载后会从网关目录与账号池隐藏，已保存账号凭证会保留，随时可重装。",
        "models_count": 6,
        "gateway_prefix": "zemith_",
        "tagline": "海外多模型工作台：每个免费号每天自动刷新 1,100 Credits，可调 Gemini 4 Hydrogen / GPT-6 Luna / DeepSeek V4.1",
        "daily_quota": "每账号每日自动刷新 1,100 Credits（无公开开发者 Key，网关通过持久化隔离浏览器会话转发）",
        "auth_mode": "web_session",
        "auth_mode_label": "持久化 Web 会话 Cookie + localStorage（自动剥离 Google Cookie）",
        "urls": {
            "home_url": "https://www.zemith.com/app",
            "login_url": "https://www.zemith.com/app",
            "api_key_url": "",
            "quota_url": "https://www.zemith.com/pricing",
            "docs_url": "https://www.zemith.com/",
        },
        "gmail_import": {
            "supported": True,
            "supports_sealed_gmail": True,
            "supports_password_2fa": True,
            "supports_manual_api_key": False,
            "cookie_weaning": True,
            "cookie_policy_note": "第三方站点：保存 zemith.com 持久登录态后自动剥离 *.google.* Cookie",
            "email_restriction": "支持全部 @gmail.com 账号（该平台无 API Key，仅通过 Gmail 登录保存网页会话）",
            "automation_level": "有头沙箱自动登录（若遇 Cloudflare 验证框会在 :98 远程桌面弹出供单击确认，一次登录后持久保持）",
        },
        "how_to_add_steps": [
            "方式1（最推荐）：点击「导入已固化 Gmail」勾选已固化 Gmail，自动在 :98 沙箱完成 Google 登录并固化网页会话。",
            "方式2（可视化登录）：点「在 :98 隔离浏览器打开网页」亲眼看到 Zemith 界面并点 Sign In with Google，系统自动核验保存。",
        ],
        "account_fields": [
            "绑定 Gmail 邮箱（专属 Clash 代理端口）",
            "持久化 Web 会话（profiles/<acct>/storage_state.json 站内 Cookie + localStorage）",
            "第三方 Google Cookie 断奶标记",
        ],
        "free_models": [
            "zemith_gemini-4-hydrogen",
            "zemith_gemini-3.5-flash-lite",
            "zemith_gpt-6-luna",
            "zemith_deepseek-v4.1-flash",
            "zemith_qwen-3.8-flash",
            "zemith_minimax-m3.1-flash",
        ],
    },
    "parallax": {
        "id": "parallax",
        "name": "Parallax",
        "short_label": "Parallax",
        "pool_label": "Parallax",
        "short_desc": "⚠️ 极低额度+仅限网页：每日 30 次对话，易受人机验证阻断",
        "route_badge": "极低额度 · 仅限网页",
        "category": "daily_web_session",
        "recommended": False,
        "low_quota": True,
        "low_quota_badge": "⚠️ 低额度 · 仅限网页",
        "low_quota_warning": "⚠️ 提示：每日仅 30 次网页对话且依赖人机验证，无官方 API，不适合长时间连续开发任务。",
        "gateway_api_supported": False,
        "has_desktop_app": False,
        "web_only": True,
        "scheduling_mode": "web_session",
        "scheduling_badge": "仅限网页对话 · 无 API / 无 App",
        "app_support_note": "仅限网页对话：Parallax 无官方开发者 API，也无桌面客户端 App；不支持 API 模型调度，只能通过 :98 隔离浏览器打开网页或 Web 会话 DOM 转发（易受人机验证阻断）",
        "web_only_warning": "提醒：Parallax 只能基于网页使用，无法通过官网 API Key 或厂商 App 调度模型。卸载后会从网关目录与账号池隐藏，已保存账号凭证会保留，随时可重装。",
        "models_count": 7,
        "gateway_prefix": "parallax_",
        "tagline": "韩国/国际多模型聚合站：免费号每日刷新 30 次对话额度，白嫖 Claude Sonnet 5.5 + Gemini 4 Hydrogen",
        "daily_quota": "每账号每日刷新 30 次免费多模型对话（无公开 Key，网关通过持久化隔离浏览器会话转发）",
        "auth_mode": "web_session",
        "auth_mode_label": "持久化 Web 会话 + cf_clearance（自动剥离 Google Cookie）",
        "urls": {
            "home_url": "https://parallax.kr/",
            "login_url": "https://parallax.kr/signin",
            "api_key_url": "",
            "quota_url": "https://parallax.kr/signin",
            "docs_url": "https://parallax.kr/",
        },
        "gmail_import": {
            "supported": True,
            "supports_sealed_gmail": True,
            "supports_password_2fa": True,
            "supports_manual_api_key": False,
            "cookie_weaning": True,
            "cookie_policy_note": "第三方站点：保存 parallax.kr 会话与 cf_clearance 后自动剥离 *.google.* Cookie",
            "email_restriction": "支持全部 @gmail.com 账号（无 API Key，通过 Gmail 登录保存网页会话）",
            "automation_level": "首次入池需在 :98 远程桌面点一下 Cloudflare Turnstile 真人验证框，点过即自动完成 Google 登录并固化会话",
        },
        "how_to_add_steps": [
            "方式1：点击「导入已固化 Gmail」，当日志弹出 :98 远程桌面画面时点一下 Cloudflare 验证框，后续自动完成 Google 登录并保存。",
            "方式2：点击「在 :98 隔离浏览器打开网页」直接在远程桌面内过一下验证并点 Google 登录。",
        ],
        "account_fields": [
            "绑定 Gmail 邮箱（专属 Clash 代理端口）",
            "持久化 Web 会话 + Cloudflare cf_clearance 通行凭证",
            "第三方 Google Cookie 断奶标记",
        ],
        "free_models": [
            "parallax_claude-sonnet-5.5",
            "parallax_claude-haiku-5.5",
            "parallax_gemini-4-hydrogen",
            "parallax_gemini-3.8-flash",
            "parallax_gpt-6-luna",
            "parallax_deepseek-v4.1-flash",
            "parallax_grok-4-fast",
        ],
    },
    "overchat": {
        "id": "overchat",
        "name": "Overchat AI",
        "short_label": "Overchat",
        "pool_label": "Overchat AI",
        "short_desc": "⚠️ 极低额度+仅限网页：每日 100 积分（仅够两三轮）",
        "route_badge": "极低额度 · 仅限网页",
        "category": "daily_web_session",
        "recommended": False,
        "low_quota": True,
        "low_quota_badge": "⚠️ 极低额度 · 仅够1~3轮",
        "low_quota_warning": "⚠️ 提示：每日仅 100 积分且仅限网页会话，实测仅够两三轮对话，没有实用意义，建议保持卸载。",
        "gateway_api_supported": False,
        "has_desktop_app": False,
        "web_only": True,
        "scheduling_mode": "web_session",
        "scheduling_badge": "仅限网页对话 · 无 API / 无 App",
        "app_support_note": "仅限网页对话：Overchat AI 无官方开发者 API，也无桌面客户端 App；不支持 API 模型调度，只能通过 :98 隔离浏览器打开网页或 Web 会话 DOM 转发",
        "web_only_warning": "提醒：Overchat AI 只能基于网页使用，无法通过官网 API Key 或厂商 App 调度模型。卸载后会从网关目录与账号池隐藏，已保存账号凭证会保留，随时可重装。",
        "models_count": 2,
        "gateway_prefix": "overchat_",
        "tagline": "轻量海外多模型聚合聊天站：Google 一键登录每日送 100 免费积分，支持 Gemini 3.8 Flash 与 GPT-6 Luna",
        "daily_quota": "每账号每日刷新 100 Credits（无公开 Key，网关通过持久化隔离浏览器会话转发）",
        "auth_mode": "web_session",
        "auth_mode_label": "持久化 Web 会话 Cookie + localStorage（自动剥离 Google Cookie）",
        "urls": {
            "home_url": "https://overchat.ai/web/",
            "login_url": "https://overchat.ai/web/",
            "api_key_url": "",
            "quota_url": "https://overchat.ai/pricing",
            "docs_url": "https://overchat.ai/",
        },
        "gmail_import": {
            "supported": True,
            "supports_sealed_gmail": True,
            "supports_password_2fa": True,
            "supports_manual_api_key": False,
            "cookie_weaning": True,
            "cookie_policy_note": "第三方站点：完成 Google OAuth 保存 overchat.ai 会话后立即清除 *.google.* Cookie",
            "email_restriction": "支持全部 @gmail.com 账号",
            "automation_level": "全自动：自动点 Sign in -> Continue with Google 完成登录并持久化站内会话",
        },
        "how_to_add_steps": [
            "方式1（最推荐）：点击「导入已固化 Gmail」勾选已固化 Gmail，自动完成 Google 登录并保存持久会话。",
            "方式2：点击「在 :98 隔离浏览器打开网页」直接在可视化浏览器里体验 Overchat 并登录。",
        ],
        "account_fields": [
            "绑定 Gmail 邮箱（专属 Clash 代理端口）",
            "持久化 Web 会话（profiles/<acct>/storage_state.json）",
            "第三方 Google Cookie 断奶标记",
        ],
        "free_models": [
            "overchat_gemini-3.8-flash",
            "overchat_gpt-6-luna",
        ],
    },
}


def _load_json(path: Path, default: Any) -> Any:
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _atomic_save_json(path: Path, data: Any, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            with contextlib.suppress(OSError):
                os.unlink(tmp)


def plugins_state_path(root: Path) -> Path:
    return Path(root) / "state" / "free_platform_plugins.json"


def plugins_manifest_dir(root: Path) -> Path:
    return Path(root) / "plugins" / "free-platforms"


def ensure_plugin_manifests_on_disk(root: Path) -> None:
    """Write self-describing `plugins/free-platforms/<id>/plugin.json` manifests."""
    base = plugins_manifest_dir(root)
    for pid in FREE_PLUGIN_ORDER:
        meta = PLUGIN_CATALOG[pid]
        pfile = base / pid / "plugin.json"
        existing = _load_json(pfile, {})
        if (
            not pfile.is_file()
            or existing.get("short_desc") != meta.get("short_desc")
            or existing.get("urls") != meta.get("urls")
            or existing.get("web_only") != meta.get("web_only")
            or existing.get("scheduling_badge") != meta.get("scheduling_badge")
            or existing.get("app_support_note") != meta.get("app_support_note")
        ):
            _atomic_save_json(pfile, {"schema_version": 1, **meta}, mode=0o644)


def load_plugins_state(root: Path) -> dict[str, dict[str, Any]]:
    """Return `{plugin_id: {"installed": bool, "installed_at": int, "updated_at": int}}`.

    Default policy: a plugin starts `installed=False` (opt-in) UNLESS its `bots/<id>/config.json`
    already contains user-added accounts, in which case it auto-activates so existing accounts never vanish.
    """
    root = Path(root)
    spath = plugins_state_path(root)
    doc = _load_json(spath, None)
    plugins_map: dict[str, dict[str, Any]] = {}
    raw_plugins = (doc.get("plugins") if isinstance(doc, dict) else None) or {}

    changed = not isinstance(doc, dict)
    for pid in FREE_PLUGIN_ORDER:
        cur = raw_plugins.get(pid) if isinstance(raw_plugins.get(pid), dict) else None
        if cur is not None and "installed" in cur:
            plugins_map[pid] = {
                "installed": bool(cur.get("installed")),
                "installed_at": int(cur.get("installed_at") or 0),
                "updated_at": int(cur.get("updated_at") or 0),
            }
        else:
            cfg = _load_json(root / "bots" / pid / "config.json", {})
            has_accts = bool((cfg.get("accounts") if isinstance(cfg, dict) else None))
            now_ts = int(time.time()) if has_accts else 0
            plugins_map[pid] = {
                "installed": has_accts,
                "installed_at": now_ts,
                "updated_at": int(time.time()),
            }
            changed = True

    if changed and not str(root).startswith(tempfile.gettempdir()):
        with contextlib.suppress(Exception):
            ensure_plugin_manifests_on_disk(root)
            _atomic_save_json(spath, {"version": 1, "plugins": plugins_map}, mode=0o644)
    return plugins_map


def get_installed_free_pools(root: Path) -> tuple[str, ...]:
    """Return ordered tuple of currently installed free-quota platform pool IDs."""
    st = load_plugins_state(root)
    return tuple(pid for pid in FREE_PLUGIN_ORDER if bool((st.get(pid) or {}).get("installed")))


def is_free_plugin_installed(root: Path, pool: str) -> bool:
    p = str(pool or "").strip().lower()
    if p not in PLUGIN_CATALOG:
        return True
    st = load_plugins_state(root)
    return bool((st.get(p) or {}).get("installed"))


def notify_gateways_after_plugin_change() -> dict[str, Any]:
    """Trigger immediate hot-reload on `free-pool-gateway (:8048)` and `wb-gateway (:8046)`."""
    out: dict[str, Any] = {"free_pool_8048": False, "wb_gateway_8046": False}
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with contextlib.suppress(Exception):
        req8048 = urllib.request.Request(
            "http://127.0.0.1:8048/reload",
            data=b"{}",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with opener.open(req8048, timeout=3.0) as r1:
            out["free_pool_8048"] = r1.status == 200

    wb_cfg = _load_json(Path.home() / ".wb-gateway" / "config.json", {})
    wb_port = int((wb_cfg.get("port") if isinstance(wb_cfg, dict) else 0) or 8046)
    wb_key = str((wb_cfg.get("api_key") if isinstance(wb_cfg, dict) else "") or "").strip()
    hdrs = {"Content-Type": "application/json"}
    if wb_key:
        hdrs["Authorization"] = f"Bearer {wb_key}"
    with contextlib.suppress(Exception):
        req8046 = urllib.request.Request(
            f"http://127.0.0.1:{wb_port}/routing/reload?refresh=1",
            data=b"{}",
            headers=hdrs,
            method="POST",
        )
        with opener.open(req8046, timeout=8.0) as r2:
            out["wb_gateway_8046"] = r2.status == 200
    return out


def set_plugin_installed(
    root: Path,
    plugin_id: str,
    installed: bool,
    *,
    reload_gateways: bool = True,
) -> dict[str, Any]:
    """Install or uninstall a free-quota platform plugin and hot-reload gateways."""
    root = Path(root)
    pid = str(plugin_id or "").strip().lower()
    if pid not in PLUGIN_CATALOG:
        raise ValueError(f"未知的免费额度平台插件: {plugin_id}")

    ensure_plugin_manifests_on_disk(root)
    st = load_plugins_state(root)
    now_ts = int(time.time())

    if installed:
        bdir = root / "bots" / pid
        (bdir / "profiles").mkdir(parents=True, mode=0o700, exist_ok=True)
        (bdir / "state" / "tokens").mkdir(parents=True, mode=0o700, exist_ok=True)
        cfg_p = bdir / "config.json"
        if not cfg_p.is_file():
            _atomic_save_json(
                cfg_p,
                {
                    "pool": pid,
                    "label": PLUGIN_CATALOG[pid]["name"],
                    "gateway_url": "http://127.0.0.1:8048",
                    "max_concurrency": 4 if PLUGIN_CATALOG[pid]["auth_mode"] != "web_session" else 1,
                    "cooldown_sec": 60 if PLUGIN_CATALOG[pid]["auth_mode"] != "web_session" else 120,
                    "daily_checkin": True,
                    "accounts": [],
                },
                mode=0o644,
            )
        st_p = bdir / "state" / "accounts-status.json"
        if not st_p.is_file():
            _atomic_save_json(st_p, {"accounts": {}}, mode=0o644)

    prev_inst_at = int((st.get(pid) or {}).get("installed_at") or 0)
    st[pid] = {
        "installed": bool(installed),
        "installed_at": (prev_inst_at or now_ts) if installed else prev_inst_at,
        "updated_at": now_ts,
    }
    _atomic_save_json(plugins_state_path(root), {"version": 1, "plugins": st}, mode=0o644)

    gw_sync = (
        notify_gateways_after_plugin_change()
        if (reload_gateways and not str(root).startswith(tempfile.gettempdir()))
        else {}
    )
    return {
        "ok": True,
        "plugin_id": pid,
        "installed": bool(installed),
        "gateway_sync": gw_sync,
        "plugins": list_plugins_with_runtime(root),
    }


def _mask_key(val: str) -> str:
    s = str(val or "").strip()
    if not s:
        return ""
    if len(s) <= 10:
        return "***"
    return f"{s[:6]}...{s[-4:]}"


PLUGIN_QUOTA_SPECS: dict[str, dict[str, Any]] = {
    "onemin": {
        "unit": "credits",
        "period": "non_expiring_daily_visit",
        "base_capacity": 265000,
        "reset_label": "永不过期 + 每日访问/签到 +15k~30k",
        "quota_rule": "单号初始 265,000 Credits（FREE）+ 每日访问领 15,000~30,000；按模型与 Token 扣减，永不过期",
    },
    "aistudio": {
        "unit": "RPD",
        "period": "daily_pt",
        "base_capacity": None,
        "reset_label": "每日 PT 00:00 (UTC-8) 重置 RPM/RPD",
        "quota_rule": "免费层按单号/单 Key 计 RPM/RPD/TPM（无累计积分接口），24h 太平洋午夜清零",
    },
    "apinex": {
        "unit": "daily_checkin",
        "period": "daily",
        "base_capacity": None,
        "reset_label": "每日签到叠加 free/* 并发额度",
        "quota_rule": "free/* 模型不扣余额，按平台并发/RPM 限流；支持每日签到叠加额度",
    },
    "zemith": {
        "unit": "credits/day",
        "period": "daily",
        "base_capacity": 1100,
        "reset_label": "每日自动刷新 1,100 Credits",
        "quota_rule": "单号每日自动刷新 1,100 Credits（浏览器会话转发，需人工过验证）",
    },
    "parallax": {
        "unit": "chats/day",
        "period": "daily",
        "base_capacity": 30,
        "reset_label": "每日刷新 30 次免费对话",
        "quota_rule": "单号每日刷新 30 次多模型免费对话（浏览器会话转发）",
    },
    "overchat": {
        "unit": "credits/day",
        "period": "daily",
        "base_capacity": 100,
        "reset_label": "每日刷新 100 Credits",
        "quota_rule": "单号每日刷新 100 Credits（浏览器会话转发）",
    },
}

PLUGIN_MODEL_QUOTAS: dict[str, dict[str, dict[str, Any]]] = {
    "onemin": {
        "gemini-4-carbon": {"support_status": "ok", "support_label": "实测 200 OK", "quota_label": "共享 265k Credits/号 (按 Token 扣费)"},
        "gemini-4-argon": {"support_status": "ok", "support_label": "实测 200 OK", "quota_label": "共享 265k Credits/号 (按 Token 扣费)"},
        "gemini-4-neon": {"support_status": "ok", "support_label": "实测 200 OK", "quota_label": "共享 265k Credits/号 (按 Token 扣费)"},
        "gemini-4-hydrogen": {"support_status": "ok", "support_label": "实测 200 OK", "quota_label": "共享 265k Credits/号 (按 Token 扣费)"},
        "gemini-3.8-flash": {"support_status": "ok", "support_label": "实测 200 OK", "quota_label": "共享 265k Credits/号 (按 Token 扣费)"},
        "gemini-3.5-flash": {"support_status": "unsupported", "support_label": "上游 400 不支持", "quota_label": "1min UNSUPPORTED_MODEL (HTTP 400)"},
        "gemini-2.5-pro": {"support_status": "unsupported", "support_label": "上游 400 不支持", "quota_label": "1min UNSUPPORTED_MODEL (HTTP 400)"},
        "claude-fable-5.2": {"support_status": "unsupported", "support_label": "上游 400 不支持", "quota_label": "1min UNSUPPORTED_MODEL (HTTP 400)"},
        "claude-opus-5.5": {"support_status": "unsupported", "support_label": "上游 400 不支持", "quota_label": "1min UNSUPPORTED_MODEL (HTTP 400)"},
        "claude-sonnet-5.5": {"support_status": "unsupported", "support_label": "上游 400 不支持", "quota_label": "1min UNSUPPORTED_MODEL (HTTP 400)"},
        "claude-haiku-5.5": {"support_status": "unsupported", "support_label": "上游 400 不支持", "quota_label": "1min UNSUPPORTED_MODEL (HTTP 400)"},
        "grok-4.7": {"support_status": "ok", "support_label": "实测 200 OK", "quota_label": "共享 265k Credits/号 (按 Token 扣费)"},
        "gpt-6.3-astra": {"support_status": "ok", "support_label": "实测 200 OK", "quota_label": "共享 265k Credits/号 (按 Token 扣费)"},
        "gpt-6.2-sol": {"support_status": "ok", "support_label": "实测 200 OK", "quota_label": "共享 265k Credits/号 (按 Token 扣费)"},
        "gpt-6-luna": {"support_status": "ok", "support_label": "实测 200 OK (需长 Token)", "quota_label": "共享 265k Credits/号 (推理模型建议 max_tokens>=512)"},
        "deepseek-v4-pro": {"support_status": "ok", "support_label": "实测 200 OK", "quota_label": "共享 265k Credits/号 (按 Token 扣费)"},
        "deepseek-flash": {"support_status": "ok", "support_label": "实测 200 OK", "quota_label": "共享 265k Credits/号 (按 Token 扣费)"},
        "qwen4-max": {"support_status": "ok", "support_label": "实测 200 OK", "quota_label": "共享 265k Credits/号 (按 Token 扣费)"},
        "glm-5.3": {"support_status": "ok", "support_label": "实测 200 OK (需长 Token)", "quota_label": "共享 265k Credits/号 (推理模型建议 max_tokens>=512)"},
    },
    "aistudio": {
        "gemini-4-hydrogen": {"rpm": 5, "rpd": 50, "tpm": 250000, "support_status": "congested", "support_label": "在列 · 免费层高负载常 503", "quota_label": "5 RPM · ~50 RPD · 250K TPM (PT 00:00 重置)"},
        "gemini-3.8-flash": {"rpm": 5, "rpd": 100, "tpm": 250000, "support_status": "congested", "support_label": "在列 · 免费层高负载常 503", "quota_label": "5 RPM · ~100 RPD · 250K TPM (PT 00:00 重置)"},
        "gemini-3.7-flash": {"rpm": 5, "rpd": 100, "tpm": 250000, "support_status": "congested", "support_label": "在列 · 免费层高负载常 503", "quota_label": "5 RPM · ~100 RPD · 250K TPM (PT 00:00 重置)"},
        "gemini-3.6-flash": {"rpm": 10, "rpd": 250, "tpm": 250000, "support_status": "ok", "support_label": "实测 200 OK", "quota_label": "10 RPM · 250 RPD · 250K TPM (PT 00:00 重置)"},
        "gemini-3.5-flash": {"rpm": 10, "rpd": 250, "tpm": 250000, "support_status": "ok", "support_label": "实测 200 OK", "quota_label": "10 RPM · 250 RPD · 250K TPM (PT 00:00 重置)"},
        "gemini-3.5-flash-lite": {"rpm": 15, "rpd": 1000, "tpm": 250000, "support_status": "ok", "support_label": "实测 200 OK", "quota_label": "15 RPM · 1,000 RPD · 250K TPM (PT 00:00 重置)"},
        "gemini-2.5-pro": {"rpm": 5, "rpd": 25, "tpm": 250000, "support_status": "disabled", "support_label": "上游 404 已下线", "quota_label": "免费 Key 404 不可用 (no longer available)"},
        "gemini-2.5-flash": {"rpm": 10, "rpd": 250, "tpm": 250000, "support_status": "ok", "support_label": "实测 200 OK", "quota_label": "10 RPM · 250 RPD · 250K TPM (PT 00:00 重置)"},
        "gemma-4-31b-it": {"rpm": 30, "rpd": 14400, "tpm": 15000, "support_status": "congested", "support_label": "在列 · 高负载易 503/超时", "quota_label": "30 RPM · 14,400 RPD · 15K TPM (PT 00:00 重置)"},
        "gemma-4-26b-a4b-it": {"rpm": 30, "rpd": 14400, "tpm": 15000, "support_status": "ok", "support_label": "实测 200 OK", "quota_label": "30 RPM · 14,400 RPD · 15K TPM (PT 00:00 重置)"},
    },
}


def free_pool_credits_cache_path(root: Path) -> Path:
    r = Path(root)
    rt = r / "runtime" / "state" / "free_pool_credits_cache.json"
    if (r / "runtime" / "state").is_dir() or not (r / "state").is_dir():
        return rt if (r / "runtime").is_dir() else (r / "state" / "free_pool_credits_cache.json")
    return r / "state" / "free_pool_credits_cache.json"


def load_free_pool_credits_cache(root: Path) -> dict[str, Any]:
    r = Path(root)
    for cand in (
        r / "runtime" / "state" / "free_pool_credits_cache.json",
        r / "state" / "free_pool_credits_cache.json",
    ):
        doc = _load_json(cand, {})
        if isinstance(doc, dict) and doc:
            return doc
    return {"updated_at": 0, "pools": {}, "accounts": {}}


def get_plugin_model_quotas(
    plugin_id: str,
    *,
    ready_accounts: int = 0,
    live_models: list[str] | None = None,
    pool_summary: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    pid = str(plugin_id or "").strip().lower()
    meta = PLUGIN_CATALOG.get(pid)
    if not meta:
        return []
    spec = PLUGIN_QUOTA_SPECS.get(pid) or {}
    model_map = PLUGIN_MODEL_QUOTAS.get(pid) or {}
    live_set = {str(x).strip() for x in (live_models or []) if str(x).strip()}
    out: list[dict[str, Any]] = []
    for raw_mid in meta.get("free_models") or []:
        raw_s = str(raw_mid or "").strip()
        prefix = f"{pid}_"
        mid = raw_s[len(prefix):] if raw_s.startswith(prefix) else raw_s
        client_mid = raw_s if raw_s.startswith(prefix) else f"{prefix}{mid}"
        m = dict(model_map.get(mid) or model_map.get(raw_s) or {})
        if not m:
            if ready_accounts > 0:
                m = {
                    "support_status": "ok",
                    "support_label": f"就绪 ({ready_accounts}号)",
                    "quota_label": str(spec.get("quota_rule") or meta.get("daily_quota") or ""),
                }
            else:
                m = {
                    "support_status": "pending_login",
                    "support_label": "0号就绪 · 需先登录",
                    "quota_label": str(spec.get("quota_rule") or meta.get("daily_quota") or ""),
                }
        if live_set and (mid in live_set or raw_s in live_set):
            m["in_live_models"] = True
        if pool_summary:
            if pid == "onemin" and pool_summary.get("total_remaining") is not None:
                rem = int(pool_summary.get("total_remaining") or 0)
                cap = int(pool_summary.get("total_capacity") or 0)
                if m.get("support_status") == "ok":
                    m["pool_remaining"] = rem
                    m["pool_capacity"] = cap
                    m["quota_label"] = f"全池剩 {rem:,}/{cap:,} 分 ({pool_summary.get('accounts_with_quota', 0)}号)"
            elif pid == "aistudio" and m.get("rpd"):
                mult = max(1, ready_accounts)
                m["pool_rpd"] = int(m["rpd"]) * mult
                m["pool_rpm"] = int(m.get("rpm") or 0) * mult
                if ready_accounts > 0:
                    m["quota_label"] = f"{m['rpm']} RPM · {m['rpd']} RPD/号 ({ready_accounts}号总计 {m['pool_rpd']:,} RPD)"
        out.append({
            "model": mid,
            "client_model": client_mid,
            "unit": str(spec.get("unit") or ""),
            "reset_label": str(spec.get("reset_label") or ""),
            **m,
        })
    return out


def list_plugins_with_runtime(root: Path) -> list[dict[str, Any]]:
    """Build rich plugin cards with installation status, saved account details, URLs, and Gmail compatibility."""
    root = Path(root)
    st = load_plugins_state(root)
    cache_doc = load_free_pool_credits_cache(root)
    cache_accts = (cache_doc.get("accounts") if isinstance(cache_doc, dict) else None) or {}
    cache_pools = (cache_doc.get("pools") if isinstance(cache_doc, dict) else None) or {}
    out: list[dict[str, Any]] = []
    for pid in FREE_PLUGIN_ORDER:
        meta = PLUGIN_CATALOG[pid]
        pst = st.get(pid) or {}
        installed = bool(pst.get("installed"))
        bdir = root / "bots" / pid
        cfg = _load_json(bdir / "config.json", {"accounts": []})
        st_doc = _load_json(bdir / "state" / "accounts-status.json", {"accounts": {}})
        st_accts = (st_doc.get("accounts") if isinstance(st_doc, dict) else {}) or {}
        spec = PLUGIN_QUOTA_SPECS.get(pid) or {}

        acct_rows: list[dict[str, Any]] = []
        ok_cnt = 0
        cred_ready_cnt = 0
        live_models_union: list[str] = []
        rem_sum = 0.0
        cap_sum = 0.0
        used_sum = 0.0
        accts_with_quota = 0
        latest_fetched = 0
        for raw in (cfg.get("accounts") if isinstance(cfg, dict) else []) or []:
            if not isinstance(raw, dict) or not raw.get("name"):
                continue
            nm = str(raw["name"])
            em = str(raw.get("email") or "").strip()
            tok = _load_json(bdir / "state" / "tokens" / f"{nm}.json", {})
            if not isinstance(tok, dict):
                tok = {}
            rec = st_accts.get(nm) if isinstance(st_accts.get(nm), dict) else {}
            state_s = str(rec.get("state") or ("ok" if (tok.get("api_key") or tok.get("jwt_token") or tok.get("session_ok")) else "unlogged"))
            enabled = bool(raw.get("enabled", True))
            has_cred = bool(tok.get("api_key") or tok.get("jwt_token") or tok.get("session_ok"))
            if enabled and state_s.lower() in ("ok", "valid", "active", "healthy"):
                ok_cnt += 1
            if enabled and has_cred:
                cred_ready_cnt += 1
            c_rec = cache_accts.get(f"{pid}/{nm}") if isinstance(cache_accts, dict) else None
            if not isinstance(c_rec, dict):
                c_rec = {}
            cr_view: dict[str, Any] | None = None
            if c_rec:
                cr_view = dict(c_rec)
                if c_rec.get("remaining") is not None and c_rec.get("total") is not None:
                    rem_sum += float(c_rec.get("remaining") or 0)
                    cap_sum += float(c_rec.get("total") or 0)
                    used_sum += float(c_rec.get("used") or 0)
                    accts_with_quota += 1
                elif c_rec.get("api_key_valid") or c_rec.get("has_quota_rule"):
                    accts_with_quota += 1
                latest_fetched = max(latest_fetched, int(c_rec.get("fetched_at") or 0))
                for lm in (c_rec.get("live_models") or []):
                    if lm not in live_models_union:
                        live_models_union.append(lm)
            elif has_cred:
                cr_view = {
                    "source": "free-pool-tier",
                    "unit": str(spec.get("unit") or ""),
                    "reset_label": str(spec.get("reset_label") or ""),
                    "total": spec.get("base_capacity"),
                    "remaining": None,
                    "quota_label": str(spec.get("quota_rule") or meta.get("daily_quota") or ""),
                }
            acct_rows.append(
                {
                    "name": nm,
                    "email": em or str(tok.get("email") or ""),
                    "enabled": enabled,
                    "state": state_s,
                    "detail": str(rec.get("detail") or ""),
                    "proxy_port": int(raw.get("proxy_port") or tok.get("proxy_port") or 0),
                    "proxy_node": str(raw.get("proxy_node") or tok.get("proxy_node") or ""),
                    "has_api_key": bool(tok.get("api_key")),
                    "api_key_masked": _mask_key(str(tok.get("api_key") or "")),
                    "has_jwt": bool(tok.get("jwt_token")),
                    "session_ok": bool(tok.get("session_ok")),
                    "weaned_google_cookies": bool(tok.get("weaned_google_cookies")),
                    "updated_at": int(tok.get("updated_at") or rec.get("last_ok") or 0),
                    "credits": cr_view,
                }
            )

        p_cache = cache_pools.get(pid) if isinstance(cache_pools.get(pid), dict) else {}
        credits_summary = {
            "pool": pid,
            "unit": str(spec.get("unit") or ""),
            "reset_label": str(spec.get("reset_label") or ""),
            "quota_rule": str(spec.get("quota_rule") or meta.get("daily_quota") or ""),
            "total_remaining": int(round(rem_sum)) if cap_sum > 0 else p_cache.get("total_remaining"),
            "total_capacity": int(round(cap_sum)) if cap_sum > 0 else p_cache.get("total_capacity"),
            "total_used": int(round(used_sum)) if cap_sum > 0 else p_cache.get("total_used"),
            "accounts_with_quota": accts_with_quota,
            "ready_accounts": cred_ready_cnt,
            "updated_at": max(latest_fetched, int(p_cache.get("updated_at") or 0)),
        }
        model_quotas = get_plugin_model_quotas(
            pid,
            ready_accounts=cred_ready_cnt,
            live_models=live_models_union,
            pool_summary=credits_summary,
        )
        usable_models_cnt = sum(1 for m in model_quotas if m.get("support_status") in ("ok", "congested"))
        credits_summary["usable_models_count"] = usable_models_cnt
        credits_summary["total_models_count"] = len(model_quotas)

        out.append(
            {
                **meta,
                "installed": installed,
                "installed_at": int(pst.get("installed_at") or 0),
                "updated_at": int(pst.get("updated_at") or 0),
                "accounts_total": len(acct_rows),
                "accounts_ok": ok_cnt,
                "accounts_ready": cred_ready_cnt,
                "accounts": acct_rows,
                "credits_summary": credits_summary,
                "model_quotas": model_quotas,
            }
        )
    return out
