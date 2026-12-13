"""Centralized configuration and settings loaded from environment, .env, or Streamlit secrets."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env", override=False)


def _read_secret(key: str) -> str | None:
    """Safely read a string setting from Streamlit secrets when available."""
    try:
        import streamlit as st

        secrets = getattr(st, "secrets", None)
        if secrets is None:
            return None
        if key in secrets:
            val = secrets[key]
            return str(val) if val is not None else None
        for section in ("openai", "llm", "secrets", "app"):
            if section in secrets and isinstance(secrets[section], dict) and key in secrets[section]:
                val = secrets[section][key]
                return str(val) if val is not None else None
    except Exception:
        return None
    return None


def get_config_value(key: str, default: str = "") -> str:
    """Read configuration from environment variables/.env first, then Streamlit secrets."""
    env_val = os.getenv(key)
    if env_val is not None and env_val.strip() != "":
        return env_val.strip()
    secret_val = _read_secret(key)
    if secret_val is not None and secret_val.strip() != "":
        return secret_val.strip()
    return default


def has_explicit_llm_provider() -> bool:
    """Return True if LLM_PROVIDER was explicitly configured in env or Streamlit secrets."""
    return bool(get_config_value("LLM_PROVIDER", ""))

SANDBOX_ROOT = (PROJECT_ROOT / "sandbox_app").resolve()
DATA_DIR = (PROJECT_ROOT / "data").resolve()
LOGS_DIR = (PROJECT_ROOT / "logs").resolve()
EVAL_DIR = (PROJECT_ROOT / "eval").resolve()
POLICIES_PATH = (PROJECT_ROOT / "nexus_ai" / "llm" / "policies.yaml").resolve()


# USD per 1M tokens (input, output)
MODEL_PRICING_USD_PER_1M: dict[str, tuple[float, float]] = {
    "gpt-4o": (2.50, 10.00),
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4.1": (2.00, 8.00),
    "gpt-4.1-mini": (0.40, 1.60),
    "text-embedding-3-small": (0.02, 0.00),
}


@dataclass
class Settings:
    """Application runtime settings."""

    llm_provider: str = "ollama"
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "qwen2.5:3b"
    ollama_timeout_seconds: float = 120.0
    ollama_num_ctx: int = 5120
    ollama_num_predict: int = 256
    ollama_keep_alive: str = "30m"

    openai_api_key: str = ""
    openai_base_url: str = ""
    primary_model: str = "gpt-4o"
    fast_model: str = "gpt-4o-mini"
    embedding_model: str = "text-embedding-3-small"

    nexus_db_path: Path = (PROJECT_ROOT / "data/nexus_ai.db").resolve()
    sandbox_db_path: Path = (PROJECT_ROOT / "sandbox_app/data/sandbox_ops.db").resolve()
    log_level: str = "INFO"
    max_iterations: int = 10
    max_cost_usd: float = 0.50
    pytest_timeout_seconds: int = 30

    def effective_provider(self, provider_override: str | None = None) -> str:
        chosen = (provider_override or self.llm_provider or "ollama").strip().lower()
        return chosen if chosen in ("ollama", "openai") else "ollama"

    def active_model(self, provider_override: str | None = None) -> str:
        if self.effective_provider(provider_override) == "ollama":
            return self.ollama_model
        return self.primary_model

    def active_fast_model(self, provider_override: str | None = None) -> str:
        if self.effective_provider(provider_override) == "ollama":
            return self.ollama_model
        return self.fast_model

    def has_valid_api_key(self, override_key: str | None = None) -> bool:
        key = (override_key if override_key is not None else self.openai_api_key).strip()
        return bool(key) and not key.startswith("sk-your-") and len(key) > 12

    def effective_api_key(self, override_key: str | None = None) -> str:
        key = (override_key if override_key is not None else self.openai_api_key).strip()
        return key

    def is_llm_configured(self, override_key: str | None = None, provider_override: str | None = None) -> bool:
        if self.effective_provider(provider_override) == "ollama":
            return bool(self.ollama_base_url and self.ollama_model)
        return self.has_valid_api_key(override_key)


def get_settings() -> Settings:
    """Return a freshly loaded Settings instance from env / .env / Streamlit secrets."""
    load_dotenv(PROJECT_ROOT / ".env", override=False)
    return Settings(
        llm_provider=get_config_value("LLM_PROVIDER", "ollama").lower(),
        ollama_base_url=get_config_value("OLLAMA_BASE_URL", "http://localhost:11434").rstrip("/"),
        ollama_model=get_config_value("OLLAMA_MODEL", "qwen2.5:3b"),
        ollama_timeout_seconds=float(get_config_value("OLLAMA_TIMEOUT_SECONDS", "120.0")),
        ollama_num_ctx=int(get_config_value("OLLAMA_NUM_CTX", "5120")),
        ollama_num_predict=int(get_config_value("OLLAMA_NUM_PREDICT", "256")),
        ollama_keep_alive=get_config_value("OLLAMA_KEEP_ALIVE", "30m"),
        openai_api_key=get_config_value("OPENAI_API_KEY", ""),
        openai_base_url=get_config_value("OPENAI_BASE_URL", "").rstrip("/"),
        primary_model=get_config_value("OPENAI_PRIMARY_MODEL", "gpt-4o"),
        fast_model=get_config_value("OPENAI_FAST_MODEL", "gpt-4o-mini"),
        embedding_model=get_config_value("OPENAI_EMBEDDING_MODEL", "text-embedding-3-small"),
        nexus_db_path=(PROJECT_ROOT / get_config_value("NEXUS_DB_PATH", "data/nexus_ai.db")).resolve(),
        sandbox_db_path=(PROJECT_ROOT / get_config_value("SANDBOX_DB_PATH", "sandbox_app/data/sandbox_ops.db")).resolve(),
        log_level=get_config_value("LOG_LEVEL", "INFO"),
        max_iterations=int(get_config_value("AGENT_MAX_ITERATIONS", "10")),
        max_cost_usd=float(get_config_value("AGENT_MAX_COST_USD", "0.50")),
        pytest_timeout_seconds=int(get_config_value("PYTEST_TIMEOUT_SECONDS", "30")),
    )


def estimate_cost_usd(model: str, prompt_tokens: int, completion_tokens: int, provider: str | None = None) -> float:
    """Estimate API call cost in USD (returns 0.0 for local Ollama models)."""
    if provider == "ollama" or model not in MODEL_PRICING_USD_PER_1M:
        return 0.0
    in_price, out_price = MODEL_PRICING_USD_PER_1M[model]
    return round((prompt_tokens / 1_000_000.0) * in_price + (completion_tokens / 1_000_000.0) * out_price, 6)
