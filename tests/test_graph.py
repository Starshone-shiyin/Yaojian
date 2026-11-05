import json
from types import SimpleNamespace

import httpx
import pytest

import yaojian.eval.graph_eval as ge
import yaojian.graph.pipeline as pipe
from yaojian.graph.llm import LLMClient
from yaojian.graph.pipeline import _fetch_norm, _validate_mapping, analyze
from yaojian.graph.schemas import (
    ElementMapping,
    ExtractedFacts,
)
from yaojian.graph.specs import BasisRef, ClaimSpec, load_claim_specs

QUESTION = "我们签了合同，对方没交货，我们损失了五万元。能要求赔偿吗？"

SPECS = load_claim_specs()
SPEC = SPECS["contract_damages"]


def test_real_spec_validates():
    specs = load_claim_specs()
    spec = specs["contract_damages"]
    assert spec.quantum_constraints and spec.elements
    assert all(e.burden for e in spec.elements)
    fm = next(d for d in spec.defenses if d.id == "force_majeure")
    assert fm.obligations and fm.obligations[0].id == "fm_notice"
    assert fm.blocking_rule.burden


def test_loader_rejects_missing_burden(tmp_path):
    bad = {
        "id": "x", "label": "x", "applies_when": "x",
        "elements": [{"id": "e1", "label": "l"}],
    }
    p = tmp_path / "bad.json"
    p.write_text(json.dumps(bad, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(Exception):
        load_claim_specs(tmp_path)


def test_fetch_norm_paragraph():
    class C:
        def retrieve(self, collection_name=None, ids=None, with_payload=None, **kw):
            return [SimpleNamespace(
                id=ids[0],
                payload={"article_label": "第五百九十二条",
                         "text": "全文", "paragraphs": ["第一款内容", "第二款内容"]},
            )]

    ref = BasisRef(law_name="中华人民共和国民法典", article_no=592, paragraph=2)
    n = _fetch_norm(C(), "c", ref)
    assert n.text == "第二款内容"
    assert n.article_label == "第五百九十二条第二款"
    with pytest.raises(RuntimeError):
        _fetch_norm(C(), "c", BasisRef(law_name="中华人民共和国民法典",
                                       article_no=592, paragraph=3))


def facts_json():
    return {
        "facts": [
            {"id": "F1", "statement": "双方签了合同", "actor": "我们",
             "source_span": "签了合同", "certainty": "stated"},
            {"id": "F2", "statement": "对方没交货", "actor": "对方",
             "source_span": "对方 没交货", "certainty": "stated"},
            {"id": "F3", "statement": "损失五万元", "actor": "我们",
             "source_span": "不存在的片段", "certainty": "stated"},
        ],
        "requests": ["能要求赔偿吗？"],
    }


def select_json():
    return {"selected": [{"claim_id": "contract_damages", "reason": "违约赔偿",
                          "fact_ids": ["F1", "F99"]}],
            "uncovered_requests": []}


def map_json():
    return {
        "elements": [
            {"element_id": "contract_valid", "status": "supported", "fact_ids": ["F1"], "rationale": "已签约"},
            {"element_id": "breach", "status": "supported", "fact_ids": ["F2"], "rationale": "未交货"},
            {"element_id": "loss", "status": "no_facts", "fact_ids": [], "rationale": "无"},
            {"element_id": "causation", "status": "unclear", "fact_ids": ["F2"], "rationale": "关联待证"},
        ],
        "quantum_constraints": [
            {"element_id": "foreseeability", "status": "unclear", "fact_ids": ["F2"], "rationale": "范围待证"},
        ],
        "defenses": [
            {"defense_id": "force_majeure", "raised": True,
             "elements": [
                 {"element_id": "fm_event", "status": "supported", "fact_ids": ["F2"], "rationale": "r"},
                 {"element_id": "fm_causation", "status": "supported", "fact_ids": [], "rationale": "r"},
             ],
             "obligations": [
                 {"element_id": "fm_notice", "status": "supported", "fact_ids": ["F2"], "rationale": "r"},
             ],
             "blocking_rule": {"rule_id": "fm_after_delay", "status": "contradicted",
                               "fact_ids": ["F1"], "rationale": "r"}},
        ],
        "non_defenses": [
            {"non_defense_id": "third_party_cause", "triggered": False,
             "fact_ids": [], "rationale": "无"},
        ],
        "open_questions": ["损失具体多少？"],
    }


class FakeLLM:
    def __init__(self, outputs):
        self.outputs = outputs
        self.calls = []

    def complete_json(self, prompt, model_cls, use_cache=True):
        self.calls.append(prompt)
        if "请求权清单" in prompt:
            return model_cls.model_validate(self.outputs["select"])
        if "请求权配置" in prompt:
            return model_cls.model_validate(self.outputs["map"])
        return model_cls.model_validate(self.outputs["facts"])


class FakeQdrant:
    def retrieve(self, collection_name=None, ids=None, with_payload=None, **kw):
        out = []
        for pid in ids:
            out.append(SimpleNamespace(
                id=pid,
                payload={"article_label": "第X条", "text": "条文内容",
                         "paragraphs": ["款一", "款二"], "law_name": "法"},
            ))
        return out


def run_analyze(monkeypatch, outputs=None):
    outputs = outputs or {"facts": facts_json(), "select": select_json(), "map": map_json()}
    llm = FakeLLM(outputs)
    monkeypatch.setattr(pipe, "search", lambda *a, **kw: [
        SimpleNamespace(law_name="法", article_no=1, article_label="第一条",
                        chapter_path="", text="t", score=0.1, rank=1, point_id="p")])
    return analyze(QUESTION, llm=llm, client=FakeQdrant(), specs=SPECS), llm


def test_span_validation_excludes_invalid(monkeypatch):
    a, _ = run_analyze(monkeypatch)
    f3 = [f for f in a.facts if f.id == "F3"][0]
    assert f3.span_valid is False
    f2 = [f for f in a.facts if f.id == "F2"][0]
    assert f2.span_valid is True
    assert any("F3" in w for w in a.warnings)
    for ca in a.selected_claims:
        for e in ca.elements + ca.quantum_constraints:
            assert "F3" not in e.fact_ids


def test_selection_unknown_fact_ids_dropped(monkeypatch):
    a, _ = run_analyze(monkeypatch)
    ca = a.selected_claims[0]
    assert ca.selection_fact_ids == ["F1"]
    assert any("F99" in w for w in a.warnings)


def test_postvalidation_rules(monkeypatch):
    a, _ = run_analyze(monkeypatch)
    ca = a.selected_claims[0]
    el = {e.element_id: e for e in ca.elements}
    assert el["loss"].status == "no_facts"
    # all 4 liability elements present
    assert set(el) == {"contract_valid", "breach", "loss", "causation"}
    # foreseeability lives in quantum_constraints, not elements
    qc = {e.element_id: e for e in ca.quantum_constraints}
    assert set(qc) == {"foreseeability"}
    assert qc["foreseeability"].status == "unclear"
    # claim summary: causation unclear + loss no_facts -> 待补充事实
    assert ca.summary == "待补充事实"
    assert qc["foreseeability"].label in " ".join(ca.potential_issues) or any(
        "预见" in s for s in ca.potential_issues)
    assert any("损失" in s for s in ca.needs_evidence)
    # defenses
    defs = {d.defense_id: d for d in ca.defenses}
    assert defs["force_majeure"].raised is True
    assert defs["mitigation"].raised is False
    assert defs["contributory_fault"].raised is False
    assert any("missing from LLM" in w for w in a.warnings)
    de = {e.element_id: e for e in defs["force_majeure"].elements}
    assert de["fm_causation"].status == "no_facts"  # supported w/o fact ids -> no_facts
    assert de["fm_event"].status == "supported"
    ob = {e.element_id: e for e in defs["force_majeure"].obligations}
    assert ob["fm_notice"].status == "supported"
    assert defs["force_majeure"].blocking_rule.status == "contradicted"
    # fm_causation no_facts -> not all elements supported -> 待核实
    assert defs["force_majeure"].summary == "待核实"


def test_certainty_check_is_advisory_only():
    mapping = ElementMapping.model_validate({
        "elements": [
            {"element_id": "loss", "status": "supported", "fact_ids": ["F2"]},
            {"element_id": "causation", "status": "supported", "fact_ids": ["F1", "F2"]},
            {"element_id": "breach", "status": "contradicted", "fact_ids": ["F2"]},
        ],
        "defenses": [{"defense_id": "force_majeure", "raised": True,
                      "elements": [{"element_id": "fm_event", "status": "supported",
                                    "fact_ids": ["F2"]}],
                      "blocking_rule": {"rule_id": "fm_after_delay", "status": "supported",
                                        "fact_ids": ["F2"]}}],
    })
    warnings = []
    _validate_mapping(mapping, SPEC, {"F1", "F2"}, warnings, "contract_damages",
                      uncertain_fact_ids={"F2"})
    # statuses are never changed
    el = {e.element_id: e.status for e in mapping.elements}
    assert el == {**el, "loss": "supported", "causation": "supported", "breach": "contradicted"}
    fm = mapping.defenses[0]
    assert {e.element_id: e.status for e in fm.elements}["fm_event"] == "supported"
    assert fm.blocking_rule.status == "supported"
    # flagged: loss, breach (contradicted), fm_event, blocking_rule; not causation
    flagged = [w for w in warnings if "uncertain facts" in w]
    assert len(flagged) == 4 and all(w.endswith("-> review") for w in flagged)
    assert not any("/causation:" in w for w in flagged)


def test_trigger_element_contradicted_unraises_mitigation():
    def run(status):
        m = ElementMapping.model_validate({"defenses": [{
            "defense_id": "mitigation", "raised": True,
            "elements": [{"element_id": "mit_failure", "status": status, "fact_ids": ["F1"]},
                         {"element_id": "mit_extra_loss", "status": "unclear", "fact_ids": ["F1"]}]}]})
        w = []
        _validate_mapping(m, SPEC, {"F1"}, w, "contract_damages")
        return next(d for d in m.defenses if d.defense_id == "mitigation"), w

    d, w = run("contradicted")
    assert d.raised is False
    assert all(e.status == "no_facts" and e.fact_ids == [] for e in d.elements)
    assert any("trigger element mit_failure contradicted" in x for x in w)
    d, w = run("no_facts")
    assert d.raised is False and any("mit_failure no_facts" in x for x in w)
    for s in ("supported", "unclear"):
        d, _ = run(s)
        assert d.raised is True


def test_trigger_element_force_majeure_event():
    def run(status, fids):
        m = ElementMapping.model_validate({"defenses": [{
            "defense_id": "force_majeure", "raised": True,
            "elements": [{"element_id": "fm_event", "status": status, "fact_ids": fids},
                         {"element_id": "fm_causation", "status": "unclear", "fact_ids": ["F1"]}]}]})
        _validate_mapping(m, SPEC, {"F1"}, [], "contract_damages")
        return next(d for d in m.defenses if d.defense_id == "force_majeure").raised

    assert run("no_facts", []) is False       # only a third-party act, no event
    assert run("unclear", ["F1"]) is True     # an event vaguely stated: keep
    assert run("supported", ["F1"]) is True   # e.g. earthquake at the supplier


def test_trigger_element_must_be_defense_element(tmp_path):
    import yaojian.graph.specs as sp
    with pytest.raises(Exception):
        sp.DefenseSpec.model_validate({"id": "d", "label": "x", "trigger_element": "nope",
                                       "elements": [{"id": "e", "label": "l", "burden": "r"}]})


def test_missing_from_llm_flags():
    mapping = ElementMapping.model_validate({
        "elements": [{"element_id": "breach", "fact_ids": []},          # no status
                     {"element_id": "loss", "status": "no_facts"}],      # explicit
        "defenses": [
            {"defense_id": "force_majeure", "raised": True,
             "elements": [{"element_id": "fm_event", "status": "supported", "fact_ids": ["F1"]}]},
            {"defense_id": "mitigation", "raised": False},                # explicit false
        ],
        "non_defenses": [{"non_defense_id": "third_party_cause", "fact_ids": []}],  # no triggered
    })
    warnings = []
    _validate_mapping(mapping, SPEC, {"F1"}, warnings, "contract_damages")
    el = {e.element_id: e for e in mapping.elements}
    assert el["breach"].missing_from_llm and not el["loss"].missing_from_llm
    assert el["contract_valid"].missing_from_llm                     # omitted entirely
    d = {x.defense_id: x for x in mapping.defenses}
    assert not d["force_majeure"].missing_from_llm
    assert d["force_majeure"].blocking_rule.missing_from_llm         # omitted blocking rule
    assert not d["mitigation"].missing_from_llm
    assert not any(e.missing_from_llm for e in d["mitigation"].elements)  # derived
    assert d["contributory_fault"].missing_from_llm                  # defense omitted
    assert all(e.missing_from_llm for e in d["contributory_fault"].elements)
    assert mapping.non_defenses[0].missing_from_llm


def test_misplaced_judgments_routed():
    mapping = ElementMapping.model_validate({
        # foreseeability wrongly placed in `elements`; fm_notice wrongly in defense `elements`
        "elements": [{"element_id": "foreseeability", "status": "supported", "fact_ids": ["F1"]}],
        "defenses": [{"defense_id": "force_majeure", "raised": True,
                      "elements": [{"element_id": "fm_notice", "status": "supported", "fact_ids": ["F1"]}]}],
    })
    warnings = []
    _validate_mapping(mapping, SPEC, {"F1"}, warnings, "contract_damages")
    assert [e.element_id for e in mapping.quantum_constraints] == ["foreseeability"]
    assert mapping.quantum_constraints[0].status == "supported"
    de_ob = [e.element_id for e in mapping.defenses[0].obligations]
    assert de_ob == ["fm_notice"]
    assert mapping.defenses[0].obligations[0].status == "supported"
    assert sum("misplaced" in w for w in warnings) >= 2


def test_defense_summary_ignores_obligations():
    # fm_event+fm_causation supported, fm_notice no_facts, blocking no_facts -> 可能成立
    mapping = ElementMapping.model_validate({
        "elements": [{"element_id": e.id, "status": "supported", "fact_ids": ["F1"]}
                     for e in SPEC.elements],
        "quantum_constraints": [{"element_id": q.id, "status": "no_facts"}
                                for q in SPEC.quantum_constraints],
        "defenses": [{"defense_id": "force_majeure", "raised": True,
                      "elements": [
                          {"element_id": "fm_event", "status": "supported", "fact_ids": ["F1"]},
                          {"element_id": "fm_causation", "status": "supported", "fact_ids": ["F1"]},
                      ],
                      "obligations": [{"element_id": "fm_notice", "status": "no_facts"}],
                      "blocking_rule": {"rule_id": "fm_after_delay", "status": "no_facts"}}],
    })
    warnings = []
    _validate_mapping(mapping, SPEC, {"F1"}, warnings, "contract_damages")
    dj = mapping.defenses[0]
    from yaojian.graph.schemas import DefenseResult, ElementResult
    dres = DefenseResult(
        defense_id=dj.defense_id, label="x", raised=dj.raised,
        elements=[ElementResult(element_id=j.element_id, label=j.element_id,
                                status=j.status, fact_ids=j.fact_ids) for j in dj.elements],
        obligations=[ElementResult(element_id=j.element_id, label=j.element_id,
                                   status=j.status) for j in dj.obligations],
        blocking_rule=ElementResult(element_id="fm_after_delay", label="x",
                                    status=dj.blocking_rule.status),
    )
    assert pipe._defense_summary(dres) == "可能成立"


def test_contradicted_quantum_still_allows_claim(monkeypatch):
    outputs = {"facts": facts_json(), "select": select_json(), "map": map_json()}
    outputs["map"]["quantum_constraints"][0]["status"] = "contradicted"
    # all liability elements supported
    outputs["map"]["elements"] = [
        {"element_id": e.id, "status": "supported", "fact_ids": ["F1"], "rationale": "r"}
        for e in SPEC.elements
    ]
    a, _ = run_analyze(monkeypatch, outputs)
    assert a.selected_claims[0].summary == "初步成立（待复核）"


def test_raised_false_forces_obligations_no_facts():
    mapping = ElementMapping.model_validate({
        "elements": [{"element_id": e.id, "status": "no_facts"} for e in SPEC.elements],
        "defenses": [{"defense_id": "force_majeure", "raised": False,
                      "elements": [{"element_id": "fm_event", "status": "supported", "fact_ids": ["F1"]}],
                      "obligations": [{"element_id": "fm_notice", "status": "supported", "fact_ids": ["F1"]}],
                      "blocking_rule": {"rule_id": "fm_after_delay", "status": "supported", "fact_ids": ["F1"]}}],
    })
    warnings = []
    _validate_mapping(mapping, SPEC, {"F1"}, warnings, "contract_damages")
    dj = mapping.defenses[0]
    assert all(e.status == "no_facts" and e.fact_ids == [] for e in dj.elements + dj.obligations)
    assert dj.blocking_rule.status == "no_facts"
    assert any("raised=false" in w for w in warnings)


def _map_with_nd(triggered, fact_ids, fm_elements=None):
    fm_elements = fm_elements or [
        {"element_id": "fm_event", "status": "supported", "fact_ids": ["F2"]},
        {"element_id": "fm_causation", "status": "supported", "fact_ids": ["F2"]},
    ]
    return {
        "elements": [{"element_id": e.id, "status": "supported", "fact_ids": ["F1"]}
                     for e in SPEC.elements],
        "quantum_constraints": [{"element_id": q.id, "status": "no_facts"}
                                for q in SPEC.quantum_constraints],
        "defenses": [{"defense_id": "force_majeure", "raised": True,
                      "elements": fm_elements,
                      "obligations": [{"element_id": "fm_notice", "status": "no_facts"}],
                      "blocking_rule": {"rule_id": "fm_after_delay", "status": "no_facts"}}],
        "non_defenses": [{"non_defense_id": "third_party_cause", "triggered": triggered,
                          "fact_ids": fact_ids, "rationale": "r"}],
    }


def test_non_defense_guard_downgrades():
    # cannot_support lists only fm_causation: both elements supported by the
    # third-party fact F2 -> only fm_causation downgraded, fm_event untouched.
    mapping = ElementMapping.model_validate(_map_with_nd(True, ["F2"]))
    warnings = []
    _validate_mapping(mapping, SPEC, {"F1", "F2"}, warnings, "contract_damages")
    dj = mapping.defenses[0]
    de = {e.element_id: e for e in dj.elements}
    assert de["fm_causation"].status == "unclear" and de["fm_causation"].fact_ids == ["F2"]
    assert de["fm_event"].status == "supported"
    assert any("non_defense" in w and "downgraded" in w for w in warnings)
    from yaojian.graph.schemas import DefenseResult, ElementResult
    dres = DefenseResult(
        defense_id="force_majeure", label="x", raised=True,
        elements=[ElementResult(element_id=j.element_id, label=j.element_id,
                                status=j.status, fact_ids=j.fact_ids) for j in dj.elements])
    assert pipe._defense_summary(dres) == "待核实"


def test_non_defense_guard_independent_facts_preserved():
    # fm_causation supported by F2 (third-party) + F3 (independent) -> stays
    fm = [
        {"element_id": "fm_event", "status": "supported", "fact_ids": ["F2"]},
        {"element_id": "fm_causation", "status": "supported", "fact_ids": ["F2", "F3"]},
    ]
    mapping = ElementMapping.model_validate(_map_with_nd(True, ["F2"], fm_elements=fm))
    warnings = []
    _validate_mapping(mapping, SPEC, {"F1", "F2", "F3"}, warnings, "contract_damages")
    de = {e.element_id: e for e in mapping.defenses[0].elements}
    assert de["fm_causation"].status == "supported"
    assert not any("downgraded" in w for w in warnings)
    # fm_causation supported by F3 only (independent) -> stays
    fm = [
        {"element_id": "fm_event", "status": "supported", "fact_ids": ["F2"]},
        {"element_id": "fm_causation", "status": "supported", "fact_ids": ["F3"]},
    ]
    mapping = ElementMapping.model_validate(_map_with_nd(True, ["F2"], fm_elements=fm))
    warnings = []
    _validate_mapping(mapping, SPEC, {"F1", "F2", "F3"}, warnings, "contract_damages")
    de = {e.element_id: e for e in mapping.defenses[0].elements}
    assert de["fm_causation"].status == "supported"
    assert not any("downgraded" in w for w in warnings)


def test_non_defense_duplicate_ids_deduped():
    m = _map_with_nd(True, ["F2"])
    m["non_defenses"].append({"non_defense_id": "third_party_cause",
                              "triggered": False, "fact_ids": [], "rationale": "dup"})
    mapping = ElementMapping.model_validate(m)
    warnings = []
    _validate_mapping(mapping, SPEC, {"F1", "F2"}, warnings, "contract_damages")
    assert len(mapping.non_defenses) == 1
    assert mapping.non_defenses[0].triggered is True
    assert any("duplicate non_defense_id" in w for w in warnings)


def test_non_defense_not_triggered_leaves_elements():
    mapping = ElementMapping.model_validate(_map_with_nd(False, []))
    warnings = []
    _validate_mapping(mapping, SPEC, {"F1", "F2"}, warnings, "contract_damages")
    de = {e.element_id: e for e in mapping.defenses[0].elements}
    assert de["fm_causation"].status == "supported"
    assert not any("downgraded" in w for w in warnings)


def test_non_defense_triggered_without_facts_and_missing():
    m1 = ElementMapping.model_validate(_map_with_nd(True, []))
    warnings = []
    _validate_mapping(m1, SPEC, {"F1", "F2"}, warnings, "contract_damages")
    assert m1.non_defenses[0].triggered is False
    assert any("triggered with no fact ids" in w for w in warnings)
    m2 = ElementMapping.model_validate({k: v for k, v in _map_with_nd(False, []).items()
                                        if k != "non_defenses"})
    warnings = []
    _validate_mapping(m2, SPEC, {"F1", "F2"}, warnings, "contract_damages")
    assert m2.non_defenses[0].triggered is False
    assert any("non_defense missing_from_llm" in w for w in warnings)


def test_non_defense_graph_nodes_only_when_triggered(monkeypatch):
    outputs = {"facts": facts_json(), "select": select_json(),
               "map": _map_with_nd(True, ["F2"])}
    a, _ = run_analyze(monkeypatch, outputs)
    assert "ND_contract_damages_third_party_cause" in a.mermaid
    assert "|不免责|" in a.mermaid and "|触发|" in a.mermaid
    assert "non_defense" in a.mermaid
    nd = a.selected_claims[0].non_defenses[0]
    assert nd.triggered and nd.norms  # 593 fetched only when triggered
    assert any("不构成抗辩" in s for s in a.selected_claims[0].potential_issues)
    outputs2 = {"facts": facts_json(), "select": select_json(),
                "map": _map_with_nd(False, [])}
    a2, _ = run_analyze(monkeypatch, outputs2)
    assert "ND_" not in a2.mermaid
    assert a2.selected_claims[0].non_defenses[0].norms == []


def test_llm_retry_once_then_raise():
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={
            "choices": [{"message": {"content": '{"wrong": true}'}}]})

    client = httpx.Client(transport=httpx.MockTransport(handler), base_url="https://x/v1")
    settings = SimpleNamespace(siliconflow_base_url="https://x/v1",
                               siliconflow_api_key="k", llm_model="m",
                               llm_temperature=0.0)
    llm = LLMClient(settings=settings, client=client)
    with pytest.raises(Exception):
        llm.complete_json("prompt", ExtractedFacts, use_cache=False)
    assert len(calls) == 2


def test_llm_cache_hit_avoids_http(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={
            "choices": [{"message": {"content": '{"facts": [], "requests": []}'}}]})

    client = httpx.Client(transport=httpx.MockTransport(handler), base_url="https://x/v1")
    settings = SimpleNamespace(siliconflow_base_url="https://x/v1",
                               siliconflow_api_key="k", llm_model="m",
                               llm_temperature=0.0)
    llm = LLMClient(settings=settings, client=client)
    r1 = llm.complete_json("p", ExtractedFacts)
    r2 = llm.complete_json("p", ExtractedFacts)
    assert r1 == r2 and len(calls) == 1


def test_mermaid_classes_and_escaping(monkeypatch):
    a, _ = run_analyze(monkeypatch)
    mm = a.mermaid
    assert "flowchart TD" in mm
    assert "classDef supported" in mm and "classDef no_facts" in mm
    assert "争点：" in mm and "待证：" in mm
    assert '"[' not in mm
    assert "|抗辩|" in mm and "|阻却|" in mm and "|要件|" in mm
    assert "|赔偿范围限制|" in mm and "|附随义务|" in mm
    assert "Q_contract_damages_foreseeability" in mm
    assert "O_contract_damages_force_majeure_fm_notice" in mm


def test_summary_contradicted_element(monkeypatch):
    outputs = {"facts": facts_json(), "select": select_json(), "map": map_json()}
    outputs["map"]["elements"][1]["status"] = "contradicted"
    a, _ = run_analyze(monkeypatch, outputs)
    assert a.selected_claims[0].summary == "要件不满足"


def test_graph_eval_scoring(tmp_path, monkeypatch):
    gold = {
        "claim_id": "contract_damages",
        "cases": [
            {"id": "c1", "question": "q1", "applies": True,
             "elements": {"contract_valid": ["supported"],
                          "foreseeability": ["unclear"]},
             "non_defenses": {"third_party_cause": [False]},
             "defenses": {"force_majeure": {"raised": [True],
                                           "elements": {"fm_notice": ["supported"]},
                                           "blocking_rule": ["contradicted"]}}},
            {"id": "c2", "question": "q2", "applies": None, "elements": {}, "defenses": {}},
            {"id": "c3", "question": "q3", "applies": False, "elements": {}, "defenses": {}},
        ],
    }
    gpath = tmp_path / "gold.json"
    gpath.write_text(json.dumps(gold, ensure_ascii=False), encoding="utf-8")

    def fake_analyze(question, **kw):
        ca = SimpleNamespace(
            claim_id="contract_damages", selection_reason="r",
            elements=[SimpleNamespace(element_id="contract_valid", status="supported", rationale="ok")],
            # foreseeability predicted under the NEW group
            quantum_constraints=[SimpleNamespace(element_id="foreseeability",
                                                 status="unclear", rationale="?")],
            defenses=[SimpleNamespace(
                defense_id="force_majeure", raised=True,
                elements=[],
                # fm_notice predicted under the NEW group
                obligations=[SimpleNamespace(element_id="fm_notice", status="supported", rationale="r")],
                blocking_rule=SimpleNamespace(status="contradicted", rationale="no")),
                SimpleNamespace(defense_id="mitigation", raised=False, elements=[], obligations=[], blocking_rule=None),
                SimpleNamespace(defense_id="contributory_fault", raised=False, elements=[], obligations=[], blocking_rule=None)],
            non_defenses=[SimpleNamespace(non_defense_id="third_party_cause",
                                          triggered=True, rationale="wrong")],
        )
        return SimpleNamespace(
            selected_claims=[ca], uncovered_requests=[],
            facts=[SimpleNamespace(span_valid=True)] * 2, warnings=["w1"],
        )

    monkeypatch.setattr(ge, "analyze", fake_analyze)
    out = ge.run_graph_eval(gpath, reports_dir=tmp_path / "r",
                            heldout_file=tmp_path / "missing.json")
    rep = json.loads(out.read_text(encoding="utf-8"))
    m = rep["metrics"]
    assert m["claim_selection_accuracy"] == 0.5  # c1✓ c3✗, c2 skipped
    assert m["claim_selection_confusion"] == {"tp": 1, "fp": 1, "fn": 0, "tn": 0}
    # gold third_party_cause [False], pred triggered -> 0/1, recorded as mismatch
    assert m["non_defense_accuracy"] == 0.0 and m["counts"]["non_defense"] == "0/1"
    assert any(x["kind"] == "non_defense" for x in rep["cases"][0]["mismatches"])
    # contract_valid✓ + foreseeability found in quantum group and matches -> 2/2
    assert m["element_accuracy"] == 1.0
    assert m["defense_raised_accuracy"] == 1.0
    # fm_notice found in obligations group and matches + blocking✓ -> 2/2
    assert m["defense_element_accuracy"] == 1.0
    assert m["fact_span_valid_rate"] == 1.0
    assert m["warnings"] == 3
    assert m["element_accuracy_fixed"] == 1.0 and m["counts"]["element_fixed"] == "2/2"
    assert m["errors"] == 0


def test_graph_eval_fixed_cohort_and_errors(tmp_path, monkeypatch):
    pos = {"applies": True, "elements": {"breach": ["supported"], "loss": ["supported"]},
           "non_defenses": {"third_party_cause": [False]},
           "defenses": {"mitigation": {"raised": [True],
                                       "elements": {"mit_failure": ["supported"]}}}}
    gold = {"claim_id": "contract_damages", "cases": [
        {"id": "p1", "question": "selected", **pos},
        {"id": "p2", "question": "not_selected", **pos},
        {"id": "p3", "question": "boom", **pos},
    ]}
    gpath = tmp_path / "gold.json"
    gpath.write_text(json.dumps(gold, ensure_ascii=False), encoding="utf-8")

    def fake_analyze(question, **kw):
        if question == "boom":
            raise ValueError("bad json")
        claims = []
        if question == "selected":
            claims = [SimpleNamespace(
                claim_id="contract_damages", selection_reason="r",
                elements=[SimpleNamespace(element_id="breach", status="supported", rationale=""),
                          SimpleNamespace(element_id="loss", status="supported", rationale="")],
                quantum_constraints=[],
                defenses=[SimpleNamespace(
                    defense_id="mitigation", raised=True, obligations=[], blocking_rule=None,
                    elements=[SimpleNamespace(element_id="mit_failure", status="supported",
                                              rationale="")])],
                non_defenses=[SimpleNamespace(non_defense_id="third_party_cause",
                                              triggered=False, rationale="")])]
        return SimpleNamespace(selected_claims=claims, facts=[], warnings=[])

    monkeypatch.setattr(ge, "analyze", fake_analyze)
    out = ge.run_graph_eval(gpath, reports_dir=tmp_path / "r",
                            heldout_file=tmp_path / "missing.json")
    rep = json.loads(out.read_text(encoding="utf-8"))
    m = rep["metrics"]
    # p3 errored: no confusion credit; conservative accuracy counts it wrong
    assert m["claim_selection_confusion"] == {"tp": 1, "fp": 0, "fn": 1, "tn": 0}
    assert m["counts"]["claim_selection_conservative"] == "1/3"
    assert m["counts"]["element"] == "2/2"           # conditional: only p1
    assert m["counts"]["element_fixed"] == "2/6"     # all three positives
    assert m["counts"]["defense_element_fixed"] == "1/3"
    assert m["counts"]["non_defense_fixed"] == "1/3"
    assert m["errors"] == 1
    assert rep["cases"][2]["error"].startswith("ValueError")
    # p3 (errored) gold raised=false for force_majeure etc. -> counted, not credited
    # p1: 3/3 ; p2 (not selected): fm/cf false ✓, mitigation gold true ✗ ; p3: 0/3
    assert m["counts"]["defense_raised"] == "5/9"
    assert m["defense_raised_confusion"]["mitigation"] == {"tp": 1, "fp": 0, "fn": 2, "tn": 0}
    assert m["counts"]["defense_raised_positive"] == "1/3"


def test_graph_eval_error_on_negative_missing_and_unscored(tmp_path, monkeypatch):
    gold = {"claim_id": "contract_damages", "cases": [
        {"id": "n1", "question": "boom", "applies": False, "elements": {}, "defenses": {}},
        {"id": "p1", "question": "ok", "applies": True,
         "elements": {"loss": ["no_facts", "unclear"]},
         "non_defenses": {"third_party_cause": [False]},
         "unscored_defenses": ["mitigation"],
         "defenses": {"force_majeure": {"raised": [False],
                                        "elements": {"fm_event": ["no_facts"]}},
                      "mitigation": {"raised": [True, False]}}},
    ]}
    gpath = tmp_path / "gold.json"
    gpath.write_text(json.dumps(gold, ensure_ascii=False), encoding="utf-8")

    def fake_analyze(question, **kw):
        if question == "boom":
            raise RuntimeError("api down")
        ca = SimpleNamespace(
            claim_id="contract_damages", selection_reason="r",
            # LLM omitted loss: filled no_facts but flagged -> must NOT score
            elements=[SimpleNamespace(element_id="loss", status="no_facts", rationale="",
                                      missing_from_llm=True)],
            quantum_constraints=[],
            defenses=[
                # explicit raised=false: derived no_facts scores normally
                SimpleNamespace(defense_id="force_majeure", raised=False, missing_from_llm=False,
                                obligations=[], blocking_rule=None,
                                elements=[SimpleNamespace(element_id="fm_event", status="no_facts",
                                                          rationale="", missing_from_llm=False)]),
                SimpleNamespace(defense_id="mitigation", raised=True, elements=[],
                                obligations=[], blocking_rule=None),
                # whole defense absent from LLM output -> raised "missing"
                SimpleNamespace(defense_id="contributory_fault", raised=False,
                                missing_from_llm=True, elements=[], obligations=[],
                                blocking_rule=None)],
            non_defenses=[SimpleNamespace(non_defense_id="third_party_cause", triggered=False,
                                          rationale="", missing_from_llm=True)])
        return SimpleNamespace(selected_claims=[ca], facts=[], warnings=[])

    monkeypatch.setattr(ge, "analyze", fake_analyze)
    out = ge.run_graph_eval(gpath, reports_dir=tmp_path / "r",
                            heldout_file=tmp_path / "missing.json")
    m = json.loads(out.read_text(encoding="utf-8"))["metrics"]
    # errored negative earns no tn
    assert m["claim_selection_confusion"] == {"tp": 1, "fp": 0, "fn": 0, "tn": 0}
    assert m["counts"]["claim_selection_conservative"] == "1/2"
    assert m["counts"]["element"] == "0/1"            # missing != no_facts
    assert m["counts"]["non_defense"] == "0/1"
    # mitigation unscored; fm ✓ (explicit false); cf missing ✗
    assert m["counts"]["defense_raised"] == "1/2"
    assert m["counts"]["defense_element"] == "1/1"    # derived no_facts counts
