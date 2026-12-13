"""Unified LLM client supporting local Ollama (/api/chat) as primary and OpenAI API as optional."""

from __future__ import annotations

import json
import math
import random
import time
import urllib.error
import urllib.request
from typing import Any

import yaml
from openai import APIConnectionError, APIStatusError, APITimeoutError, OpenAI, RateLimitError

from nexus_ai.config import POLICIES_PATH, estimate_cost_usd, get_settings
from nexus_ai.logging_config import logger


class OpenAIConfigError(RuntimeError):
    """Raised when OPENAI_API_KEY is missing or unconfigured for the OpenAI provider."""


class LLMConnectionError(RuntimeError):
    """Raised when the configured LLM provider (e.g., Ollama) is unreachable or fails."""


def load_policies() -> dict[str, Any]:
    """Load declarative agent policies from policies.yaml."""
    with open(POLICIES_PATH, "r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def check_ollama_health(base_url: str | None = None, timeout: float = 2.5) -> tuple[bool, list[str], str]:
    """Check local Ollama server availability via GET /api/tags."""
    url = (base_url or get_settings().ollama_base_url).rstrip("/") + "/api/tags"
    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        models = [m.get("name", "") for m in payload.get("models", []) if m.get("name")]
        return True, models, f"Connected ({len(models)} model(s) loaded)"
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
        return False, [], f"Ollama unreachable at {url}: {exc}"


class OpenAIClientWrapper:
    """Unified LLM wrapper supporting Ollama (/api/chat) and OpenAI API."""

    def __init__(
        self,
        api_key: str | None = None,
        provider: str | None = None,
        base_url: str | None = None,
    ) -> None:
        self.settings = get_settings()
        self.provider = self.settings.effective_provider(provider)
        self.api_key = self.settings.effective_api_key(api_key)
        self.ollama_base_url = (base_url or self.settings.ollama_base_url).strip().rstrip("/")

    def _build_openai_client(self) -> OpenAI:
        if not self.settings.has_valid_api_key(self.api_key):
            raise OpenAIConfigError(
                "OpenAI API key is not configured. Add OPENAI_API_KEY to Streamlit Secrets, .env / environment variables, or the sidebar."
            )
        client_kwargs: dict[str, Any] = {"api_key": self.api_key, "timeout": 35.0, "max_retries": 0}
        if self.settings.openai_base_url:
            client_kwargs["base_url"] = self.settings.openai_base_url
        return OpenAI(**client_kwargs)

    def _to_ollama_messages(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Normalize OpenAI-style chat messages for Ollama /api/chat."""
        converted: list[dict[str, Any]] = []
        id_to_name: dict[str, str] = {}
        for msg in messages:
            role = msg.get("role", "user")
            if role == "assistant" and msg.get("tool_calls"):
                norm_tcs = []
                for tc in msg["tool_calls"]:
                    fn = tc.get("function", {})
                    tc_id = tc.get("id", "call_0")
                    tc_name = fn.get("name", "")
                    if tc_id and tc_name:
                        id_to_name[tc_id] = tc_name
                    raw_args = fn.get("arguments", {})
                    if isinstance(raw_args, str):
                        try:
                            args_obj = json.loads(raw_args) if raw_args.strip() else {}
                        except json.JSONDecodeError:
                            args_obj = {}
                    else:
                        args_obj = raw_args or {}
                    norm_tcs.append(
                        {
                            "id": tc_id,
                            "type": "function",
                            "function": {"name": tc_name, "arguments": args_obj},
                        }
                    )
                converted.append(
                    {
                        "role": "assistant",
                        "content": msg.get("content") or "",
                        "tool_calls": norm_tcs,
                    }
                )
            elif role == "tool":
                tool_entry: dict[str, Any] = {
                    "role": "tool",
                    "content": msg.get("content") or "",
                }
                tname = msg.get("name") or id_to_name.get(msg.get("tool_call_id", ""))
                if tname:
                    tool_entry["tool_name"] = tname
                converted.append(tool_entry)
            else:
                converted.append({"role": role, "content": msg.get("content") or ""})
        return converted

    def _ollama_chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        model: str,
        temperature: float,
    ) -> dict[str, Any]:
        """Call Ollama's official /api/chat endpoint with clean error handling."""
        endpoint = f"{self.ollama_base_url}/api/chat"
        payload: dict[str, Any] = {
            "model": model,
            "messages": self._to_ollama_messages(messages),
            "stream": False,
            "keep_alive": self.settings.ollama_keep_alive,
            "options": {
                "temperature": temperature,
                "num_ctx": self.settings.ollama_num_ctx,
                "num_predict": self.settings.ollama_num_predict,
            },
        }
        if tools:
            payload["tools"] = tools

        body_bytes = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        last_err: Exception | None = None
        for attempt in range(1, 3):
            t0 = time.perf_counter()
            try:
                req = urllib.request.Request(
                    endpoint,
                    data=body_bytes,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=self.settings.ollama_timeout_seconds) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                latency_ms = int((time.perf_counter() - t0) * 1000)
                msg = data.get("message") or {}
                prompt_tokens = int(data.get("prompt_eval_count") or 0)
                completion_tokens = int(data.get("eval_count") or 0)
                load_ms = int((data.get("load_duration") or 0) / 1_000_000)
                prompt_eval_ms = int((data.get("prompt_eval_duration") or 0) / 1_000_000)
                eval_ms = int((data.get("eval_duration") or 0) / 1_000_000)

                parsed_tool_calls = []
                for idx, tc in enumerate(msg.get("tool_calls") or []):
                    fn = tc.get("function") or {}
                    args = fn.get("arguments", {})
                    args_raw = args if isinstance(args, str) else json.dumps(args, ensure_ascii=False)
                    parsed_tool_calls.append(
                        {
                            "id": tc.get("id") or f"call_ollama_{idx}_{int(time.time() * 1000)}",
                            "name": fn.get("name", ""),
                            "arguments_raw": args_raw,
                        }
                    )

                return {
                    "provider": "ollama",
                    "model": model,
                    "content": msg.get("content") or "",
                    "tool_calls": parsed_tool_calls,
                    "prompt_tokens": prompt_tokens,
                    "completion_tokens": completion_tokens,
                    "estimated_cost_usd": 0.0,
                    "latency_ms": latency_ms,
                    "load_ms": load_ms,
                    "prompt_eval_ms": prompt_eval_ms,
                    "eval_ms": eval_ms,
                    "raw_message": msg,
                }
            except urllib.error.HTTPError as exc:
                err_body = exc.read().decode("utf-8", errors="replace")
                raise LLMConnectionError(
                    f"Ollama HTTP {exc.code} for model '{model}' at {endpoint}: {err_body}"
                ) from exc
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
                last_err = exc
                logger.warning("Ollama connection/timeout on attempt %d/2: %s", attempt, exc)
                if attempt < 2:
                    time.sleep(0.5)

        raise LLMConnectionError(
            f"Could not connect to Ollama at {self.ollama_base_url} using model '{model}'. "
            f"Ensure Ollama is running (`ollama serve`) and the model is pulled (`ollama pull {model}`). "
            f"Details: {last_err}"
        )

    def chat_completion(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        model: str | None = None,
        temperature: float = 0.2,
    ) -> dict[str, Any]:
        """Execute a chat completion against Ollama or OpenAI with retries and error handling."""
        chosen_model = model or self.settings.active_model(self.provider)
        if self.provider == "ollama":
            return self._ollama_chat(messages=messages, tools=tools, model=chosen_model, temperature=temperature)

        client = self._build_openai_client()
        max_attempts = 3
        last_err: Exception | None = None
        for attempt in range(1, max_attempts + 1):
            t0 = time.perf_counter()
            try:
                kwargs: dict[str, Any] = {
                    "model": chosen_model,
                    "messages": messages,
                    "temperature": temperature,
                }
                if tools:
                    kwargs["tools"] = tools
                    kwargs["tool_choice"] = "auto"

                response = client.chat.completions.create(**kwargs)
                latency_ms = int((time.perf_counter() - t0) * 1000)
                usage = response.usage
                prompt_tokens = int(usage.prompt_tokens) if usage else 0
                completion_tokens = int(usage.completion_tokens) if usage else 0
                cost = estimate_cost_usd(chosen_model, prompt_tokens, completion_tokens, provider="openai")
                msg = response.choices[0].message

                parsed_tool_calls = []
                if msg.tool_calls:
                    for tc in msg.tool_calls:
                        parsed_tool_calls.append(
                            {
                                "id": tc.id,
                                "name": tc.function.name,
                                "arguments_raw": tc.function.arguments,
                            }
                        )

                return {
                    "provider": "openai",
                    "model": chosen_model,
                    "content": msg.content or "",
                    "tool_calls": parsed_tool_calls,
                    "prompt_tokens": prompt_tokens,
                    "completion_tokens": completion_tokens,
                    "estimated_cost_usd": cost,
                    "latency_ms": latency_ms,
                    "raw_message": msg,
                }
            except (APIConnectionError, APITimeoutError) as exc:
                last_err = exc
                logger.warning("OpenAI connection/timeout on attempt %d/%d: %s", attempt, max_attempts, exc)
                if attempt < max_attempts:
                    time.sleep(1.0 * attempt)
            except RateLimitError as exc:
                last_err = exc
                logger.warning("OpenAI rate limit on attempt %d/%d: %s", attempt, max_attempts, exc)
                if attempt < max_attempts:
                    time.sleep((2 ** (attempt - 1)) + random.uniform(0.1, 0.5))
            except APIStatusError as exc:
                last_err = exc
                if exc.status_code >= 500 and attempt < max_attempts:
                    logger.warning("OpenAI 5xx error (%s) attempt %d/%d", exc.status_code, attempt, max_attempts)
                    time.sleep(1.0 * attempt)
                else:
                    raise LLMConnectionError(f"OpenAI API error ({exc.status_code}): {exc.message}") from exc

        raise LLMConnectionError(f"OpenAI API failed after {max_attempts} attempts: {last_err}")

    def embed_text(self, text: str) -> list[float] | None:
        """Return embedding vector when OpenAI embeddings are configured; otherwise None (uses keyword search)."""
        if self.provider == "ollama" or not self.settings.has_valid_api_key(self.api_key):
            return None
        try:
            client_kwargs: dict[str, Any] = {"api_key": self.api_key, "timeout": 20.0, "max_retries": 0}
            if self.settings.openai_base_url:
                client_kwargs["base_url"] = self.settings.openai_base_url
            client = OpenAI(**client_kwargs)
            resp = client.embeddings.create(
                model=self.settings.embedding_model,
                input=text[:4000],
            )
            return list(resp.data[0].embedding)
        except Exception as exc:
            logger.warning("Embedding call failed, falling back to keyword search: %s", exc)
            return None


LLMClientWrapper = OpenAIClientWrapper


def cosine_similarity(vec_a: list[float], vec_b: list[float]) -> float:
    """Compute cosine similarity between two equal-length float vectors."""
    if not vec_a or not vec_b or len(vec_a) != len(vec_b):
        return 0.0
    dot = sum(a * b for a, b in zip(vec_a, vec_b))
    norm_a = math.sqrt(sum(a * a for a in vec_a))
    norm_b = math.sqrt(sum(b * b for b in vec_b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)
