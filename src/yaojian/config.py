from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8",
                                      extra="ignore", populate_by_name=True)

    siliconflow_api_key: str = ""
    siliconflow_base_url: str = "https://api.siliconflow.cn/v1"
    embedding_provider: str = "siliconflow"
    embedding_model: str = "BAAI/bge-m3"
    embedding_dim: int = 1024
    rerank_model: str = "BAAI/bge-reranker-v2-m3"
    qdrant_url: str = "http://127.0.0.1:6333"
    collection: str = "yaojian_articles_v1"
    # chat LLM endpoint; empty = reuse the SiliconFlow base URL / key
    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_model: str = "deepseek-ai/DeepSeek-V4.1-Flash"
    llm_temperature: float = 0.0
    # comma-separated claim package ids enabled for analyze/list_claims; "" = all
    claims: str = Field(default="", validation_alias="YAOJIAN_CLAIMS")


@lru_cache
def get_settings() -> Settings:
    return Settings()
