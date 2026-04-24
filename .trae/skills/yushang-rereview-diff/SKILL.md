---
name: "yushang-rereview-diff"
description: "Builds rereview diff reports for Yushang outbound evaluation. Invoke when comparing machine labels with human labels or tracking agreement after rule updates."
---

# Yushang Rereview Diff

This skill compares machine evaluation and human evaluation for Yushang outbound calls.

## Invoke When

- computing human-machine agreement
- creating rereview reports after machine scoring
- validating whether a rule or PE update improved quality
- preparing dashboard data for diff cases and consistency metrics

## Output

- total score match rate
- level match rate
- module-level agreement
- high-diff case list
- rereview-ready report payload
