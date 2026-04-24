from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .core import dump_json, to_jsonable


@dataclass
class PlatformTool:
    name: str
    tool_type: str
    purpose: str
    input_schema: dict[str, Any]
    output_schema: dict[str, Any]


@dataclass
class PlatformSkill:
    name: str
    objective: str
    invoke_when: str
    inputs: list[str]
    outputs: list[str]
    dependencies: list[str] = field(default_factory=list)


@dataclass
class PlatformAgent:
    name: str
    purpose: str
    skills: list[str]
    tools: list[str]
    standard_name: str
    task_name: str


@dataclass
class PlatformStandard:
    name: str
    version: str
    description: str
    annotation_template_sheet: str
    modules: list[str]


@dataclass
class PlatformTask:
    name: str
    task_type: str
    sample_source: str
    agent_name: str
    standard_name: str
    output_targets: list[str]


@dataclass
class SampleSet:
    name: str
    purpose: str
    update_source: str
    downstream_usage: list[str]


def build_yushang_platform_bundle() -> dict[str, Any]:
    tools = [
        PlatformTool(
            name="datapage_reader",
            tool_type="data_io",
            purpose="读取 DataPage 原始外呼数据与 Excel 多 sheet 内容。",
            input_schema={"path": "xlsx/csv file path"},
            output_schema={"rows": "list[dict]"},
        ),
        PlatformTool(
            name="tos_asr_fetcher",
            tool_type="mcp_or_api",
            purpose="拉取 TOS 上的音转字 JSON 并还原分角色对话。",
            input_schema={"source": "url or local json"},
            output_schema={"dialogue": "list[{role,text}]"},
        ),
        PlatformTool(
            name="annotation_template_exporter",
            tool_type="formatter",
            purpose="将原始数据导出为外呼实验评测模板格式。",
            input_schema={"calls": "prepared call list"},
            output_schema={"xlsx_path": "annotation sheet path"},
        ),
        PlatformTool(
            name="evaluation_result_writer",
            tool_type="result_io",
            purpose="写回规则机评、再评测 Diff 与看板数据。",
            input_schema={"results": "evaluation payload"},
            output_schema={"json_path": "saved report path"},
        ),
        PlatformTool(
            name="knowledge_base_reader",
            tool_type="knowledge",
            purpose="读取评测规则、goodcase、badcase 和经验样本集。",
            input_schema={"source": "rules or sample set"},
            output_schema={"knowledge_items": "list[dict]"},
        ),
    ]

    skills = [
        PlatformSkill(
            name="yushang-datapage-preprocess",
            objective="把 DataPage 原始外呼数据转成结构化通话样本和标注模板。",
            invoke_when="处理新的 datapage.xlsx、导出 AIDP/评测模板、解析 ASR 时调用。",
            inputs=["raw datapage export", "asr source"],
            outputs=["prepared calls", "annotation sheet"],
            dependencies=["datapage_reader", "tos_asr_fetcher", "annotation_template_exporter"],
        ),
        PlatformSkill(
            name="yushang-redline-scan",
            objective="扫描红线问题并做一票否决判断。",
            invoke_when="通话需要先做合规判定、红线召回、疑似敏感风险时调用。",
            inputs=["prepared call", "rubric"],
            outputs=["redline result", "risk flags"],
            dependencies=["knowledge_base_reader"],
        ),
        PlatformSkill(
            name="yushang-touch-eval",
            objective="评估触达维度，包括交互有效性、时效、频次与数据正确性。",
            invoke_when="需要计算触达得分、筛选无效外呼、评估可触达性时调用。",
            inputs=["prepared call", "rubric"],
            outputs=["touch score", "touch deductions"],
            dependencies=["knowledge_base_reader"],
        ),
        PlatformSkill(
            name="yushang-effect-eval",
            objective="评估效果维度，包括痛点匹配、转化策略、闭环和信息完整度。",
            invoke_when="需要评估转化质量或对齐人工精评效果判断时调用。",
            inputs=["prepared call", "rubric", "positive and negative cases"],
            outputs=["effect score", "effect deductions"],
            dependencies=["knowledge_base_reader"],
        ),
        PlatformSkill(
            name="yushang-speech-eval",
            objective="评估话术维度，包括表达、个性化、应答和交互体验。",
            invoke_when="需要做话术质检、识别模板化和交互问题时调用。",
            inputs=["prepared call", "rubric", "good and bad cases"],
            outputs=["speech score", "speech deductions"],
            dependencies=["knowledge_base_reader"],
        ),
        PlatformSkill(
            name="yushang-rereview-diff",
            objective="对比人评与机评，生成一致率、Diff 和再评测报告。",
            invoke_when="机评产出后需要做人工抽检、规则回标和迭代验证时调用。",
            inputs=["machine results", "human labels"],
            outputs=["agreement metrics", "diff cases", "rereview report"],
            dependencies=["evaluation_result_writer"],
        ),
    ]

    standard = PlatformStandard(
        name="育商外呼V2.0",
        version="2.0",
        description="基于红线+触达+效果+话术四模块的育商外呼评测标准。",
        annotation_template_sheet="外呼实验评测",
        modules=["红线", "触达", "效果", "话术"],
    )

    task = PlatformTask(
        name="日常机标评测",
        task_type="daily_eval",
        sample_source="SQL + datapage export",
        agent_name="育商外呼评测Agent",
        standard_name="育商外呼V2.0",
        output_targets=["机评平台", "AIDP", "再评测看板", "样本池"],
    )

    sample_sets = [
        SampleSet(
            name="正向经验集",
            purpose="沉淀优质话术、有效触达和高转化正例。",
            update_source="人工精标 + 再评测确认",
            downstream_usage=["Agent知识库", "PE迭代", "研发自测对照"],
        ),
        SampleSet(
            name="负向经验集",
            purpose="沉淀红线、低质话术、无效转化和失败案例。",
            update_source="人工精标 + Diff高分歧case",
            downstream_usage=["规则校准", "红线召回", "再评测抽检"],
        ),
    ]

    agent = PlatformAgent(
        name="育商外呼评测Agent",
        purpose="编排预处理、四模块评测、人工对比、再评测和结果回写。",
        skills=[skill.name for skill in skills],
        tools=[tool.name for tool in tools],
        standard_name=standard.name,
        task_name=task.name,
    )

    return {
        "agent": agent,
        "skills": skills,
        "tools": tools,
        "standard": standard,
        "task": task,
        "sample_sets": sample_sets,
    }


def write_platform_bundle(path: str) -> None:
    dump_json(path, build_yushang_platform_bundle())
