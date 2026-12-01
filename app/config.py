from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Optional
from pydantic_settings import BaseSettings, SettingsConfigDict


BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(BASE_DIR / ".env", BASE_DIR / ".env.local"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_vision_model: str = "gemini-4-hydrogen"

    supabase_url: str = ""
    supabase_service_role_key: str = ""

    max_upload_mb: int = 25
    allow_demo_mode: bool = True
    owner_access_code: str = ""
    local_db_path: str = str(BASE_DIR / ".data" / "quizcloud.db")

    @property
    def is_owner_locked(self) -> bool:
        return bool(self.effective_owner_access_code)

    @property
    def effective_owner_access_code(self) -> str:
        return os.environ.get("OWNER_ACCESS_CODE", "").strip() or self.owner_access_code.strip()

    @property
    def is_cloud_db(self) -> bool:
        return bool(self.supabase_url.strip() and self.supabase_service_role_key.strip())

    @property
    def is_ai_configured(self) -> bool:
        return bool(self.effective_gemini_key)

    @property
    def effective_gemini_key(self) -> str:
        return (
            os.environ.get("GEMINI_API_KEY", "").strip()
            or self.gemini_api_key.strip()
            or os.environ.get("GOOGLE_API_KEY", "").strip()
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()


def persist_gemini_api_key(api_key: str, model: Optional[str] = None) -> Settings:
    """Save GEMINI_API_KEY into .env and hot-reload settings immediately without server restart."""
    cleaned_key = api_key.strip()
    env_path = BASE_DIR / ".env"

    lines: list[str] = []
    if env_path.exists():
        lines = env_path.read_text(encoding="utf-8").splitlines()

    def _upsert(entries: list[str], key: str, value: str) -> list[str]:
        found = False
        out: list[str] = []
        for ln in entries:
            if ln.strip().startswith(f"{key}="):
                out.append(f"{key}={value}")
                found = True
            else:
                out.append(ln)
        if not found:
            out.append(f"{key}={value}")
        return out

    lines = _upsert(lines, "GEMINI_API_KEY", cleaned_key)
    if model and model.strip():
        lines = _upsert(lines, "GEMINI_MODEL", model.strip())
        os.environ["GEMINI_MODEL"] = model.strip()

    try:
        env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError:
        # On read-only serverless filesystems, still apply in runtime memory
        pass

    os.environ["GEMINI_API_KEY"] = cleaned_key
    get_settings.cache_clear()
    return get_settings()
