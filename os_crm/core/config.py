import os
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_env: str
    database_url: str = Field(validation_alias="CRM_DATABASE_URL")
    upload_dir: Path = Field(default=Path("/app/uploads"), validation_alias="CRM_UPLOAD_DIR")

    # Document management: company branding snapshot defaults, delivery providers, webhooks
    company_name: str = Field(default="LETS Enterprise", validation_alias="CRM_COMPANY_NAME")
    company_address: str = Field(default="", validation_alias="CRM_COMPANY_ADDRESS")
    company_tax_id: str = Field(default="", validation_alias="CRM_COMPANY_TAX_ID")
    company_email: str = Field(default="sales@example.com", validation_alias="CRM_COMPANY_EMAIL")
    company_phone: str = Field(default="", validation_alias="CRM_COMPANY_PHONE")

    email_provider: str = Field(default="noop", validation_alias="CRM_EMAIL_PROVIDER")
    email_from: str = Field(default="no-reply@example.com", validation_alias="CRM_EMAIL_FROM")
    resend_api_key: str | None = Field(default=None, validation_alias="RESEND_API_KEY")

    whatsapp_provider: str = Field(default="noop", validation_alias="CRM_WHATSAPP_PROVIDER")
    whatsapp_api_url: str | None = Field(default=None, validation_alias="CRM_WHATSAPP_API_URL")
    whatsapp_access_token: str | None = Field(
        default=None, validation_alias="CRM_WHATSAPP_ACCESS_TOKEN"
    )
    whatsapp_phone_number_id: str | None = Field(
        default=None, validation_alias="CRM_WHATSAPP_PHONE_NUMBER_ID"
    )

    webhook_secret: str | None = Field(default=None, validation_alias="CRM_WEBHOOK_SECRET")
    outbox_webhook_urls: str = Field(default="", validation_alias="CRM_OUTBOX_WEBHOOK_URLS")
    allow_partial_invoicing: bool = Field(
        default=False, validation_alias="CRM_ALLOW_PARTIAL_INVOICING"
    )
    enable_background_workers: bool = Field(
        default=False, validation_alias="CRM_ENABLE_BACKGROUND_WORKERS"
    )
    worker_poll_seconds: int = Field(
        default=60, ge=5, validation_alias="CRM_WORKER_POLL_SECONDS"
    )
    followup_due_soon_hours: int = Field(
        default=24, ge=1, validation_alias="CRM_FOLLOWUP_DUE_SOON_HOURS"
    )
    followup_escalation_hours: int = Field(
        default=48, ge=1, validation_alias="CRM_FOLLOWUP_ESCALATION_HOURS"
    )
    enforce_customer_pii_masking: bool = Field(
        default=False, validation_alias="CRM_ENFORCE_CUSTOMER_PII_MASKING"
    )

    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        extra="ignore",
        validate_default=True,
        hide_input_in_errors=True,
    )

    @field_validator("app_env")
    @classmethod
    def validate_app_env(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized not in {"development", "test", "production"}:
            raise ValueError("APP_ENV must be development, test, or production.")
        return normalized

    @field_validator("database_url", mode="before")
    @classmethod
    def validate_crm_database_url(cls, value: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("CRM_DATABASE_URL must be configured; no fallback database is used.")
        value = value.strip()
        if os.getenv("APP_ENV", "").strip().lower() == "production" and value.startswith("sqlite"):
            raise ValueError("Production requires a configured remote database, not SQLite.")
        if value.startswith("postgres://"):
            return value.replace("postgres://", "postgresql+asyncpg://", 1)
        if value.startswith("postgresql://"):
            return value.replace("postgresql://", "postgresql+asyncpg://", 1)
        if value.startswith("sqlite://") and not value.startswith("sqlite+aiosqlite://"):
            return "sqlite+aiosqlite://" + value[len("sqlite://") :]
        return value


settings = Settings()
