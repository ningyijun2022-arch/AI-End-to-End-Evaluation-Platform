from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
from typing import Any, Optional, Union

import pandas as pd

from .core import dump_json, load_table


TOUCH_COLUMNS = {
    "语音数据错误": "商家信息读错",
    "无法正常交互": "杂音/断连/失真",
    "商家状态匹配不当": "商家状态匹配不当",
    "触达时机不当": "触达时机",
    "信息错误/过期": "信息错误/过期",
    "触达频次不合理": "频次过高骚扰",
}
EFFECT_COLUMNS = {
    "权益与痛点不匹配": "权益与痛点不匹配",
    "诊断表述不清": "诊断表述不清",
    "拒绝应对策略缺失": "拒绝应对缺失",
    "报名转化闭环缺失": "转化闭环缺失",
}
SPEECH_COLUMNS = {
    "告知平台内部治理规则": "告知内部规则不当",
    "负面表述": "负面/贬低表述",
    "违规表述": "违规表述",
    "表达不当-营销性": "信息缺失/误导",
    "指令引导性不足": "指令引导性不足",
    "收益不明确无感知": "收益不明确无感知",
    "同质化&模板单一": "同质化模板化",
    "意图识别\n": "意图识别错误",
    "应答能力": "答非所问/错误",
    "情绪安抚能力": "强行推销不终止",
    "上下文记忆": "上下文遗忘",
    "音色与自然度": "音色机械/语调生硬",
    "语速与流畅度": "语速/流畅度异常",
    "打断处理": "打断处理不当",
}
REDLINE_COLUMNS = {"告知平台内部治理规则", "负面表述", "违规表述", "触达时机不当"}
CALL_ID_COLUMNS = {"notify_task_id", "任务ID（数据源：D列）"}
HUMAN_SHEET_HINTS = ("实验商家（标准1.0-60s及以上）", "外呼实验评测")
HEADER_MARKERS = {
    "notify_task_id",
    "任务ID（数据源：D列）",
    "plan_key",
    "diagnose_task_id",
    "评估人",
    "标注日期",
    "最终得分",
    "评测结果",
}


@dataclass
class HumanModule:
    score: int
    deductions: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class HumanLabelRecord:
    call_id: str
    evaluator: str
    labeled_at: str
    red_line_triggered: bool
    touch: HumanModule
    effect: HumanModule
    speech: HumanModule
    total_score: int
    level: str
    raw_row: dict[str, Any] = field(default_factory=dict)


def _split_sheet_path(path: Union[str, Path]) -> tuple[Path, Optional[str]]:
    raw = str(path)
    if "::" in raw:
        file_path, sheet_name = raw.split("::", 1)
        return Path(file_path), sheet_name
    return Path(raw), None


def _has_call_id_column(frame: pd.DataFrame) -> bool:
    names = {str(col).strip() for col in frame.columns}
    return bool(names & CALL_ID_COLUMNS)


def _normalize_header_cell(value: Any, index: int) -> str:
    if value is None:
        return f"col_{index}"
    text = str(value).replace("\n", "").strip()
    if not text or text.lower() == "nan" or text.startswith("Unnamed:"):
        return f"col_{index}"
    return text


def _make_unique_columns(columns: list[str]) -> list[str]:
    seen: dict[str, int] = {}
    unique: list[str] = []
    for column in columns:
        count = seen.get(column, 0)
        if count == 0:
            unique.append(column)
        else:
            unique.append(f"{column}__{count}")
        seen[column] = count + 1
    return unique


def _detect_header_row(raw_frame: pd.DataFrame) -> Optional[int]:
    max_scan = min(len(raw_frame), 25)
    best_idx: Optional[int] = None
    best_score = 0
    for idx in range(max_scan):
        row_values = {str(value).replace("\n", "").strip() for value in raw_frame.iloc[idx].tolist() if pd.notna(value)}
        if not row_values:
            continue
        score = len(row_values & HEADER_MARKERS)
        if score > best_score:
            best_score = score
            best_idx = idx
    if best_score >= 2:
        return best_idx
    return None


def _read_excel_human_sheet(path: Path, preferred_sheet: Optional[str]) -> pd.DataFrame:
    workbook = pd.ExcelFile(path)
    if preferred_sheet:
        target_sheet = preferred_sheet
    else:
        target_sheet = workbook.sheet_names[0]
        for hint in HUMAN_SHEET_HINTS:
            for name in workbook.sheet_names:
                if hint in name:
                    target_sheet = name
                    break
            if target_sheet != workbook.sheet_names[0]:
                break

    frame = pd.read_excel(path, sheet_name=target_sheet)
    if _has_call_id_column(frame):
        return frame

    raw_frame = pd.read_excel(path, sheet_name=target_sheet, header=None)
    header_row = _detect_header_row(raw_frame)
    if header_row is None:
        return frame
    columns = _make_unique_columns(
        [_normalize_header_cell(value, i) for i, value in enumerate(raw_frame.iloc[header_row].tolist())]
    )
    data = raw_frame.iloc[header_row + 1 :].copy()
    data.columns = columns
    return data


def _load_human_label_table(path: Union[str, Path]) -> pd.DataFrame:
    source, sheet = _split_sheet_path(path)
    if source.suffix.lower() in {".xlsx", ".xls"}:
        return _read_excel_human_sheet(source, sheet)
    return load_table(path)


def _to_float(value: Any) -> Optional[float]:
    if value in ("", None):
        return None
    try:
        if pd.isna(value):
            return None
    except Exception:
        pass
    try:
        return float(value)
    except Exception:
        return None


def _collect_deductions(row: dict[str, Any], mapping: dict[str, str]) -> list[dict[str, Any]]:
    deductions: list[dict[str, Any]] = []
    for column, normalized_name in mapping.items():
        value = _to_float(row.get(column))
        if value is None or value == 0:
            continue
        deductions.append(
            {
                "item": normalized_name,
                "deduction": -int(value),
                "reason": str(row.get(_find_reason_column(column, row)) or "").strip(),
                "source_column": column,
            }
        )
    return deductions


def _find_reason_column(column: str, row: dict[str, Any]) -> str:
    ordered = list(row.keys())
    try:
        index = ordered.index(column)
    except ValueError:
        return ""
    for candidate in ordered[index + 1 : index + 3]:
        if "扣分理由" in str(candidate):
            return str(candidate)
    return ""


def _score_module(deductions: list[dict[str, Any]]) -> HumanModule:
    total_deduction = sum(abs(int(item["deduction"])) for item in deductions)
    return HumanModule(score=max(0, 10 - total_deduction), deductions=deductions)


def _is_redline(row: dict[str, Any]) -> bool:
    for column in REDLINE_COLUMNS:
        value = _to_float(row.get(column))
        if value is not None and value > 0:
            return True
    return False


def _level(total_score: int, redline: bool) -> str:
    if redline or total_score < 18:
        return "不合格"
    if total_score <= 25:
        return "合格"
    return "优质"


def load_human_labels_v1(path: Union[str, Path]) -> list[HumanLabelRecord]:
    frame = _load_human_label_table(path).copy()
    frame = frame.where(pd.notna(frame), "")
    records: list[HumanLabelRecord] = []
    for row in frame.to_dict(orient="records"):
        call_id = str(row.get("notify_task_id") or row.get("任务ID（数据源：D列）") or "").strip()
        if not call_id:
            continue
        touch = _score_module(_collect_deductions(row, TOUCH_COLUMNS))
        effect = _score_module(_collect_deductions(row, EFFECT_COLUMNS))
        speech = _score_module(_collect_deductions(row, SPEECH_COLUMNS))
        redline = _is_redline(row)
        total_score = 0 if redline else touch.score + effect.score + speech.score
        records.append(
            HumanLabelRecord(
                call_id=call_id,
                evaluator=str(row.get("评估人") or "").strip(),
                labeled_at=str(row.get("标注日期") or "").strip(),
                red_line_triggered=redline,
                touch=touch,
                effect=effect,
                speech=speech,
                total_score=total_score,
                level=_level(total_score, redline),
                raw_row=row,
            )
        )
    return records


def load_machine_results(path: Union[str, Path]) -> list[dict[str, Any]]:
    source = Path(path)
    payload = json.loads(source.read_text(encoding="utf-8"))
    if isinstance(payload, dict):
        return payload.get("results", [])
    return payload


def compare_human_machine(machine_results_path: Union[str, Path], human_labels_path: Union[str, Path]) -> dict[str, Any]:
    machine_results = load_machine_results(machine_results_path)
    human_records = load_human_labels_v1(human_labels_path)
    human_lookup = {item.call_id: item for item in human_records}

    compared: list[dict[str, Any]] = []
    total = 0
    exact_total_match = 0
    exact_level_match = 0
    module_matches = {"触达": 0, "效果": 0, "话术": 0}
    module_total = {"触达": 0, "效果": 0, "话术": 0}

    for machine in machine_results:
        call_id = str(machine.get("call_id") or "")
        if call_id not in human_lookup:
            continue
        human = human_lookup[call_id]
        total += 1
        machine_touch = int(machine.get("触达", {}).get("score", 0))
        machine_effect = int(machine.get("效果", {}).get("score", 0))
        machine_speech = int(machine.get("话术", {}).get("score", 0))
        machine_total = int(machine.get("total_score", 0))
        machine_level = str(machine.get("level") or "")

        if machine_total == human.total_score:
            exact_total_match += 1
        if machine_level == human.level:
            exact_level_match += 1

        for module_name, machine_score, human_score in (
            ("触达", machine_touch, human.touch.score),
            ("效果", machine_effect, human.effect.score),
            ("话术", machine_speech, human.speech.score),
        ):
            module_total[module_name] += 1
            if machine_score == human_score:
                module_matches[module_name] += 1

        compared.append(
            {
                "call_id": call_id,
                "machine": {
                    "red_line": machine.get("red_line", {}),
                    "触达": machine.get("触达", {}),
                    "效果": machine.get("效果", {}),
                    "话术": machine.get("话术", {}),
                    "total_score": machine_total,
                    "level": machine_level,
                    "flags": machine.get("flags", []),
                },
                "human": {
                    "red_line_triggered": human.red_line_triggered,
                    "触达": {"score": human.touch.score, "deductions": human.touch.deductions},
                    "效果": {"score": human.effect.score, "deductions": human.effect.deductions},
                    "话术": {"score": human.speech.score, "deductions": human.speech.deductions},
                    "total_score": human.total_score,
                    "level": human.level,
                    "评估人": human.evaluator,
                    "标注日期": human.labeled_at,
                },
                "diff": {
                    "total_score_delta": machine_total - human.total_score,
                    "level_match": machine_level == human.level,
                    "触达_delta": machine_touch - human.touch.score,
                    "效果_delta": machine_effect - human.effect.score,
                    "话术_delta": machine_speech - human.speech.score,
                },
            }
        )

    summary = {
        "matched_sample_count": total,
        "total_score_exact_match_rate": round(exact_total_match / total, 4) if total else 0.0,
        "level_match_rate": round(exact_level_match / total, 4) if total else 0.0,
        "module_match_rate": {
            name: round(module_matches[name] / module_total[name], 4) if module_total[name] else 0.0
            for name in module_matches
        },
    }
    return {"summary": summary, "diff_cases": compared}


def write_rereview_report(
    machine_results_path: Union[str, Path],
    human_labels_path: Union[str, Path],
    output_path: Union[str, Path],
) -> None:
    report = compare_human_machine(machine_results_path, human_labels_path)
    dump_json(output_path, report)
