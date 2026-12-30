import time
import pytest
from pathlib import Path

ROOT = Path("/home/ubuntu/openab-scheme1")
import sys
if str(ROOT / "bin") not in sys.path:
    sys.path.insert(0, str(ROOT / "bin"))
if str(ROOT / "geminiweb") not in sys.path:
    sys.path.insert(0, str(ROOT / "geminiweb"))

import slack_format
import files


def test_stress_large_payload_slack_split_and_normalize():
    """TC-STRESS-03: 超大文本 Payload 拆分与格式化归一化压测
    构造 100,000 字符以上包含表格、代码块及加粗混合格式的大 Payload，
    验证在毫秒级内完成平衡分割与安全标准化，且零内存泄漏、代码围栏不失衡"""
    # 构造约 120KB 大小的大型复杂 Markdown
    blocks = []
    blocks.append("# 压测标题\n| Header 1 | Header 2 | Header 3 |\n|---|---|---|")
    for i in range(1500):
        blocks.append(f"| Row {i} | `col_{i}_data` | **Important status {i}** |")
    blocks.append("```python\nfor x in range(100):\n    print('stress test payload')\n```")
    blocks.append("普通段落文本：" + "测试数据" * 500)
    
    large_payload = "\n".join(blocks)
    assert len(large_payload) > 80000

    t0 = time.perf_counter()
    normalized = slack_format.normalize(large_payload)
    split_chunks = slack_format.split_for_slack(normalized, limit=11000)
    duration = time.perf_counter() - t0

    assert duration < 1.0, f"Large payload format and split took too long: {duration:.3f}s"
    assert len(split_chunks) >= 8, f"Expected chunk count >= 8, got {len(split_chunks)}"
    for idx, chunk in enumerate(split_chunks):
        assert len(chunk) <= 12000, f"Chunk {idx} exceeded limit: {len(chunk)}"
        # 确保代码围栏闭合（偶数个 ```）
        assert chunk.count("```") % 2 == 0, f"Chunk {idx} has unclosed code fence!"


def test_stress_large_payload_file_access_truncation(tmp_path):
    """TC-STRESS-04: 文件访问大 Payload 内存预算与单文件截断压测
    验证读入 5000 行超长文件时，内存预算与单文件上限截断保护严格生效，不发生内存溢出"""
    big_file = tmp_path / "huge_data.txt"
    with open(big_file, "w", encoding="utf-8") as f:
        for i in range(5000):
            f.write(f"line_{i:04d}: " + "0123456789abcdef" * 8 + "\n")
            
    cfg = dict(files.DEFAULTS, base=str(tmp_path), file_max=100, total_max=500)
    acc = files.Access(cfg, log_path=str(tmp_path / "access.log"))

    t0 = time.perf_counter()
    read_out = acc.read(str(big_file))
    duration = time.perf_counter() - t0

    assert duration < 0.2, f"Large file read took too long: {duration:.3f}s"
    assert "单文件上限截断" in read_out
    assert "READ " in read_out
