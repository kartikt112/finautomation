from pydantic_settings import BaseSettings
from pathlib import Path


class Settings(BaseSettings):
    DATABASE_URL: str = "postgresql+asyncpg://finautomation:finautomation@localhost:5432/finautomation"
    REDIS_URL: str = "redis://localhost:6379/0"
    SECRET_KEY: str = "change-me-to-a-random-string"
    UPLOAD_DIR: str = "./uploads"
    SCREENSHOTS_DIR: str = "./screenshots"
    SCHEDULE_START_HOUR: int = 9
    SCHEDULE_END_HOUR: int = 21
    DAILY_JOBS_MIN: int = 2
    DAILY_JOBS_MAX: int = 3
    CAMPAIGN_DURATION_DAYS: int = 30

    # Multilogin X API
    MLX_EMAIL: str = ""
    MLX_PASSWORD: str = ""
    MLX_BROWSER_FOLDER_ID: str = ""
    MLX_HEADLESS: bool = False  # True in production (Ubuntu VPS), False for local testing
    # Template profile manually created in the dashboard with the desired
    # Dutch residential proxy. All new profiles are cloned from this one.
    MLX_PROXY_TEMPLATE_ID: str = ""

    # Runtime
    TEST_MODE: bool = False

    class Config:
        env_file = ".env"
        extra = "ignore"  # tolerate legacy vars like MULTILOGIN_API_URL, GMAIL_TEST_*

    @property
    def sync_database_url(self) -> str:
        return self.DATABASE_URL.replace("+asyncpg", "")

    @property
    def upload_path(self) -> Path:
        path = Path(self.UPLOAD_DIR)
        path.mkdir(parents=True, exist_ok=True)
        return path

    @property
    def screenshots_path(self) -> Path:
        path = Path(self.SCREENSHOTS_DIR)
        path.mkdir(parents=True, exist_ok=True)
        return path


settings = Settings()
