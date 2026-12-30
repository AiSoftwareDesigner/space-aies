# rea-video 标准命令流

工具在项目根 `tools/rea-video/rea-video`（雷神 `~/ai-group-chat/tools/rea-video/`）。下面路径都相对项目根；视频和输出目录写绝对路径。审核任何视频资产按这个顺序跑，不跳步。

```bash
# 1. 确认工具可用
tools/rea-video/rea-video --help

# 2. 全能力逆向拆解：逐镜数据、分离音轨、提取包装与分镜
tools/rea-video/rea-video decompose <视频绝对路径.mp4> -o <输出目录绝对路径> --lang zh --no-vlm

# 3. 生成审核任务：review_tasks.json 与 review_answers.json
tools/rea-video/rea-video review <输出目录绝对路径>

# 4. 审核 bot 逐镜看联系表 shots/shot_XXX.jpg，补全角色 / 场景 / 实拍 / 音效的真实归因，写进 review_answers.json

# 5. 把独立审核答案并入逆向结论，重写报告
tools/rea-video/rea-video apply-review <输出目录绝对路径> --by <审核 bot 名>

# 6. 输出紧凑摘要，核对最终审计判定
tools/rea-video/rea-video summary <输出目录绝对路径>/breakdown.json
```

- 第 4、5 步的审核 bot 不能是这条视频的生成人（SKILL.md 第 5.1 节）。
- 输出目录里的 `report.html`、`report.md`、`breakdown.json`、`storyboard.jpg`、`audio.png`、`stems/` 就是 SKILL.md 第 6.4 节要附的证据链。
- 重制后每一版用新的输出目录，按 `video-analysis.md` 第 5 节版本化。
