from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str
    user_agent: str = ""
    rone_url: str = "https://arena.fastapicloud.dev/api/heroes/rank"
    mlbbdex_url: str = "https://mlbbdex.com/api/v1/heroes"
    patches_url: str = "https://mlbbdex.com/api/v1/patches"
    request_interval: float = Field(default=2, ge=2)
    pick_total: float = Field(default=100, ge=0, le=1000)
    pick_tolerance: float = Field(default=5, ge=0)
    ban_tolerance: float = Field(default=100, ge=0)

    def db_url(self) -> str:
        if self.database_url.startswith(("postgres://", "postgresql://")):
            return "postgresql+psycopg://" + self.database_url.split("://", 1)[1]
        return self.database_url
