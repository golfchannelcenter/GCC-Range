from fastapi import FastAPI

from .config import settings
from .db import Base, engine

app = FastAPI(title="GCC Range System", version="0.1.0")


@app.on_event("startup")
def _startup():
    if settings.SECRET_KEY == "change-me-in-production" and not settings.DATABASE_URL.startswith("sqlite"):
        raise RuntimeError("ตั้งค่า SECRET_KEY ก่อนใช้งานจริง (ดู .env.example)")
    from . import models  # noqa: F401  ให้ SQLAlchemy รู้จักทุกตาราง
    Base.metadata.create_all(engine)
    if settings.SEED_ADMIN_PASSWORD:
        from . import seed
        seed.run(settings.SEED_ADMIN_PASSWORD)


@app.get("/health")
def health():
    return {"ok": True}
