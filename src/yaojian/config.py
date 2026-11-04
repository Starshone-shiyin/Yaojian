from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    siliconflow_api_key: str = ""
    siliconflow_base_url: str = "https://api.siliconflow.cn/v1"
    embedding_provider: str = "siliconflow"
    embedding_model: str = "BAAI/bge-m3"
    embedding_dim: int = 1024
    rerank_model: str = "BAAI/bge-reranker-v2-m3"
    qdrant_url: str = "http://127.0.0.1:6333"
    collection: str = "yaojian_articles_v1"
    llm_model: str = "deepseek-ai/DeepSeek-V4.1-Flash"
    llm_temperature: float = 0.0


@lru_cache
def get_settings() -> Settings:
    return Settings()
