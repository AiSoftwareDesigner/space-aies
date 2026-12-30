import pytest
from pathlib import Path

ROOT = Path("/home/ubuntu/openab-scheme1")
import sys
if str(ROOT / "geminiweb") not in sys.path:
    sys.path.insert(0, str(ROOT / "geminiweb"))

import models as M
import memory

REAL_OPTS = ["3.5 Flash-Lite", "3.8 Flash", "3.1 Pro", "4 Argon"]


def test_func_model_matching_and_command_parsing():
    """TC-FUNC-25: GeminiWeb 模型匹配与指令解析功能
    验证用户在 Slack 输入不同语言和缩写的模型名称与思考强度时能够被准确规整"""
    # 模型简写映射
    assert M.match_model("Gemini 4", REAL_OPTS) == "4 Argon"
    assert M.match_model("pro", REAL_OPTS) == "3.1 Pro"
    assert M.match_model("flash", REAL_OPTS) == "3.8 Flash"
    assert M.match_model("flash-lite", REAL_OPTS) == "3.5 Flash-Lite"
    assert M.match_model("unknown_model", REAL_OPTS) is None

    # 思考强度多语言归一化 (中/英/越)
    assert M.norm_level("低") == "low"
    assert M.norm_level("中") == "medium"
    assert M.norm_level("高") == "high"
    assert M.norm_level("High") == "high"
    assert M.norm_level("Thấp") == "low"
    assert M.norm_level("Trung bình") == "medium"
    assert M.norm_level("Cao") == "high"

    # 指令解析与正文剥离
    cmd = M.parse_commands("<@U123> 模型：Gemini 4\n强度：高\n分析当前代码性能")
    assert cmd["model"] == "Gemini 4"
    assert cmd["level"] == "high"
    assert cmd["rest"] == "分析当前代码性能"


def test_func_thread_memory_isolation_and_seeding(tmp_path):
    """TC-FUNC-26: 线程独立记忆存储与前导注入隔离
    验证不同 thread_ts 的对话记录互不干扰，新会话启动时正确生成本地记忆种子"""
    mem_dir = tmp_path / "memory"
    mem_dir.mkdir()

    # 模拟线程 1 对话
    p1 = memory.path("geminiweb", "C01", "1792100001.0001", base=str(mem_dir))
    memory.add(p1, "user", "请问系统的队长是谁？")
    memory.add(p1, "gemini", "当前队长由 rules/CAPTAIN 设定。")

    # 模拟线程 2 对话
    p2 = memory.path("geminiweb", "C01", "1792100002.0002", base=str(mem_dir))
    memory.add(p2, "user", "请运行稳定性压测。")
    memory.add(p2, "gemini", "稳定性测试已全部通过。")

    # 验证文件独立性
    assert p1 != p2
    recs1 = memory.load(p1)
    recs2 = memory.load(p2)
    assert len(recs1) == 2
    assert len(recs2) == 2
    assert recs1[0]["text"] == "请问系统的队长是谁？"
    assert recs2[0]["text"] == "请运行稳定性压测。"

    # 验证新会话 memory.seed() 生成的前导提示词
    seed1 = memory.seed(p1)
    assert "[本地记忆]" in seed1
    assert "请问系统的队长是谁？" in seed1
    assert "请运行稳定性压测。" not in seed1  # 严格隔离
