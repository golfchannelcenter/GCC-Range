"""API หลังบ้าน: ตั้งค่า (admin / ผู้จัดการสาขา) และรายงาน (admin / บัญชี / ผู้จัดการ) — หน่วยเงินเป็นสตางค์"""
import csv
import io
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import counter, promotions, settlement, wallet
from ..config import settings
from ..db import get_db
from ..models import (ROLE_ACCOUNTANT, ROLE_ADMIN, ROLE_MANAGER, ROLE_STAFF, AuditLog, Bay, Branch, Company,
                      Product, Promotion, Sale, Shift, TaxDoc, User, utcnow)
from ..security import hash_password, require_roles
from .counter import iso

router = APIRouter(prefix="/api/admin", tags=["admin"])
admin_only = require_roles(ROLE_ADMIN)
setup_user = require_roles(ROLE_ADMIN, ROLE_MANAGER)
report_user = require_roles(ROLE_ADMIN, ROLE_ACCOUNTANT, ROLE_MANAGER)
ROLES = (ROLE_ADMIN, ROLE_MANAGER, ROLE_STAFF, ROLE_ACCOUNTANT)


def own_branch(user: User, branch_id: int | None) -> None:
    if user.role == ROLE_MANAGER and branch_id != user.branch_id:
        raise HTTPException(403, "ผู้จัดการจัดการได้เฉพาะสาขาตัวเอง")


def parse_local(s: str | None) -> datetime | None:
    """รับวันเวลาเวลาไทยจากฟอร์ม (YYYY-MM-DD หรือ YYYY-MM-DDTHH:MM) แปลงเป็น UTC"""
    if not s:
        return None
    d = datetime.fromisoformat(s)
    if d.tzinfo is None:
        d = d.replace(tzinfo=settings.TZ)
    return d.astimezone(timezone.utc).replace(tzinfo=None)


# ---------------------------------------------------------------- companies & branches

class CompanyIn(BaseModel):
    name: str
    tax_id: str = ""
    address: str = ""


@router.get("/companies")
def companies(user: User = Depends(report_user), db: Session = Depends(get_db)):
    out = []
    for c in db.execute(select(Company).order_by(Company.id)).scalars():
        out.append({"id": c.id, "name": c.name, "tax_id": c.tax_id, "address": c.address, "doc_prefix": c.doc_prefix,
                    "branches": [{"id": b.id, "code": b.code, "name": b.name, "active": b.active}
                                 for b in c.branches]})
    return out


@router.put("/companies/{cid}")
def update_company(cid: int, body: CompanyIn, user: User = Depends(admin_only), db: Session = Depends(get_db)):
    c = db.get(Company, cid)
    if c is None:
        raise HTTPException(404, "ไม่พบบริษัท")
    if not body.name.strip():
        raise HTTPException(400, "กรุณาใส่ชื่อบริษัท")
    c.name, c.tax_id, c.address = body.name.strip(), body.tax_id.strip(), body.address.strip()
    wallet.audit(db, user, "company_update", "company", c.id, body.model_dump())
    db.commit()
    return {"ok": True}


# ---------------------------------------------------------------- bays

class BaysBulkIn(BaseModel):
    branch_id: int
    first: int
    last: int
    label: str = ""


class BayIn(BaseModel):
    label: str = ""
    active: bool = True
    trackman_bay_id: str = ""


@router.get("/bays")
def list_bays(branch_id: int, user: User = Depends(setup_user), db: Session = Depends(get_db)):
    own_branch(user, branch_id)
    return [{"id": b.id, "number": b.number, "label": b.label, "active": b.active,
             "trackman_bay_id": b.trackman_bay_id}
            for b in db.execute(select(Bay).where(Bay.branch_id == branch_id).order_by(Bay.number)).scalars()]


@router.post("/bays/bulk")
def add_bays(body: BaysBulkIn, user: User = Depends(setup_user), db: Session = Depends(get_db)):
    own_branch(user, body.branch_id)
    if not (1 <= body.first <= body.last <= 500):
        raise HTTPException(400, "ช่วงเลขเบย์ไม่ถูกต้อง")
    have = set(db.execute(select(Bay.number).where(Bay.branch_id == body.branch_id)).scalars())
    n = 0
    for num in range(body.first, body.last + 1):
        if num not in have:
            db.add(Bay(branch_id=body.branch_id, number=num, label=body.label.strip()))
            n += 1
    wallet.audit(db, user, "bays_add", "branch", body.branch_id, body.model_dump())
    db.commit()
    return {"added": n}


@router.put("/bays/{bay_id}")
def update_bay(bay_id: int, body: BayIn, user: User = Depends(setup_user), db: Session = Depends(get_db)):
    b = db.get(Bay, bay_id)
    if b is None:
        raise HTTPException(404, "ไม่พบเบย์")
    own_branch(user, b.branch_id)
    b.label, b.active, b.trackman_bay_id = body.label.strip(), body.active, body.trackman_bay_id.strip()
    db.commit()
    return {"ok": True}


# ---------------------------------------------------------------- products

class ProductIn(BaseModel):
    branch_id: int
    kind: str
    name: str
    price: int
    minutes: int
    balls: int = 0
    active: bool = True
    sort: int = 0


def product_out(p: Product) -> dict:
    return {"id": p.id, "branch_id": p.branch_id, "kind": p.kind, "name": p.name, "price": p.price,
            "minutes": p.minutes, "balls": p.balls, "active": p.active, "sort": p.sort}


@router.get("/products")
def list_products(branch_id: int, user: User = Depends(setup_user), db: Session = Depends(get_db)):
    own_branch(user, branch_id)
    return [product_out(p) for p in db.execute(select(Product).where(Product.branch_id == branch_id)
                                               .order_by(Product.sort, Product.id)).scalars()]


@router.post("/products")
def create_product(body: ProductIn, user: User = Depends(setup_user), db: Session = Depends(get_db)):
    own_branch(user, body.branch_id)
    counter.validate_product(body.kind, body.price, body.minutes, body.balls)
    if not body.name.strip():
        raise HTTPException(400, "กรุณาใส่ชื่อสินค้า")
    p = Product(**{**body.model_dump(), "name": body.name.strip()})
    db.add(p)
    db.flush()
    wallet.audit(db, user, "product_create", "product", p.id, body.model_dump())
    db.commit()
    return product_out(p)


@router.put("/products/{pid}")
def update_product(pid: int, body: ProductIn, user: User = Depends(setup_user), db: Session = Depends(get_db)):
    p = db.get(Product, pid)
    if p is None:
        raise HTTPException(404, "ไม่พบสินค้า")
    own_branch(user, p.branch_id)
    if body.branch_id != p.branch_id:
        raise HTTPException(400, "ย้ายสินค้าข้ามสาขาไม่ได้ ให้สร้างใหม่")
    counter.validate_product(body.kind, body.price, body.minutes, body.balls)
    before = product_out(p)
    for k, v in body.model_dump().items():
        setattr(p, k, v.strip() if isinstance(v, str) else v)
    wallet.audit(db, user, "product_update", "product", p.id, {"before": before, "after": body.model_dump()})
    db.commit()
    return product_out(p)


# ---------------------------------------------------------------- users

class UserIn(BaseModel):
    username: str
    display_name: str = ""
    role: str
    branch_id: int | None = None
    password: str | None = None
    active: bool = True


@router.get("/users")
def list_users(user: User = Depends(admin_only), db: Session = Depends(get_db)):
    return [{"id": u.id, "username": u.username, "display_name": u.display_name, "role": u.role,
             "branch_id": u.branch_id, "active": u.active}
            for u in db.execute(select(User).order_by(User.id)).scalars()]


def _check_user(body: UserIn) -> None:
    if body.role not in ROLES:
        raise HTTPException(400, "บทบาทไม่ถูกต้อง")
    if body.role in (ROLE_STAFF, ROLE_MANAGER) and not body.branch_id:
        raise HTTPException(400, "พนักงานและผู้จัดการต้องมีสาขา")
    if body.password is not None and len(body.password) < 8:
        raise HTTPException(400, "รหัสผ่านต้องยาวอย่างน้อย 8 ตัว")


@router.post("/users")
def create_user(body: UserIn, user: User = Depends(admin_only), db: Session = Depends(get_db)):
    _check_user(body)
    if not body.password:
        raise HTTPException(400, "กรุณาตั้งรหัสผ่าน")
    name = body.username.strip().lower()
    if not name or db.execute(select(User).where(User.username == name)).first():
        raise HTTPException(400, "ชื่อผู้ใช้ซ้ำหรือว่าง")
    u = User(username=name, display_name=body.display_name.strip(), role=body.role,
             branch_id=body.branch_id if body.role in (ROLE_STAFF, ROLE_MANAGER) else None,
             password_hash=hash_password(body.password), active=body.active)
    db.add(u)
    db.flush()
    wallet.audit(db, user, "user_create", "user", u.id, {"username": name, "role": body.role})
    db.commit()
    return {"id": u.id}


@router.put("/users/{uid}")
def update_user(uid: int, body: UserIn, user: User = Depends(admin_only), db: Session = Depends(get_db)):
    u = db.get(User, uid)
    if u is None:
        raise HTTPException(404, "ไม่พบผู้ใช้")
    _check_user(body)
    if u.id == user.id and (not body.active or body.role != ROLE_ADMIN):
        raise HTTPException(400, "ปิดหรือลดสิทธิ์บัญชีตัวเองไม่ได้")
    u.display_name, u.role, u.active = body.display_name.strip(), body.role, body.active
    u.branch_id = body.branch_id if body.role in (ROLE_STAFF, ROLE_MANAGER) else None
    if body.password:
        u.password_hash = hash_password(body.password)
    wallet.audit(db, user, "user_update", "user", u.id,
                 {"role": body.role, "active": body.active, "password_reset": bool(body.password)})
    db.commit()
    return {"ok": True}


# ---------------------------------------------------------------- promotions

class PromoIn(BaseModel):
    name: str
    branch_id: int | None = None
    cost_bearer: str = "shared"
    min_topup: int = 0
    bonus_fixed: int = 0
    bonus_percent_bp: int = 0
    starts_at: str | None = None
    ends_at: str | None = None
    active: bool = True


def promo_out(db: Session, p: Promotion) -> dict:
    return {"id": p.id, "name": p.name, "branch_id": p.branch_id, "cost_bearer": p.cost_bearer,
            "min_topup": p.min_topup, "bonus_fixed": p.bonus_fixed, "bonus_percent_bp": p.bonus_percent_bp,
            "starts_at": iso(p.starts_at), "ends_at": iso(p.ends_at), "active": p.active,
            "locked": promotions.is_locked(db, p)}


@router.get("/promotions")
def list_promos(user: User = Depends(setup_user), db: Session = Depends(get_db)):
    q = select(Promotion).order_by(Promotion.id.desc())
    return [promo_out(db, p) for p in db.execute(q).scalars()
            if user.role == ROLE_ADMIN or p.branch_id in (None, user.branch_id)]


@router.post("/promotions")
def create_promo(body: PromoIn, user: User = Depends(setup_user), db: Session = Depends(get_db)):
    p = promotions.create_promotion(db, user=user, name=body.name, branch_id=body.branch_id,
                                    cost_bearer=body.cost_bearer, min_topup=body.min_topup,
                                    bonus_fixed=body.bonus_fixed, bonus_percent_bp=body.bonus_percent_bp,
                                    starts_at=parse_local(body.starts_at), ends_at=parse_local(body.ends_at))
    p.active = body.active
    db.commit()
    return promo_out(db, p)


@router.put("/promotions/{pid}")
def update_promo(pid: int, body: PromoIn, user: User = Depends(setup_user), db: Session = Depends(get_db)):
    p = db.get(Promotion, pid)
    if p is None:
        raise HTTPException(404, "ไม่พบโปรโมชั่น")
    new = {"name": body.name, "active": body.active, "ends_at": parse_local(body.ends_at),
           "branch_id": body.branch_id, "cost_bearer": body.cost_bearer, "min_topup": body.min_topup,
           "bonus_fixed": body.bonus_fixed, "bonus_percent_bp": body.bonus_percent_bp,
           "starts_at": parse_local(body.starts_at) or p.starts_at}
    changes = {k: v for k, v in new.items() if getattr(p, k) != v}
    if changes:
        promotions.update_promotion(db, user=user, promo=p, **changes)
    db.commit()
    return promo_out(db, p)


# ---------------------------------------------------------------- reports

@router.get("/reports/month")
def report_month(year: int, month: int = Query(..., ge=1, le=12), user: User = Depends(report_user),
                 db: Session = Depends(get_db)):
    start, end = settlement.month_range_utc(year, month)
    names = {c.id: c.name for c in db.execute(select(Company)).scalars()}
    bnames = {b.id: b.name for b in db.execute(select(Branch)).scalars()}
    sales = db.execute(select(Sale.branch_id, Sale.kind, Sale.pay, func.count(), func.sum(Sale.amount))
                       .where(Sale.created_at >= start, Sale.created_at < end, Sale.voided_at.is_(None))
                       .group_by(Sale.branch_id, Sale.kind, Sale.pay)).all()
    if user.role == ROLE_MANAGER:  # ผู้จัดการเห็นเฉพาะยอดขายของสาขาตัวเอง
        return {"sales": [dict(branch=bnames[b], kind=k, pay=p, count=n, amount=a) for b, k, p, n, a in sales
                          if b == user.branch_id]}
    return {
        "companies": names,
        "revenue": {names[k]: v for k, v in settlement.taxdoc_revenue(db, start, end).items()},
        "topups": {names[k]: v for k, v in settlement.topups_by_company(db, start, end).items()},
        "deferred_now": {names[k]: v for k, v in settlement.deferred_revenue(db).items()},
        "intercompany": settlement.intercompany(db, start, end),
        "sales": [dict(branch=bnames[b], kind=k, pay=p, count=n, amount=a) for b, k, p, n, a in sales],
    }


@router.get("/reports/taxdocs.csv")
def taxdocs_csv(year: int, month: int = Query(..., ge=1, le=12), company_id: int = Query(...),
                user: User = Depends(require_roles(ROLE_ADMIN, ROLE_ACCOUNTANT)), db: Session = Depends(get_db)):
    start, end = settlement.month_range_utc(year, month)
    rows = db.execute(select(TaxDoc).where(TaxDoc.company_id == company_id, TaxDoc.created_at >= start,
                                           TaxDoc.created_at < end).order_by(TaxDoc.id)).scalars()
    buf = io.StringIO()
    buf.write("﻿")  # ให้ Excel อ่านภาษาไทยถูก
    w = csv.writer(buf)
    w.writerow(["วันที่", "เลขที่", "ประเภท", "รายการ", "ยอดรวม VAT", "ฐานภาษี", "VAT"])
    for d in rows:
        local = d.created_at.replace(tzinfo=timezone.utc).astimezone(settings.TZ)
        w.writerow([local.strftime("%Y-%m-%d %H:%M"), d.doc_no, "ใบกำกับภาษี" if d.kind == "TX" else "ใบลดหนี้",
                    d.description, f"{d.amount / 100:.2f}", f"{(d.amount - d.vat) / 100:.2f}", f"{d.vat / 100:.2f}"])
    return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv; charset=utf-8",
                             headers={"Content-Disposition": f"attachment; filename=taxdocs-{company_id}-{year}{month:02d}.csv"})


@router.get("/reports/shifts")
def report_shifts(days: int = Query(7, ge=1, le=90), user: User = Depends(report_user), db: Session = Depends(get_db)):
    since = utcnow() - timedelta(days=days)
    q = select(Shift).where(Shift.opened_at >= since).order_by(Shift.id.desc())
    if user.role == ROLE_MANAGER:
        q = q.where(Shift.branch_id == user.branch_id)
    staff = {u.id: u.display_name or u.username for u in db.execute(select(User)).scalars()}
    bnames = {b.id: b.name for b in db.execute(select(Branch)).scalars()}
    out = []
    for s in db.execute(q).scalars():
        out.append({"id": s.id, "branch": bnames.get(s.branch_id), "staff": staff.get(s.staff_id),
                    "opened_at": iso(s.opened_at), "closed_at": iso(s.closed_at),
                    "expected_cash": s.expected_cash, "counted_cash": s.counted_cash,
                    "diff": (s.counted_cash - s.expected_cash) if s.closed_at else None,
                    "summary": s.summary if s.closed_at else counter.shift_summary(db, s), "note": s.note})
    return out


@router.get("/reports/audit")
def report_audit(limit: int = Query(200, le=1000), action: str = "", user: User = Depends(report_user),
                 db: Session = Depends(get_db)):
    q = select(AuditLog).order_by(AuditLog.id.desc()).limit(limit)
    if action:
        q = q.where(AuditLog.action == action)
    if user.role == ROLE_MANAGER:
        q = q.where(AuditLog.branch_id == user.branch_id)
    staff = {u.id: u.display_name or u.username for u in db.execute(select(User)).scalars()}
    return [{"id": a.id, "at": iso(a.created_at), "user": staff.get(a.user_id, "ระบบ/ลูกค้า"), "action": a.action,
             "entity": a.entity, "entity_id": a.entity_id, "detail": a.detail}
            for a in db.execute(q).scalars()]
