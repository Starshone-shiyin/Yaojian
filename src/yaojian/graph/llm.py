"""SiliconFlow chat completions + JSON validation with retry-once repair and
disk cache (.cache/llm)."""

from __future__ import annotations

import hashlib
import json
import re
import sys
import time
from collections.abc import Callable
from pathlib import Path

import httpx
from pydantic import BaseModel, ValidationError

from ..config import Settings, get_settings

_CACHE_DIR = Path(".cache/llm")
_MAX_RETRIES = 5
_TIMEOUT = 120.0

_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$")


def _repair_error(exc: ValueError) -> str:
    """Bounded, actionable paths/types; never echo inputs or a full schema."""
    if isinstance(exc, ValidationError):
        details = [{"path": ".".join(map(str, e["loc"])) or "$",
                    "type": e["type"], "message": e["msg"][:200]}
                   for e in exc.errors(include_input=False, include_url=False)[:4]]
        return json.dumps(details, ensure_ascii=False)
    return str(exc)[:300]


class LLMClient:
    def __init__(self, settings: Settings | None = None,
                 client: httpx.Client | None = None) -> None:
        self.settings = settings or get_settings()
        if client is None:
            s = self.settings
            base = (getattr(s, "llm_base_url", "") or s.siliconflow_base_url).rstrip("/")
            key = getattr(s, "llm_api_key", "") or s.siliconflow_api_key
            client = httpx.Client(base_url=base, headers={"Authorization": f"Bearer {key}"},
                                  timeout=_TIMEOUT)
        self._client = client

    def _post(self, messages: list[dict]) -> tuple[str, str | None]:
        payload = {
            "model": self.settings.llm_model,
            "temperature": self.settings.llm_temperature,
            "messages": messages,
            "response_format": {"type": "json_object"},
        }
        delay = 1.0
        last_exc: Exception | None = None
        for _ in range(_MAX_RETRIES):
            try:
                resp = self._client.post("/chat/completions", json=payload)
                if resp.status_code == 429 or resp.status_code >= 500:
                    time.sleep(delay)
                    delay *= 2
                    continue
                resp.raise_for_status()
                choice = resp.json()["choices"][0]
                return choice["message"]["content"], choice.get("finish_reason")
            except httpx.HTTPStatusError as e:
                last_exc = e
                break
            except httpx.TransportError as e:
                last_exc = e
                time.sleep(delay)
                delay *= 2
        raise RuntimeError(f"/chat/completions failed after {_MAX_RETRIES} attempts: {last_exc}")

    @staticmethod
    def _cache_key(model: str, temperature: float, messages: list[dict]) -> str:
        raw = json.dumps({"model": model, "temperature": temperature, "messages": messages},
                         ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def complete(self, messages: list[dict], use_cache: bool = True) -> str:
        key = self._cache_key(self.settings.llm_model, self.settings.llm_temperature, messages)
        path = _CACHE_DIR / f"{key}.json"
        if use_cache and path.exists():
            entry = json.loads(path.read_text(encoding="utf-8"))
            if entry.get("finish_reason") == "length":
                print("模型输出因长度上限被截断", file=sys.stderr)
            return entry["content"]
        content, finish_reason = self._post(messages)
        if finish_reason == "length":
            print("模型输出因长度上限被截断", file=sys.stderr)
        if use_cache:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"messages": messages, "content": content,
                                        "finish_reason": finish_reason},
                                       ensure_ascii=False), encoding="utf-8")
        return content

    def complete_json(self, prompt: str, model_cls: type[BaseModel],
                      use_cache: bool = True,
                      check: Callable[[BaseModel], list[str]] | None = None) -> BaseModel:
        """Single user-message prompt -> validated pydantic model.

        On parse/validation error, retry ONCE with a repair user message.
        When the first response validates but `check` reports missing items,
        the SAME single repair turn asks for them; the second response is used
        if it validates (even if still incomplete), otherwise the first result
        is returned. At most 2 calls in every path.
        """
        messages = [{"role": "user", "content": prompt}]
        content = self.complete(messages, use_cache=use_cache)
        try:
            result = model_cls.model_validate_json(_FENCE.sub("", content.strip()))
        except (ValidationError, ValueError) as e:
            err = _repair_error(e)
            # The original prompt still supplies the full task. A huge malformed
            # response (e.g. whitespace to the token cap) need not be sent again.
            repair_content = content if len(content) <= 6000 else content[:6000] + "\n[错误输出已截断]"
            messages.append({"role": "assistant", "content": repair_content})
            messages.append({
                "role": "user",
                "content": f"上次输出无法通过校验：{err}。请只输出符合要求的 JSON。",
            })
            content2 = self.complete(messages, use_cache=use_cache)
            return model_cls.model_validate_json(_FENCE.sub("", content2.strip()))
        if check is None:
            return result
        problems = check(result)
        if not problems:
            return result
        repair_content = content if len(content) <= 6000 else content[:6000] + "\n[错误输出已截断]"
        messages.append({"role": "assistant", "content": repair_content})
        messages.append({
            "role": "user",
            "content": f"上次输出缺少以下项目：{'；'.join(problems)}。"
                       "请输出完整的 JSON：配置中的每个要件、数额限制、抗辩和非抗辩"
                       "都要逐项给出判断，其余格式要求不变。",
        })
        content2 = self.complete(messages, use_cache=use_cache)
        try:
            return model_cls.model_validate_json(_FENCE.sub("", content2.strip()))
        except (ValidationError, ValueError):
            return result


def get_llm_client(settings: Settings | None = None,
                   client: httpx.Client | None = None) -> LLMClient:
    return LLMClient(settings=settings, client=client)
