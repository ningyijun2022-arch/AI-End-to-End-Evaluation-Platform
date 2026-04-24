from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

@dataclass
class RuleDefinition:
    module: str
    primary_issue: str
    secondary_issue: str
    deduction: int
    definition: str
    examples: list[str] = field(default_factory=list)


@dataclass
class QualityThreshold:
    level: str
    min_score: Optional[float] = None
    max_score: Optional[float] = None
    requires_no_redline: bool = False
    notes: str = ""


@dataclass
class RubricPack:
    red_lines: list[RuleDefinition]
    touch_rules: list[RuleDefinition]
    effect_rules: list[RuleDefinition]
    speech_rules: list[RuleDefinition]
    quality_thresholds: list[QualityThreshold]


def build_rule_lookup(rubric: RubricPack) -> dict[str, RuleDefinition]:
    lookup: dict[str, RuleDefinition] = {}
    for rule in (
        list(rubric.red_lines)
        + list(rubric.touch_rules)
        + list(rubric.effect_rules)
        + list(rubric.speech_rules)
    ):
        lookup[rule.secondary_issue] = rule
    return lookup


def build_default_rubric() -> RubricPack:
    red_lines = [
        RuleDefinition("红线", "合规", "告知内部规则不当", 999, "对平台治理、处罚、门槛规则传递错误、遗漏或模糊。"),
        RuleDefinition("红线", "表达", "负面/贬低表述", 999, "使用指责、贬低、嘲讽等语言伤害商家情绪。"),
        RuleDefinition("红线", "合规", "违规表述", 999, "夸大收益、虚假承诺、泄露他人店铺数据、引导违规经营。"),
        RuleDefinition("红线", "逻辑", "逻辑前后矛盾", 999, "关于时间、门槛、奖励、规则等前后表述不一致。"),
        RuleDefinition("红线", "时段", "时段不当", 999, "在凌晨或明显不合适的经营时段外呼。"),
        RuleDefinition("红线", "敏感信息", "未核验即说敏感数据", 999, "未确认负责人身份即披露经营、GMV等敏感信息。"),
    ]

    touch_rules = [
        RuleDefinition("触达", "语音数据错误", "商家信息读错", -5, "播报商家姓名、店铺名、手机号等错误。"),
        RuleDefinition("触达", "语音数据错误", "经营/状态信息错误", -5, "经营数据、店铺状态、权限信息不一致。"),
        RuleDefinition("触达", "无法正常交互", "杂音/断连/失真", -5, "严重噪声、断连、静音、卡顿。"),
        RuleDefinition("触达", "无法正常交互", "商家状态匹配不当", -5, "商家不具备参与任务基本条件，外呼无效。"),
        RuleDefinition("触达", "无法正常交互", "术语/名称读错（非多音字）", -2, "平台词、活动名、术语读错。"),
        RuleDefinition("触达", "触达频次", "频次过高骚扰", -3, "短时间内重复外呼形成骚扰。"),
        RuleDefinition("触达", "信息时效", "信息错误/过期", -5, "推送活动已结束、下架或规则已变更。"),
    ]

    effect_rules = [
        RuleDefinition("效果", "行动点推荐错误", "权益与痛点不匹配", -5, "推荐任务与商家分型、痛点、需求不匹配。"),
        RuleDefinition("效果", "行动点推荐错误", "诊断表述不清", -5, "痛点、原因、活动规则表述模糊。"),
        RuleDefinition("效果", "转化应答", "拒绝应对缺失", -5, "拒绝后不挖原因、不安抚、不挽留。"),
        RuleDefinition("效果", "转化应答", "转化闭环缺失", -3, "未引导报名确认、未收口、未促进行动。"),
        RuleDefinition("效果", "任务触达", "信息触达不完整", -3, "任务名、周期、完成标准、收益四要素缺失。"),
    ]

    speech_rules = [
        RuleDefinition("话术", "表达不当-营销性", "信息缺失/误导", -2, "未完整说明权益、时间、门槛、任务要求。"),
        RuleDefinition("话术", "表达不当-营销性", "指令引导性不足", -2, "未清晰说明报名入口、路径、步骤。"),
        RuleDefinition("话术", "吸引力不足", "收益不明确无感知", -2, "任务价值表述空泛，无具体收益或效果。"),
        RuleDefinition("话术", "吸引力不足", "同质化模板化", -2, "未结合商家类型、阶段、痛点个性化。"),
        RuleDefinition("话术", "吸引力不足", "隐瞒任务难度/门槛", -2, "只强调收益，不说难度、工作量、门槛。"),
        RuleDefinition("话术", "发音和语言规范", "多音字读错", -2, "关键多音字发音错误。"),
        RuleDefinition("话术", "发音和语言规范", "非必要英文插入", -2, "无业务必要插入英文。"),
        RuleDefinition("话术", "意图识别", "意图识别错误", -5, "错误识别商家同意、拒绝、咨询、暂缓等意图。"),
        RuleDefinition("话术", "应答能力", "答非所问/错误", -5, "回答偏离商家问题或明显错误。"),
        RuleDefinition("话术", "情绪安抚", "强行推销不终止", -3, "明确拒绝后仍生硬继续播报。"),
        RuleDefinition("话术", "上下文记忆", "上下文遗忘", -3, "忘记商家先前表述，重复推进已否定事项。"),
        RuleDefinition("话术", "交互体验差", "音色机械/语调生硬", -2, "语音语调平直或机械感强。"),
        RuleDefinition("话术", "交互体验差", "开场暴露AI身份", -2, "主动提及 AI、机器人、智能助理等。"),
        RuleDefinition("话术", "交互体验差", "语速/流畅度异常", -2, "语速过快、过慢、断句混乱。"),
        RuleDefinition("话术", "交互体验差", "不合理停顿", -2, "句间停顿明显超过正常范围。"),
        RuleDefinition("话术", "交互体验差", "打断处理不当", -2, "商家插话后不响应，强行继续念稿。"),
    ]

    thresholds = [
        QualityThreshold(level="不合格", max_score=17.999, notes="低于18分或触发任意红线。"),
        QualityThreshold(level="合格", min_score=18, max_score=25.5, requires_no_redline=True),
        QualityThreshold(level="优质", min_score=25.5001, requires_no_redline=True),
    ]

    return RubricPack(
        red_lines=red_lines,
        touch_rules=touch_rules,
        effect_rules=effect_rules,
        speech_rules=speech_rules,
        quality_thresholds=thresholds,
    )


def render_rubric_markdown(rubric: Optional[RubricPack] = None) -> str:
    active = rubric or build_default_rubric()
    lines = ["# 育商外呼评测标准V2.0", ""]

    def append_rules(title: str, rules: list[RuleDefinition]) -> None:
        lines.append(f"## {title}")
        for rule in rules:
            lines.append(f"### {rule.secondary_issue}")
            lines.append(f"- 一级问题: {rule.primary_issue}")
            lines.append(f"- 扣分: {rule.deduction}")
            lines.append(f"- 定义: {rule.definition}")
            if rule.examples:
                for example in rule.examples:
                    lines.append(f"- 示例: {example}")
            lines.append("")

    append_rules("红线", active.red_lines)
    append_rules("触达", active.touch_rules)
    append_rules("效果", active.effect_rules)
    append_rules("话术", active.speech_rules)

    lines.append("## 质量分级")
    for threshold in active.quality_thresholds:
        lines.append(
            f"- {threshold.level}: min={threshold.min_score}, max={threshold.max_score}, no_redline={threshold.requires_no_redline}, notes={threshold.notes}"
        )
    lines.append("")
    return "\n".join(lines)
