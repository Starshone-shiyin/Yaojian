import json
from types import SimpleNamespace

import numpy as np
import pytest

import yaojian.index as idx


class FakeProvider:
    model_id = "BAAI/bge-m3"
    dim = 4

    def __init__(self, vectors):
        self._vectors = vectors

    def embed_documents(self, texts):
        return [self._vectors.get(t, [0.0] * 4) for t in texts]

    def embed_query(self, text):
        return self._vectors[text]


def fake_record(pid, payload, vec):
    return SimpleNamespace(id=pid, payload=payload, vector={"dense": vec})


def make_settings(tmp_path):
    return SimpleNamespace(
        collection="yaojian_test",
        embedding_provider="fake",
        embedding_model="BAAI/bge-m3",
        embedding_dim=4,
    )


def write_manifest(tmp_path, point_count=2):
    manifest = {
        "collection": "yaojian_test",
        "embed_provider": "fake",
        "embed_model": "BAAI/bge-m3",
        "embed_dim": 4,
        "point_count": point_count,
        "corpus_files": [],
        "created_at": "2026-01-01T00:00:00+00:00",
    }
    (tmp_path / "index_manifest.json").write_text(json.dumps(manifest))
    return manifest


class FakeClient:
    """scroll returns ids-only pages; retrieve returns full records."""

    def __init__(self, records, page_size=1):
        self._records = records
        self._page_size = page_size

    def get_collection(self, name):
        return SimpleNamespace(points_count=len(self._records))

    def scroll(self, collection_name=None, limit=512, offset=None,
               with_vectors=None, with_payload=None, **kw):
        assert with_vectors is False and with_payload is False
        start = 0 if offset is None else offset
        page = self._records[start:start + limit]
        id_only = [SimpleNamespace(id=r.id, payload=None, vector=None) for r in page]
        nxt = start + len(page)
        return id_only, (nxt if nxt < len(self._records) else None)

    def retrieve(self, collection_name=None, ids=None, with_vectors=None,
                 with_payload=None, **kw):
        wanted = set(ids)
        return [r for r in self._records if r.id in wanted]


def test_doctor_fails_on_low_cosine(tmp_path, monkeypatch):
    monkeypatch.setattr(idx, "MANIFEST_PATH", tmp_path / "index_manifest.json")
    write_manifest(tmp_path, point_count=2)

    records = [
        fake_record("p1", {"embed_text": "t1", "law_name": "法", "article_label": "第一条"},
                    [1.0, 0, 0, 0]),
        fake_record("p2", {"embed_text": "t2", "law_name": "法", "article_label": "第二条"},
                    [0.0, 1.0, 0, 0]),  # cos = 0 vs fresh [1,0,0,0]
    ]
    provider = FakeProvider({"t1": [1.0, 0, 0, 0], "t2": [1.0, 0, 0, 0]})
    settings = make_settings(tmp_path)
    with pytest.raises(RuntimeError, match="cosine|FAILED"):
        idx.doctor(settings=settings, provider=provider,
                   client=FakeClient(records), sample_size=5, seed=1, specs={})


def test_doctor_passes_on_matching_vectors(tmp_path, monkeypatch):
    monkeypatch.setattr(idx, "MANIFEST_PATH", tmp_path / "index_manifest.json")
    write_manifest(tmp_path, point_count=1)
    records = [
        fake_record("p1", {"embed_text": "t1", "law_name": "法", "article_label": "第一条"},
                    [1.0, 0, 0, 0]),
    ]
    provider = FakeProvider({"t1": [1.0, 0, 0, 0]})
    idx.doctor(settings=make_settings(tmp_path), provider=provider,
               client=FakeClient(records), sample_size=5, seed=1, specs={})


def test_doctor_fails_on_model_mismatch(tmp_path, monkeypatch):
    monkeypatch.setattr(idx, "MANIFEST_PATH", tmp_path / "index_manifest.json")
    write_manifest(tmp_path, point_count=1)
    records = [fake_record("p1", {"embed_text": "t1"}, [1.0, 0, 0, 0])]
    provider = FakeProvider({})
    provider.model_id = "other-model"
    with pytest.raises(RuntimeError, match="embed_model"):
        idx.doctor(settings=make_settings(tmp_path), provider=provider,
                   client=FakeClient(records))


def test_check_spec_norms(tmp_path):
    from yaojian.graph.specs import ClaimSpec
    from yaojian.index import norm_point_id

    pid = norm_point_id("测试法", 592)
    spec = ClaimSpec.model_validate({
        "id": "x", "label": "x", "applies_when": "x",
        "elements": [{"id": "e1", "label": "l", "burden": "claimant",
                      "basis": [{"law_name": "测试法", "article_no": 592,
                                 "paragraph": 2}]}],
        "non_defenses": [{"id": "nd", "label": "n",
                          "basis": {"law_name": "测试法", "article_no": 592}}],
    })
    rec = fake_record(pid, {"text": "全文", "paragraphs": ["款一", "款二"]},
                      [1.0, 0, 0, 0])
    idx.check_spec_norms(FakeClient([rec]), "c", {"x": spec})

    # paragraph out of range -> doctor-style failure
    bad = ClaimSpec.model_validate({
        "id": "x", "label": "x", "applies_when": "x",
        "elements": [{"id": "e1", "label": "l", "burden": "claimant",
                      "basis": [{"law_name": "测试法", "article_no": 592,
                                 "paragraph": 3}]}]})
    with pytest.raises(RuntimeError, match="doctor FAILED"):
        idx.check_spec_norms(FakeClient([rec]), "c", {"x": bad})

    # article missing entirely
    with pytest.raises(RuntimeError, match="doctor FAILED"):
        idx.check_spec_norms(FakeClient([]), "c", {"x": spec})
