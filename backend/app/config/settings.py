from functools import lru_cache
from pathlib import Path
from urllib.parse import urlparse
from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import model_validator


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(Path(__file__).resolve().parents[2] / "env/.env.dev"),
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
    # MES 报工同步同样由 Node-RED 触发；APS 只接收并计算已同步的执行事实。
    nodered_mes_actual_trigger_url: str = "http://127.0.0.1:1880/api/mes/actual-sync"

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
        if self.mes_status_url:
            validate_https_url("MES_STATUS_URL", self.mes_status_url)
        if self.integration_timeout_seconds <= 0:
            raise ValueError("生产环境 INTEGRATION_TIMEOUT_SECONDS 必须大于 0")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
