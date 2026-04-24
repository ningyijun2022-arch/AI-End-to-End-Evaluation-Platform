# Evaluation Claw

Evaluation Claw is a Python scaffold for building a machine-evaluation agent for outbound-call LLM cases.

It supports a practical workflow:

1. Read a markdown rubric as the stable evaluation standard.
2. Read raw case files from `csv` or `xlsx`.
3. Sample a fixed morning batch for machine evaluation.
4. Ingest human labels on the same cases.
5. Build a small exemplar memory from the strongest human feedback.
6. Re-run the same cases at night and measure agreement.

## Recommended Strategy

- Keep rubric and learned experience separate.
- Treat human labels as gold data instead of free-form comments.
- Use the same overlap batch every day so agreement is measurable.
- Refresh exemplar memory nightly, but cap examples per label to reduce drift.
- Expand traffic only after per-dimension agreement is stable.

## Runtime Architecture

This project now follows a two-layer design:

1. General agent runtime:
   - `runtime.py` provides session storage, checkpoints, tool registry, and a ReAct-style loop.
   - The runtime owns state transitions such as `running`, `awaiting_input`, `done`, and `error`.
2. Evaluation-specific agent:
   - `evaluation_agent.py` narrows the generic runtime into the outbound evaluation workflow.
   - It turns `datapage` into normalized cases, builds a morning batch, ingests human labels, builds exemplar memory, and runs a nightly batch.

This is meant to match the logic of:

- first build a runnable generic base
- then narrow it for the evaluation scenario
- finally tune traffic and resource decisions after the workflow is stable

## Quick Start

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install .
```

Normalize raw cases:

```bash
eval-claw normalize-cases --input data/raw/cases.xlsx --output data/processed/cases.jsonl
```

Create a morning batch:

```bash
eval-claw morning-run \
  --standards data/raw/rubric.md \
  --cases data/raw/cases.xlsx \
  --sample-size 50 \
  --output data/processed/morning_batch.json
```

Build exemplar memory from human labels:

```bash
eval-claw build-memory \
  --feedback data/feedback/human_labels.xlsx \
  --cases data/raw/cases.xlsx \
  --output data/processed/exemplars.json
```

Run nightly iteration on the same cases:

```bash
eval-claw nightly-run \
  --standards data/raw/rubric.md \
  --cases data/raw/cases.xlsx \
  --feedback data/feedback/human_labels.xlsx \
  --morning-batch data/processed/morning_batch.json \
  --output data/processed/nightly_batch.json
```

Run the full evaluation agent workflow:

```bash
eval-claw run-agent \
  --cases data/raw/datapage.xlsx \
  --standards data/raw/rubric.md \
  --feedback data/feedback/human_labels.xlsx \
  --sample-size 50 \
  --output-dir data/processed/agent_runs
```

## Environment Variables

If you want live model calls through an OpenAI-compatible endpoint:

- `EVAL_CLAW_BASE_URL`
- `EVAL_CLAW_API_KEY`
- `EVAL_CLAW_MODEL`

If they are not configured, the scaffold still runs in dry-run mode and writes prompt-ready payloads.
