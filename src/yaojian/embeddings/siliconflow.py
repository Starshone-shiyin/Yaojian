import time

import httpx

_BATCH_SIZE = 32
_MAX_RETRIES = 5
_TIMEOUT = 60.0


class SiliconFlowEmbeddingProvider:
    """bge-m3 via SiliconFlow /embeddings.

    input is always a list of plain strings — never token IDs.
    """

    def __init__(
        self,
        api_key: str,
        base_url: str,
        model: str,
        dim: int,
        client: httpx.Client | None = None,
    ) -> None:
        if not api_key:
            raise ValueError("SILICONFLOW_API_KEY is required")
        self.model_id = model
        self.dim = dim
        self._base = base_url.rstrip("/")
        self._client = client or httpx.Client(
            base_url=self._base,
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=_TIMEOUT,
        )

    @staticmethod
    def _assert_texts(texts: list[str]) -> None:
        if not isinstance(texts, list):
            raise TypeError(f"expected list[str], got {type(texts).__name__}")
        for i, t in enumerate(texts):
            if not isinstance(t, str):
                raise TypeError(
                    f"embed input item {i} is {type(t).__name__}, expected str. "
                    "Token IDs must never be sent to the embeddings endpoint."
                )

    def _post_batch(self, texts: list[str]) -> list[list[float]]:
        payload = {"model": self.model_id, "input": texts, "encoding_format": "float"}
        delay = 1.0
        last_exc: Exception | None = None
        for _ in range(_MAX_RETRIES):
            try:
                resp = self._client.post("/embeddings", json=payload)
                if resp.status_code == 429 or resp.status_code >= 500:
                    time.sleep(delay)
                    delay *= 2
                    continue
                resp.raise_for_status()
                data = sorted(resp.json()["data"], key=lambda d: d["index"])
                vectors = [d["embedding"] for d in data]
                for v in vectors:
                    if len(v) != self.dim:
                        raise ValueError(
                            f"embedding dim mismatch: model {self.model_id} returned "
                            f"{len(v)}, configured dim is {self.dim}"
                        )
                return vectors
            except httpx.HTTPStatusError as e:
                last_exc = e
                break
            except httpx.TransportError as e:
                last_exc = e
                time.sleep(delay)
                delay *= 2
        raise RuntimeError(
            f"/embeddings request failed after {_MAX_RETRIES} attempts: {last_exc}"
        )

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        self._assert_texts(texts)
        out: list[list[float]] = []
        for i in range(0, len(texts), _BATCH_SIZE):
            out.extend(self._post_batch(texts[i : i + _BATCH_SIZE]))
        return out

    def embed_query(self, text: str) -> list[float]:
        self._assert_texts([text])
        return self._post_batch([text])[0]
