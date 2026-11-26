import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

import yaojian.eval.graph_eval as ge
import yaojian.graph.pipeline as pipe
from yaojian.graph.llm import LLMClient
from yaojian.graph.pipeline import _fetch_norm, _missing_items, _validate_mapping, analyze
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


def test_new_claim_packages_load():
    """The four contract-law packages added for the contest load with expected ids."""
    em = SPECS["earnest_money"]
    assert [e.id for e in em.elements] == [
        "contract_valid", "deposit_paid", "breach_frustrating"]
    assert [q.id for q in em.quantum_constraints] == ["deposit_cap"]
    assert [d.id for d in em.defenses] == ["force_majeure"]
    assert [n.id for n in em.non_defenses] == ["third_party_cause"]

    sp = SPECS["specific_performance"]
    assert [e.id for e in sp.elements] == [
        "contract_valid", "obligation_due_unperformed"]
    assert [d.id for d in sp.defenses] == ["force_majeure", "performance_excluded"]
    pe = next(d for d in sp.defenses if d.id == "performance_excluded")
    assert [e.id for e in pe.elements] == [
        "pe_impossible", "pe_unsuitable_or_costly", "pe_not_requested_timely"]
    assert [n.id for n in sp.non_defenses] == ["third_party_cause"]

    rr = SPECS["rescission_restitution"]
    assert [e.id for e in rr.elements] == [
        "contract_valid", "rescission_ground", "rescission_exercised",
        "performance_rendered"]
    assert [d.id for d in rr.defenses] == ["force_majeure", "rescission_lapsed"]
    rl = next(d for d in rr.defenses if d.id == "rescission_lapsed")
    assert [e.id for e in rl.elements] == ["rl_period_expired"]

    sd = SPECS["sale_defect"]
    assert [e.id for e in sd.elements] == [
        "contract_valid", "quality_nonconforming", "timely_notice", "remedy_fit"]
    assert [d.id for d in sd.defenses] == ["force_majeure"]
    assert [n.id for n in sd.non_defenses] == ["third_party_cause"]


@pytest.mark.parametrize("gold_file", [
    "dev_earnest_money_v1_cases.json",
    "dev_specific_performance_v1_cases.json",
    "dev_rescission_restitution_v1_cases.json",
    "dev_sale_defect_v1_cases.json",
])
def test_new_dev_gold_ids_exist_in_spec(gold_file):
    """Every gold element/defense/non_defense id resolves in its claim spec."""
    data = json.loads(
        (Path("eval/graph") / gold_file).read_text(encoding="utf-8"))
    spec = SPECS[data["claim_id"]]
    element_ids = {e.id for e in spec.elements} | {
        q.id for q in spec.quantum_constraints}
    defense_ids = {d.id for d in spec.defenses}
    defense_element_ids = {
        d.id: {e.id for e in d.elements} | {o.id for o in d.obligations}
        for d in spec.defenses}
    non_defense_ids = {n.id for n in spec.non_defenses}
    for case in data["cases"]:
        for eid in (case.get("elements") or {}):
            assert eid in element_ids, f"{case['id']}: unknown element {eid}"
        for did, dg in (case.get("defenses") or {}).items():
            assert did in defense_ids, f"{case['id']}: unknown defense {did}"
            for eid in (dg.get("elements") or {}):
                assert eid in defense_element_ids[did], (
                    f"{case['id']}: unknown defense element {did}/{eid}")
        for nid in (case.get("non_defenses") or {}):
            assert nid in non_defense_ids, f"{case['id']}: unknown non_defense {nid}"


def _claim_pkg(tmp_path, claim, comps=None):
    """Write a claim package + optional components under tmp_path."""
    cdir = tmp_path / "claims" / claim["id"]
    cdir.mkdir(parents=True, exist_ok=True)
    (cdir / "claim.json").write_text(json.dumps(claim, ensure_ascii=False),
                                    encoding="utf-8")
    if claim.get("guidance"):
        (cdir / "guidance.md").write_text(claim["guidance"], encoding="utf-8")
    compdir = tmp_path / "components"
    for c in (comps or []):
        d = compdir / c["id"]
        d.mkdir(parents=True)
        (d / "component.json").write_text(
            json.dumps({k: v for k, v in c.items() if k != "guidance"},
                       ensure_ascii=False), encoding="utf-8")
        if c.get("guidance"):
            (d / "guidance.md").write_text(c["guidance"], encoding="utf-8")
    return tmp_path / "claims", compdir


_MIN_CLAIM = {"id": "x", "label": "x", "applies_when": "x",
              "elements": [{"id": "e1", "label": "l", "burden": "claimant"}]}


def test_loader_rejects_missing_burden(tmp_path):
    cdir, compdir = _claim_pkg(tmp_path, {
        "id": "x", "label": "x", "applies_when": "x",
        "elements": [{"id": "e1", "label": "l"}]})
    with pytest.raises(Exception):
        load_claim_specs(cdir, components_dir=compdir)


def test_loader_rejects_flat_json(tmp_path):
    (tmp_path / "claims").mkdir()
    (tmp_path / "claims" / "x.json").write_text(
        json.dumps(_MIN_CLAIM, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError, match="flat"):
        load_claim_specs(tmp_path / "claims")


def test_loader_ref_errors(tmp_path):
    comp = {"id": "c1", "kind": "element",
            "spec": {"id": "c1", "label": "l", "burden": "claimant"}}
    # component spec id must equal component id
    cdir, compdir = _claim_pkg(tmp_path / "mismatch", {**_MIN_CLAIM, "elements": [{"ref": "c1"}]},
                               [{**comp, "spec": {**comp["spec"], "id": "other"}}])
    with pytest.raises(ValueError, match="must equal the component id"):
        load_claim_specs(cdir, components_dir=compdir)
    # unknown ref
    cdir, compdir = _claim_pkg(tmp_path, {**_MIN_CLAIM,
                                          "elements": [{"ref": "nope"}]})
    with pytest.raises(ValueError, match="unknown component ref"):
        load_claim_specs(cdir, components_dir=compdir)
    # ref with extra key
    cdir, compdir = _claim_pkg(tmp_path, {
        **_MIN_CLAIM, "elements": [{"ref": "c1", "label": "x"}]}, [comp])
    with pytest.raises(ValueError, match="extra keys"):
        load_claim_specs(cdir, components_dir=compdir)
    # wrong kind: defense component ref'd inside elements
    bad_comp = {"id": "d1", "kind": "defense",
                "spec": {"id": "d1", "label": "l"}}
    cdir, compdir = _claim_pkg(tmp_path, {
        **_MIN_CLAIM, "elements": [{"ref": "d1"}]}, [bad_comp])
    with pytest.raises(ValueError, match="kind"):
        load_claim_specs(cdir, components_dir=compdir)


def test_loader_duplicate_ids_and_cannot_support(tmp_path):
    cdir, compdir = _claim_pkg(tmp_path, {
        **_MIN_CLAIM,
        "elements": [{"id": "e1", "label": "l", "burden": "c"},
                     {"id": "e1", "label": "l2", "burden": "c"}]})
    with pytest.raises(ValueError, match="duplicate ids"):
        load_claim_specs(cdir, components_dir=compdir)
    cdir, compdir = _claim_pkg(tmp_path, {
        **_MIN_CLAIM,
        "non_defenses": [{"id": "nd", "label": "l",
                          "basis": {"law_name": "L", "article_no": 1},
                          "cannot_support": [{"defense_id": "nope",
                                              "element_ids": ["x"]}]}]})
    with pytest.raises(ValueError, match="cannot_support"):
        load_claim_specs(cdir, components_dir=compdir)


def test_loader_guidance_foreign_id_rejected(tmp_path):
    cdir, compdir = _claim_pkg(tmp_path, {
        **_MIN_CLAIM, "guidance": "判 `mit_failure` 为 `supported`"})
    with pytest.raises(ValueError, match="unknown ids"):
        load_claim_specs(cdir, components_dir=compdir)


def test_loader_enabled_filter(tmp_path):
    cdir, compdir = _claim_pkg(tmp_path, _MIN_CLAIM)
    assert set(load_claim_specs(cdir, components_dir=compdir,
                                enabled=["x"])) == {"x"}
    with pytest.raises(ValueError, match="unknown enabled"):
        load_claim_specs(cdir, components_dir=compdir, enabled=["nope"])


def test_package_resolves_to_flat_fixture():
    from pathlib import Path
    spec = SPECS["contract_damages"]
    flat = json.loads(
        Path("tests/fixtures/contract_damages_v2_flat.json").read_text(encoding="utf-8"))
    strip = {"guidance", "components", "package_dir"}
    assert spec.model_dump(exclude=strip) == \
        ClaimSpec.model_validate(flat).model_dump(exclude=strip)
    assert spec.components == ["contract_valid", "force_majeure", "third_party_cause"]
    assert spec.guidance


def test_old_mapping_rules_survive_in_rendered_prompt():
    import re
    from pathlib import Path
    old = Path("tests/fixtures/map_elements_pre_split.md").read_text(encoding="utf-8")
    sentences = []
    for line in old.splitlines()[35:50]:  # old rules 3-9 (1-based lines 36-50)
        line = re.sub(r"^\s*(\d+\.|[-*])\s*", "", line)
        sentences += [s for s in line.split("。") if s.strip()]
    template = (pipe._PROMPTS / "map_elements.md").read_text(encoding="utf-8")
    claim_json = pipe._spec_for_llm(
        SPEC, lambda ref: _fetch_norm(FakeQdrant(), "c", ref))
    rendered = template + claim_json
    missing = [s for s in sentences if s not in rendered]
    assert not missing, missing
    # guidance is injected as claim_json field ("" for a spec without guidance)
    assert json.loads(claim_json)["guidance"] == SPEC.guidance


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
        "participants": [
            {"id": "P1", "label": "我们", "source_span": "我们", "certainty": "stated"},
            {"id": "P2", "label": "对方", "source_span": "对方", "certainty": "stated"},
        ],
        "narrator_ids": ["P1"],
        "facts": [
            {"id": "F1", "statement": "双方签了合同", "actor": "我们", "actor_ids": ["P1"],
             "source_span": "签了合同", "certainty": "stated"},
            {"id": "F2", "statement": "对方没交货", "actor": "对方", "actor_ids": ["P2"],
             "source_span": "对方 没交货", "certainty": "stated"},
            {"id": "F3", "statement": "损失五万元", "actor": "我们",
             "source_span": "不存在的片段", "certainty": "stated"},
        ],
        "requests": ["能要求赔偿吗？"],
    }


def perspective_json():
    return {"claimant_id": "P1", "respondent_id": "P2", "obligation": "交货",
            "creditor_id": "P1", "debtor_id": "P2", "alleged_breacher_id": "P2",
            "third_party_ids": [], "fact_ids": ["F1", "F2"], "conduct_fact_ids": ["F2"],
            "certainty": "stated"}


def select_json():
    return {"selected": [{"claim_id": "contract_damages", "reason": "违约赔偿",
                          "fact_ids": ["F1", "F99"], "perspectives": [perspective_json()]}],
            "uncovered_requests": []}


def map_json():
    return {
        "perspective_used": perspective_json(),
        "perspective_conflicts": [],
        "narrator_ids_used": ["P1"],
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
            {"defense_id": "mitigation", "raised": False,
             "elements": [], "obligations": [], "blocking_rule": None},
            {"defense_id": "contributory_fault", "raised": False,
             "elements": [], "obligations": [], "blocking_rule": None},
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

    def complete_json(self, prompt, model_cls, use_cache=True, check=None):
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


def test_grounded_mapping_http_input_order_reuse_and_cache(tmp_path, monkeypatch):
    """Inspect the actual chat payload, not a report or a constructed helper value."""
    monkeypatch.chdir(tmp_path)
    events, prompts = [], []

    class Corpus(FakeQdrant):
        revision = "A"

        def retrieve(self, **kwargs):
            events.append(("norm", kwargs["ids"][0]))
            records = super().retrieve(**kwargs)
            for r in records:
                r.payload["text"] = f"verified-{self.revision}-{r.id}"
                r.payload["paragraphs"] = [f"paragraph-{self.revision}-{r.id}-{i}" for i in (1, 2)]
            return records

    corpus = Corpus()

    def handler(request):
        prompt = json.loads(request.content)["messages"][0]["content"]
        if "请求权清单" in prompt:
            events.append(("selection", None))
            output = select_json()
        elif "请求权配置" in prompt:
            events.append(("mapping", None))
            prompts.append(prompt)
            config_text, facts_text = prompt.split("## 请求权配置\n", 1)[1].split("\n\n## 事实\n", 1)
            config = json.loads(config_text)
            norms = {n["norm_id"]: n for n in config["verified_norms"]}
            assert len(norms) == len(config["verified_norms"])
            assert json.loads(facts_text)["facts"][0]["id"] == "F1"
            assert config["elements"][0]["meaning"] == SPEC.elements[0].meaning

            def check(item, refs):
                expected = [f"{pipe._norm_point_id(r.law_name, r.article_no)}:"
                            f"{r.paragraph if r.paragraph is not None else 'all'}" for r in refs]
                assert item["norm_ids"] == list(dict.fromkeys(expected))
                for ref, nid in zip(refs, expected):
                    n = norms[nid]
                    assert n["paragraph"] == ref.paragraph
                    assert n["text"] == (
                        f"verified-{corpus.revision}-{n['point_id']}" if ref.paragraph is None
                        else f"paragraph-{corpus.revision}-{n['point_id']}-{ref.paragraph}")

            check(config, SPEC.basis)
            for group in ("elements", "quantum_constraints"):
                for item, spec_item in zip(config[group], getattr(SPEC, group)):
                    check(item, spec_item.basis)
            for item, defense in zip(config["defenses"], SPEC.defenses):
                check(item, defense.basis)
                for group in ("elements", "obligations"):
                    for sub, spec_sub in zip(item[group], getattr(defense, group)):
                        check(sub, spec_sub.basis)
                if defense.blocking_rule:
                    check(item["blocking_rule"], [defense.blocking_rule.basis])
            for item, nd in zip(config["non_defenses"], SPEC.non_defenses):
                check(item, [nd.basis])
            output = map_json()
        else:
            events.append(("facts", None))
            output = facts_json()
        return httpx.Response(200, json={"choices": [{"message": {
            "content": json.dumps(output, ensure_ascii=False)}}]})

    settings = SimpleNamespace(llm_model="mock", llm_temperature=0.0, collection="test")
    with httpx.Client(transport=httpx.MockTransport(handler), base_url="https://mock/v1") as http:
        llm = LLMClient(settings=settings, client=http)
        monkeypatch.setattr(pipe, "search", lambda *a, **kw: events.append(("search", None)) or [])
        result = analyze(QUESTION, settings=settings, specs=SPECS, client=corpus, llm=llm)
        names = [e[0] for e in events]
        assert names[:2] == ["facts", "selection"]
        assert set(names[2:-2]) == {"norm"}
        assert names[-2:] == ["mapping", "search"]
        fetched = [pid for kind, pid in events if kind == "norm"]
        assert len(fetched) == len(set(fetched))  # whole/paragraph/report references share reads
        assert result.selected_claims[0].basis_norms[0].role == SPEC.basis[0].role
        assert result.selected_claims[0].basis_norms[0].text.startswith("verified-A-")

        events.clear()
        analyze(QUESTION, settings=settings, specs=SPECS, client=corpus, llm=llm)
        assert len(prompts) == 1  # identical grounded input hits the LLM cache
        assert len([e for e in events if e[0] == "norm"]) == len(fetched)  # reverify per request
        corpus.revision = "B"
        analyze(QUESTION, settings=settings, specs=SPECS, client=corpus, llm=llm)
        assert len(prompts) == 2 and prompts[0] != prompts[1]  # changed text invalidates cache


@pytest.mark.parametrize("location", [
    "claim", "element", "quantum", "defense", "defense_element",
    "obligation", "blocking", "non_defense",
])
def test_missing_required_norm_fails_before_mapping(monkeypatch, location):
    spec = SPEC.model_copy(deep=True)
    missing = BasisRef(law_name="测试规范", article_no=99999)
    targets = {
        "claim": spec, "element": spec.elements[0],
        "quantum": spec.quantum_constraints[0], "defense": spec.defenses[0],
        "defense_element": spec.defenses[0].elements[0],
        "obligation": spec.defenses[0].obligations[0],
        "blocking": spec.defenses[0].blocking_rule, "non_defense": spec.non_defenses[0],
    }
    targets[location].basis = missing if location in ("blocking", "non_defense") else [missing]

    class Corpus(FakeQdrant):
        def retrieve(self, **kwargs):
            if kwargs["ids"] == [pipe._norm_point_id(missing.law_name, missing.article_no)]:
                return []
            return super().retrieve(**kwargs)

    llm = FakeLLM({"facts": facts_json(), "select": select_json()})
    monkeypatch.setattr(pipe, "search", lambda *a, **kw: pytest.fail("retrieval after missing norm"))
    with pytest.raises(RuntimeError, match="article missing from index"):
        analyze(QUESTION, llm=llm, client=Corpus(), specs={spec.id: spec})
    assert len(llm.calls) == 2  # extraction + selection only, including unraised defense bases


@pytest.mark.parametrize("payload,paragraph,error", [
    ({"text": " "}, None, "text missing or empty"),
    ({"text": None}, None, "text missing or empty"),
    ({"text": "whole", "paragraphs": [" "]}, 1, "text missing or empty"),
    ({"text": "whole", "paragraphs": ["one"]}, 2, "paragraph out of range"),
    ({"text": "whole", "paragraphs": "malformed"}, 1, "paragraph out of range"),
])
def test_unusable_norm_text_fails_before_mapping(monkeypatch, payload, paragraph, error):
    spec = SPEC.model_copy(deep=True)
    spec.basis[0].paragraph = paragraph
    class Corpus:
        def retrieve(self, **kwargs):
            return [SimpleNamespace(id=kwargs["ids"][0], payload=payload)]

    llm = FakeLLM({"facts": facts_json(), "select": select_json()})
    monkeypatch.setattr(pipe, "search", lambda *a, **kw: pytest.fail("unexpected retrieval"))
    with pytest.raises(RuntimeError, match=error):
        analyze(QUESTION, llm=llm, client=Corpus(), specs={spec.id: spec})
    assert len(llm.calls) == 2


def test_no_selected_claim_does_not_fetch_configured_norms(monkeypatch):
    class Corpus:
        def retrieve(self, **kwargs):
            pytest.fail("no selected claim needs a configured norm")

    llm = FakeLLM({"facts": facts_json(), "select": {"selected": []}})
    monkeypatch.setattr(pipe, "search", lambda *a, **kw: [])
    result = analyze(QUESTION, llm=llm, client=Corpus(), specs=SPECS)
    assert result.selected_claims == [] and len(llm.calls) == 2


def test_grounded_analysis_mcp_contract_additive(monkeypatch):
    from yaojian.graph.schemas import Analysis
    from yaojian.mcp_server import analyze_claim

    result, _ = run_analyze(monkeypatch)
    def wrapped(narrative, use_cache=True):
        assert narrative == QUESTION and use_cache is False
        return result
    monkeypatch.setattr(pipe, "analyze", wrapped)
    out = analyze_claim(QUESTION, use_cache=False)
    assert set(out) == {"question", "facts", "requests", "selected_claims",
                        "uncovered_requests", "related_norms", "warnings", "graph",
                        "mermaid", "disclaimer", "participants", "narrator_ids",
                        "schema_version"}
    assert out["schema_version"] == "2"
    out.pop("disclaimer")
    assert Analysis.model_validate(out).model_dump() == result.model_dump()
    assert set(out["selected_claims"][0]["elements"][0]) == {
        "element_id", "label", "status", "fact_ids", "rationale", "norms",
        "burden", "effect_if_unmet", "missing_from_llm", "subsumption"}


@pytest.mark.parametrize("narrator,reason", [
    ("甲", "甲向乙请求赔偿；叙述者是甲，甲为请求人、乙为相对人。"),
    ("乙", "甲向乙请求赔偿；叙述者是乙，甲为请求人、乙为相对人。"),
    (None, None),  # legacy selection without a reason: do not invent a direction
])
def test_mapping_receives_selected_claim_direction(monkeypatch, narrator, reason):
    question = (f"我是{narrator}。" if narrator else "") + "甲向乙请求赔偿。损失尚待核实。"
    extracted = {
        "facts": [
            {"id": "F1", "statement": "甲向乙请求赔偿。", "source_span": "甲向乙请求赔偿。"},
            {"id": "F2", "statement": "损失尚待核实。", "source_span": "损失尚待核实。",
             "certainty": "uncertain"},
        ],
        "requests": ["甲向乙请求赔偿"],
    }
    selected = {"claim_id": SPEC.id, "fact_ids": ["F1", "F99"]}
    if reason is not None:
        selected["reason"] = reason
    mapping = map_json()
    mapping["elements"][2].update(status="unclear", fact_ids=["F2"], rationale="损失待核实")
    seen = []

    def handler(request):
        prompt = json.loads(request.content)["messages"][0]["content"]
        seen.append(prompt)
        if len(seen) == 1:
            output = extracted
        elif len(seen) == 2:
            output = {"selected": [selected, {"claim_id": "unknown_claim", "reason": "UNRELATED_DIRECTION"}]}
        else:
            assert len(seen) == 3  # no additional role-resolution model call
            context = json.loads(prompt.split(
                "## 已选择的请求权（方向提示，不是事实证据）\n", 1)[1].split("\n\n## 程序发现", 1)[0])
            assert context == {"claim_id": SPEC.id, "reason": reason or "", "fact_ids": ["F1"],
                               "perspectives": [], "instance_id": SPEC.id}
            assert "UNRELATED_DIRECTION" not in prompt
            assert "{selection_json}" not in prompt
            facts = json.loads(prompt.split("\n\n## 事实\n", 1)[1])
            assert facts["facts"][1]["certainty"] == "uncertain"
            assert facts["facts"][1]["statement"] == "损失尚待核实。"
            config = json.loads(prompt.split("## 请求权配置\n", 1)[1].split("\n\n## 事实\n", 1)[0])
            assert config["verified_norms"]  # retain norm-grounded context
            output = mapping
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(output)}}]})

    monkeypatch.setattr(pipe, "search", lambda *a, **kw: [])
    settings = SimpleNamespace(llm_model="mock", llm_temperature=0, collection="test")
    with httpx.Client(transport=httpx.MockTransport(handler), base_url="https://mock/v1") as http:
        result = analyze(question, use_cache=False, settings=settings,
                         llm=LLMClient(settings=settings, client=http), client=FakeQdrant(), specs=SPECS)
    assert len(seen) == 3
    claim = result.selected_claims[0]
    assert claim.selection_reason == (reason or "")
    assert claim.selection_fact_ids == ["F1"]
    assert next(e for e in claim.elements if e.element_id == "loss").status == "unclear"


def test_role_context_does_not_override_mapper_judgments(monkeypatch):
    """Offline boundary test, not proof of the real model's role reasoning."""
    outputs = {"facts": facts_json(), "select": select_json(), "map": map_json()}
    outputs["select"]["selected"][0]["reason"] = "对方向叙述者请求赔偿，叙述者是被请求方。"
    breach = next(e for e in outputs["map"]["elements"] if e["element_id"] == "breach")
    breach.update(status="contradicted", fact_ids=["F2"], rationale="模拟模型否定判断")
    result, _ = run_analyze(monkeypatch, outputs)
    assert next(e for e in result.selected_claims[0].elements if e.element_id == "breach").status == "contradicted"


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
    outputs = {"facts": facts_json(), "select": select_json(), "map": map_json()}
    # dropped defense still fills with a warning (downstream fill is unchanged)
    outputs["map"]["defenses"] = [d for d in outputs["map"]["defenses"]
                                  if d["defense_id"] != "contributory_fault"]
    a, _ = run_analyze(monkeypatch, outputs)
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
        w = []
        _validate_mapping(m, SPEC, {"F1"}, w, "contract_damages")
        return next(d for d in m.defenses if d.defense_id == "force_majeure"), w

    # fm_event contradicted: the party invoked an event the evidence refutes ->
    # force_majeure resets only on no_facts, so raised stays true and
    # sub-judgments are untouched (no reset warning)
    d, w = run("contradicted", ["F1"])
    assert d.raised is True
    assert d.elements[0].status == "contradicted" and d.elements[0].fact_ids == ["F1"]
    assert d.elements[1].status == "unclear"
    assert not any("trigger element" in x for x in w)
    # fm_event no_facts: no event at all -> reset, all sub-judgments no_facts
    d, w = run("no_facts", [])
    assert d.raised is False
    assert all(e.status == "no_facts" and e.fact_ids == [] for e in d.elements)
    assert any("trigger element fm_event no_facts" in x for x in w)
    for s in ("supported", "unclear"):
        d, _ = run(s, ["F1"])
        assert d.raised is True              # vague or present event: keep


def test_trigger_reset_statuses_validation():
    import yaojian.graph.specs as sp
    base = {"id": "d", "label": "x", "trigger_element": "e",
            "elements": [{"id": "e", "label": "l", "burden": "r"}]}
    with pytest.raises(Exception):  # empty reset list
        sp.DefenseSpec.model_validate({**base, "trigger_reset_statuses": []})
    with pytest.raises(Exception):  # duplicates
        sp.DefenseSpec.model_validate(
            {**base, "trigger_reset_statuses": ["no_facts", "no_facts"]})
    with pytest.raises(Exception):  # non-default without trigger_element
        sp.DefenseSpec.model_validate(
            {"id": "d", "label": "x", "trigger_reset_statuses": ["no_facts"]})
    with pytest.raises(Exception):  # unsupported status literal
        sp.DefenseSpec.model_validate({**base, "trigger_reset_statuses": ["unclear"]})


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


def test_llm_endpoint_override_and_fallback():
    base = dict(siliconflow_base_url="https://sf/v1/", siliconflow_api_key="sf",
                llm_model="m", llm_temperature=0.0)
    over = LLMClient(settings=SimpleNamespace(**base, llm_base_url="https://api.deepseek.com/",
                                              llm_api_key="ds"))
    assert str(over._client.base_url) == "https://api.deepseek.com"
    assert over._client.headers["Authorization"] == "Bearer ds"
    fall = LLMClient(settings=SimpleNamespace(**base, llm_base_url="", llm_api_key=""))
    assert str(fall._client.base_url) == "https://sf/v1/"
    assert fall._client.headers["Authorization"] == "Bearer sf"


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


def test_finish_reason_length_warns_on_stderr(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)

    def handler(request):
        return httpx.Response(200, json={
            "choices": [{"message": {"content": '{"facts": [], "requests": []}'},
                         "finish_reason": "length"}]})

    client = httpx.Client(transport=httpx.MockTransport(handler), base_url="https://x/v1")
    settings = SimpleNamespace(siliconflow_base_url="https://x/v1",
                               siliconflow_api_key="k", llm_model="m",
                               llm_temperature=0.0)
    llm = LLMClient(settings=settings, client=client)
    llm.complete_json("p", ExtractedFacts)
    assert "模型输出因长度上限被截断" in capsys.readouterr().err
    capsys.readouterr()
    llm.complete_json("p", ExtractedFacts)  # cached entry still warns
    assert "模型输出因长度上限被截断" in capsys.readouterr().err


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


def test_graph_eval_stratified_metrics(tmp_path, monkeypatch):
    gold = {"claim_id": "contract_damages", "cases": [
        {"id": "p1", "question": "q1", "applies": True,
         "elements": {"e_sup": ["supported"], "e_con": ["contradicted"],
                      "e_multi": ["supported", "unclear"]},
         "non_defenses": {"third_party_cause": [False]},
         "defenses": {"force_majeure": {"raised": [True],
                                        "elements": {"de_multi": ["supported", "unclear"]}}}},
        {"id": "n1", "question": "q2", "applies": False, "elements": {}, "defenses": {}},
    ]}
    gpath = tmp_path / "gold.json"
    gpath.write_text(json.dumps(gold, ensure_ascii=False), encoding="utf-8")

    def fake_analyze(question, **kw):
        if question == "q2":
            return SimpleNamespace(selected_claims=[], facts=[], warnings=[])
        ca = SimpleNamespace(
            claim_id="contract_damages", selection_reason="r",
            elements=[SimpleNamespace(element_id="e_sup", status="supported", rationale=""),
                      SimpleNamespace(element_id="e_con", status="supported", rationale=""),
                      SimpleNamespace(element_id="e_multi", status="unclear", rationale="")],
            quantum_constraints=[],
            defenses=[
                SimpleNamespace(defense_id="force_majeure", raised=True, obligations=[],
                                blocking_rule=None,
                                elements=[SimpleNamespace(element_id="de_multi",
                                                          status="supported", rationale="")]),
                SimpleNamespace(defense_id="mitigation", raised=False, elements=[],
                                obligations=[], blocking_rule=None),
                SimpleNamespace(defense_id="contributory_fault", raised=False, elements=[],
                                obligations=[], blocking_rule=None)],
            non_defenses=[SimpleNamespace(non_defense_id="third_party_cause",
                                          triggered=False, rationale="")])
        return SimpleNamespace(selected_claims=[ca], facts=[], warnings=[])

    monkeypatch.setattr(ge, "analyze", fake_analyze)
    out = ge.run_graph_eval(gpath, reports_dir=tmp_path / "r")
    m = json.loads(out.read_text(encoding="utf-8"))["metrics"]
    # unchanged aggregate semantics
    assert m["counts"]["element"] == "2/3" and m["counts"]["defense_element"] == "1/1"
    # single/multi splits
    assert m["counts"]["element_single"] == "1/2" and m["element_accuracy_single"] == 0.5
    assert m["counts"]["element_multi"] == "1/1" and m["element_accuracy_multi"] == 1.0
    assert m["defense_element_accuracy_single"] is None  # no single-valued gold
    assert m["counts"]["defense_element_multi"] == "1/1"
    # per-gold-status (single-valued only)
    assert m["element_accuracy_by_gold_status"] == {
        "contradicted": {"hit": 0, "n": 1, "rate": 0.0},
        "supported": {"hit": 1, "n": 1, "rate": 1.0}}
    assert m["element_accuracy_fixed_by_id"] == {
        "e_sup": {"hit": 1, "n": 1, "rate": 1.0},
        "e_con": {"hit": 0, "n": 1, "rate": 0.0},
        "e_multi": {"hit": 1, "n": 1, "rate": 1.0}}
    # trivial baselines from gold only (fixed cohort)
    tb = m["trivial_baselines"]
    assert tb["all_supported_element"] == {"hit": 2, "n": 3, "rate": round(2 / 3, 4)}
    assert tb["all_supported_defense_element"] == {"hit": 1, "n": 1, "rate": 1.0}
    # fm gold [True]; mitigation + contributory_fault unlisted -> [False]
    assert tb["all_false_raised"] == {"hit": 2, "n": 3, "rate": round(2 / 3, 4)}
    assert tb["all_false_non_defense"] == {"hit": 1, "n": 1, "rate": 1.0}

    # baselines are gold-only: identical when every case errors
    def boom(question, **kw):
        raise RuntimeError("down")
    monkeypatch.setattr(ge, "analyze", boom)
    out2 = ge.run_graph_eval(gpath, reports_dir=tmp_path / "r2")
    m2 = json.loads(out2.read_text(encoding="utf-8"))["metrics"]
    assert m2["errors"] == 2
    assert m2["trivial_baselines"] == tb


def test_graph_eval_fixed_strata_and_acceptance(tmp_path, monkeypatch):
    elements = {"a": ["supported"], "b": ["contradicted"], "c": ["supported", "unclear"]}
    gold = {"claim_id": "contract_damages",
            "acceptance": {"element_single_fixed_hit": ">=1",
                           "element_single_nonsupported_fixed_hit": "<=0",
                           "errors": "<=0"},
            "acceptance_denominators": {"element_single_fixed": 4,
                                        "element_single_nonsupported_fixed": 2,
                                        "claim_selection_conservative": 2},
            "cases": [
                {"id": "p1", "question": "sel", "applies": True,
                 "elements": dict(elements), "defenses": {}},
                {"id": "p2", "question": "unsel", "applies": True,
                 "elements": dict(elements), "defenses": {}},
            ]}
    gpath = tmp_path / "gold.json"
    gpath.write_text(json.dumps(gold, ensure_ascii=False), encoding="utf-8")

    def fake_analyze(question, **kw):
        if question == "unsel":
            return SimpleNamespace(selected_claims=[], facts=[], warnings=[])
        ca = SimpleNamespace(
            claim_id="contract_damages", selection_reason="r",
            elements=[SimpleNamespace(element_id="a", status="supported", rationale=""),
                      SimpleNamespace(element_id="b", status="supported", rationale=""),
                      SimpleNamespace(element_id="c", status="unclear", rationale="")],
            quantum_constraints=[],
            defenses=[SimpleNamespace(defense_id=d, raised=False, elements=[],
                                      obligations=[], blocking_rule=None)
                      for d in ("force_majeure", "mitigation", "contributory_fault")],
            non_defenses=[])
        return SimpleNamespace(selected_claims=[ca], facts=[], warnings=[])

    monkeypatch.setattr(ge, "analyze", fake_analyze)
    out = ge.run_graph_eval(gpath, reports_dir=tmp_path / "r")
    m = json.loads(out.read_text(encoding="utf-8"))["metrics"]
    # fixed denominators count both positives; unselected p2 scores 0
    assert m["counts"]["element_single_fixed"] == "1/4"
    assert m["element_accuracy_single_fixed"] == 0.25
    assert m["counts"]["element_single_nonsupported_fixed"] == "0/2"
    assert m["element_accuracy_single_nonsupported_fixed"] == 0.0
    # acceptance: all three rules pass
    acc = m["acceptance"]
    assert acc["accepted"] is True
    assert acc["criteria"]["element_single_fixed_hit"] == {"value": 1, "rule": ">=1", "pass": True}
    assert acc["criteria"]["errors"] == {"value": 0, "rule": "<=0", "pass": True}
    md = out.with_suffix(".md").read_text(encoding="utf-8")
    assert "## Acceptance" in md and "ACCEPTED" in md

    # failing rule -> NOT ACCEPTED
    gold2 = dict(gold, acceptance={"element_single_fixed_hit": ">=5"})
    gold2.pop("acceptance_denominators")
    g2 = tmp_path / "gold2.json"
    g2.write_text(json.dumps(gold2, ensure_ascii=False), encoding="utf-8")
    m2 = json.loads(ge.run_graph_eval(g2, reports_dir=tmp_path / "r2")
                    .read_text(encoding="utf-8"))["metrics"]
    assert m2["acceptance"]["accepted"] is False
    assert m2["acceptance"]["criteria"]["element_single_fixed_hit"]["pass"] is False

    # unknown acceptance key -> ValueError
    g3 = tmp_path / "gold3.json"
    g3.write_text(json.dumps(dict(gold, acceptance={"bogus_key": ">=1"}),
                             ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError, match="unknown acceptance"):
        ge.run_graph_eval(g3, reports_dir=tmp_path / "r3")

    # denominator mismatch -> ValueError before analyze is called
    calls = []
    monkeypatch.setattr(ge, "analyze",
                        lambda q, **kw: calls.append(q) or fake_analyze(q, **kw))
    g4 = tmp_path / "gold4.json"
    g4.write_text(json.dumps(dict(gold, acceptance_denominators={
        "element_single_fixed": 99}), ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError, match="element_single_fixed"):
        ge.run_graph_eval(g4, reports_dir=tmp_path / "r4")
    assert calls == []


def _pos_case(cid, question):
    return {"id": cid, "question": question, "applies": True,
            "elements": {"a": ["supported"]},
            "non_defenses": {"third_party_cause": [False]},
            "defenses": {"force_majeure": {"raised": [True],
                                           "elements": {"fm_event": ["supported"]},
                                           "blocking_rule": ["no_facts"]}}}


def _fake_analysis_selected():
    return SimpleNamespace(
        claim_id="contract_damages", selection_reason="r",
        elements=[SimpleNamespace(element_id="a", status="supported", rationale="")],
        quantum_constraints=[],
        defenses=[
            SimpleNamespace(defense_id="force_majeure", raised=True, obligations=[],
                            elements=[SimpleNamespace(element_id="fm_event",
                                                      status="supported", rationale="")],
                            blocking_rule=SimpleNamespace(status="no_facts", rationale="")),
            SimpleNamespace(defense_id="mitigation", raised=False, elements=[],
                            obligations=[], blocking_rule=None),
            SimpleNamespace(defense_id="contributory_fault", raised=False, elements=[],
                            obligations=[], blocking_rule=None)],
        non_defenses=[SimpleNamespace(non_defense_id="third_party_cause",
                                      triggered=False, rationale="")])


def test_graph_eval_acceptance_groups(tmp_path, monkeypatch):
    groups = [
        {"name": "g_sel", "max_wrong": 0, "labels": [
            {"case": "p1", "kind": "element", "id": "a"},
            {"case": "p1", "kind": "defense_raised", "defense": "force_majeure"},
            {"case": "p1", "kind": "defense_element", "defense": "force_majeure", "id": "fm_event"},
            {"case": "p1", "kind": "blocking_rule", "defense": "force_majeure"},
            {"case": "p1", "kind": "non_defense", "id": "third_party_cause"}]},
        {"name": "g_unsel", "max_wrong": 1, "labels": [
            # unselected: raised=false matches unlisted gold [false] -> correct
            {"case": "p2", "kind": "defense_raised", "defense": "mitigation"},
            # unselected: element never scored -> wrong
            {"case": "p2", "kind": "element", "id": "a"}]},
        {"name": "g_err", "max_wrong": 0, "labels": [
            {"case": "p3", "kind": "element", "id": "a"}]},
    ]
    gold = {"claim_id": "contract_damages",
            "acceptance": {"errors": "<=1"},
            "acceptance_groups": groups,
            "cases": [_pos_case("p1", "sel"), _pos_case("p2", "unsel"),
                      _pos_case("p3", "boom")]}
    gpath = tmp_path / "gold.json"
    gpath.write_text(json.dumps(gold, ensure_ascii=False), encoding="utf-8")

    def fake_analyze(question, **kw):
        if question == "boom":
            raise RuntimeError("down")
        if question == "unsel":
            return SimpleNamespace(selected_claims=[], facts=[], warnings=[])
        return SimpleNamespace(selected_claims=[_fake_analysis_selected()],
                               facts=[], warnings=[])

    monkeypatch.setattr(ge, "analyze", fake_analyze)
    out = ge.run_graph_eval(gpath, reports_dir=tmp_path / "r")
    rep = json.loads(out.read_text(encoding="utf-8"))
    acc = rep["metrics"]["acceptance"]
    assert acc["criteria"]["errors"] == {"value": 1, "rule": "<=1", "pass": True}
    gr = {g["name"]: g for g in acc["groups"]}
    assert gr["g_sel"]["wrong"] == 0 and gr["g_sel"]["pass"] is True
    # p2 unselected: mitigation raised=false correct, element a wrong -> 1 wrong <= 1
    assert gr["g_unsel"]["wrong"] == 1 and gr["g_unsel"]["pass"] is True
    assert gr["g_unsel"]["wrong_labels"] == [
        {"case": "p2", "kind": "element", "id": "a"}]
    # p3 errored -> element wrong -> group fails -> accepted false despite criteria
    assert gr["g_err"]["wrong"] == 1 and gr["g_err"]["pass"] is False
    assert acc["accepted"] is False


def test_graph_eval_acceptance_group_validation(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(
        ge, "analyze",
        lambda q, **kw: calls.append(q)
        or SimpleNamespace(selected_claims=[], facts=[], warnings=[]))

    def run(groups):
        gold = {"claim_id": "contract_damages", "acceptance_groups": groups,
                "cases": [_pos_case("p1", "q"),
                          {"id": "n1", "question": "q2", "applies": False,
                           "elements": {"a": ["supported"]}, "defenses": {}}]}
        gp = tmp_path / f"g{len(calls)}{len(groups)}.json"
        gp.write_text(json.dumps(gold, ensure_ascii=False), encoding="utf-8")
        ge.run_graph_eval(gp, reports_dir=tmp_path / "r")

    base = [{"name": "g", "max_wrong": 0,
             "labels": [{"case": "p1", "kind": "element", "id": "a"}]}]
    for bad in (
        [{"name": "g", "max_wrong": 0, "labels": [{"case": "nope", "kind": "element", "id": "a"}]}],
        [{"name": "g", "max_wrong": 0, "labels": [{"case": "n1", "kind": "element", "id": "a"}]}],
        [{"name": "g", "max_wrong": 0, "labels": [{"case": "p1", "kind": "element", "id": "zzz"}]}],
        [{"name": "g", "max_wrong": 0, "labels": [{"case": "p1", "kind": "bogus", "id": "a"}]}],
        [{"name": "g", "max_wrong": -1, "labels": [{"case": "p1", "kind": "element", "id": "a"}]}],
        [{"name": "g", "max_wrong": 0, "labels": []}],
        [{"name": "g", "max_wrong": 0, "labels": [{"case": "p1", "kind": "defense_raised",
                                                 "defense": "no_such_defense"}]}],
        [{"name": "g", "max_wrong": 0, "labels": [{"case": "p1", "kind": "defense_element",
                                                 "defense": "force_majeure", "id": "zzz"}]}],
        [{"name": "g", "max_wrong": 0, "labels": [{"case": "p1", "kind": "blocking_rule",
                                                 "defense": "mitigation"}]}],
    ):
        with pytest.raises(ValueError):
            run(bad)
    assert calls == []  # all failures raised before any analyze call
    run(base)  # sanity: a valid group does not raise


def _full_map_json():
    """map_json() already judges every spec item (all defenses included)."""
    return map_json()


def _analyze_over_http(monkeypatch, map_contents):
    """analyze() over a real LLMClient+MockTransport; map_contents[k] is the
    raw assistant content for the k-th map-elements HTTP call."""
    calls = []

    def handler(request):
        messages = json.loads(request.content)["messages"]
        calls.append(messages)
        prompt = messages[0]["content"]
        if "请求权清单" in prompt:
            content = json.dumps(select_json(), ensure_ascii=False)
        elif "请求权配置" in prompt:
            k = sum(1 for c in calls if "请求权配置" in c[0]["content"]) - 1
            content = map_contents[min(k, len(map_contents) - 1)]
        else:
            content = json.dumps(facts_json(), ensure_ascii=False)
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    settings = SimpleNamespace(llm_model="mock", llm_temperature=0.0, collection="test")
    with httpx.Client(transport=httpx.MockTransport(handler), base_url="https://mock/v1") as http:
        llm = LLMClient(settings=settings, client=http)
        monkeypatch.setattr(pipe, "search", lambda *a, **kw: [])
        result = analyze(QUESTION, use_cache=False, settings=settings, specs=SPECS,
                         client=FakeQdrant(), llm=llm)
    return result, calls


def test_mapping_complete_output_single_http_call(monkeypatch):
    result, calls = _analyze_over_http(
        monkeypatch, [json.dumps(_full_map_json(), ensure_ascii=False)])
    assert len(calls) == 3  # facts + select + map, no repair
    ca = result.selected_claims[0]
    assert not next(d for d in ca.defenses
                    if d.defense_id == "mitigation").missing_from_llm


def test_mapping_omitted_defenses_trigger_repair(monkeypatch):
    incomplete = {**map_json(), "defenses": []}
    result, calls = _analyze_over_http(
        monkeypatch, [json.dumps(incomplete, ensure_ascii=False),
                      json.dumps(_full_map_json(), ensure_ascii=False)])
    assert len(calls) == 4  # facts + select + map + repair
    repair_call = calls[-1]
    assert repair_call[-2]["role"] == "assistant"
    assert repair_call[-1]["role"] == "user"
    assert "缺少以下项目" in repair_call[-1]["content"]
    assert "mitigation" in repair_call[-1]["content"]
    assert "contributory_fault" in repair_call[-1]["content"]
    ca = result.selected_claims[0]
    assert not next(d for d in ca.defenses
                    if d.defense_id == "mitigation").missing_from_llm


def test_mapping_repair_still_incomplete_used(monkeypatch):
    incomplete = json.dumps({**map_json(), "defenses": []}, ensure_ascii=False)
    result, calls = _analyze_over_http(monkeypatch, [incomplete, incomplete])
    assert len(calls) == 4
    ca = result.selected_claims[0]
    assert next(d for d in ca.defenses
                if d.defense_id == "mitigation").missing_from_llm


def test_mapping_repair_invalid_json_falls_back(monkeypatch):
    incomplete = json.dumps({**map_json(), "defenses": []}, ensure_ascii=False)
    result, calls = _analyze_over_http(monkeypatch, [incomplete, "not json at all"])
    assert len(calls) == 4
    ca = result.selected_claims[0]
    assert next(d for d in ca.defenses
                if d.defense_id == "mitigation").missing_from_llm


def test_complete_json_no_problems_no_repair(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={"choices": [{"message": {
            "content": json.dumps(_full_map_json(), ensure_ascii=False)}}]})

    http = httpx.Client(transport=httpx.MockTransport(handler), base_url="https://x/v1")
    settings = SimpleNamespace(llm_model="m", llm_temperature=0.0)
    llm = LLMClient(settings=settings, client=http)
    result = llm.complete_json("p", ElementMapping, use_cache=False,
                               check=lambda m: _missing_items(m, SPEC))
    assert isinstance(result, ElementMapping) and len(calls) == 1


def test_missing_items_reports_and_misplaced_ids():
    complete = ElementMapping.model_validate(_full_map_json())
    assert _missing_items(complete, SPEC) == []

    omitted = ElementMapping.model_validate({**map_json(), "defenses": []})
    assert _missing_items(omitted, SPEC) == [
        "defenses: force_majeure, mitigation, contributory_fault"]

    # a top-level id placed in the wrong group counts as present
    m = _full_map_json()
    m["elements"].append(m["quantum_constraints"].pop(0))
    problems = _missing_items(ElementMapping.model_validate(m), SPEC)
    assert not any(p.startswith("quantum_constraints") for p in problems)

    # a defense sub-element placed in obligations counts as present
    m = _full_map_json()
    m["defenses"][0]["obligations"].append(m["defenses"][0]["elements"].pop(0))
    problems = _missing_items(ElementMapping.model_validate(m), SPEC)
    assert not any(p.startswith("force_majeure.elements") for p in problems)

    # raised=false defenses need no sub-items
    m = _full_map_json()
    for d in m["defenses"]:
        d.update(raised=False, elements=[], obligations=[], blocking_rule=None)
    problems = _missing_items(ElementMapping.model_validate(m), SPEC)
    assert not any("." in p.split(":", 1)[0] for p in problems)

    # raised=true defense missing its configured blocking_rule
    m = _full_map_json()
    m["defenses"][0]["blocking_rule"] = None
    problems = _missing_items(ElementMapping.model_validate(m), SPEC)
    assert "force_majeure.blocking_rule" in problems

def _split_ca(status):
    return SimpleNamespace(
        claim_id="contract_damages", selection_reason="r",
        elements=[SimpleNamespace(element_id="loss", status=status, rationale="")],
        quantum_constraints=[], defenses=[], non_defenses=[])


def test_graph_eval_instance_split_diagnostic(tmp_path, monkeypatch):
    gold = {"claim_id": "contract_damages", "cases": [
        {"id": "i2", "question": "q2i", "applies": True, "expect_min_instances": 2,
         "elements": {"loss": ["supported"]}, "defenses": {}},
        {"id": "i1", "question": "q1i", "applies": True, "expect_min_instances": 2,
         "elements": {}, "defenses": {}},
        {"id": "nf", "question": "q0", "applies": True,  # no expect_min_instances
         "elements": {}, "defenses": {}},
    ]}
    gpath = tmp_path / "gold.json"
    gpath.write_text(json.dumps(gold, ensure_ascii=False), encoding="utf-8")

    def fake_analyze(question, **kw):
        if question == "q2i":  # two instances; FIRST carries a wrong status
            return SimpleNamespace(
                selected_claims=[_split_ca("contradicted"), _split_ca("supported")],
                facts=[], warnings=[])
        return SimpleNamespace(selected_claims=[_split_ca("supported")],
                               facts=[], warnings=[])

    monkeypatch.setattr(ge, "analyze", fake_analyze)
    out = ge.run_graph_eval(gpath, reports_dir=tmp_path / "r")
    report = json.loads(out.read_text(encoding="utf-8"))
    m = report["metrics"]
    # scoring uses the FIRST instance of the claim (contradicted != supported)
    assert m["counts"]["element"] == "0/1"
    assert m["instance_split_diagnostic"] == {"hit": 1, "n": 2}
    assert m["counts"]["instance_split"] == "1/2"
    mm = {c["id"]: c["mismatches"] for c in report["cases"]}
    assert not any(x["kind"] == "instance_count" for x in mm["i2"])
    assert [x for x in mm["i1"] if x["kind"] == "instance_count"] == [
        {"kind": "instance_count", "gold": ">=2", "pred": 1, "rationale": ""}]
    assert not any(x["kind"] == "instance_count" for x in mm["nf"])  # field absent

    # first-instance contract holds in the other direction too
    def fake_analyze2(question, **kw):
        if question == "q2i":
            return SimpleNamespace(
                selected_claims=[_split_ca("supported"), _split_ca("contradicted")],
                facts=[], warnings=[])
        return SimpleNamespace(selected_claims=[], facts=[], warnings=[])

    monkeypatch.setattr(ge, "analyze", fake_analyze2)
    m2 = json.loads(ge.run_graph_eval(gpath, reports_dir=tmp_path / "r2")
                    .read_text(encoding="utf-8"))["metrics"]
    assert m2["counts"]["element"] == "1/1"
    # unselected case with expect_min_instances is skipped (not counted)
    assert m2["instance_split_diagnostic"] == {"hit": 1, "n": 1}

    # field absent everywhere -> diagnostic stays empty
    gold2 = {"claim_id": "contract_damages", "cases": [
        {"id": "p", "question": "q", "applies": True,
         "elements": {}, "defenses": {}}]}
    g2 = tmp_path / "gold2.json"
    g2.write_text(json.dumps(gold2, ensure_ascii=False), encoding="utf-8")
    m3 = json.loads(ge.run_graph_eval(g2, reports_dir=tmp_path / "r3")
                    .read_text(encoding="utf-8"))["metrics"]
    assert m3["instance_split_diagnostic"] == {"hit": 0, "n": 0}
    assert m3["counts"]["instance_split"] == "0/0"
