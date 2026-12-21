"""Configuration for AgentVerse Conversational Memory."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, Optional

import yaml
from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

FEATURE_ROOT = Path(__file__).resolve().parent
PROJECT_ROOT = FEATURE_ROOT.parent
DEFAULT_DB_PATH = FEATURE_ROOT / "data" / "conversations.db"
DEFAULT_MIGRATION_PATH = FEATURE_ROOT / "migrations" / "001_conversation_memory.sql"


class MemorySettings(BaseSettings):
    """Typed configuration loaded from environment variables (MEMORY_*) and optional YAML."""

    model_config = SettingsConfigDict(
        env_prefix="MEMORY_",
        env_file=str(PROJECT_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    enabled: bool = Field(default=True)
    database_path: str = Field(default=str(DEFAULT_DB_PATH))
    max_recent_messages: int = Field(default=10, ge=1, le=200)
    max_context_tokens: int = Field(default=4096, ge=128, le=128000)
    summary_enabled: bool = Field(default=True)
    summary_trigger_messages: int = Field(default=20, ge=2, le=500)
    summary_max_tokens: int = Field(default=800, ge=64, le=4096)
    history_page_size: int = Field(default=50, ge=1, le=500)
    default_list_limit: int = Field(default=20, ge=1, le=100)
    auto_title_max_chars: int = Field(default=60, ge=10, le=200)
    sqlite_busy_timeout_ms: int = Field(default=30000, ge=1000, le=120000)

    # Local Ollama summarization defaults (offline-first)
    ollama_url: str = Field(default="http://localhost:11434")
    summary_model: str = Field(default="qwen3:8b")
    summary_timeout_s: float = Field(default=60.0, gt=0)

    @field_validator("database_path")
    @classmethod
    def _validate_db_path(cls, value: str) -> str:
        cleaned = (value or "").strip()
        if not cleaned:
            raise ValueError("database_path must not be empty.")
        return cleaned

    @property
    def resolved_database_path(self) -> str:
        """Resolve relative paths against the project root while preserving :memory:."""
        if self.database_path == ":memory:":
            return ":memory:"
        path = Path(self.database_path)
        if path.is_absolute():
            return str(path)
        return str((PROJECT_ROOT / path).resolve())

    def safe_public_summary(self) -> Dict[str, Any]:
        """Return non-secret configuration fields for health/diagnostics."""
        return {
            "enabled": self.enabled,
            "database_path": self.database_path,
            "max_recent_messages": self.max_recent_messages,
            "max_context_tokens": self.max_context_tokens,
            "summary_enabled": self.summary_enabled,
            "summary_trigger_messages": self.summary_trigger_messages,
            "summary_max_tokens": self.summary_max_tokens,
            "history_page_size": self.history_page_size,
            "ollama_url": self.ollama_url.rstrip("/"),
            "summary_model": self.summary_model,
        }


def load_memory_settings(
    yaml_path: Optional[str | Path] = None,
    overrides: Optional[Dict[str, Any]] = None,
) -> MemorySettings:
    """Load MemorySettings from optional YAML (`memory:` section), env vars, and overrides.

    Precedence (lowest -> highest): defaults -> YAML -> env vars -> explicit overrides.
    """
    yaml_values: Dict[str, Any] = {}
    if yaml_path is not None:
        p = Path(yaml_path)
        if p.exists() and p.is_file():
            raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
            if isinstance(raw, dict):
                section = raw.get("memory", raw)
                if isinstance(section, dict):
                    yaml_values = {k: v for k, v in section.items() if v is not None}

    merged: Dict[str, Any] = dict(yaml_values)
    # Allow env vars to override YAML values for any known field
    for field_name in MemorySettings.model_fields:
        env_key = f"MEMORY_{field_name.upper()}"
        if env_key in os.environ:
            merged.pop(field_name, None)

    if overrides:
        merged.update({k: v for k, v in overrides.items() if v is not None})

    return MemorySettings(**merged)


@lru_cache(maxsize=1)
def get_cached_settings() -> MemorySettings:
    return load_memory_settings()
