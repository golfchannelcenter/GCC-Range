"""ข้อมูลตั้งต้น: 2 บริษัท 2 สาขา และบัญชี admin (รันซ้ำได้ ถ้ามีข้อมูลแล้วจะข้าม)

ชื่อบริษัท เลขผู้เสียภาษี และที่อยู่ เป็นค่าตัวอย่าง ให้แก้เป็นของจริงในหน้า admin ก่อนเปิดใช้งาน
"""
import argparse
import secrets

from sqlalchemy import select

from .db import Base, SessionLocal, engine
from .models import ROLE_ADMIN, Branch, Company, User
from .security import hash_password


def run(admin_password: str | None = None) -> str | None:
    from . import models  # noqa: F401
    Base.metadata.create_all(engine)
    db = SessionLocal()
    try:
        if db.execute(select(Company)).first():
            return None
        ri = Company(name="บริษัท (สาขารามอินทรา) — แก้ชื่อจริง", doc_prefix="RI")
        bk = Company(name="บริษัท (สาขาบางแค) — แก้ชื่อจริง", doc_prefix="BK")
        db.add_all([ri, bk])
        db.flush()
        db.add_all([Branch(company_id=ri.id, code="RAMINTRA", name="รามอินทรา"),
                    Branch(company_id=bk.id, code="BANGKHAE", name="บางแค")])
        pw = admin_password or secrets.token_urlsafe(9)
        db.add(User(username="admin", display_name="Admin", password_hash=hash_password(pw), role=ROLE_ADMIN))
        db.commit()
        return pw
    finally:
        db.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--admin-password")
    a = ap.parse_args()
    pw = run(a.admin_password)
    print("มีข้อมูลอยู่แล้ว ข้าม" if pw is None else f"สร้างข้อมูลแล้ว  admin / {pw}")
