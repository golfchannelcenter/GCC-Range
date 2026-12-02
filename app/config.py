import os
from zoneinfo import ZoneInfo


def _db_url() -> str:
    url = os.getenv("DATABASE_URL", "sqlite:///./gcc_range.db")
    # Railway/Render ให้ค่าแบบ postgres:// หรือ postgresql:// — แปลงให้ใช้ไดรเวอร์ psycopg
    if url.startswith("postgres://"):
        url = "postgresql+psycopg://" + url[len("postgres://"):]
    elif url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


class Settings:
    DATABASE_URL: str = _db_url()
    SECRET_KEY: str = os.getenv("SECRET_KEY", "change-me-in-production")
    TOKEN_HOURS: int = int(os.getenv("TOKEN_HOURS", "12"))
    SEED_ADMIN_PASSWORD: str = os.getenv("SEED_ADMIN_PASSWORD", "")
    TZ = ZoneInfo(os.getenv("TZ_NAME", "Asia/Bangkok"))


settings = Settings()
