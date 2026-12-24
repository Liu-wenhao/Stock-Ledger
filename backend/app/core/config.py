from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = "mysql+pymysql://stock:stockledger123@127.0.0.1:3306/stock_ledger"
    cors_origins: str = "http://localhost:9999,http://127.0.0.1:9999,http://localhost:5173,http://127.0.0.1:5173"
    auth_session_hours: int = Field(default=48, ge=1, le=168)
    auth_session_max_days: int = Field(default=14, ge=1, le=90)
    auth_cookie_secure: bool = False
    quote_cache_seconds: int = 60
    # Backward-compatible environment flag. MARKET_REFRESH_ENABLED takes
    # precedence when set; YAHOO_REFRESH_ENABLED remains supported.
    market_refresh_enabled: bool | None = None
    yahoo_refresh_enabled: bool = True
    benchmark_symbol: str = "QQQ"
    default_portfolio_id: int = 1
    default_portfolio_name: str = "我的投资组合"
    base_currency: str = "USD"
    # Shared only with the Grok Bot that is allowed to write news.
    news_ingest_token: str = ""
    research_tools_dir: str = ""
    research_ai_base_url: str = "https://zorv.cc/v1"
    research_ai_model: str = "gpt-6.1-sol"
    research_ai_api: Literal["responses", "chat_completions"] = "responses"
    research_ai_api_key: SecretStr = SecretStr("")
    research_ai_timeout_seconds: int = Field(default=90, ge=10, le=180)
    research_ai_max_output_tokens: int = Field(default=6000, ge=512, le=12000)
    tradingagents_tools_dir: str = ""
    tradingagents_timeout_seconds: int = Field(default=900, ge=60, le=1800)
    tradingagents_max_output_tokens: int = Field(default=2048, ge=512, le=4096)
    tradingagents_max_model_calls: int = Field(default=24, ge=12, le=40)
    # Held-position intraday monitor. Empty DingTalk URL keeps collection enabled
    # while notifications stay off.
    indicator_monitor_enabled: bool = True
    indicator_monitor_seconds: int = 60
    dingtalk_webhook_url: str = ""
    dingtalk_secret: str = ""
    data_monitor_enabled: bool = True
    data_monitor_seconds: int = Field(default=60, ge=30, le=600)
    data_monitor_failure_threshold: int = Field(default=3, ge=1, le=20)
    data_monitor_close_grace_minutes: int = Field(default=90, ge=0, le=360)
    # AkShare is the default A-share/HK source. US history and live quotes use YFinance.
    enable_eastmoney_patch: bool = False
    max_workers: int = 4
    longbridge_oauth_client_id: str = ""
    longbridge_oauth_token_cache_b64: str = ""
    longbridge_app_key: str = ""
    longbridge_app_secret: str = ""
    longbridge_access_token: str = ""
    longbridge_connection_cooldown_seconds: int = 15
    longbridge_http_url: str = ""
    longbridge_quote_ws_url: str = ""
    longbridge_trade_ws_url: str = ""
    longbridge_region: str = ""
    # Optional Tonghuashun Financial-API (fuyao.aicubes.cn). CN quote/bar gap fill only.
    hithink_finance_api_key: SecretStr = SecretStr("")
    hithink_finance_base_url: str = "https://fuyao.aicubes.cn"
    hithink_finance_cooldown_seconds: int = Field(default=15, ge=1, le=600)
    # Morning cross-market report. OpenAI-compatible chat API. Empty key does not call out.
    report_ai_base_url: str = "https://nikoapi.xyz/v1"
    report_ai_model: str = "gpt-6.3-astra"
    report_ai_api_key: SecretStr = SecretStr("")
    report_ai_timeout_seconds: int = Field(default=180, ge=30, le=300)

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def quote_refresh_enabled(self) -> bool:
        if self.market_refresh_enabled is not None:
            return self.market_refresh_enabled
        return self.yahoo_refresh_enabled


@lru_cache
def get_settings() -> Settings:
    return Settings()
