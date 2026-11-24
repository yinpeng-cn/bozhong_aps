from functools import lru_cache
from pathlib import Path
from urllib.parse import urlparse
from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import SecretStr, model_validator


class Settings(BaseSettings):
    _env_dir = Path(__file__).resolve().parents[2] / "env"
    model_config = SettingsConfigDict(
        env_file=(
            str(_env_dir / ".env.dev"),
            str(_env_dir / ".env.mes.local"),
            str(_env_dir / ".env.external.local"),
        ),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    environment: str = "dev"
    app_name: str = "Bozhong APS"
    app_version: str = "0.1.0"
    database_url: str = "postgresql+psycopg://ling@localhost:5432/bozhong_schema"
    database_echo: bool = False
    api_prefix: str = "/api/v1"
    secret_key: str = "bozhong-local-dev-secret-change-before-production"
    allow_origins: str = "*"
    # Optional credentials for an external read-only integration account.
    # The account is resolved to an existing active database user so normal
    # ACL checks still apply; its token is additionally restricted to the
    # schedule-result and equipment-capability read endpoints in app.security.
    external_read_enabled: bool = False
    external_read_username: str = ""
    external_read_password: SecretStr = SecretStr("")
    # Deprecated compatibility field. ERP/K3 traffic is owned by Node-RED;
    # APS keeps this value only so older env files still parse.
    erp_base_url: str = ""
    mes_base_url: str = ""
    mes_status_url: str = ""
    mes_api_token: str = ""
    integration_timeout_seconds: int = 30
    nodered_k3_trigger_url: str = "http://127.0.0.1:1880/api/k3/full-sync"
    nodered_trigger_token: str = ""
    nodered_trigger_timeout_seconds: int = 5
    nodered_mes_actual_trigger_url: str = ""  # 旧环境兼容
    mes_report_openapi_url: str = ""
    mes_report_openapi_appkey: SecretStr = SecretStr("")
    mes_report_openapi_secret: SecretStr = SecretStr("")

    @model_validator(mode="after")
    def validate_production_security(self):
        if self.environment.lower() not in {"prod", "production"}:
            return self

        if (
            len(self.secret_key) < 32
            or self.secret_key.startswith("bozhong-local")
            or self.secret_key.startswith("replace-with")
            or "<" in self.secret_key
            or ">" in self.secret_key
        ):
            raise ValueError("生产环境必须配置长度不少于 32 位的独立 SECRET_KEY")

        def validate_https_url(name: str, value: str) -> None:
            parsed = urlparse(value or "")
            host = (parsed.hostname or "").lower()
            if (
                parsed.scheme != "https"
                or not host
                or "<" in value
                or ">" in value
                or host in {"erp-host", "mes-host", "localhost", "127.0.0.1"}
                or host.endswith(".example")
                or host.endswith(".example.com")
            ):
                raise ValueError(f"生产环境 {name} 必须配置真实 HTTPS 地址，不能使用模板或本地地址")

        validate_https_url("MES_BASE_URL", self.mes_base_url)
        origins = [item.strip() for item in self.allow_origins.split(",") if item.strip()]
        if not origins or "*" in origins or any(
            urlparse(origin).scheme != "https" or not urlparse(origin).hostname
            for origin in origins
        ):
            raise ValueError("生产环境 ALLOW_ORIGINS 必须使用明确的 HTTPS 来源，不能为 *")
        if self.mes_report_openapi_url:
            validate_https_url("MES_REPORT_OPENAPI_URL", self.mes_report_openapi_url)
        if self.mes_status_url:
            validate_https_url("MES_STATUS_URL", self.mes_status_url)
        if self.integration_timeout_seconds <= 0:
            raise ValueError("生产环境 INTEGRATION_TIMEOUT_SECONDS 必须大于 0")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
