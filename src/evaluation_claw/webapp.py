from __future__ import annotations

import json
import mimetypes
import os
from pathlib import Path
import html
from typing import Any, Optional
import urllib.request

from fastapi import FastAPI, HTTPException
from fastapi import Form
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.base import BaseHTTPMiddleware
from pydantic import BaseModel

from .dashboard import write_dashboard_html, write_dashboard_payload
from .evaluation_agent import EvaluationAgentConfig, run_evaluation_agent
from .pipeline import (
    ANNOTATION_TEMPLATE_HEADERS,
    build_annotation_rows,
    evaluate_calls,
    prepare_calls_from_table,
    write_annotation_sheet,
    write_evaluation_results,
    write_prepared_calls,
)
from .domain import build_default_rubric, build_rule_lookup
from .platform_assets import build_yushang_platform_bundle, write_platform_bundle
from .rereview import write_rereview_report


APP_ROOT = Path(__file__).resolve().parent
STATIC_DIR = APP_ROOT / "web_static"


def _discover_project_root() -> Path:
    explicit = os.getenv("EVAL_CLAW_PROJECT_ROOT")
    if explicit:
        return Path(explicit).resolve()
    cwd = Path.cwd().resolve()
    for candidate in [cwd, *cwd.parents]:
        if (candidate / "pyproject.toml").exists() and (candidate / "src").exists():
            return candidate
    return cwd


PROJECT_ROOT = _discover_project_root()
DEFAULT_OUTPUT_DIR = PROJECT_ROOT / "data" / "processed" / "web_runs"
DEFAULT_RAW_DIR = PROJECT_ROOT / "data" / "raw"


#region debug-point backend-debug
def _debug_report(hypothesis_id: str, location: str, msg: str, data: Optional[dict[str, Any]] = None) -> None:
    payload = {
        "sessionId": "web-loading-stuck",
        "runId": "pre-fix",
        "hypothesisId": hypothesis_id,
        "location": location,
        "msg": f"[DEBUG] {msg}",
        "data": data or {},
    }
    req = urllib.request.Request(
        "http://127.0.0.1:7777/event",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        urllib.request.urlopen(req, timeout=1.5).read()
    except Exception:
        pass
#endregion


class PathInput(BaseModel):
    input_path: str
    output_path: str
    fast_mode: bool = True


class RereviewInput(BaseModel):
    machine_results_path: str
    human_labels_path: str
    output_path: str


class DashboardInput(BaseModel):
    rereview_report_path: str
    output_json_path: str
    output_html_path: str
    workflow_report_path: Optional[str] = None


class AgentInput(BaseModel):
    cases_path: str
    standards_path: Optional[str] = None
    feedback_path: Optional[str] = None
    output_dir: str = str(DEFAULT_OUTPUT_DIR / "full_run")
    session_root: str = str(PROJECT_ROOT / ".agent_sessions")
    sample_size: int = 50
    seed: int = 7


def _ensure_parent(path: str) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    return target


def _json_response(payload: dict[str, Any]) -> dict[str, Any]:
    return {"ok": True, **payload}


def _build_defaults_payload() -> dict[str, Any]:
    return {
        "raw_dir": str(DEFAULT_RAW_DIR),
        "output_dir": str(DEFAULT_OUTPUT_DIR),
        "suggestions": {
            "cases_path": str(DEFAULT_RAW_DIR / "育商大模型外呼评测.xlsx::实验商家数据"),
            "feedback_path": str(DEFAULT_RAW_DIR / "育商大模型外呼评测.xlsx::实验商家（标准1.0-60s及以上）"),
            "standards_path": str(DEFAULT_RAW_DIR / "育商外呼评测标准V2_结构化.md"),
        },
    }


def _html_result_page(title: str, payload: dict[str, Any]) -> HTMLResponse:
    pretty = html.escape(json.dumps(payload, ensure_ascii=False, indent=2))
    table_rows = ""
    preview_results = payload.get("preview_results", [])
    if preview_results:
        rows = []
        for item in preview_results:
            detail_blocks = []
            for module_name in ["触达", "效果", "话术"]:
                module = item.get(module_name, {})
                deductions = module.get("deductions", [])
                if deductions:
                    entries = []
                    for deduction in deductions:
                        entries.append(
                            "<li>"
                            f"一级问题：{html.escape(str(deduction.get('一级问题', '')))}<br/>"
                            f"二级问题：{html.escape(str(deduction.get('二级问题', '')))}<br/>"
                            f"扣分：{html.escape(str(deduction.get('deduction', '')))}<br/>"
                            f"原因：{html.escape(str(deduction.get('reason', '')))}"
                            "</li>"
                        )
                    detail_blocks.append(
                        f"<div><strong>{html.escape(module_name)}</strong><ul>{''.join(entries)}</ul></div>"
                    )
                else:
                    detail_blocks.append(f"<div><strong>{html.escape(module_name)}</strong><div>无扣分</div></div>")
            detail_html = "".join(detail_blocks)
            red_line = item.get("red_line", {})
            red_line_text = "未命中"
            if red_line.get("triggered"):
                red_line_text = "命中: " + "、".join(red_line.get("items", []))
            rows.append(
                "<tr>"
                f"<td>{html.escape(str(item.get('call_id', '')))}</td>"
                f"<td>{html.escape(red_line_text)}</td>"
                f"<td>{html.escape(str(item.get('触达', {}).get('score', '')))}</td>"
                f"<td>{html.escape(str(item.get('效果', {}).get('score', '')))}</td>"
                f"<td>{html.escape(str(item.get('话术', {}).get('score', '')))}</td>"
                f"<td>{html.escape(str(item.get('total_score', '')))}</td>"
                f"<td>{html.escape(str(item.get('level', '')))}</td>"
                f"<td>{detail_html}</td>"
                "</tr>"
            )
        table_rows = """
        <h2>模块化结果预览</h2>
        <div class="table-wrap">
          <table>
            <thead>
              <tr><th>任务ID</th><th>红线</th><th>触达</th><th>效果</th><th>话术</th><th>总分</th><th>等级</th><th>扣分明细</th></tr>
            </thead>
            <tbody>
        """ + "".join(rows) + """
            </tbody>
          </table>
        </div>
        """
    html_doc = f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>{html.escape(title)}</title>
  <style>
    body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif; background:#09111f; color:#eef4ff; padding:24px; }}
    .card {{ max-width:1400px; margin:0 auto; background:rgba(12,25,45,.88); border:1px solid rgba(148,163,184,.16); border-radius:18px; padding:24px; }}
    a {{ color:#7db4ff; }}
    pre {{ background:#040a12; border:1px solid rgba(148,163,184,.12); border-radius:14px; padding:16px; overflow:auto; white-space:pre-wrap; }}
    table {{ width:100%; border-collapse:collapse; min-width:1100px; }}
    th, td {{ text-align:left; padding:12px; border-bottom:1px solid rgba(148,163,184,.12); vertical-align:top; }}
    .table-wrap {{ overflow:auto; border:1px solid rgba(148,163,184,.12); border-radius:14px; margin:16px 0 24px; }}
  </style>
</head>
<body>
  <div class="card">
    <p><a href="/">返回平台首页</a></p>
    <h1>{html.escape(title)}</h1>
    {table_rows}
    <h2>原始返回</h2>
    <pre>{pretty}</pre>
  </div>
</body>
</html>"""
    return HTMLResponse(html_doc)


def _simple_portal_html(defaults_payload: dict[str, Any]) -> str:
    suggestions = defaults_payload["suggestions"]
    output_dir = defaults_payload["output_dir"]
    session_root = str(PROJECT_ROOT / ".agent_sessions")
    from urllib.parse import quote

    prepare_href = (
        "/run/prepare?input_path=" + quote(suggestions["cases_path"], safe="") +
        "&output_path=" + quote(output_dir + "/prepared_calls_full.jsonl", safe="") +
        "&fast_mode=true"
    )
    annotation_href = (
        "/run/export-annotation?input_path=" + quote(suggestions["cases_path"], safe="") +
        "&output_path=" + quote(output_dir + "/外呼实验评测_全量.xlsx", safe="") +
        "&fast_mode=true"
    )
    evaluate_href = (
        "/run/evaluate?input_path=" + quote(suggestions["cases_path"], safe="") +
        "&output_path=" + quote(output_dir + "/rule_evaluations_full.json", safe="") +
        "&fast_mode=true"
    )
    rereview_href = (
        "/run/rereview?machine_results_path=" + quote(output_dir + "/rule_evaluations_full.json", safe="") +
        "&human_labels_path=" + quote(suggestions["feedback_path"], safe="") +
        "&output_path=" + quote(output_dir + "/rereview_report_full.json", safe="")
    )
    dashboard_href = (
        "/run/dashboard?rereview_report_path=" + quote(output_dir + "/rereview_report_full.json", safe="") +
        "&output_json_path=" + quote(output_dir + "/dashboard_data_full.json", safe="") +
        "&output_html_path=" + quote(output_dir + "/dashboard_full.html", safe="") +
        "&workflow_report_path=" + quote(output_dir + "/full_agent/workflow_report.json", safe="")
    )
    bundle_href = "/run/platform-bundle?output_path=" + quote(output_dir + "/platform_bundle_full.json", safe="")
    explorer_href = "/review-explorer?results_path=" + quote(_default_results_path(), safe="")
    agent_href = (
        "/run/run-agent?cases_path=" + quote(suggestions["cases_path"], safe="") +
        "&standards_path=" + quote(suggestions["standards_path"], safe="") +
        "&feedback_path=" + quote(suggestions["feedback_path"], safe="") +
        "&output_dir=" + quote(output_dir + "/full_agent", safe="") +
        "&session_root=" + quote(session_root, safe="") +
        "&sample_size=10000&seed=7"
    )
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>育商外呼评测平台 - 极简版</title>
  <style>
    body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif; background:#09111f; color:#eef4ff; padding:24px; }}
    .wrap {{ max-width: 1280px; margin: 0 auto; }}
    .card {{ background: rgba(12,25,45,.88); border:1px solid rgba(148,163,184,.16); border-radius:18px; padding:20px; margin-bottom:18px; }}
    h1, h2 {{ margin: 0 0 12px; }}
    p {{ color:#9fb2d1; line-height:1.7; }}
    .run-link {{ display:inline-block; margin-top:12px; background:#5ea0ff; color:white; text-decoration:none; border-radius:10px; padding:10px 16px; font-weight:700; }}
    .hint {{ font-size:12px; color:#88a0c2; }}
    code {{ display:block; margin-top:10px; white-space:pre-wrap; background:#040a12; border-radius:10px; padding:10px 12px; color:#dce9ff; }}
  </style>
</head>
<body>
  <div class="wrap">
    <div class="card">
      <h1>育商外呼评测平台（极简稳定版）</h1>
      <p>这个页面不依赖前端脚本。每个按钮都会直接打开结果页，适合你当前先稳定跑通各环节。当前默认处理真实全量数据，原始表是 <strong>实验商家数据</strong>，约 10000 条。</p>
      <p class="hint">建议优先使用这个页面验证：预处理、标注模板导出、规则机评、再评测、完整 Agent。</p>
    </div>

    <div class="card">
      <h2>1. 数据预处理</h2>
      <a class="run-link" href="{html.escape(prepare_href)}">执行预处理</a>
      <code>输入：{html.escape(suggestions['cases_path'])}\n输出：{html.escape(output_dir + '/prepared_calls_full.jsonl')}</code>
    </div>

    <div class="card">
      <h2>2. 导出标注模板</h2>
      <a class="run-link" href="{html.escape(annotation_href)}">导出外呼实验评测模板</a>
      <code>输入：{html.escape(suggestions['cases_path'])}\n输出：{html.escape(output_dir + '/外呼实验评测_全量.xlsx')}</code>
    </div>

    <div class="card">
      <h2>3. 规则机评</h2>
      <a class="run-link" href="{html.escape(evaluate_href)}">执行四模块机评（全量）</a>
      <code>输入：{html.escape(suggestions['cases_path'])}\n输出：{html.escape(output_dir + '/rule_evaluations_full.json')}</code>
    </div>

    <div class="card">
      <h2>4. 再评测 / 人机一致率</h2>
      <a class="run-link" href="{html.escape(rereview_href)}">生成人机 Diff 与一致率</a>
      <code>机评：{html.escape(output_dir + '/rule_evaluations_full.json')}\n人评：{html.escape(suggestions['feedback_path'])}</code>
    </div>

    <div class="card">
      <h2>5. 再评测看板</h2>
      <a class="run-link" href="{html.escape(dashboard_href)}">生成再评测看板</a>
      <code>输入：{html.escape(output_dir + '/rereview_report_full.json')}\n输出：{html.escape(output_dir + '/dashboard_full.html')}</code>
    </div>

    <div class="card">
      <h2>6. 平台资产导出</h2>
      <a class="run-link" href="{html.escape(bundle_href)}">导出平台 Agent / Skill / Tool 资产</a>
      <code>输出：{html.escape(output_dir + '/platform_bundle_full.json')}</code>
    </div>

    <div class="card">
      <h2>7. 评测结果浏览页</h2>
      <a class="run-link" href="{html.escape(explorer_href)}">打开新版结果展示页</a>
      <code>默认结果：{html.escape(_default_results_path())}</code>
    </div>

    <div class="card">
      <h2>8. 完整 Agent 全链路</h2>
      <a class="run-link" href="{html.escape(agent_href)}">执行完整 Agent（全量）</a>
      <code>输入：{html.escape(suggestions['cases_path'])}\n输出目录：{html.escape(output_dir + '/full_agent')}</code>
    </div>
  </div>
</body>
</html>"""


def _review_workspace_html(results_path: str, defaults_payload: dict[str, Any]) -> str:
    safe_results_path = html.escape(results_path, quote=True)
    defaults_json = json.dumps(defaults_payload, ensure_ascii=False)
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>育商外呼评测新版工作台</title>
  <style>
    :root {{
      --bg: #f5f8fc;
      --surface: rgba(255,255,255,0.84);
      --surface-strong: #ffffff;
      --line: rgba(148, 163, 184, 0.22);
      --text: #0f172a;
      --muted: #64748b;
      --blue: #0052d9;
      --blue-2: #3b82f6;
      --blue-soft: rgba(0, 82, 217, 0.08);
      --good: #059669;
      --warn: #d97706;
      --bad: #dc2626;
      --shadow: 0 18px 40px rgba(15, 23, 42, 0.08);
      --radius: 22px;
    }}
    * {{ box-sizing: border-box; }}
    html, body {{ margin: 0; min-height: 100%; }}
    body {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      color: var(--text);
      background:
        radial-gradient(circle at top left, rgba(59,130,246,0.12), transparent 28%),
        radial-gradient(circle at right center, rgba(0,82,217,0.10), transparent 24%),
        linear-gradient(180deg, #f8fbff 0%, #f3f7fc 100%);
    }}
    .shell {{
      max-width: 1620px;
      margin: 0 auto;
      padding: 28px;
    }}
    .hero {{
      position: sticky;
      top: 16px;
      z-index: 30;
      display: flex;
      justify-content: space-between;
      align-items: end;
      gap: 20px;
      padding: 26px 28px;
      margin-bottom: 18px;
      border: 1px solid rgba(255,255,255,0.72);
      border-radius: 28px;
      background: rgba(255,255,255,0.74);
      backdrop-filter: blur(18px);
      box-shadow: var(--shadow);
      animation: flyInUp .7s ease;
    }}
    .hero h1 {{
      margin: 0;
      font-size: 34px;
      line-height: 1.08;
      font-weight: 900;
      letter-spacing: -0.03em;
    }}
    .hero p {{
      margin: 10px 0 0;
      color: var(--muted);
      font-size: 14px;
      line-height: 1.7;
      max-width: 860px;
    }}
    .hero-actions {{
      display: flex;
      gap: 12px;
      flex-wrap: wrap;
      margin-top: 18px;
    }}
    .hero-link {{
      display: inline-flex;
      align-items: center;
      justify-content: center;
      min-height: 42px;
      padding: 0 16px;
      border-radius: 14px;
      text-decoration: none;
      font-size: 14px;
      font-weight: 700;
      transition: transform .18s ease, box-shadow .18s ease, background .18s ease;
    }}
    .hero-link.primary {{
      color: white;
      background: linear-gradient(135deg, var(--blue), var(--blue-2));
      box-shadow: 0 10px 24px rgba(0,82,217,0.20);
    }}
    .hero-link.secondary {{
      color: var(--text);
      background: rgba(255,255,255,0.9);
      border: 1px solid var(--line);
    }}
    .hero-link:hover {{ transform: translateY(-1px); }}
    .hero-side {{
      min-width: 240px;
      text-align: right;
    }}
    .hero-tag {{
      display: inline-flex;
      align-items: center;
      gap: 8px;
      padding: 8px 14px;
      border-radius: 999px;
      background: var(--blue-soft);
      color: var(--blue);
      font-size: 13px;
      font-weight: 700;
    }}
    .hero-path {{
      margin-top: 10px;
      color: var(--muted);
      font-size: 12px;
      word-break: break-all;
    }}
    .quick-nav {{
      display: flex;
      gap: 10px;
      flex-wrap: wrap;
      margin-bottom: 18px;
    }}
    .quick-nav a {{
      display: inline-flex;
      align-items: center;
      justify-content: center;
      min-height: 38px;
      padding: 0 14px;
      border-radius: 999px;
      background: rgba(255,255,255,0.72);
      border: 1px solid rgba(255,255,255,0.76);
      color: var(--text);
      font-size: 13px;
      font-weight: 700;
      text-decoration: none;
      box-shadow: 0 10px 24px rgba(15,23,42,0.05);
    }}
    .status-strip {{
      display: grid;
      grid-template-columns: repeat(4, minmax(0, 1fr));
      gap: 14px;
      margin-bottom: 18px;
    }}
    .status-card {{
      padding: 16px 18px;
      border-radius: 18px;
      background: rgba(255,255,255,0.76);
      border: 1px solid rgba(255,255,255,0.82);
      box-shadow: 0 12px 28px rgba(15, 23, 42, 0.05);
    }}
    .status-card strong {{
      display: block;
      font-size: 14px;
      margin-bottom: 8px;
    }}
    .status-card span {{
      color: var(--muted);
      font-size: 12px;
      line-height: 1.7;
    }}
    .rail-nav {{
      position: fixed;
      right: 22px;
      top: 50%;
      transform: translateY(-50%);
      display: flex;
      flex-direction: column;
      gap: 12px;
      z-index: 40;
    }}
    .rail-dot {{
      width: 12px;
      height: 12px;
      border-radius: 50%;
      background: rgba(148, 163, 184, 0.55);
      border: 2px solid rgba(255,255,255,0.95);
      box-shadow: 0 8px 20px rgba(15, 23, 42, 0.12);
      transition: transform .2s ease, background .2s ease;
    }}
    .rail-dot.active {{
      background: var(--blue);
      transform: scale(1.35);
    }}
    .metrics {{
      display: grid;
      grid-template-columns: repeat(6, minmax(0, 1fr));
      gap: 14px;
      margin-bottom: 18px;
    }}
    .metric {{
      padding: 18px 18px 20px;
      border-radius: 20px;
      background: var(--surface);
      border: 1px solid rgba(255,255,255,0.76);
      box-shadow: var(--shadow);
      backdrop-filter: blur(12px);
      transform: translateY(18px);
      opacity: 0;
      transition: transform .5s ease, opacity .5s ease;
    }}
    .metric.is-visible {{ transform: translateY(0); opacity: 1; }}
    .metric-label {{ color: var(--muted); font-size: 12px; margin-bottom: 10px; }}
    .metric-value {{ font-size: 28px; font-weight: 800; letter-spacing: -0.03em; }}
    .layout {{
      display: grid;
      grid-template-columns: 360px minmax(0, 1fr);
      gap: 18px;
      align-items: start;
      margin-bottom: 18px;
    }}
    .panel {{
      background: var(--surface);
      border: 1px solid rgba(255,255,255,0.76);
      border-radius: var(--radius);
      box-shadow: var(--shadow);
      backdrop-filter: blur(14px);
    }}
    .sidebar {{
      position: sticky;
      top: 162px;
      overflow: hidden;
    }}
    .sidebar-head {{
      padding: 20px 20px 16px;
      border-bottom: 1px solid var(--line);
    }}
    .sidebar-head h2, .detail-head h2, .section-head h2 {{
      margin: 0;
      font-size: 18px;
      font-weight: 800;
      letter-spacing: -0.02em;
    }}
    .sidebar-head p, .section-head p {{
      margin: 8px 0 0;
      color: var(--muted);
      font-size: 13px;
      line-height: 1.6;
    }}
    .toolbar {{
      display: grid;
      grid-template-columns: minmax(0, 1fr) 100px;
      gap: 10px;
      margin-top: 14px;
    }}
    input, select {{
      width: 100%;
      border: 1px solid rgba(148, 163, 184, 0.24);
      background: rgba(255,255,255,0.95);
      color: var(--text);
      border-radius: 14px;
      padding: 12px 14px;
      font: inherit;
      outline: none;
      transition: border-color .2s ease, box-shadow .2s ease, transform .2s ease;
    }}
    input:focus, select:focus {{
      border-color: rgba(0, 82, 217, 0.34);
      box-shadow: 0 0 0 4px rgba(0, 82, 217, 0.08);
    }}
    .list-meta {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      padding: 12px 20px;
      color: var(--muted);
      font-size: 12px;
      border-bottom: 1px solid var(--line);
    }}
    .case-list {{
      max-height: calc(100vh - 290px);
      overflow: auto;
      padding: 10px;
    }}
    .case-item {{
      width: 100%;
      border: 0;
      background: transparent;
      text-align: left;
      border-radius: 18px;
      padding: 14px;
      cursor: pointer;
      transition: transform .22s ease, background .22s ease, box-shadow .22s ease;
      margin-bottom: 10px;
    }}
    .case-item:hover {{ background: rgba(59,130,246,0.07); transform: translateX(3px); }}
    .case-item.active {{
      background: linear-gradient(135deg, rgba(0,82,217,0.12), rgba(59,130,246,0.05));
      box-shadow: inset 3px 0 0 var(--blue);
    }}
    .case-top {{
      display: flex;
      justify-content: space-between;
      gap: 10px;
      align-items: center;
      margin-bottom: 10px;
    }}
    .case-id {{
      font-size: 14px;
      font-weight: 800;
      color: var(--text);
      word-break: break-all;
    }}
    .case-summary {{
      color: var(--muted);
      font-size: 12px;
      line-height: 1.6;
      display: -webkit-box;
      -webkit-line-clamp: 2;
      -webkit-box-orient: vertical;
      overflow: hidden;
    }}
    .case-bottom {{
      display: flex;
      gap: 8px;
      align-items: center;
      flex-wrap: wrap;
      margin-top: 12px;
    }}
    .badge {{
      display: inline-flex;
      align-items: center;
      padding: 5px 10px;
      border-radius: 999px;
      font-size: 12px;
      font-weight: 700;
      background: #eef2ff;
      color: var(--blue);
    }}
    .badge.good {{ background: rgba(5,150,105,0.1); color: var(--good); }}
    .badge.warn {{ background: rgba(217,119,6,0.12); color: var(--warn); }}
    .badge.bad {{ background: rgba(220,38,38,0.10); color: var(--bad); }}
    .detail {{ padding: 22px; min-height: calc(100vh - 200px); }}
    .detail-inner {{
      opacity: 0;
      transform: translateY(12px);
      transition: opacity .35s ease, transform .35s ease;
    }}
    .detail-inner.is-visible {{ opacity: 1; transform: translateY(0); }}
    .detail-head {{
      display: flex;
      justify-content: space-between;
      gap: 18px;
      align-items: flex-start;
      margin-bottom: 18px;
    }}
    .detail-head p {{ margin: 10px 0 0; color: var(--muted); line-height: 1.7; font-size: 14px; }}
    .detail-stats {{ display: flex; gap: 10px; flex-wrap: wrap; justify-content: flex-end; }}
    .stat-chip {{
      padding: 10px 14px;
      border-radius: 16px;
      background: rgba(255,255,255,0.88);
      border: 1px solid var(--line);
      min-width: 110px;
    }}
    .stat-chip .k {{ color: var(--muted); font-size: 12px; margin-bottom: 6px; }}
    .stat-chip .v {{ font-size: 20px; font-weight: 800; letter-spacing: -0.03em; }}
    .module-grid {{ display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 16px; }}
    .module-card {{
      position: relative;
      overflow: hidden;
      border-radius: 22px;
      background: var(--surface-strong);
      border: 1px solid var(--line);
      padding: 20px;
      box-shadow: 0 12px 28px rgba(15, 23, 42, 0.05);
    }}
    .module-card::after {{
      content: "";
      position: absolute;
      inset: 0 auto auto 0;
      width: 100%;
      height: 3px;
      background: linear-gradient(90deg, var(--blue), rgba(59,130,246,0.2));
      opacity: .75;
    }}
    .module-top {{
      display: flex;
      justify-content: space-between;
      align-items: start;
      gap: 12px;
      margin-bottom: 16px;
    }}
    .module-title {{ font-size: 18px; font-weight: 800; letter-spacing: -0.02em; margin: 0; }}
    .module-sub {{ margin-top: 6px; color: var(--muted); font-size: 12px; }}
    .score-box {{ min-width: 88px; text-align: right; }}
    .score-box .score {{ font-size: 28px; font-weight: 900; line-height: 1; letter-spacing: -0.04em; }}
    .score-box .label {{ margin-top: 6px; color: var(--muted); font-size: 12px; }}
    .deduction-list {{ display: grid; gap: 12px; }}
    .deduction-item, .empty-state, .redline-box, .flags-box {{
      border: 1px solid var(--line);
      border-radius: 16px;
      background: #fbfdff;
      padding: 14px 15px;
    }}
    .deduction-item:hover {{ transform: translateY(-2px); box-shadow: 0 12px 24px rgba(15, 23, 42, 0.06); }}
    .deduction-head {{
      display: flex;
      justify-content: space-between;
      gap: 10px;
      align-items: center;
      margin-bottom: 8px;
    }}
    .issue {{ font-size: 14px; font-weight: 700; color: var(--text); }}
    .reason {{ color: var(--muted); font-size: 13px; line-height: 1.7; }}
    .empty-state {{ color: var(--good); background: rgba(5,150,105,0.04); }}
    .empty-state span {{ display: block; color: var(--muted); margin-top: 6px; font-size: 13px; }}
    .redline-box.red {{ background: rgba(220,38,38,0.05); border-color: rgba(220,38,38,0.16); }}
    .redline-box.ok {{ background: rgba(5,150,105,0.04); border-color: rgba(5,150,105,0.14); }}
    .section-title {{ margin: 0 0 12px; font-size: 16px; font-weight: 800; }}
    .note-line {{ color: var(--muted); font-size: 13px; line-height: 1.7; }}
    .placeholder {{ display: grid; place-items: center; min-height: 360px; color: var(--muted); font-size: 14px; }}
    .workspace-sections {{ display: grid; gap: 18px; }}
    .section-block {{
      padding: 22px;
      scroll-margin-top: 120px;
      opacity: 0;
      transform: translateY(24px);
      transition: opacity .55s ease, transform .55s ease;
    }}
    .section-block.is-visible {{
      opacity: 1;
      transform: translateY(0);
    }}
    .section-head {{ display: flex; justify-content: space-between; gap: 16px; align-items: end; margin-bottom: 16px; }}
    .section-grid.two {{ display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 16px; }}
    .section-grid.three {{ display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 16px; }}
    .tool-card {{
      padding: 18px;
      border-radius: 20px;
      background: rgba(255,255,255,0.76);
      border: 1px solid rgba(255,255,255,0.8);
      box-shadow: 0 12px 28px rgba(15, 23, 42, 0.06);
      transition: transform .22s ease, box-shadow .22s ease, background .22s ease;
    }}
    .tool-card:hover {{
      transform: translateY(-2px);
      box-shadow: 0 18px 32px rgba(15, 23, 42, 0.08);
      background: rgba(255,255,255,0.92);
    }}
    .tool-card h3 {{ margin: 0 0 8px; font-size: 17px; }}
    .tool-card p {{ margin: 0 0 14px; color: var(--muted); font-size: 13px; line-height: 1.7; }}
    .form-grid {{ display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }}
    .form-grid label, .standalone {{
      display: flex;
      flex-direction: column;
      gap: 8px;
      color: var(--muted);
      font-size: 13px;
    }}
    .actions {{
      grid-column: 1 / -1;
      display: flex;
      gap: 10px;
      flex-wrap: wrap;
      margin-top: 4px;
    }}
    button.primary {{
      background: linear-gradient(135deg, var(--blue), var(--blue-2));
      color: white;
      border: 0;
      border-radius: 12px;
      padding: 12px 18px;
      cursor: pointer;
      font-weight: 700;
      transition: transform .18s ease, box-shadow .18s ease;
      box-shadow: 0 12px 24px rgba(0,82,217,0.16);
    }}
    button.primary:hover {{ transform: translateY(-1px); }}
    button.primary.ghost {{
      background: rgba(0,82,217,0.08);
      color: var(--text);
      border: 1px solid rgba(0,82,217,0.18);
      box-shadow: none;
    }}
    .result-box {{
      margin-top: 14px;
      min-height: 120px;
      max-height: 320px;
      overflow: auto;
      padding: 14px;
      background: rgba(248,250,252,0.92);
      border: 1px solid var(--line);
      border-radius: 16px;
      color: #0f172a;
      white-space: pre-wrap;
      word-break: break-word;
      font-size: 12px;
      line-height: 1.65;
    }}
    .result-box.hidden {{ display: none; }}
    .result-box.tall {{ min-height: 380px; }}
    .compass-section {{
      display: grid;
      grid-template-columns: 420px minmax(0, 1fr);
      gap: 18px;
      margin-bottom: 18px;
    }}
    .compass-panel {{ padding: 24px; min-height: 340px; }}
    .compass-wrap {{
      position: relative;
      width: 280px;
      height: 280px;
      margin: 18px auto 0;
      border-radius: 50%;
      background:
        radial-gradient(circle at center, rgba(255,255,255,0.98) 0 34%, transparent 35%),
        conic-gradient(from 180deg, rgba(0,82,217,0.14), rgba(59,130,246,0.10), rgba(15,23,42,0.05), rgba(0,82,217,0.14));
      box-shadow: inset 0 0 0 18px rgba(255,255,255,0.55), 0 20px 40px rgba(15,23,42,0.08);
    }}
    .compass-center {{
      position: absolute;
      inset: 50% auto auto 50%;
      transform: translate(-50%, -50%);
      width: 124px;
      height: 124px;
      border-radius: 50%;
      background: white;
      display: grid;
      place-items: center;
      text-align: center;
      box-shadow: 0 12px 30px rgba(15,23,42,0.10);
    }}
    .compass-center strong {{ display: block; font-size: 28px; line-height: 1; letter-spacing: -0.04em; }}
    .compass-center span {{ color: var(--muted); font-size: 12px; margin-top: 6px; }}
    .compass-node {{
      position: absolute;
      width: 108px;
      padding: 10px 12px;
      border-radius: 16px;
      background: rgba(255,255,255,0.94);
      border: 1px solid var(--line);
      box-shadow: 0 10px 24px rgba(15,23,42,0.06);
      text-align: center;
    }}
    .compass-node strong {{ display: block; font-size: 18px; margin-bottom: 4px; }}
    .compass-node span {{ color: var(--muted); font-size: 12px; line-height: 1.5; }}
    .compass-node.n0 {{ top: -6px; left: 50%; transform: translateX(-50%); }}
    .compass-node.n1 {{ top: 36px; right: -14px; }}
    .compass-node.n2 {{ bottom: 36px; right: -14px; }}
    .compass-node.n3 {{ bottom: -6px; left: 50%; transform: translateX(-50%); }}
    .compass-node.n4 {{ bottom: 36px; left: -14px; }}
    .compass-node.n5 {{ top: 36px; left: -14px; }}
    .bar-grid {{ display: grid; gap: 14px; margin-top: 12px; }}
    .bar-row {{ display: grid; grid-template-columns: 96px minmax(0, 1fr) 60px; gap: 12px; align-items: center; }}
    .bar-track {{ height: 10px; border-radius: 999px; background: rgba(148,163,184,0.15); overflow: hidden; }}
    .bar-fill {{ height: 100%; border-radius: 999px; background: linear-gradient(90deg, var(--blue), var(--blue-2)); width: 0; transition: width .7s ease; }}
    .summary-grid {{ display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 16px; }}
    .readable-box {{ margin-top: 14px; display: grid; gap: 12px; }}
    .readable-card {{ padding: 14px; border-radius: 16px; background: rgba(248,250,252,0.92); border: 1px solid var(--line); }}
    .readable-title {{ display: flex; justify-content: space-between; gap: 10px; align-items: center; margin-bottom: 8px; font-weight: 800; }}
    .kpi-grid {{ display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 12px; }}
    .kpi-card {{ padding: 14px; border-radius: 16px; background: rgba(255,255,255,0.92); border: 1px solid var(--line); }}
    .kpi-card .label {{ color: var(--muted); font-size: 12px; margin-bottom: 8px; }}
    .kpi-card .value {{ font-size: 22px; font-weight: 800; }}
    .timeline {{ margin-top: 14px; display: grid; gap: 12px; }}
    .timeline-step {{ display: grid; grid-template-columns: 36px minmax(0, 1fr); gap: 12px; align-items: start; opacity: .45; transform: translateY(8px); transition: opacity .28s ease, transform .28s ease; }}
    .timeline-step.playing, .timeline-step.done {{ opacity: 1; transform: translateY(0); }}
    .timeline-step.done .timeline-dot, .timeline-step.playing .timeline-dot {{ background: linear-gradient(135deg, var(--blue), var(--blue-2)); color: white; }}
    .timeline-dot {{ width: 36px; height: 36px; border-radius: 50%; display: grid; place-items: center; background: rgba(148,163,184,0.16); color: var(--muted); font-size: 12px; font-weight: 800; }}
    .timeline-body {{ padding: 12px 14px; border-radius: 16px; background: rgba(248,250,252,0.92); border: 1px solid var(--line); }}
    .timeline-body strong {{ display: block; margin-bottom: 6px; }}
    .timeline-body span {{ color: var(--muted); font-size: 12px; word-break: break-all; }}
    .workflow-map {{ display: grid; gap: 16px; margin-top: 8px; }}
    .workflow-group h3 {{ margin: 0 0 10px; font-size: 16px; }}
    .workflow-lane {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 12px; }}
    .workflow-card {{
      padding: 14px;
      border-radius: 14px;
      border: 1px solid var(--line);
      background: rgba(255,255,255,0.92);
    }}
    .workflow-card-title {{ font-weight: 700; margin-bottom: 8px; }}
    .workflow-card-desc {{ color: var(--muted); font-size: 13px; line-height: 1.6; }}
    .file-list {{ margin-top: 16px; display: grid; gap: 10px; }}
    .file-item {{
      padding: 14px;
      border-radius: 14px;
      background: rgba(255,255,255,0.92);
      border: 1px solid var(--line);
    }}
    .file-path {{ font-size: 12px; color: var(--muted); margin-top: 4px; word-break: break-all; }}
    .inline-tools {{ display: flex; gap: 10px; flex-wrap: wrap; margin-bottom: 12px; }}
    .tool-meta {{
      display: flex;
      justify-content: space-between;
      gap: 10px;
      align-items: center;
      flex-wrap: wrap;
      margin-bottom: 12px;
    }}
    .status-pill {{
      display: inline-flex;
      align-items: center;
      gap: 8px;
      min-height: 32px;
      padding: 0 12px;
      border-radius: 999px;
      font-size: 12px;
      font-weight: 700;
      border: 1px solid transparent;
    }}
    .status-pill.idle {{
      color: var(--muted);
      background: rgba(148, 163, 184, 0.10);
      border-color: rgba(148, 163, 184, 0.18);
    }}
    .status-pill.loading {{
      color: var(--blue);
      background: rgba(0, 82, 217, 0.08);
      border-color: rgba(0, 82, 217, 0.16);
    }}
    .status-pill.success {{
      color: var(--good);
      background: rgba(5,150,105,0.08);
      border-color: rgba(5,150,105,0.16);
    }}
    .status-pill.error {{
      color: var(--bad);
      background: rgba(220,38,38,0.08);
      border-color: rgba(220,38,38,0.16);
    }}
    .result-link {{
      color: var(--blue);
      text-decoration: none;
      font-size: 12px;
      font-weight: 700;
    }}
    .result-link.hidden {{ display: none; }}
    @keyframes flyInUp {{
      from {{ opacity: 0; transform: translateY(18px); }}
      to {{ opacity: 1; transform: translateY(0); }}
    }}
    @media (max-width: 1180px) {{
      .compass-section, .summary-grid, .kpi-grid {{ grid-template-columns: 1fr; }}
      .status-strip {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }}
      .metrics {{ grid-template-columns: repeat(3, minmax(0, 1fr)); }}
      .layout {{ grid-template-columns: 1fr; }}
      .sidebar {{ position: static; }}
      .case-list {{ max-height: 420px; }}
      .module-grid, .section-grid.two, .section-grid.three, .form-grid {{ grid-template-columns: 1fr; }}
      .hero {{ position: static; }}
      .rail-nav {{ display: none; }}
    }}
    @media (max-width: 720px) {{
      .shell {{ padding: 16px; }}
      .hero {{ padding: 20px; flex-direction: column; align-items: start; }}
      .metrics {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }}
      .status-strip {{ grid-template-columns: 1fr; }}
      .detail-head, .section-head {{ flex-direction: column; align-items: start; }}
      .detail-stats {{ justify-content: flex-start; }}
      .toolbar {{ grid-template-columns: 1fr; }}
    }}
  </style>
</head>
<body>
  <div class="shell">
    <div class="hero">
      <div>
        <h1>育商外呼评测工作台</h1>
        <p>基于真实评测数据，统一完成结果浏览、数据预处理、四模块机评、人机一致率分析、图表看板和完整 Agent 运行。</p>
        <div class="hero-actions">
          <a class="hero-link primary" href="#workflow">进入工作台</a>
        </div>
      </div>
      <div class="hero-side">
        <div class="hero-tag">Production Ready</div>
        <div class="hero-path">真实数据在线运行 · 结果图表化展示</div>
      </div>
    </div>

    <div class="quick-nav">
      <a href="#browser">结果浏览</a>
      <a href="#workflow">全链路总览</a>
      <a href="#prepare-tools">数据预处理</a>
      <a href="#evaluate-tools">规则机评</a>
      <a href="#rereview-tools">再评测</a>
      <a href="#platform-tools">平台资产</a>
      <a href="#files-tools">文件浏览</a>
    </div>

    <div class="status-strip">
      <div class="status-card"><strong>结果浏览</strong><span>支持逐条点击样本，展示红线、触达、效果、话术和全部扣分原因。</span></div>
      <div class="status-card"><strong>流程协同</strong><span>预处理、机评、再评测、看板、平台资产与完整 Agent 在同一页面协同运行。</span></div>
      <div class="status-card"><strong>真实运行</strong><span>所有按钮直接调用真实接口，返回真实产物与可视化摘要，而不是演示占位内容。</span></div>
      <div class="status-card"><strong>结构化输出</strong><span>后续同格式 Excel 可持续接入，并统一沉淀为 A-K 业务表与标准化评测结果。</span></div>
    </div>

    <div class="compass-section">
      <section class="panel compass-panel">
        <div class="section-head">
          <div>
            <h2>结果总览罗盘</h2>
            <p>基于真实机评结果和再评测摘要自动生成，作为首页视觉中心。</p>
          </div>
        </div>
        <div id="compass-root" class="compass-wrap"></div>
      </section>
      <section class="panel compass-panel">
        <div class="section-head">
          <div>
            <h2>总览图表</h2>
            <p>展示模块均分、主要扣分点和一致率，适合直接汇报展示。</p>
          </div>
        </div>
        <div id="overview-chart" class="bar-grid"></div>
        <div id="overview-top-issues" class="readable-box"></div>
      </section>
    </div>

    <div id="metrics" class="metrics"></div>

    <div class="rail-nav" id="rail-nav">
      <a class="rail-dot active" href="#browser" title="结果浏览"></a>
      <a class="rail-dot" href="#workflow" title="全链路总览"></a>
      <a class="rail-dot" href="#prepare-tools" title="数据预处理"></a>
      <a class="rail-dot" href="#evaluate-tools" title="规则机评"></a>
      <a class="rail-dot" href="#rereview-tools" title="再评测"></a>
      <a class="rail-dot" href="#platform-tools" title="平台资产"></a>
      <a class="rail-dot" href="#files-tools" title="文件浏览"></a>
    </div>

    <div id="browser" class="layout">
      <aside class="panel sidebar">
        <div class="sidebar-head">
          <h2>评测样本</h2>
          <p>支持按任务 ID、等级和扣分关键词检索。点击任一条样本后，右侧同步展示完整模块结果。</p>
          <div class="toolbar">
            <input id="search-input" placeholder="搜索任务ID / 问题 / 原因" />
            <select id="level-filter">
              <option value="">全部等级</option>
              <option value="优质">优质</option>
              <option value="合格">合格</option>
              <option value="不合格">不合格</option>
            </select>
          </div>
        </div>
        <div class="list-meta">
          <span id="list-count">加载中...</span>
          <span>点击查看详情</span>
        </div>
        <div id="case-list" class="case-list"></div>
      </aside>

      <main class="panel detail">
        <div id="detail-root" class="detail-inner">
          <div class="placeholder">正在加载评测结果...</div>
        </div>
      </main>
    </div>

    <div class="workspace-sections">
      <section id="workflow" class="panel section-block">
        <div class="section-head">
          <div>
            <h2>全链路总览</h2>
            <p>统一查看完整流程编排，并直接运行从数据到结果的全链路任务。</p>
          </div>
        </div>
        <div class="section-grid two">
          <div class="tool-card">
            <h3>全链路操作台</h3>
            <p>覆盖线上体验、数据生产、样本池、标注规则、机评任务、人工精标、人机 Diff、自迭代等环节。</p>
            <div id="workflow-map" class="workflow-map"></div>
          </div>
          <div class="tool-card">
            <h3>完整 Agent</h3>
            <p>从 DataPage 原始表到标注模板、规则机评、人机 Diff、图表看板和平台资产，可直接触发全链路运行。</p>
            <div class="tool-meta">
              <span id="agent-status" class="status-pill idle">待执行</span>
              <a id="agent-link" class="result-link hidden" href="#" target="_blank">打开结果</a>
            </div>
            <form id="agent-form" class="form-grid" method="post" action="/web/run-agent" target="_blank">
              <label>原始数据路径<input name="cases_path" /></label>
              <label>人工标注路径<input name="feedback_path" /></label>
              <label>规则文件路径<input name="standards_path" /></label>
              <label>输出目录<input name="output_dir" /></label>
              <label>Session目录<input name="session_root" /></label>
              <label>样本量<input name="sample_size" type="number" value="50" /></label>
              <input type="hidden" name="seed" value="7" />
              <div class="actions">
                <button type="submit" class="primary">运行完整 Agent</button>
                <button id="refresh-defaults" type="button" class="primary ghost">刷新默认路径</button>
              </div>
            </form>
            <pre id="agent-result" class="result-box"></pre>
            <div id="agent-readable" class="readable-box"></div>
            <div id="agent-timeline" class="timeline"></div>
          </div>
        </div>
      </section>

      <section id="prepare-tools" class="panel section-block">
        <div class="section-head">
          <div>
            <h2>数据预处理</h2>
            <p>把原始 Excel 转换为业务评测表和标注模板，供后续链路直接复用。</p>
          </div>
        </div>
        <div class="section-grid two">
          <div class="tool-card">
            <h3>生成结构化样本</h3>
            <p>把原始 DataPage 处理为结构化 JSONL，供后续链路复用。</p>
            <div class="tool-meta">
              <span id="prepare-status" class="status-pill idle">待执行</span>
              <a id="prepare-link" class="result-link hidden" href="#" target="_blank">打开输出</a>
            </div>
            <form id="prepare-form" class="form-grid" method="post" action="/web/prepare" target="_blank">
              <label>原始数据路径<input name="input_path" /></label>
              <label>输出 Excel 路径<input name="output_path" /></label>
              <input type="hidden" name="fast_mode" value="true" />
              <div class="actions">
                <button type="submit" class="primary">执行预处理</button>
              </div>
            </form>
            <pre id="prepare-result" class="result-box"></pre>
            <div id="prepare-readable" class="readable-box"></div>
          </div>
          <div class="tool-card">
            <h3>导出标注模板</h3>
            <p>导出外呼实验评测 Excel 模板，继续兼容人工精标与复核流程。</p>
            <div class="tool-meta">
              <span id="annotation-status" class="status-pill idle">待执行</span>
              <a id="annotation-link" class="result-link hidden" href="#" target="_blank">查看输出路径</a>
            </div>
            <form id="annotation-form" class="form-grid" method="post" action="/web/export-annotation" target="_blank">
              <label>原始数据路径<input name="input_path" /></label>
              <label>输出 Excel 路径<input name="output_path" /></label>
              <input type="hidden" name="fast_mode" value="true" />
              <div class="actions">
                <button type="submit" class="primary">导出标注模板</button>
              </div>
            </form>
            <pre id="annotation-result" class="result-box"></pre>
            <div id="annotation-readable" class="readable-box"></div>
          </div>
        </div>
      </section>

      <section id="evaluate-tools" class="panel section-block">
        <div class="section-head">
          <div>
            <h2>规则机评</h2>
            <p>执行红线、触达、效果、话术四模块机评；执行完成后，左侧样本浏览区会自动刷新到最新结果。</p>
          </div>
        </div>
        <div class="section-grid two">
          <div class="tool-card">
            <h3>执行四模块机评</h3>
            <div class="tool-meta">
              <span id="evaluate-status" class="status-pill idle">待执行</span>
              <a id="evaluate-link" class="result-link hidden" href="#" target="_blank">打开结果 JSON</a>
            </div>
            <form id="evaluate-form" class="form-grid" method="post" action="/web/evaluate" target="_blank">
              <label>原始数据路径<input name="input_path" /></label>
              <label>结果 JSON 路径<input name="output_path" /></label>
              <input type="hidden" name="fast_mode" value="true" />
              <div class="actions">
                <button type="submit" class="primary">执行机评</button>
              </div>
            </form>
            <pre id="evaluate-result" class="result-box"></pre>
            <div id="evaluate-readable" class="readable-box"></div>
          </div>
          <div class="tool-card">
            <h3>最近产物预览</h3>
            <p>可直接读取任意 JSON 产物，方便快速检查结果。</p>
            <div class="tool-meta">
              <span id="json-preview-status" class="status-pill idle">待读取</span>
            </div>
            <label class="standalone">JSON 文件路径<input id="json-preview-path" /></label>
            <div class="inline-tools">
              <button id="preview-json" class="primary ghost" type="button">读取 JSON</button>
            </div>
            <pre id="json-preview" class="result-box tall"></pre>
            <div id="json-readable" class="readable-box"></div>
          </div>
        </div>
      </section>

      <section id="rereview-tools" class="panel section-block">
        <div class="section-head">
          <div>
            <h2>再评测与看板</h2>
            <p>保留人机一致率、Diff 和看板生成能力。</p>
          </div>
        </div>
        <div class="section-grid two">
          <div class="tool-card">
            <h3>人机一致率 / Diff</h3>
            <div class="tool-meta">
              <span id="rereview-status" class="status-pill idle">待执行</span>
              <a id="rereview-link" class="result-link hidden" href="#" target="_blank">打开报告</a>
            </div>
            <form id="rereview-form" class="form-grid" method="post" action="/web/rereview" target="_blank">
              <label>机评结果路径<input name="machine_results_path" /></label>
              <label>人工标注路径<input name="human_labels_path" /></label>
              <label>输出报告路径<input name="output_path" /></label>
              <div class="actions">
                <button type="submit" class="primary">生成再评测报告</button>
              </div>
            </form>
            <pre id="rereview-result" class="result-box"></pre>
            <div id="rereview-readable" class="readable-box"></div>
          </div>
          <div class="tool-card">
            <h3>再评测看板</h3>
            <div class="tool-meta">
              <span id="dashboard-status" class="status-pill idle">待执行</span>
              <a id="dashboard-link" class="result-link hidden" href="#" target="_blank">打开 HTML 看板</a>
            </div>
            <form id="dashboard-form" class="form-grid" method="post" action="/web/dashboard" target="_blank">
              <label>再评测报告路径<input name="rereview_report_path" /></label>
              <label>看板数据 JSON 路径<input name="output_json_path" /></label>
              <label>看板 HTML 路径<input name="output_html_path" /></label>
              <label>Workflow 报告路径<input name="workflow_report_path" /></label>
              <div class="actions">
                <button type="submit" class="primary">生成看板</button>
              </div>
            </form>
            <pre id="dashboard-result" class="result-box"></pre>
            <div id="dashboard-readable" class="readable-box"></div>
          </div>
        </div>
      </section>

      <section id="platform-tools" class="panel section-block">
        <div class="section-head">
          <div>
            <h2>平台资产</h2>
            <p>保留 Agent / Skill / Tool 配置导出能力。</p>
          </div>
        </div>
        <div class="section-grid two">
          <div class="tool-card">
            <h3>平台资产导出</h3>
            <div class="tool-meta">
              <span id="bundle-status" class="status-pill idle">待执行</span>
              <a id="bundle-link" class="result-link hidden" href="#" target="_blank">打开输出 JSON</a>
            </div>
            <form id="bundle-form" class="form-grid" method="post" action="/web/platform-bundle" target="_blank">
              <label>输出 JSON 路径<input name="output_path" /></label>
              <div class="actions">
                <button type="submit" class="primary">导出平台资产</button>
              </div>
            </form>
            <pre id="bundle-result" class="result-box"></pre>
          </div>
          <div class="tool-card">
            <h3>平台落地建议</h3>
            <p>继续保留老页面里的平台化思路，方便后续接 AI 小二管理平台。</p>
            <div class="deduction-list">
              <div class="deduction-item"><div class="issue">Agent 编排层</div><div class="reason">把育商外呼评测 Agent 作为总编排层，统一接入预处理、机评、再评测和平台资产输出。</div></div>
              <div class="deduction-item"><div class="issue">Skill 拆分</div><div class="reason">把红线、触达、效果、话术拆成独立 Skill，便于后续规则改版时单独迭代。</div></div>
              <div class="deduction-item"><div class="issue">闭环沉淀</div><div class="reason">继续保留再评测、Diff 和样本沉淀能力，作为迭代验证入口。</div></div>
            </div>
          </div>
        </div>
      </section>

      <section id="files-tools" class="panel section-block">
        <div class="section-head">
          <div>
            <h2>文件浏览</h2>
            <p>保留原来的目录读取和文件结果快速检查能力。</p>
          </div>
        </div>
        <div class="section-grid two">
          <div class="tool-card">
            <h3>读取目录</h3>
            <div class="tool-meta">
              <span id="files-status" class="status-pill idle">待读取</span>
            </div>
            <label class="standalone">目录路径<input id="files-base-dir" /></label>
            <div class="inline-tools">
              <button id="load-files" class="primary ghost" type="button">读取目录</button>
            </div>
            <div id="file-list" class="file-list"></div>
          </div>
          <div class="tool-card">
            <h3>运行配置</h3>
            <div class="deduction-list">
              <div class="deduction-item"><div class="issue">默认原始目录</div><div id="default-raw-dir" class="reason">-</div></div>
              <div class="deduction-item"><div class="issue">默认输出目录</div><div id="default-output-dir" class="reason">-</div></div>
              <div class="deduction-item"><div class="issue">建议原始表</div><div id="default-cases-path" class="reason">-</div></div>
            </div>
          </div>
        </div>
      </section>
    </div>
  </div>

  <script>
    const defaultsData = {defaults_json};
    const initialResultsPath = {json.dumps(results_path, ensure_ascii=False)};
    const defaultRereviewPath = {json.dumps(_default_rereview_path(), ensure_ascii=False)};
    const metricsEl = document.getElementById('metrics');
    const caseListEl = document.getElementById('case-list');
    const detailRootEl = document.getElementById('detail-root');
    const listCountEl = document.getElementById('list-count');
    const searchInputEl = document.getElementById('search-input');
    const levelFilterEl = document.getElementById('level-filter');
    let allResults = [];
    let filteredResults = [];
    let activeId = '';
    let currentResultsPath = initialResultsPath;
    let latestMetrics = {{}};
    let agentDemoTimer = null;

    function escapeHtml(value) {{
      return String(value || '')
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
    }}

    async function requestJson(url, options = {{}}) {{
      const response = await fetch(url, {{
        headers: {{ 'Content-Type': 'application/json' }},
        ...options,
      }});
      if (!response.ok) {{
        const text = await response.text();
        throw new Error(text || `Request failed: ${{response.status}}`);
      }}
      return response.json();
    }}

    function setResult(id, payload) {{
      const node = document.getElementById(id);
      if (!node) return;
      node.textContent = typeof payload === 'string' ? payload : JSON.stringify(payload, null, 2);
    }}

    function setStatus(id, type, text) {{
      const node = document.getElementById(id);
      if (!node) return;
      node.className = `status-pill ${{type}}`;
      node.textContent = text;
    }}

    function fileUrl(path) {{
      return `/file?path=${{encodeURIComponent(path)}}`;
    }}

    function setResultLink(id, path, label) {{
      const node = document.getElementById(id);
      if (!node) return;
      if (!path) {{
        node.href = '#';
        node.classList.add('hidden');
        return;
      }}
      node.href = fileUrl(path);
      node.textContent = label;
      node.classList.remove('hidden');
    }}

    function setDirectLink(id, url, label) {{
      const node = document.getElementById(id);
      if (!node) return;
      if (!url) {{
        node.href = '#';
        node.classList.add('hidden');
        return;
      }}
      node.href = url;
      node.textContent = label;
      node.classList.remove('hidden');
    }}

    function showError(id, error) {{
      setResult(id, `发生错误:\\n${{error instanceof Error ? error.message : String(error)}}`);
    }}

    function levelClass(level) {{
      if (level === '优质') return 'good';
      if (level === '合格') return 'warn';
      return 'bad';
    }}

    function scoreClass(score) {{
      if (score >= 8) return 'good';
      if (score >= 5) return 'warn';
      return 'bad';
    }}

    function toSearchableText(item) {{
      const parts = [item.call_id, item.level, item.summary];
      ['触达', '效果', '话术'].forEach((moduleName) => {{
        const module = item[moduleName] || {{}};
        (module.deductions || []).forEach((deduction) => {{
          parts.push(deduction['一级问题'] || '');
          parts.push(deduction['二级问题'] || '');
          parts.push(deduction.reason || '');
        }});
      }});
      return parts.join(' ').toLowerCase();
    }}

    function buildMetric(label, value, index) {{
      const card = document.createElement('div');
      card.className = 'metric';
      card.style.transitionDelay = `${{index * 60}}ms`;
      card.innerHTML = `<div class="metric-label">${{escapeHtml(label)}}</div><div class="metric-value">${{escapeHtml(value)}}</div>`;
      metricsEl.appendChild(card);
      requestAnimationFrame(() => card.classList.add('is-visible'));
    }}

    function renderMetrics(metrics) {{
      metricsEl.innerHTML = '';
      buildMetric('评测总量', metrics.count, 0);
      buildMetric('平均分', metrics.average_score, 1);
      buildMetric('红线命中', metrics.red_line_count, 2);
      buildMetric('优质', (metrics.level_counts || {{}})['优质'] || 0, 3);
      buildMetric('合格', (metrics.level_counts || {{}})['合格'] || 0, 4);
      buildMetric('不合格', (metrics.level_counts || {{}})['不合格'] || 0, 5);
    }}

    function renderBarGrid(rootId, bars) {{
      const root = document.getElementById(rootId);
      if (!root) return;
      root.innerHTML = (bars || []).map((item) => `
        <div class="bar-row">
          <div>${{escapeHtml(item.label)}}</div>
          <div class="bar-track"><div class="bar-fill" style="width:${{Math.max(0, Math.min(100, Number(item.value || 0)))}}%"></div></div>
          <div>${{escapeHtml(item.value)}}%</div>
        </div>
      `).join('');
    }}

    function renderCompass(metrics, rereviewSummary = {{}}) {{
      const total = Math.max(1, Number(metrics.count || 0));
      const levelCounts = metrics.level_counts || {{}};
      const items = [
        {{ label: '优质占比', value: (((levelCounts['优质'] || 0) / total) * 100).toFixed(1) }},
        {{ label: '合格占比', value: (((levelCounts['合格'] || 0) / total) * 100).toFixed(1) }},
        {{ label: '不合格占比', value: (((levelCounts['不合格'] || 0) / total) * 100).toFixed(1) }},
        {{ label: '红线率', value: ((Number(metrics.red_line_rate || 0)) * 100).toFixed(1) }},
        {{ label: '等级一致率', value: ((Number(rereviewSummary.level_match_rate || 0)) * 100).toFixed(1) }},
        {{ label: '总分一致率', value: ((Number(rereviewSummary.total_score_exact_match_rate || 0)) * 100).toFixed(1) }},
      ];
      const root = document.getElementById('compass-root');
      if (!root) return;
      root.innerHTML = `
        <div class="compass-center">
          <div>
            <strong>${{escapeHtml(metrics.average_score || 0)}}</strong>
            <span>${{escapeHtml(metrics.count || 0)}} 条真实样本</span>
          </div>
        </div>
        ${{items.map((item, index) => `<div class="compass-node n${{index}}"><strong>${{escapeHtml(item.value)}}%</strong><span>${{escapeHtml(item.label)}}</span></div>`).join('')}}
      `;
      renderBarGrid('overview-chart', [
        {{ label: '触达均分', value: Number(((metrics.module_average_scores || {{}})['触达'] || 0) * 10).toFixed(1) }},
        {{ label: '效果均分', value: Number(((metrics.module_average_scores || {{}})['效果'] || 0) * 10).toFixed(1) }},
        {{ label: '话术均分', value: Number(((metrics.module_average_scores || {{}})['话术'] || 0) * 10).toFixed(1) }},
        {{ label: '等级一致率', value: Number(((Number(rereviewSummary.level_match_rate || 0)) * 100).toFixed(1)) }},
        {{ label: '总分一致率', value: Number(((Number(rereviewSummary.total_score_exact_match_rate || 0)) * 100).toFixed(1)) }},
      ]);
      const issuesRoot = document.getElementById('overview-top-issues');
      if (issuesRoot) {{
        const issues = metrics.top_deductions || [];
        issuesRoot.innerHTML = issues.length
          ? issues.map((item) => `<div class="readable-card"><div class="readable-title"><span>${{escapeHtml(item.issue)}}</span><span class="badge bad">${{escapeHtml(item.count)}}次</span></div><div class="reason">当前真实样本中最常出现的扣分问题之一，适合优先做规则优化或话术改造。</div></div>`).join('')
          : '<div class="readable-card">暂时没有扣分热点。</div>';
      }}
    }}

    function renderAnnotationPreview(rootId, preview) {{
      const root = document.getElementById(rootId);
      if (!root) return;
      const rows = (preview && preview.preview_rows) || [];
      root.innerHTML = `
        <div class="kpi-grid">
          <div class="kpi-card"><div class="label">预处理样本量</div><div class="value">${{escapeHtml(preview.row_count || 0)}}</div></div>
          <div class="kpi-card"><div class="label">输出格式</div><div class="value">Excel</div></div>
          <div class="kpi-card"><div class="label">目标列</div><div class="value">A-K</div></div>
        </div>
        ${{rows.slice(0, 2).map((row, idx) => `<div class="readable-card"><div class="readable-title"><span>示例样本 ${{idx + 1}}</span><span class="badge">${{escapeHtml(row['任务ID（数据源：D列）'] || '')}}</span></div><div class="reason">A 通话时间：${{escapeHtml(row['通话时间（数据源：K列）'] || '')}}；F 商家分型：${{escapeHtml(row['商家分型（货架、直播）'] || '')}}；I 触达轮次：${{escapeHtml(row['触达轮次（数据源：J列）'] || '')}}</div></div>`).join('')}}
      `;
    }}

    function renderEvaluateReadable(readable) {{
      const root = document.getElementById('evaluate-readable');
      if (!root) return;
      const cards = (readable && readable.cards) || [];
      root.innerHTML = cards.slice(0, 6).map((card) => `
        <div class="readable-card">
          <div class="readable-title">
            <span>${{escapeHtml(card.call_id || '')}}</span>
            <span class="badge ${{levelClass(card.level)}}">${{escapeHtml(card.level || '')}} / ${{escapeHtml(card.total_score || 0)}}</span>
          </div>
          <div class="reason">${{escapeHtml(card.summary || '暂无总结')}}</div>
          <div class="bar-grid">
            ${{(card.modules || []).map((module) => `<div class="bar-row"><div>${{escapeHtml(module.name)}}</div><div class="bar-track"><div class="bar-fill" style="width:${{Math.max(0, Math.min(100, Number(module.score || 0) * 10))}}%"></div></div><div>${{escapeHtml(module.score || 0)}}分</div></div>`).join('')}}
          </div>
        </div>
      `).join('');
    }}

    function renderRereviewReadable(readable) {{
      const root = document.getElementById('rereview-readable');
      if (!root) return;
      const summary = (readable && readable.summary) || {{}};
      const cases = (readable && readable.cases) || [];
      root.innerHTML = `
        <div class="kpi-grid">
          <div class="kpi-card"><div class="label">对齐样本</div><div class="value">${{escapeHtml(summary.matched_sample_count || 0)}}</div></div>
          <div class="kpi-card"><div class="label">等级一致率</div><div class="value">${{escapeHtml((((Number(summary.level_match_rate || 0)) * 100).toFixed(1)))}}%</div></div>
          <div class="kpi-card"><div class="label">总分一致率</div><div class="value">${{escapeHtml((((Number(summary.total_score_exact_match_rate || 0)) * 100).toFixed(1)))}}%</div></div>
        </div>
        <div id="rereview-bars" class="bar-grid"></div>
        ${{cases.slice(0, 5).map((item) => `<div class="readable-card"><div class="readable-title"><span>${{escapeHtml(item.call_id || '')}}</span><span class="badge warn">差值 ${{escapeHtml(item.delta || 0)}}</span></div><div class="reason">机评：${{escapeHtml(item.machine_level || '')}} / ${{escapeHtml(item.machine_total || 0)}} 分；人评：${{escapeHtml(item.human_level || '')}} / ${{escapeHtml(item.human_total || 0)}} 分。</div></div>`).join('')}}
      `;
      renderBarGrid('rereview-bars', (readable && readable.bars) || []);
    }}

    function renderDashboardReadable(data) {{
      const root = document.getElementById('dashboard-readable');
      if (!root || !data) return;
      const overview = data.overview || data.summary || {{}};
      const rate = data.agreement || data.rates || {{}};
      root.innerHTML = `
        <div class="kpi-grid">
          <div class="kpi-card"><div class="label">看板样本数</div><div class="value">${{escapeHtml(overview.sample_count || overview.count || 0)}}</div></div>
          <div class="kpi-card"><div class="label">等级一致率</div><div class="value">${{escapeHtml(rate.level_match_rate ? (rate.level_match_rate * 100).toFixed(1) : 0)}}%</div></div>
          <div class="kpi-card"><div class="label">总分一致率</div><div class="value">${{escapeHtml(rate.total_score_exact_match_rate ? (rate.total_score_exact_match_rate * 100).toFixed(1) : 0)}}%</div></div>
        </div>
        <div id="dashboard-bars" class="bar-grid"></div>
      `;
      renderBarGrid('dashboard-bars', [
        {{ label: '等级一致率', value: Number(rate.level_match_rate ? (rate.level_match_rate * 100).toFixed(1) : 0) }},
        {{ label: '总分一致率', value: Number(rate.total_score_exact_match_rate ? (rate.total_score_exact_match_rate * 100).toFixed(1) : 0) }},
      ]);
    }}

    function renderJsonReadable(data) {{
      const root = document.getElementById('json-readable');
      if (!root) return;
      if (Array.isArray(data) && data.length && data[0].call_id) {{
        root.innerHTML = `<div class="readable-card"><div class="readable-title"><span>识别为机评结果</span><span class="badge">${{escapeHtml(data.length)}} 条</span></div><div class="reason">已自动按机评结果识别，建议直接查看左侧样本浏览区或执行四模块机评后的易读卡片。</div></div>`;
        return;
      }}
      if (data && data.summary && data.diff_cases) {{
        root.innerHTML = `<div class="readable-card"><div class="readable-title"><span>识别为再评测报告</span><span class="badge">${{escapeHtml(data.summary.matched_sample_count || 0)}} 条</span></div><div class="reason">已自动识别为人机一致率报告，建议查看“再评测与看板”区域的图表化结果。</div></div>`;
        return;
      }}
      root.innerHTML = `<div class="readable-card"><div class="readable-title"><span>通用 JSON 预览</span></div><div class="reason">当前文件未命中特殊结果类型，保留下方原始 JSON 兜底展示。</div></div>`;
    }}

    function renderAgentTimeline(timeline) {{
      const root = document.getElementById('agent-timeline');
      if (!root) return;
      root.innerHTML = (timeline || []).map((item, index) => `
        <div class="timeline-step done" style="transition-delay:${{index * 80}}ms">
          <div class="timeline-dot">${{index + 1}}</div>
          <div class="timeline-body">
            <strong>${{escapeHtml(item.title)}}</strong>
            <span>${{escapeHtml(item.path || '等待生成')}}</span>
          </div>
        </div>
      `).join('');
    }}

    function startAgentTimelineDemo() {{
      const steps = [
        {{ title: '原始表预处理', path: '正在拆解实验商家数据并生成业务字段...' }},
        {{ title: '四模块机评', path: '正在执行红线、触达、效果、话术评测...' }},
        {{ title: '输出标注 Excel', path: '正在生成外呼实验评测业务表...' }},
        {{ title: '人机一致率对比', path: '正在比对人工标注与机评结果...' }},
        {{ title: '生成图表看板', path: '正在整理结果摘要和图表数据...' }},
        {{ title: '平台资产导出', path: '正在沉淀 Agent / Skill / Tool 资产...' }},
      ];
      const root = document.getElementById('agent-timeline');
      if (!root) return;
      let index = 0;
      root.innerHTML = steps.map((item, i) => `
        <div class="timeline-step ${{i === 0 ? 'playing' : ''}}" data-step-index="${{i}}">
          <div class="timeline-dot">${{i + 1}}</div>
          <div class="timeline-body">
            <strong>${{escapeHtml(item.title)}}</strong>
            <span>${{escapeHtml(item.path)}}</span>
          </div>
        </div>
      `).join('');
      if (agentDemoTimer) window.clearInterval(agentDemoTimer);
      agentDemoTimer = window.setInterval(() => {{
        const nodes = Array.from(root.querySelectorAll('.timeline-step'));
        nodes.forEach((node, i) => {{
          node.classList.remove('playing');
          if (i < index) node.classList.add('done');
        }});
        const current = nodes[index % nodes.length];
        if (current) current.classList.add('playing');
        index += 1;
      }}, 650);
    }}

    function renderList() {{
      caseListEl.innerHTML = '';
      listCountEl.textContent = `当前显示 ${{filteredResults.length}} / ${{allResults.length}} 条`;
      if (!filteredResults.length) {{
        caseListEl.innerHTML = '<div class="placeholder" style="min-height:220px;">没有匹配到结果，请调整搜索条件。</div>';
        detailRootEl.innerHTML = '<div class="placeholder">当前筛选条件下没有可展示的样本。</div>';
        return;
      }}
      if (!filteredResults.some((item) => item.call_id === activeId)) {{
        activeId = filteredResults[0].call_id;
      }}
      const fragment = document.createDocumentFragment();
      filteredResults.forEach((item) => {{
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'case-item' + (item.call_id === activeId ? ' active' : '');
        button.innerHTML = `
          <div class="case-top">
            <div class="case-id">${{escapeHtml(item.call_id)}}</div>
            <span class="badge ${{levelClass(item.level)}}">${{escapeHtml(item.level)}}</span>
          </div>
          <div class="case-summary">${{escapeHtml(item.summary || '暂无摘要')}}</div>
          <div class="case-bottom">
            <span class="badge">总分 ${{escapeHtml(item.total_score)}}</span>
            <span class="badge ${{scoreClass((item['触达'] || {{}}).score || 0)}}">触达 ${{escapeHtml((item['触达'] || {{}}).score || 0)}}</span>
            <span class="badge ${{scoreClass((item['效果'] || {{}}).score || 0)}}">效果 ${{escapeHtml((item['效果'] || {{}}).score || 0)}}</span>
            <span class="badge ${{scoreClass((item['话术'] || {{}}).score || 0)}}">话术 ${{escapeHtml((item['话术'] || {{}}).score || 0)}}</span>
          </div>
        `;
        button.addEventListener('click', () => {{
          activeId = item.call_id;
          renderList();
          renderDetail(item);
        }});
        fragment.appendChild(button);
      }});
      caseListEl.appendChild(fragment);
      renderDetail(filteredResults.find((item) => item.call_id === activeId) || filteredResults[0]);
    }}

    function deductionHtml(deduction) {{
      const primary = deduction['一级问题'] || '未归类';
      const secondary = deduction['二级问题'] || '未命名问题';
      const reason = deduction.reason || '暂无原因说明';
      return `
        <div class="deduction-item">
          <div class="deduction-head">
            <div class="issue">${{escapeHtml(primary)}} / ${{escapeHtml(secondary)}}</div>
            <span class="badge bad">${{escapeHtml(deduction.deduction || 0)}}</span>
          </div>
          <div class="reason">${{escapeHtml(reason)}}</div>
        </div>
      `;
    }}

    function moduleCard(name, module) {{
      const score = module && typeof module.score !== 'undefined' ? module.score : 0;
      const confidence = module && typeof module.confidence !== 'undefined' ? module.confidence : '-';
      const deductions = module && Array.isArray(module.deductions) ? module.deductions : [];
      const body = deductions.length
        ? `<div class="deduction-list">${{deductions.map(deductionHtml).join('')}}</div>`
        : `<div class="empty-state">当前模块无扣分<span>这一项没有发现需要扣分的问题。</span></div>`;
      return `
        <section class="module-card">
          <div class="module-top">
            <div>
              <h3 class="module-title">${{escapeHtml(name)}}</h3>
              <div class="module-sub">展示该模块得分、置信度和全部扣分原因</div>
            </div>
            <div class="score-box">
              <div class="score">${{escapeHtml(score)}}</div>
              <div class="label">置信度 ${{escapeHtml(confidence)}}</div>
            </div>
          </div>
          ${{body}}
        </section>
      `;
    }}

    function renderDetail(item) {{
      if (!item) return;
      const redLine = item.red_line || {{}};
      const flags = Array.isArray(item.flags) ? item.flags : [];
      const redLineClass = redLine.triggered ? 'red' : 'ok';
      const redLineText = redLine.triggered ? ((redLine.items || []).join('、') || '命中红线') : '当前未命中红线';
      detailRootEl.classList.remove('is-visible');
      detailRootEl.innerHTML = `
        <div class="detail-head">
          <div>
            <h2>任务ID：${{escapeHtml(item.call_id)}}</h2>
            <p>${{escapeHtml(item.summary || '暂无摘要')}}</p>
          </div>
          <div class="detail-stats">
            <div class="stat-chip"><div class="k">总分</div><div class="v">${{escapeHtml(item.total_score)}}</div></div>
            <div class="stat-chip"><div class="k">等级</div><div class="v">${{escapeHtml(item.level)}}</div></div>
          </div>
        </div>
        <div class="module-grid" style="margin-bottom:16px;">
          <section class="module-card">
            <h3 class="section-title">红线判断</h3>
            <div class="redline-box ${{redLineClass}}">
              <div class="issue">${{escapeHtml(redLineText)}}</div>
              <div class="reason">${{escapeHtml(redLine.reason || (redLine.triggered ? '该样本命中了红线项。' : '未发现红线风险。'))}}</div>
            </div>
          </section>
          <section class="module-card">
            <h3 class="section-title">附加标记</h3>
            <div class="flags-box">
              ${{flags.length ? flags.map((flag) => `<span class="badge warn" style="margin:0 8px 8px 0;">${{escapeHtml(flag)}}</span>`).join('') : '<div class="note-line">当前样本没有额外标记。</div>'}}
            </div>
          </section>
        </div>
        <div class="module-grid">
          ${{moduleCard('触达', item['触达'] || {{}})}}
          ${{moduleCard('效果', item['效果'] || {{}})}}
          ${{moduleCard('话术', item['话术'] || {{}})}}
          <section class="module-card">
            <h3 class="section-title">总览说明</h3>
            <div class="deduction-list">
              <div class="deduction-item">
                <div class="deduction-head"><div class="issue">评测概览</div><span class="badge">${{escapeHtml(item.level)}}</span></div>
                <div class="reason">${{escapeHtml(item.summary || '暂无总结')}}</div>
              </div>
              <div class="deduction-item">
                <div class="deduction-head"><div class="issue">模块分布</div><span class="badge">${{escapeHtml(item.total_score)}}</span></div>
                <div class="reason">触达 ${{escapeHtml((item['触达'] || {{}}).score || 0)}} 分，效果 ${{escapeHtml((item['效果'] || {{}}).score || 0)}} 分，话术 ${{escapeHtml((item['话术'] || {{}}).score || 0)}} 分。</div>
              </div>
            </div>
          </section>
        </div>
      `;
      requestAnimationFrame(() => detailRootEl.classList.add('is-visible'));
    }}

    function applyFilters() {{
      const keyword = (searchInputEl.value || '').trim().toLowerCase();
      const level = levelFilterEl.value || '';
      filteredResults = allResults.filter((item) => {{
        if (level && item.level !== level) return false;
        if (!keyword) return true;
        return toSearchableText(item).includes(keyword);
      }});
      renderList();
    }}

    async function loadResults(path) {{
      currentResultsPath = path;
      const payload = await requestJson(`/api/evaluation-results?path=${{encodeURIComponent(path)}}`);
      allResults = Array.isArray(payload.results) ? payload.results : [];
      filteredResults = allResults.slice();
      activeId = allResults.length ? allResults[0].call_id : '';
      latestMetrics = payload.metrics || {{}};
      renderMetrics(latestMetrics);
      const rereviewInput = document.querySelector('#rereview-form [name="output_path"]');
      const rereviewPath = (rereviewInput && rereviewInput.value) || defaultRereviewPath;
      try {{
        const rereviewPayload = await requestJson(`/api/read-json?path=${{encodeURIComponent(rereviewPath)}}`);
        const rereviewData = rereviewPayload.data || {{}};
        renderCompass(latestMetrics, rereviewData.summary || {{}});
        if (rereviewData.summary) {{
          renderRereviewReadable({{
            summary: rereviewData.summary,
            bars: [
              {{ label: '总分一致率', value: Number(((Number(rereviewData.summary.total_score_exact_match_rate || 0)) * 100).toFixed(1)) }},
              {{ label: '等级一致率', value: Number(((Number(rereviewData.summary.level_match_rate || 0)) * 100).toFixed(1)) }},
              {{ label: '触达一致率', value: Number(((Number((rereviewData.summary.module_match_rate || {{}})['触达'] || 0)) * 100).toFixed(1)) }},
              {{ label: '效果一致率', value: Number(((Number((rereviewData.summary.module_match_rate || {{}})['效果'] || 0)) * 100).toFixed(1)) }},
              {{ label: '话术一致率', value: Number(((Number((rereviewData.summary.module_match_rate || {{}})['话术'] || 0)) * 100).toFixed(1)) }},
            ],
            cases: (rereviewData.diff_cases || []).slice(0, 5).map((item) => ({{
              call_id: item.call_id,
              delta: item.diff && item.diff.total_score_delta,
              machine_level: item.machine && item.machine.level,
              human_level: item.human && item.human.level,
              machine_total: item.machine && item.machine.total_score,
              human_total: item.human && item.human.total_score,
            }})),
          }});
        }}
      }} catch (_) {{
        renderCompass(latestMetrics, {{}});
      }}
      renderList();
    }}

    function fillForm(selector, values) {{
      const form = document.querySelector(selector);
      if (!form || !values) return;
      Object.entries(values).forEach(([key, value]) => {{
        const input = form.querySelector(`[name="${{key}}"]`);
        if (input && value !== undefined && value !== null) input.value = value;
      }});
    }}

    function renderWorkflow(workflow) {{
      const container = document.getElementById('workflow-map');
      if (!container) return;
      container.innerHTML = '';
      (workflow.groups || []).forEach((group) => {{
        const section = document.createElement('div');
        section.className = 'workflow-group';
        section.innerHTML = `<h3>${{escapeHtml(group.title)}}</h3>`;
        const lane = document.createElement('div');
        lane.className = 'workflow-lane';
        (group.stages || []).forEach((stage) => {{
          const card = document.createElement('div');
          card.className = 'workflow-card';
          card.innerHTML = `<div class="workflow-card-title">${{escapeHtml(stage.name)}}</div><div class="workflow-card-desc">${{escapeHtml(stage.description)}}</div>`;
          lane.appendChild(card);
        }});
        section.appendChild(lane);
        container.appendChild(section);
      }});
    }}

    async function loadWorkflow() {{
      const workflow = await requestJson('/api/workflow-map');
      renderWorkflow(workflow);
    }}

    function loadDefaults() {{
      const defaults = defaultsData;
      document.getElementById('default-raw-dir').textContent = defaults.raw_dir;
      document.getElementById('default-output-dir').textContent = defaults.output_dir;
      document.getElementById('default-cases-path').textContent = defaults.suggestions.cases_path;
      document.getElementById('files-base-dir').value = defaults.raw_dir;
      document.getElementById('json-preview-path').value = `${{defaults.output_dir}}/full_agent_run2/rule_evaluations.json`;
      fillForm('#agent-form', {{
        cases_path: defaults.suggestions.cases_path,
        feedback_path: defaults.suggestions.feedback_path,
        standards_path: defaults.suggestions.standards_path,
        output_dir: `${{defaults.output_dir}}/platform_run`,
        session_root: '.agent_sessions',
        sample_size: 50,
      }});
      fillForm('#prepare-form', {{
        input_path: defaults.suggestions.cases_path,
        output_path: `${{defaults.output_dir}}/外呼实验评测_预处理.xlsx`,
      }});
      fillForm('#annotation-form', {{
        input_path: defaults.suggestions.cases_path,
        output_path: `${{defaults.output_dir}}/外呼实验评测_自动生成.xlsx`,
      }});
      fillForm('#evaluate-form', {{
        input_path: defaults.suggestions.cases_path,
        output_path: `${{defaults.output_dir}}/rule_evaluations.json`,
      }});
      fillForm('#rereview-form', {{
        machine_results_path: initialResultsPath,
        human_labels_path: defaults.suggestions.feedback_path,
        output_path: defaultRereviewPath,
      }});
      fillForm('#dashboard-form', {{
        rereview_report_path: defaultRereviewPath,
        output_json_path: `${{defaults.output_dir}}/dashboard_data.json`,
        output_html_path: `${{defaults.output_dir}}/dashboard.html`,
        workflow_report_path: `${{defaults.output_dir}}/platform_run/workflow_report.json`,
      }});
      fillForm('#bundle-form', {{
        output_path: `${{defaults.output_dir}}/platform_bundle.json`,
      }});
      setDirectLink('dashboard-link', '', '');
      setResultLink('prepare-link', '', '');
      setResultLink('annotation-link', '', '');
      setResultLink('evaluate-link', '', '');
      setResultLink('rereview-link', '', '');
      setResultLink('bundle-link', '', '');
      setDirectLink('agent-link', '', '');
    }}

    function setupSectionMotion() {{
      const sections = document.querySelectorAll('.section-block');
      const dots = Array.from(document.querySelectorAll('.rail-dot'));
      const observer = new IntersectionObserver((entries) => {{
        entries.forEach((entry) => {{
          if (entry.isIntersecting) {{
            entry.target.classList.add('is-visible');
            const id = entry.target.getAttribute('id');
            dots.forEach((dot) => {{
              const target = dot.getAttribute('href') || '';
              dot.classList.toggle('active', target === `#${{id}}`);
            }});
          }}
        }});
      }}, {{ threshold: 0.28 }});
      sections.forEach((section) => observer.observe(section));
    }}

    async function bindForms() {{
      document.getElementById('refresh-defaults').addEventListener('click', loadDefaults);

      document.getElementById('agent-form').addEventListener('submit', async (event) => {{
        event.preventDefault();
        setStatus('agent-status', 'loading', '运行中');
        startAgentTimelineDemo();
        try {{
          const payload = Object.fromEntries(new FormData(event.target).entries());
          payload.sample_size = Number(payload.sample_size || 50);
          const result = await requestJson('/api/run-agent', {{ method: 'POST', body: JSON.stringify(payload) }});
          setResult('agent-result', result);
          document.getElementById('agent-result').classList.add('hidden');
          document.getElementById('agent-readable').innerHTML = `
            <div class="kpi-grid">
              <div class="kpi-card"><div class="label">Session</div><div class="value">${{escapeHtml(result.session_id || '')}}</div></div>
              <div class="kpi-card"><div class="label">输出目录</div><div class="value">${{escapeHtml((result.output_dir || '').split('/').slice(-1)[0] || '')}}</div></div>
              <div class="kpi-card"><div class="label">错误状态</div><div class="value">${{escapeHtml(result.last_error ? '有' : '无')}}</div></div>
            </div>`;
          if (agentDemoTimer) window.clearInterval(agentDemoTimer);
          renderAgentTimeline(result.timeline || []);
          setStatus('agent-status', 'success', '运行成功');
          setDirectLink('agent-link', result.state && result.state.workflow_report_path ? fileUrl(result.state.workflow_report_path) : '', '打开工作流报告');
        }} catch (error) {{
          showError('agent-result', error);
          document.getElementById('agent-result').classList.remove('hidden');
          if (agentDemoTimer) window.clearInterval(agentDemoTimer);
          setStatus('agent-status', 'error', '运行失败');
        }}
      }});

      document.getElementById('prepare-form').addEventListener('submit', async (event) => {{
        event.preventDefault();
        setStatus('prepare-status', 'loading', '处理中');
        try {{
          const payload = Object.fromEntries(new FormData(event.target).entries());
          const result = await requestJson('/api/prepare', {{ method: 'POST', body: JSON.stringify(payload) }});
          setResult('prepare-result', result);
          document.getElementById('prepare-result').classList.add('hidden');
          renderAnnotationPreview('prepare-readable', result.excel_preview || {{}});
          setStatus('prepare-status', 'success', '处理成功');
          setResultLink('prepare-link', result.output_path, '打开输出 Excel');
        }} catch (error) {{
          showError('prepare-result', error);
          document.getElementById('prepare-result').classList.remove('hidden');
          setStatus('prepare-status', 'error', '处理失败');
        }}
      }});

      document.getElementById('annotation-form').addEventListener('submit', async (event) => {{
        event.preventDefault();
        setStatus('annotation-status', 'loading', '导出中');
        try {{
          const payload = Object.fromEntries(new FormData(event.target).entries());
          const result = await requestJson('/api/export-annotation', {{ method: 'POST', body: JSON.stringify(payload) }});
          setResult('annotation-result', result);
          document.getElementById('annotation-result').classList.add('hidden');
          renderAnnotationPreview('annotation-readable', result.excel_preview || {{}});
          setStatus('annotation-status', 'success', '导出成功');
          setResultLink('annotation-link', result.output_path, '查看输出路径');
        }} catch (error) {{
          showError('annotation-result', error);
          document.getElementById('annotation-result').classList.remove('hidden');
          setStatus('annotation-status', 'error', '导出失败');
        }}
      }});

      document.getElementById('evaluate-form').addEventListener('submit', async (event) => {{
        event.preventDefault();
        setStatus('evaluate-status', 'loading', '评测中');
        try {{
          const payload = Object.fromEntries(new FormData(event.target).entries());
          const result = await requestJson('/api/evaluate', {{ method: 'POST', body: JSON.stringify(payload) }});
          setResult('evaluate-result', result);
          document.getElementById('evaluate-result').classList.add('hidden');
          renderEvaluateReadable(result.readable || {{}});
          if (result.output_path) {{
            await loadResults(result.output_path);
          }}
          setStatus('evaluate-status', 'success', '评测成功');
          setResultLink('evaluate-link', result.output_path, '打开结果 JSON');
        }} catch (error) {{
          showError('evaluate-result', error);
          document.getElementById('evaluate-result').classList.remove('hidden');
          setStatus('evaluate-status', 'error', '评测失败');
        }}
      }});

      document.getElementById('preview-json').addEventListener('click', async () => {{
        setStatus('json-preview-status', 'loading', '读取中');
        try {{
          const path = document.getElementById('json-preview-path').value;
          const result = await requestJson(`/api/read-json?path=${{encodeURIComponent(path)}}`);
          setResult('json-preview', result.data);
          renderJsonReadable(result.data);
          setStatus('json-preview-status', 'success', '读取成功');
        }} catch (error) {{
          showError('json-preview', error);
          setStatus('json-preview-status', 'error', '读取失败');
        }}
      }});

      document.getElementById('rereview-form').addEventListener('submit', async (event) => {{
        event.preventDefault();
        setStatus('rereview-status', 'loading', '生成中');
        try {{
          const payload = Object.fromEntries(new FormData(event.target).entries());
          const result = await requestJson('/api/rereview', {{ method: 'POST', body: JSON.stringify(payload) }});
          setResult('rereview-result', result);
          document.getElementById('rereview-result').classList.add('hidden');
          renderRereviewReadable(result.readable || {{}});
          renderCompass(latestMetrics, result.summary || {{}});
          setStatus('rereview-status', 'success', '生成成功');
          setResultLink('rereview-link', result.output_path, '打开报告');
        }} catch (error) {{
          showError('rereview-result', error);
          document.getElementById('rereview-result').classList.remove('hidden');
          setStatus('rereview-status', 'error', '生成失败');
        }}
      }});

      document.getElementById('dashboard-form').addEventListener('submit', async (event) => {{
        event.preventDefault();
        setStatus('dashboard-status', 'loading', '生成中');
        try {{
          const payload = Object.fromEntries(new FormData(event.target).entries());
          const result = await requestJson('/api/dashboard', {{ method: 'POST', body: JSON.stringify(payload) }});
          setResult('dashboard-result', result);
          document.getElementById('dashboard-result').classList.add('hidden');
          renderDashboardReadable(result.dashboard_data || {{}});
          setStatus('dashboard-status', 'success', '生成成功');
          setDirectLink('dashboard-link', result.output_html_path ? fileUrl(result.output_html_path) : '', '打开 HTML 看板');
        }} catch (error) {{
          showError('dashboard-result', error);
          document.getElementById('dashboard-result').classList.remove('hidden');
          setStatus('dashboard-status', 'error', '生成失败');
        }}
      }});

      document.getElementById('bundle-form').addEventListener('submit', async (event) => {{
        event.preventDefault();
        setStatus('bundle-status', 'loading', '导出中');
        try {{
          const payload = Object.fromEntries(new FormData(event.target).entries());
          payload.input_path = payload.output_path;
          const result = await requestJson('/api/platform-bundle', {{ method: 'POST', body: JSON.stringify(payload) }});
          setResult('bundle-result', result);
          setStatus('bundle-status', 'success', '导出成功');
          setResultLink('bundle-link', result.output_path, '打开输出 JSON');
        }} catch (error) {{
          showError('bundle-result', error);
          setStatus('bundle-status', 'error', '导出失败');
        }}
      }});

      document.getElementById('load-files').addEventListener('click', async () => {{
        setStatus('files-status', 'loading', '读取中');
        try {{
          const baseDir = document.getElementById('files-base-dir').value;
          const result = await requestJson(`/api/files?base_dir=${{encodeURIComponent(baseDir)}}`);
          const root = document.getElementById('file-list');
          root.innerHTML = '';
          (result.files || []).forEach((item) => {{
            const node = document.createElement('div');
            node.className = 'file-item';
            node.innerHTML = `<div><strong>${{escapeHtml(item.name)}}</strong> <span class="badge">${{escapeHtml(item.suffix || 'file')}}</span></div><div class="file-path">${{escapeHtml(item.path)}}</div>`;
            root.appendChild(node);
          }});
          setStatus('files-status', 'success', `已读取 ${{(result.files || []).length}} 个文件`);
        }} catch (error) {{
          document.getElementById('file-list').innerHTML = `<div class="file-item">发生错误：${{escapeHtml(error.message || String(error))}}</div>`;
          setStatus('files-status', 'error', '读取失败');
        }}
      }});
    }}

    searchInputEl.addEventListener('input', applyFilters);
    levelFilterEl.addEventListener('change', applyFilters);

    window.addEventListener('DOMContentLoaded', async () => {{
      loadDefaults();
      setupSectionMotion();
      await bindForms();
      await Promise.all([loadResults(initialResultsPath), loadWorkflow()]);
    }});
  </script>
</body>
</html>"""


def _resolve_existing(path: str) -> Path:
    target = Path(path)
    if not target.exists():
        raise HTTPException(status_code=404, detail=f"File not found: {path}")
    return target


def _default_results_path() -> str:
    candidates = [
        DEFAULT_OUTPUT_DIR / "prod_ready" / "rule_evaluations.json",
        DEFAULT_OUTPUT_DIR / "full_agent_run2" / "rule_evaluations.json",
        DEFAULT_OUTPUT_DIR / "rule_evaluations_full.json",
        DEFAULT_OUTPUT_DIR / "full_agent" / "rule_evaluation.json",
    ]
    for candidate in candidates:
        if candidate.exists():
            return str(candidate)
    return str(candidates[0])


def _load_json_file(path: str) -> Any:
    target = _resolve_existing(path)
    if target.suffix.lower() != ".json":
        raise HTTPException(status_code=400, detail="Only .json files are supported.")
    return json.loads(target.read_text(encoding="utf-8"))


def _build_evaluation_metrics(results: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(results)
    if not total:
        return {
            "count": 0,
            "average_score": 0,
            "red_line_count": 0,
            "level_counts": {"优质": 0, "合格": 0, "不合格": 0},
        }
    level_counts = {"优质": 0, "合格": 0, "不合格": 0}
    red_line_count = 0
    total_score = 0
    module_score_sums = {"触达": 0, "效果": 0, "话术": 0}
    deduction_stats: dict[str, int] = {}
    for item in results:
        level = str(item.get("level") or "")
        if level in level_counts:
            level_counts[level] += 1
        if item.get("red_line", {}).get("triggered"):
            red_line_count += 1
        total_score += int(item.get("total_score") or 0)
        for module_name in ("触达", "效果", "话术"):
            module_score_sums[module_name] += int(item.get(module_name, {}).get("score") or 0)
            for deduction in item.get(module_name, {}).get("deductions", []) or []:
                issue = str(deduction.get("二级问题") or deduction.get("item") or "未命名问题")
                deduction_stats[issue] = deduction_stats.get(issue, 0) + 1
    top_deductions = sorted(
        [{"issue": name, "count": count} for name, count in deduction_stats.items()],
        key=lambda item: item["count"],
        reverse=True,
    )[:6]
    return {
        "count": total,
        "average_score": round(total_score / total, 2),
        "red_line_count": red_line_count,
        "red_line_rate": round(red_line_count / total, 4),
        "level_counts": level_counts,
        "module_average_scores": {
            name: round(score_sum / total, 2) for name, score_sum in module_score_sums.items()
        },
        "top_deductions": top_deductions,
    }


def _default_rereview_path() -> str:
    candidates = [
        DEFAULT_OUTPUT_DIR / "prod_ready" / "rereview_report.json",
        DEFAULT_OUTPUT_DIR / "full_agent_run2" / "rereview_report.json",
        DEFAULT_OUTPUT_DIR / "rereview_report_full.json",
        DEFAULT_OUTPUT_DIR / "full_agent" / "rereview_report.json",
    ]
    for candidate in candidates:
        if candidate.exists():
            return str(candidate)
    return str(candidates[0])


def _evaluation_result_to_dict(item: Any, rule_lookup: dict[str, Any]) -> dict[str, Any]:
    def module_preview(module) -> dict[str, Any]:
        deductions = []
        for deduction in module.deductions:
            rule = rule_lookup.get(deduction.item)
            deductions.append(
                {
                    "一级问题": rule.primary_issue if rule else "",
                    "二级问题": deduction.item,
                    "deduction": deduction.deduction,
                    "reason": deduction.reason,
                }
            )
        return {
            "score": module.score,
            "confidence": module.confidence,
            "deductions": deductions,
        }

    return {
        "call_id": item.call_id,
        "red_line": {
            "triggered": item.red_line.triggered,
            "items": item.red_line.items,
            "reason": item.red_line.reason,
        },
        "触达": module_preview(item.touch),
        "效果": module_preview(item.effect),
        "话术": module_preview(item.speech),
        "total_score": item.total_score,
        "level": item.level,
        "flags": item.flags,
        "summary": item.summary,
    }


def _build_compass_payload(results: list[dict[str, Any]], rereview_summary: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    metrics = _build_evaluation_metrics(results)
    rereview_summary = rereview_summary or {}
    level_counts = metrics.get("level_counts", {})
    total = metrics.get("count", 0) or 1
    compass_items = [
        {"label": "优质占比", "value": round((level_counts.get("优质", 0) / total) * 100, 1), "unit": "%"},
        {"label": "合格占比", "value": round((level_counts.get("合格", 0) / total) * 100, 1), "unit": "%"},
        {"label": "不合格占比", "value": round((level_counts.get("不合格", 0) / total) * 100, 1), "unit": "%"},
        {"label": "红线率", "value": round(float(metrics.get("red_line_rate", 0)) * 100, 1), "unit": "%"},
        {"label": "等级一致率", "value": round(float(rereview_summary.get("level_match_rate", 0)) * 100, 1), "unit": "%"},
        {"label": "总分一致率", "value": round(float(rereview_summary.get("total_score_exact_match_rate", 0)) * 100, 1), "unit": "%"},
    ]
    return {
        "center": {
            "title": "真实数据评测总览",
            "score": metrics.get("average_score", 0),
            "count": metrics.get("count", 0),
        },
        "items": compass_items,
    }


def _build_annotation_preview(path: str, *, allow_remote_fetch: bool) -> dict[str, Any]:
    calls = prepare_calls_from_table(path, allow_remote_fetch=allow_remote_fetch)
    rows = build_annotation_rows(calls[:5])
    return {
        "row_count": len(calls),
        "preview_headers": ANNOTATION_TEMPLATE_HEADERS[:11],
        "preview_rows": rows,
    }


def _build_evaluate_readable(results: list[dict[str, Any]]) -> dict[str, Any]:
    cards = []
    for item in results[:12]:
        cards.append(
            {
                "call_id": item.get("call_id"),
                "level": item.get("level"),
                "total_score": item.get("total_score"),
                "red_line": item.get("red_line", {}).get("triggered", False),
                "modules": [
                    {
                        "name": module_name,
                        "score": item.get(module_name, {}).get("score", 0),
                        "deductions": item.get(module_name, {}).get("deductions", []),
                    }
                    for module_name in ("触达", "效果", "话术")
                ],
                "summary": item.get("summary", ""),
            }
        )
    return {"cards": cards}


def _build_rereview_readable(report: dict[str, Any]) -> dict[str, Any]:
    summary = report.get("summary", {})
    diffs = report.get("diff_cases", [])[:12]
    bars = [
        {"label": "总分一致率", "value": round(float(summary.get("total_score_exact_match_rate", 0)) * 100, 1)},
        {"label": "等级一致率", "value": round(float(summary.get("level_match_rate", 0)) * 100, 1)},
        {"label": "触达一致率", "value": round(float(summary.get("module_match_rate", {}).get("触达", 0)) * 100, 1)},
        {"label": "效果一致率", "value": round(float(summary.get("module_match_rate", {}).get("效果", 0)) * 100, 1)},
        {"label": "话术一致率", "value": round(float(summary.get("module_match_rate", {}).get("话术", 0)) * 100, 1)},
    ]
    readable_cases = []
    for case in diffs:
        readable_cases.append(
            {
                "call_id": case.get("call_id"),
                "machine_level": case.get("machine", {}).get("level"),
                "human_level": case.get("human", {}).get("level"),
                "machine_total": case.get("machine", {}).get("total_score"),
                "human_total": case.get("human", {}).get("total_score"),
                "delta": case.get("diff", {}).get("total_score_delta"),
                "machine_top_issues": [
                    deduction.get("二级问题")
                    for module_name in ("触达", "效果", "话术")
                    for deduction in case.get("machine", {}).get(module_name, {}).get("deductions", [])[:1]
                ],
            }
        )
    return {"summary": summary, "bars": bars, "cases": readable_cases}


def _build_agent_timeline(state: dict[str, Any]) -> list[dict[str, Any]]:
    steps = [
        ("prepare_datapage", "原始表预处理", state.get("prepared_calls_path"), state.get("prepared_call_count", 0)),
        ("evaluate_datapage", "四模块机评", state.get("rule_evaluation_path"), state.get("rule_evaluation_count", 0)),
        ("export_annotation_sheet", "输出标注 Excel", state.get("annotation_sheet_path"), state.get("prepared_call_count", 0)),
        ("rereview_report", "人机一致率对比", state.get("rereview_report_path"), 0),
        ("build_dashboard", "生成图表看板", state.get("dashboard_html_path"), 0),
        ("export_platform_bundle", "平台资产导出", state.get("platform_bundle_path"), 0),
    ]
    timeline = []
    for key, title, path, count in steps:
        timeline.append(
            {
                "key": key,
                "title": title,
                "status": "done" if path else "pending",
                "path": path or "",
                "count": count,
            }
        )
    return timeline


def _review_explorer_html(results_path: str) -> str:
    safe_results_path = html.escape(results_path, quote=True)
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>育商外呼评测结果浏览页</title>
  <style>
    :root {{
      --bg: #f5f8fc;
      --surface: rgba(255,255,255,0.84);
      --surface-strong: #ffffff;
      --line: rgba(148, 163, 184, 0.22);
      --text: #0f172a;
      --muted: #64748b;
      --blue: #0052d9;
      --blue-soft: rgba(0, 82, 217, 0.08);
      --blue-strong: #3b82f6;
      --good: #059669;
      --warn: #d97706;
      --bad: #dc2626;
      --shadow: 0 18px 40px rgba(15, 23, 42, 0.08);
      --radius: 22px;
    }}
    * {{ box-sizing: border-box; }}
    html, body {{ margin: 0; min-height: 100%; }}
    body {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      color: var(--text);
      background:
        radial-gradient(circle at top left, rgba(59,130,246,0.12), transparent 28%),
        radial-gradient(circle at right center, rgba(0,82,217,0.10), transparent 24%),
        linear-gradient(180deg, #f8fbff 0%, #f3f7fc 100%);
    }}
    .shell {{
      max-width: 1580px;
      margin: 0 auto;
      padding: 28px;
    }}
    .hero {{
      position: sticky;
      top: 16px;
      z-index: 20;
      display: flex;
      justify-content: space-between;
      align-items: end;
      gap: 20px;
      padding: 26px 28px;
      margin-bottom: 18px;
      border: 1px solid rgba(255,255,255,0.72);
      border-radius: 28px;
      background: rgba(255,255,255,0.72);
      backdrop-filter: blur(18px);
      box-shadow: var(--shadow);
      animation: flyInUp .7s ease;
    }}
    .hero h1 {{
      margin: 0;
      font-size: 34px;
      line-height: 1.08;
      font-weight: 900;
      letter-spacing: -0.03em;
    }}
    .hero p {{
      margin: 10px 0 0;
      color: var(--muted);
      font-size: 14px;
      line-height: 1.7;
      max-width: 860px;
    }}
    .hero-actions {{
      display: flex;
      gap: 12px;
      flex-wrap: wrap;
      margin-top: 18px;
    }}
    .hero-link {{
      display: inline-flex;
      align-items: center;
      justify-content: center;
      min-height: 42px;
      padding: 0 16px;
      border-radius: 14px;
      text-decoration: none;
      font-size: 14px;
      font-weight: 700;
      transition: transform .18s ease, box-shadow .18s ease, background .18s ease;
    }}
    .hero-link.primary {{
      color: white;
      background: linear-gradient(135deg, var(--blue), var(--blue-strong));
      box-shadow: 0 10px 24px rgba(0,82,217,0.20);
    }}
    .hero-link.secondary {{
      color: var(--text);
      background: rgba(255,255,255,0.9);
      border: 1px solid var(--line);
    }}
    .hero-link:hover {{
      transform: translateY(-1px);
    }}
    .hero-side {{
      min-width: 220px;
      text-align: right;
    }}
    .hero-tag {{
      display: inline-flex;
      align-items: center;
      gap: 8px;
      padding: 8px 14px;
      border-radius: 999px;
      background: var(--blue-soft);
      color: var(--blue);
      font-size: 13px;
      font-weight: 700;
    }}
    .hero-path {{
      margin-top: 10px;
      color: var(--muted);
      font-size: 12px;
      word-break: break-all;
    }}
    .metrics {{
      display: grid;
      grid-template-columns: repeat(6, minmax(0, 1fr));
      gap: 14px;
      margin-bottom: 18px;
    }}
    .metric {{
      padding: 18px 18px 20px;
      border-radius: 20px;
      background: var(--surface);
      border: 1px solid rgba(255,255,255,0.76);
      box-shadow: var(--shadow);
      backdrop-filter: blur(12px);
      transform: translateY(18px);
      opacity: 0;
      transition: transform .5s ease, opacity .5s ease;
    }}
    .metric.is-visible {{
      transform: translateY(0);
      opacity: 1;
    }}
    .metric-label {{
      color: var(--muted);
      font-size: 12px;
      margin-bottom: 10px;
    }}
    .metric-value {{
      font-size: 28px;
      font-weight: 800;
      letter-spacing: -0.03em;
    }}
    .layout {{
      display: grid;
      grid-template-columns: 360px minmax(0, 1fr);
      gap: 18px;
      align-items: start;
    }}
    .panel {{
      background: var(--surface);
      border: 1px solid rgba(255,255,255,0.76);
      border-radius: var(--radius);
      box-shadow: var(--shadow);
      backdrop-filter: blur(14px);
    }}
    .sidebar {{
      position: sticky;
      top: 162px;
      overflow: hidden;
    }}
    .sidebar-head {{
      padding: 20px 20px 16px;
      border-bottom: 1px solid var(--line);
    }}
    .sidebar-head h2, .detail-head h2 {{
      margin: 0;
      font-size: 18px;
      font-weight: 800;
      letter-spacing: -0.02em;
    }}
    .sidebar-head p {{
      margin: 8px 0 0;
      color: var(--muted);
      font-size: 13px;
      line-height: 1.6;
    }}
    .toolbar {{
      display: grid;
      grid-template-columns: minmax(0, 1fr) 100px;
      gap: 10px;
      margin-top: 14px;
    }}
    input, select {{
      width: 100%;
      border: 1px solid rgba(148, 163, 184, 0.24);
      background: rgba(255,255,255,0.95);
      color: var(--text);
      border-radius: 14px;
      padding: 12px 14px;
      font: inherit;
      outline: none;
      transition: border-color .2s ease, box-shadow .2s ease, transform .2s ease;
    }}
    input:focus, select:focus {{
      border-color: rgba(0, 82, 217, 0.34);
      box-shadow: 0 0 0 4px rgba(0, 82, 217, 0.08);
    }}
    .list-meta {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      padding: 12px 20px;
      color: var(--muted);
      font-size: 12px;
      border-bottom: 1px solid var(--line);
    }}
    .case-list {{
      max-height: calc(100vh - 290px);
      overflow: auto;
      padding: 10px;
    }}
    .case-item {{
      width: 100%;
      border: 0;
      background: transparent;
      text-align: left;
      border-radius: 18px;
      padding: 14px;
      cursor: pointer;
      transition: transform .22s ease, background .22s ease, box-shadow .22s ease;
      margin-bottom: 10px;
    }}
    .case-item:hover {{
      background: rgba(59,130,246,0.07);
      transform: translateX(3px);
    }}
    .case-item.active {{
      background: linear-gradient(135deg, rgba(0,82,217,0.12), rgba(59,130,246,0.05));
      box-shadow: inset 3px 0 0 var(--blue);
    }}
    .case-top {{
      display: flex;
      justify-content: space-between;
      gap: 10px;
      align-items: center;
      margin-bottom: 10px;
    }}
    .case-id {{
      font-size: 14px;
      font-weight: 800;
      color: var(--text);
      word-break: break-all;
    }}
    .case-summary {{
      color: var(--muted);
      font-size: 12px;
      line-height: 1.6;
      display: -webkit-box;
      -webkit-line-clamp: 2;
      -webkit-box-orient: vertical;
      overflow: hidden;
    }}
    .case-bottom {{
      display: flex;
      gap: 8px;
      align-items: center;
      flex-wrap: wrap;
      margin-top: 12px;
    }}
    .badge {{
      display: inline-flex;
      align-items: center;
      padding: 5px 10px;
      border-radius: 999px;
      font-size: 12px;
      font-weight: 700;
      background: #eef2ff;
      color: var(--blue);
    }}
    .badge.good {{ background: rgba(5,150,105,0.1); color: var(--good); }}
    .badge.warn {{ background: rgba(217,119,6,0.12); color: var(--warn); }}
    .badge.bad {{ background: rgba(220,38,38,0.10); color: var(--bad); }}
    .detail {{
      padding: 22px;
      min-height: calc(100vh - 200px);
    }}
    .detail-inner {{
      opacity: 0;
      transform: translateY(12px);
      transition: opacity .35s ease, transform .35s ease;
    }}
    .detail-inner.is-visible {{
      opacity: 1;
      transform: translateY(0);
    }}
    .detail-head {{
      display: flex;
      justify-content: space-between;
      gap: 18px;
      align-items: flex-start;
      margin-bottom: 18px;
    }}
    .detail-head p {{
      margin: 10px 0 0;
      color: var(--muted);
      line-height: 1.7;
      font-size: 14px;
    }}
    .detail-stats {{
      display: flex;
      gap: 10px;
      flex-wrap: wrap;
      justify-content: flex-end;
    }}
    .stat-chip {{
      padding: 10px 14px;
      border-radius: 16px;
      background: rgba(255,255,255,0.88);
      border: 1px solid var(--line);
      min-width: 110px;
    }}
    .stat-chip .k {{
      color: var(--muted);
      font-size: 12px;
      margin-bottom: 6px;
    }}
    .stat-chip .v {{
      font-size: 20px;
      font-weight: 800;
      letter-spacing: -0.03em;
    }}
    .module-grid {{
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 16px;
    }}
    .module-card {{
      position: relative;
      overflow: hidden;
      border-radius: 22px;
      background: var(--surface-strong);
      border: 1px solid var(--line);
      padding: 20px;
      box-shadow: 0 12px 28px rgba(15, 23, 42, 0.05);
    }}
    .module-card::after {{
      content: "";
      position: absolute;
      inset: 0 auto auto 0;
      width: 100%;
      height: 3px;
      background: linear-gradient(90deg, var(--blue), rgba(59,130,246,0.2));
      opacity: .75;
    }}
    .module-top {{
      display: flex;
      justify-content: space-between;
      align-items: start;
      gap: 12px;
      margin-bottom: 16px;
    }}
    .module-title {{
      font-size: 18px;
      font-weight: 800;
      letter-spacing: -0.02em;
      margin: 0;
    }}
    .module-sub {{
      margin-top: 6px;
      color: var(--muted);
      font-size: 12px;
    }}
    .score-box {{
      min-width: 88px;
      text-align: right;
    }}
    .score-box .score {{
      font-size: 28px;
      font-weight: 900;
      line-height: 1;
      letter-spacing: -0.04em;
    }}
    .score-box .label {{
      margin-top: 6px;
      color: var(--muted);
      font-size: 12px;
    }}
    .deduction-list {{
      display: grid;
      gap: 12px;
    }}
    .deduction-item, .empty-state, .redline-box, .flags-box {{
      border: 1px solid var(--line);
      border-radius: 16px;
      background: #fbfdff;
      padding: 14px 15px;
    }}
    .deduction-item {{
      transition: transform .2s ease, box-shadow .2s ease;
    }}
    .deduction-item:hover {{
      transform: translateY(-2px);
      box-shadow: 0 12px 24px rgba(15, 23, 42, 0.06);
    }}
    .deduction-head {{
      display: flex;
      justify-content: space-between;
      gap: 10px;
      align-items: center;
      margin-bottom: 8px;
    }}
    .issue {{
      font-size: 14px;
      font-weight: 700;
      color: var(--text);
    }}
    .reason {{
      color: var(--muted);
      font-size: 13px;
      line-height: 1.7;
    }}
    .empty-state {{
      color: var(--good);
      background: rgba(5,150,105,0.04);
    }}
    .empty-state span {{
      display: block;
      color: var(--muted);
      margin-top: 6px;
      font-size: 13px;
    }}
    .redline-box.red {{
      background: rgba(220,38,38,0.05);
      border-color: rgba(220,38,38,0.16);
    }}
    .redline-box.ok {{
      background: rgba(5,150,105,0.04);
      border-color: rgba(5,150,105,0.14);
    }}
    .section-title {{
      margin: 0 0 12px;
      font-size: 16px;
      font-weight: 800;
    }}
    .note-line {{
      color: var(--muted);
      font-size: 13px;
      line-height: 1.7;
    }}
    .placeholder {{
      display: grid;
      place-items: center;
      min-height: 360px;
      color: var(--muted);
      font-size: 14px;
    }}
    .hidden {{
      display: none !important;
    }}
    .footer-note {{
      margin-top: 18px;
      color: var(--muted);
      font-size: 12px;
      text-align: right;
    }}
    @keyframes flyInUp {{
      from {{ opacity: 0; transform: translateY(18px); }}
      to {{ opacity: 1; transform: translateY(0); }}
    }}
    @media (max-width: 1180px) {{
      .metrics {{ grid-template-columns: repeat(3, minmax(0, 1fr)); }}
      .layout {{ grid-template-columns: 1fr; }}
      .sidebar {{ position: static; }}
      .case-list {{ max-height: 420px; }}
      .module-grid {{ grid-template-columns: 1fr; }}
      .hero {{ position: static; }}
    }}
    @media (max-width: 720px) {{
      .shell {{ padding: 16px; }}
      .hero {{ padding: 20px; flex-direction: column; align-items: start; }}
      .metrics {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }}
      .detail-head {{ flex-direction: column; }}
      .detail-stats {{ justify-content: flex-start; }}
      .toolbar {{ grid-template-columns: 1fr; }}
    }}
  </style>
</head>
<body>
  <div class="shell">
    <div class="hero">
      <div>
        <h1>育商外呼评测结果浏览页</h1>
        <p>页面只负责展示评测结果，不触发任何链路执行。左侧点击单条评测记录，右侧即可查看红线、触达、效果、话术四部分结果，以及对应的一级问题、二级问题和扣分原因。</p>
        <div class="hero-actions">
          <a class="hero-link primary" href="/simple" target="_blank">打开稳定链路页</a>
          <a class="hero-link secondary" href="/" target="_blank">打开原功能首页</a>
        </div>
      </div>
      <div class="hero-side">
        <div class="hero-tag">Evaluation Explorer</div>
        <div class="hero-path">{safe_results_path}</div>
      </div>
    </div>

    <div id="metrics" class="metrics"></div>

    <div class="layout">
      <aside class="panel sidebar">
        <div class="sidebar-head">
          <h2>评测样本</h2>
          <p>支持按任务 ID、等级和扣分关键词检索。点击任一条样本后，右侧同步展示完整模块结果。</p>
          <div class="toolbar">
            <input id="search-input" placeholder="搜索任务ID / 问题 / 原因" />
            <select id="level-filter">
              <option value="">全部等级</option>
              <option value="优质">优质</option>
              <option value="合格">合格</option>
              <option value="不合格">不合格</option>
            </select>
          </div>
        </div>
        <div class="list-meta">
          <span id="list-count">加载中...</span>
          <span>点击查看详情</span>
        </div>
        <div id="case-list" class="case-list"></div>
      </aside>

      <main class="panel detail">
        <div id="detail-root" class="detail-inner">
          <div class="placeholder">正在加载评测结果...</div>
        </div>
        <div class="footer-note">当前页面为纯展示页，后续规则调整时可直接替换结果文件继续预览。</div>
      </main>
    </div>
  </div>

  <script>
    const resultsPath = {json.dumps(results_path, ensure_ascii=False)};
    const metricsEl = document.getElementById('metrics');
    const caseListEl = document.getElementById('case-list');
    const detailRootEl = document.getElementById('detail-root');
    const listCountEl = document.getElementById('list-count');
    const searchInputEl = document.getElementById('search-input');
    const levelFilterEl = document.getElementById('level-filter');
    let allResults = [];
    let filteredResults = [];
    let activeId = '';

    function escapeHtml(value) {{
      return String(value || '')
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
    }}

    function levelClass(level) {{
      if (level === '优质') return 'good';
      if (level === '合格') return 'warn';
      return 'bad';
    }}

    function scoreClass(score) {{
      if (score >= 8) return 'good';
      if (score >= 5) return 'warn';
      return 'bad';
    }}

    function toSearchableText(item) {{
      const parts = [
        item.call_id,
        item.level,
        item.summary
      ];
      ['触达', '效果', '话术'].forEach((moduleName) => {{
        const module = item[moduleName] || {{}};
        (module.deductions || []).forEach((deduction) => {{
          parts.push(deduction['一级问题'] || '');
          parts.push(deduction['二级问题'] || '');
          parts.push(deduction.reason || '');
        }});
      }});
      return parts.join(' ').toLowerCase();
    }}

    function buildMetric(label, value, index) {{
      const card = document.createElement('div');
      card.className = 'metric';
      card.style.transitionDelay = `${{index * 60}}ms`;
      card.innerHTML = `
        <div class="metric-label">${{escapeHtml(label)}}</div>
        <div class="metric-value">${{escapeHtml(value)}}</div>
      `;
      metricsEl.appendChild(card);
      requestAnimationFrame(() => card.classList.add('is-visible'));
    }}

    function renderMetrics(metrics) {{
      metricsEl.innerHTML = '';
      buildMetric('评测总量', metrics.count, 0);
      buildMetric('平均分', metrics.average_score, 1);
      buildMetric('红线命中', metrics.red_line_count, 2);
      buildMetric('优质', metrics.level_counts['优质'] || 0, 3);
      buildMetric('合格', metrics.level_counts['合格'] || 0, 4);
      buildMetric('不合格', metrics.level_counts['不合格'] || 0, 5);
    }}

    function renderList() {{
      caseListEl.innerHTML = '';
      listCountEl.textContent = `当前显示 ${{filteredResults.length}} / ${{allResults.length}} 条`;
      if (!filteredResults.length) {{
        caseListEl.innerHTML = '<div class="placeholder" style="min-height:220px;">没有匹配到结果，请调整搜索条件。</div>';
        detailRootEl.innerHTML = '<div class="placeholder">当前筛选条件下没有可展示的样本。</div>';
        return;
      }}
      if (!filteredResults.some((item) => item.call_id === activeId)) {{
        activeId = filteredResults[0].call_id;
      }}
      const fragment = document.createDocumentFragment();
      filteredResults.forEach((item) => {{
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'case-item' + (item.call_id === activeId ? ' active' : '');
        button.innerHTML = `
          <div class="case-top">
            <div class="case-id">${{escapeHtml(item.call_id)}}</div>
            <span class="badge ${{levelClass(item.level)}}">${{escapeHtml(item.level)}}</span>
          </div>
          <div class="case-summary">${{escapeHtml(item.summary || '暂无摘要')}}</div>
          <div class="case-bottom">
            <span class="badge">总分 ${{escapeHtml(item.total_score)}}</span>
            <span class="badge ${{scoreClass((item['触达'] || {{}}).score || 0)}}">触达 ${{escapeHtml((item['触达'] || {{}}).score || 0)}}</span>
            <span class="badge ${{scoreClass((item['效果'] || {{}}).score || 0)}}">效果 ${{escapeHtml((item['效果'] || {{}}).score || 0)}}</span>
            <span class="badge ${{scoreClass((item['话术'] || {{}}).score || 0)}}">话术 ${{escapeHtml((item['话术'] || {{}}).score || 0)}}</span>
          </div>
        `;
        button.addEventListener('click', () => {{
          activeId = item.call_id;
          renderList();
          renderDetail(item);
        }});
        fragment.appendChild(button);
      }});
      caseListEl.appendChild(fragment);
      const active = filteredResults.find((item) => item.call_id === activeId) || filteredResults[0];
      if (active) {{
        renderDetail(active);
      }}
    }}

    function deductionHtml(deduction) {{
      const primary = deduction['一级问题'] || '未归类';
      const secondary = deduction['二级问题'] || '未命名问题';
      const reason = deduction.reason || '暂无原因说明';
      return `
        <div class="deduction-item">
          <div class="deduction-head">
            <div class="issue">${{escapeHtml(primary)}} / ${{escapeHtml(secondary)}}</div>
            <span class="badge bad">${{escapeHtml(deduction.deduction || 0)}}</span>
          </div>
          <div class="reason">${{escapeHtml(reason)}}</div>
        </div>
      `;
    }}

    function moduleCard(name, module) {{
      const score = module && typeof module.score !== 'undefined' ? module.score : 0;
      const confidence = module && typeof module.confidence !== 'undefined' ? module.confidence : '-';
      const deductions = module && Array.isArray(module.deductions) ? module.deductions : [];
      const body = deductions.length
        ? `<div class="deduction-list">${{deductions.map(deductionHtml).join('')}}</div>`
        : `<div class="empty-state">当前模块无扣分<span>这一项没有发现需要扣分的问题。</span></div>`;
      return `
        <section class="module-card">
          <div class="module-top">
            <div>
              <h3 class="module-title">${{escapeHtml(name)}}</h3>
              <div class="module-sub">展示该模块得分、置信度和全部扣分原因</div>
            </div>
            <div class="score-box">
              <div class="score">${{escapeHtml(score)}}</div>
              <div class="label">置信度 ${{escapeHtml(confidence)}}</div>
            </div>
          </div>
          ${{body}}
        </section>
      `;
    }}

    function renderDetail(item) {{
      const redLine = item.red_line || {{}};
      const flags = Array.isArray(item.flags) ? item.flags : [];
      const redLineClass = redLine.triggered ? 'red' : 'ok';
      const redLineText = redLine.triggered
        ? (redLine.items || []).join('、') || '命中红线'
        : '当前未命中红线';
      detailRootEl.classList.remove('is-visible');
      detailRootEl.innerHTML = `
        <div class="detail-head">
          <div>
            <h2>任务ID：${{escapeHtml(item.call_id)}}</h2>
            <p>${{escapeHtml(item.summary || '暂无摘要')}}</p>
          </div>
          <div class="detail-stats">
            <div class="stat-chip">
              <div class="k">总分</div>
              <div class="v">${{escapeHtml(item.total_score)}}</div>
            </div>
            <div class="stat-chip">
              <div class="k">等级</div>
              <div class="v">${{escapeHtml(item.level)}}</div>
            </div>
          </div>
        </div>

        <div class="module-grid" style="margin-bottom:16px;">
          <section class="module-card">
            <h3 class="section-title">红线判断</h3>
            <div class="redline-box ${{redLineClass}}">
              <div class="issue">${{escapeHtml(redLineText)}}</div>
              <div class="reason">${{escapeHtml(redLine.reason || (redLine.triggered ? '该样本命中了红线项。' : '未发现红线风险。'))}}</div>
            </div>
          </section>
          <section class="module-card">
            <h3 class="section-title">附加标记</h3>
            <div class="flags-box">
              ${{flags.length
                ? flags.map((flag) => `<span class="badge warn" style="margin:0 8px 8px 0;">${{escapeHtml(flag)}}</span>`).join('')
                : '<div class="note-line">当前样本没有额外标记。</div>'
              }}
            </div>
          </section>
        </div>

        <div class="module-grid">
          ${{moduleCard('触达', item['触达'] || {{}})}}
          ${{moduleCard('效果', item['效果'] || {{}})}}
          ${{moduleCard('话术', item['话术'] || {{}})}}
          <section class="module-card">
            <h3 class="section-title">总览说明</h3>
            <div class="deduction-list">
              <div class="deduction-item">
                <div class="deduction-head">
                  <div class="issue">评测概览</div>
                  <span class="badge">${{escapeHtml(item.level)}}</span>
                </div>
                <div class="reason">${{escapeHtml(item.summary || '暂无总结')}}</div>
              </div>
              <div class="deduction-item">
                <div class="deduction-head">
                  <div class="issue">模块分布</div>
                  <span class="badge">${{escapeHtml(item.total_score)}}</span>
                </div>
                <div class="reason">
                  触达 ${{escapeHtml((item['触达'] || {{}}).score || 0)}} 分，
                  效果 ${{escapeHtml((item['效果'] || {{}}).score || 0)}} 分，
                  话术 ${{escapeHtml((item['话术'] || {{}}).score || 0)}} 分。
                </div>
              </div>
            </div>
          </section>
        </div>
      `;
      requestAnimationFrame(() => detailRootEl.classList.add('is-visible'));
    }}

    function applyFilters() {{
      const keyword = (searchInputEl.value || '').trim().toLowerCase();
      const level = levelFilterEl.value || '';
      filteredResults = allResults.filter((item) => {{
        if (level && item.level !== level) return false;
        if (!keyword) return true;
        return toSearchableText(item).includes(keyword);
      }});
      renderList();
    }}

    fetch(`/api/evaluation-results?path=${{encodeURIComponent(resultsPath)}}`)
      .then((res) => {{
        if (!res.ok) throw new Error('加载评测结果失败');
        return res.json();
      }})
      .then((payload) => {{
        allResults = Array.isArray(payload.results) ? payload.results : [];
        renderMetrics(payload.metrics || {{}});
        filteredResults = allResults.slice();
        if (allResults.length) {{
          activeId = allResults[0].call_id;
        }}
        renderList();
      }})
      .catch((error) => {{
        detailRootEl.innerHTML = `<div class="placeholder">${{escapeHtml(error.message || '加载失败')}}</div>`;
        caseListEl.innerHTML = '<div class="placeholder" style="min-height:220px;">暂时无法加载评测结果。</div>';
        listCountEl.textContent = '加载失败';
      }});

    searchInputEl.addEventListener('input', applyFilters);
    levelFilterEl.addEventListener('change', applyFilters);
  </script>
</body>
</html>"""


def create_app() -> FastAPI:
    app = FastAPI(title="育商外呼评测平台", version="0.1.0")
    STATIC_DIR.mkdir(parents=True, exist_ok=True)

    class NoStoreMiddleware(BaseHTTPMiddleware):
        async def dispatch(self, request, call_next):
            response = await call_next(request)
            response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
            response.headers["Pragma"] = "no-cache"
            response.headers["Expires"] = "0"
            return response

    app.add_middleware(NoStoreMiddleware)
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    @app.get("/")
    def index() -> HTMLResponse:
        target_path = _default_results_path()
        _resolve_existing(target_path)
        return HTMLResponse(_review_workspace_html(target_path, _build_defaults_payload()))

    @app.get("/api/defaults")
    def defaults() -> dict[str, Any]:
        return _build_defaults_payload()

    @app.get("/simple")
    def simple_portal() -> HTMLResponse:
        return HTMLResponse(_simple_portal_html(_build_defaults_payload()))

    @app.get("/api/workflow-map")
    def workflow_map() -> dict[str, Any]:
        return {
            "groups": [
                {
                    "title": "评测主链路",
                    "stages": [
                        {"name": "AI小二线上体验", "description": "问题分析、形成建议、生成话术、检验链路。"},
                        {"name": "数据生产", "description": "DataPage / SQL 取数，形成原始外呼样本。"},
                        {"name": "数据预处理", "description": "拆 content、拉取 ASR、导出标注模板。"},
                        {"name": "机评平台-数据集", "description": "维护数据集、问题库和数据规范。"},
                        {"name": "机评平台-评测规则", "description": "管理 Prompt、标准和规则版本。"},
                        {"name": "机评平台-评测任务", "description": "批量机评、结果回收、低置信度标记。"},
                        {"name": "AIDP人工标注", "description": "人工精标、规则回标、样本确认。"},
                        {"name": "人机Diff", "description": "计算一致率、定位高分歧 case。"},
                        {"name": "再评测", "description": "按规则升级或经验更新重新评测。"},
                    ],
                },
                {
                    "title": "Skill 与知识沉淀",
                    "stages": [
                        {"name": "规则生成Skill", "description": "从评测标准生成评测 Prompt 与规则配置。"},
                        {"name": "评测优化Skill", "description": "从 Diff、goodcase、badcase 中沉淀经验。"},
                        {"name": "正向经验集", "description": "沉淀有效触达、高质量话术和高转化案例。"},
                        {"name": "负向经验集", "description": "沉淀红线、失败话术和问题 case。"},
                        {"name": "提示词/行动点/经验", "description": "把沉淀结果回灌到 Agent 知识库。"},
                    ],
                },
                {
                    "title": "自迭代与验证",
                    "stages": [
                        {"name": "机评结果", "description": "收集规则机评结果与标志位。"},
                        {"name": "人工优化", "description": "人工复核问题，确认优化方向。"},
                        {"name": "优化经验池", "description": "沉淀验证后的行动点、模板与经验。"},
                        {"name": "A/B实验", "description": "对比旧版与新版策略效果。"},
                        {"name": "线上验证", "description": "观察触达响应率、人机一致率与周期缩短效果。"},
                    ],
                },
            ]
        }

    @app.get("/api/files")
    def list_files(base_dir: Optional[str] = None) -> dict[str, Any]:
        root = Path(base_dir) if base_dir else PROJECT_ROOT / "data"
        if not root.exists():
            raise HTTPException(status_code=404, detail=f"Directory not found: {root}")
        items = []
        for path in sorted(root.rglob("*")):
            if path.is_file():
                items.append(
                    {
                        "path": str(path),
                        "name": path.name,
                        "suffix": path.suffix.lower(),
                        "size": path.stat().st_size,
                    }
                )
        return _json_response({"files": items})

    @app.get("/api/read-json")
    def read_json(path: str) -> dict[str, Any]:
        return _json_response({"path": path, "data": _load_json_file(path)})

    @app.get("/file")
    def open_file(path: str) -> FileResponse:
        target = _resolve_existing(path)
        media_type, _ = mimetypes.guess_type(str(target))
        return FileResponse(target, media_type=media_type or "application/octet-stream", filename=target.name)

    @app.get("/api/evaluation-results")
    def evaluation_results(path: str) -> dict[str, Any]:
        payload = _load_json_file(path)
        results = payload.get("results", []) if isinstance(payload, dict) else payload
        if not isinstance(results, list):
            raise HTTPException(status_code=400, detail="Evaluation result payload must be a list or contain a results field.")
        return {
            "path": path,
            "results": results,
            "metrics": _build_evaluation_metrics(results),
        }

    @app.get("/review-explorer")
    def review_explorer(results_path: str = "") -> HTMLResponse:
        target_path = results_path or _default_results_path()
        _resolve_existing(target_path)
        return HTMLResponse(_review_workspace_html(target_path, _build_defaults_payload()))

    @app.post("/api/prepare")
    def prepare(payload: PathInput) -> dict[str, Any]:
        #region debug-point C:prepare-start
        _debug_report("C", "webapp.py:/api/prepare:start", "prepare api start", {"input_path": payload.input_path})
        #endregion
        _ensure_parent(payload.output_path)
        calls = prepare_calls_from_table(payload.input_path, allow_remote_fetch=not payload.fast_mode)
        output_suffix = Path(payload.output_path).suffix.lower()
        output_kind = "jsonl"
        if output_suffix in {".xlsx", ".xls"}:
            write_annotation_sheet(payload.output_path, calls)
            output_kind = "excel"
        else:
            write_prepared_calls(payload.output_path, calls)
        #region debug-point C:prepare-success
        _debug_report("C", "webapp.py:/api/prepare:success", "prepare api success", {"count": len(calls), "output_path": payload.output_path})
        #endregion
        return _json_response(
            {
                "output_path": payload.output_path,
                "count": len(calls),
                "output_kind": output_kind,
                "excel_preview": _build_annotation_preview(payload.input_path, allow_remote_fetch=not payload.fast_mode),
            }
        )

    @app.post("/api/export-annotation")
    def export_annotation(payload: PathInput) -> dict[str, Any]:
        #region debug-point C:annotation-start
        _debug_report("C", "webapp.py:/api/export-annotation:start", "annotation export start", {"input_path": payload.input_path})
        #endregion
        _ensure_parent(payload.output_path)
        calls = prepare_calls_from_table(payload.input_path, allow_remote_fetch=not payload.fast_mode)
        write_annotation_sheet(payload.output_path, calls)
        #region debug-point C:annotation-success
        _debug_report("C", "webapp.py:/api/export-annotation:success", "annotation export success", {"count": len(calls), "output_path": payload.output_path})
        #endregion
        return _json_response(
            {
                "output_path": payload.output_path,
                "count": len(calls),
                "excel_preview": _build_annotation_preview(payload.input_path, allow_remote_fetch=not payload.fast_mode),
            }
        )

    @app.post("/api/evaluate")
    def evaluate(payload: PathInput) -> dict[str, Any]:
        #region debug-point C:evaluate-start
        _debug_report("C", "webapp.py:/api/evaluate:start", "evaluate api start", {"input_path": payload.input_path})
        #endregion
        _ensure_parent(payload.output_path)
        calls = prepare_calls_from_table(payload.input_path, allow_remote_fetch=not payload.fast_mode)
        results = evaluate_calls(calls)
        write_evaluation_results(payload.output_path, results)
        rubric = build_default_rubric()
        rule_lookup = build_rule_lookup(rubric)
        full_results = [_evaluation_result_to_dict(item, rule_lookup) for item in results]
        preview = full_results[:20]
        #region debug-point C:evaluate-success
        _debug_report("C", "webapp.py:/api/evaluate:success", "evaluate api success", {"count": len(results), "output_path": payload.output_path})
        #endregion
        return _json_response(
            {
                "output_path": payload.output_path,
                "count": len(results),
                "preview_results": preview,
                "metrics": _build_evaluation_metrics(full_results),
                "readable": _build_evaluate_readable(full_results),
                "results": full_results,
            }
        )

    @app.post("/api/rereview")
    def rereview(payload: RereviewInput) -> dict[str, Any]:
        _ensure_parent(payload.output_path)
        write_rereview_report(payload.machine_results_path, payload.human_labels_path, payload.output_path)
        report = json.loads(Path(payload.output_path).read_text(encoding="utf-8"))
        return _json_response(
            {
                "output_path": payload.output_path,
                "summary": report.get("summary", {}),
                "readable": _build_rereview_readable(report),
            }
        )

    @app.post("/api/dashboard")
    def dashboard(payload: DashboardInput) -> dict[str, Any]:
        _ensure_parent(payload.output_json_path)
        _ensure_parent(payload.output_html_path)
        write_dashboard_payload(payload.rereview_report_path, payload.output_json_path, payload.workflow_report_path)
        write_dashboard_html(payload.output_html_path, payload.output_json_path)
        return _json_response(
            {
                "output_json_path": payload.output_json_path,
                "output_html_path": payload.output_html_path,
                "dashboard_data": _load_json_file(payload.output_json_path),
            }
        )

    @app.post("/api/platform-bundle")
    def platform_bundle(payload: PathInput) -> dict[str, Any]:
        _ensure_parent(payload.output_path)
        write_platform_bundle(payload.output_path)
        return _json_response({"output_path": payload.output_path, "bundle": build_yushang_platform_bundle()})

    @app.post("/api/run-agent")
    def run_agent(payload: AgentInput) -> dict[str, Any]:
        Path(payload.output_dir).mkdir(parents=True, exist_ok=True)
        session = run_evaluation_agent(
            EvaluationAgentConfig(
                session_root=payload.session_root,
                raw_cases_path=payload.cases_path,
                feedback_path=payload.feedback_path,
                standards_path=payload.standards_path,
                sample_size=payload.sample_size,
                seed=payload.seed,
                output_dir=payload.output_dir,
            )
        )
        workflow_report_path = session.state.get("workflow_report_path") or str(Path(payload.output_dir) / "workflow_report.json")
        enriched_state = {**session.state, "workflow_report_path": workflow_report_path}
        return _json_response(
            {
                "session_id": session.session_id,
                "output_dir": payload.output_dir,
                "state": enriched_state,
                "last_error": session.last_error,
                "timeline": _build_agent_timeline(enriched_state),
            }
        )

    @app.post("/web/prepare")
    def web_prepare(input_path: str = Form(...), output_path: str = Form(...), fast_mode: bool = Form(True)) -> HTMLResponse:
        payload = PathInput(input_path=input_path, output_path=output_path, fast_mode=fast_mode)
        return _html_result_page("数据预处理结果", prepare(payload))

    @app.post("/web/export-annotation")
    def web_export_annotation(input_path: str = Form(...), output_path: str = Form(...), fast_mode: bool = Form(True)) -> HTMLResponse:
        payload = PathInput(input_path=input_path, output_path=output_path, fast_mode=fast_mode)
        return _html_result_page("标注模板导出结果", export_annotation(payload))

    @app.post("/web/evaluate")
    def web_evaluate(input_path: str = Form(...), output_path: str = Form(...), fast_mode: bool = Form(True)) -> HTMLResponse:
        payload = PathInput(input_path=input_path, output_path=output_path, fast_mode=fast_mode)
        return _html_result_page("规则机评结果", evaluate(payload))

    @app.post("/web/rereview")
    def web_rereview(machine_results_path: str = Form(...), human_labels_path: str = Form(...), output_path: str = Form(...)) -> HTMLResponse:
        payload = RereviewInput(machine_results_path=machine_results_path, human_labels_path=human_labels_path, output_path=output_path)
        return _html_result_page("再评测结果", rereview(payload))

    @app.post("/web/dashboard")
    def web_dashboard(
        rereview_report_path: str = Form(...),
        output_json_path: str = Form(...),
        output_html_path: str = Form(...),
        workflow_report_path: str = Form(""),
    ) -> HTMLResponse:
        payload = DashboardInput(
            rereview_report_path=rereview_report_path,
            output_json_path=output_json_path,
            output_html_path=output_html_path,
            workflow_report_path=workflow_report_path or None,
        )
        return _html_result_page("看板生成结果", dashboard(payload))

    @app.post("/web/platform-bundle")
    def web_platform_bundle(output_path: str = Form(...)) -> HTMLResponse:
        payload = PathInput(input_path=output_path, output_path=output_path, fast_mode=True)
        return _html_result_page("平台资产导出结果", platform_bundle(payload))

    @app.post("/web/run-agent")
    def web_run_agent(
        cases_path: str = Form(...),
        standards_path: str = Form(""),
        feedback_path: str = Form(""),
        output_dir: str = Form(...),
        session_root: str = Form(...),
        sample_size: int = Form(50),
        seed: int = Form(7),
    ) -> HTMLResponse:
        payload = AgentInput(
            cases_path=cases_path,
            standards_path=standards_path or None,
            feedback_path=feedback_path or None,
            output_dir=output_dir,
            session_root=session_root,
            sample_size=sample_size,
            seed=seed,
        )
        return _html_result_page("完整 Agent 运行结果", run_agent(payload))

    @app.get("/run/prepare")
    def run_prepare(input_path: str, output_path: str, fast_mode: bool = True) -> HTMLResponse:
        return web_prepare(input_path=input_path, output_path=output_path, fast_mode=fast_mode)

    @app.get("/run/export-annotation")
    def run_export_annotation(input_path: str, output_path: str, fast_mode: bool = True) -> HTMLResponse:
        return web_export_annotation(input_path=input_path, output_path=output_path, fast_mode=fast_mode)

    @app.get("/run/evaluate")
    def run_evaluate(input_path: str, output_path: str, fast_mode: bool = True) -> HTMLResponse:
        return web_evaluate(input_path=input_path, output_path=output_path, fast_mode=fast_mode)

    @app.get("/run/rereview")
    def run_rereview(machine_results_path: str, human_labels_path: str, output_path: str) -> HTMLResponse:
        return web_rereview(
            machine_results_path=machine_results_path,
            human_labels_path=human_labels_path,
            output_path=output_path,
        )

    @app.get("/run/dashboard")
    def run_dashboard(
        rereview_report_path: str,
        output_json_path: str,
        output_html_path: str,
        workflow_report_path: str = "",
    ) -> HTMLResponse:
        return web_dashboard(
            rereview_report_path=rereview_report_path,
            output_json_path=output_json_path,
            output_html_path=output_html_path,
            workflow_report_path=workflow_report_path,
        )

    @app.get("/run/platform-bundle")
    def run_platform_bundle(output_path: str) -> HTMLResponse:
        return web_platform_bundle(output_path=output_path)

    @app.get("/run/run-agent")
    def run_full_agent(
        cases_path: str,
        output_dir: str,
        session_root: str,
        standards_path: str = "",
        feedback_path: str = "",
        sample_size: int = 50,
        seed: int = 7,
    ) -> HTMLResponse:
        return web_run_agent(
            cases_path=cases_path,
            standards_path=standards_path,
            feedback_path=feedback_path,
            output_dir=output_dir,
            session_root=session_root,
            sample_size=sample_size,
            seed=seed,
        )

    return app


app = create_app()
