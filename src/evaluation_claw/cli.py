from __future__ import annotations

import argparse
import json
from pathlib import Path
import uvicorn

from .core import (
    OpenAICompatibleLLM,
    build_exemplar_memory,
    compute_agreement,
    dump_json,
    dump_jsonl,
    load_cases,
    load_feedback,
    parse_markdown_standards,
    run_machine_evaluation,
    sample_cases,
    to_jsonable,
)
from .domain import build_default_rubric
from .dashboard import write_dashboard_html, write_dashboard_payload
from .evaluation_agent import EvaluationAgentConfig, run_evaluation_agent
from .platform_assets import write_platform_bundle
from .pipeline import (
    evaluate_calls,
    prepare_calls_from_table,
    write_annotation_sheet,
    write_evaluation_results,
    write_prepared_calls,
)
from .rereview import write_rereview_report


def cmd_parse_standards(args: argparse.Namespace) -> None:
    standards = parse_markdown_standards(args.input)
    if args.output:
        dump_json(args.output, standards)
    else:
        print(json.dumps(to_jsonable(standards), ensure_ascii=False, indent=2))


def cmd_normalize_cases(args: argparse.Namespace) -> None:
    cases = load_cases(args.input)
    dump_jsonl(args.output, cases)
    print(f"Wrote {len(cases)} normalized cases to {args.output}")


def cmd_morning_run(args: argparse.Namespace) -> None:
    standards = parse_markdown_standards(args.standards)
    cases = load_cases(args.cases)
    sampled = sample_cases(cases, args.sample_size, seed=args.seed)
    client = OpenAICompatibleLLM()
    evaluations = run_machine_evaluation(sampled, standards, [], client)
    payload = {
        "batch_type": "morning",
        "standards": standards,
        "sample_size": len(sampled),
        "case_ids": [case.case_id for case in sampled],
        "evaluations": evaluations,
    }
    dump_json(args.output, payload)
    print(f"Wrote morning batch with {len(sampled)} cases to {args.output}")


def cmd_build_memory(args: argparse.Namespace) -> None:
    case_lookup = {case.case_id: case for case in load_cases(args.cases)} if args.cases else {}
    feedback = load_feedback(args.feedback, case_lookup=case_lookup)
    exemplars = build_exemplar_memory(
        feedback,
        case_lookup,
        max_examples_per_label=args.max_examples_per_label,
    )
    dump_json(args.output, exemplars)
    print(f"Wrote {len(exemplars)} exemplars to {args.output}")


def cmd_nightly_run(args: argparse.Namespace) -> None:
    standards = parse_markdown_standards(args.standards)
    cases = load_cases(args.cases)
    case_lookup = {case.case_id: case for case in cases}
    feedback = load_feedback(args.feedback, case_lookup=case_lookup)
    exemplars = build_exemplar_memory(
        feedback,
        case_lookup,
        max_examples_per_label=args.max_examples_per_label,
    )
    morning = json.loads(Path(args.morning_batch).read_text(encoding="utf-8"))
    selected_ids = set(morning.get("case_ids", []))
    selected_cases = [case for case in cases if case.case_id in selected_ids]
    client = OpenAICompatibleLLM()
    evaluations = run_machine_evaluation(selected_cases, standards, exemplars, client)
    payload = {
        "batch_type": "nightly",
        "case_ids": [case.case_id for case in selected_cases],
        "evaluations": evaluations,
        "agreement": compute_agreement(evaluations, feedback),
        "exemplar_count": len(exemplars),
    }
    dump_json(args.output, payload)
    print(f"Wrote nightly batch with {len(selected_cases)} cases to {args.output}")


def cmd_run_agent(args: argparse.Namespace) -> None:
    session = run_evaluation_agent(
        EvaluationAgentConfig(
            session_root=args.session_root,
            raw_cases_path=args.cases,
            feedback_path=args.feedback,
            standards_path=args.standards,
            sample_size=args.sample_size,
            seed=args.seed,
            output_dir=args.output_dir,
        )
    )
    print(
        json.dumps(
            {
                "session_id": session.session_id,
                "agent_name": session.agent_name,
                "report_path": session.state.get("report_path"),
                "prepared_calls_path": session.state.get("prepared_calls_path"),
                "rule_evaluation_path": session.state.get("rule_evaluation_path"),
                "annotation_sheet_path": session.state.get("annotation_sheet_path"),
                "rereview_report_path": session.state.get("rereview_report_path"),
                "dashboard_json_path": session.state.get("dashboard_json_path"),
                "dashboard_html_path": session.state.get("dashboard_html_path"),
                "platform_bundle_path": session.state.get("platform_bundle_path"),
                "normalized_cases_path": session.state.get("normalized_cases_path"),
                "morning_batch_path": session.state.get("morning_batch_path"),
                "memory_path": session.state.get("memory_path"),
                "nightly_batch_path": session.state.get("nightly_batch_path"),
                "agreement": session.state.get("agreement"),
                "last_error": session.last_error,
            },
            ensure_ascii=False,
            indent=2,
        )
    )


def cmd_prepare_datapage(args: argparse.Namespace) -> None:
    calls = prepare_calls_from_table(args.input)
    write_prepared_calls(args.output, calls)
    print(f"Wrote {len(calls)} prepared calls to {args.output}")


def cmd_evaluate_datapage(args: argparse.Namespace) -> None:
    calls = prepare_calls_from_table(args.input)
    results = evaluate_calls(calls, rubric=build_default_rubric())
    write_evaluation_results(args.output, results)
    print(f"Wrote {len(results)} evaluation results to {args.output}")


def cmd_export_annotation_sheet(args: argparse.Namespace) -> None:
    calls = prepare_calls_from_table(args.input)
    write_annotation_sheet(args.output, calls)
    print(f"Wrote annotation sheet with {len(calls)} calls to {args.output}")


def cmd_rereview_report(args: argparse.Namespace) -> None:
    write_rereview_report(args.machine_results, args.human_labels, args.output)
    print(f"Wrote rereview report to {args.output}")


def cmd_build_dashboard(args: argparse.Namespace) -> None:
    write_dashboard_payload(args.rereview_report, args.output_json, args.workflow_report)
    write_dashboard_html(args.output_html, args.output_json)
    print(f"Wrote dashboard payload to {args.output_json}")
    print(f"Wrote dashboard html to {args.output_html}")


def cmd_export_platform_bundle(args: argparse.Namespace) -> None:
    write_platform_bundle(args.output)
    print(f"Wrote platform bundle to {args.output}")


def cmd_serve_web(args: argparse.Namespace) -> None:
    uvicorn.run(
        "evaluation_claw.webapp:app",
        host=args.host,
        port=args.port,
        reload=args.reload,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Evaluation Claw CLI")
    subparsers = parser.add_subparsers(dest="command", required=True)

    parse_standards = subparsers.add_parser("parse-standards")
    parse_standards.add_argument("--input", required=True)
    parse_standards.add_argument("--output")
    parse_standards.set_defaults(func=cmd_parse_standards)

    normalize_cases = subparsers.add_parser("normalize-cases")
    normalize_cases.add_argument("--input", required=True)
    normalize_cases.add_argument("--output", required=True)
    normalize_cases.set_defaults(func=cmd_normalize_cases)

    morning_run = subparsers.add_parser("morning-run")
    morning_run.add_argument("--standards", required=True)
    morning_run.add_argument("--cases", required=True)
    morning_run.add_argument("--sample-size", type=int, default=50)
    morning_run.add_argument("--seed", type=int, default=7)
    morning_run.add_argument("--output", required=True)
    morning_run.set_defaults(func=cmd_morning_run)

    build_memory = subparsers.add_parser("build-memory")
    build_memory.add_argument("--feedback", required=True)
    build_memory.add_argument("--output", required=True)
    build_memory.add_argument("--cases")
    build_memory.add_argument("--max-examples-per-label", type=int, default=3)
    build_memory.set_defaults(func=cmd_build_memory)

    nightly_run = subparsers.add_parser("nightly-run")
    nightly_run.add_argument("--standards", required=True)
    nightly_run.add_argument("--cases", required=True)
    nightly_run.add_argument("--feedback", required=True)
    nightly_run.add_argument("--morning-batch", required=True)
    nightly_run.add_argument("--output", required=True)
    nightly_run.add_argument("--max-examples-per-label", type=int, default=3)
    nightly_run.set_defaults(func=cmd_nightly_run)

    run_agent = subparsers.add_parser("run-agent")
    run_agent.add_argument("--cases", required=True)
    run_agent.add_argument("--standards")
    run_agent.add_argument("--feedback")
    run_agent.add_argument("--sample-size", type=int, default=50)
    run_agent.add_argument("--seed", type=int, default=7)
    run_agent.add_argument("--output-dir", default="data/processed/agent_runs")
    run_agent.add_argument("--session-root", default=".agent_sessions")
    run_agent.set_defaults(func=cmd_run_agent)

    prepare_datapage = subparsers.add_parser("prepare-datapage")
    prepare_datapage.add_argument("--input", required=True)
    prepare_datapage.add_argument("--output", required=True)
    prepare_datapage.set_defaults(func=cmd_prepare_datapage)

    evaluate_datapage = subparsers.add_parser("evaluate-datapage")
    evaluate_datapage.add_argument("--input", required=True)
    evaluate_datapage.add_argument("--output", required=True)
    evaluate_datapage.set_defaults(func=cmd_evaluate_datapage)

    export_annotation_sheet = subparsers.add_parser("export-annotation-sheet")
    export_annotation_sheet.add_argument("--input", required=True)
    export_annotation_sheet.add_argument("--output", required=True)
    export_annotation_sheet.set_defaults(func=cmd_export_annotation_sheet)

    rereview_report = subparsers.add_parser("rereview-report")
    rereview_report.add_argument("--machine-results", required=True)
    rereview_report.add_argument("--human-labels", required=True)
    rereview_report.add_argument("--output", required=True)
    rereview_report.set_defaults(func=cmd_rereview_report)

    build_dashboard = subparsers.add_parser("build-dashboard")
    build_dashboard.add_argument("--rereview-report", required=True)
    build_dashboard.add_argument("--output-json", required=True)
    build_dashboard.add_argument("--output-html", required=True)
    build_dashboard.add_argument("--workflow-report")
    build_dashboard.set_defaults(func=cmd_build_dashboard)

    export_platform_bundle = subparsers.add_parser("export-platform-bundle")
    export_platform_bundle.add_argument("--output", required=True)
    export_platform_bundle.set_defaults(func=cmd_export_platform_bundle)

    serve_web = subparsers.add_parser("serve-web")
    serve_web.add_argument("--host", default="127.0.0.1")
    serve_web.add_argument("--port", type=int, default=8000)
    serve_web.add_argument("--reload", action="store_true")
    serve_web.set_defaults(func=cmd_serve_web)

    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
