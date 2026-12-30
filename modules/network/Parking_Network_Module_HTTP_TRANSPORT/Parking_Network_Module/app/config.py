from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()


@dataclass(frozen=True)
class Settings:
    app_env: str = os.getenv("APP_ENV", "development").strip().lower()
    database_url: str = os.getenv(
        "DATABASE_URL", "sqlite:///./runtime_data/network/network.db"
    )
    admin_token: str = os.getenv("NETWORK_ADMIN_TOKEN", "dev-admin-token-change-me")
    cursor_signing_key: str = os.getenv(
        "NETWORK_CURSOR_SIGNING_KEY", "dev-cursor-signing-key-change-me"
    )
    encryption_key: str = os.getenv("NETWORK_ENCRYPTION_KEY", "").strip()
    max_discovery_radius_km: float = float(os.getenv("MAX_DISCOVERY_RADIUS_KM", "25"))
    max_candidates_per_search: int = int(os.getenv("MAX_CANDIDATES_PER_SEARCH", "200"))
    max_page_size: int = int(os.getenv("MAX_PAGE_SIZE", "50"))
    max_pms_concurrency: int = int(os.getenv("MAX_PMS_CONCURRENCY", "20"))
    pms_request_timeout_seconds: float = float(
        os.getenv("PMS_REQUEST_TIMEOUT_SECONDS", "0.8")
    )
    discovery_deadline_seconds: float = float(
        os.getenv("DISCOVERY_DEADLINE_SECONDS", "3.0")
    )
    availability_fresh_seconds: int = int(os.getenv("AVAILABILITY_FRESH_SECONDS", "30"))
    availability_unknown_seconds: int = int(os.getenv("AVAILABILITY_UNKNOWN_SECONDS", "60"))
    search_context_ttl_seconds: int = int(os.getenv("SEARCH_CONTEXT_TTL_SECONDS", "300"))
    api_rate_limit_per_minute: int = int(os.getenv("API_RATE_LIMIT_PER_MINUTE", "120"))
    discovery_rate_limit_per_minute: int = int(os.getenv("DISCOVERY_RATE_LIMIT_PER_MINUTE", "30"))
    ip_rate_limit_per_minute: int = int(os.getenv("IP_RATE_LIMIT_PER_MINUTE", "240"))
    pms_adapter_mode: str = os.getenv("PMS_ADAPTER_MODE", "mock").strip().lower()
    pms_allow_insecure_http: bool = os.getenv("PMS_ALLOW_INSECURE_HTTP", "false").strip().lower() in {"1", "true", "yes", "on"}
    pms_allow_local_destinations: bool = os.getenv("PMS_ALLOW_LOCAL_DESTINATIONS", "true").strip().lower() in {"1", "true", "yes", "on"}
    pms_timestamp_skew_seconds: int = int(os.getenv("PMS_TIMESTAMP_SKEW_SECONDS", "60"))

    def validate(self) -> None:
        if self.app_env == "production":
            if self.admin_token == "dev-admin-token-change-me":
                raise RuntimeError("NETWORK_ADMIN_TOKEN must be changed in production")
            if self.cursor_signing_key == "dev-cursor-signing-key-change-me":
                raise RuntimeError("NETWORK_CURSOR_SIGNING_KEY must be changed in production")
            if not self.encryption_key:
                raise RuntimeError("NETWORK_ENCRYPTION_KEY is required in production")
        if self.max_discovery_radius_km <= 0:
            raise RuntimeError("MAX_DISCOVERY_RADIUS_KM must be positive")
        if self.max_candidates_per_search < 1 or self.max_page_size < 1:
            raise RuntimeError("Candidate and page-size limits must be positive")
        if self.max_pms_concurrency < 1:
            raise RuntimeError("MAX_PMS_CONCURRENCY must be positive")
        if min(self.api_rate_limit_per_minute, self.discovery_rate_limit_per_minute, self.ip_rate_limit_per_minute) < 1:
            raise RuntimeError("Rate limits must be positive")
        if self.pms_request_timeout_seconds <= 0 or self.discovery_deadline_seconds <= 0:
            raise RuntimeError("PMS and discovery deadlines must be positive")
        if self.pms_adapter_mode not in {"mock", "http"}:
            raise RuntimeError("PMS_ADAPTER_MODE must be 'mock' or 'http'")
        if self.pms_timestamp_skew_seconds < 1:
            raise RuntimeError("PMS_TIMESTAMP_SKEW_SECONDS must be positive")
        if self.app_env in {"production", "prod"} and self.pms_adapter_mode != "http":
            raise RuntimeError("Production Network mode requires PMS_ADAPTER_MODE=http")
        if self.app_env in {"production", "prod"} and self.pms_allow_insecure_http:
            raise RuntimeError("PMS_ALLOW_INSECURE_HTTP must be false in production")


settings = Settings()
settings.validate()


def runtime_path(relative: str) -> Path:
    path = Path(relative)
    if not path.is_absolute():
        path = Path.cwd() / path
    path.parent.mkdir(parents=True, exist_ok=True)
    return path
