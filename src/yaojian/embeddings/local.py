class LocalBgeM3Provider:
    """Placeholder for a locally-hosted bge-m3 (FlagEmbedding / sentence-transformers).

    API-first design: local inference is a later milestone. Implementing this
    requires choosing an inference stack and validating parity with the API
    embeddings before it may serve queries.
    """

    model_id = "BAAI/bge-m3-local"

    def __init__(self, dim: int = 1024) -> None:
        self.dim = dim

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        raise NotImplementedError(
            "LocalBgeM3Provider is not implemented yet. Set EMBEDDING_PROVIDER="
            "siliconflow, or implement local inference with explicit parity "
            "validation against the API provider (run `doctor` against a "
            "known-good index)."
        )

    def embed_query(self, text: str) -> list[float]:
        return self.embed_documents([text])[0]
