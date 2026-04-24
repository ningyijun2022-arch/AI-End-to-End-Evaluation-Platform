from __future__ import annotations

from collections import defaultdict
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
import json
import os
from pathlib import Path
import random
import re
from typing import Any, Optional, Union

import httpx
import pandas as pd


CASE_ID_ALIASES = [
    "case_id",
    "caseid",
    "id",
    "record_id",
    "notify_task_id",
    "diagnose_task_id",
    "plan_key",
    "样本id",
    "case编号",
]
TRANSCRIPT_ALIASES = [
    "transcript",
    "conversation",
    "dialogue",
    "content",
    "text",
    "call_text",
    "录音转写",
    "文本",
    "对话内容",
]
DIMENSION_ALIASES = [
    "dimension",
    "metric",
    "rubric_dimension",
    "维度",
    "评测维度",
    "评测项",
]
LABEL_ALIASES = [
    "label",
    "result",
    "judgement",
    "judge_result",
    "结果",
    "判定",
    "标签",
    "是否通过",
]
REASON_ALIASES = ["reason", "comment", "rationale", "judge_reason", "原因", "备注", "说明"]
ANNOTATOR_ALIASES = ["annotated_by", "annotator", "reviewer", "operator", "标注人", "评测人"]
ANNOTATED_AT_ALIASES = ["annotated_at", "updated_at", "created_at", "annotation_time", "标注时间", "评测时间"]
WEIGHT_RE = re.compile(r"weight\s*[:=]\s*(\d+(?:\.\d+)?)", re.IGNORECASE)
JSON_RE = re.compile(r"\{.*\}", re.DOTALL)
PROMPT_VERSION = "v1"
STRUCTURED_TEXT_KEYS = {
    "content",
    "text",
    "message",
    "value",
    "asr",
    "transcript",
    "dialogue",
    "conversation",
    "utterance",
    "agent",
    "user",
    "assistant",
}


@dataclass
class DimensionStandard:
    name: str
    guidance: list[str]
    weight: float = 1.0


@dataclass
class EvaluationStandardSet:
    title: str
    dimensions: list[DimensionStandard]
    source_path: Optional[str] = None


@dataclass
class CaseRecord:
    case_id: str
    transcript: str
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class HumanFeedback:
    case_id: str
    dimension: str
    label: str
    reason: str
    annotated_by: str
    annotated_at: str
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class Exemplar:
    dimension: str
    label: str
    case_id: str
    transcript: str
    reason: str
    source_annotator: str
    annotated_at: str


@dataclass
class DimensionResult:
    name: str
    label: str
    score: float
    reason: str


@dataclass
class MachineEvaluation:
    case_id: str
    dimensions: list[DimensionResult]
    summary: str
    generated_at: str
    prompt_version: str = PROMPT_VERSION
    raw_response: Optional[dict[str, Any]] = None


def utc_now() -> str:
    return datetime.utcnow().replace(microsecond=0).isoformat() + "Z"


def to_jsonable(value: Any) -> Any:
    if hasattr(value, "__dataclass_fields__"):
        return to_jsonable(asdict(value))
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if hasattr(value, "item") and callable(getattr(value, "item")):
        try:
            return value.item()
        except Exception:
            pass
    if isinstance(value, list):
        return [to_jsonable(item) for item in value]
    if isinstance(value, dict):
        return {key: to_jsonable(item) for key, item in value.items()}
    return value


def dump_json(path: Union[str, Path], payload: object) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(to_jsonable(payload), ensure_ascii=False, indent=2), encoding="utf-8")


def dump_jsonl(path: Union[str, Path], rows: list[object]) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    content = "\n".join(json.dumps(to_jsonable(row), ensure_ascii=False) for row in rows)
    target.write_text(content + ("\n" if content else ""), encoding="utf-8")


def _split_sheet_path(path: Union[str, Path]) -> tuple[Path, Optional[str]]:
    raw = str(path)
    if "::" in raw:
        file_path, sheet_name = raw.split("::", 1)
        return Path(file_path), sheet_name
    return Path(path), None


def load_table(path: Union[str, Path]) -> pd.DataFrame:
    source, sheet_name = _split_sheet_path(path)
    suffix = source.suffix.lower()
    if suffix in {".xlsx", ".xls"}:
        return pd.read_excel(source, sheet_name=sheet_name or 0)
    if suffix == ".csv":
        return pd.read_csv(source)
    if suffix in {".jsonl", ".ndjson"}:
        rows = [json.loads(line) for line in source.read_text(encoding="utf-8").splitlines() if line.strip()]
        return pd.DataFrame(rows)
    raise ValueError(f"Unsupported file type: {suffix}")


def _match_value(row: dict[str, Any], aliases: list[str], default: str = "") -> str:
    lowered = {str(key).strip().lower(): value for key, value in row.items()}
    for alias in aliases:
        if alias in lowered and pd.notna(lowered[alias]):
            return str(lowered[alias]).strip()
    return default


def _looks_like_url(value: str) -> bool:
    return value.startswith("http://") or value.startswith("https://")


def _extract_text_segments(value: Any) -> list[str]:
    if isinstance(value, str):
        text = value.strip()
        if not text or _looks_like_url(text):
            return []
        return [text]
    if isinstance(value, list):
        items: list[str] = []
        for item in value:
            items.extend(_extract_text_segments(item))
        return items
    if isinstance(value, dict):
        items: list[str] = []
        prioritized_keys = [
            key for key in value.keys() if str(key).strip().lower() in STRUCTURED_TEXT_KEYS
        ]
        keys_to_walk = prioritized_keys or list(value.keys())
        for key in keys_to_walk:
            items.extend(_extract_text_segments(value[key]))
        return items
    return []


def _normalize_transcript(raw_value: Any) -> str:
    if pd.isna(raw_value):
        return ""
    if isinstance(raw_value, (dict, list)):
        segments = _extract_text_segments(raw_value)
        return "\n".join(segment for segment in segments if segment).strip()
    text = str(raw_value).strip()
    if not text:
        return ""
    if text.startswith("{") or text.startswith("["):
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            return text
        segments = _extract_text_segments(parsed)
        return "\n".join(segment for segment in segments if segment).strip()
    return text


def load_cases(path: Union[str, Path]) -> list[CaseRecord]:
    frame = load_table(path).fillna("")
    records: list[CaseRecord] = []
    reserved = set(CASE_ID_ALIASES + TRANSCRIPT_ALIASES)
    for index, row in enumerate(frame.to_dict(orient="records"), start=1):
        case_id = _match_value(
            row,
            CASE_ID_ALIASES,
            default=f"case-{index}",
        )
        transcript_source = ""
        for alias in TRANSCRIPT_ALIASES:
            lowered = {str(key).strip().lower(): value for key, value in row.items()}
            if alias in lowered and pd.notna(lowered[alias]):
                transcript_source = lowered[alias]
                break
        transcript = _normalize_transcript(transcript_source)
        if not transcript:
            continue
        metadata = {
            key: value
            for key, value in row.items()
            if str(key).strip().lower() not in reserved
        }
        records.append(CaseRecord(case_id=case_id, transcript=transcript, metadata=metadata))
    return records


def load_feedback(path: Union[str, Path], case_lookup: Optional[dict[str, CaseRecord]] = None) -> list[HumanFeedback]:
    frame = load_table(path).fillna("")
    feedback: list[HumanFeedback] = []
    for index, row in enumerate(frame.to_dict(orient="records"), start=1):
        case_id = _match_value(row, CASE_ID_ALIASES, default=f"case-{index}")
        metadata = dict(row)
        if case_lookup and case_id in case_lookup:
            metadata.setdefault("transcript", case_lookup[case_id].transcript)
        feedback.append(
            HumanFeedback(
                case_id=case_id,
                dimension=_match_value(row, DIMENSION_ALIASES, default="overall"),
                label=_match_value(row, LABEL_ALIASES, default="unknown"),
                reason=_match_value(row, REASON_ALIASES),
                annotated_by=_match_value(row, ANNOTATOR_ALIASES, default="human_reviewer"),
                annotated_at=_match_value(row, ANNOTATED_AT_ALIASES),
                metadata=metadata,
            )
        )
    return feedback


def parse_markdown_standards(path: Union[str, Path]) -> EvaluationStandardSet:
    source = Path(path)
    text = source.read_text(encoding="utf-8")
    title = source.stem
    dimensions: list[DimensionStandard] = []
    current_name: Optional[str] = None
    current_guidance: list[str] = []
    current_weight = 1.0

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("# ") and title == source.stem:
            title = line[2:].strip()
            continue
        if line.startswith("## "):
            if current_name:
                dimensions.append(
                    DimensionStandard(
                        name=current_name,
                        guidance=current_guidance or ["No explicit guidance provided."],
                        weight=current_weight,
                    )
                )
            current_name = line[3:].strip()
            current_guidance = []
            current_weight = 1.0
            continue
        weight_match = WEIGHT_RE.search(line)
        if weight_match:
            current_weight = float(weight_match.group(1))
        if line.startswith(("- ", "* ")):
            current_guidance.append(line[2:].strip())
        else:
            current_guidance.append(line)

    if current_name:
        dimensions.append(
            DimensionStandard(
                name=current_name,
                guidance=current_guidance or ["No explicit guidance provided."],
                weight=current_weight,
            )
        )

    if not dimensions:
        raise ValueError("No dimensions found. Use markdown headings like '## Accuracy'.")
    return EvaluationStandardSet(title=title, dimensions=dimensions, source_path=str(source))


def build_exemplar_memory(
    feedback: list[HumanFeedback],
    case_lookup: dict[str, CaseRecord],
    *,
    max_examples_per_label: int = 3,
) -> list[Exemplar]:
    grouped: dict[tuple[str, str], list[HumanFeedback]] = defaultdict(list)
    for item in feedback:
        grouped[(item.dimension, item.label)].append(item)

    exemplars: list[Exemplar] = []
    for (dimension, label), items in grouped.items():
        ranked = sorted(items, key=lambda item: item.annotated_at or "", reverse=True)
        for item in ranked[:max_examples_per_label]:
            transcript = item.metadata.get("transcript", "")
            if not transcript and item.case_id in case_lookup:
                transcript = case_lookup[item.case_id].transcript
            exemplars.append(
                Exemplar(
                    dimension=dimension,
                    label=label,
                    case_id=item.case_id,
                    transcript=transcript,
                    reason=item.reason,
                    source_annotator=item.annotated_by,
                    annotated_at=item.annotated_at,
                )
            )
    return exemplars


def sample_cases(cases: list[CaseRecord], sample_size: int, *, seed: int = 7) -> list[CaseRecord]:
    if sample_size >= len(cases):
        return list(cases)
    rng = random.Random(seed)
    return rng.sample(cases, sample_size)


def build_user_prompt(case: CaseRecord, standards: EvaluationStandardSet, exemplars: list[Exemplar]) -> str:
    dimension_lines: list[str] = []
    for dimension in standards.dimensions:
        dimension_lines.append(f"Dimension: {dimension.name}")
        dimension_lines.append(f"Weight: {dimension.weight}")
        for item in dimension.guidance:
            dimension_lines.append(f"- {item}")

    exemplar_lines: list[str] = []
    for exemplar in exemplars:
        exemplar_lines.extend(
            [
                f"Dimension: {exemplar.dimension}",
                f"Label: {exemplar.label}",
                f"Case ID: {exemplar.case_id}",
                f"Transcript: {exemplar.transcript}",
                f"Human reason: {exemplar.reason}",
                "---",
            ]
        )

    return "\n".join(
        [
            "You are evaluating an outbound-call LLM case.",
            "Return JSON only.",
            "Required JSON schema:",
            '{"summary": "...", "dimensions": [{"name": "...", "label": "pass/fail/other", "score": 0-1, "reason": "..."}]}',
            "",
            "Rubric:",
            *dimension_lines,
            "",
            "Human exemplars:",
            *(exemplar_lines or ["No exemplars available."]),
            "",
            f"Case ID: {case.case_id}",
            f"Transcript: {case.transcript}",
        ]
    )


class OpenAICompatibleLLM:
    def __init__(
        self,
        *,
        base_url: Optional[str] = None,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
    ) -> None:
        self.base_url = (base_url or os.getenv("EVAL_CLAW_BASE_URL") or "").rstrip("/")
        self.api_key = api_key or os.getenv("EVAL_CLAW_API_KEY") or ""
        self.model = model or os.getenv("EVAL_CLAW_MODEL") or ""

    @property
    def is_configured(self) -> bool:
        return bool(self.base_url and self.api_key and self.model)

    def complete_json(self, *, system_prompt: str, user_prompt: str, temperature: float = 0.0) -> dict[str, Any]:
        if not self.is_configured:
            raise RuntimeError("LLM client is not configured.")
        response = httpx.post(
            f"{self.base_url}/chat/completions",
            headers={"Authorization": f"Bearer {self.api_key}"},
            json={
                "model": self.model,
                "temperature": temperature,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
            },
            timeout=90.0,
        )
        response.raise_for_status()
        payload = response.json()
        content = payload["choices"][0]["message"]["content"]
        if isinstance(content, list):
            content = "\n".join(chunk.get("text", "") for chunk in content if isinstance(chunk, dict))
        if isinstance(content, dict):
            return content
        if not isinstance(content, str):
            raise ValueError("Unsupported response content type.")
        match = JSON_RE.search(content)
        if not match:
            raise ValueError("Model response does not contain JSON.")
        return json.loads(match.group(0))


def run_machine_evaluation(
    cases: list[CaseRecord],
    standards: EvaluationStandardSet,
    exemplars: list[Exemplar],
    client: OpenAICompatibleLLM,
) -> list[MachineEvaluation]:
    grouped_exemplars: dict[str, list[Exemplar]] = defaultdict(list)
    for exemplar in exemplars:
        grouped_exemplars[exemplar.dimension].append(exemplar)

    system_prompt = (
        "You are a strict QA evaluator. Follow the rubric closely, use human exemplars as preference hints, "
        "and do not invent dimensions that are absent from the rubric."
    )
    results: list[MachineEvaluation] = []

    for case in cases:
        active_exemplars: list[Exemplar] = []
        for dimension in standards.dimensions:
            active_exemplars.extend(grouped_exemplars.get(dimension.name, [])[:2])

        if client.is_configured:
            raw = client.complete_json(
                system_prompt=system_prompt,
                user_prompt=build_user_prompt(case, standards, active_exemplars),
            )
            dimensions = [
                DimensionResult(
                    name=item.get("name", "overall"),
                    label=item.get("label", "unknown"),
                    score=float(item.get("score", 0.0)),
                    reason=item.get("reason", ""),
                )
                for item in raw.get("dimensions", [])
            ]
            summary = raw.get("summary", "")
        else:
            raw = {
                "dry_run": True,
                "prompt": build_user_prompt(case, standards, active_exemplars),
            }
            dimensions = [
                DimensionResult(
                    name=dimension.name,
                    label="pending",
                    score=0.0,
                    reason="LLM client not configured.",
                )
                for dimension in standards.dimensions
            ]
            summary = "Dry run only. Configure the model endpoint to get machine labels."

        results.append(
            MachineEvaluation(
                case_id=case.case_id,
                dimensions=dimensions,
                summary=summary,
                generated_at=utc_now(),
                prompt_version=PROMPT_VERSION,
                raw_response=raw,
            )
        )

    return results


def compute_agreement(machine: list[MachineEvaluation], human: list[HumanFeedback]) -> dict[str, Any]:
    machine_lookup = {
        (item.case_id, result.name): result.label
        for item in machine
        for result in item.dimensions
    }
    matches = 0
    total = 0
    by_dimension: dict[str, dict[str, int]] = defaultdict(lambda: {"matches": 0, "total": 0})

    for item in human:
        key = (item.case_id, item.dimension)
        if key not in machine_lookup:
            continue
        total += 1
        by_dimension[item.dimension]["total"] += 1
        if machine_lookup[key] == item.label:
            matches += 1
            by_dimension[item.dimension]["matches"] += 1

    dimension_metrics = {
        name: {
            "matches": values["matches"],
            "total": values["total"],
            "accuracy": round(values["matches"] / values["total"], 4) if values["total"] else 0.0,
        }
        for name, values in by_dimension.items()
    }
    return {
        "overall_matches": matches,
        "overall_total": total,
        "overall_accuracy": round(matches / total, 4) if total else 0.0,
        "by_dimension": dimension_metrics,
    }
