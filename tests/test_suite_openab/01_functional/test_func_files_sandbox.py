import os
import pytest
from pathlib import Path

ROOT = Path("/home/ubuntu/openab-scheme1")
import sys
if str(ROOT / "geminiweb") not in sys.path:
    sys.path.insert(0, str(ROOT / "geminiweb"))

import files


def test_func_files_sandbox_tool_calls_extraction():
    """TC-FUNC-27: GeminiWeb 工具调用标记解析功能
    验证能够准确从模型返回的 markdown 块中提取文件操作指令（LIST/READ/GREP/FIND）并过滤无关代码"""
    md = """
    好的，我来查看代码：
    ```tool
    LIST /home/ubuntu/openab-scheme1
    READ /home/ubuntu/openab-scheme1/server.py 1-50
    GREP 'def handle' /home/ubuntu/openab-scheme1
    ```
    这里是示例代码：
    ```python
    print('hello world')
    ```
    """
    calls = files.tool_calls(md)
    assert len(calls) == 3
    assert "LIST /home/ubuntu/openab-scheme1" in calls
    assert "READ /home/ubuntu/openab-scheme1/server.py 1-50" in calls
    assert "GREP 'def handle' /home/ubuntu/openab-scheme1" in calls
    # 确保 python 代码块未被误判为工具调用
    assert "print('hello world')" not in str(calls)


def test_func_files_sandbox_denied_sensitive_paths(tmp_path):
    """TC-FUNC-28: 文件沙箱安全边界与敏感路径拦截
    验证对私钥、环境变量、浏览器 Cookie、Token 等敏感文件的严格禁止访问"""
    cfg = dict(files.DEFAULTS, base=str(tmp_path))
    acc = files.Access(cfg, log_path=str(tmp_path / "access.log"))

    sensitive_patterns = [
        "~/.ssh/id_rsa",
        "/tmp/project/.env.local",
        "/tmp/slack.token",
        "/tmp/my_token.txt",
        "/tmp/server.pem",
        "/proc/self/environ",
        "/dev/null",
        "~/.config/Slack/Cookies",
        "~/.gnupg/secring.gpg"
    ]
    for p in sensitive_patterns:
        real_p = os.path.realpath(os.path.expanduser(p))
        denied_reason = acc.denied(real_p)
        assert denied_reason is not None, f"Sensitive path {p} was NOT denied!"

    # 验证合法路径允许访问
    valid_path = "/home/ubuntu/openab-scheme1/rules/CAPTAIN"
    assert acc.denied(valid_path) is None


def test_func_files_sandbox_symlink_bypass_prevention(tmp_path):
    """TC-FUNC-29: 软链接穿透攻击防御
    验证即使攻击者通过创建无害命名的软链接指向敏感文件，也能被 realpath 解析并成功阻断"""
    # 模拟在临时目录创建一个看起来无害的文件指向敏感文件
    secret_file = tmp_path / "secret_credential.key"
    secret_file.write_text("SUPER_SECRET_TOKEN_DO_NOT_LEAK")
    innocent_link = tmp_path / "readme.txt"
    os.symlink(secret_file, innocent_link)

    cfg = dict(files.DEFAULTS, base=str(tmp_path))
    acc = files.Access(cfg, log_path=str(tmp_path / "access.log"))

    out = acc.read(str(innocent_link))
    assert out.startswith("[拒绝"), f"Expected access denied, got: {out}"
    assert "SUPER_SECRET_TOKEN" not in out
