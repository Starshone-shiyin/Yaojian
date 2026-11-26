from fastapi.testclient import TestClient

import yaojian.web as web


def client():
    return TestClient(web.app)


def test_index_served():
    r = client().get("/")
    assert r.status_code == 200
    assert "securityLevel: \"strict\"" in r.text
    assert "innerHTML = svg" in r.text  # only mermaid's own SVG goes through innerHTML


def test_examples_dev_only_without_gold():
    assert "heldout" not in str(web.EXAMPLES_FILE)
    assert "heldout" not in str(web.DEMO_FILE)
    cases = client().get("/api/examples").json()
    assert len(cases) >= 1
    assert all(set(c) == {"id", "title", "question"} for c in cases)


def test_analyze_delegates_to_mcp_tool(monkeypatch):
    seen = {}

    def fake(narrative, use_cache=True):
        seen.update(narrative=narrative, use_cache=use_cache)
        return {"question": narrative, "mermaid": "graph TD"}

    monkeypatch.setattr(web.tools, "analyze_claim", fake)
    r = client().post("/api/analyze", json={"narrative": "案情", "use_cache": False})
    assert r.status_code == 200 and r.json()["mermaid"] == "graph TD"
    assert seen == {"narrative": "案情", "use_cache": False}
    assert client().post("/api/analyze", json={"narrative": ""}).status_code == 422


def test_search_and_verify_delegate(monkeypatch):
    monkeypatch.setattr(web.tools, "search_statutes",
                        lambda q, top_k=10, mode=None: [{"q": q, "k": top_k, "m": mode}])
    monkeypatch.setattr(web.tools, "verify_citation",
                        lambda law, art, paragraph=None: {"law": law, "art": art, "p": paragraph})
    c = client()
    assert c.post("/api/search", json={"query": "违约", "top_k": 3}).json() == [
        {"q": "违约", "k": 3, "m": None}]
    assert c.post("/api/search", json={"query": "x", "mode": "bogus"}).status_code == 422
    assert c.post("/api/verify", json={"law_name": "民法典", "article": "592", "paragraph": 2}
                  ).json() == {"law": "民法典", "art": "592", "p": 2}
