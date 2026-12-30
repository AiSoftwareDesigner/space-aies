#!/usr/bin/env python3
"""Video & Compute Base (视频与算力底座), non-trial server inventory, and google-media platform switcher."""
from __future__ import annotations

import base64
import json
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any

import email_directory as email_dir
import host_bridge_helper as host_bridge
import pools_helper as pools

_STATE_LOCK = threading.Lock()
_NODE_PROBE_CACHE: dict[str, Any] = {"ts": 0.0, "nodes": {}}
_ACCOUNT_PROBE_JOBS: dict[str, dict[str, Any]] = {}

STATE_FILENAME = "video_bases_state.json"
FREE_INVENTORY_FILENAME = "free_cloud_inventory.json"

_KAGGLE_NON_USER_SLUGS: frozenset[str] = frozenset({
    "competitions", "datasets", "models", "code", "learn", "discussions",
    "settings", "account", "work", "search", "benchmarks", "arenas",
    "game-arena", "data-hub", "bookmarks", "cookies", "privacy", "terms",
    "organizations", "host-a-competition", "rankings", "progression",
    "about", "contact", "blog", "docs", "documentation", "education",
    "plus", "c", "more", "create", "home",
})


def _clean_kaggle_username(raw: Any) -> str:
    s = str(raw or "").strip().lstrip("@").strip("/")
    if not s or len(s) < 3 or len(s) > 40:
        return ""
    if s.lower() in _KAGGLE_NON_USER_SLUGS:
        return ""
    if not all(ch.isalnum() or ch in ("_", "-") for ch in s):
        return ""
    return s

# Strictly the 5 canonical GPU/video hardware & notebook compute bases
HARDWARE_BASES: list[dict[str, Any]] = [
    {
        "id": "gpu-vm01",
        "order": 1,
        "name": "内网独显 · gpu-vm01 (最快)",
        "category": "内网独显（最快）",
        "host": "192.168.1.30",
        "ssh_target": "gpu-vm01",
        "gpu_spec": "RTX 3080 × 2（各 10GB）+ 31GB RAM",
        "vram_gb": 20,
        "stack": "ComfyUI + MiniMax H3 FL2VA（/home/ubuntu/.cache/.pybench，42GB）",
        "speed_note": "单镜约 3 分钟，待机按需启停（注意磁盘余量预警）",
        "entry": "ssh gpu-vm01 · start_worker.sh [PORT] [GPU=0|1]",
        "api_endpoint": "http://127.0.0.1:8190",
        "docs": [
            "~/.gemini/config/rules/gpu-video-bases.md",
            "/home/ubuntu/Videos/.workbuddy-ai/tools/h3_node.py",
        ],
        "probe_mode": "thinkbook_ssh",
        "default_status": "standby",
    },
    {
        "id": "win-omen",
        "order": 2,
        "name": "局域网游戏本 · win-omen (运行中)",
        "category": "局域网游戏本（运行中）",
        "host": "192.168.1.20 / TS 100.64.0.12",
        "ssh_target": "win-omen",
        "gpu_spec": "RTX 3070 Ti Laptop 8GB + 16GB RAM",
        "vram_gb": 8,
        "stack": "ComfyUI + MiniMax H3 8GB W4A8（H:\\ComfyUI :8188）+ Wan2.1-T2V-1.3B（E:\\Wan2.1）",
        "speed_note": "常驻监听 :8188（SSH 跳板需 ConnectTimeout>=25）",
        "entry": "http://127.0.0.1:8189 / http://192.168.1.20:8188",
        "api_endpoint": "http://127.0.0.1:8188",
        "docs": [
            "README_H3远程生成.md",
            "H3使用说明.md",
            "/home/ubuntu/Videos/.workbuddy-ai/tools/h3_node.py",
        ],
        "probe_mode": "thinkbook_ssh_win",
        "default_status": "running",
    },
    {
        "id": "kaggle-primary",
        "order": 3,
        "name": "免费云 Notebook #1 · Kaggle（多号轮转）",
        "category": "免费云 Notebook #1",
        "host": "kaggle.com（demo-kaggle 主号 + kaggle-* 备用槽）",
        "ssh_target": "cloudflared",
        "gpu_spec": "Tesla T4 × 2（各 16GB）+ ~31GB RAM（~30h/周/账号）· 可选 P100 / TPU v3-8 / v5e-8",
        "vram_gb": 32,
        "stack": "ComfyUI + MiniMax H3（默认 Mode B 双卡 MultiStream）+ cloudflared 隧道",
        "speed_note": "4 个公开 Dataset 秒挂零等待下载",
        "entry": "https://www.kaggle.com/code/demo-kaggle/example-notebook",
        "api_endpoint": "https://www.kaggle.com/datasets/example-org/minimax-h3-diffusion",
        "datasets": [
            "example-org/minimax-h3-diffusion",
            "example-org/minimax-h3-text-encoder",
            "example-org/minimax-h3-assets",
            "example-org/minimax-h3-loras",
        ],
        "docs": [
            "/home/ubuntu/softwares/antigravity-skills/kaggle-gpu-video/SKILL.md",
            "/home/ubuntu/softwares/antigravity-skills/kaggle-minimax-h3-comfyui/SKILL.md",
        ],
        "probe_mode": "cloud_kaggle",
        "default_status": "cloud_on_demand",
    },
    {
        "id": "colab-free",
        "order": 4,
        "name": "免费云 Notebook #2 · Google Colab",
        "category": "免费云 Notebook #2",
        "host": "colab.research.google.com（Drive ID: EXAMPLE_COLAB_NOTEBOOK_ID）",
        "ssh_target": "cloudflared / colab-cli",
        "gpu_spec": "Free: 1× Tesla T4 15GB / 12.7GB RAM / v5e-1 TPU；Pro(200 CU): L4/A100/T4；Ultra(2,000 CU): H100/G4(96GB)/A100/v6e-1 TPU",
        "vram_gb": 15,
        "stack": "ComfyUI + MiniMax H3（单卡 start_single_comfyui.sh + --disable-pinned-memory + t4_lowmem / 三进程 GGUF）",
        "speed_note": "Free 约 90 分钟空闲断连，单卡需防 12.7GB 系统内存 OOM；Pro+/Ultra 解锁高端 GPU 与直连 SSH",
        "entry": "https://colab.research.google.com/drive/EXAMPLE_COLAB_NOTEBOOK_ID",
        "api_endpoint": "https://colab.research.google.com/?hl=en",
        "docs": [
            "STABLE_MODE_B_COLAB_SINGLE_2026-11-20.md",
            "COLAB_H3_COMMUNITY_RECIPES_2026-11-20.md",
        ],
        "probe_mode": "cloud_colab",
        "default_status": "cloud_on_demand",
    },
    {
        "id": "thinkbook",
        "order": 5,
        "name": "本机后期合成 · ThinkBook",
        "category": "本机后期合成",
        "host": "workstation-01（100.64.0.11）",
        "ssh_target": "thinkbook",
        "gpu_spec": "Intel Arrow Lake-P 核显 · 32GB+ 系统内存",
        "vram_gb": 0,
        "stack": "HyperFrames + ffmpeg + .hf-tts-venv 后期合成、音轨混音与字幕压制",
        "speed_note": "本机直跑，控制端汇总双卡 / 云端分镜产出成片",
        "entry": "本机 /home/ubuntu/Videos + ~/.hf-tts-venv/bin/python",
        "api_endpoint": "http://127.0.0.1:8046/local/agent-info",
        "docs": ["/home/ubuntu/.codex/skills/short-drama-gpu-pipeline/SKILL.md"],
        "probe_mode": "thinkbook_local",
        "default_status": "running",
    },
]

KNOWN_ACCOUNT_TIERS: dict[str, dict[str, Any]] = {
    "demoultra@gmail.com": {
        "google_tier": "Ultra 20x",
        "storage": "30 TB (已用 33.83 GB)",
        "tier_source": "ThinkBook Chrome Default (SSO已退需重登) + Kaggle @demo-kaggle (2026-12-24 已封禁 401/404)",
        "chrome_profile": "Default (ThinkBook)",
        "colab_verified": True,
        "kaggle_username": "demo-kaggle",
        "gdp_claimed": True,
        "kaggle_note": "Kaggle @demo-kaggle 已于 2026-12-24 被官方封禁 (HTTP 401/404)",
        "colab_note": "20x Ultra / Family：2,000 CU/月 或共享 Pro+ 配额",
        "cloud_credit_note": "已加入 GDP Standard (ThinkBook 页显示 Family/One 需 Join 主计费号解 $100)",
        "country": "China / US Matrix",
    },
    "demopro01@gmail.com": {
        "google_tier": "Pro",
        "storage": "5 TB",
        "tier_source": "Google One AI Pro (~2028-04) + GDP Premium + Kaggle @demo_kaggle_01 + Route64 #10001 + Altare demo_cloud_01(已验邮)",
        "colab_verified": True,
        "kaggle_username": "demo_kaggle_01",
        "gdp_claimed": True,
        "colab_live_detail": "2026-12-22 实测 Colab/Flow/GDP Premium/Kaggle CLI/Route64 #10001(东京200M)/Altare邮箱验证 已通",
        "country": "Germany",
    },
    "demopro02@gmail.com": {
        "google_tier": "Pro",
        "storage": "5 TB",
        "tier_source": "Google One 5TB Pro + GDP Premium + Colab + Kaggle @demo_kaggle_02 (CLI Token 实通)",
        "colab_verified": True,
        "kaggle_username": "demo_kaggle_02",
        "gdp_claimed": True,
        "colab_live_detail": "2026-12-22 实测 Colab/Flow/GDP Premium/Kaggle CLI 已通",
        "country": "India / Global",
    },
    "demopro03@gmail.com": {
        "google_tier": "Pro",
        "storage": "5 TB",
        "tier_source": "Google One 5TB Pro + GDP Premium + Colab/Flow + Kaggle @demo_kaggle_03 (CLI Token 实通)",
        "colab_verified": True,
        "kaggle_username": "demo_kaggle_03",
        "gdp_claimed": True,
        "country": "Brazil / Global",
    },
    "demopro04@gmail.com": {
        "google_tier": "Pro",
        "storage": "5 TB",
        "tier_source": "CloudCode g1-pro-tier + 已充值 + auto_password_totp 在线 + GDP Premium + Colab/Flow 实通",
        "colab_verified": True,
        "gdp_claimed": True,
        "chrome_profile": "Profile 10 (ThinkBook)",
        "country": "Kuwait",
    },
    "demopro06@gmail.com": {"google_tier": "Pro", "storage": "Pro 套餐", "tier_source": "CloudCode g1-pro-tier"},
    "demopro07@gmail.com": {"google_tier": "Pro", "storage": "Pro 套餐", "tier_source": "CloudCode g1-pro-tier"},
    "demopro08@gmail.com": {"google_tier": "Pro", "storage": "Pro 套餐", "tier_source": "CloudCode live g1-pro-tier"},
    "demopro05@gmail.com": {"google_tier": "Pro", "storage": "Pro 套餐", "tier_source": "Cockpit g1-pro-tier (GCP 需 Verify)", "country": "United Kingdom"},
    "demotrial01@gmail.com": {"google_tier": "Pro Trial", "storage": "试用期 Pro", "tier_source": "CloudCode Google AI Pro · Trial + Kaggle @demo_kaggle_t1", "kaggle_username": "demo_kaggle_t1", "chrome_profile": "Profile 5 (ThinkBook)", "country": "United States"},
    "demotrial02@gmail.com": {"google_tier": "Pro Trial", "storage": "试用期 Pro", "tier_source": "CloudCode Google AI Pro · Trial + Kaggle @demo_kaggle_t2", "kaggle_username": "demo_kaggle_t2", "chrome_profile": "Profile 23 (ThinkBook)", "country": "United States"},
    "demotrial03@gmail.com": {
        "google_tier": "Pro Trial",
        "storage": "试用期 Pro",
        "tier_source": "CloudCode Pro Trial + GDP Premium + Colab + Kaggle @demo_kaggle_t3 (CLI Token 实通)",
        "colab_verified": True,
        "kaggle_username": "demo_kaggle_t3",
        "gdp_claimed": True,
        "country": "United States",
    },
    "demop18a@gmail.com": {"google_tier": "Pro (18m Pending)", "storage": "18个月 Pro 专享标签", "tier_source": "18个月 Pro 专享账号（待重登）", "country": "United States"},
    "demop18b@gmail.com": {"google_tier": "Pro (18m Pending)", "storage": "18个月 Pro 专享标签", "tier_source": "18个月 Pro 专享账号（待重登）", "country": "United States"},
    "demop18c@gmail.com": {"google_tier": "Pro (18m Pending)", "storage": "18个月 Pro 专享标签", "tier_source": "18个月 Pro 专享账号（待重登）", "country": "United States"},
    "demoplus01@gmail.com": {"google_tier": "Plus", "storage": "400 GB", "tier_source": "Chrome Profile 20 Google One Plus", "chrome_profile": "Profile 20 (ThinkBook)"},
    "demofree01@gmail.com": {
        "google_tier": "Free",
        "storage": "15 GB",
        "tier_source": "Free + GDP Standard + Colab/Flow + Kaggle @demo_kaggle_f1 (CLI Token 实通)",
        "colab_verified": True,
        "kaggle_username": "demo_kaggle_f1",
        "gdp_claimed": True,
    },
    "demofree02@gmail.com": {
        "google_tier": "Free",
        "storage": "15 GB",
        "tier_source": "Free + auto_password_totp 在线 + GDP Standard + Colab/Flow + Kaggle @demo_kaggle_f2 (CLI Token 实通)",
        "colab_verified": True,
        "kaggle_username": "demo_kaggle_f2",
        "gdp_claimed": True,
        "chrome_profile": "Profile 16 (ThinkBook)",
    },
    "demofree04@gmail.com": {
        "google_tier": "Free",
        "storage": "15 GB",
        "tier_source": "Free + auto_password_totp 在线 + GDP Standard + Colab/Flow + Kaggle @demo_kaggle_f4 (CLI Token 实通)",
        "colab_verified": True,
        "kaggle_username": "demo_kaggle_f4",
        "gdp_claimed": True,
    },
    "demoacct01@gmail.com": {"google_tier": "Free (CN/Restricted)", "storage": "15 GB", "tier_source": "Profile 1 + CN IP", "chrome_profile": "Profile 1 (ThinkBook)", "country": "China"},
    "demofree03@gmail.com": {"google_tier": "Free", "storage": "15 GB", "tier_source": "Cockpit paidTier=None"},
    "demoacct02@gmail.com": {"google_tier": "Restricted", "storage": "do_not_enroll", "tier_source": "cloud_restricted / do_not_enroll", "chrome_profile": "Profile 3 (ThinkBook)", "country": "Vietnam"},
    "demoverify01@gmail.com": {"google_tier": "Needs Verify", "storage": "待手机核验", "tier_source": "CloudCode VALIDATION_REQUIRED", "chrome_profile": "Profile 21 (ThinkBook)"},
    "demoedu01@edu.example.com": {"google_tier": "Workspace/Edu", "storage": "edu.example.com 域号", "tier_source": "Profile 17 + GDP 会话可见", "chrome_profile": "Profile 17 (ThinkBook)"},
}

TIER_ENTITLEMENT_TEMPLATES: dict[str, dict[str, Any]] = {
    "Ultra 20x": {
        "colab_quota": "2,000 CU/月 (H100/G4 96GB/A100/L4/T4/TPU)",
        "kaggle_quota": "30h/周 T4×2 (demo-kaggle)",
        "gcp_credits": "$100/月 (非试用订阅赠金)",
        "flow_quota": "25,000/月 + 50/日",
        "music_quota": "30,000/月 (Lyria 4)",
        "genie_ai_studio": "Project Genie + AI Studio + Notebook 600",
        "claim_priority": 1,
    },
    "Pro": {
        "colab_quota": "最高 200 CU/月 或保底 T4 + v5e-1 TPU",
        "kaggle_quota": "30h/周 T4×2",
        "gcp_credits": "$10/月 (非试用订阅赠金)",
        "flow_quota": "1,000/月 + 50/日",
        "music_quota": "10,000/月 (Lyria 3.5)",
        "genie_ai_studio": "AI Studio + Notebook 300",
        "claim_priority": 2,
    },
    "Pro Trial": {
        "colab_quota": "动态免费 T4 / v5e-1 TPU（试用不含高配 CU）",
        "kaggle_quota": "30h/周 T4×2",
        "gcp_credits": "仅试用（不含月度 $10）",
        "flow_quota": "50/日基础（试用）",
        "music_quota": "基础试用",
        "genie_ai_studio": "AI Studio + Notebook",
        "claim_priority": 3,
    },
    "Pro (18m Pending)": {
        "colab_quota": "待重登核验 CU/T4",
        "kaggle_quota": "30h/周 T4×2",
        "gcp_credits": "待核验是否含 $10/月",
        "flow_quota": "预期 1,000/月",
        "music_quota": "预期 10,000/月",
        "genie_ai_studio": "AI Studio + Notebook 300",
        "claim_priority": 3,
    },
    "Plus": {
        "colab_quota": "50 CU/月 或动态 T4",
        "kaggle_quota": "30h/周 T4×2",
        "gcp_credits": "无月度赠金",
        "flow_quota": "200/月 + 50/日",
        "music_quota": "3,000/月 (Lyria 3.5)",
        "genie_ai_studio": "AI Studio + Notebook 100",
        "claim_priority": 4,
    },
    "Free": {
        "colab_quota": "永久免费动态 T4 (15GB) / v5e-1 TPU",
        "kaggle_quota": "30h/周 T4×2 永久循环",
        "gcp_credits": "Always Free e2-micro (永久)",
        "flow_quota": "50/日基础积分",
        "music_quota": "基础试用",
        "genie_ai_studio": "AI Studio + Notebook 50",
        "claim_priority": 5,
    },
    "Workspace/Edu": {
        "colab_quota": "视域控开放 T4/TPU",
        "kaggle_quota": "30h/周 T4×2",
        "gcp_credits": "Developer Standard / Edu",
        "flow_quota": "视域控",
        "music_quota": "视域控",
        "genie_ai_studio": "AI Studio / Notebook",
        "claim_priority": 5,
    },
    "Restricted": {
        "colab_quota": "do_not_enroll (禁用)",
        "kaggle_quota": "禁用",
        "gcp_credits": "do_not_enroll",
        "flow_quota": "仅留 Gemini Web",
        "music_quota": "-",
        "genie_ai_studio": "do_not_enroll",
        "claim_priority": 9,
    },
}

DEFAULT_PLATFORM_BINDINGS: dict[str, str] = {
    "flow-video": "demopro01@gmail.com",
    "flow-image": "demopro01@gmail.com",
    "flow-music": "demopro01@gmail.com",
    "colab": "demopro01@gmail.com",
    "kaggle": "demoultra@gmail.com",
    "aistudio": "demopro01@gmail.com",
    "notebook": "demopro01@gmail.com",
    "genie": "demoultra@gmail.com",
    "gcp-cloud": "demopro01@gmail.com",
}

CREATIVE_PLATFORMS: list[dict[str, Any]] = [
    {
        "id": "flow-video",
        "domain": "video",
        "domain_label": "视频制作",
        "name": "Google Flow · 视频工坊",
        "models": ["Veo 3.1 (原生音频)", "Gemini Omni 1.2 (参考/对话生视频)", "图生视频 / 镜头延展"],
        "url": "https://flow.google.com/",
        "alt_url": "https://labs.google/fx/tools/flow",
        "quota_formula": "Ultra 25,000/月 · Pro 1,000/月 · Plus 200/月 · 全员 +50/日",
        "note": "切号即切换 google-media 池的首选视频工作台账号；demo_pro01 当前已登录直通，demo_ultra 同步 SSO 后即可释放 25,000 积分池。",
    },
    {
        "id": "flow-image",
        "domain": "image",
        "domain_label": "图像创作",
        "name": "Nano Banana 3 & Flow 图像编辑",
        "models": ["Nano Banana 3", "SVG/图层精细编辑", "多主体一致性 & 文字渲染", "角色三视图"],
        "url": "https://flow.google.com/",
        "alt_url": "https://aistudio.google.com/",
        "quota_formula": "与 Google Flow 共用月/日积分池（非试用账号池全天候滚动）",
        "note": "可在界面内直接切换不同 Pro / Ultra / Free Gmail 账号接力生成分镜首尾帧与角色定妆照。",
    },
    {
        "id": "flow-music",
        "domain": "music",
        "domain_label": "音乐音频",
        "name": "Flow Music · Lyria 作曲配乐",
        "models": ["Lyria 4 (Ultra 独占)", "Lyria 3.5 (Pro / Plus)", "无版权短剧 BGM 音轨"],
        "url": "https://www.flowmusic.app/?utm_source=flow",
        "alt_url": "https://labs.google/fx/",
        "quota_formula": "Ultra 30,000/月 · Pro 10,000/月 · Plus 3,000/月",
        "note": "直接为 HyperFrames 与短剧项目批量生成配乐，单号额度用尽可在下拉框一键切换下一个 Pro 号。",
    },
    {
        "id": "colab",
        "domain": "video",
        "domain_label": "GPU 视频算力",
        "name": "Google Colab · GPU / TPU 视频推理",
        "models": ["T4 15GB", "v5e-1 / v6e-1 TPU", "L4 / A100 / H100 / G4 96GB (Pro+)", "Colab API & Hosted MCP"],
        "url": "https://colab.research.google.com/drive/EXAMPLE_COLAB_NOTEBOOK_ID",
        "alt_url": "https://colab.research.google.com/?hl=en#create=true",
        "quota_formula": "49 槽永久免费动态 T4/v5e-1 TPU + Ultra 2,000 CU/月 + Pro 最高 200 CU/月",
        "note": "MiniMax H3 单卡稳态配方（--disable-pinned-memory + t4_lowmem）；支持按账号轮换多开免费 T4。",
    },
    {
        "id": "kaggle",
        "domain": "video",
        "domain_label": "GPU 视频算力",
        "name": "Kaggle Notebooks · 免费双 T4 池",
        "models": ["Tesla T4 × 2 (32GB)", "P100 16GB", "TPU v3-8 / v5e-8", "4 个 H3 Dataset 秒挂"],
        "url": "https://www.kaggle.com/code/demo-kaggle/example-notebook",
        "alt_url": "https://www.kaggle.com/account/login",
        "quota_formula": "非试用永久按周刷新 30h/周/号（全库可用账号理论池 > 1,400h/周）",
        "note": "主号 @demo-kaggle (demo_ultra) 已建好 Mode B 双卡脚本与 cloudflared 隧道；任意健康 Gmail 登录即可扩新槽。",
    },
    {
        "id": "aistudio",
        "domain": "image",
        "domain_label": "图像与 API",
        "name": "Google AI Studio · Imagen / Veo API & CLI",
        "models": ["Imagen / Nano Banana API", "Veo Video API", "Gemini 3.8 Playground", "Ultra 第三方 CLI 独立额度"],
        "url": "https://aistudio.google.com/prompts/new_chat",
        "alt_url": "https://aistudio.google.com/docs/google-ai-plan-in-other-apps",
        "quota_formula": "全库可用账号均可生成免费层 API Key；Ultra 支持独立 OpenCode/OpenClaw 配额",
        "note": "demo_pro01 实测已登录直达 Playground / New app，可切换其他 Pro/Ultra 账号取 Key 或测新模型。",
    },
    {
        "id": "notebook",
        "domain": "research",
        "domain_label": "科研创作",
        "name": "Gemini Notebook (NotebookLM) · 剧本与幻灯片",
        "models": ["Audio Overviews", "Video Overviews", "Slide Decks", "Infographics"],
        "url": "https://notebooklm.google.com/",
        "alt_url": "https://notebook.google.com/",
        "quota_formula": "Ultra 600 来源(无水印) · Pro 300(5x) · Plus 100 · Free 50",
        "note": "吃进长文档/论文/剧本，一键出分镜旁白音频与解说视频；换号即换对应等级来源上限。",
    },
    {
        "id": "genie",
        "domain": "research",
        "domain_label": "世界模型",
        "name": "Project Genie · 交互式 3D 世界生成",
        "models": ["Genie World Model (仅 Ultra 开放)"],
        "url": "https://labs.google/",
        "alt_url": "https://one.google.com/ai",
        "quota_formula": "目前仅 Ultra 20x (demo_ultra) 具备资格",
        "note": "建议保持绑定 demoultra@gmail.com 并在本机 Chrome Default 桌面临时交互使用。",
    },
    {
        "id": "gcp-cloud",
        "domain": "compute",
        "domain_label": "云赠金与VPS",
        "name": "Google Cloud & Developer Program 月赠金",
        "models": ["$100/月 (Ultra 20x)", "$10/月 (Pro 付费)", "Always Free e2-micro (永久)", "Developer 35 Skills/月"],
        "url": "https://me.developers.google.com/benefits",
        "alt_url": "https://console.cloud.google.com/billing?hl=en",
        "quota_formula": "去除试用后仍保留 $180/月 订阅月赠金上限 + 全员 e2-micro 永久免费机",
        "note": "demo_pro01 实测已进 benefits 页；开计费账户后抵扣 GCE 轻量机 / Cloud Run / L4 VM。",
    },
]

# Non-trial existing & claimable server inventory (strictly excluding time-limited trials)
EXISTING_SERVERS_STATIC: list[dict[str, Any]] = [
    {"id": "gpu-vm01", "name": "gpu-vm01 (内网双 3080)", "kind": "自有物理 GPU 服务器", "spec": "2×RTX 3080 (20GB VRAM) + 31GB RAM", "cost": "自有 $0 云费", "status": "online (standby)", "note": "磁盘 273G/293G 仅剩 5.6G 需留意清理"},
    {"id": "win-omen", "name": "win-omen (游戏本 3070 Ti)", "kind": "自有物理 GPU 主机", "spec": "RTX 3070 Ti 8GB + 16GB RAM + ComfyUI :8188", "cost": "自有 $0 云费", "status": "online (running)", "note": "ComfyUI 0.45.0 + H3 W4A8 + Wan2.1"},
    {"id": "thinkbook", "name": "ThinkBook 16 G7 (本机)", "kind": "自有本地工作站", "spec": "Intel Arrow Lake-P + HyperFrames + ffmpeg", "cost": "自有 $0 云费", "status": "online (running)", "note": "后期剪辑、合成、配音主控端"},
    {"id": "leishen", "name": "control-node-01 (leishen)", "kind": "自有主控服务器", "spec": "31GB RAM · AI Group Chat + MCP + DSH :8791", "cost": "自有 $0 云费", "status": "online (running)", "note": "WebUI (:8090) 与全部 Bot 宿主"},
    {"id": "tx-sg", "name": "腾讯云新加坡 (VM-0-4-ubuntu)", "kind": "已有云 VPS (非试用)", "spec": "1.9GB RAM · 203.0.113.10 / 100.64.0.14", "cost": "已有常规云主机", "status": "online", "note": "本轮 SSH 实测连通"},
    {"id": "ecs-chatgpt-pool", "name": "ecs-chatgpt-pool / ecs-old / d3", "kind": "已有辅助云主机 / 节点", "spec": "203.0.113.20 / 100.64.0.16 / ops_user", "cost": "已有节点", "status": "offline/timeout", "note": "本轮 SSH 探测均超时或 502（未计入当前在线免费池）"},
]

EXCLUDED_TRIAL_ITEMS: list[dict[str, str]] = [
    {"name": "Workspace Gemini Team 30 天免费试用", "value": "5 席位 × Ultra ($125~625/月)", "reason": "仅限 30 天免费试用（第 29 天不取消会扣费）"},
    {"name": "Google Cloud 新开户 $300 / 90 天赠金", "value": "$300 (限 90 天)", "reason": "一次性 90 天试用赠金（到期收回）"},
    {"name": "3 个 Pro · Trial 账号试用加成", "value": "demo_trial01 / demo_trial02 / demo_trial03", "reason": "仅计算其退回 Free 后的永久免费权益，剔除试用期额度"},
    {"name": "Google AI Pro/Plus 学生 1 年免费", "value": "12 个月 (2026-12-31 截止)", "reason": "1 年期满即结束，非永久"},
]

X_FREE_RESOURCES: list[dict[str, Any]] = [
    {
        "id": "altare-vps",
        "tag": "非试用 · 永久免费服务器",
        "is_trial": False,
        "title": "Altare 永久免费 Cloud VPS（4GB RAM · 支持 Google OAuth 登录）",
        "authors": "@didianyew / @Jonnyhlkw（2026-12-19~20 转发）",
        "url": "https://console.altare.gg",
        "x_links": ["https://x.com/didianyew/status/2134369337444295098", "https://x.com/Jonnyhlkw/status/2134212144509989133"],
        "specs": "4GB RAM / 125% CPU (1.25 核) / 15~40GB SSD / 免费创建 1~2 台 / Ubuntu 24.04 / SSH & Docker",
        "nodes": "新加坡 · 洛杉矶 · 曼谷 · 伦敦 · 法兰克福（免卡，支持健康 Gmail OAuth + 手机 App 扫码）",
        "steps": [
            "访问 https://console.altare.gg 使用非受限 Gmail 登录并完成手机端 App 设备验证。",
            "选择 Singapore 部署 Ubuntu 24.04（纯 CPU 服务器，无 GPU，长期可用不按 30 天到期）。",
        ],
        "verified_http": "console.altare.gg 已实测 HTTP 200 在线。",
    },
    {
        "id": "route64-northwest",
        "tag": "非试用 · 永久隧道 & 域名",
        "is_trial": False,
        "title": "Route64 免费 200Mbps IPv6 WireGuard VPN · Northwest 首年免费 .com 域名(≤$25)",
        "authors": "@Lovislexus / @ggboy16888（2026-12-19 转发）",
        "url": "https://www.route64.org",
        "x_links": ["https://x.com/Lovislexus/status/2134068693898289280", "https://x.com/ggboy16888/status/2134298961376841905"],
        "specs": "Route64 200M WireGuard（日/美/新/欧）| Northwest $0 .com 域名（保留托管持续免费续期）",
        "nodes": "非 GPU 算力机，归类为永久网络基础设施",
        "steps": ["Route64 免卡注册下发 WireGuard 配置。", "Northwest 需 Gmail + 美区免税地址 + 外币卡 $0 结账。"],
        "verified_http": "原帖步骤已完整存档。",
    },
    {
        "id": "opensource-video-repos",
        "tag": "永久免费开源 · 本地/GPU 运行",
        "is_trial": False,
        "title": "14 个开源 AI 视频栈（Wan2.2 · ComfyUI · Blender MCP · HyperFrames · Fish Speech）",
        "authors": "@HYhongyu8（2026-12-19 转发）",
        "url": "https://github.com/Comfy-Org/ComfyUI",
        "x_links": ["https://x.com/HYhongyu8/status/2134161303841263765"],
        "specs": "Zero 订阅依赖，全部运行在自有 gpu-vm01 / win-omen / Kaggle / Colab 上",
        "nodes": "ThinkBook 已备齐 HyperFrames + ffmpeg + .hf-tts-venv",
        "steps": ["GPU 节点出分镜 -> ThinkBook HyperFrames + FFmpeg + Flow Music 合成成片。"],
        "verified_http": "ThinkBook 已实测就绪。",
    },
    {
        "id": "workspace-gemini-team",
        "tag": "限时试用（30天，已从永久免费统计剔除）",
        "is_trial": True,
        "title": "Google Workspace Gemini Team 30 天免费试用（1 域名领 5 席位 = $125~625/月）",
        "authors": "@yangleiocx3 / @fishzhang404 / @zhuxufng154415（2026-12-16~19 转发）",
        "url": "https://workspace.google.com/solutions/routing?uj=agy&uj=entrypoint-xpaxs-agymarketinggtstandard",
        "x_links": ["https://x.com/yangleiocx3/status/2133030680124645490", "https://x.com/fishzhang404/status/2134138441675788450"],
        "specs": "30 天试用，需提前切 Flexible 再升 Premium，第 29 天前必取消",
        "nodes": "仅作为短期突发高配 Ultra 备用方案展示，不计入永久服务器余额",
        "steps": ["域名 + Visa/MC + 第 29 天提醒取消。"],
        "verified_http": "不自动绑卡执行。",
    },
    {
        "id": "google-hidden-credits",
        "tag": "混合权益（Ultra CLI 永久 / $1600 与学生为限期）",
        "is_trial": True,
        "title": "Conversational Agents $1,600 (1年) · Ultra CLI 独立额度 · 学生 1 年免费",
        "authors": "@hodu382759 / @SolhawkGo（2026-12 转发）",
        "url": "https://cloud.google.com/products/conversational-agents",
        "x_links": ["https://x.com/hodu382759/status/2132538446011088993", "https://x.com/SolhawkGo/status/2132374048856510787"],
        "specs": "Ultra 第三方 CLI 为正式付费订阅权益；$1,600 对话代理(1年) 与 学生 1 年均为限期权益",
        "nodes": "aistudio.google.com/docs/google-ai-plan-in-other-apps / gemini.google/students/",
        "steps": ["仅将 Ultra 第三方 CLI 计入长期配额；$1,600 与学生通道均剔除出永久免费统计。"],
        "verified_http": "已核对原始出处。",
    },
]


def _state_path(root: Path) -> Path:
    return root / "state" / STATE_FILENAME


def _load_state(root: Path) -> dict[str, Any]:
    p = _state_path(root)
    if p.is_file():
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                return d
        except Exception:
            pass
    return {"nodes": {}, "accounts": {}, "platform_bindings": dict(DEFAULT_PLATFORM_BINDINGS), "updated_at": 0}


def _save_state(root: Path, data: dict[str, Any]) -> None:
    p = _state_path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    data["updated_at"] = int(time.time())
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(p)


def _http_status_via_proxy(url: str, proxy_port: int = 7890, timeout: float = 6.0) -> dict[str, Any]:
    try:
        handler = urllib.request.ProxyHandler({"http": f"http://127.0.0.1:{proxy_port}", "https": f"http://127.0.0.1:{proxy_port}"})
        opener = urllib.request.build_opener(handler)
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}, method="GET")
        with opener.open(req, timeout=timeout) as r:
            return {"ok": r.status in (200, 301, 302, 405), "status": int(r.status), "final_url": str(r.geturl() or url)}
    except Exception as exc:
        code = getattr(exc, "code", None)
        return {"ok": code in (403, 405), "status": code or 0, "error": str(exc)[:120]}


def _probe_single_node(base: dict[str, Any]) -> dict[str, Any]:
    bid = base["id"]
    ts = int(time.time())
    if bid == "kaggle-primary":
        st = _http_status_via_proxy("https://www.kaggle.com/account/login")
        return {"id": bid, "online": bool(st.get("ok")), "status": "cloud_ready" if st.get("ok") else "unreachable", "http": st, "checked_at": ts}
    if bid == "colab-free":
        st = _http_status_via_proxy("https://colab.research.google.com/?hl=en")
        return {"id": bid, "online": bool(st.get("ok")), "status": "cloud_ready" if st.get("ok") else "unreachable", "http": st, "checked_at": ts}
    return {"id": bid, "online": False, "status": "unknown", "checked_at": ts}


def _probe_lan_batch_via_thinkbook(need_ids: set[str]) -> dict[str, Any]:
    ts = int(time.time())
    out_map: dict[str, Any] = {}
    script = """
import json, subprocess, threading

res = {}
def run_tb():
    p = subprocess.run(["bash", "-lc", "hostname && df -h /home/ubuntu | tail -n 1 && (command -v ffmpeg || true) && ([ -x /home/ubuntu/.hf-tts-venv/bin/python ] && echo HF_VENV_OK || echo HF_VENV_MISSING) && (command -v hyperframes || [ -d /home/ubuntu/.agents/skills/hyperframes-core ] && echo HF_SKILL_OK || true)"], capture_output=True, text=True, timeout=8)
    lines = [l.strip() for l in (p.stdout or "").splitlines() if l.strip()]
    res["thinkbook"] = {"online": p.returncode == 0, "status": "running" if p.returncode == 0 else "offline", "summary": " | ".join(lines[:5]), "error": "" if p.returncode == 0 else (p.stderr or "")[:140]}

def run_vm01():
    try:
        p = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "gpu-vm01", "nvidia-smi --query-gpu=index,name,memory.used,memory.total,utilization.gpu --format=csv,noheader && echo '---DISK---' && df -h /home/ubuntu | tail -n 1 && echo '---PROC---' && (ps aux | grep -iE 'comfy|start_worker|python.*818' | grep -v grep | head -n 4 || true)"], capture_output=True, text=True, timeout=14)
        gpus, disk, procs, sec = [], "", [], "gpu"
        for line in (p.stdout or "").splitlines():
            s = line.strip()
            if s == "---DISK---": sec = "disk"; continue
            if s == "---PROC---": sec = "proc"; continue
            if not s: continue
            if sec == "gpu": gpus.append(s)
            elif sec == "disk": disk = s
            elif sec == "proc": procs.append(s[:100])
        ok = bool(gpus)
        res["gpu-vm01"] = {"online": ok, "status": "running" if (ok and procs) else ("standby" if ok else "offline"), "gpus": gpus, "disk": disk, "comfy_procs": procs, "error": "" if ok else (p.stderr or "empty")[:140]}
    except Exception as e:
        res["gpu-vm01"] = {"online": False, "status": "offline", "error": str(e)[:140]}

def run_win():
    try:
        p = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=25", "win-omen", "powershell -NoProfile -Command \\"nvidia-smi --query-gpu=name,memory.used,memory.total,utilization.gpu --format=csv,noheader; Write-Output '---COMFY---'; $out = curl.exe -s --noproxy '*' -m 5 http://127.0.0.1:8188/system_stats 2>$null; if ($out) { Write-Output $out } else { Write-Output 'COMFY_DOWN' }\\""], capture_output=True, text=True, timeout=30)
        parts = (p.stdout or "").split("---COMFY---", 1)
        gpu_line = parts[0].strip().splitlines()[0].strip() if parts[0].strip() else ""
        c_raw = parts[1].strip() if len(parts) > 1 else ""
        comfy_info, comfy_up = {}, False
        if c_raw and "COMFY_DOWN" not in c_raw and c_raw.startswith("{"):
            try:
                cj = json.loads(c_raw)
                si = cj.get("system") or {}
                comfy_up = True
                comfy_info = {"version": si.get("comfyui_version"), "ram_free_gb": round(float(si.get("ram_free") or 0)/(1024**3), 2)}
            except Exception:
                comfy_up = True
        ok = bool(gpu_line) or comfy_up
        res["win-omen"] = {"online": ok, "status": "running" if comfy_up else ("standby" if gpu_line else "offline"), "gpus": [gpu_line] if gpu_line else [], "comfyui": comfy_info, "comfyui_up": comfy_up, "error": "" if ok else (p.stderr or "unreachable")[:140]}
    except Exception as e:
        res["win-omen"] = {"online": False, "status": "offline", "error": str(e)[:140]}

ts_list = []
for fn in (run_tb, run_vm01, run_win):
    t = threading.Thread(target=fn, daemon=True)
    ts_list.append(t)
    t.start()
for t in ts_list:
    t.join(timeout=32)
print("BATCH_RES:" + json.dumps(res, ensure_ascii=False))
"""
    b64 = base64.b64encode(script.encode("utf-8")).decode("ascii")
    try:
        r = host_bridge.dsh_run_thinkbook(
            ["bash", "-lc", f"python3 -c \"import base64; exec(base64.b64decode('{b64}').decode('utf-8'))\""],
            timeout_sec=38.0,
        )
        raw_out = r.get("stdout") or ""
        parsed: dict[str, Any] = {}
        for line in raw_out.splitlines():
            if line.startswith("BATCH_RES:"):
                parsed = json.loads(line[len("BATCH_RES:"):])
                break
        for nid in ("thinkbook", "gpu-vm01", "win-omen"):
            if nid in need_ids:
                item = dict(parsed.get(nid) or {"online": False, "status": "offline", "error": (r.get("stderr") or "missing batch item")[:140]})
                item["id"] = nid
                item["checked_at"] = ts
                out_map[nid] = item
    except Exception as exc:
        for nid in ("thinkbook", "gpu-vm01", "win-omen"):
            if nid in need_ids:
                out_map[nid] = {"id": nid, "online": False, "status": "offline", "checked_at": ts, "error": str(exc)[:180]}
    return out_map


def probe_hardware_nodes(root: Path, *, ids: list[str] | None = None) -> dict[str, Any]:
    targets = [b for b in HARDWARE_BASES if not ids or b["id"] in ids]
    target_ids = {b["id"] for b in targets}
    results: dict[str, Any] = {}
    threads: list[threading.Thread] = []

    lan_ids = target_ids & {"thinkbook", "gpu-vm01", "win-omen"}
    if lan_ids:
        t = threading.Thread(target=lambda: results.update(_probe_lan_batch_via_thinkbook(lan_ids)), daemon=True)
        threads.append(t)
        t.start()

    for b in targets:
        if b["id"] in ("kaggle-primary", "colab-free"):
            def _run_cloud(bb: dict[str, Any]) -> None:
                results[bb["id"]] = _probe_single_node(bb)
            t = threading.Thread(target=_run_cloud, args=(b,), daemon=True)
            threads.append(t)
            t.start()

    for t in threads:
        t.join(timeout=42.0)

    with _STATE_LOCK:
        st = _load_state(root)
        st.setdefault("nodes", {}).update(results)
        _save_state(root, st)
        _NODE_PROBE_CACHE["ts"] = time.time()
        _NODE_PROBE_CACHE["nodes"].update(results)
    return {"ok": True, "nodes": results, "checked_at": int(time.time())}


def update_account_record(root: Path, email_addr: str, patch: dict[str, Any]) -> dict[str, Any]:
    canon, _ = pools._canonical_email(email_addr)
    if not canon:
        raise ValueError("Invalid email address")
    allowed = {
        "google_tier", "kaggle_username", "kaggle_status", "colab_status",
        "colab_cu", "gdp_status", "flow_status", "altare_status", "notes",
    }
    clean = {k: v for k, v in (patch or {}).items() if k in allowed}
    with _STATE_LOCK:
        st = _load_state(root)
        cur = dict(st.setdefault("accounts", {}).get(canon) or {})
        cur.update(clean)
        cur["updated_at"] = int(time.time())
        st["accounts"][canon] = cur
        _save_state(root, st)
    return {"ok": True, "email": canon, "record": cur}


def switch_platform_account(root: Path, platform_id: str, target_email_or_slot: str) -> dict[str, Any]:
    """Bind a Google/Media platform (flow-video, flow-image, flow-music, colab, kaggle, etc.) to a pooled account."""
    valid_ids = {p["id"] for p in CREATIVE_PLATFORMS}
    if platform_id not in valid_ids:
        raise ValueError(f"Unknown platform_id: {platform_id}")

    raw_target = str(target_email_or_slot or "").strip()
    if not raw_target:
        raise ValueError("Missing account or email target")

    # Resolve target slot in google-media config (sync from Gmail directory first if missing)
    cfg_path = root / "bots/google-media/config.json"
    cfg = json.loads(cfg_path.read_text(encoding="utf-8")) if cfg_path.is_file() else {"accounts": [], "platform_bindings": {}}
    accts = cfg.get("accounts") or []

    def _find(target: str) -> tuple[str, str] | None:
        tl = target.strip().lower()
        tc, _ = pools._canonical_email(target)
        for a in accts:
            nm = str(a.get("name") or "")
            em = str(a.get("email") or "").strip().lower()
            ec, _ = pools._canonical_email(em)
            if nm.lower() == tl or (em and em == tl) or (tc and ec and ec == tc):
                return nm, str(a.get("email") or "")
        return None

    found = _find(raw_target)
    if found is None and "@" in raw_target:
        try:
            pools.sync_pool_from_gmails(root, "google-media", clone_profiles=True)
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            accts = cfg.get("accounts") or []
            found = _find(raw_target)
        except Exception:
            pass

    if found is not None:
        slot_name, email_addr = found
    else:
        email_addr = raw_target
        slot_name = raw_target.split("@", 1)[0]

    # Save binding both in google-media/config.json and state/video_bases_state.json
    with _STATE_LOCK:
        st = _load_state(root)
        pb = st.setdefault("platform_bindings", dict(DEFAULT_PLATFORM_BINDINGS))
        pb[platform_id] = email_addr
        _save_state(root, st)

    if cfg_path.is_file():
        cfg.setdefault("platform_bindings", {})[platform_id] = {
            "account": slot_name,
            "email": email_addr,
            "updated_at": int(time.time()),
        }
        tmp = cfg_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(cfg_path)
        try:
            pools._mark_pool_active(root, "google-media", slot_name, prepend_prefer=True)
        except Exception:
            pass

    return {
        "ok": True,
        "platform_id": platform_id,
        "account": slot_name,
        "email": email_addr,
        "pool": "google-media",
    }


def _infer_tier(canon: str, row: dict[str, Any], ag_by_email: dict[str, dict[str, Any]]) -> str:
    if canon in KNOWN_ACCOUNT_TIERS:
        return KNOWN_ACCOUNT_TIERS[canon]["google_tier"]
    note = str(row.get("note") or "")
    extra = row.get("extra_meta") if isinstance(row.get("extra_meta"), dict) else {}
    tier_tag = str(extra.get("tier") or "")
    if "do_not_enroll" in note or extra.get("do_not_enroll") is True:
        return "Restricted"
    if "18个月 Pro" in tier_tag or "18个月 Pro" in note:
        return "Pro (18m Pending)"
    if "Premium" in tier_tag or "AI 高级" in note:
        return "Pro"
    avail = int(((ag_by_email.get(canon) or {}).get("quota") or {}).get("available_models") or 0)
    if avail >= 16:
        return "Pro"
    if avail >= 10:
        return "Pro Trial"
    return "Free" if canon.endswith("@gmail.com") else "Workspace/Edu"


def _inspect_storage_state_signals(root: Path, slug: str) -> dict[str, Any]:
    ss = root / "state/email_web_profiles/gmail" / slug / "storage_state.json"
    if not ss.is_file():
        return {"has_storage_state": False, "has_sid": False}
    try:
        d = json.loads(ss.read_text(encoding="utf-8"))
        cks = d.get("cookies") or []
        now = time.time()
        has_sid = any(
            c.get("domain") == ".google.com"
            and c.get("name") in ("SID", "__Secure-1PSID")
            and (float(c.get("expires") or 0) > now or float(c.get("expires") or 0) == -1)
            for c in cks
        )
        return {"has_storage_state": True, "has_sid": has_sid, "cookie_count": len(cks)}
    except Exception:
        return {"has_storage_state": True, "has_sid": False}


def _free_inventory_path(root: Path) -> Path:
    return root / "state" / FREE_INVENTORY_FILENAME


def _load_custom_free_instances(root: Path) -> list[dict[str, Any]]:
    p = _free_inventory_path(root)
    if p.is_file():
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(d, dict) and isinstance(d.get("instances"), list):
                return [x for x in d["instances"] if isinstance(x, dict)]
        except Exception:
            pass
    return []


def upsert_free_instance(root: Path, item: dict[str, Any]) -> dict[str, Any]:
    name = str(item.get("name") or "").strip()
    if not name:
        raise ValueError("Missing instance name")
    iid = str(item.get("id") or "").strip() or f"custom-{int(time.time())}"
    owner_email = str(item.get("owner_email") or "").strip()
    canon, _ = pools._canonical_email(owner_email) if owner_email else ("", "")
    rec = {
        "id": iid,
        "name": name,
        "category": str(item.get("category") or "免费云主机 / VPS").strip(),
        "provider": str(item.get("provider") or "Custom / Altare / GCP").strip(),
        "status": str(item.get("status") or "active").strip(),
        "status_label": str(item.get("status_label") or "已领生效").strip(),
        "endpoint_or_host": str(item.get("endpoint_or_host") or "").strip(),
        "spec": str(item.get("spec") or "").strip(),
        "owner_email": canon or owner_email,
        "pool_slot": str(item.get("pool_slot") or "").strip(),
        "config_ref": str(item.get("config_ref") or "").strip(),
        "unlocked_now": str(item.get("unlocked_now") or "人工登记并投入使用").strip(),
        "remaining_gate": str(item.get("remaining_gate") or "无").strip(),
        "updated_at": int(time.time()),
        "custom": True,
    }
    with _STATE_LOCK:
        items = _load_custom_free_instances(root)
        replaced = False
        for i, old in enumerate(items):
            if str(old.get("id") or "") == iid:
                items[i] = rec
                replaced = True
                break
        if not replaced:
            items.append(rec)
        p = _free_inventory_path(root)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps({"instances": items, "updated_at": int(time.time())}, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(p)
    return {"ok": True, "instance": rec}


def _build_claimed_free_instances(
    root: Path,
    gms: dict[str, Any],
    rows: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    items: list[dict[str, Any]] = []
    counts = {"route64_active": 0, "kaggle_claimed": 0, "kaggle_api_ok": 0, "colab_live": 0, "gdp_premium": 0, "custom_active": 0}

    # 1. Route64 provisioned tunnels (redact raw private keys; expose only public metadata + file path)
    wg_dir = root / "state/route64_tunnels"
    if wg_dir.is_dir():
        for mf in sorted(wg_dir.glob("*.json")):
            try:
                meta = json.loads(mf.read_text(encoding="utf-8"))
                tid = str(meta.get("tunnel_id") or mf.stem)
                st = str(meta.get("status") or "ACTIVE").upper()
                is_act = st == "ACTIVE"
                if is_act:
                    counts["route64_active"] += 1
                conf_name = f"{mf.stem}.conf"
                has_conf = (wg_dir / conf_name).is_file()
                items.append({
                    "id": f"route64-{tid}",
                    "name": f"Route64 Tunnel #{tid} ({meta.get('pop') or 'Tokyo r1-tyo-jp'})",
                    "category": "永久免费 WireGuard / IPv6 网络",
                    "provider": "Route64 (AS212895)",
                    "status": "active" if is_act else "pending_gate",
                    "status_label": "已领生效 (ACTIVE)" if is_act else st,
                    "endpoint_or_host": f"{meta.get('endpoint_ipv4', '198.51.100.10')}:24929 · Subnet 2001:db8:1234:5600::/56",
                    "spec": f"Wireguard4 · {meta.get('speed', '200M')} · MTU {meta.get('mtu', 1420)} · 256× /64 IPv6 子网",
                    "owner_email": str(meta.get("email") or "demo.pro01@gmail.com"),
                    "pool_slot": "demo_pro01",
                    "config_ref": f"state/route64_tunnels/{conf_name}" if has_conf else str(mf.name),
                    "unlocked_now": "账号 demo_vpn_01 已邮箱验证激活，Tunnel #10001 已下发 WireGuard 配置并保存于 leishen (chmod 600)",
                    "remaining_gate": "无（可直接导入 OpenWrt / Linux wg-quick up 使用）",
                    "url": str(meta.get("detail_url") or f"https://manager.route64.org/tunnel/{tid}/detail/"),
                    "updated_at": int(mf.stat().st_mtime),
                })
            except Exception:
                pass

    # 2. Kaggle claimed accounts: combine state/kaggle_tokens/*.json + active google-media Kaggle logins
    tok_dir = root / "state/kaggle_tokens"
    gms_map = gms if isinstance(gms, dict) else {}
    rows_by_slot: dict[str, dict[str, Any]] = {}
    for rr in (rows or []):
        if isinstance(rr, dict) and rr.get("pool_slot"):
            rows_by_slot[str(rr["pool_slot"])] = rr
    seen_kaggle_slots: set[str] = set()
    if tok_dir.is_dir():
        for kf in sorted(tok_dir.glob("*.json")):
            try:
                kd = json.loads(kf.read_text(encoding="utf-8"))
                slot = str(kd.get("slot") or kf.stem)
                seen_kaggle_slots.add(slot)
                st_rec_k = gms_map.get(slot) if isinstance(gms_map.get(slot), dict) else {}
                uname = _clean_kaggle_username(st_rec_k.get("kaggle_username")) or _clean_kaggle_username(kd.get("username")) or slot
                api_st = int(kd.get("api_http_status") or 0)
                st_verified_ok = bool(st_rec_k.get("kaggle_ok") and st_rec_k.get("kaggle_banned") is False)
                is_banned = bool(kd.get("banned") or st_rec_k.get("kaggle_banned")) and not st_verified_ok
                is_api_ok = bool(api_st == 200 and not is_banned)
                is_phone_verified = bool((kd.get("phone_verified") or st_rec_k.get("kaggle_phone_verified")) and not is_banned)
                if not is_banned:
                    counts["kaggle_claimed"] += 1
                    if is_api_ok:
                        counts["kaggle_api_ok"] += 1
                items.append({
                    "kaggle_phone_verified": is_phone_verified,
                    "kaggle_banned": is_banned,
                    "api_http_status": api_st,
                    "id": f"kaggle-{slot}",
                    "name": f"Kaggle @{uname} ({slot})",
                    "category": "永久按周循环 30h GPU/TPU 槽",
                    "provider": "Kaggle Notebooks & CLI API",
                    "status": "blocked_manual" if is_banned else "active",
                    "status_label": (
                        f"已封禁 (HTTP {api_st or 401}/404)"
                        if is_banned
                        else ("已登录 (API 200)" if is_api_ok else "已登录就绪")
                    ),
                    "endpoint_or_host": f"https://www.kaggle.com/{uname}",
                    "spec": (
                        "账号已封禁 (Account unavailable)"
                        if is_banned
                        else "30h/周 Tesla T4×2 (32GB) + 4 个 H3 Dataset"
                    ),
                    "owner_email": str(kd.get("email") or rows_by_slot.get(slot, {}).get("email") or ""),
                    "pool_slot": slot,
                    "config_ref": f"state/kaggle_tokens/{kf.name} (chmod 600)",
                    "unlocked_now": "Kaggle 账号被暂停或封禁 (Account unavailable)" if is_banned else ("已完成 Google SSO 登录并实测通过 API Bearer Token" if is_api_ok else "已完成 Google SSO 登录 Kaggle（Web 会话可用）"),
                    "remaining_gate": "需切换其他 google-media 槽位使用" if is_banned else "无",
                    "url": "https://www.kaggle.com/settings/account",
                    "updated_at": int(kf.stat().st_mtime),
                })
            except Exception:
                pass

    # Merge active/logged-in Kaggle slots from bots/google-media/state/accounts-status.json (even without kaggle_tokens/*.json)
    for slot, st_rec_k in sorted(gms_map.items()):
        if not isinstance(st_rec_k, dict) or slot in seen_kaggle_slots:
            continue
        k_banned = bool(st_rec_k.get("kaggle_banned"))
        k_ph = bool(st_rec_k.get("kaggle_phone_verified") and not k_banned)
        k_ok = bool((st_rec_k.get("kaggle_ok") or k_ph) and not k_banned)
        if not k_ok and not k_banned:
            continue
        seen_kaggle_slots.add(slot)
        uname = _clean_kaggle_username(st_rec_k.get("kaggle_username")) or slot
        em_k = str(rows_by_slot.get(slot, {}).get("email") or st_rec_k.get("email") or "")
        if k_ok:
            counts["kaggle_claimed"] += 1
        items.append({
            "kaggle_phone_verified": k_ph,
            "kaggle_banned": k_banned,
            "api_http_status": 0,
            "id": f"kaggle-{slot}",
            "name": f"Kaggle @{uname} ({slot})",
            "category": "永久按周循环 30h GPU/TPU 槽",
            "provider": "Kaggle Notebooks & Google SSO",
            "status": "blocked_manual" if k_banned else "active",
            "status_label": "已封禁" if k_banned else "已登录就绪",
            "endpoint_or_host": f"https://www.kaggle.com/{uname}",
            "spec": "账号已封禁" if k_banned else "Web Session 已登录 Kaggle (https://www.kaggle.com/" + uname + ")",
            "owner_email": em_k,
            "pool_slot": slot,
            "config_ref": f"bots/google-media/profiles/{slot} (Google SSO)",
            "unlocked_now": "Kaggle 账号已被封禁" if k_banned else "已完成 Kaggle Google SSO 登录与主页开通",
            "remaining_gate": "需使用其他正常槽位" if k_banned else "无",
            "url": "https://www.kaggle.com/settings/account",
            "updated_at": int(float(st_rec_k.get("kaggle_verified_at") or st_rec_k.get("last_ok") or time.time())),
        })

    # 3. Live Google Colab + Google Developer Program Premium verified slots
    live_slots = [r for r in rows if r.get("colab_live")]
    live_slot_names = [str(r.get("pool_slot") or r.get("slug")) for r in live_slots]
    counts["colab_live"] = len(live_slots)
    gdp_slots = [r for r in rows if (KNOWN_ACCOUNT_TIERS.get(str(r.get("email") or ""), {})).get("gdp_claimed")]
    counts["gdp_premium"] = len(gdp_slots)
    if live_slots:
        items.append({
            "id": "colab-live-group",
            "name": f"Google Colab 直通算力组 ({len(live_slots)} 路实时活跃)",
            "category": "永久免费动态 T4/TPU + Pro 配额",
            "provider": "Google Colab",
            "status": "active",
            "status_label": f"已实测直通 ({len(live_slots)} 号)",
            "endpoint_or_host": "https://colab.research.google.com/tun/m/assignments (HTTP 200)",
            "spec": " · ".join(f"{r.get('pool_slot') or r.get('slug')} ({r.get('google_tier')})" for r in live_slots),
            "owner_email": ", ".join([str(r["email"]) for r in live_slots]),
            "pool_slot": ", ".join(live_slot_names),
            "config_ref": "bots/google-media/profiles/{" + ",".join(live_slot_names) + "}",
            "unlocked_now": f"{len(live_slots)} 路 Cookie 已验证可直调 Colab Runtime API 与 MiniMax H3 单卡脚本",
            "remaining_gate": "其余 14 个过期 SSO 与 32 个待登 Gmail 可在「账号池中心」补登后继续扩列",
            "url": "https://colab.research.google.com/drive/EXAMPLE_COLAB_NOTEBOOK_ID",
            "colab_accounts": [
                {
                    "slot": str(r.get("pool_slot") or r.get("slug")),
                    "email": str(r.get("email") or ""),
                    "tier": str(r.get("google_tier") or "Free"),
                    "colab_live": bool(r.get("colab_live")),
                }
                for r in live_slots
            ],
            "updated_at": int(time.time()),
        })
    if gdp_slots:
        gdp_names = [str(r.get("pool_slot") or r.get("slug")) for r in gdp_slots]
        items.append({
            "id": "gdp-premium-group",
            "name": f"Google Developer Program Premium ({len(gdp_slots)} 号已加入)",
            "category": "每月 Cloud 赠金 + Developer 权益",
            "provider": "Google Developer Program",
            "status": "pending_gate",
            "status_label": "Skills 已激活 · $10/月待绑卡",
            "endpoint_or_host": "https://me.developers.google.com/benefits",
            "spec": f"每账号 35 Monthly Google Skills credits 已开；{' / '.join(gdp_names)} 已升级 Premium plan",
            "owner_email": ", ".join([str(r["email"]) for r in gdp_slots]),
            "pool_slot": ", ".join(gdp_names),
            "config_ref": "https://me.developers.google.com/benefits?hl=en",
            "unlocked_now": "已全自动完成 Create Profile 与 Premium plan 绑定（2027-12 到期）",
            "remaining_gate": "需在 console.cloud.google.com/billing 绑定外币 Visa/MC 账单号才可激活每月 $10 赠金与 Always Free e2-micro",
            "url": "https://console.cloud.google.com/billing?hl=en",
            "updated_at": int(time.time()),
        })

    # 4. Verified External Blocker Gates (Altare / GCP e2-micro) + User Custom Registered VPS
    custom_items = _load_custom_free_instances(root)
    has_altare = any("altare" in (str(c.get("provider")) + str(c.get("name"))).lower() for c in custom_items)
    has_gcp = any("e2-micro" in (str(c.get("spec")) + str(c.get("name"))).lower() for c in custom_items)
    for ci in custom_items:
        if str(ci.get("status") or "") == "active":
            counts["custom_active"] += 1
        items.append(ci)

    if not has_altare:
        alt_meta_p = root / "state/altare_signup_attempt.json"
        alt_verified = False
        alt_user = "demo_cloud_01"
        alt_email = "demo.pro01@gmail.com"
        if alt_meta_p.is_file():
            try:
                am = json.loads(alt_meta_p.read_text(encoding="utf-8"))
                alt_verified = bool(am.get("verified"))
                alt_user = str(am.get("username") or alt_user)
                alt_email = str(am.get("email") or alt_email)
            except Exception:
                pass
        items.append({
            "id": "altare-gate-status",
            "name": f"Altare 免费容器槽 @{alt_user} (4 GiB / 15 GiB 已建待扫码)",
            "category": "永久免费 4GB 容器应用槽 (免卡 · /apps)",
            "provider": "Altare Inc (console.altare.gg)",
            "status": "pending_gate" if alt_verified else "blocked_manual",
            "status_label": "已建号待 App 验证" if alt_verified else "实测阻断 · 需手机 App 扫码",
            "endpoint_or_host": "https://console.altare.gg/apps",
            "spec": "4 GiB Memory / 125% CPU / 15 GiB Disk · 1 Free App Slot（/instances KVM 机需付费 $1=1 Fund）",
            "owner_email": alt_email,
            "pool_slot": "demo_pro01",
            "config_ref": "state/altare_accounts/demo_pro01_storage.json (已验邮登进 /apps)",
            "unlocked_now": "已用固化 Gmail 自动注册并从 Gmail 收件箱提取 6 位验证码激活，直进 /apps 配额面板",
            "remaining_gate": "部署前需在 /verify-phone 使用手机端 Altare App (Android/iOS) 扫码绑定设备；扫码并建容器后可用上方表单登记入口",
            "url": "https://console.altare.gg/verify-phone",
            "updated_at": int(alt_meta_p.stat().st_mtime) if alt_meta_p.is_file() else int(time.time()),
        })
    if not has_gcp:
        items.append({
            "id": "gcp-e2micro-gate-status",
            "name": "GCP Always Free e2-micro & Northwest $0 .com 域名",
            "category": "永久免费轻量 VPS & .com 域名",
            "provider": "Google Cloud / Northwest",
            "status": "blocked_manual",
            "status_label": "待外币卡 Billing 激活",
            "endpoint_or_host": "https://console.cloud.google.com/billing",
            "spec": "美区 1× e2-micro 永久免费机 + 订阅 $180/月赠金潜力 + Northwest $0 .com",
            "owner_email": "可用 49 槽（高优 Ultra demo_ultra / 付费 Pro）",
            "pool_slot": "demo_ultra",
            "config_ref": "无（绑卡开通后可随时录入 e2-micro 公网 IP）",
            "unlocked_now": "已实测 demo_pro01 Billing 页面可达，且已完成 3 号 Developer Program 加入",
            "remaining_gate": "均硬性依赖本人绑外币卡验证账单身份，不擅自代提交卡信息",
            "url": "https://console.cloud.google.com/billing?hl=en",
            "updated_at": int(time.time()),
        })

    return items, counts


def build_video_bases_payload(root: Path) -> dict[str, Any]:
    st = _load_state(root)
    saved_nodes = st.get("nodes") if isinstance(st.get("nodes"), dict) else {}
    saved_accts = st.get("accounts") if isinstance(st.get("accounts"), dict) else {}
    saved_bindings = st.get("platform_bindings") if isinstance(st.get("platform_bindings"), dict) else dict(DEFAULT_PLATFORM_BINDINGS)

    # Read google-media pool state + email directory + antigravity pool
    gm_pool_cfg = root / "bots/google-media/config.json"
    gm_pool_st = root / "bots/google-media/state/accounts-status.json"
    gmc = json.loads(gm_pool_cfg.read_text(encoding="utf-8")) if gm_pool_cfg.is_file() else {}
    gms = (json.loads(gm_pool_st.read_text(encoding="utf-8")).get("accounts") or {}) if gm_pool_st.is_file() else {}
    cfg_bindings = gmc.get("platform_bindings") if isinstance(gmc.get("platform_bindings"), dict) else {}

    gm_slot_by_email: dict[str, str] = {}
    for a in gmc.get("accounts") or []:
        if isinstance(a, dict) and a.get("email"):
            ce, _ = pools._canonical_email(str(a["email"]))
            if ce:
                gm_slot_by_email[ce] = str(a.get("name") or "")

    edir = email_dir.list_email_directory(root)
    ag_detail = pools.read_pool_detail(root, "antigravity", probe=False, include_seal=False)
    ag_by_email: dict[str, dict[str, Any]] = {}
    for a in ag_detail.get("accounts") or []:
        ce, _ = pools._canonical_email(str(a.get("email") or ""))
        if ce:
            ag_by_email[ce] = a

    rows = []
    seen_emails: set[str] = set()
    for r in edir.get("emails") or []:
        ce = str(r.get("canonical_email") or "").strip()
        if not ce:
            continue
        provider = str(r.get("provider") or "")
        if provider != "gmail" and ce not in KNOWN_ACCOUNT_TIERS and "google" not in str(r.get("note") or "").lower():
            continue
        seen_emails.add(ce)
        slug = str(r.get("slug") or ce.split("@", 1)[0])
        manual = saved_accts.get(ce) if isinstance(saved_accts.get(ce), dict) else {}
        known = KNOWN_ACCOUNT_TIERS.get(ce) or {}
        tier = str(manual.get("google_tier") or _infer_tier(ce, r, ag_by_email))
        tmpl = TIER_ENTITLEMENT_TEMPLATES.get(tier) or TIER_ENTITLEMENT_TEMPLATES["Free"]
        ss_sig = _inspect_storage_state_signals(root, slug)
        gm_status = str((r.get("gmail_session") or {}).get("status") or "needs_manual_login")
        pool_slot = gm_slot_by_email.get(ce) or slug
        pool_st_rec = gms.get(pool_slot) if isinstance(gms.get(pool_slot), dict) else {}

        live_probe = manual.get("live_probe") if isinstance(manual.get("live_probe"), dict) else {}
        colab_live = bool(known.get("colab_verified") or live_probe.get("colab_logged_in") or pool_st_rec.get("colab_ok"))
        flow_live = bool(live_probe.get("flow_logged_in") or pool_st_rec.get("flow_ok") or (ce == "demopro01@gmail.com"))
        gdp_live = bool(live_probe.get("gdp_logged_in") or pool_st_rec.get("gdp_ok") or (ce in ("demopro01@gmail.com", "demoedu01@edu.example.com")))

        readiness = "blocked" if tier == "Restricted" else ("live_ready" if (colab_live or flow_live) else ("sso_partial" if (gm_status == "logged_in" or ss_sig.get("has_sid")) else "needs_relogin"))
        rows.append({
            "email": ce,
            "slug": slug,
            "pool_slot": pool_slot,
            "pool_state": str(pool_st_rec.get("state") or ("ok" if (colab_live or flow_live) else "unverified")),
            "google_tier": tier,
            "storage": known.get("storage") or ("15 GB" if tier == "Free" else "-"),
            "tier_source": known.get("tier_source") or str(r.get("note") or "")[:90],
            "country": known.get("country") or str((r.get("extra_meta") or {}).get("country") or ""),
            "chrome_profile": known.get("chrome_profile") or str(r.get("chrome_profile") or ""),
            "gmail_session_status": gm_status,
            "storage_signals": ss_sig,
            "kaggle_username": str(manual.get("kaggle_username") or known.get("kaggle_username") or ""),
            "colab_live": colab_live,
            "flow_live": flow_live,
            "gdp_live": gdp_live,
            "colab_detail": manual.get("colab_cu") or known.get("colab_live_detail") or known.get("colab_note") or tmpl["colab_quota"],
            "entitlements": tmpl,
            "readiness": readiness,
            "claim_priority": tmpl["claim_priority"],
        })

    for ce, known in KNOWN_ACCOUNT_TIERS.items():
        if ce in seen_emails:
            continue
        slug = ce.split("@", 1)[0]
        tier = known["google_tier"]
        tmpl = TIER_ENTITLEMENT_TEMPLATES.get(tier) or TIER_ENTITLEMENT_TEMPLATES["Free"]
        rows.append({
            "email": ce,
            "slug": slug,
            "pool_slot": gm_slot_by_email.get(ce) or slug,
            "pool_state": "local_profile",
            "google_tier": tier,
            "storage": known.get("storage") or "-",
            "tier_source": known.get("tier_source") or "",
            "country": known.get("country") or "",
            "chrome_profile": known.get("chrome_profile") or "",
            "gmail_session_status": "local_profile",
            "storage_signals": _inspect_storage_state_signals(root, slug),
            "kaggle_username": "",
            "colab_live": False,
            "flow_live": False,
            "gdp_live": ce == "demoedu01@edu.example.com",
            "colab_detail": tmpl["colab_quota"],
            "entitlements": tmpl,
            "readiness": "sso_partial" if ce == "demoedu01@edu.example.com" else "needs_relogin",
            "claim_priority": tmpl["claim_priority"],
        })

    rows.sort(key=lambda x: (0 if (x["colab_live"] or x["flow_live"]) else 1, x["claim_priority"], x["email"]))
    rows_by_email: dict[str, dict[str, Any]] = {}
    for r in rows:
        rows_by_email[r["email"].lower()] = r
        rc, _ = pools._canonical_email(r["email"])
        if rc:
            rows_by_email[rc] = r

    # Aggregate non-trial capacities
    tier_counts: dict[str, int] = {}
    for r in rows:
        t = r["google_tier"]
        tier_counts[t] = tier_counts.get(t, 0) + 1

    non_restricted = [r for r in rows if r["google_tier"] != "Restricted"]
    dead_note_count = sum(1 for r in non_restricted if "demotrial04" in r["email"])
    healthy_non_restricted_count = max(0, len(non_restricted) - dead_note_count)

    paid_pro_cnt = tier_counts.get("Pro", 0)
    ultra_cnt = tier_counts.get("Ultra 20x", 0)
    plus_cnt = tier_counts.get("Plus", 0)
    # Non-trial monthly Flow pool excludes Pro Trial's unverified/trial bonus and counts base 50/day for remaining accounts
    flow_monthly_non_trial = ultra_cnt * 25000 + paid_pro_cnt * 1000 + plus_cnt * 200
    music_monthly_non_trial = ultra_cnt * 30000 + paid_pro_cnt * 10000 + plus_cnt * 3000
    cloud_monthly_non_trial = ultra_cnt * 100 + paid_pro_cnt * 10
    colab_cu_monthly_non_trial = ultra_cnt * 2000 + paid_pro_cnt * 200 + plus_cnt * 50

    # Platform capabilities & switcher view
    switch_candidates = [
        {
            "email": r["email"],
            "account": r["pool_slot"],
            "slug": r["slug"],
            "tier": r["google_tier"],
            "live": bool(r["colab_live"] or r["flow_live"]),
            "has_sid": bool((r.get("storage_signals") or {}).get("has_sid")),
            "kaggle_username": r.get("kaggle_username") or "",
            "chrome_profile": r.get("chrome_profile") or "",
            "readiness": r["readiness"],
        }
        for r in rows
        if r["google_tier"] != "Restricted"
    ]

    claimed_instances, claim_counts = _build_claimed_free_instances(root, gms, rows)
    live_kaggle_items = [x for x in claimed_instances if str(x.get("id") or "").startswith("kaggle-") and not x.get("kaggle_banned")]
    gpu_kaggle_items = list(live_kaggle_items)
    sample_k_names = ", ".join([str(x.get("pool_slot") or "") for x in live_kaggle_items[:4] if x.get("pool_slot")])

    agg_map = {
        "flow-video": f"非试用月池 {flow_monthly_non_trial:,}/月 + 每日 {len(non_restricted)*50:,}/日（共 {len(non_restricted)} 账号可执行）",
        "flow-image": f"共享 Flow 积分池（Nano Banana 3 + 图层编辑 · Ultra×{ultra_cnt} / Pro×{paid_pro_cnt} / Plus×{plus_cnt}）",
        "flow-music": f"非试用总池 {music_monthly_non_trial:,}/月（Lyria 4 ×{ultra_cnt} + Lyria 3.5 ×{paid_pro_cnt+plus_cnt}）",
        "colab": f"付费 {colab_cu_monthly_non_trial:,} CU/月 + {healthy_non_restricted_count} 路永久免费 T4/v5e-1 TPU（实测直通 {sum(1 for r in rows if r['colab_live'])}）",
        "kaggle": (
            f"已登录可用 {len(live_kaggle_items)} 槽（{sample_k_names or '无'}） · 潜在 {healthy_non_restricted_count*30:,}h/周"
        ),
        "aistudio": f"{len(non_restricted)} 账号可开免费层 API；Ultra 独占 CLI 独立额度 ({ultra_cnt} 个)",
        "notebook": f"Ultra×{ultra_cnt}(600源无水印) · Pro×{paid_pro_cnt}(300源) · Plus×{plus_cnt}(100源) · Free 50源",
        "genie": f"Ultra 独占入口（可用 {ultra_cnt} 个：demoultra@gmail.com）",
        "gcp-cloud": f"非试用订阅月赠金上限 ${cloud_monthly_non_trial}/月 + {healthy_non_restricted_count} 槽 Always Free e2-micro",
    }

    platforms_out = []
    for p in CREATIVE_PLATFORMS:
        pid = p["id"]
        bound_cfg = cfg_bindings.get(pid) if isinstance(cfg_bindings.get(pid), dict) else {}
        cur_email = str(bound_cfg.get("email") or saved_bindings.get(pid) or DEFAULT_PLATFORM_BINDINGS.get(pid) or "")
        # If kaggle binding points to a banned account while live non-banned Kaggle accounts exist, switch to the best live one
        if pid == "kaggle" and not bound_cfg.get("email") and live_kaggle_items:
            cur_slot_guess = str(gm_slot_by_email.get(pools._canonical_email(cur_email)[0], "") or cur_email.split("@", 1)[0])
            if bool((gms.get(cur_slot_guess) or {}).get("kaggle_banned")):
                pref_k = (gpu_kaggle_items[0] if gpu_kaggle_items else live_kaggle_items[0])
                if pref_k.get("owner_email"):
                    cur_email = str(pref_k["owner_email"])
        cur_canon, _ = pools._canonical_email(cur_email)
        cur_rec = rows_by_email.get(cur_email.lower()) or rows_by_email.get(cur_canon) or {}
        resolved_email = str(cur_rec.get("email") or cur_email)
        resolved_slot = str(bound_cfg.get("account") or cur_rec.get("pool_slot") or resolved_email.split("@", 1)[0])
        platforms_out.append({
            **p,
            "aggregated_capacity": agg_map.get(pid, ""),
            "active_pool_slot": resolved_slot,
            "active_account": {
                "email": resolved_email,
                "account": resolved_slot,
                "slug": str(cur_rec.get("slug") or resolved_email.split("@", 1)[0]),
                "tier": str(cur_rec.get("google_tier") or "-"),
                "colab_live": bool(cur_rec.get("colab_live")),
                "flow_live": bool(cur_rec.get("flow_live")),
                "gdp_live": bool(cur_rec.get("gdp_live")),
                "readiness": str(cur_rec.get("readiness") or "needs_relogin"),
                "kaggle_username": _clean_kaggle_username(cur_rec.get("kaggle_username") or (gms.get(resolved_slot) or {}).get("kaggle_username")),
            },
        })

    non_trial_free_servers = [
        {
            "id": "altare-permanent",
            "name": "Altare 永久免费 Cloud VPS (Ubuntu 24.04)",
            "kind": "永久免费 CPU 云主机 (免卡)",
            "unit_spec": "4GB RAM / 125% CPU / 15–40GB SSD（新加坡/美/欧）",
            "claimed": claim_counts["custom_active"],
            "available_slots": healthy_non_restricted_count,
            "capacity_summary": f"已建号 1 槽 (@demo_cloud_01 已过邮验 4GiB/15GiB，待 App 扫码) · 已建主机 {claim_counts['custom_active']} 台 · 其余 {healthy_non_restricted_count} 槽",
            "requirement": "Gmail 邮箱验证码直注可过注册；最终启动 /apps 容器需手机端 Altare App 扫码",
            "url": "https://console.altare.gg/verify-phone",
        },
        {
            "id": "kaggle-permanent",
            "name": "Kaggle Notebooks (Tesla T4 × 2 · 32GB)",
            "kind": "永久按周循环免费 GPU/TPU",
            "unit_spec": "2×T4 16GB + 31GB RAM + P100 / TPU v3-8 · 30h/周永久刷新",
            "claimed": claim_counts["kaggle_claimed"],
            "available_slots": healthy_non_restricted_count,
            "capacity_summary": f"已登录可用 {claim_counts['kaggle_claimed']} 槽 (API200 {claim_counts['kaggle_api_ok']}) · 潜在 {healthy_non_restricted_count*30:,}h/周",
            "requirement": "未封禁且完成 Google SSO 登录的 google-media 账号即可直接访问 Kaggle",
            "url": "https://www.kaggle.com/settings/account",
        },
        {
            "id": "colab-permanent",
            "name": "Google Colab Free (T4 15GB / v5e-1 TPU)",
            "kind": "永久免费按次调度 GPU/TPU",
            "unit_spec": "Free 动态 1×T4 / v5e-1 TPU + Paid 月包 (2,000 CU Ultra / 200 CU Pro)",
            "claimed": claim_counts["colab_live"],
            "available_slots": healthy_non_restricted_count,
            "capacity_summary": f"实测直通 {claim_counts['colab_live']} 个 ({' / '.join([str(r.get('pool_slot') or r.get('slug')) for r in rows if r.get('colab_live')])}) · 已备 SID {sum(1 for r in rows if (r.get('storage_signals') or {}).get('has_sid'))} 个 · 全库 {healthy_non_restricted_count} 槽",
            "requirement": "其余过期号恢复 Google SSO 即可扩增（非试用，永久可用）",
            "url": "https://colab.research.google.com/drive/EXAMPLE_COLAB_NOTEBOOK_ID",
        },
        {
            "id": "gcp-always-free",
            "name": "Google Cloud Always Free (`e2-micro` + 订阅月赠金)",
            "kind": "永久免费轻量 VPS + 非试用订阅月赠金",
            "unit_spec": "1× e2-micro 美区永久机/号；付费订阅附带 $10/月(Pro)×8 + $100/月(Ultra)×1",
            "claimed": 0,
            "available_slots": healthy_non_restricted_count,
            "capacity_summary": f"已加 GDP Premium {claim_counts['gdp_premium']} 号 (Skills已激活) · e2-micro 已开 0 台 · 月赠金潜力 ${cloud_monthly_non_trial}/月",
            "requirement": "需外币卡激活 GCP Billing（Always Free 90 天后永久免费）",
            "url": "https://me.developers.google.com/benefits?hl=en",
        },
        {
            "id": "route64-permanent",
            "name": "Route64 IPv6 WireGuard · Northwest .com",
            "kind": "永久免费网络与域名资源",
            "unit_spec": "200Mbps WireGuard IPv6（24 PoP + /56 路由子网） + $0 免费托管 .com 域名",
            "claimed": claim_counts["route64_active"],
            "available_slots": healthy_non_restricted_count,
            "capacity_summary": f"Route64 已领激活 {claim_counts['route64_active']} 条 (Tunnel #10001 东京 198.51.100.10:24929) · Northwest 待卡 0",
            "requirement": "Route64 已免卡领通；Northwest .com 需外币卡 $0 结账",
            "url": "https://manager.route64.org/tunnels/",
        },
    ]

    bases_out = []
    for b in HARDWARE_BASES:
        cached_node = saved_nodes.get(b["id"]) or _NODE_PROBE_CACHE.get("nodes", {}).get(b["id"]) or {}
        bases_out.append({**b, "probe": cached_node})

    summary = {
        "hardware_bases_total": len(bases_out),
        "accounts_total": len(rows),
        "google_media_pool_count": len(gmc.get("accounts") or []),
        "tier_counts": tier_counts,
        "colab_live_count": claim_counts["colab_live"],
        "flow_live_count": sum(1 for r in rows if r["flow_live"]),
        "kaggle_claimed_count": claim_counts["kaggle_claimed"],
        "route64_active_count": claim_counts["route64_active"],
        "gdp_premium_claimed_count": claim_counts["gdp_premium"],
        "claimed_free_instances_active": claim_counts["route64_active"] + claim_counts["colab_live"] + claim_counts["custom_active"],
        "storage_sid_count": sum(1 for r in rows if (r.get("storage_signals") or {}).get("has_sid")),
        "existing_online_servers": 5,
        "non_trial_cloud_slots": healthy_non_restricted_count,
        "monthly_gcp_credit_non_trial_usd": cloud_monthly_non_trial,
        "monthly_flow_credit_non_trial": flow_monthly_non_trial,
        "monthly_music_credit_non_trial": music_monthly_non_trial,
        "kaggle_weekly_gpu_hours_potential": healthy_non_restricted_count * 30,
    }

    return {
        "ok": True,
        "generated_at": int(time.time()),
        "summary": summary,
        "hardware_bases": bases_out,
        "platforms": platforms_out,
        "switch_options": switch_candidates,
        "existing_servers": EXISTING_SERVERS_STATIC,
        "non_trial_free_servers": non_trial_free_servers,
        "claimed_free_instances": claimed_instances,
        "excluded_trials": EXCLUDED_TRIAL_ITEMS,
        "x_free_resources": X_FREE_RESOURCES,
    }


def _run_account_probe_sync(root: Path, slugs: list[str]) -> dict[str, Any]:
    import google_sso_vault as gsv
    from playwright.sync_api import sync_playwright

    results: dict[str, Any] = {}
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            headless=True,
            executable_path="/opt/google/chrome/chrome",
            args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-blink-features=AutomationControlled"],
        )
        for slug in slugs:
            ss = root / "state/email_web_profiles/gmail" / slug / "storage_state.json"
            if not ss.is_file():
                results[slug] = {"error": "missing storage_state.json"}
                continue
            email_addr = "demoedu01@edu.example.com" if slug == "demo_edu01" else (f"{slug}@gmail.com" if "@" not in slug else slug)
            pinned = gsv.resolve_pinned_proxy(root, email_addr, auto_assign=False)
            port = int((pinned or {}).get("proxy_port") or 7890)
            ctx = browser.new_context(
                storage_state=str(ss),
                proxy={"server": f"http://127.0.0.1:{port}", "bypass": "127.0.0.1,localhost"},
                viewport={"width": 1440, "height": 900},
                locale="en-US",
            )
            page = ctx.new_page()
            page.set_default_timeout(16000)
            info: dict[str, Any] = {"checked_at": int(time.time()), "proxy_port": port}
            try:
                page.goto("https://accounts.google.com/ServiceLogin?continue=https://colab.research.google.com/?hl%3Den&passive=true", wait_until="domcontentloaded")
                page.wait_for_timeout(4500)
                u_colab = page.url or ""
                info["colab_url"] = u_colab[:120]
                info["colab_logged_in"] = ("colab.research.google.com" in u_colab) and ("accounts.google.com" not in u_colab)
            except Exception as exc:
                info["colab_err"] = str(exc)[:80]
            try:
                page.goto("https://flow.google.com/", wait_until="domcontentloaded")
                page.wait_for_timeout(3500)
                u_flow = page.url or ""
                txt_flow = (page.inner_text("body") or "")[:400]
                info["flow_url"] = u_flow[:120]
                info["flow_logged_in"] = ("flow.google.com" in u_flow) and ("/about" not in u_flow) and any(k in txt_flow for k in ("Nano Banana", "Projects", "Projekte", "Create", "erstellen"))
            except Exception as exc:
                info["flow_err"] = str(exc)[:80]
            try:
                page.goto("https://me.developers.google.com/benefits", wait_until="domcontentloaded")
                page.wait_for_timeout(3000)
                txt_gdp = (page.inner_text("body") or "")[:600]
                info["gdp_logged_in"] = ("Sign in" not in txt_gdp) and ("Anmelden" not in txt_gdp)
            except Exception as exc:
                info["gdp_err"] = str(exc)[:80]
            ctx.close()
            results[slug] = info
        browser.close()

    with _STATE_LOCK:
        st = _load_state(root)
        accts = st.setdefault("accounts", {})
        for slug, info in results.items():
            em = "demoedu01@edu.example.com" if slug == "demo_edu01" else f"{slug}@gmail.com"
            cur = dict(accts.get(em) or {})
            cur["live_probe"] = info
            if info.get("colab_logged_in"):
                cur.setdefault("colab_status", "verified_live_sso")
            accts[em] = cur
        _save_state(root, st)
    return {"ok": True, "probed": results, "checked_at": int(time.time())}


def start_account_probe_job(root: Path, slugs: list[str] | None = None) -> dict[str, Any]:
    target_slugs = list(dict.fromkeys([str(s).strip() for s in (slugs or []) if str(s).strip()]))
    if not target_slugs:
        target_slugs = ["demo_pro01", "demo_ultra", "demo_pro02", "demo_pro03", "demo_pro04", "demo_pro05", "demo_trial01", "demo_trial02", "demo_trial03", "demoplus01", "demofree02"]
    jid = f"vbprobe_{int(time.time())}"
    job = {"job_id": jid, "status": "running", "slugs": target_slugs, "started_at": int(time.time()), "result": None, "error": ""}
    _ACCOUNT_PROBE_JOBS[jid] = job

    def _worker() -> None:
        try:
            job["result"] = _run_account_probe_sync(root, target_slugs)
            job["status"] = "done"
        except Exception as exc:
            job["error"] = str(exc)
            job["status"] = "error"

    threading.Thread(target=_worker, daemon=True).start()
    return {"ok": True, "job_id": jid, "status": "running", "slugs": target_slugs}


def get_account_probe_job(jid: str) -> dict[str, Any]:
    job = _ACCOUNT_PROBE_JOBS.get(jid)
    return dict(job) if job else {"ok": False, "error": "job not found"}
def _load_kaggle_tokens_index(root: Path) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Load saved Kaggle token metadata from state/kaggle_tokens/*.json indexed by canonical email & slot."""
    by_email: dict[str, dict[str, Any]] = {}
    by_slot: dict[str, dict[str, Any]] = {}
    tok_dir = root / "state/kaggle_tokens"
    if not tok_dir.is_dir():
        return by_email, by_slot
    for kf in sorted(tok_dir.glob("*.json")):
        try:
            kd = json.loads(kf.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(kd, dict):
            continue
        slot = str(kd.get("slot") or kf.stem).strip()
        email = str(kd.get("email") or "").strip()
        canon, _ = pools._canonical_email(email) if "@" in email else ("", "")
        api_st = int(kd.get("api_http_status") or 0)
        is_banned = bool(kd.get("banned"))
        is_token_alive = bool((kd.get("has_token") or kd.get("token") or kd.get("key")) and not is_banned and api_st != 401)
        rec = {
            "slot": slot,
            "email": canon or email,
            "username": _clean_kaggle_username(kd.get("username")),
            "has_token": is_token_alive,
            "token_expired_401": bool(api_st == 401 and not is_banned),
            "phone_verified": bool(kd.get("phone_verified") and not is_banned),
            "banned": is_banned,
            "api_http_status": api_st,
        }
        if canon:
            by_email[canon] = rec
        if slot:
            by_slot[slot] = rec
    return by_email, by_slot


def build_media_account_profile(
    root: Path,
    *,
    email: str,
    slot: str,
    st_rec: dict[str, Any] | None = None,
    ag_quota_avail: int = 0,
    gmail_note: str = "",
    extra_meta: dict[str, Any] | None = None,
    kaggle_tokens_idx: tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]] | None = None,
    manual_acct: dict[str, Any] | None = None,
    has_google_sid: bool = False,
    has_kaggle_cookie: bool = False,
) -> dict[str, Any]:
    """Build rich google-media entitlement & domain-lock profile used by pools_helper and UI."""
    em = str(email or "").strip()
    canon, _ = pools._canonical_email(em) if "@" in em else ("", "")
    st = st_rec if isinstance(st_rec, dict) else {}
    manual = manual_acct if isinstance(manual_acct, dict) else {}
    extra = extra_meta if isinstance(extra_meta, dict) else {}
    known = KNOWN_ACCOUNT_TIERS.get(canon) or {}

    tier = str(
        manual.get("google_tier")
        or known.get("google_tier")
        or _infer_tier(
            canon,
            {"note": gmail_note, "extra_meta": extra},
            {canon: {"quota": {"available_models": int(ag_quota_avail or 0)}}} if canon else {},
        )
    )
    restricted = tier == "Restricted"
    tmpl = TIER_ENTITLEMENT_TEMPLATES.get(tier) or TIER_ENTITLEMENT_TEMPLATES["Free"]
    storage = str(known.get("storage") or ("15 GB" if tier == "Free" else "-"))

    by_email, by_slot = kaggle_tokens_idx if (isinstance(kaggle_tokens_idx, tuple) and len(kaggle_tokens_idx) == 2) else ({}, {})
    ktok = by_email.get(canon) or by_slot.get(str(slot or "").strip()) or {}
    kaggle_username = (
        _clean_kaggle_username(st.get("kaggle_username"))
        or _clean_kaggle_username(ktok.get("username"))
        or _clean_kaggle_username(manual.get("kaggle_username"))
        or _clean_kaggle_username(known.get("kaggle_username"))
    )
    st_verified_live = bool(st.get("kaggle_banned") is False and (st.get("kaggle_ok") or st.get("kaggle_phone_verified")))
    if "kaggle_banned" in st:
        kaggle_banned = bool(st.get("kaggle_banned")) or (bool(ktok.get("banned") or manual.get("kaggle_banned")) and not st_verified_live)
    else:
        kaggle_banned = bool(ktok.get("banned") or manual.get("kaggle_banned"))
    kaggle_api_token = bool(ktok.get("has_token") and not kaggle_banned)
    kaggle_phone_verified = bool(
        not kaggle_banned
        and (
            ktok.get("phone_verified")
            or st.get("kaggle_phone_verified")
            or manual.get("kaggle_phone_verified")
        )
    )
    kaggle_locked = bool(
        not kaggle_banned
        and (kaggle_api_token or has_kaggle_cookie or st.get("kaggle_ok") or kaggle_phone_verified or manual.get("kaggle_ok"))
    )

    live_probe = manual.get("live_probe") if isinstance(manual.get("live_probe"), dict) else {}
    colab_verified = bool(
        not restricted
        and (
            st.get("colab_ok") is True
            or live_probe.get("colab_logged_in") is True
            or (st.get("colab_ok") is None and bool(known.get("colab_verified")))
        )
    )
    colab_locked = colab_verified
    flow_locked = bool(
        not restricted
        and (live_probe.get("flow_logged_in") or st.get("flow_ok") or canon in ("demopro01@gmail.com", "demoultra@gmail.com") or has_google_sid)
    )
    gdp_locked = bool(
        not restricted
        and (known.get("gdp_claimed") or live_probe.get("gdp_logged_in") or st.get("gdp_ok"))
    )

    video_models = ["Veo 3.1", "Gemini Omni 1.2"]
    image_models = ["Nano Banana 3", "Flow Canvas"]
    music_models = ["Lyria 4", "Lyria 3.5"] if tier == "Ultra 20x" else (["Lyria 3.5"] if tier in ("Pro", "Pro (18m Pending)", "Plus") else ["Flow Music Free"])
    colab_models = ["Colab L4/A100/H100", "T4/TPU"] if tier in ("Ultra 20x", "Pro", "Pro (18m Pending)") else ["T4 15GB", "v5e-1 TPU"]
    kaggle_models = ["Kaggle (已封禁)"] if kaggle_banned else ["Kaggle T4x2"]
    gdp_models = ["GDP Premium", "AI Studio"] if gdp_locked else ["AI Studio", "Notebook"]

    def _dom_status(is_locked: bool, partial: bool = False) -> str:
        if restricted:
            return "disabled"
        if is_locked:
            return "locked"
        if partial:
            return "partial"
        return "available"

    domains = [
        {
            "key": "flow-video",
            "label": "视频 Flow",
            "product": "Google Flow",
            "quota": tmpl["flow_quota"],
            "models": [] if restricted else video_models,
            "locked": flow_locked,
            "status": _dom_status(flow_locked),
        },
        {
            "key": "flow-image",
            "label": "图像 Nano",
            "product": "Nano Banana 3",
            "quota": tmpl["flow_quota"],
            "models": [] if restricted else image_models,
            "locked": flow_locked,
            "status": _dom_status(flow_locked),
        },
        {
            "key": "flow-music",
            "label": "音乐 Lyria",
            "product": "Flow Music",
            "quota": tmpl["music_quota"],
            "models": [] if restricted else music_models,
            "locked": flow_locked and tier in ("Ultra 20x", "Pro", "Pro (18m Pending)", "Plus"),
            "status": _dom_status(flow_locked and tier in ("Ultra 20x", "Pro", "Pro (18m Pending)", "Plus"), partial=flow_locked),
        },
        {
            "key": "colab",
            "label": "Colab GPU",
            "product": "Google Colab",
            "quota": tmpl["colab_quota"],
            "models": [] if restricted else colab_models,
            "locked": colab_locked,
            "status": _dom_status(colab_locked, partial=bool(has_google_sid)),
        },
        {
            "key": "kaggle",
            "label": "Kaggle 2×T4",
            "product": "Kaggle Notebooks",
            "quota": tmpl["kaggle_quota"],
            "models": [] if restricted else kaggle_models,
            "locked": bool(kaggle_locked or kaggle_phone_verified),
            "status": _dom_status(bool(kaggle_locked or kaggle_phone_verified)),
        },
        {
            "key": "gdp",
            "label": "GDP / AIStudio",
            "product": "Developer Program",
            "quota": tmpl["gcp_credits"],
            "models": [] if restricted else gdp_models,
            "locked": gdp_locked,
            "status": _dom_status(gdp_locked, partial=has_google_sid),
        },
    ]

    summary_models = [] if restricted else (video_models[:1] + image_models[:1] + colab_models[:1] + kaggle_models[:1])
    return {
        "email": canon or em,
        "slot": str(slot or ""),
        "google_tier": tier,
        "storage": storage,
        "restricted": restricted,
        "summary_models": summary_models,
        "locks": {
            "gmail_sid": bool(has_google_sid),
            "flow_locked": flow_locked,
            "audio_locked": bool(flow_locked and tier in ("Ultra 20x", "Pro", "Pro (18m Pending)", "Plus")),
            "colab_locked": colab_locked,
            "colab_verified": colab_verified,
            "colab_status": ("disabled" if restricted else ("ok" if colab_verified else ("sso_ready" if has_google_sid else "needs_login"))),
            "kaggle_locked": kaggle_locked,
            "kaggle_api_token": kaggle_api_token,
            "kaggle_username": kaggle_username,
            "kaggle_phone_verified": kaggle_phone_verified,
            "kaggle_banned": kaggle_banned,
            "kaggle_status": ("banned" if kaggle_banned else ("ok" if (kaggle_locked or kaggle_phone_verified) else "needs_login")),
            "gdp_locked": gdp_locked,
        },
        "domains": domains,
    }
