import json
from types import SimpleNamespace

import pytest

from yaojian.citations import (
    corpus_law_names,
    normalize_law_input,
    parse_article_label,
    resolve_law_name,
)

LAWS = [
    "中华人民共和国民法典",
    "中华人民共和国刑法",
    "中华人民共和国个人信息保护法",
    "中华人民共和国民事诉讼法",
    "中华人民共和国刑事诉讼法",
]


def test_parse_article_label_variants():
    assert parse_article_label("584") == (584, "第五百八十四条")
    assert parse_article_label("第五百八十四条") == (584, "第五百八十四条")
    assert parse_article_label("五百八十四") == (584, "第五百八十四条")
    assert parse_article_label("第一百三十四条之一") == (134, "第一百三十四条之一")
    assert parse_article_label("foo") == (None, None)


def test_resolve_law_name():
    assert resolve_law_name("《中华人民共和国民法典》", LAWS) == ("中华人民共和国民法典", [])
    assert resolve_law_name("民法典", LAWS) == ("中华人民共和国民法典", [])
    assert resolve_law_name("个人信息保护法", LAWS) == ("中华人民共和国个人信息保护法", [])
    # ambiguous: 诉讼法 matches 民事诉讼+刑事诉讼
    resolved, cands = resolve_law_name("诉讼法", LAWS)
    assert resolved is None and len(cands) == 2
    # no match
    resolved, cands = resolve_law_name("星际法", LAWS)
    assert resolved is None and cands == []


def test_corpus_law_names_from_manifest(tmp_path):
    manifest = {"corpus_files": [
        {"path": "corpus\\civil_law\\中华人民共和国民法典.txt"},
        {"path": "corpus\\criminal_law\\中华人民共和国刑法.txt"},
    ]}
    p = tmp_path / "index_manifest.json"
    p.write_text(json.dumps(manifest))
    assert corpus_law_names(p) == ["中华人民共和国刑法", "中华人民共和国民法典"]


def test_verify_citation(monkeypatch):
    import yaojian.mcp_server as ms

    payload = {
        "article_label": "第五百九十二条",
        "text": "全文", "paragraphs": ["款一", "款二"],
        "chapter_path": "第三编 合同",
    }

    class FakeQ:
        def __init__(self, recs):
            self.recs = recs

        def retrieve(self, collection_name=None, ids=None, with_payload=None, **kw):
            return self.recs

    monkeypatch.setattr(ms, "corpus_law_names", lambda: LAWS)
    monkeypatch.setattr(ms, "get_settings", lambda: SimpleNamespace(
        qdrant_url="x", collection="c"))
    rec = SimpleNamespace(id="pid", payload=payload)

    import qdrant_client
    monkeypatch.setattr(qdrant_client, "QdrantClient",
                        lambda *a, **kw: FakeQ([rec]))

    r = ms.verify_citation("民法典", "592", paragraph=2)
    assert r["exists"] is True
    assert r["law_name"] == "中华人民共和国民法典"
    assert r["resolved_from"] == "民法典"
    assert r["paragraph_exists"] is True and r["text"] == "款二"
    assert r["paragraph_count"] == 2

    r = ms.verify_citation("民法典", "592", paragraph=3)
    assert r["paragraph_exists"] is False
    assert r["text"] == "" and r.get("error")
    assert r["exists"] is True  # article itself exists

    r = ms.verify_citation("民法典", "592", paragraph=0)
    assert r["paragraph_exists"] is False
    assert r["text"] == "" and r.get("error")
    assert r["exists"] is True

    r = ms.verify_citation("星际法", "1")
    assert r["exists"] is False

    # point missing -> exists false
    monkeypatch.setattr(qdrant_client, "QdrantClient",
                        lambda *a, **kw: FakeQ([]))
    r = ms.verify_citation("民法典", "9999")
    assert r["exists"] is False


def test_server_registers_tools():
    import asyncio
    from yaojian.mcp_server import server
    tools = asyncio.run(server.list_tools())
    names = sorted(t.name for t in tools)
    assert names == ["analyze_claim", "list_claims", "search_statutes", "verify_citation"]


def test_list_claims_and_resources():
    import asyncio
    import yaojian.mcp_server as ms

    claims = ms.list_claims()
    cd = next(c for c in claims if c["id"] == "contract_damages")
    assert cd["label"] and cd["applies_when"]
    assert {e["id"] for e in cd["elements"]} >= {"contract_valid", "breach"}
    assert {d["id"] for d in cd["defenses"]} == {
        "force_majeure", "mitigation", "contributory_fault"}
    assert {n["id"] for n in cd["non_defenses"]} == {"third_party_cause"}
    assert cd["quantum_constraints"][0]["id"] == "foreseeability"
    assert set(cd["components"]) == {
        "contract_valid", "force_majeure", "third_party_cause"}
    assert cd["has_guidance"] is True

    # resource list: static yaojian://claims; template yaojian://claims/{claim_id}
    res = asyncio.run(ms.server.list_resources())
    assert "yaojian://claims" in {str(r.uri) for r in res}
    tpl = asyncio.run(ms.server.list_resource_templates())
    assert "yaojian://claims/{claim_id}" in {t.uri_template for t in tpl}

    listed = json.loads(ms.claims_resource())
    assert [c["id"] for c in listed] == [c["id"] for c in claims]
    full = json.loads(ms.claim_resource("contract_damages"))
    assert full["id"] == "contract_damages"
    assert full["guidance"] and full["elements"][0]["id"] == "contract_valid"
    with pytest.raises(ValueError, match="unknown claim"):
        ms.claim_resource("nope")
