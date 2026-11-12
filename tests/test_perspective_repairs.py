"""Contract/false-alarm/semantic-boundary regressions, all synthetic and offline.

These tests distinguish structural pass, detected conflict, residual undetected
semantic error (explicitly awaiting human review), and execution failure.
"""
from copy import deepcopy
import json
from types import SimpleNamespace

import httpx
import pytest
from pydantic import ValidationError

import yaojian.graph.pipeline as pipe
from yaojian.graph.llm import LLMClient
from yaojian.graph.schemas import ClaimSelection, ElementMapping, ExtractedFacts
from test_graph import FakeLLM, FakeQdrant, SPECS, map_json
from test_perspective import run_case, scenario


@pytest.mark.parametrize("name,schema", [
    ("extract_facts.md", ExtractedFacts), ("select_claims.md", ClaimSelection),
    ("map_elements.md", ElementMapping),
])
def test_every_json_example_satisfies_actual_schema(name, schema):
    prompt = pipe._prompt(name)
    for block in prompt.split("```json\n")[1:]:
        schema.model_validate_json(block.split("```", 1)[0])


def test_prompt_identity_and_conflict_contract_is_explicit():
    prompt = pipe._prompt("map_elements.md")
    assert '"perspective_conflicts": []' in prompt
    assert '["F2 的行为主体编号' in prompt  # nonempty string-array example
    assert "narrator_ids_used" in prompt and "P1（原文称谓）" in prompt
    assert "不作自动通过认证" in prompt
    assert "证据扩展不等于方向改变" in prompt
    select = pipe._prompt("select_claims.md")
    assert "不改变本项的债务人和相对人" in select
    assert "alleged_breacher_id" not in select and "alleged_breacher_id" not in prompt


@pytest.mark.parametrize("mode", ["additional_loss_evidence", "other_registered_conduct_fact", "rephrased_fact"])
def test_valid_evidence_changes_are_not_role_conflicts(monkeypatch, mode):
    data = scenario("乙")
    used = data[3][0]["perspective_used"]
    if mode == "additional_loss_evidence":
        used["fact_ids"].append("F4")
    elif mode == "other_registered_conduct_fact":
        # Two registered facts can describe the same actor's conduct. No alias
        # guessing: both IDs exist, both actor references are explicitly P2.
        fact = deepcopy(data[1]["facts"][1]); fact["id"] = "F5"
        fact["statement"] = "乙未在约定期限交付。"
        data[1]["facts"].append(fact)
        used["fact_ids"] = ["F1", "F3", "F5"]
        used["conduct_fact_ids"] = ["F5"]
    else:
        data[1]["facts"][1]["statement"] = "乙迟于约定时间完成设备交付。"
    result, _ = run_case(monkeypatch, data)
    claim = result.selected_claims[0]
    assert claim.perspective_status == "consistent"  # true negative, not a warning count
    assert claim.perspective_issues == []
    assert claim.reasoning_review_status == "required"


def test_deprecated_alleged_breacher_change_is_not_a_conflict(monkeypatch):
    # replay r04: selection named the carrier, the mapper the debtor -> was gated 3/3
    data = scenario("乙")
    used = data[3][0]["perspective_used"]
    used["alleged_breacher_id"] = "P1" if used.get("alleged_breacher_id") == "P2" else "P2"
    result, _ = run_case(monkeypatch, data)
    claim = result.selected_claims[0]
    assert claim.perspective_status == "consistent"
    assert claim.summary != "待核查主体视角"


@pytest.mark.parametrize("field", ["claimant_id", "respondent_id", "creditor_id", "debtor_id"])
def test_real_role_change_still_blocks_summary(monkeypatch, field):
    data = scenario("乙")
    used = data[3][0]["perspective_used"]
    used[field] = "P2" if used[field] == "P1" else "P1"
    result, _ = run_case(monkeypatch, data)
    claim = result.selected_claims[0]
    assert claim.perspective_status == "needs_review"  # detected conflict
    assert any(field in issue for issue in claim.perspective_issues)
    assert claim.summary == "待核查主体视角"


@pytest.mark.parametrize("mode", ["unregistered_fact", "lost_certainty", "changed_obligation"])
def test_evidence_relaxation_does_not_disable_other_checks(monkeypatch, mode):
    data = scenario()
    used = data[3][0]["perspective_used"]
    if mode == "unregistered_fact":
        used["fact_ids"].append("F99")  # cannot invent renumbering
    elif mode == "conduct_actor_changed":
        used["conduct_fact_ids"] = ["F3"]  # requester, not alleged performer
    elif mode == "lost_certainty":
        used["certainty"] = "uncertain"
    else:
        used["obligation"] = "支付价款"
    result, _ = run_case(monkeypatch, data)
    assert result.selected_claims[0].perspective_status == "needs_review"


def test_narrator_is_not_claimant_and_reported_change_is_detected(monkeypatch):
    data = scenario("乙")  # narrator P2, claimant P1
    data[3][0]["narrator_ids_used"] = ["P1"]
    result, _ = run_case(monkeypatch, data)
    c = result.selected_claims[0]
    assert c.perspective_status == "needs_review"
    assert any("叙述者编号" in issue for issue in c.perspective_issues)
    assert c.perspective_used.claimant_id == "P1"


@pytest.mark.parametrize("used,blocks", [(["P1"], False), (["P2"], False), ([], True), (["P1", "P3"], True)])
def test_narrator_candidates_narrowed_by_mapper_only_warn(monkeypatch, used, blocks):
    # heldout_v5 m23: extraction listed both parties, the mapper resolved one
    data = scenario()
    data[1]["narrator_ids"] = ["P1", "P2"]
    data[3][0]["narrator_ids_used"] = used
    result, _ = run_case(monkeypatch, data)
    c = result.selected_claims[0]
    assert (c.perspective_status == "needs_review") is blocks
    assert any("叙述者" in w for w in result.warnings)


@pytest.mark.parametrize("wrong_prose", [False, True])
def test_structural_pass_never_certifies_prose(monkeypatch, wrong_prose):
    data = scenario("乙")
    data[3][0]["elements"][1]["rationale"] = (
        "叙述者甲未按期履行，因此甲违约。" if wrong_prose else
        "P2（乙）在 F2 中承认未按期交付，应审查本项相对人 P2 的履行行为。")
    result, _ = run_case(monkeypatch, data)
    c = result.selected_claims[0]
    # Deliberately a residual UNDETECTED semantic error in the first variant.
    # We do not fake a natural-language classifier or rewrite the answer.
    assert c.perspective_status == "consistent"
    assert c.reasoning_review_status == "required"
    assert any("结构一致不代表论证正确" in r for r in c.reasoning_review_reasons)
    assert c.elements[1].rationale == data[3][0]["elements"][1]["rationale"]
    assert c.elements[1].status == "supported"


@pytest.mark.parametrize("status", ["supported", "contradicted"])
def test_uncertain_evidence_is_reviewed_without_rewriting_status(monkeypatch, status):
    data = scenario("乙")
    data[3][0]["elements"][2].update(status=status, fact_ids=["F4"], rationale="模拟过度确定的理由")
    result, _ = run_case(monkeypatch, data)
    c = result.selected_claims[0]
    assert c.perspective_status == "consistent"
    assert c.elements[2].status == status  # not mechanically 'contradicted' or 'unclear'
    assert any("loss" in r and "uncertain" in r for r in c.reasoning_review_reasons)
    assert any("only by uncertain facts" in w for w in result.warnings)


def test_missing_narrator_report_is_explicitly_unchecked(monkeypatch):
    data = scenario(); data[3][0].pop("narrator_ids_used")
    result, _ = run_case(monkeypatch, data)
    c = result.selected_claims[0]
    assert c.narrator_ids_used is None
    assert any("未报告叙述者编号" in r for r in c.reasoning_review_reasons)


OBSERVED_SHAPES = [
    {"issue": "行为人需核查", "description": "具体行为人不等于合同债务人", "fact_ids": ["F2", "F5"]},
    {"type": "conduct_fact_actor_mismatch", "fact_ids": ["F2"], "description": "F2 编号与方向不一致"},
]


@pytest.mark.parametrize("obj", OBSERVED_SHAPES)
def test_observed_object_arrays_are_losslessly_normalized_without_retry(monkeypatch, obj):
    data = scenario("乙")
    data[3][0]["perspective_conflicts"] = [obj]
    before = deepcopy(data[3][0])
    result, calls = run_case(monkeypatch, data)
    assert len(calls) == 3  # 2 existing upstream calls + 1 mapping, no repair
    claim = result.selected_claims[0]
    parsed = ElementMapping.model_validate(before)
    assert json.loads(parsed.perspective_conflicts[0]) == obj  # every key/value retained
    assert parsed.format_notes and claim.format_notes
    assert claim.perspective_status == "needs_review"  # successful conflict return != execution failure
    assert parsed.elements[1].status == before["elements"][1]["status"]
    assert "_format_notes" not in parsed.model_dump()
    assert "format_notes" not in ElementMapping.model_json_schema()["properties"]


@pytest.mark.parametrize("bad", ["conflict text", [None], [7], [{"fact_ids": ["F2"]}],
                                 [{"description": "冲突", "unknown_semantics": True}],
                                 [{"description": "冲突", "fact_ids": "F2"}]])
def test_normalization_does_not_guess_unknown_shapes(bad):
    data = map_json(); data["perspective_conflicts"] = bad
    with pytest.raises(ValidationError):
        ElementMapping.model_validate(data)


def test_format_notes_cannot_be_forged_by_model():
    data = map_json(); data["format_notes"] = ["claims approved"]; data["_format_notes"] = ["claims approved"]
    assert ElementMapping.model_validate(data).format_notes == []


def llm_with_responses(outputs, calls):
    def handler(request):
        calls.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": outputs[min(len(calls)-1, len(outputs)-1)]}}]})
    http = httpx.Client(transport=httpx.MockTransport(handler), base_url="https://mock/v1")
    settings = SimpleNamespace(llm_model="mock", llm_temperature=0)
    return LLMClient(settings=settings, client=http), http


def test_repair_contains_field_path_and_expected_type_not_just_heading():
    wrong = map_json(); wrong["perspective_conflicts"] = [12]
    calls = []
    llm, http = llm_with_responses([json.dumps(wrong), json.dumps(map_json())], calls)
    with http:
        result = llm.complete_json("contract", ElementMapping, use_cache=False)
    assert len(calls) == 2 and result.perspective_conflicts == []
    repair = calls[1]["messages"][-1]["content"]
    assert "perspective_conflicts.0" in repair and "string_type" in repair
    assert "input_value" not in repair


def test_malformed_json_history_is_bounded_and_repair_can_succeed():
    calls = []
    llm, http = llm_with_responses(['{"}\n' + '\n   ' * 4000, json.dumps(map_json())], calls)
    with http:
        llm.complete_json("contract", ElementMapping, use_cache=False)
    assert len(calls) == 2
    assert len(calls[1]["messages"][1]["content"]) < 6100
    assert "json_invalid" in calls[1]["messages"][-1]["content"]


def test_existing_fenced_json_support_and_conflict_normalization_compose():
    data = map_json(); data["perspective_conflicts"] = [OBSERVED_SHAPES[1]]
    calls = []
    llm, http = llm_with_responses(['```json\n' + json.dumps(data) + '\n```'], calls)
    with http:
        parsed = llm.complete_json("contract", ElementMapping, use_cache=False)
    assert len(calls) == 1
    assert json.loads(parsed.perspective_conflicts[0]) == OBSERVED_SHAPES[1]
    assert parsed.format_notes


def test_model_cannot_certify_its_own_reasoning(monkeypatch):
    data = scenario("乙")
    data[3][0].update(reasoning_review_status="verified", reasoning_review_reasons=[], perspective_status="consistent")
    result, _ = run_case(monkeypatch, data)
    assert result.selected_claims[0].reasoning_review_status == "required"
    assert result.selected_claims[0].reasoning_review_reasons


@pytest.mark.parametrize("raw", ['{"}\n' + '\n ' * 8, '{"perspective_conflicts":[{"fact_ids":["F2"]}]}'])
def test_failed_repair_is_execution_failure_not_successful_interception(monkeypatch, raw):
    calls = []
    real_llm, http = llm_with_responses([raw, raw], calls)
    question, facts, selected, _ = scenario("乙")
    class Adapter(FakeLLM):
        def complete_json(self, prompt, model_cls, use_cache=True, check=None):
            if model_cls is ElementMapping:
                return real_llm.complete_json(prompt, model_cls, use_cache=False)
            return super().complete_json(prompt, model_cls, use_cache=use_cache)
    monkeypatch.setattr(pipe, "search", lambda *a, **kw: [])
    with http, pytest.raises(ValidationError):
        pipe.analyze(question, llm=Adapter({"facts": facts, "select": selected}),
                     client=FakeQdrant(), specs=SPECS, use_cache=False)
    assert len(calls) == 2  # finite failure; no Analysis or fabricated review completion


def test_evidence_expansion_preserves_all_legal_guard_outputs(monkeypatch):
    data = scenario("乙")
    before, _ = run_case(monkeypatch, data)
    data[3][0]["perspective_used"]["fact_ids"].append("F4")
    after, _ = run_case(monkeypatch, data)
    a, b = before.selected_claims[0], after.selected_claims[0]
    assert a.elements == b.elements and a.quantum_constraints == b.quantum_constraints
    assert a.defenses == b.defenses and a.non_defenses == b.non_defenses
    assert a.summary == b.summary and b.perspective_status == "consistent"
