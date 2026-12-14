from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )

    # Application
    APP_ENV: str = "development"
    APP_DEBUG: bool = False
    APP_DOCS_ENABLED: bool = True
    APP_SECRET_KEY: str
    APP_ALLOWED_HOSTS: list[str] = ["*"]

    # Database
    DATABASE_URL: str
    POSTGRES_USER: str = "cerberdoc"
    POSTGRES_PASSWORD: str = "cerberdoc"
    POSTGRES_DB: str = "cerber_doc"
    POSTGRES_HOST: str = "db"
    POSTGRES_PORT: int = 5432

    # Redis / Celery
    REDIS_URL: str = "redis://redis:6379/0"
    CELERY_BROKER_URL: str = "redis://redis:6379/0"
    CELERY_RESULT_BACKEND: str = "redis://redis:6379/1"

    # JWT
    JWT_ALGORITHM: str = "HS256"
    JWT_ACCESS_TOKEN_EXPIRE_MINUTES: int = 60
    JWT_REFRESH_TOKEN_EXPIRE_DAYS: int = 7

    # Password reset
    PASSWORD_RESET_TOKEN_EXPIRE_MINUTES: int = 30
    # Minimum time between two reset emails for the same account
    PASSWORD_RESET_REQUEST_COOLDOWN_SECONDS: int = 60
    # Maximum number of reset emails for one account within 24 hours
    PASSWORD_RESET_MAX_PER_DAY: int = 5
    # Address of the frontend, used to build the link sent in the reset email
    FRONTEND_URL: str = "http://localhost:5173"

    # Limits of requests per client IP on the public auth endpoints (counters in Redis).
    # Behind a proxy the client IP needs FORWARDED_ALLOW_IPS, see README
    RATE_LIMIT_ENABLED: bool = True
    # Cloudflare servers (https://www.cloudflare.com/ips/). For requests that come from them
    # the client address is read from CF-Connecting-IP; empty when not behind Cloudflare
    CLOUDFLARE_IP_RANGES: list[str] = [
        "173.245.48.0/20",
        "103.21.244.0/22",
        "103.22.200.0/22",
        "103.31.4.0/22",
        "141.101.64.0/18",
        "108.162.192.0/18",
        "190.93.240.0/20",
        "188.114.96.0/20",
        "197.234.240.0/22",
        "198.41.128.0/17",
        "162.158.0.0/15",
        "104.16.0.0/13",
        "104.24.0.0/14",
        "172.64.0.0/13",
        "131.0.72.0/22",
        "2400:cb00::/32",
        "2606:4700::/32",
        "2803:f800::/32",
        "2405:b500::/32",
        "2405:8100::/32",
        "2a06:98c0::/29",
        "2c0f:f248::/32",
    ]

    # Email verification: a new account confirms its email with a link before the first
    # login. Off by default, turned on in production (docker-compose.prod.yml)
    EMAIL_VERIFICATION_REQUIRED: bool = False
    EMAIL_VERIFICATION_TOKEN_EXPIRE_HOURS: int = 24
    # Minimum time between two verification emails for the same account
    EMAIL_VERIFICATION_RESEND_COOLDOWN_SECONDS: int = 60
    # Maximum number of verification emails for one account within 24 hours,
    # the one sent at registration included
    EMAIL_VERIFICATION_MAX_PER_DAY: int = 5

    # Email (SMTP). Without SMTP_HOST no email is sent; outside production the message
    # is written to the log instead
    SMTP_HOST: str | None = None
    SMTP_PORT: int = 587
    SMTP_USERNAME: str | None = None
    SMTP_PASSWORD: str | None = None
    SMTP_USE_TLS: bool = True
    SMTP_FROM: str = "CerberDoc <no-reply@cerberdoc.com>"

    # Contact form: messages go to this address, which is never shown to users.
    # Without it the form answers 503
    CONTACT_EMAIL: str | None = None
    # Messages a day (UTC) from one IP address, and from all senders together
    CONTACT_MAX_PER_IP_PER_DAY: int = 3
    CONTACT_MAX_PER_DAY: int = 20

    # Azure AI Document Intelligence
    AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT: str
    AZURE_DOCUMENT_INTELLIGENCE_KEY: str
    # Free tier (F0) analyzes only the first 2 pages and accepts files up to 4 MB per request;
    # documents are sent in chunks of this many pages (0 disables chunking)
    AZURE_OCR_PAGES_PER_REQUEST: int = 2

    # Azure OpenAI (for legal analysis)
    AZURE_OPENAI_ENDPOINT: str | None = None
    AZURE_OPENAI_KEY: str | None = None
    # Azure OpenAI deployments a user can pick for the legal analysis. The names have to
    # match deployments that exist in the Azure OpenAI resource.
    AZURE_OPENAI_MODELS: list[str] = ["gpt-4.1"]
    AZURE_OPENAI_DEFAULT_MODEL: str = "gpt-4.1"
    AZURE_OPENAI_RULE_GENERATION_MODEL: str | None = None

    # File storage
    STORAGE_PATH: str = "/app/storage"
    MAX_UPLOAD_SIZE_MB: int = 20
    ALLOWED_EXTENSIONS: list[str] = ["pdf", "jpg", "jpeg", "png"]

    # Classifier
    CLASSIFIER_MODEL_PATH: str = "storage/classifier_model.joblib"
    CLASSIFIER_MIN_CONFIDENCE: float = 0.45

    # Logging
    LOG_LEVEL: str = "INFO"
    # Besides stdout, log records are written as JSON lines to one file per service and
    # day, read by the log viewer of the admin panel. LOG_DIR defaults to STORAGE_PATH/logs,
    # which the API and the worker share
    LOG_FILE_ENABLED: bool = True
    LOG_DIR: str | None = None
    LOG_RETENTION_DAYS: int = 7
    # Name of the process in the file name and the log viewer; detected when empty
    LOG_SERVICE_NAME: str | None = None

    # Local OCR / Redaction
    LOCAL_OCR_LANG: str = "pol+eng"
    LOCAL_OCR_DPI: int = 150
    LOCAL_OCR_MAX_PAGE_PX: int = 5000
    LOCAL_OCR_MIN_CONFIDENCE: float = 30.0
    REDACTION_BOX_PADDING_PX: int = 8
    REDACTION_TIMEOUT_SECONDS: int = 120
    REDACTION_MODELS_DIR: str = "/opt/cerberdoc/models"
    REDACTION_NER_THREADS: int = 2
    REDACTION_SECOND_OCR_ENABLED: bool = True
    REDACTION_VERIFY_ENABLED: bool = True
    # Production must not fall back to regex only when a model is missing.
    REDACTION_REQUIRE_MODELS: bool = False

    @field_validator("DATABASE_URL")
    @classmethod
    def validate_database_url(cls, v: str) -> str:
        if not v.startswith("postgresql"):
            raise ValueError("Only PostgreSQL is supported")
        return v

    @property
    def ai_analysis_available(self) -> bool:
        return bool(self.AZURE_OPENAI_ENDPOINT and self.AZURE_OPENAI_KEY)

    @property
    def ai_models(self) -> list[str]:
        """Selectable models, always including the default one, without duplicates."""
        return list(dict.fromkeys([self.AZURE_OPENAI_DEFAULT_MODEL, *self.AZURE_OPENAI_MODELS]))

    @property
    def log_dir(self) -> str:
        return self.LOG_DIR or f"{self.STORAGE_PATH.rstrip('/')}/logs"

    @property
    def max_upload_size_bytes(self) -> int:
        return self.MAX_UPLOAD_SIZE_MB * 1024 * 1024


settings = Settings()
