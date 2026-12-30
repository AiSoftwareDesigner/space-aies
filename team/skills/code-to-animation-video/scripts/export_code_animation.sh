#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# 代码讲解动态动效转 MP4 离线视频自动化导出脚本 (Code Explainer Animation to MP4)
# 规范：零外部商业 API，依托本地 Headless Chromium + FFmpeg 6.0+
# ==============================================================================

HTML_FILE="${1:-/home/ubuntu/ai-group-chat/workspace/dma_heap_memory_strip_animation.html}"
TOTAL_STEPS="${2:-10}"
OUTPUT_MP4="${3:-/home/ubuntu/ai-group-chat/workspace/dma_heap_memory_strip_animation.mp4}"
OUTPUT_PREVIEW="${OUTPUT_MP4%.mp4}_preview.png"
TEMP_DIR="/tmp/code_anim_render_$$"

mkdir -p "${TEMP_DIR}"
trap 'rm -rf "${TEMP_DIR}"' EXIT

echo "=========================================================="
echo "🎬 开始执行代码讲解动效离线无头抽帧与 MP4 视频编码"
echo "源 HTML 文件: ${HTML_FILE}"
echo "总步骤数: ${TOTAL_STEPS}"
echo "输出目标: ${OUTPUT_MP4}"
echo "=========================================================="

# 步骤 1: 确定无头浏览器路径
CHROME_BIN=""
for bin in google-chrome chromium-browser chromium /usr/bin/google-chrome; do
  if command -v "$bin" >/dev/null 2>&1; then
    CHROME_BIN="$bin"
    break
  fi
done

if [ -z "${CHROME_BIN}" ]; then
  echo "❌ 错误: 未在宿主机检测到 Chrome/Chromium 浏览器！" >&2
  exit 1
fi
echo "✅ 选中无头浏览器: ${CHROME_BIN}"

# 步骤 2: 启动临时本地 HTTP 服务器 (避免 file:// 协议沙箱限制)
HTTP_PORT=18089
python3 -m http.server "${HTTP_PORT}" --directory "$(dirname "${HTML_FILE}")" >/dev/null 2>&1 &
HTTP_PID=$!
trap 'kill -9 "${HTTP_PID}" 2>/dev/null || true; rm -rf "${TEMP_DIR}"' EXIT
sleep 1

HTML_BASENAME=$(basename "${HTML_FILE}")
BASE_URL="http://127.0.0.1:${HTTP_PORT}/${HTML_BASENAME}"

# 步骤 3: 逐步截取视网膜高清图像
echo "📸 [1/3] 正在无头截取 ${TOTAL_STEPS} 步关键帧..."
for step in $(seq 1 "${TOTAL_STEPS}"); do
  FRAME_URL="${BASE_URL}?step=${step}"
  FRAME_IMG=$(printf "%s/frame_%04d.png" "${TEMP_DIR}" "${step}")
  
  "${CHROME_BIN}" --headless --disable-gpu --no-sandbox \
    --window-size=1920,1080 \
    --hide-scrollbars \
    --screenshot="${FRAME_IMG}" \
    "${FRAME_URL}" >/dev/null 2>&1 || true
    
  if [ ! -f "${FRAME_IMG}" ]; then
    echo "⚠️ 警告: 第 ${step} 步截图失败，生成兜底占位图..."
    convert -size 1920x1080 xc:#0f172a -pointsize 48 -fill white -draw "text 800,540 'Step ${step}'" "${FRAME_IMG}" 2>/dev/null || touch "${FRAME_IMG}"
  fi
done

# 生成第 1 帧作为高精预览图
cp -f "$(printf "%s/frame_%04d.png" "${TEMP_DIR}" 1)" "${OUTPUT_PREVIEW}"
echo "✅ 高精预览图已生成: ${OUTPUT_PREVIEW}"

# 步骤 4: FFmpeg 编码为 60fps 高清 MP4
echo "🎥 [2/3] 调用 FFmpeg 编码为 H.264 60fps 离线视频..."
ffmpeg -y -framerate 1 -i "${TEMP_DIR}/frame_%04d.png" \
  -c:v libx264 -r 60 -pix_fmt yuv420p -crf 18 -preset fast \
  -movflags +faststart \
  "${OUTPUT_MP4}" >/dev/null 2>&1

echo "📦 [3/3] 验证产物文件物理存在与大小："
ls -lh "${OUTPUT_MP4}" "${OUTPUT_PREVIEW}"

echo "🎉 离线视频与预览图生成完毕，零外部 API 离线流水线执行闭环！"
