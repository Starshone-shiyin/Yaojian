"""Synthetic, HTTP-mocked role regressions; no evaluation dataset is loaded."""

from copy import deepcopy
import json
from types import SimpleNamespace

import httpx
import pytest

import yaojian.graph.pipeline as pipe
from yaojian.graph.llm import LLMClient
from yaojian.graph.perspective import is_blocking, mapping_issues, selection_issues
from yaojian.graph.schemas import (
    Analysis, ClaimPerspective, ClaimSelection, ElementMapping, ExtractedFacts,
)
from test_graph import FakeQdrant, SPECS, map_json


def scenario(narrator="甲", performance="交付设备", third_party=False):
    clauses = [f"甲与乙约定由乙{performance}、甲支付价款。",
               f"乙承认未按时{performance}。", "甲要求乙赔偿。", "甲称存在额外支出，尚未核实。"]
    if third_party:
        clauses.append("乙委托丙承运，丙未及时运输。")
    question = f"我是{narrator}。" + "".join(clauses)
    people = [{"id": pid, "label": name, "aliases": [], "source_span": name,
               "certainty": "stated"} for pid, name in [("P1", "甲"), ("P2", "乙")]]
    if third_party:
        people.append({"id": "P3", "label": "丙", "source_span": "丙", "certainty": "stated"})
    facts = {"participants": people, "narrator_ids": ["P1" if narrator == "甲" else "P2"],
             "facts": [{"id": f"F{i}", "statement": clause, "source_span": clause,
                        "actor_ids": (["P2"] if i == 2 else ["P1"] if i in (3, 4)
                                      else ["P3"] if i == 5 else []),
                        "certainty": "uncertain" if i == 4 else "stated"}
                       for i, clause in enumerate(clauses, 1)], "requests": ["是否需要赔偿？"]}
    perspective = {"claimant_id": "P1", "respondent_id": "P2", "obligation": performance,
                   "creditor_id": "P1", "debtor_id": "P2", "alleged_breacher_id": "P2",
                   "debtor_staff_ids": [],
                   "third_party_ids": ["P3"] if third_party else [],
                   "fact_ids": ["F1", "F2", "F3"], "conduct_fact_ids": ["F2"], "certainty": "stated"}
    selected = {"selected": [{"claim_id": "contract_damages", "reason": "甲向乙主张赔偿",
                              "fact_ids": ["F3"], "perspectives": [perspective]}]}
    mapping = map_json()
    mapping["perspective_used"] = deepcopy(perspective)
    mapping["narrator_ids_used"] = facts["narrator_ids"].copy()
    mapping["elements"][2].update(status="unclear", fact_ids=["F4"], rationale="损失为未经核实的主张")
    mapping["elements"][3].update(status="unclear", fact_ids=["F4"], rationale="因果关系待核实")
    return question, facts, selected, [mapping]


def run_case(monkeypatch, data):
    question, extracted, selection, mappings = data
    calls, events = [], []

    class Corpus(FakeQdrant):
        def retrieve(self, **kwargs):
            events.append("norm")
            return super().retrieve(**kwargs)

    def handler(request):
        prompt = json.loads(request.content)["messages"][0]["content"]
        calls.append(prompt)
        if len(calls) == 1:
            events.append("extract")
            output = extracted
        elif len(calls) == 2:
            events.append("select")
            output = selection
        else:
            assert "norm" in events  # grounded text and identities precede model judgment
            events.append("map")
            output = mappings[len(calls) - 3]
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(output)}}]})

    monkeypatch.setattr(pipe, "search", lambda *args, **kwargs: [])
    settings = SimpleNamespace(llm_model="mock", llm_temperature=0, collection="test")
    with httpx.Client(transport=httpx.MockTransport(handler), base_url="https://mock/v1") as http:
        result = pipe.analyze(question, use_cache=False, settings=settings,
                              llm=LLMClient(settings=settings, client=http),
                              client=Corpus(), specs=SPECS)
    assert len(calls) == 2 + len(mappings)  # no entity resolution or repair call
    return result, calls


def mapping_context(prompt):
    return json.loads(prompt.split("## 已选择的请求权（方向提示，不是事实证据）\n", 1)[1]
                      .split("\n\n## 程序发现", 1)[0])


@pytest.mark.parametrize("narrator", ["甲", "乙"])
@pytest.mark.parametrize("performance", ["交付设备", "提交设计稿", "运输鲜花"])
def test_mirror_narrators_and_admitted_nonperformance(monkeypatch, narrator, performance):
    """w14 mechanism, different vocabulary/domains; not live-model accuracy."""
    data = scenario(narrator, performance)
    result, calls = run_case(monkeypatch, data)
    claim = result.selected_claims[0]
    assert claim.perspective_status == "consistent"
    assert claim.perspective_used.claimant_id == "P1"
    assert claim.perspective_used.respondent_id == "P2"
    assert result.narrator_ids == (["P1"] if narrator == "甲" else ["P2"])
    assert claim.elements[1].status == "supported"
    assert claim.elements[2].status == claim.elements[3].status == "unclear"
    assert claim.summary == "待补充事实"
    selection_input = json.loads(calls[1].split("## 事实与诉求\n", 1)[1])
    mapping_input = json.loads(calls[2].split("\n\n## 事实\n", 1)[1])
    assert selection_input == mapping_input
    assert mapping_input["facts"][1]["actor_ids"] == ["P2"]
    assert mapping_context(calls[2])["perspectives"] == data[2]["selected"][0]["perspectives"]
    assert mapping_input["facts"][3]["certainty"] == "uncertain"
    assert "verified_norms" in calls[2]


def test_mutual_obligations_opposite_claims_are_not_merged(monkeypatch):
    question, facts, selected, mappings = scenario()
    clause = "甲承认未按时付款，乙也向甲要求赔偿。"
    question += clause
    facts["facts"].append({"id": "F5", "statement": clause, "source_span": clause,
                           "actor_ids": ["P1"], "certainty": "stated"})
    reverse = {"claimant_id": "P2", "respondent_id": "P1", "obligation": "支付价款",
               "creditor_id": "P2", "debtor_id": "P1", "alleged_breacher_id": "P1",
               "third_party_ids": [], "fact_ids": ["F1", "F5"], "conduct_fact_ids": ["F5"], "certainty": "stated"}
    selected["selected"].append({"claim_id": "contract_damages", "reason": "乙向甲请求赔偿",
                                 "fact_ids": ["F5"], "perspectives": [reverse]})
    reverse_mapping = deepcopy(mappings[0])
    reverse_mapping["perspective_used"] = deepcopy(reverse)
    reverse_mapping["elements"][1].update(fact_ids=["F5"], rationale="甲未付款")
    mappings.append(reverse_mapping)
    result, calls = run_case(monkeypatch, (question, facts, selected, mappings))
    assert len(result.selected_claims) == 2
    assert all(c.perspective_status == "consistent" for c in result.selected_claims)
    assert [c.perspective_used.debtor_id for c in result.selected_claims] == ["P2", "P1"]
    ids = [node["id"] for node in result.graph["nodes"]]
    assert len(ids) == len(set(ids))
    for c in result.selected_claims:
        assert f"C_{c.instance_id}" in result.mermaid
    assert mapping_context(calls[2])["instance_id"] != mapping_context(calls[3])["instance_id"]


def test_third_party_actor_not_forced_to_be_contract_debtor(monkeypatch):
    data = scenario("乙", third_party=True)
    p = data[2]["selected"][0]["perspectives"][0]
    p["alleged_breacher_id"] = "P3"
    p["fact_ids"].append("F5")
    p["conduct_fact_ids"] = ["F5"]
    data[3][0]["perspective_used"] = deepcopy(p)
    result, _ = run_case(monkeypatch, data)
    claim = result.selected_claims[0]
    assert claim.perspective_status == "consistent"  # structural, not liability verification
    assert claim.perspective_used.debtor_id == claim.perspective_used.respondent_id == "P2"
    assert claim.perspective_used.alleged_breacher_id == "P3"
    assert claim.perspective_used.third_party_ids == ["P3"]


def test_alias_changes_do_not_create_new_identity(monkeypatch):
    data = list(scenario("乙"))
    data[0] += "乙也称供应商。"
    data[1]["participants"][1].update(aliases=["供应商"], source_span="乙也称供应商")
    data[1]["facts"][1]["actor"] = "供应商"
    data[2]["selected"][0]["reason"] = "买方向供应商乙主张赔偿"
    result, calls = run_case(monkeypatch, data)
    assert result.selected_claims[0].perspective_status == "consistent"
    assert result.facts[1].actor_ids == ["P2"]
    assert "供应商" in calls[1] and "供应商" in calls[2]


@pytest.mark.parametrize("mode", ["unknown", "alternatives", "uncertain_identity", "uncertain_direction"])
def test_unresolved_identity_never_yields_aggregate_conclusion(monkeypatch, mode):
    data = scenario()
    perspectives = data[2]["selected"][0]["perspectives"]
    if mode == "unknown":
        perspectives[0]["claimant_id"] = None
    elif mode == "alternatives":
        alternative = deepcopy(perspectives[0])
        alternative.update(claimant_id="P2", respondent_id="P1", certainty="uncertain")
        perspectives.append(alternative)
    elif mode == "uncertain_identity":
        data[1]["participants"][0]["certainty"] = "uncertain"
    else:
        perspectives[0]["certainty"] = "uncertain"
    data[3][0]["perspective_used"] = deepcopy(perspectives[0])
    for element in data[3][0]["elements"]:
        element.update(status="supported", fact_ids=["F1"])
    result, calls = run_case(monkeypatch, data)
    claim = result.selected_claims[0]
    assert claim.perspective_status == "needs_review"
    assert claim.summary == "待核查主体视角"
    assert all(e.status == "supported" for e in claim.elements)  # no legal label rewrite
    assert all(d.summary == "待核查主体视角" for d in claim.defenses)
    assert len(claim.perspectives) == len(perspectives)  # no forced choice or lost alternatives
    assert claim.perspective_issues and claim.open_questions
    assert "程序发现的主体待核查项" in calls[2]


@pytest.mark.parametrize("mode", ["swapped", "obligation", "sources", "new_id", "missing_echo",
                                 "missing_check", "fact_conflict"])
def test_mapping_conflict_gates_both_positive_and_negative_conclusions(monkeypatch, mode):
    data = scenario("乙")
    mapping = data[3][0]
    mapping["elements"][1].update(status="contradicted", rationale="模拟错误的否定判断")
    if mode == "swapped":
        mapping["perspective_used"].update(claimant_id="P2", respondent_id="P1")
    elif mode == "obligation":
        mapping["perspective_used"]["obligation"] = "支付价款"
    elif mode == "sources":
        mapping["perspective_used"]["fact_ids"] = ["F99"]
    elif mode == "new_id":
        mapping["perspective_used"]["respondent_id"] = "乙"
    elif mode == "missing_echo":
        mapping.pop("perspective_used")
    elif mode == "missing_check":
        mapping.pop("perspective_conflicts")
    else:
        mapping["perspective_conflicts"] = ["F2 所述行为人与本项给付解释冲突，需要核查"]
    result, _ = run_case(monkeypatch, data)
    claim = result.selected_claims[0]
    assert claim.perspective_status == "needs_review"
    assert claim.summary == "待核查主体视角"  # cannot report 要件不满足 based on a switched role
    assert claim.elements[1].status == "contradicted"
    assert claim.perspectives[0].respondent_id == "P2"  # no silent upstream rewrite
    assert any("perspective/" in w for w in result.warnings)


@pytest.mark.parametrize("mode", ["invented_participant", "duplicate_id",
                                 "bad_role", "bad_source", "same_party"])
def test_invalid_identity_references_are_not_certified(monkeypatch, mode):
    data = scenario()
    p = data[2]["selected"][0]["perspectives"][0]
    if mode == "invented_participant":
        data[1]["participants"][1]["source_span"] = "原文不存在的人"
    elif mode == "duplicate_id":
        data[1]["participants"].append(deepcopy(data[1]["participants"][1]))
    elif mode == "bad_actor":
        data[1]["facts"][1]["actor_ids"] = ["P999"]
    elif mode == "bad_role":
        p["respondent_id"] = "供应商乙"  # alias cannot replace a stable reference
    elif mode == "bad_source":
        p["fact_ids"] = ["F99"]
    else:
        p["respondent_id"] = p["claimant_id"]
    data[3][0]["perspective_used"] = deepcopy(p)
    result, _ = run_case(monkeypatch, data)
    assert result.selected_claims[0].perspective_status == "needs_review"
    if mode in ("invented_participant", "duplicate_id"):
        assert "P2" not in {p.id for p in result.participants}


def test_legacy_schema_parses_but_cannot_silently_bypass_role_check(monkeypatch):
    data = scenario()
    data[1].pop("participants")
    data[1].pop("narrator_ids")
    for f in data[1]["facts"]:
        f.pop("actor_ids")
    data[2]["selected"][0].pop("perspectives")
    data[3][0].pop("perspective_used")
    data[3][0].pop("perspective_conflicts")
    assert ExtractedFacts.model_validate(data[1]).participants == []
    assert ClaimSelection.model_validate(data[2]).selected[0].perspectives == []
    assert Analysis.model_validate({"question": "旧报告", "facts": []}).participants == []
    result, _ = run_case(monkeypatch, data)
    claim = result.selected_claims[0]
    assert claim.summary == "待核查主体视角"
    assert claim.perspective_status == "needs_review"
    assert claim.elements[1].status == "supported"


def test_role_evidence_list_order_does_not_create_false_conflict(monkeypatch):
    data = scenario()
    data[3][0]["perspective_used"]["fact_ids"].reverse()
    result, _ = run_case(monkeypatch, data)
    assert result.selected_claims[0].perspective_status == "consistent"


@pytest.mark.parametrize("actor_ids", [["P1"], ["P1", "P2"], []])
def test_selection_and_mapper_agreement_cannot_hide_extraction_conflict(monkeypatch, actor_ids):
    data = scenario("乙")
    data[1]["facts"][1]["actor_ids"] = actor_ids
    # Both downstream stages agree with each other, but not with extraction.
    # Still detected, but advisory: on natural dev cases this check fired only on
    # correct directions (observer-phrased or thing-as-subject conduct facts).
    result, _ = run_case(monkeypatch, data)
    claim = result.selected_claims[0]
    assert claim.perspectives[0] == claim.perspective_used
    assert any("行为事实 F2" in w for w in result.warnings)
    assert claim.perspective_status == "consistent"
    assert claim.elements[1].status == "supported"
    assert claim.summary != "待核查主体视角"


def test_unregistered_fact_actor_is_warned_not_gated(monkeypatch):
    data = scenario()
    data[1]["facts"][1]["actor_ids"] = ["P999"]
    result, _ = run_case(monkeypatch, data)
    assert any("未登记的主体" in w for w in result.warnings)
    assert result.selected_claims[0].perspective_status == "consistent"


def test_duplicate_fact_ids_fail_before_claim_selection(monkeypatch):
    data = scenario()
    data[1]["facts"][1]["id"] = "F1"
    with pytest.raises(ValueError, match="duplicate extracted fact IDs"):
        run_case(monkeypatch, data)


def _selection_parts(staff=None, third=None, actor="P4"):
    """SelectedClaim + extracted/facts with employee P4 as the conduct actor."""
    data = scenario("乙")
    facts_d = data[1]
    facts_d["participants"].append(
        {"id": "P4", "label": "乙的技术员", "source_span": "乙的技术员",
         "certainty": "stated"})
    facts_d["facts"][1]["actor_ids"] = [actor]  # F2 conduct actor = P4
    pers = data[2]["selected"][0]["perspectives"][0]
    pers["debtor_staff_ids"] = staff or []
    pers["third_party_ids"] = third or []
    sc = ClaimSelection.model_validate(data[2]).selected[0]
    ex = ExtractedFacts.model_validate(facts_d)
    return sc, ex


def test_debtor_staff_actor_is_consistent():
    # a. employee P4 listed in debtor_staff_ids, conduct fact actor P4 -> no issues
    sc, ex = _selection_parts(staff=["P4"])
    assert selection_issues(sc, ex, ex.facts) == []


def test_unlisted_employee_actor_is_advisory_only():
    # b. same employee in neither staff nor third parties -> advisory actor issue
    sc, ex = _selection_parts()
    issues = selection_issues(sc, ex, ex.facts)
    assert issues and all(i.startswith("行为事实") for i in issues)
    assert all(not is_blocking(i) for i in issues)


def test_staff_and_third_party_overlap_blocks():
    # c. same id in both lists -> blocking issue
    sc, ex = _selection_parts(staff=["P4"], third=["P4"])
    issues = selection_issues(sc, ex, ex.facts)
    hit = [i for i in issues if "同一主体不能同时列为债务人员工" in i]
    assert hit and all(is_blocking(i) for i in hit)


def test_unregistered_staff_id_blocks():
    # d. staff id not in participants -> existing unregistered-participant issue
    sc, ex = _selection_parts(staff=["P9"])
    issues = selection_issues(sc, ex, ex.facts)
    hit = [i for i in issues if "未登记的主体" in i]
    assert hit and all(is_blocking(i) for i in hit)


def test_legacy_perspective_without_staff_field_parses():
    # e. legacy JSON without debtor_staff_ids -> []
    p = ClaimPerspective.model_validate({
        "claimant_id": "P1", "respondent_id": "P2", "obligation": "o",
        "creditor_id": "P1", "debtor_id": "P2", "certainty": "stated"})
    assert p.debtor_staff_ids == []


def test_mapping_dropped_staff_id_blocks():
    # f. mapping echo drops the staff id -> binding mismatch, blocking
    sc, ex = _selection_parts(staff=["P4"])
    used = sc.perspectives[0].model_dump()
    used["debtor_staff_ids"] = []
    mapping = ElementMapping.model_validate(
        {**map_json(), "perspective_used": used})
    issues = mapping_issues(sc, mapping, ex, ex.facts)
    hit = [i for i in issues if "主体关系字段 debtor_staff_ids" in i]
    assert hit and all(is_blocking(i) for i in hit)
