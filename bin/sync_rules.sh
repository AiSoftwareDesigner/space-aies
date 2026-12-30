#!/bin/bash
# Dedicated rules-only synchronization script with automatic backup, one-click rollback and verification
# Usage: ./sync_rules.sh [--test] [--rollback [BACKUP_DIR]] [TARGET_DIR]
set -euo pipefail

MODE="sync"
TARGET_DIR=""
ROLLBACK_DIR=""

while [ $# -gt 0 ]; do
    case "$1" in
        --test)
            MODE="test"
            shift
            ;;
        --rollback)
            MODE="rollback"
            shift
            if [ $# -gt 0 ] && [[ "$1" != --* ]]; then
                ROLLBACK_DIR="$1"
                shift
            fi
            ;;
        -h|--help)
            echo "Usage: $0 [--test] [--rollback [BACKUP_DIR]] [TARGET_DIR]"
            echo "  --test      Run isolated sandbox test (sync + verify + rollback)"
            echo "  --rollback  Roll back target directory using latest or specified backup"
            echo "  TARGET_DIR  Target OpenAB root (default: /data/home/ubuntu/openab-bots)"
            exit 0
            ;;
        *)
            if [ -z "$TARGET_DIR" ]; then
                TARGET_DIR="$1"
            fi
            shift
            ;;
    esac
done

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SKILLS_DIR=""
SHARED_DIR=""
CUR="$SCRIPT_DIR"
for i in 1 2 3 4 5; do
    if [ -d "$CUR/slack-bot/templates/scheme1/shared" ]; then
        SKILLS_DIR="$CUR"
        SHARED_DIR="$CUR/slack-bot/templates/scheme1/shared"
        break
    elif [ -d "$CUR/templates/scheme1/shared" ]; then
        SHARED_DIR="$CUR/templates/scheme1/shared"
        SKILLS_DIR="$(cd "$CUR/.." && pwd)"
        break
    fi
    CUR="$(dirname "$CUR")"
done
if [ -z "$SHARED_DIR" ]; then
    for cand in /data/antigravity-skills /home/ubuntu/softwares/antigravity-skills /home/ubuntu/software/antigravity-skills; do
        if [ -d "$cand/slack-bot/templates/scheme1/shared" ]; then
            SKILLS_DIR="$cand"
            SHARED_DIR="$cand/slack-bot/templates/scheme1/shared"
            break
        fi
    done
fi

# ----------------- Self-Contained Sandbox Test Mode -----------------
if [ "$MODE" = "test" ]; then
    echo "================================================="
    echo " 运行 OpenAB 纯净规则同步与自动回滚沙箱自检测试"
    echo "================================================="
    TMP_DIR=$(mktemp -d /tmp/openab_rules_sync_test_XXXXXX)
    trap 'rm -rf "$TMP_DIR"' EXIT

    echo "[TEST 1/5] 构造模拟雷神机环境..."
    mkdir -p "$TMP_DIR/rules" "$TMP_DIR/workspace" "$TMP_DIR/bin" "$TMP_DIR/state"
    echo '{"CAPTAIN": "cursor-leishen"}' > "$TMP_DIR/machine.json"
    echo "cursor-leishen" > "$TMP_DIR/rules/CAPTAIN"
    echo "original team rules v1" > "$TMP_DIR/rules/TEAM_RULES.md"
    echo "dummy-token-secret" > "$TMP_DIR/cursor-leishen-bot.token"
    echo "running-state" > "$TMP_DIR/state/watchdog.json"
    chmod 600 "$TMP_DIR/cursor-leishen-bot.token"

    ORIG_TOKEN_HASH=$(sha256sum "$TMP_DIR/cursor-leishen-bot.token" | awk '{print $1}')
    ORIG_STATE_HASH=$(sha256sum "$TMP_DIR/state/watchdog.json" | awk '{print $1}')
    ORIG_MACHINE_HASH=$(sha256sum "$TMP_DIR/machine.json" | awk '{print $1}')

    echo "[TEST 2/5] 执行纯净同步（附带自动备份）..."
    "$0" "$TMP_DIR"

    echo "[TEST 3/5] 验证同步产物与隔离完整性..."
    test -f "$TMP_DIR/rules/TEAM_RULES.md"
    # 确保宏已动态替换
    if grep -q "@@OPENAB_HOME@@" "$TMP_DIR/rules/TEAM_RULES.md"; then
        echo "TEST FAILED: @@OPENAB_HOME@@ not replaced in rules!" >&2
        exit 1
    fi
    # 确保 CAPTAIN 保持为雷神机原有 cursor-leishen
    CUR_CAPTAIN=$(cat "$TMP_DIR/rules/CAPTAIN" | tr -d '\n')
    if [ "$CUR_CAPTAIN" != "cursor-leishen" ]; then
        echo "TEST FAILED: rules/CAPTAIN was overwritten to $CUR_CAPTAIN (expected cursor-leishen)!" >&2
        exit 1
    fi
    # 确保软链接有效
    test -L "$TMP_DIR/workspace/CLAUDE.md"
    test -L "$TMP_DIR/workspace/GEMINI.md"
    test -e "$TMP_DIR/workspace/CLAUDE.md"
    test -e "$TMP_DIR/workspace/GEMINI.md"
    # 确保备份文件与 rollback 脚本已生成
    test -d "$TMP_DIR/backups/LATEST_RULES_BACKUP"
    test -x "$TMP_DIR/bin/rollback_rules.sh"

    # 验证隔离哈希零变动
    NEW_TOKEN_HASH=$(sha256sum "$TMP_DIR/cursor-leishen-bot.token" | awk '{print $1}')
    NEW_STATE_HASH=$(sha256sum "$TMP_DIR/state/watchdog.json" | awk '{print $1}')
    NEW_MACHINE_HASH=$(sha256sum "$TMP_DIR/machine.json" | awk '{print $1}')
    if [ "$ORIG_TOKEN_HASH" != "$NEW_TOKEN_HASH" ] || [ "$ORIG_STATE_HASH" != "$NEW_STATE_HASH" ] || [ "$ORIG_MACHINE_HASH" != "$NEW_MACHINE_HASH" ]; then
        echo "TEST FAILED: Isolation breached, token/state/machine modified!" >&2
        exit 1
    fi
    echo "  -> 隔离哈希校验通过（Token/State/Machine 100% 零触碰）"

    echo "[TEST 4/5] 执行一键回滚..."
    "$TMP_DIR/bin/rollback_rules.sh"

    echo "[TEST 5/5] 校验回滚后状态..."
    RESTORED_RULES=$(cat "$TMP_DIR/rules/TEAM_RULES.md" | tr -d '\n')
    if [ "$RESTORED_RULES" != "original team rules v1" ]; then
        echo "TEST FAILED: Rollback did not restore original TEAM_RULES.md!" >&2
        exit 1
    fi
    echo "================================================="
    echo " 🎉 全套自检测试 100% 通过（同步、隔离、备份、回滚全链路闭环）！"
    echo "================================================="
    exit 0
fi

# ----------------- Target Directory Detection -----------------
if [ -z "$TARGET_DIR" ]; then
    if [ -n "${OPENAB_HOME:-}" ] && [ -d "$OPENAB_HOME" ]; then
        TARGET_DIR="$OPENAB_HOME"
    elif [ -d "/data/home/ubuntu/openab-bots" ]; then
        TARGET_DIR="/data/home/ubuntu/openab-bots"
    elif [ -d "/home/ubuntu/openab-bots" ]; then
        TARGET_DIR="/home/ubuntu/openab-bots"
    elif [ -d "/home/ubuntu/ai-group-chat" ]; then
        TARGET_DIR="/home/ubuntu/ai-group-chat"
    else
        TARGET_DIR="${OPENAB_HOME:-/data/home/ubuntu/openab-bots}"
    fi
fi

if [ ! -d "$TARGET_DIR" ]; then
    echo "ERROR: Target directory $TARGET_DIR does not exist!" >&2
    exit 1
fi

# ----------------- Rollback Execution Mode -----------------
if [ "$MODE" = "rollback" ]; then
    if [ -z "$ROLLBACK_DIR" ]; then
        if [ -L "$TARGET_DIR/backups/LATEST_RULES_BACKUP" ] || [ -d "$TARGET_DIR/backups/LATEST_RULES_BACKUP" ]; then
            ROLLBACK_DIR=$(readlink -f "$TARGET_DIR/backups/LATEST_RULES_BACKUP" || true)
        fi
    fi
    if [ -z "$ROLLBACK_DIR" ] || [ ! -d "$ROLLBACK_DIR" ]; then
        echo "ERROR: Rollback backup directory not found!" >&2
        exit 1
    fi
    echo "================================================="
    echo " 正在执行规则一键回滚还原"
    echo " 目标目录: $TARGET_DIR"
    echo " 还原来源: $ROLLBACK_DIR"
    echo "================================================="
    if [ -f "$ROLLBACK_DIR/rollback.sh" ]; then
        bash "$ROLLBACK_DIR/rollback.sh"
    else
        cp -a "$ROLLBACK_DIR/rules" "$TARGET_DIR/"
        if [ -d "$ROLLBACK_DIR/bin" ]; then
            cp -a "$ROLLBACK_DIR/bin/"* "$TARGET_DIR/bin/"
        fi
        echo "已从备份目录恢复文件。"
    fi
    echo "✅ 回滚还原成功完成！"
    exit 0
fi

# ----------------- Normal Sync Execution Mode -----------------
echo "================================================="
echo " OpenAB 纯净规则同步 (带先验备份与一键回滚保障)"
echo " 目标目录: $TARGET_DIR"
echo " 模板目录: $SHARED_DIR"
echo "================================================="

TIMESTAMP=$(date +%Y%m%d_%H%M%S)
BACKUP_DIR="$TARGET_DIR/backups/rules_sync_$TIMESTAMP"
mkdir -p "$BACKUP_DIR" "$TARGET_DIR/bin" "$TARGET_DIR/rules" "$TARGET_DIR/workspace"

echo "[1/5] 执行先验安全快照备份..."
mkdir -p "$BACKUP_DIR/rules" "$BACKUP_DIR/bin" "$BACKUP_DIR/workspace"

if [ -d "$TARGET_DIR/rules" ]; then
    cp -a "$TARGET_DIR/rules/"* "$BACKUP_DIR/rules/" 2>/dev/null || true
fi
for b in captains.py debate.py slack_format.py set_captain.sh; do
    if [ -f "$TARGET_DIR/bin/$b" ]; then
        cp -a "$TARGET_DIR/bin/$b" "$BACKUP_DIR/bin/" 2>/dev/null || true
    fi
done
for w in CLAUDE.md GEMINI.md; do
    if [ -e "$TARGET_DIR/workspace/$w" ] || [ -L "$TARGET_DIR/workspace/$w" ]; then
        cp -a "$TARGET_DIR/workspace/$w" "$BACKUP_DIR/workspace/" 2>/dev/null || true
    fi
done

# 生成自包含回滚脚本
cat << 'ROLLBACK_EOF' > "$BACKUP_DIR/rollback.sh"
#!/bin/bash
set -euo pipefail
BACKUP_BASE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TARGET_BASE="$(cd "$BACKUP_BASE/../.." && pwd)"

echo "正在将 $TARGET_BASE 还原至快照备份状态 ($BACKUP_BASE)..."
if [ -d "$BACKUP_BASE/rules" ]; then
    rm -rf "$TARGET_BASE/rules"
    mkdir -p "$TARGET_BASE/rules"
    cp -a "$BACKUP_BASE/rules/"* "$TARGET_BASE/rules/" 2>/dev/null || true
fi
if [ -d "$BACKUP_BASE/bin" ]; then
    cp -a "$BACKUP_BASE/bin/"* "$TARGET_BASE/bin/" 2>/dev/null || true
fi
if [ -d "$BACKUP_BASE/workspace" ]; then
    cp -a "$BACKUP_BASE/workspace/"* "$TARGET_BASE/workspace/" 2>/dev/null || true
fi
echo "✅ 还原完成！所有规则与队长脚本已100%恢复至同步前状态。"
ROLLBACK_EOF
chmod +x "$BACKUP_DIR/rollback.sh"

# 更新最新备份软链接与快捷还原入口
ln -sfn "$BACKUP_DIR" "$TARGET_DIR/backups/LATEST_RULES_BACKUP"
cat << QUICK_ROLLBACK_EOF > "$TARGET_DIR/bin/rollback_rules.sh"
#!/bin/bash
exec "$BACKUP_DIR/rollback.sh" "\$@"
QUICK_ROLLBACK_EOF
chmod +x "$TARGET_DIR/bin/rollback_rules.sh"

echo "  -> 快照备份已落盘: $BACKUP_DIR"
echo "  -> 一键回滚脚本已生成: $TARGET_DIR/bin/rollback_rules.sh"

# 2. 同步核心 TEAM_RULES.md 并动态渲染绝对路径
if [ -f "$SHARED_DIR/rules/TEAM_RULES.md" ]; then
    echo "[2/5] 渲染并安装 TEAM_RULES.md..."
    sed "s|@@OPENAB_HOME@@|$TARGET_DIR|g" "$SHARED_DIR/rules/TEAM_RULES.md" > "$TARGET_DIR/rules/TEAM_RULES.md.tmp"
    chmod 644 "$TARGET_DIR/rules/TEAM_RULES.md.tmp"
    mv "$TARGET_DIR/rules/TEAM_RULES.md.tmp" "$TARGET_DIR/rules/TEAM_RULES.md"
    echo "  -> TEAM_RULES.md 同步完成 ($(wc -c < "$TARGET_DIR/rules/TEAM_RULES.md") 字节)"
fi

# 3. 安全处理 CAPTAIN 默认队长文件（只在缺失时创建，绝对不覆盖已有配置或现场指定）
echo "[3/5] 检查 rules/CAPTAIN 状态..."
if [ ! -f "$TARGET_DIR/rules/CAPTAIN" ]; then
    CAPTAIN_NAME="cursor"
    if [ -f "$TARGET_DIR/machine.json" ]; then
        DETECTED=$(grep -Po '"CAPTAIN":\s*"\K[^"]+' "$TARGET_DIR/machine.json" 2>/dev/null || true)
        if [ -n "$DETECTED" ]; then
            CAPTAIN_NAME="$DETECTED"
        fi
    fi
    echo "$CAPTAIN_NAME" > "$TARGET_DIR/rules/CAPTAIN"
    echo "  -> 已初始化缺失的 rules/CAPTAIN 为: $CAPTAIN_NAME"
else
    echo "  -> rules/CAPTAIN 已存在 ($(cat "$TARGET_DIR/rules/CAPTAIN" | tr -d '\n'))，保持本地配置不变"
fi

# 4. 建立工作区软链接
echo "[4/5] 建立工作区规则软链接..."
ln -sf "$TARGET_DIR/rules/TEAM_RULES.md" "$TARGET_DIR/workspace/CLAUDE.md"
ln -sf "$TARGET_DIR/rules/TEAM_RULES.md" "$TARGET_DIR/workspace/GEMINI.md"
echo "  -> CLAUDE.md 与 GEMINI.md 软链接校验完毕"

# 5. 同步队长支撑脚本 (captains.py, debate.py, slack_format.py, set_captain.sh)
echo "[5/5] 安全同步队长支撑脚本..."
for b in captains.py debate.py slack_format.py set_captain.sh; do
    if [ -f "$SHARED_DIR/bin/$b" ]; then
        sed "s|@@OPENAB_HOME@@|$TARGET_DIR|g" "$SHARED_DIR/bin/$b" > "$TARGET_DIR/bin/$b.tmp"
        chmod 755 "$TARGET_DIR/bin/$b.tmp"
        mv "$TARGET_DIR/bin/$b.tmp" "$TARGET_DIR/bin/$b"
    fi
done

# 同步后健康校验
echo "-------------------------------------------------"
echo "运行同步后自动健康自检..."
ERRS=0
if grep -q "@@OPENAB_HOME@@" "$TARGET_DIR/rules/TEAM_RULES.md"; then
    echo "  ❌ 错误: TEAM_RULES.md 包含未替换的路径占位符" >&2
    ERRS=$((ERRS + 1))
fi
if [ ! -e "$TARGET_DIR/workspace/CLAUDE.md" ] || [ ! -e "$TARGET_DIR/workspace/GEMINI.md" ]; then
    echo "  ❌ 错误: workspace 软链接失效" >&2
    ERRS=$((ERRS + 1))
fi
if ! python3 -m py_compile "$TARGET_DIR/bin/slack_format.py" 2>/dev/null; then
    echo "  ❌ 错误: slack_format.py 语法错误" >&2
    ERRS=$((ERRS + 1))
fi

if [ $ERRS -gt 0 ]; then
    echo "⚠️ 自检发现 $ERRS 处异常，正在自动执行回滚保护..." >&2
    "$TARGET_DIR/bin/rollback_rules.sh"
    exit 1
fi

echo "================================================="
echo " ✅ 规则同步与部署验收全部成功通过！"
echo " 严格遵循：未触碰任何 *.token、state/、机密配置与运行时服务"
echo " 备份路径: $BACKUP_DIR"
echo " 如需紧急回滚，可随时运行: $TARGET_DIR/bin/rollback_rules.sh"
echo "================================================="
