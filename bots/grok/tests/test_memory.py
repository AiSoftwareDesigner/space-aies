import os, sys, importlib
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def test_memory_roundtrip(tmp_path):
    import memory
    memory.ROOT = str(tmp_path)
    assert memory.append("pro1", "1.0", "human", "你好", "1.0", "U1")
    assert not memory.append("pro1", "1.0", "human", "dup", "1.0", "U1")
    for i in range(30):
        memory.append("pro1", "1.0", "bot" if i % 2 else "human", "x" * 900 + str(i), f"{2+i}.0")
    p = memory.path("pro1", "1.0")
    assert p.startswith(str(tmp_path)) and p.endswith("pro1/1.0.jsonl")
    c = memory.compact(memory.load("pro1", "1.0"))
    assert len(c) <= memory.CAP and "## recent" in c and "x" * 900 + "29" in c and "## earlier" in c
