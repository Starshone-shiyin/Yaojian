from typing import Protocol


class EmbeddingProvider(Protocol):
    """Dense embedding provider.

    Implementations must send raw TEXT strings to the backend. Sending
    tokenizer token IDs (e.g. tiktoken integers) is the historical bug that
    silently produced meaningless vectors; providers must reject non-str
    input before any network call.
    """

    model_id: str
    dim: int

    def embed_documents(self, texts: list[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...
