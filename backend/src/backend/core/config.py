from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # App
    app_name: str = "Tomato Dispatch API"
    app_version: str = "0.1.0"
    environment: str = "development"
    cors_allowed_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    # Database & Redis
    database_url: str = "postgresql+asyncpg://tomato:tomato@localhost:5432/tomato"
    redis_url: str = "redis://localhost:6379/0"

    # Auth
    jwt_secret: str = "dev-change-me-in-production-tomato-secret-key-2026"
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = 1440

    # Payments Webhook
    payment_webhook_secret: str = "whsec_aiopen_r2_test"
    payment_webhook_tolerance_seconds: int = 300

    # Eval Hook
    eval_mode: bool = False

    # Dispatch & Location
    dispatch_offer_ttl_seconds: int = 30
    dispatch_radii_km: str = "3,6,12"
    dispatch_stream_name: str = "dispatch:queue"
    dispatch_consumer_group: str = "dispatch-workers"
    dispatch_requeue_delay_seconds: float = 1.5
    rider_offline_seconds: int = 60
    average_rider_speed_kmh: float = 25.0

    # Token-bucket rate limiting
    rate_limit_enabled: bool = True
    rate_limit_default_capacity: int = 120
    rate_limit_default_refill_per_sec: float = 40.0
    rate_limit_location_capacity: int = 240
    rate_limit_location_refill_per_sec: float = 80.0
    rate_limit_order_capacity: int = 60
    rate_limit_order_refill_per_sec: float = 20.0

    # Bonus: Batching & Surge
    batching_enabled: bool = True
    batching_max_detour_km: float = 2.0
    batching_pickup_proximity_km: float = 1.5
    surge_enabled: bool = True

    # M7 AI Support (Groq)
    groq_api_key: str = ""
    groq_model: str = "openai/gpt-oss-120b"
    groq_base_url: str = "https://api.groq.com/openai/v1"

    @property
    def dispatch_radii_list(self) -> list[float]:
        return [float(x.strip()) for x in self.dispatch_radii_km.split(",") if x.strip()]

    @property
    def cors_origins_list(self) -> list[str]:
        return [
            origin.strip().rstrip("/")
            for origin in self.cors_allowed_origins.split(",")
            if origin.strip()
        ]


@lru_cache
def get_settings() -> Settings:
    return Settings()
