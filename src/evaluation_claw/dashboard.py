from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional, Union

from .core import dump_json


def build_dashboard_payload(
    rereview_report: dict[str, Any],
    workflow_report: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    summary = rereview_report.get("summary", {})
    diff_cases = rereview_report.get("diff_cases", [])
    top_diff_cases = sorted(
        diff_cases,
        key=lambda item: abs(item.get("diff", {}).get("total_score_delta", 0)),
        reverse=True,
    )[:20]
    return {
        "hero": {
            "title": "育商外呼再评测看板",
            "subtitle": "聚焦人机一致率、红线风险、低置信度与迭代效果",
        },
        "metrics": [
            {"label": "匹配样本数", "value": summary.get("matched_sample_count", 0)},
            {"label": "总分一致率", "value": summary.get("total_score_exact_match_rate", 0)},
            {"label": "等级一致率", "value": summary.get("level_match_rate", 0)},
            {"label": "触达一致率", "value": summary.get("module_match_rate", {}).get("触达", 0)},
            {"label": "效果一致率", "value": summary.get("module_match_rate", {}).get("效果", 0)},
            {"label": "话术一致率", "value": summary.get("module_match_rate", {}).get("话术", 0)},
        ],
        "top_diff_cases": top_diff_cases,
        "workflow": workflow_report or {},
    }


def write_dashboard_payload(
    rereview_report_path: Union[str, Path],
    output_json_path: Union[str, Path],
    workflow_report_path: Union[str, Path, None] = None,
) -> None:
    rereview_report = json.loads(Path(rereview_report_path).read_text(encoding="utf-8"))
    workflow_report = None
    if workflow_report_path:
        workflow_path = Path(workflow_report_path)
        if workflow_path.exists():
            workflow_report = json.loads(workflow_path.read_text(encoding="utf-8"))
    dump_json(output_json_path, build_dashboard_payload(rereview_report, workflow_report))


def write_dashboard_html(output_html_path: Union[str, Path], payload_json_path: Union[str, Path]) -> None:
    target = Path(output_html_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload_path = Path(payload_json_path).name
    html = f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>育商外呼再评测看板</title>
  <style>
    :root {{
      --bg: #0b1020;
      --panel: rgba(16, 23, 42, 0.82);
      --line: rgba(148, 163, 184, 0.18);
      --text: #e5eefc;
      --muted: #8ea4c8;
      --accent: #7c9cff;
      --good: #22c55e;
      --warn: #f59e0b;
      --bad: #ef4444;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      background:
        radial-gradient(circle at top left, rgba(124,156,255,0.22), transparent 30%),
        radial-gradient(circle at top right, rgba(16,185,129,0.14), transparent 25%),
        var(--bg);
      color: var(--text);
      padding: 32px;
    }}
    .wrap {{ max-width: 1320px; margin: 0 auto; }}
    .hero {{
      display: flex; justify-content: space-between; align-items: end; gap: 24px;
      margin-bottom: 28px;
    }}
    .hero h1 {{ margin: 0; font-size: 36px; line-height: 1.1; }}
    .hero p {{ margin: 8px 0 0; color: var(--muted); }}
    .grid {{
      display: grid; grid-template-columns: repeat(6, minmax(0,1fr)); gap: 16px;
      margin-bottom: 24px;
    }}
    .card {{
      background: var(--panel);
      border: 1px solid var(--line);
      border-radius: 18px;
      padding: 18px;
      backdrop-filter: blur(12px);
      box-shadow: 0 20px 60px rgba(0,0,0,0.28);
    }}
    .metric-label {{ color: var(--muted); font-size: 13px; margin-bottom: 10px; }}
    .metric-value {{ font-size: 28px; font-weight: 700; }}
    .section-title {{ font-size: 20px; margin: 0 0 14px; }}
    table {{
      width: 100%; border-collapse: collapse; overflow: hidden;
      border-radius: 14px; font-size: 14px;
    }}
    thead th {{
      text-align: left; color: var(--muted); font-weight: 600; padding: 12px 14px;
      border-bottom: 1px solid var(--line);
    }}
    tbody td {{
      padding: 12px 14px; border-bottom: 1px solid rgba(148, 163, 184, 0.08);
      vertical-align: top;
    }}
    .delta-bad {{ color: var(--bad); }}
    .delta-good {{ color: var(--good); }}
    .layout {{ display: grid; grid-template-columns: 2fr 1fr; gap: 18px; }}
    .pill {{
      display:inline-block; padding: 4px 10px; border-radius: 999px;
      background: rgba(124,156,255,0.14); color: #c7d5ff; font-size: 12px;
    }}
    pre {{
      margin: 0; white-space: pre-wrap; word-break: break-word; color: var(--muted);
      font-size: 12px; line-height: 1.6;
    }}
  </style>
</head>
<body>
  <div class="wrap">
    <div class="hero">
      <div>
        <h1>育商外呼再评测看板</h1>
        <p>展示人机一致率、Diff、高分歧案例与当前 workflow 产物。</p>
      </div>
      <span class="pill">Rereview Dashboard</span>
    </div>
    <div id="metrics" class="grid"></div>
    <div class="layout">
      <div class="card">
        <h2 class="section-title">高分歧 Case</h2>
        <table>
          <thead>
            <tr>
              <th>任务ID</th>
              <th>机评总分</th>
              <th>人评总分</th>
              <th>总分差值</th>
              <th>等级是否一致</th>
            </tr>
          </thead>
          <tbody id="diff-rows"></tbody>
        </table>
      </div>
      <div class="card">
        <h2 class="section-title">当前 Workflow</h2>
        <pre id="workflow"></pre>
      </div>
    </div>
  </div>
  <script>
    fetch('{payload_path}')
      .then((res) => res.json())
      .then((data) => {{
        const metrics = document.getElementById('metrics');
        (data.metrics || []).forEach((item) => {{
          const card = document.createElement('div');
          card.className = 'card';
          card.innerHTML = `<div class="metric-label">${{item.label}}</div><div class="metric-value">${{item.value}}</div>`;
          metrics.appendChild(card);
        }});

        const rows = document.getElementById('diff-rows');
        (data.top_diff_cases || []).forEach((item) => {{
          const diff = item.diff || {{}};
          const machine = item.machine || {{}};
          const human = item.human || {{}};
          const tr = document.createElement('tr');
          const delta = diff.total_score_delta || 0;
          tr.innerHTML = `
            <td>${{item.call_id || ''}}</td>
            <td>${{machine.total_score ?? ''}}</td>
            <td>${{human.total_score ?? ''}}</td>
            <td class="${{delta >= 0 ? 'delta-bad' : 'delta-good'}}">${{delta}}</td>
            <td>${{diff.level_match ? '一致' : '不一致'}}</td>
          `;
          rows.appendChild(tr);
        }});

        document.getElementById('workflow').textContent = JSON.stringify(data.workflow || {{}}, null, 2);
      }});
  </script>
</body>
</html>
"""
    target.write_text(html, encoding="utf-8")
