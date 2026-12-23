from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_name: str = "Kpoprs API"
    dbkpop_base_url: str = "https://dbkpop.com"
    dbkpop_api_base_url: str = "https://dbkpop.com/wp-json"
    # DBKPOP can be slow during peak periods; keep a bounded upstream timeout.
    request_timeout_seconds: float = 30.0
    cache_ttl_seconds: int = 900
    upstream_min_interval_seconds: float = 1.0
    max_page_size: int = 50

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()
