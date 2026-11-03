from ..config import Settings
from .base import EmbeddingProvider
from .local import LocalBgeM3Provider
from .siliconflow import SiliconFlowEmbeddingProvider


def get_embedding_provider(settings: Settings) -> EmbeddingProvider:
    if settings.embedding_provider == "siliconflow":
        return SiliconFlowEmbeddingProvider(
            api_key=settings.siliconflow_api_key,
            base_url=settings.siliconflow_base_url,
            model=settings.embedding_model,
            dim=settings.embedding_dim,
        )
    if settings.embedding_provider == "local":
        return LocalBgeM3Provider(dim=settings.embedding_dim)
    raise ValueError(f"unknown EMBEDDING_PROVIDER: {settings.embedding_provider!r}")
