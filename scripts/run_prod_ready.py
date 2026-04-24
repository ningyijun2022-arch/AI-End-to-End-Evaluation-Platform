from pathlib import Path

from evaluation_claw.dashboard import write_dashboard_html, write_dashboard_payload
from evaluation_claw.pipeline import evaluate_calls, prepare_calls_from_table, write_evaluation_results
from evaluation_claw.rereview import write_rereview_report


RAW_PATH = "/Users/bytedance/Documents/trae_projects/evaluation claw/data/raw/育商大模型外呼评测.xlsx::实验商家数据"
HUMAN_PATH = "/Users/bytedance/Documents/trae_projects/evaluation claw/data/raw/育商大模型外呼评测.xlsx::实验商家（标准1.0-60s及以上）"
OUTPUT_DIR = Path("/Users/bytedance/Documents/trae_projects/evaluation claw/data/processed/web_runs/prod_ready")


def main() -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    results_path = OUTPUT_DIR / "rule_evaluations.json"
    rereview_path = OUTPUT_DIR / "rereview_report.json"
    dashboard_json_path = OUTPUT_DIR / "dashboard_data.json"
    dashboard_html_path = OUTPUT_DIR / "dashboard.html"
    workflow_report_path = OUTPUT_DIR / "workflow_report.json"

    calls = prepare_calls_from_table(RAW_PATH, allow_remote_fetch=False)
    results = evaluate_calls(calls)
    write_evaluation_results(results_path, results)

    write_rereview_report(results_path, HUMAN_PATH, rereview_path)
    write_dashboard_payload(rereview_path, dashboard_json_path, workflow_report_path)
    write_dashboard_html(dashboard_html_path, dashboard_json_path)

    print(results_path)
    print(rereview_path)
    print(dashboard_json_path)
    print(dashboard_html_path)


if __name__ == "__main__":
    main()
