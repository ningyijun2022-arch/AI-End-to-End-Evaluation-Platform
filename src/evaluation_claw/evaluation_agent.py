from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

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
)
from .dashboard import write_dashboard_html, write_dashboard_payload
from .domain import build_default_rubric
from .platform_assets import write_platform_bundle
from .pipeline import evaluate_calls, prepare_calls_from_table, write_evaluation_results, write_prepared_calls
from .rereview import write_rereview_report
from .runtime import AgentSession, FileSessionStore, PlannerDecision, RuntimeEngine, ToolCall, ToolRegistry


@dataclass
class EvaluationAgentConfig:
    session_root: str
    raw_cases_path: str
    feedback_path: Optional[str] = None
    standards_path: Optional[str] = None
    sample_size: int = 50
    seed: int = 7
    output_dir: str = "data/processed/agent_runs"


def build_evaluation_tool_registry() -> ToolRegistry:
    registry = ToolRegistry()

    def normalize_cases_tool(arguments: dict[str, Any], session: AgentSession) -> dict[str, Any]:
        cases = load_cases(arguments["input"])
        output_path = arguments["output"]
        dump_jsonl(output_path, cases)
        session.state["normalized_cases_path"] = output_path
        session.state["normalized_case_count"] = len(cases)
        return {"output_path": output_path, "case_count": len(cases)}

    def prepare_datapage_tool(arguments: dict[str, Any], session: AgentSession) -> dict[str, Any]:
        calls = prepare_calls_from_table(arguments["input"], allow_remote_fetch=False)
        output_path = arguments["output"]
        write_prepared_calls(output_path, calls)
        session.state["prepared_calls_path"] = output_path
        session.state["prepared_call_count"] = len(calls)
        return {"output_path": output_path, "call_count": len(calls)}

    def evaluate_datapage_tool(arguments: dict[str, Any], session: AgentSession) -> dict[str, Any]:
        calls = prepare_calls_from_table(arguments["input"], allow_remote_fetch=False)
        results = evaluate_calls(calls, rubric=build_default_rubric())
        output_path = arguments["output"]
        write_evaluation_results(output_path, results)
        session.state["rule_evaluation_path"] = output_path
        session.state["rule_evaluation_count"] = len(results)
        low_conf_count = sum(
            1
            for item in results
            if any(flag.endswith("建议人工确认") or "人工确认" in flag for flag in item.flags)
        )
        session.state["low_confidence_count"] = low_conf_count
        return {"output_path": output_path, "result_count": len(results), "low_confidence_count": low_conf_count}

    def export_annotation_sheet_tool(arguments: dict[str, Any], session: AgentSession) -> dict[str, Any]:
        calls = prepare_calls_from_table(arguments["input"], allow_remote_fetch=False)
        from .pipeline import write_annotation_sheet

        output_path = arguments["output"]
        write_annotation_sheet(output_path, calls)
        session.state["annotation_sheet_path"] = output_path
        return {"output_path": output_path, "row_count": len(calls)}

    def rereview_report_tool(arguments: dict[str, Any], session: AgentSession) -> dict[str, Any]:
        output_path = arguments["output"]
        write_rereview_report(arguments["machine_results"], arguments["human_labels"], output_path)
        session.state["rereview_report_path"] = output_path
        return {"output_path": output_path}

    def build_dashboard_tool(arguments: dict[str, Any], session: AgentSession) -> dict[str, Any]:
        output_json = arguments["output_json"]
        output_html = arguments["output_html"]
        write_dashboard_payload(arguments["rereview_report"], output_json, arguments.get("workflow_report"))
        write_dashboard_html(output_html, output_json)
        session.state["dashboard_json_path"] = output_json
        session.state["dashboard_html_path"] = output_html
        return {"output_json": output_json, "output_html": output_html}

    def export_platform_bundle_tool(arguments: dict[str, Any], session: AgentSession) -> dict[str, Any]:
        output_path = arguments["output"]
        write_platform_bundle(output_path)
        session.state["platform_bundle_path"] = output_path
        return {"output_path": output_path}

    def parse_standards_tool(arguments: dict[str, Any], session: AgentSession) -> dict[str, Any]:
        standards = parse_markdown_standards(arguments["input"])
        output_path = arguments["output"]
        dump_json(output_path, standards)
        session.state["standards_path"] = arguments["input"]
        session.state["standards_json_path"] = output_path
        session.state["dimensions"] = [dimension.name for dimension in standards.dimensions]
        return {"output_path": output_path, "dimension_count": len(standards.dimensions)}

    def morning_batch_tool(arguments: dict[str, Any], session: AgentSession) -> dict[str, Any]:
        standards = parse_markdown_standards(arguments["standards"])
        cases = load_cases(arguments["cases"])
        sampled = sample_cases(cases, int(arguments["sample_size"]), seed=int(arguments.get("seed", 7)))
        evaluations = run_machine_evaluation(sampled, standards, [], OpenAICompatibleLLM())
        payload = {
            "batch_type": "morning",
            "case_ids": [case.case_id for case in sampled],
            "sample_size": len(sampled),
            "evaluations": evaluations,
        }
        dump_json(arguments["output"], payload)
        session.state["morning_batch_path"] = arguments["output"]
        session.state["morning_case_ids"] = payload["case_ids"]
        return {"output_path": arguments["output"], "case_count": len(sampled)}

    def build_memory_tool(arguments: dict[str, Any], session: AgentSession) -> dict[str, Any]:
        case_lookup = {case.case_id: case for case in load_cases(arguments["cases"])}
        feedback = load_feedback(arguments["feedback"], case_lookup=case_lookup)
        exemplars = build_exemplar_memory(
            feedback,
            case_lookup,
            max_examples_per_label=int(arguments.get("max_examples_per_label", 3)),
        )
        dump_json(arguments["output"], exemplars)
        session.state["memory_path"] = arguments["output"]
        session.state["feedback_count"] = len(feedback)
        session.state["exemplar_count"] = len(exemplars)
        return {"output_path": arguments["output"], "exemplar_count": len(exemplars)}

    def nightly_batch_tool(arguments: dict[str, Any], session: AgentSession) -> dict[str, Any]:
        standards = parse_markdown_standards(arguments["standards"])
        cases = load_cases(arguments["cases"])
        case_lookup = {case.case_id: case for case in cases}
        feedback = load_feedback(arguments["feedback"], case_lookup=case_lookup)
        exemplars = build_exemplar_memory(
            feedback,
            case_lookup,
            max_examples_per_label=int(arguments.get("max_examples_per_label", 3)),
        )
        selected_ids = set(session.state.get("morning_case_ids", []))
        selected_cases = [case for case in cases if case.case_id in selected_ids]
        evaluations = run_machine_evaluation(selected_cases, standards, exemplars, OpenAICompatibleLLM())
        payload = {
            "batch_type": "nightly",
            "case_ids": [case.case_id for case in selected_cases],
            "evaluations": evaluations,
            "agreement": compute_agreement(evaluations, feedback),
            "exemplar_count": len(exemplars),
        }
        dump_json(arguments["output"], payload)
        session.state["nightly_batch_path"] = arguments["output"]
        session.state["agreement"] = payload["agreement"]
        return {
            "output_path": arguments["output"],
            "agreement": payload["agreement"],
        }

    def summarize_workflow_tool(arguments: dict[str, Any], session: AgentSession) -> dict[str, Any]:
        report = {
            "session_id": session.session_id,
            "normalized_cases_path": session.state.get("normalized_cases_path"),
            "normalized_case_count": session.state.get("normalized_case_count", 0),
            "prepared_calls_path": session.state.get("prepared_calls_path"),
            "prepared_call_count": session.state.get("prepared_call_count", 0),
            "rule_evaluation_path": session.state.get("rule_evaluation_path"),
            "rule_evaluation_count": session.state.get("rule_evaluation_count", 0),
            "low_confidence_count": session.state.get("low_confidence_count", 0),
            "annotation_sheet_path": session.state.get("annotation_sheet_path"),
            "standards_json_path": session.state.get("standards_json_path"),
            "morning_batch_path": session.state.get("morning_batch_path"),
            "memory_path": session.state.get("memory_path"),
            "nightly_batch_path": session.state.get("nightly_batch_path"),
            "rereview_report_path": session.state.get("rereview_report_path"),
            "dashboard_json_path": session.state.get("dashboard_json_path"),
            "dashboard_html_path": session.state.get("dashboard_html_path"),
            "platform_bundle_path": session.state.get("platform_bundle_path"),
            "feedback_count": session.state.get("feedback_count", 0),
            "exemplar_count": session.state.get("exemplar_count", 0),
            "agreement": session.state.get("agreement", {}),
            "notes": arguments.get("notes", ""),
        }
        output_path = arguments["output"]
        dump_json(output_path, report)
        session.state["report_path"] = output_path
        return {"output_path": output_path}

    registry.register("normalize_cases", "Normalize raw datapage records into case JSONL.", normalize_cases_tool)
    registry.register("prepare_datapage", "Preprocess datapage rows into structured call objects.", prepare_datapage_tool)
    registry.register("evaluate_datapage", "Run the four-module rule-based evaluation pipeline.", evaluate_datapage_tool)
    registry.register("export_annotation_sheet", "Export prepared data into the annotation xlsx template.", export_annotation_sheet_tool)
    registry.register("rereview_report", "Compare machine and human evaluation results.", rereview_report_tool)
    registry.register("build_dashboard", "Build rereview dashboard payload and html.", build_dashboard_tool)
    registry.register("export_platform_bundle", "Export platform-ready agent, skill, tool and task assets.", export_platform_bundle_tool)
    registry.register("parse_standards", "Parse markdown rubric into structured standards.", parse_standards_tool)
    registry.register("create_morning_batch", "Sample cases and run morning machine evaluation.", morning_batch_tool)
    registry.register("build_memory", "Convert human labels into exemplar memory.", build_memory_tool)
    registry.register("create_nightly_batch", "Re-evaluate morning cases with fresh human exemplars.", nightly_batch_tool)
    registry.register("summarize_workflow", "Write a final workflow report.", summarize_workflow_tool)
    return registry


class EvaluationWorkflowPlanner:
    def __init__(self, config: EvaluationAgentConfig) -> None:
        self.config = config

    def decide(self, session: AgentSession, tools: ToolRegistry) -> PlannerDecision:
        output_dir = Path(self.config.output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)

        if "prepared_calls_path" not in session.state:
            return PlannerDecision(
                status="continue",
                assistant_message="先读取 datapage 原始数据，完成业务字段拆解、时间转换和对话结构化。",
                tool_calls=[
                    ToolCall(
                        name="prepare_datapage",
                        arguments={
                            "input": self.config.raw_cases_path,
                            "output": str(output_dir / "prepared_calls.jsonl"),
                        },
                    )
                ],
            )

        if "rule_evaluation_path" not in session.state:
            return PlannerDecision(
                status="continue",
                assistant_message="按红线+触达+效果+话术四模块先跑一轮规则机评，并打出低置信度标记。",
                tool_calls=[
                    ToolCall(
                        name="evaluate_datapage",
                        arguments={
                            "input": self.config.raw_cases_path,
                            "output": str(output_dir / "rule_evaluations.json"),
                        },
                    )
                ],
            )

        if "annotation_sheet_path" not in session.state:
            return PlannerDecision(
                status="continue",
                assistant_message="把原始数据导出成外呼实验评测模板，方便 AIDP 和人工精评复用。",
                tool_calls=[
                    ToolCall(
                        name="export_annotation_sheet",
                        arguments={
                            "input": self.config.raw_cases_path,
                            "output": str(output_dir / "外呼实验评测_自动生成.xlsx"),
                        },
                    )
                ],
            )

        if "normalized_cases_path" not in session.state:
            return PlannerDecision(
                status="continue",
                assistant_message="保留统一 case 归一化结果，兼容旧版抽样与 exemplar 链路。",
                tool_calls=[
                    ToolCall(
                        name="normalize_cases",
                        arguments={
                            "input": self.config.raw_cases_path,
                            "output": str(output_dir / "normalized_cases.jsonl"),
                        },
                    )
                ],
            )

        if self.config.feedback_path and "rereview_report_path" not in session.state:
            return PlannerDecision(
                status="continue",
                assistant_message="生成人机一致率和 Diff 再评测报告，支撑规则迭代与效果复盘。",
                tool_calls=[
                    ToolCall(
                        name="rereview_report",
                        arguments={
                            "machine_results": str(output_dir / "rule_evaluations.json"),
                            "human_labels": self.config.feedback_path,
                            "output": str(output_dir / "rereview_report.json"),
                        },
                    )
                ],
            )

        if "platform_bundle_path" not in session.state:
            return PlannerDecision(
                status="continue",
                assistant_message="导出平台接入所需的 Agent、Skill、Tool、Task 和 SampleSet 配置资产。",
                tool_calls=[
                    ToolCall(
                        name="export_platform_bundle",
                        arguments={
                            "output": str(output_dir / "platform_bundle.json"),
                        },
                    )
                ],
            )

        if self.config.standards_path and "standards_json_path" not in session.state:
            return PlannerDecision(
                status="continue",
                assistant_message="读取并结构化评测标准，作为稳定 rubric。",
                tool_calls=[
                    ToolCall(
                        name="parse_standards",
                        arguments={
                            "input": self.config.standards_path,
                            "output": str(output_dir / "standards.json"),
                        },
                    )
                ],
            )

        if not self.config.standards_path:
            return PlannerDecision(
                status="awaiting_input",
                assistant_message="缺少评测标准文件，无法继续生成 morning batch。请提供 markdown 评测标准。",
            )

        if "morning_batch_path" not in session.state:
            return PlannerDecision(
                status="continue",
                assistant_message="生成 morning batch，给固定数量 case 做首轮机评。",
                tool_calls=[
                    ToolCall(
                        name="create_morning_batch",
                        arguments={
                            "standards": self.config.standards_path,
                            "cases": self.config.raw_cases_path,
                            "sample_size": self.config.sample_size,
                            "seed": self.config.seed,
                            "output": str(output_dir / "morning_batch.json"),
                        },
                    )
                ],
            )

        if self.config.feedback_path and "memory_path" not in session.state:
            return PlannerDecision(
                status="continue",
                assistant_message="读取人工标注表，沉淀熟练工经验为 exemplar memory。",
                tool_calls=[
                    ToolCall(
                        name="build_memory",
                        arguments={
                            "feedback": self.config.feedback_path,
                            "cases": self.config.raw_cases_path,
                            "output": str(output_dir / "exemplars.json"),
                            "max_examples_per_label": 3,
                        },
                    )
                ],
            )

        if self.config.feedback_path and "nightly_batch_path" not in session.state:
            return PlannerDecision(
                status="continue",
                assistant_message="对同一批 case 做夜间二次机评，并计算与人工的一致率。",
                tool_calls=[
                    ToolCall(
                        name="create_nightly_batch",
                        arguments={
                            "standards": self.config.standards_path,
                            "cases": self.config.raw_cases_path,
                            "feedback": self.config.feedback_path,
                            "output": str(output_dir / "nightly_batch.json"),
                            "max_examples_per_label": 3,
                        },
                    )
                ],
            )

        if self.config.feedback_path and "dashboard_html_path" not in session.state:
            return PlannerDecision(
                status="continue",
                assistant_message="生成再评测看板数据和静态页面，便于展示一致率、Diff 和迭代效果。",
                tool_calls=[
                    ToolCall(
                        name="build_dashboard",
                        arguments={
                            "rereview_report": str(output_dir / "rereview_report.json"),
                            "workflow_report": str(output_dir / "workflow_report.json"),
                            "output_json": str(output_dir / "dashboard_data.json"),
                            "output_html": str(output_dir / "dashboard.html"),
                        },
                    )
                ],
            )

        if "report_path" not in session.state:
            return PlannerDecision(
                status="continue",
                assistant_message="汇总整个评测流程，输出最终运行报告。",
                tool_calls=[
                    ToolCall(
                        name="summarize_workflow",
                        arguments={
                            "output": str(output_dir / "workflow_report.json"),
                            "notes": "datapage 视为原始数据表；人工评测表视为反馈金标。",
                        },
                    )
                ],
            )

        return PlannerDecision(
            status="done",
            assistant_message="评测 agent 本轮已跑完：底座、数据流、反馈回灌和报告都已完成。",
        )


def run_evaluation_agent(config: EvaluationAgentConfig) -> AgentSession:
    store = FileSessionStore(config.session_root)
    session = store.create_session(
        agent_name="evaluation_claw",
        metadata={
            "raw_cases_path": config.raw_cases_path,
            "feedback_path": config.feedback_path,
            "standards_path": config.standards_path,
            "sample_size": config.sample_size,
            "seed": config.seed,
        },
    )
    planner = EvaluationWorkflowPlanner(config)
    engine = RuntimeEngine(build_evaluation_tool_registry(), store)
    return engine.run(planner, session=session)
