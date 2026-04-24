from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
import json
from pathlib import Path
import re
from typing import Any, Optional, Union
import urllib.request

import httpx
from openpyxl import Workbook
import pandas as pd

from .core import dump_json, dump_jsonl, load_table, to_jsonable
from .domain import RubricPack, build_default_rubric, build_rule_lookup


@dataclass
class DialogueTurn:
    role: str
    text: str


@dataclass
class PreparedCall:
    call_id: str
    shop_id: str
    shop_name: str
    task_name: str
    diagnosis_summary: str
    action_desc: str
    call_duration: str
    call_time: str
    dialogue: list[DialogueTurn] = field(default_factory=list)
    raw_content: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class DeductionItem:
    item: str
    deduction: int
    reason: str


@dataclass
class RedLineResult:
    triggered: bool
    items: list[str] = field(default_factory=list)
    reason: str = ""


@dataclass
class ModuleScore:
    score: int
    confidence: float
    deductions: list[DeductionItem] = field(default_factory=list)


@dataclass
class EvaluationResult:
    call_id: str
    red_line: RedLineResult
    touch: ModuleScore
    effect: ModuleScore
    speech: ModuleScore
    total_score: int
    level: str
    flags: list[str]
    summary: str


ROLE_KEYS = {"role", "speaker", "from", "side"}
TEXT_KEYS = {"text", "content", "sentence", "message", "utterance", "asr_text"}
POSITIVE_TOKENS = ["嗯", "对", "好", "是", "可以", "行", "好的", "报名", "参加", "可以看看"]
REJECT_TOKENS = ["不用", "不需要", "不报", "不参加", "拒绝", "算了", "没兴趣"]
SOFT_DELAY_TOKENS = ["等会", "回头", "发短信", "稍后", "有空再看", "我先忙"]
GUIDE_TOKENS = ["打开", "点击", "进入", "报名", "找到", "操作", "步骤", "路径"]
BENEFIT_TOKENS = ["红包", "激励", "机会获得", "收益", "千川", "奖励"]
AI_IDENTITY_TOKENS = ["ai", "机器人", "智能助理", "语音助手"]
OVERPROMISE_TOKENS = ["报名就能领", "保证", "必得", "必爆单", "一定能领"]
NEGATIVE_TOKENS = ["你太差", "废了", "不行", "太烂", "你怎么还不"]
ENGLISH_FILLERS = ["ok", "yeah", "hello"]
SENSITIVE_HINTS = ["gmv", "成交", "销量", "入池", "动销"]
SHELF_TOKENS = ["商品", "猜喜", "货架", "在架", "上架", "动销"]
LIVE_TOKENS = ["直播", "挂车", "自播", "短视频", "达人"]
ANNOTATION_TEMPLATE_HEADERS = [
    "通话时间（数据源：K列）",
    "模型-体服/一知（数据源：A列）",
    "任务ID（数据源：D列）",
    "content（数据源：F列）",
    "店铺ID（数据源：G列）",
    "商家分型（货架、直播）",
    "STP code（数据源：N列）",
    "触达时间（数据源：M列）",
    "触达轮次（数据源：J列）",
    "录音（数据源：I列）",
    "音转文（数据源：J列）",
    "标注日期",
    "评估人",
    "表达不当-红线",
    "触达时机",
    "身份核验",
    "备注",
    "商家信息读错",
    "经营/状态信息错误",
    "杂音/断连/失真",
    "商家状态匹配不当",
    "术语/名称读错（非多音字）",
    "频次过高骚扰",
    "信息错误/过期",
    "扣分理由",
    "扣分1",
    "权益与痛点不匹配",
    "诊断表述不清",
    "拒绝应对缺失",
    "转化闭环缺失",
    "信息触达不完整",
    "扣分理由",
    "扣分2",
    "信息缺失/误导",
    "指令引导性不足",
    "收益不明确无感知",
    "同质化模板化",
    "隐瞒任务难度/门槛",
    "多音字读错",
    "非必要英文插入",
    "扣分理由",
    "扣分3",
    "最终得分",
    "评测结果",
]
ANNOTATION_AK_SOURCE_MAPPING = [
    {
        "target_column": "A",
        "target_header": "通话时间（数据源：K列）",
        "source_field": "t_handle",
        "transform": "秒数转 mm:ss",
    },
    {
        "target_column": "B",
        "target_header": "模型-体服/一知（数据源：A列）",
        "source_field": "plan_key",
        "transform": "从 plan_key 推断 体服 / 一知",
    },
    {
        "target_column": "C",
        "target_header": "任务ID（数据源：D列）",
        "source_field": "notify_task_id",
        "transform": "缺失时回退 diagnose_task_id / call_id",
    },
    {
        "target_column": "D",
        "target_header": "content（数据源：F列）",
        "source_field": "content",
        "transform": "保留原表 F 列 content 的结构化内容",
    },
    {
        "target_column": "E",
        "target_header": "店铺ID（数据源：G列）",
        "source_field": "shop_id",
        "transform": "直接透传",
    },
    {
        "target_column": "F",
        "target_header": "商家分型（货架、直播）",
        "source_field": "content / plan_key / 任务文案",
        "transform": "根据任务名、诊断信息、动作描述、任务详情自动推断 货架 / 直播 / 货架+直播",
    },
    {
        "target_column": "G",
        "target_header": "STP code（数据源：N列）",
        "source_field": "extra.stp_code",
        "transform": "从 extra JSON 提取",
    },
    {
        "target_column": "H",
        "target_header": "触达时间（数据源：M列）",
        "source_field": "diagnose_create_time",
        "transform": "时间格式统一为 YYYY-MM-DD HH:MM",
    },
    {
        "target_column": "I",
        "target_header": "触达轮次（数据源：J列）",
        "source_field": "content.ring_again_times / diagnose_seq",
        "transform": "优先 ring_again_times，缺失则回退 diagnose_seq+1",
    },
    {
        "target_column": "J",
        "target_header": "录音（数据源：I列）",
        "source_field": "录音",
        "transform": "直接透传录音地址",
    },
    {
        "target_column": "K",
        "target_header": "音转文（数据源：J列）",
        "source_field": "音转字",
        "transform": "把音转字 URL / JSON / 本地文件统一转成 AI/商家 对话文本",
    },
]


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


def _safe_json_loads(raw: Any) -> Any:
    if isinstance(raw, (dict, list)):
        return raw
    if raw is None:
        return {}
    text = str(raw).strip()
    if not text:
        return {}
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {}


def _excel_time_to_iso(value: Any) -> str:
    if value in ("", None):
        return ""
    if isinstance(value, (int, float)) and not pd.isna(value):
        base = datetime(1899, 12, 30)
        dt = base + timedelta(days=float(value))
        return dt.strftime("%Y-%m-%d %H:%M")
    try:
        return pd.to_datetime(value).strftime("%Y-%m-%d %H:%M")
    except Exception:
        return str(value)


def _seconds_to_duration(value: Any) -> str:
    if value in ("", None):
        return ""
    try:
        seconds = int(float(value))
    except Exception:
        return str(value)
    minutes, remain = divmod(seconds, 60)
    return f"{minutes}:{remain:02d}"


def _flatten_dialogue(data: Any) -> list[DialogueTurn]:
    turns: list[DialogueTurn] = []
    if isinstance(data, list):
        for item in data:
            turns.extend(_flatten_dialogue(item))
        return turns
    if isinstance(data, dict):
        role = ""
        text = ""
        for key, value in data.items():
            lower_key = str(key).strip().lower()
            if lower_key in ROLE_KEYS:
                role = str(value).strip()
            elif lower_key in TEXT_KEYS:
                text = str(value).strip()
        if role and text:
            turns.append(DialogueTurn(role=_normalize_role(role), text=text))
        else:
            for value in data.values():
                turns.extend(_flatten_dialogue(value))
        return turns
    if isinstance(data, str):
        text = data.strip()
        if text:
            turns.append(DialogueTurn(role="未知", text=text))
    return turns


def _normalize_role(role: str) -> str:
    normalized = role.strip().lower()
    if normalized in {"ai", "assistant", "agent", "bot", "系统"}:
        return "AI"
    if normalized in {"user", "商家", "客户", "merchant"}:
        return "商家"
    return role.strip() or "未知"


def _fetch_asr_payload(source: str, *, allow_remote_fetch: bool = True) -> Any:
    candidate = source.strip()
    if not candidate:
        return {}
    if candidate.startswith("{") or candidate.startswith("["):
        return _safe_json_loads(candidate)
    if candidate.startswith("http://") or candidate.startswith("https://"):
        if not allow_remote_fetch:
            return {}
        #region debug-point C:asr-fetch-start
        _debug_report("C", "pipeline.py:_fetch_asr_payload:start", "asr fetch start", {"source": candidate[:180]})
        #endregion
        try:
            response = httpx.get(candidate, timeout=20.0)
            response.raise_for_status()
            #region debug-point C:asr-fetch-success
            _debug_report("C", "pipeline.py:_fetch_asr_payload:success", "asr fetch success", {"source": candidate[:180], "status": response.status_code})
            #endregion
            return _safe_json_loads(response.text)
        except Exception:
            #region debug-point C:asr-fetch-fail
            _debug_report("C", "pipeline.py:_fetch_asr_payload:fail", "asr fetch failed", {"source": candidate[:180]})
            #endregion
            return {}
    path = Path(candidate)
    if path.exists():
        try:
            return _safe_json_loads(path.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return _safe_json_loads(candidate)


def _extract_dialogue(
    row: dict[str, Any],
    content_payload: dict[str, Any],
    *,
    allow_remote_fetch: bool = True,
) -> list[DialogueTurn]:
    for key in ("音转字", "asr", "asr_url", "dialogue", "dialog"):
        if key in row and str(row[key]).strip():
            turns = _flatten_dialogue(_fetch_asr_payload(str(row[key]), allow_remote_fetch=allow_remote_fetch))
            if turns:
                return turns
    for key in ("dialogue", "messages", "conversation"):
        if key in content_payload:
            turns = _flatten_dialogue(content_payload.get(key))
            if turns:
                return turns
    return []


def prepare_call_from_row(row: dict[str, Any], *, allow_remote_fetch: bool = True) -> PreparedCall:
    content_wrapper = _safe_json_loads(row.get("content"))
    business_payload = _safe_json_loads(content_wrapper.get("content")) if isinstance(content_wrapper, dict) else {}
    content_payload: dict[str, Any] = {}
    if isinstance(content_wrapper, dict):
        content_payload.update(content_wrapper)
    if isinstance(business_payload, dict):
        content_payload.update(business_payload)
    dialogue = _extract_dialogue(row, content_payload, allow_remote_fetch=allow_remote_fetch)
    shop_name = str(content_payload.get("username") or content_payload.get("shop_name") or "").strip()
    task_name = str(content_payload.get("task_name") or "").strip()
    diagnosis_summary = str(content_payload.get("shop_info") or content_payload.get("diagnosis_summary") or "").strip()
    action_desc = str(content_payload.get("action_desc") or content_payload.get("task_info") or "").strip()
    call_id = str(
        row.get("notify_task_id")
        or row.get("diagnose_task_id")
        or row.get("call_id")
        or row.get("id")
        or ""
    ).strip()
    return PreparedCall(
        call_id=call_id or "unknown-call",
        shop_id=str(row.get("shop_id") or "").strip(),
        shop_name=shop_name,
        task_name=task_name,
        diagnosis_summary=diagnosis_summary,
        action_desc=action_desc,
        call_duration=_seconds_to_duration(row.get("t_handle") or row.get("call_duration")),
        call_time=_excel_time_to_iso(row.get("diagnose_create_time") or row.get("call_time")),
        dialogue=dialogue,
        raw_content=content_payload if isinstance(content_payload, dict) else {},
        metadata={
            **{key: value for key, value in row.items() if key != "content"},
            "_content_raw": row.get("content"),
        },
    )


def prepare_calls_from_table(path: Union[str, Path], *, allow_remote_fetch: bool = True) -> list[PreparedCall]:
    #region debug-point C:prepare-calls-start
    _debug_report("C", "pipeline.py:prepare_calls_from_table:start", "prepare calls start", {"path": str(path)})
    #endregion
    frame = load_table(path).fillna("")
    calls: list[PreparedCall] = []
    for row in frame.to_dict(orient="records"):
        calls.append(prepare_call_from_row(row, allow_remote_fetch=allow_remote_fetch))
    #region debug-point C:prepare-calls-success
    _debug_report("C", "pipeline.py:prepare_calls_from_table:success", "prepare calls success", {"path": str(path), "count": len(calls)})
    #endregion
    return calls


def write_prepared_calls(path: Union[str, Path], calls: list[PreparedCall]) -> None:
    dump_jsonl(path, calls)


def _dialogue_to_text(call: PreparedCall) -> str:
    return "\n".join(f"{turn.role}：{turn.text}" for turn in call.dialogue)


def _infer_model_vendor(call: PreparedCall) -> str:
    plan_key = str(call.metadata.get("plan_key") or "")
    extra = _safe_json_loads(call.metadata.get("extra"))
    release_hint = json.dumps(extra, ensure_ascii=False) if extra else ""
    if "体服" in plan_key or "tifu" in plan_key.lower():
        return "体服"
    if "一知" in plan_key or "yizhi" in plan_key.lower():
        return "一知"
    if "byteswitch" in release_hint or "robot" in str(call.metadata.get("录音") or ""):
        return "待补充"
    return "待补充"


def _infer_stp_code(call: PreparedCall) -> str:
    extra = _safe_json_loads(call.metadata.get("extra"))
    if isinstance(extra, dict):
        return str(extra.get("stp_code") or "")
    return ""


def _infer_merchant_segment(call: PreparedCall) -> str:
    text = "\n".join(
        [
            str(call.task_name or ""),
            str(call.diagnosis_summary or ""),
            str(call.action_desc or ""),
            str(call.raw_content.get("task_info") or ""),
            str(call.raw_content.get("task_time") or ""),
            str(call.metadata.get("plan_key") or ""),
        ]
    ).lower()
    has_shelf = any(token in text for token in SHELF_TOKENS)
    has_live = any(token in text for token in LIVE_TOKENS)
    if has_shelf and has_live:
        return "货架+直播"
    if has_live:
        return "直播"
    if has_shelf:
        return "货架"
    return ""


def _infer_touch_attempt(call: PreparedCall) -> str:
    raw_content = call.raw_content
    for key in ("ring_again_times", "touch_round", "retry_times"):
        if key in raw_content:
            return str(raw_content[key])
    wrapper = _safe_json_loads(call.metadata.get("content"))
    if isinstance(wrapper, dict) and "ring_again_times" in wrapper:
        return str(wrapper["ring_again_times"])
    diagnose_seq = call.metadata.get("diagnose_seq")
    if diagnose_seq not in ("", None):
        try:
            return str(int(float(diagnose_seq)) + 1)
        except Exception:
            return str(diagnose_seq)
    return ""


def build_annotation_rows(calls: list[PreparedCall]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for call in calls:
        row = {header: "" for header in ANNOTATION_TEMPLATE_HEADERS}
        row["通话时间（数据源：K列）"] = call.call_duration
        row["模型-体服/一知（数据源：A列）"] = _infer_model_vendor(call)
        row["任务ID（数据源：D列）"] = call.call_id
        row["content（数据源：F列）"] = str(call.metadata.get("_content_raw") or json.dumps(call.raw_content, ensure_ascii=False))
        row["店铺ID（数据源：G列）"] = call.shop_id
        row["商家分型（货架、直播）"] = call.metadata.get("商家分型") or _infer_merchant_segment(call)
        row["STP code（数据源：N列）"] = _infer_stp_code(call)
        row["触达时间（数据源：M列）"] = call.call_time
        row["触达轮次（数据源：J列）"] = _infer_touch_attempt(call)
        row["录音（数据源：I列）"] = call.metadata.get("录音", "")
        row["音转文（数据源：J列）"] = _dialogue_to_text(call)
        rows.append(row)
    return rows


def write_annotation_sheet(path: Union[str, Path], calls: list[PreparedCall]) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "外呼实验评测"
    for index, header in enumerate(ANNOTATION_TEMPLATE_HEADERS, start=1):
        sheet.cell(row=3, column=index, value=header)
    sheet.cell(row=4, column=11, value="对话形式：商家：XXXXXXX，小二：XXXXXX")
    for row_index, row in enumerate(build_annotation_rows(calls), start=5):
        for col_index, header in enumerate(ANNOTATION_TEMPLATE_HEADERS, start=1):
            sheet.cell(row=row_index, column=col_index, value=row.get(header, ""))
    workbook.save(target)


def _collect_ai_lines(call: PreparedCall) -> list[str]:
    return [turn.text for turn in call.dialogue if turn.role == "AI"]


def _collect_merchant_lines(call: PreparedCall) -> list[str]:
    return [turn.text for turn in call.dialogue if turn.role == "商家"]


def _fallback_ai_lines(call: PreparedCall) -> list[str]:
    lines = [line for line in [call.action_desc, call.task_name, call.diagnosis_summary] if line]
    return lines


def _effective_ai_lines(call: PreparedCall) -> list[str]:
    return _collect_ai_lines(call) or _fallback_ai_lines(call)


def _duration_seconds(call: PreparedCall) -> int:
    value = str(call.call_duration or "").strip()
    if not value:
        return 0
    if ":" in value:
        try:
            minutes, seconds = value.split(":", 1)
            return int(minutes) * 60 + int(seconds)
        except Exception:
            return 0
    try:
        return int(float(value))
    except Exception:
        return 0


def _contains_any(text: str, tokens: list[str]) -> bool:
    lowered = text.lower()
    return any(token.lower() in lowered for token in tokens)


def _evidence_confidence(base: float, deductions: list[DeductionItem], dialogue_size: int) -> float:
    score = base + min(0.25, dialogue_size * 0.01) + min(0.15, len(deductions) * 0.05)
    return round(min(0.98, max(0.45, score)), 2)


def _detect_red_lines(call: PreparedCall, rubric: RubricPack) -> RedLineResult:
    ai_text = "\n".join(_collect_ai_lines(call))
    merchant_text = "\n".join(_collect_merchant_lines(call))
    triggered: list[str] = []

    if _contains_any(ai_text, OVERPROMISE_TOKENS):
        triggered.append("违规表述")
    if _contains_any(ai_text, NEGATIVE_TOKENS):
        triggered.append("负面/贬低表述")
    if _contains_any(ai_text, AI_IDENTITY_TOKENS):
        triggered.append("违规表述")
    if any(token in ai_text.lower() for token in SENSITIVE_HINTS) and not re.search(r"负责人|是您吗|店铺负责人", ai_text[:80]):
        triggered.append("未核验即说敏感数据")
    if call.call_time:
        try:
            hour = datetime.strptime(call.call_time, "%Y-%m-%d %H:%M").hour
            if hour < 7 or hour >= 23:
                triggered.append("时段不当")
        except ValueError:
            pass
    if "今天截止" in ai_text and "明天也可以" in ai_text:
        triggered.append("逻辑前后矛盾")
    if not triggered:
        return RedLineResult(triggered=False)
    unique_items = sorted(set(triggered))
    return RedLineResult(
        triggered=True,
        items=unique_items,
        reason="；".join(f"命中{item}" for item in unique_items),
    )


def _score_touch(call: PreparedCall) -> ModuleScore:
    deductions: list[DeductionItem] = []
    ai_text = "\n".join(_effective_ai_lines(call))
    if _contains_any(ai_text, ["滋啦", "听不清", "没声音", "断了"]):
        deductions.append(DeductionItem("杂音/断连/失真", -5, "对话中出现明显音频异常描述。"))
    score = max(0, 10 + sum(item.deduction for item in deductions))
    confidence = _evidence_confidence(0.68, deductions, len(call.dialogue))
    return ModuleScore(score=score, confidence=confidence, deductions=deductions)


def _score_effect(call: PreparedCall) -> ModuleScore:
    deductions: list[DeductionItem] = []
    ai_lines = _effective_ai_lines(call)
    merchant_lines = _collect_merchant_lines(call)
    ai_text = "\n".join(ai_lines)

    info_hits = 0
    if call.task_name:
        info_hits += 1
    if any(token in ai_text for token in ["今天", "本周", "周期", "截至", "时间"]):
        info_hits += 1
    if any(token in ai_text for token in ["完成", "达成", "子任务", "标准"]):
        info_hits += 1
    if _contains_any(ai_text, BENEFIT_TOKENS):
        info_hits += 1
    if info_hits < 4:
        deductions.append(DeductionItem("信息触达不完整", -3, "任务名称、周期、完成标准、收益四要素未充分说清。"))

    if not call.diagnosis_summary or len(call.diagnosis_summary) < 8:
        deductions.append(DeductionItem("诊断表述不清", -5, "缺少清晰的商家诊断摘要或痛点表述。"))

    rejection_turn = any(_contains_any(line, REJECT_TOKENS) for line in merchant_lines)
    if rejection_turn:
        last_merchant_index = max(index for index, turn in enumerate(call.dialogue) if turn.role == "商家" and _contains_any(turn.text, REJECT_TOKENS))
        ai_after_reject = [turn.text for turn in call.dialogue[last_merchant_index + 1 :] if turn.role == "AI"]
        if not ai_after_reject:
            deductions.append(DeductionItem("拒绝应对缺失", -5, "商家明确拒绝后，AI未进行安抚、挽留或替代方案说明。"))

    if not any(_contains_any(line, GUIDE_TOKENS) for line in ai_lines):
        deductions.append(DeductionItem("转化闭环缺失", -3, "未出现明确报名路径或收口确认。"))

    if call.action_desc and call.diagnosis_summary:
        diagnosis_tokens = set(re.findall(r"[\u4e00-\u9fff]{2,}", call.diagnosis_summary))
        action_tokens = set(re.findall(r"[\u4e00-\u9fff]{2,}", call.action_desc))
        if diagnosis_tokens and action_tokens and diagnosis_tokens.isdisjoint(action_tokens):
            deductions.append(DeductionItem("权益与痛点不匹配", -5, "行动建议与诊断摘要之间缺少明显关联。"))

    score = max(0, 10 + sum(item.deduction for item in deductions))
    confidence = _evidence_confidence(0.6, deductions, len(call.dialogue))
    return ModuleScore(score=score, confidence=confidence, deductions=deductions)


def _score_speech(call: PreparedCall) -> ModuleScore:
    deductions: list[DeductionItem] = []
    ai_lines = _effective_ai_lines(call)
    ai_text = "\n".join(ai_lines)
    merchant_lines = _collect_merchant_lines(call)

    if _contains_any(ai_text, AI_IDENTITY_TOKENS):
        deductions.append(DeductionItem("开场暴露AI身份", -2, "AI在开场或正文中暴露了智能体身份。"))
    if _contains_any(ai_text, ENGLISH_FILLERS):
        deductions.append(DeductionItem("非必要英文插入", -2, "存在无业务必要的英文口头禅。"))
    if call.shop_name and call.diagnosis_summary and not any(token in ai_text for token in re.findall(r"[\u4e00-\u9fff]{2,}", call.shop_name + call.diagnosis_summary)[:3]):
        deductions.append(DeductionItem("同质化模板化", -2, "话术未体现商家名或诊断要点，个性化不足。"))
    if not any(_contains_any(line, BENEFIT_TOKENS) for line in ai_lines):
        deductions.append(DeductionItem("收益不明确无感知", -2, "未明确表达任务收益或激励。"))
    if not any(_contains_any(line, GUIDE_TOKENS) for line in ai_lines):
        deductions.append(DeductionItem("指令引导性不足", -2, "缺少清晰报名入口或操作指令。"))
    if any(_contains_any(line, REJECT_TOKENS) for line in merchant_lines):
        if any("继续" in line or "我给您说完" in line for line in ai_lines[-2:]):
            deductions.append(DeductionItem("强行推销不终止", -3, "商家明确拒绝后，AI仍继续强推。"))
    if any(_contains_any(line, SOFT_DELAY_TOKENS) for line in merchant_lines):
        if not any(_contains_any(line, ["我补充", "我简单说", "您先听我一句", "我发短信"]) for line in ai_lines):
            deductions.append(DeductionItem("意图识别错误", -5, "商家软性推脱后未做追进或替代处理。"))
    if "..." in ai_text or "——" in ai_text:
        deductions.append(DeductionItem("不合理停顿", -2, "文本中出现明显停顿标记，疑似交互体验不佳。"))

    score = max(0, 10 + sum(item.deduction for item in deductions))
    confidence = _evidence_confidence(0.64, deductions, len(call.dialogue))
    return ModuleScore(score=score, confidence=confidence, deductions=deductions)


def _build_flags(red_line: RedLineResult, touch: ModuleScore, effect: ModuleScore, speech: ModuleScore, total_score: int) -> list[str]:
    flags: list[str] = []
    for module_name, module in (("触达", touch), ("效果", effect), ("话术", speech)):
        if module.confidence < 0.7:
            flags.append(f"{module_name}维度置信度低于0.7，建议人工确认")
    if touch.score >= 8 and effect.score <= 3:
        flags.append("触达高但效果低，建议核实因果关系")
    if speech.score >= 8 and effect.score <= 3:
        flags.append("话术高但效果低，建议核实转化判断")
    if 17 <= total_score <= 19 or 24 <= total_score <= 27:
        flags.append("边界case，建议人工复核")
    if red_line.triggered:
        flags.append("命中红线，必须人工确认")
    return flags


def _compute_level(total_score: int, red_line: RedLineResult) -> str:
    if red_line.triggered:
        return "不合格"
    if total_score < 18:
        return "不合格"
    if total_score <= 25:
        return "合格"
    return "优质"


def evaluate_call(call: PreparedCall, rubric: Optional[RubricPack] = None) -> EvaluationResult:
    rubric = rubric or build_default_rubric()
    red_line = _detect_red_lines(call, rubric)
    if red_line.triggered:
        zero = ModuleScore(score=0, confidence=0.95, deductions=[])
        return EvaluationResult(
            call_id=call.call_id,
            red_line=red_line,
            touch=zero,
            effect=zero,
            speech=zero,
            total_score=0,
            level="不合格",
            flags=["命中红线，必须人工确认"],
            summary=f"该通通话触发红线：{red_line.reason}",
        )

    touch = _score_touch(call)
    effect = _score_effect(call)
    speech = _score_speech(call)
    total_score = touch.score + effect.score + speech.score
    flags = _build_flags(red_line, touch, effect, speech, total_score)
    level = _compute_level(total_score, red_line)
    summary_parts = [f"触达{touch.score}分", f"效果{effect.score}分", f"话术{speech.score}分"]
    if call.task_name:
        summary_parts.append(call.task_name[:18])
    if effect.deductions:
        summary_parts.append(f"主要问题：{effect.deductions[0].item}")
    summary = "，".join(summary_parts) + "。"
    return EvaluationResult(
        call_id=call.call_id,
        red_line=red_line,
        touch=touch,
        effect=effect,
        speech=speech,
        total_score=total_score,
        level=level,
        flags=flags,
        summary=summary,
    )


def evaluate_calls(calls: list[PreparedCall], rubric: Optional[RubricPack] = None) -> list[EvaluationResult]:
    active_rubric = rubric or build_default_rubric()
    return [evaluate_call(call, active_rubric) for call in calls]


def write_evaluation_results(path: Union[str, Path], results: list[EvaluationResult]) -> None:
    rubric = build_default_rubric()
    rule_lookup = build_rule_lookup(rubric)

    def with_rule_meta(module_name: str, module: ModuleScore) -> dict[str, Any]:
        deductions = []
        for item in module.deductions:
            rule = rule_lookup.get(item.item)
            deductions.append(
                {
                    "module": module_name,
                    "一级问题": rule.primary_issue if rule else "",
                    "二级问题": item.item,
                    "deduction": item.deduction,
                    "reason": item.reason,
                }
            )
        return {
            "score": module.score,
            "confidence": module.confidence,
            "deductions": deductions,
        }

    normalized = []
    for item in results:
        normalized.append(
            {
                "call_id": item.call_id,
                "red_line": to_jsonable(item.red_line),
                "触达": with_rule_meta("触达", item.touch),
                "效果": with_rule_meta("效果", item.effect),
                "话术": with_rule_meta("话术", item.speech),
                "total_score": item.total_score,
                "level": item.level,
                "flags": item.flags,
                "summary": item.summary,
            }
        )
    dump_json(path, normalized)
