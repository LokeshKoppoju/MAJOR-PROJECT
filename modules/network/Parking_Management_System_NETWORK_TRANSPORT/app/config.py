from __future__ import annotations

import os
from dataclasses import dataclass
from dotenv import load_dotenv

load_dotenv()


def _bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    app_name: str = os.getenv("APP_NAME", "Parking Management Service")
    app_env: str = os.getenv("APP_ENV", "development").strip().lower()
    database_url: str = os.getenv("DATABASE_URL", "sqlite:///./runtime_data/parking/parking.db")
    jwt_secret: str = os.getenv("JWT_SECRET", "dev-only-change-me-to-a-random-32-byte-secret")
    jwt_issuer: str = os.getenv("JWT_ISSUER", "parking-platform")
    jwt_ttl_minutes: int = int(os.getenv("JWT_TTL_MINUTES", "60"))
    enable_dev_auth: bool = _bool("ENABLE_DEV_AUTH", True)
    device_api_token: str = os.getenv("DEVICE_API_TOKEN", "dev-device-token-change-me")
    free_extension_max_minutes: int = int(os.getenv("PARKFLOW_FREE_EXTENSION_MAX_MINUTES", "0"))
    hold_minutes: int = int(os.getenv("HOLD_MINUTES", "5"))
    early_entry_minutes: int = int(os.getenv("EARLY_ENTRY_MINUTES", "15"))
    entry_window_minutes: int = int(os.getenv("ENTRY_WINDOW_MINUTES", "30"))
    worker_interval_seconds: int = int(os.getenv("WORKER_INTERVAL_SECONDS", "10"))
    timezone: str = os.getenv("FACILITY_TIMEZONE", "Asia/Kolkata")
    facility_id: str = os.getenv("FACILITY_ID", "parking-local")
    facility_name: str = os.getenv("FACILITY_NAME", "Demo Parking Facility")
    facility_address: str = os.getenv("FACILITY_ADDRESS", "Hyderabad, Telangana, India")
    facility_latitude: float = float(os.getenv("FACILITY_LATITUDE", "17.3850"))
    facility_longitude: float = float(os.getenv("FACILITY_LONGITUDE", "78.4867"))
    base_price_per_hour: float = float(os.getenv("BASE_PRICE_PER_HOUR", "40"))
    buffer_minutes_le_30: int = int(os.getenv("BUFFER_MINUTES_LE_30", "7"))
    buffer_minutes_31_to_60: int = int(os.getenv("BUFFER_MINUTES_31_TO_60", "10"))
    buffer_minutes_over_60: int = int(os.getenv("BUFFER_MINUTES_OVER_60", "15"))
    enable_sandbox_refunds: bool = _bool("PARKFLOW_SANDBOX_REFUNDS", False)
    payment_mode: str = os.getenv("PAYMENT_MODE", "mock").strip().lower()
    payment_mock_result: str = os.getenv("PAYMENT_MOCK_RESULT", "success").strip().lower()
    razorpay_key_id: str = os.getenv("RAZORPAY_KEY_ID", "").strip()
    razorpay_key_secret: str = os.getenv("RAZORPAY_KEY_SECRET", "").strip()
    razorpay_webhook_secret: str = os.getenv("RAZORPAY_WEBHOOK_SECRET", "").strip()
    razorpay_callback_url: str = os.getenv("RAZORPAY_CALLBACK_URL", "").strip()
    razorpay_timeout_seconds: float = float(os.getenv("RAZORPAY_TIMEOUT_SECONDS", "12"))
    barrier_mock_result: str = os.getenv("BARRIER_MOCK_RESULT", "success").strip().lower()
    barrier_controller_url: str = os.getenv("BARRIER_CONTROLLER_URL", "").strip().rstrip("/")
    barrier_controller_token: str = os.getenv("BARRIER_CONTROLLER_TOKEN", "").strip()
    barrier_timeout_seconds: float = float(os.getenv("BARRIER_TIMEOUT_SECONDS", "4"))
    enable_background_worker: bool = _bool("ENABLE_BACKGROUND_WORKER", True)
    network_credential_id: str = os.getenv("NETWORK_CREDENTIAL_ID", "dev-network")
    network_credential_secret: str = os.getenv("NETWORK_CREDENTIAL_SECRET", "dev-network-secret-change-me-32-bytes")
    network_previous_credential_id: str = os.getenv("NETWORK_PREVIOUS_CREDENTIAL_ID", "").strip()
    network_previous_credential_secret: str = os.getenv("NETWORK_PREVIOUS_CREDENTIAL_SECRET", "").strip()
    network_request_ttl_seconds: int = int(os.getenv("NETWORK_REQUEST_TTL_SECONDS", "60"))
    network_facility_ref: str = os.getenv("NETWORK_FACILITY_REF", "").strip()

    def validate(self) -> None:
        if not 0 <= self.free_extension_max_minutes <= 120:
            raise RuntimeError("PARKFLOW_FREE_EXTENSION_MAX_MINUTES must be between 0 and 120")
        if self.hold_minutes != 5:
            # The hold duration was frozen as 5 minutes in the requirements.
            raise RuntimeError("HOLD_MINUTES is fixed at 5 by the frozen requirements")
        if self.jwt_ttl_minutes < 1 or self.worker_interval_seconds < 1:
            raise RuntimeError("JWT_TTL_MINUTES and WORKER_INTERVAL_SECONDS must be positive")
        if self.early_entry_minutes < 0 or self.entry_window_minutes < 1:
            raise RuntimeError("EARLY_ENTRY_MINUTES must be >= 0 and ENTRY_WINDOW_MINUTES must be positive")
        if self.base_price_per_hour < 0 or self.barrier_timeout_seconds <= 0:
            raise RuntimeError("Base price cannot be negative and barrier timeout must be positive")
        if any(value < 0 or value > 120 for value in (
            self.buffer_minutes_le_30, self.buffer_minutes_31_to_60, self.buffer_minutes_over_60
        )):
            raise RuntimeError("Buffer settings must be between 0 and 120 minutes")
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
        try:
            ZoneInfo(self.timezone)
        except ZoneInfoNotFoundError as exc:
            raise RuntimeError(f"FACILITY_TIMEZONE is not a recognized IANA timezone: {self.timezone}") from exc
        local_environments = {"dev", "development", "local", "test", "testing"}
        if self.app_env not in local_environments:
            if self.enable_sandbox_refunds:
                raise RuntimeError("Sandbox refunds are disabled outside development/test")
            if self.enable_dev_auth:
                raise RuntimeError("ENABLE_DEV_AUTH must be false outside local/test environments")
            if len(self.jwt_secret) < 32 or self.jwt_secret.startswith("dev-only"):
                raise RuntimeError("Non-local environments require a strong non-default JWT_SECRET")
            if len(self.device_api_token) < 32 or self.device_api_token.startswith("dev-device-token"):
                raise RuntimeError("Non-local environments require a strong non-default DEVICE_API_TOKEN")
        if self.barrier_controller_url and len(self.barrier_controller_token) < 32:
            raise RuntimeError("Configured BARRIER_CONTROLLER_URL requires a strong BARRIER_CONTROLLER_TOKEN")
        if self.payment_mode not in {"mock", "razorpay"}:
            raise RuntimeError("PAYMENT_MODE must be 'mock' or 'razorpay'")
        if self.razorpay_timeout_seconds <= 0 or self.razorpay_timeout_seconds > 60:
            raise RuntimeError("RAZORPAY_TIMEOUT_SECONDS must be between 0 and 60")
        if self.payment_mode == "razorpay":
            if not self.razorpay_key_id or not self.razorpay_key_secret:
                raise RuntimeError("PAYMENT_MODE=razorpay requires RAZORPAY_KEY_ID and RAZORPAY_KEY_SECRET")
            if len(self.razorpay_webhook_secret) < 16:
                raise RuntimeError("PAYMENT_MODE=razorpay requires a webhook secret of at least 16 characters")
            if not self.razorpay_callback_url.startswith("https://"):
                raise RuntimeError("PAYMENT_MODE=razorpay requires an HTTPS RAZORPAY_CALLBACK_URL")
        if self.payment_mock_result not in {"success", "failure"}:
            raise RuntimeError("PAYMENT_MOCK_RESULT must be 'success' or 'failure'")
        if self.barrier_mock_result not in {"success", "failure"}:
            raise RuntimeError("BARRIER_MOCK_RESULT must be 'success' or 'failure'")
        if self.network_request_ttl_seconds < 1 or self.network_request_ttl_seconds > 300:
            raise RuntimeError("NETWORK_REQUEST_TTL_SECONDS must be between 1 and 300")
        if self.app_env not in {"test", "testing"} and len(self.network_credential_secret) < 32:
            raise RuntimeError("NETWORK_CREDENTIAL_SECRET must be at least 32 characters")
        if self.network_previous_credential_id and len(self.network_previous_credential_secret) < 32:
            raise RuntimeError("NETWORK_PREVIOUS_CREDENTIAL_SECRET must be at least 32 characters when previous credential is configured")
        if self.app_env in {"prod", "production"}:
            if self.enable_dev_auth:
                raise RuntimeError("ENABLE_DEV_AUTH must be false in production")
            if len(self.jwt_secret) < 32 or self.jwt_secret.startswith("dev-only"):
                raise RuntimeError("Production requires JWT_SECRET with at least 32 non-default characters")
            if not self.barrier_controller_url or len(self.barrier_controller_token) < 32:
                raise RuntimeError("Production requires BARRIER_CONTROLLER_URL and a strong BARRIER_CONTROLLER_TOKEN; simulated barrier mode is prohibited")
            if self.payment_mode != "razorpay":
                raise RuntimeError("Production requires PAYMENT_MODE=razorpay; mock payments are not allowed")
            if self.barrier_controller_url == "" or len(self.barrier_controller_token) < 32:
                raise RuntimeError("Production requires a real authenticated barrier-controller bridge")


settings = Settings()
settings.validate()
