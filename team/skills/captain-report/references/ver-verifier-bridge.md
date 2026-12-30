# Ver（LLM-as-a-Verifier）桥 · 汇报/选优环节

正式名：**LLM-as-a-Verifier**（口语常叫 **Ver**）。斯坦福 + UC Berkeley + NVIDIA。
论文：arXiv:2607.05391

## 适合当前哪个环节

| 环节 | 能否用 Ver | 说明 |
|---|---|---|
| 队长诚实汇报（有没有真辩论） | 间接 | 先靠 `report_honesty_check.py` 门禁；Ver 不负责查 Slack 是否空串 |
| 议题/任务上「多人发言谁更好」 | **适合** | 把每人实质发言当候选，用 verifier 打分选优/排名 |
| 方案定稿（多 bot 各出一版） | **适合** | 生成 N 份 → Ver 判哪个最好（今天其它会话已讨论过这个用法） |
| 否定表是否有帮助 | 可作打分维度之一 | 把「有证据否定 / 空没问题」写进评分准则再喂给 Ver |

## 和今天讨论的对齐

- 降低「看起来很对、其实是错的」：不要靠模型互吹，用独立 verifier 打分。
- 辩论后定稿：各 bot 方案/发言 → Ver 选最优，再写进队长汇报考核表。

## 安装/使用（以官方仓库为准，此处不挂名）

以 GitHub 上 LLM-as-a-Verifier / Ver 仓库的 README 为准：`pip install` 或按其 scripts 跑 verify。
本仓库暂不强制整仓接入流水线；汇报规则要求的「逐人打分表」可先人工按准则填，后续把 Ver 接到 `report_honesty_check` / 定稿步骤做自动分。
