
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


INSECURE_JWT_SECRETS = {
    "dev-only-insecure-secret-change-me",
    "change-me-to-a-long-random-string",
}
MIN_JWT_SECRET_LENGTH = 32


class Settings(BaseSettings):
    APP_NAME: str = "Razorpay Payment Recovery Brain"
    APP_ENV: str = "development"

    DATABASE_URL: str
    JWT_SECRET: str
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60

    RAZORPAY_KEY_ID: str = ""
    RAZORPAY_KEY_SECRET: str = ""
    RAZORPAY_WEBHOOK_SECRET: str = ""

    ANTHROPIC_API_KEY: str = ""

    CORS_ORIGINS: str = "http://localhost:3000"

    model_config = SettingsConfigDict(
        env_file="../.env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @property
    def jwt_secret_is_insecure(self) -> bool:
        return (
            self.JWT_SECRET in INSECURE_JWT_SECRETS
            or len(self.JWT_SECRET) < MIN_JWT_SECRET_LENGTH
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
