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
        roles = [p.claimant_id, p.respondent_id, p.creditor_id, p.debtor_id]
        if any(pid is None for pid in roles) or not p.obligation.strip():
            issues.append("请求主体或具体给付义务尚不明确")
        referenced = ([pid for pid in roles if pid is not None]
                      + p.debtor_staff_ids + p.third_party_ids)
        if any(pid not in people for pid in referenced):
            issues.append("请求方向引用了未登记的主体，禁止根据称谓自动换人")
        if any(people[pid].certainty == "uncertain" for pid in roles if pid in people):
            issues.append("主体身份本身尚不确定")
        if any(people[pid].certainty == "uncertain"
               for pid in p.third_party_ids if pid in people):
            issues.append("第三人身份尚不确定")
        if any(people[pid].certainty == "uncertain"
               for pid in p.debtor_staff_ids if pid in people):
            issues.append("债务人员工身份尚不确定")
        if p.claimant_id is not None and p.claimant_id == p.respondent_id:
            issues.append("请求权人与相对人使用同一主体编号，需核查")
        if (set(p.debtor_staff_ids) & set(p.third_party_ids)
                or set(p.debtor_staff_ids)
                & {p.debtor_id, p.claimant_id, p.creditor_id} - {None}):
            issues.append("同一主体不能同时列为债务人员工和第三人或其他角色，需核查")
        # Do NOT equate claimant=creditor or respondent=debtor: assignment and
        # mutual duties need legal review. A third party may perform the act at
        # issue (carrier, subcontractor) without changing the debtor; that is the
        # third-party-cause non-defense, not a separate role.
        if not p.fact_ids or any(fid not in evidence for fid in p.fact_ids):
            issues.append("请求方向缺少有效事实来源或引用了不存在的事实")
        if not p.conduct_fact_ids:
            issues.append("被主张的履行行为缺少主体来源，需核查")
        performers = {p.debtor_id, *p.debtor_staff_ids, *p.third_party_ids} - {None}
        for fid in p.conduct_fact_ids:
            f = evidence.get(fid)
            if f is None or fid not in p.fact_ids:
                issues.append(f"行为主体来源 {fid} 不在有效的方向事实中")
            # An uncertain fact is a reported allegation ("the customer says we
            # laid it crooked"): its actor_ids name the speaker, not the
            # performer, so it cannot be actor-matched; the breach element
            # judges whether the alleged conduct happened.
            elif f.certainty != "uncertain" and (not f.actor_ids or not set(f.actor_ids) <= performers):
                issues.append(f"行为事实 {fid} 的主体与债务人、其员工或已列明的第三人不一致或存在歧义")
        if p.certainty != "stated" or (p.fact_ids and all(
                evidence[fid].certainty == "uncertain"
                for fid in p.fact_ids if fid in evidence)):
            issues.append("请求方向仅为暂定解释，需补充核查")
    return list(dict.fromkeys(issues))


# Advisory issues are reported as warnings but do not gate the conclusion. On
# natural dev cases (2026-11-10) they fired only on correct directions: conduct
# facts phrased from the observer ("到货后发现是三级果") or with a thing as subject
# ("系统卡死"), an added or vaguely identified third party. The direction itself
# (claimant/respondent/creditor/debtor/obligation) still gates.
# Narrowing narrator candidates to a non-empty subset is advisory too; a
# different, added or emptied narrator still gates.
_ADVISORY = ("行为事实", "行为主体来源", "被主张的履行行为缺少", "第三人身份",
             "债务人员工身份", "主体关系字段 third_party_ids", "叙述者候选在映射中缩小")


def is_blocking(issue: str) -> bool:
    return not issue.removeprefix("映射依据核查：").startswith(_ADVISORY)


def _binding(p: ClaimPerspective) -> dict:
    # Evidence can expand or use another registered fact without changing roles.
    # Its existence and conduct-actor links are checked separately below.
    # alleged_breacher_id is deprecated and never compared (see selection_issues).
    value = p.model_dump(exclude={"fact_ids", "conduct_fact_ids", "alleged_breacher_id"})
    value["debtor_staff_ids"] = sorted(set(value["debtor_staff_ids"]))
    value["third_party_ids"] = sorted(set(value["third_party_ids"]))
    return value


def mapping_issues(sc: SelectedClaim, mapping: ElementMapping,
                   extracted: ExtractedFacts, facts: list[Fact]) -> list[str]:
    issues: list[str] = []
    if mapping.perspective_used is None:
        issues.append("要件映射未报告实际使用的主体视角（含旧格式输出）")
    else:
        if len(sc.perspectives) != 1:
            issues.append("要件映射在多个或缺失的候选方向中自行选择了主体视角")
        else:
            selected, used = _binding(sc.perspectives[0]), _binding(mapping.perspective_used)
            for key in selected:
                if selected[key] != used[key]:
                    if key == "obligation":
                        issues.append("给付义务表述发生变化，程序不能判定是否同义，需核查")
                    else:
                        issues.append(f"主体关系字段 {key} 与选择阶段不一致")
        used_selection = sc.model_copy(update={"perspectives": [mapping.perspective_used]})
        already = set(selection_issues(sc, extracted, facts))
        issues.extend(f"映射依据核查：{message}"
                      for message in selection_issues(used_selection, extracted, facts)
                      if message not in already)
    if mapping.narrator_ids_used is not None and set(mapping.narrator_ids_used) != set(extracted.narrator_ids):
        used_n, extracted_n = set(mapping.narrator_ids_used), set(extracted.narrator_ids)
        if used_n and used_n < extracted_n:
            # heldout_v5 m23: extraction listed both parties as narrator
            # candidates, the mapper resolved it to one of them
            issues.append("叙述者候选在映射中缩小为 " + "、".join(sorted(used_n)) + "，需核查")
        else:
            issues.append("映射报告的叙述者编号与事实抽取不一致")
    if "perspective_conflicts" not in mapping.model_fields_set:
        issues.append("要件映射未完成主体与事实冲突检查")
    issues.extend(f"模型报告主体冲突：{message}" for message in mapping.perspective_conflicts if message.strip())
    return issues


def reasoning_review_reasons(mapping: ElementMapping, facts: list[Fact]) -> list[str]:
    """Triage existing outputs, never certify prose or rewrite legal statuses."""
    reasons = ["自然语言主体指代及事实到法律判断的推理尚未经人工复核；结构一致不代表论证正确"]
    if mapping.narrator_ids_used is None:
        reasons.append("映射未报告叙述者编号，无法进行该项结构核对")
    elif not mapping.narrator_ids_used:
        reasons.append("叙述者身份尚不明确，不得默认其为请求权人")
    uncertain = {f.id for f in facts if f.certainty == "uncertain"}
    judgments = list(mapping.elements) + list(mapping.quantum_constraints)
    for d in mapping.defenses:
        judgments.extend(d.elements + d.obligations)
        if d.blocking_rule:
            judgments.append(d.blocking_rule)
    for j in judgments:
        if j.status in ("supported", "contradicted") and j.fact_ids and set(j.fact_ids) <= uncertain:
            key = getattr(j, "element_id", None) or j.rule_id
            reasons.append(f"{key} 的确定性判断仅引用 uncertain 事实，需复核主张来源及佐证；未改写状态")
    return reasons
