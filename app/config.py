from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_name: str = "Kpoprs API"
    dbkpop_base_url: str = "https://dbkpop.com"
    dbkpop_api_base_url: str = "https://dbkpop.com/wp-json"
    # Keep upstream waits short so callers (and the Worker itself) get a clear
    # timeout error instead of hanging on a slow DBKPOP response.
    request_timeout_seconds: float = 15.0
    connect_timeout_seconds: float = 5.0
    cache_ttl_seconds: int = 900
    cache_max_entries: int = 500
    upstream_min_interval_seconds: float = 1.0
    max_page_size: int = 50
    cors_origins: str = "https://starpop-next.pages.dev,https://starpop-dwi.pages.dev"

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]


settings = Settings()
