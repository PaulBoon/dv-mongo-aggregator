from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="DVAGG_")

    mongo_uri: str = "mongodb://localhost:27017"
    db_name: str = "json_inspect"
    coll_name: str = "docs"
    max_time_ms: int = 60_000


settings = Settings()
