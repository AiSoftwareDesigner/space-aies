# 源码绑定元数据契约（JSON Schema）

写 `CODE_METADATA_CONTRACT.json` 或条带数据文件时读这份。条带数据还要符合 `workspace/templates/code_strip_schema.json`。

每个元素是一个步骤。5 维元数据（`repo_revision`、`file_path`、`line_range`、`symbol_name`、`snippet_sha256`）必填；`memory_strip_state` 及其三个字段必填，每个 segment 的五个字段必填。`call_stack`、`description`、`explanation`（本步讲解文字）是讲解稿和解释卡片要用的字段；segment 的 `details` 是悬停 / 点开时显示的块详情。

地址字符串按 `memory-layout-format` 写成 4 位一组加下划线（如 `0x4000_0000`、`0xffff_ffff_80af_26ea`），下面的正则允许下划线分组，也兼容不分组的写法。

```json
{
  "$schema": "http://json-schema.org/draft-07/schema#",
  "title": "CodeExplainerStepContract",
  "type": "array",
  "items": {
    "type": "object",
    "required": [
      "step", "title", "repo_revision", "file_path",
      "line_range", "symbol_name", "snippet_sha256",
      "code_snippet", "memory_strip_state"
    ],
    "properties": {
      "step": { "type": "integer", "minimum": 1 },
      "title": { "type": "string" },
      "repo_revision": { "type": "string" },
      "file_path": { "type": "string" },
      "line_range": { "type": "string" },
      "symbol_name": { "type": "string" },
      "snippet_sha256": { "type": "string" },
      "code_snippet": { "type": "string" },
      "call_stack": { "type": "string" },
      "description": { "type": "string" },
      "explanation": { "type": "string" },
      "memory_strip_state": {
        "type": "object",
        "required": ["base_address", "total_bytes", "segments"],
        "properties": {
          "base_address": { "type": "string", "pattern": "^0x[0-9a-fA-F]+(_[0-9a-fA-F]{4})*$" },
          "total_bytes": { "type": "integer" },
          "segments": {
            "type": "array",
            "items": {
              "type": "object",
              "required": ["offset", "size", "state", "color", "label"],
              "properties": {
                "offset": { "type": "integer" },
                "size": { "type": "integer" },
                "state": { "type": "string", "enum": ["FREE", "ALLOCATED", "SUB_SLICED", "RELEASED_HOLE", "RESERVED"] },
                "color": { "type": "string" },
                "label": { "type": "string" },
                "details": { "type": "string" }
              }
            }
          }
        }
      }
    }
  }
}
```

## 校验要点

- 每一步 `segments` 的 `size` 之和等于 `total_bytes`；
- 按 `offset` 排序后，前一段 `offset + size` 等于后一段 `offset`，不重叠、不留无标注空隙；
- `snippet_sha256` 用 `file_path` + `line_range` 截出的当前源码重新计算，与记录值一致；
- `line_range` 里的行号在 `repo_revision` 对应版本里真实存在，`symbol_name` 能在该区间找到。
- 注意：模板 schema `workspace/templates/code_strip_schema.json` 里 `memory_base_hex`、`hex_start`、`hex_end` 的正则目前是 `^0x[0-9a-fA-F]+$`，不允许下划线；按 4 位一组写的地址会被它判不合格。改那个模板前先报给队长，不要为过校验把页面上显示的地址改回不分组。
