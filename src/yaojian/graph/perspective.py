"""Structural role checks, deliberately not a legal or coreference classifier.

Invalid/ambiguous identity evidence blocks aggregate conclusions, never rewrites
element statuses. A consistent echo is necessary, not proof of correct reasoning.
"""

from collections import Counter

from .schemas import ClaimPerspective, ElementMapping, ExtractedFacts, Fact, SelectedClaim


def prepare_participants(extracted: ExtractedFacts, facts: list[Fact],
                         question: str) -> list[str]:
    issues: list[str] = []
    counts = Counter(p.id for p in extracted.participants)
    valid = []
    normalized = "".join(question.split())
    for p in extracted.participants:
        span = "".join(p.source_span.split())
        if not p.id.strip() or counts[p.id] != 1 or not span or span not in normalized:
            issues.append(f"主体 {p.id!r} 的编号或原文来源无效，已排除")
        else:
            valid.append(p)
    extracted.participants = valid
    ids = {p.id for p in valid}
    for f in facts:
        if any(pid not in ids for pid in f.actor_ids):
            issues.append(f"事实 {f.id} 引用了未登记的主体，身份需核查")
            f.actor_ids = [pid for pid in f.actor_ids if pid in ids]
    if any(pid not in ids for pid in extracted.narrator_ids):
        issues.append("叙述者引用了未登记的主体，身份需核查")
    extracted.narrator_ids = [pid for pid in extracted.narrator_ids if pid in ids]
    return issues


def selection_issues(sc: SelectedClaim, extracted: ExtractedFacts,
                     facts: list[Fact]) -> list[str]:
    issues: list[str] = []
    people = {p.id: p for p in extracted.participants}
    evidence = {f.id: f for f in facts}
    if len(sc.perspectives) != 1:
        issues.append("请求方向缺失或存在多个候选解释，不能确定本项分析视角")
    for p in sc.perspectives:
        roles = [p.claimant_id, p.respondent_id, p.creditor_id, p.debtor_id,
                 p.alleged_breacher_id]
        if any(pid is None for pid in roles) or not p.obligation.strip():
            issues.append("请求主体、具体给付义务或行为主体尚不明确")
        referenced = [pid for pid in roles if pid is not None] + p.third_party_ids
        if any(pid not in people for pid in referenced):
            issues.append("请求方向引用了未登记的主体，禁止根据称谓自动换人")
        if any(people[pid].certainty == "uncertain" for pid in referenced if pid in people):
            issues.append("主体身份本身尚不确定")
        if p.claimant_id is not None and p.claimant_id == p.respondent_id:
            issues.append("请求权人与相对人使用同一主体编号，需核查")
        # Do NOT equate claimant=creditor or respondent=debtor=breacher:
        # assignment, third-party performance and mutual duties need legal review.
        if not p.fact_ids or any(fid not in evidence for fid in p.fact_ids):
            issues.append("请求方向缺少有效事实来源或引用了不存在的事实")
        if not p.conduct_fact_ids:
            issues.append("被主张的履行行为缺少主体来源，需核查")
        for fid in p.conduct_fact_ids:
            f = evidence.get(fid)
            if f is None or fid not in p.fact_ids:
                issues.append(f"行为主体来源 {fid} 不在有效的方向事实中")
            elif set(f.actor_ids) != {p.alleged_breacher_id}:
                issues.append(f"行为事实 {fid} 的主体与被主张行为人不一致或存在歧义")
        if p.certainty != "stated" or (p.fact_ids and all(
                evidence[fid].certainty == "uncertain"
                for fid in p.fact_ids if fid in evidence)):
            issues.append("请求方向仅为暂定解释，需补充核查")
    return list(dict.fromkeys(issues))


def _binding(p: ClaimPerspective) -> dict:
    value = p.model_dump()
    for key in ("fact_ids", "conduct_fact_ids", "third_party_ids"):
        value[key] = sorted(set(value[key]))
    return value


def mapping_issues(sc: SelectedClaim, mapping: ElementMapping) -> list[str]:
    issues: list[str] = []
    if mapping.perspective_used is None:
        issues.append("要件映射未报告实际使用的主体视角（含旧格式输出）")
    elif len(sc.perspectives) != 1 or _binding(mapping.perspective_used) != _binding(sc.perspectives[0]):
        issues.append("要件映射使用的主体、给付义务或事实来源与选择阶段不一致")
    if "perspective_conflicts" not in mapping.model_fields_set:
        issues.append("要件映射未完成主体与事实冲突检查")
    issues.extend(f"模型报告主体冲突：{message}" for message in mapping.perspective_conflicts if message.strip())
    return issues
