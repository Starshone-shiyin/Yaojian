import json
from types import SimpleNamespace

import httpx
import pytest

import yaojian.eval.graph_eval as ge
import yaojian.graph.pipeline as pipe
from yaojian.graph.llm import LLMClient
from yaojian.graph.pipeline import _validate_mapping, analyze
from yaojian.graph.schemas import (
    ElementMapping,
    ExtractedFacts,
)
from yaojian.graph.specs import load_claim_specs

QUESTION = "我们签了合同，对方没交货，我们损失了五万元。能要求赔偿吗？"

SPECS = load_claim_specs()
SPEC = SPECS["contract_damages"]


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
        "defenses": [
            {"defense_id": "force_majeure", "raised": True,
             "elements": [
                 {"element_id": "fm_event", "status": "supported", "fact_ids": ["F2"], "rationale": "r"},
                 {"element_id": "fm_causation", "status": "supported", "fact_ids": [], "rationale": "r"},
             ],
             "blocking_rule": {"rule_id": "fm_after_delay", "status": "contradicted",
                               "fact_ids": ["F1"], "rationale": "r"}},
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
                payload={"article_label": "第X条", "text": "条文内容", "law_name": "法"},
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
    # whitespace-insensitive match: "对方 没交货" vs "对方没交货" -> valid
    f2 = [f for f in a.facts if f.id == "F2"][0]
    assert f2.span_valid is True
    assert any("F3" in w for w in a.warnings)
    # F3 excluded downstream: no element may reference it
    for ca in a.selected_claims:
        for e in ca.elements:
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
    # supported with empty fact ids after filtering? fm_causation has [] -> no_facts
    assert el["loss"].status == "no_facts"
    # missing element foreseeability added as no_facts + flagged
    assert el["foreseeability"].status == "no_facts"
    assert el["foreseeability"].missing_from_llm is True
    assert any("foreseeability" in w and "missing_from_llm" in w for w in a.warnings)
    # defenses: only force_majeure present; other two -> raised=false
    defs = {d.defense_id: d for d in ca.defenses}
    assert defs["force_majeure"].raised is True
    assert defs["mitigation"].raised is False
    assert defs["contributory_fault"].raised is False
    assert any("missing from LLM" in w for w in a.warnings)
    # fm_causation: supported with zero fact ids -> no_facts
    de = {e.element_id: e for e in defs["force_majeure"].elements}
    assert de["fm_causation"].status == "no_facts"
    assert de["fm_event"].status == "supported"
    # missing fm_notice added
    assert de["fm_notice"].status == "no_facts"
    # blocking_rule contradicted kept
    assert defs["force_majeure"].blocking_rule.status == "contradicted"
    # summary
    assert ca.summary == "待补充事实"  # loss no_facts
    assert defs["force_majeure"].summary == "待核实"
    assert el["causation"].status == "unclear"
    assert "因果关系" in " ".join(ca.potential_issues) or el["causation"].label in " ".join(ca.potential_issues)


def test_validate_mapping_forces_no_facts_when_not_raised():
    mapping = ElementMapping.model_validate({
        "elements": [{"element_id": e.id, "status": "no_facts", "fact_ids": []} for e in SPEC.elements],
        "defenses": [{"defense_id": "force_majeure", "raised": False,
                      "elements": [{"element_id": "fm_event", "status": "supported", "fact_ids": ["F1"]}],
                      "blocking_rule": {"rule_id": "fm_after_delay", "status": "supported", "fact_ids": ["F1"]}}],
    })
    warnings = []
    _validate_mapping(mapping, SPEC, {"F1"}, warnings, "contract_damages")
    dj = mapping.defenses[0]
    assert all(e.status == "no_facts" and e.fact_ids == [] for e in dj.elements)
    assert dj.blocking_rule.status == "no_facts"
    assert any("raised=false" in w for w in warnings)


def test_llm_retry_once_then_raise():
    calls = []

    def handler(request):
        calls.append(request)
        # always invalid JSON for schema
        return httpx.Response(200, json={
            "choices": [{"message": {"content": '{"wrong": true}'}}]})

    transport = httpx.MockTransport(handler)
    client = httpx.Client(transport=transport, base_url="https://x/v1")
    settings = SimpleNamespace(siliconflow_base_url="https://x/v1",
                               siliconflow_api_key="k", llm_model="m",
                               llm_temperature=0.0)
    llm = LLMClient(settings=settings, client=client)
    with pytest.raises(Exception):
        llm.complete_json("prompt", ExtractedFacts, use_cache=False)
    assert len(calls) == 2  # original + one repair retry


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
    assert '"[' not in mm  # brackets escaped inside labels
    assert "|抗辩|" in mm and "|阻却|" in mm and "|要件|" in mm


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
             "elements": {"contract_valid": ["supported"], "breach": ["supported"]},
             "defenses": {"force_majeure": {"raised": [True],
                                           "elements": {"fm_event": ["supported"]},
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
            elements=[SimpleNamespace(element_id="contract_valid", status="supported", rationale="ok"),
                      SimpleNamespace(element_id="breach", status="no_facts", rationale="no")],
            defenses=[SimpleNamespace(
                defense_id="force_majeure", raised=True,
                elements=[SimpleNamespace(element_id="fm_event", status="unclear", rationale="?")],
                blocking_rule=SimpleNamespace(status="contradicted", rationale="no")),
                SimpleNamespace(defense_id="mitigation", raised=False, elements=[], blocking_rule=None),
                SimpleNamespace(defense_id="contributory_fault", raised=False, elements=[], blocking_rule=None)],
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
    # selection: c1 true(selected✓), c3 false(selected✗), c2 null skipped -> 1/2
    assert m["claim_selection_accuracy"] == 0.5
    # elements: contract_valid✓ breach✗ -> 1/2
    assert m["element_accuracy"] == 0.5
    # defense raised: fm True✓ mitigation False✓ cf False✓ -> 3/3 (c1 only)
    assert m["defense_raised_accuracy"] == 1.0
    # defense elements: fm_event unclear vs [supported] ✗ -> 0/1; blocking contradicted✓ -> 1/2
    assert m["defense_element_accuracy"] == 0.5
    assert m["fact_span_valid_rate"] == 1.0
    assert m["warnings"] == 3
    kinds = [mm["kind"] for mm in rep["cases"][0]["mismatches"]]
    assert "element" in kinds and "defense_element" in kinds
