"""Subsumption layer, integrated conclusion, graph/report diagnostics; offline."""

import builtins
import json
from pathlib import Path
from types import SimpleNamespace

import yaojian.eval.graph_eval as ge
import yaojian.graph.pipeline as pipe
from yaojian.graph.pipeline import _claim_conclusion, _norm_id, _validate_mapping
from yaojian.graph.schemas import ClaimAnalysis, DefenseResult, ElementMapping, ElementResult, NonDefenseResult
from test_graph import SPECS, facts_json, map_json, run_analyze, select_json
from test_perspective import run_case, scenario

SPEC = SPECS["contract_damages"]
BREACH_NORM = _norm_id(next(e for e in SPEC.elements if e.id == "breach").basis[0])


def sub(fid, effect="supports", norm=BREACH_NORM, aspect="未按约定履行"):
    return {"fact_id": fid, "norm_id": norm, "aspect": aspect, "effect": effect, "reasoning": "r"}


def validate(elements, defenses=None, valid=("F1", "F2")):
    m = ElementMapping.model_validate({"elements": elements, "defenses": defenses or []})
    w = []
    _validate_mapping(m, SPEC, set(valid), w, "contract_damages")
    return {e.element_id: e for e in m.elements}, m, w


def test_subsumption_round_trip_through_analyze(monkeypatch):
    mapping = map_json()
    mapping["elements"][1]["subsumption"] = [sub("F2")]
    a, llm = run_analyze(monkeypatch, {"facts": facts_json(), "select": select_json(), "map": mapping})
    breach = next(e for e in a.selected_claims[0].elements if e.element_id == "breach")
    assert [s.fact_id for s in breach.subsumption] == ["F2"]
    assert breach.subsumption[0].norm_id == BREACH_NORM
    prompt = next(c for c in llm.calls if "请求权配置" in c)
    assert "## 事实涵摄" in prompt and BREACH_NORM in prompt  # norm ids offered to the mapper


def test_unknown_fact_entry_dropped_and_bad_norm_nulled():
    el, _, w = validate([{"element_id": "breach", "status": "supported", "fact_ids": ["F2"],
                          "subsumption": [sub("F2", norm="nope:all"), sub("F9")]}])
    b = el["breach"]
    assert [s.fact_id for s in b.subsumption] == ["F2"] and b.subsumption[0].norm_id is None
    assert any("removed subsumption for unknown fact ids ['F9']" in x for x in w)
    assert any("'nope:all' not linked" in x for x in w)


def test_norm_of_another_element_is_not_accepted():
    loss_norm = _norm_id(next(e for e in SPEC.elements if e.id == "loss").basis[0])
    assert loss_norm != BREACH_NORM
    el, _, w = validate([{"element_id": "breach", "status": "supported",
                          "subsumption": [sub("F2", norm=loss_norm)]}])
    assert el["breach"].subsumption[0].norm_id is None


def test_fact_ids_derived_from_subsumption_keep_status():
    el, _, w = validate([{"element_id": "breach", "status": "supported", "subsumption": [sub("F2")]}])
    assert el["breach"].status == "supported" and el["breach"].fact_ids == ["F2"]
    assert not any("no fact ids" in x for x in w)


def test_mismatch_is_advisory_only():
    el, _, w = validate([
        {"element_id": "breach", "status": "supported", "subsumption": [sub("F2", "contradicts")]},
        {"element_id": "loss", "status": "contradicted", "subsumption": [sub("F1")]},
        {"element_id": "causation", "status": "supported", "fact_ids": ["F1"]},  # no entries: no warning
    ])
    assert el["breach"].status == "supported" and el["loss"].status == "contradicted"
    flagged = [x for x in w if "subsumption does not support status" in x]
    assert len(flagged) == 2 and not any("/causation:" in x for x in flagged)


def test_no_facts_and_unraised_defense_clear_subsumption():
    el, m, _ = validate(
        [{"element_id": "loss", "status": "no_facts", "subsumption": [sub("F1")]}],
        [{"defense_id": "mitigation", "raised": False, "elements": [
            {"element_id": "mit_failure", "status": "supported", "subsumption": [sub("F1", norm=None)]}]}])
    assert el["loss"].subsumption == [] and el["loss"].fact_ids == []
    mit = next(d for d in m.defenses if d.defense_id == "mitigation")
    assert all(e.subsumption == [] for e in mit.elements)


def test_trigger_rule_clears_subsumption():
    _, m, w = validate([], [{"defense_id": "force_majeure", "raised": True, "elements": [
        {"element_id": "fm_event", "status": "no_facts"},
        {"element_id": "fm_causation", "status": "unclear", "subsumption": [sub("F1", norm=None)]}]}])
    fm = next(d for d in m.defenses if d.defense_id == "force_majeure")
    assert fm.raised is False and all(e.subsumption == [] for e in fm.elements)


def _er(eid, status, label=None):
    return ElementResult(element_id=eid, label=label or eid, status=status)


def _claim(statuses, defenses=(), quantum=(), nds=(), review=False, summary=None):
    ca = ClaimAnalysis(claim_id="contract_damages", label="违约损害赔偿",
                       elements=[_er(k, v) for k, v in statuses.items()],
                       defenses=list(defenses), quantum_constraints=list(quantum),
                       non_defenses=list(nds),
                       perspective_status="needs_review" if review else "consistent")
    ca.summary = summary or pipe._claim_summary(ca.elements)
    return ca


ALL_OK = {"contract_valid": "supported", "breach": "supported", "loss": "supported", "causation": "supported"}


def test_conclusion_branches():
    assert _claim_conclusion(_claim(ALL_OK, review=True)) == "待核查主体视角，暂不形成结论"
    c = _claim({**ALL_OK, "breach": "contradicted"})
    assert _claim_conclusion(c) == "请求权不成立：breach不满足（待复核）"
    c = _claim({**ALL_OK, "loss": "unclear", "causation": "no_facts"})
    assert _claim_conclusion(c) == "尚不能得出结论：loss、causation待补充或存在争点"
    fm = DefenseResult(defense_id="force_majeure", label="不可抗力", raised=True,
                       elements=[_er("fm_event", "supported")], effect="部分或者全部免除责任")
    fm.summary = pipe._defense_summary(fm)
    mit = DefenseResult(defense_id="mitigation", label="减损规则", raised=True,
                        elements=[_er("mit_failure", "unclear")])
    mit.summary = pipe._defense_summary(mit)
    off = DefenseResult(defense_id="contributory_fault", label="与有过失", raised=False)
    nd = NonDefenseResult(non_defense_id="third_party_cause", label="第三人原因", triggered=True)
    c = _claim(ALL_OK, [fm, mit, off], [_er("foreseeability", "unclear", "可预见性")], [nd])
    assert _claim_conclusion(c) == ("请求权初步成立；不可抗力可能成立：部分或者全部免除责任；减损规则待核实；"
                                    "赔偿范围受「可预见性」限制待定；第三人原因不能免责")


def test_graph_uses_subsumption_edges_and_conclusion_node(monkeypatch):
    mapping = map_json()
    mapping["elements"][1]["subsumption"] = [sub("F2", aspect="约定期限内未交付全部货物与配件")]
    a, _ = run_analyze(monkeypatch, {"facts": facts_json(), "select": select_json(), "map": mapping})
    ca = a.selected_claims[0]
    assert ca.conclusion.startswith("尚不能得出结论")
    assert "F2 -->|支持：约定期限内未交付全部货…| E_contract_damages_breach" in a.mermaid
    assert 'R_contract_damages["初步结论：' in a.mermaid and "C_contract_damages -->|结论| R_contract_damages" in a.mermaid
    assert "F1 -->|支持| E_contract_damages_contract_valid" in a.mermaid  # fallback without subsumption
    edges = {(e["source"], e["target"]): e["label"] for e in a.graph["edges"]}
    assert edges[("F2", "E_contract_damages_breach")] == "支持：约定期限内未交付全部货…"
    assert any(n["type"] == "conclusion" for n in a.graph["nodes"])


def test_third_party_performer_is_not_a_perspective_conflict(monkeypatch):
    data = scenario("甲", third_party=True)
    persp = data[2]["selected"][0]["perspectives"][0]
    persp.update(fact_ids=["F1", "F2", "F3", "F5"], conduct_fact_ids=["F5"], alleged_breacher_id="P3")
    used = data[3][0]["perspective_used"]
    used.update(fact_ids=["F1", "F2", "F3", "F5"], conduct_fact_ids=["F5"], alleged_breacher_id="P2")
    result, _ = run_case(monkeypatch, data)
    assert result.selected_claims[0].perspective_status == "consistent"


def test_conduct_actor_outside_debtor_and_third_parties_is_warned(monkeypatch):
    data = scenario("甲")
    for p in (data[2]["selected"][0]["perspectives"][0], data[3][0]["perspective_used"]):
        p.update(conduct_fact_ids=["F3"])  # F3's actor is the claimant P1
    result, calls = run_case(monkeypatch, data)
    claim = result.selected_claims[0]
    assert claim.perspective_status == "consistent"  # advisory, does not gate
    assert len([w for w in result.warnings if "行为事实 F3" in w]) == 1  # not duplicated by the mapping recheck
    assert "行为事实 F3" not in calls[2]  # advisory issues are not shown to the mapper


def test_reported_allegation_as_conduct_fact_is_not_actor_matched(monkeypatch):
    # dev w10: "客户说我们铺歪了" -> actor_ids = speaker (claimant); allegation, not performer
    data = scenario("甲")
    for p in (data[2]["selected"][0]["perspectives"][0], data[3][0]["perspective_used"]):
        p.update(fact_ids=["F1", "F2", "F3", "F4"], conduct_fact_ids=["F4"])  # F4: uncertain, actor P1
    result, _ = run_case(monkeypatch, data)
    assert not any("行为事实" in i for i in result.selected_claims[0].perspective_issues)


def test_unrelated_invalid_participant_warns_without_gating(monkeypatch):
    data = scenario("甲")
    data[1]["participants"].append({"id": "P9", "label": "丁", "source_span": "不在原文", "certainty": "stated"})
    result, _ = run_case(monkeypatch, data)
    assert any("P9" in w for w in result.warnings)
    assert result.selected_claims[0].perspective_status == "consistent"


def test_graph_eval_diagnostics_and_no_default_heldout_read(tmp_path, monkeypatch):
    gold = {"claim_id": "contract_damages", "cases": [{"id": "c1", "question": "q", "applies": True,
                                                       "elements": {}, "defenses": {}}]}
    gpath = tmp_path / "gold.json"
    gpath.write_text(json.dumps(gold), encoding="utf-8")
    mapping = map_json()
    mapping["elements"][1]["subsumption"] = [sub("F2")]
    a, _ = run_analyze(monkeypatch, {"facts": facts_json(), "select": select_json(), "map": mapping})
    monkeypatch.setattr(ge, "analyze", lambda q, **kw: a)
    real_open = builtins.open

    def guarded(file, *args, **kwargs):
        assert "heldout" not in str(file)
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", guarded)
    monkeypatch.setattr(Path, "read_text", lambda self, *x, **k: (
        (_ for _ in ()).throw(AssertionError(self)) if "heldout" in str(self) else real_open(self, encoding="utf-8").read()))
    out = ge.run_graph_eval(gpath, reports_dir=tmp_path / "r")
    m = json.loads(real_open(out, encoding="utf-8").read())["metrics"]
    judged = [j for j in a.selected_claims[0].elements + a.selected_claims[0].quantum_constraints
              if j.status != "no_facts"]
    judged += [j for d in a.selected_claims[0].defenses
               for j in d.elements + d.obligations + ([d.blocking_rule] if d.blocking_rule else [])
               if j.status != "no_facts"]
    assert m["counts"]["subsumption_coverage"] == f"1/{len(judged)}"
    assert m["counts"]["perspective_review"] == f"{int(a.selected_claims[0].perspective_status == 'needs_review')}/1"


def test_graph_eval_perspective_review_confusion(tmp_path, monkeypatch):
    cases = [{"id": f"c{i}", "question": "q", "applies": True, "elements": {}, "defenses": {},
              "expect_perspective_review": want} for i, want in enumerate([False, True, False])]
    cases.append({"id": "c3", "question": "q", "applies": True, "elements": {}, "defenses": {}})  # not listed
    gpath = tmp_path / "gold.json"
    gpath.write_text(json.dumps({"claim_id": "contract_damages", "cases": cases}), encoding="utf-8")
    statuses = iter(["consistent", "consistent", "needs_review", "needs_review"])

    def fake(q, **kw):
        ca = SimpleNamespace(claim_id="contract_damages", selection_reason="", elements=[],
                             quantum_constraints=[], defenses=[], non_defenses=[],
                             perspective_status=next(statuses), perspective_issues=["x"])
        return SimpleNamespace(selected_claims=[ca], facts=[], warnings=[])

    monkeypatch.setattr(ge, "analyze", fake)
    out = ge.run_graph_eval(gpath, reports_dir=tmp_path / "r")
    m = json.loads(out.read_text(encoding="utf-8"))["metrics"]
    # c0 want F got F -> tn; c1 want T got F -> fn; c2 want F got T -> fp; c3 unscored
    assert m["perspective_review_confusion"] == {"tp": 0, "fp": 1, "fn": 1, "tn": 1}


def test_invalid_effect_entry_dropped_with_warning():
    m = ElementMapping.model_validate({'elements': [
        {'element_id': 'breach', 'status': 'supported',
         'subsumption': [sub('F2'), {'fact_id': 'F1', 'effect': 'unclear', 'reasoning': 'r'}]}]})
    assert [s.fact_id for s in m.elements[0].subsumption] == ['F2']
    assert m.format_notes == ['丢弃无效涵摄条目：element breach fact F1 effect=unclear']


def test_invalid_effect_drop_surfaces_as_pipeline_warning(monkeypatch):
    mapping = map_json()
    mapping['elements'][1]['subsumption'] = [
        sub('F2'), {'fact_id': 'F1', 'effect': 'maybe', 'reasoning': 'r'}]
    a, _ = run_analyze(monkeypatch, {'facts': facts_json(), 'select': select_json(), 'map': mapping})
    assert any('丢弃无效涵摄条目：element breach fact F1 effect=maybe' in x for x in a.warnings)
    breach = next(e for e in a.selected_claims[0].elements if e.element_id == 'breach')
    assert [s.fact_id for s in breach.subsumption] == ['F2']


import pytest


@pytest.mark.parametrize('bad', [['oops'], [{'effect': 'supports', 'reasoning': 'r'}]])
def test_bad_subsumption_items_still_raise(bad):
    with pytest.raises(Exception):
        ElementMapping.model_validate({'elements': [
            {'element_id': 'breach', 'status': 'supported', 'subsumption': bad}]})
