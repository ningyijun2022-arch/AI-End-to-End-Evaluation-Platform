---
name: "yushang-datapage-preprocess"
description: "Converts Yushang `实验商家数据` raw tables into `外呼实验评测` A-K rows and structured samples. Invoke when same-format Excel updates arrive or annotation-preprocess mapping is needed."
---

# Yushang DataPage Preprocess

This skill converts raw Yushang outbound-call `实验商家数据` tables into:

1. structured call samples for agent/runtime use
2. `外呼实验评测` sheet rows, especially the target `A-K` columns used by the business labeling workflow

It is the fixed preprocessing layer for all future Excel files that keep the same schema as `实验商家数据`.

## When To Invoke

Invoke this skill when:

- the user provides a new Excel whose raw sheet schema is the same as `实验商家数据`
- the workflow needs to map raw fields into `外呼实验评测` target columns
- `content` contains nested JSON that must be expanded into business fields
- `音转字` is a URL / JSON / local file and must be normalized into dialogue text
- the platform requires a stable preprocessing layer before scoring, labeling, or rereview

## Canonical Input

The canonical raw sheet is:

- `实验商家数据`

Typical source fields are:

- `plan_key`
- `diagnose_seq`
- `diagnose_task_id`
- `notify_task_id`
- `content`
- `shop_id`
- `录音`
- `音转字`
- `t_handle`
- `diagnose_create_time`
- `extra`

## Target Output

The canonical business output sheet is:

- `外呼实验评测`

This skill must focus on filling the business-required `A-K` columns first.

## A-K Mapping Rules

Map `实验商家数据` to `外呼实验评测` like this:

| Target col | Target field | Source field | Rule |
|---|---|---|---|
| A | 通话时间 | `t_handle` | Convert seconds to `mm:ss` |
| B | 模型-体服/一知 | `plan_key` | Infer `体服` / `一知`; fallback `待补充` |
| C | 任务ID | `notify_task_id` | Fallback `diagnose_task_id` / `call_id` |
| D | content | `content` | Preserve the original structured payload from raw `content` |
| E | 店铺ID | `shop_id` | Direct pass-through |
| F | 商家分型 | `content` + task text | Infer `货架` / `直播` / `货架+直播` from task name, diagnosis, action, task info |
| G | STP code | `extra.stp_code` | Extract from nested `extra` JSON |
| H | 触达时间 | `diagnose_create_time` | Normalize to `YYYY-MM-DD HH:MM` |
| I | 触达轮次 | `content.ring_again_times` | Fallback `diagnose_seq + 1` |
| J | 录音 | `录音` | Direct pass-through |
| K | 音转文 | `音转字` | Normalize URL / JSON / file payload into `AI` / `商家` dialogue text |

## Input Expectations

Typical raw inputs include fields such as:

- `plan_key`
- `content`
- `shop_id`
- `call_phone`
- `录音`
- `音转字`
- `t_handle`
- `diagnose_create_time`
- `extra`

`content` is often nested JSON and should be expanded into:

- `shop_name`
- `task_name`
- `diagnosis_summary`
- `action_desc`
- `task_time`
- `task_info`

`音转字` may be:

- a TOS URL
- a local JSON file path
- inline JSON content

All of them should be normalized into:

```json
{
  "call_id": "...",
  "shop_id": "...",
  "shop_name": "...",
  "task_name": "...",
  "diagnosis_summary": "...",
  "action_desc": "...",
  "call_duration": "9:49",
  "call_time": "2026-04-07 19:03",
  "dialogue": [
    {"role": "AI", "text": "..."},
    {"role": "商家", "text": "..."}
  ]
}
```

## Output Targets

The preprocess layer should support two outputs:

1. Agent-ready structured call JSONL
2. Annotation-ready flattened rows aligned with the `外呼实验评测` business template

## Merchant Segment Inference

If the raw table does not provide `商家分型`, infer it automatically:

- if only shelf-related terms appear, output `货架`
- if only live-related terms appear, output `直播`
- if both appear, output `货架+直播`
- if evidence is insufficient, leave blank rather than hallucinating

Useful evidence usually comes from:

- `task_name`
- `shop_info`
- `action_desc`
- `task_info`
- `plan_key`

## Implementation Notes

- Parse nested JSON in `content`
- Convert Excel serial time to readable datetime
- Convert seconds into `mm:ss`
- Keep `外呼实验评测` A-K mapping stable across all same-format Excel updates
- Keep raw identifiers in metadata for traceability
- Normalize ASR into `[AI]` / `[商家]` dialogue turns
- Prefer deterministic field mapping over manual per-file adjustment

## Related Components

- Use the project pipeline in `src/evaluation_claw/pipeline.py`
- `build_annotation_rows()` is the key implementation entry for `外呼实验评测` A-K
- Keep the intermediate schema stable for downstream scoring
- Treat this skill as the reusable preprocessing foundation under the wider Yushang evaluation agent
