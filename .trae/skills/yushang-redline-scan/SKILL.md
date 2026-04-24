---
name: "yushang-redline-scan"
description: "Scans outbound-call transcripts for Yushang red-line risks. Invoke when calls need one-vote veto checks before full scoring or manual review."
---

# Yushang Redline Scan

This skill detects red-line risks in Yushang outbound-call cases before full scoring.

## Invoke When

- a call needs first-pass compliance scanning
- a workflow must decide whether the call should be zero-scored immediately
- a case includes sensitive data, identity disclosure, or over-promise risks

## Core Checks

- internal rule misstatement
- negative or insulting wording
- illegal or over-promising expression
- contradiction within one call
- inappropriate calling time
- speaking sensitive business data before identity verification
