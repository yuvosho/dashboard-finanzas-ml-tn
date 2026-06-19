from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")

    # Database
    database_url: str = "sqlite+aiosqlite:///./dev.db"
    sync_database_url: str = "sqlite:///./dev.db"
    db_echo: bool = False

    # MercadoLibre
    ml_client_id: str = ""
    ml_client_secret: str = ""
    ml_redirect_uri: str = ""
    ml_access_token: str = ""
    ml_refresh_token: str = ""
    ml_seller_id: str = ""
    ml_base_url: str = "https://api.mercadolibre.com"

    # Auth
    admin_username: str = ""
    admin_password: str = ""
    secret_key: str = "valsho-default-secret-change-in-production"

    # CORS — en produccion poner la URL de Railway, ej: https://mi-app.up.railway.app
    allowed_origins: str = "*"

    # TiendaNube
    tn_client_id: str = ""
    tn_client_secret: str = ""
    tn_access_token: str = ""
    tn_store_id: str = ""
    tn_base_url: str = "https://api.tiendanube.com/v1"

    # App
    environment: str = "development"
    # Scheduler/pollers ML+TN. Default True (prod). La demo local lo apaga
    # (ENABLE_SCHEDULER=false) para no pegarle a las APIs reales ni ensuciar logs.
    enable_scheduler: bool = True


@lru_cache
def get_settings() -> Settings:
    return Settings()
