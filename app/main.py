from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from .config import settings
from .db import Base, engine
from .routers import admin, auth, counter
from .wallet import WalletError

STATIC = Path(__file__).resolve().parent.parent / "static"

app = FastAPI(title="GCC Range System", version="0.2.0")
app.include_router(auth.router)
app.include_router(counter.router)
app.include_router(admin.router)


@app.exception_handler(WalletError)
async def _wallet_error(request: Request, exc: WalletError):
    # ไม่ได้ commit อะไร เซสชันฐานข้อมูลถูกปิดและย้อนกลับเอง
    return JSONResponse(status_code=400, content={"detail": str(exc)})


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


@app.get("/", include_in_schema=False)
def root():
    return RedirectResponse("/counter")


@app.get("/counter", include_in_schema=False)
def counter_page():
    return FileResponse(STATIC / "counter" / "index.html")


@app.get("/admin", include_in_schema=False)
def admin_page():
    return FileResponse(STATIC / "admin" / "index.html")


app.mount("/static", StaticFiles(directory=STATIC), name="static")
