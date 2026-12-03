"""Auditable title-level triage; never treats a listing as a verified claim."""
import re

TOPICS = {
    "monetary_policy": r"\b(?:monetary policy|interest rates?|inflation|rate hikes?|rate cuts?|central bank)\b|货币政策|利率|通胀|加息|降息",
    "market_outlook": r"\b(?:s&p\s*500|equities?|stock market|markets?|price target|bond yields?|treasur(?:y|ies)|202[6-9] outlook)\b|标普|股市|目标价|收益率",
    "strategic_industry": r"\b(?:AI|artificial intelligence|semiconductors?|data cent(?:er|re)s?|GPUs?|robots?|power grid|cloud computing)\b|人工智能|半导体|数据中心|机器人|电网",
    "gold_fx": r"\b(?:gold|yen|yuan|foreign exchange|currency)\b|黄金|日元|人民币|汇率",
}
MATERIAL = re.compile(r"\b(?:forecasts?|outlooks?|targets?|policy|raise|cut|hike|build|invest|acquir|spend|capex|earnings|shortage|conviction|launch|supply|demand|cycle|edge|risk)\b|预测|展望|目标|投资|收购|财报|供应|需求|风险", re.I)


def screen(item, source):
    """Return a small reasoned queue hint, with human review still mandatory."""
    title = item.get("title", "")
    topics = [name for name, pattern in TOPICS.items() if re.search(pattern, title, re.I)]
    material = bool(MATERIAL.search(title))
    high_source = source.get("person_weight") == "high"
    candidate = high_source and bool(topics) and (material or "monetary_policy" in topics)
    reasons = (["high_attention_source"] if high_source else [])
    reasons.extend("title_topic:" + topic for topic in topics)
    if material:
        reasons.append("title_indicates_material_development")
    return {"brief_candidate": candidate,
            "brief_priority": "high" if candidate else "not_selected",
            "brief_selection_reasons": reasons,
            "brief_review_status": "pending_original_review" if candidate else "title_screen_only",
            "brief_review_required": True}
