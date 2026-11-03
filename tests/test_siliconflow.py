import json

import httpx
import pytest

from yaojian.embeddings.siliconflow import SiliconFlowEmbeddingProvider


def make_provider(handler, dim=4):
    transport = httpx.MockTransport(handler)
    client = httpx.Client(transport=transport, base_url="https://api.siliconflow.cn/v1")
    return SiliconFlowEmbeddingProvider(
        api_key="k", base_url="https://api.siliconflow.cn/v1",
        model="BAAI/bge-m3", dim=dim, client=client,
    )


def ok_response(payload):
    data = [
        {"index": i, "embedding": [0.1] * 4, "object": "embedding"}
        for i in range(len(payload["input"]))
    ]
    # return out-of-order to prove sorting by index
    data.reverse()
    return httpx.Response(200, json={"data": data, "object": "list"})


def test_rejects_non_str_input():
    captured = {}

    def handler(request):
        captured["payload"] = json.loads(request.content)
        return ok_response(json.loads(request.content))

    p = make_provider(handler)
    with pytest.raises(TypeError):
        p.embed_documents([[1, 2, 3]])  # token IDs must never be sent
    with pytest.raises(TypeError):
        p.embed_documents([123])
    assert "payload" not in captured  # nothing was sent over the wire


def test_sends_strings_and_sorts_by_index():
    seen = {}

    def handler(request):
        payload = json.loads(request.content)
        seen["payload"] = payload
        return ok_response(payload)

    p = make_provider(handler)
    out = p.embed_documents(["甲", "乙"])
    assert seen["payload"]["input"] == ["甲", "乙"]
    assert all(isinstance(x, str) for x in seen["payload"]["input"])
    assert len(out) == 2


def test_dim_mismatch_raises():
    def handler(request):
        return httpx.Response(
            200, json={"data": [{"index": 0, "embedding": [0.1] * 3}], "object": "list"}
        )

    p = make_provider(handler, dim=4)
    with pytest.raises(ValueError, match="dim mismatch"):
        p.embed_documents(["x"])
