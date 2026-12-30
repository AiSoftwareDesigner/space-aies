import os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import files


def test_file_access_permissions():
    acc = files.Access()

    # 1. Host files under /home/ubuntu and /etc must be allowed
    real1, why1 = acc.check("READ", "/home/ubuntu/ai-group-chat/deepseekweb/config.json")
    assert why1 is None
    real2, why2 = acc.check("READ", "/etc/hosts")
    assert why2 is None
    real3, why3 = acc.check("WRITE", "/tmp/deepseek_test_file.txt")
    assert why3 is None

    # 2. Bottom-line keys and secrets must be denied
    assert acc.denied("/home/ubuntu/.ssh/id_rsa") is not None
    assert acc.denied("/home/ubuntu/secret.pem") is not None
    assert acc.denied("/proc/cpuinfo") is not None
    assert acc.denied("/sys/class/net") is not None


def test_run_command_boundaries():
    acc = files.Access()

    # Normal commands must be permitted
    out1 = acc.shell("echo 'hello host'")
    assert "hello host" in out1

    # Sensitive key access via bash must be blocked
    out2 = acc.shell("cat ~/.ssh/id_rsa")
    assert "拒绝 RUN" in out2 or "敏感" in out2

    out3 = acc.shell("cat test.pem")
    assert "拒绝 RUN" in out3 or "敏感" in out3

    # Dangerously destructive commands must be blocked
    out4 = acc.shell("rm -rf /")
    assert "拒绝 RUN" in out4 or "危险命令" in out4

    out5 = acc.shell("shutdown -h now")
    assert "拒绝 RUN" in out5 or "危险命令" in out5


def test_openab_natural_language_alias_and_tool_rules(tmp_path):
    a = files.Access()
    a.cfg["base"] = str(tmp_path)
    ctx, paths = files.context("帮我阅读一下本地的openab的代码", a)
    assert paths == [str(tmp_path)]
    assert str(tmp_path) in ctx
    import web
    assert "严禁推诿" in web.RULES
    assert "```tool" in web.RULES
