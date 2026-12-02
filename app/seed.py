"""ข้อมูลตั้งต้น: 2 บริษัท 2 สาขา และบัญชี admin (รันซ้ำได้ ถ้ามีข้อมูลแล้วจะข้าม)

ชื่อบริษัท เลขผู้เสียภาษี และที่อยู่ เป็นค่าตัวอย่าง ให้แก้เป็นของจริงในหน้า admin ก่อนเปิดใช้งาน
--demo: เพิ่มเบย์ สินค้า โปร และบัญชีพนักงานตัวอย่าง สำหรับลองระบบบนเครื่องเท่านั้น
"""
import argparse
import secrets
from datetime import datetime

from sqlalchemy import select

from .db import Base, SessionLocal, engine
from .models import (BEARER_SHARED, ROLE_ADMIN, ROLE_MANAGER, ROLE_STAFF, Bay, Branch, Company, Member, Product,
                     Promotion, User)
from .security import hash_password


def run(admin_password: str | None = None, demo: bool = False) -> str | None:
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
        b_ri = Branch(company_id=ri.id, code="RAMINTRA", name="รามอินทรา")
        b_bk = Branch(company_id=bk.id, code="BANGKHAE", name="บางแค")
        db.add_all([b_ri, b_bk])
        db.flush()
        pw = admin_password or secrets.token_urlsafe(9)
        db.add(User(username="admin", display_name="Admin", password_hash=hash_password(pw), role=ROLE_ADMIN))
        if demo:
            _demo(db, b_ri, b_bk)
        db.commit()
        return pw
    finally:
        db.close()


def _demo(db, b_ri: Branch, b_bk: Branch) -> None:
    for b, n in ((b_ri, 20), (b_bk, 12)):
        db.add_all(Bay(branch_id=b.id, number=i) for i in range(1, n + 1))
        db.add_all([
            Product(branch_id=b.id, kind="hour", name="1 ชั่วโมง", price=30000, minutes=60, sort=1),
            Product(branch_id=b.id, kind="tray", name="ถาด 50 ลูก", price=12000, minutes=60, balls=50, sort=2),
            Product(branch_id=b.id, kind="tray", name="ถาด 100 ลูก", price=20000, minutes=90, balls=100, sort=3),
        ])
    db.add(Promotion(name="เติม 10,000 ได้ 2,000", branch_id=None, cost_bearer=BEARER_SHARED, min_topup=1_000_000,
                     bonus_fixed=200_000, starts_at=datetime(2026, 1, 1)))
    db.add_all([
        User(username="staff_ri", display_name="พนักงานรามอินทรา", password_hash=hash_password("staff1234"),
             role=ROLE_STAFF, branch_id=b_ri.id),
        User(username="manager_ri", display_name="ผู้จัดการรามอินทรา", password_hash=hash_password("manager1234"),
             role=ROLE_MANAGER, branch_id=b_ri.id),
        User(username="staff_bk", display_name="พนักงานบางแค", password_hash=hash_password("staff1234"),
             role=ROLE_STAFF, branch_id=b_bk.id),
    ])
    db.add(Member(name="ลูกค้าทดลอง", phone="0812345678", home_branch_id=b_ri.id))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--admin-password")
    ap.add_argument("--demo", action="store_true")
    a = ap.parse_args()
    pw = run(a.admin_password, a.demo)
    print("มีข้อมูลอยู่แล้ว ข้าม" if pw is None else f"สร้างข้อมูลแล้ว  admin / {pw}")
