"""API หน้าเคาน์เตอร์ (พนักงาน / ผู้จัดการ / admin) — หน่วยเงินทุกช่องเป็นสตางค์"""
import re
from datetime import datetime, time, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from .. import counter, wallet
from ..config import settings
from ..db import get_db
from ..deps import Approval, counter_branch, counter_user, resolve_approver
from ..models import (Bay, BaySession, Branch, Charge, Company, Member, Product, Sale, TaxDoc, Topup, User,
                      WalletLot)

router = APIRouter(prefix="/api/counter", tags=["counter"])


def iso(d: datetime | None) -> str | None:
    return d.isoformat() + "Z" if d else None


def today_start_utc() -> datetime:
    local = datetime.combine(datetime.now(settings.TZ).date(), time(0), tzinfo=settings.TZ)
    return local.astimezone(timezone.utc).replace(tzinfo=None)


def member_out(db: Session, m: Member) -> dict:
    return {"id": m.id, "name": m.name, "phone": m.phone, "line_linked": bool(m.line_user_id),
            "balance": wallet.balance(db, m.id)}


def doc_out(d: TaxDoc) -> dict:
    return {"doc_no": d.doc_no, "kind": d.kind, "amount": d.amount, "vat": d.vat, "company_id": d.company_id}


def shift_out(db: Session, s) -> dict | None:
    if s is None:
        return None
    return {"id": s.id, "opened_at": iso(s.opened_at), "opening_cash": s.opening_cash,
            "summary": counter.shift_summary(db, s)}


# ---------------------------------------------------------------- context

@router.get("/context")
def context(branch: Branch = Depends(counter_branch), user: User = Depends(counter_user),
            db: Session = Depends(get_db)):
    company = db.get(Company, branch.company_id)
    products = db.execute(select(Product).where(Product.branch_id == branch.id, Product.active.is_(True))
                          .order_by(Product.sort, Product.id)).scalars()
    branches = db.execute(select(Branch).where(Branch.active.is_(True)).order_by(Branch.id)).scalars() \
        if user.role == "admin" else []
    return {
        "branch": {"id": branch.id, "name": branch.name}, "company": {"id": company.id, "name": company.name},
        "user": {"id": user.id, "name": user.display_name or user.username, "role": user.role},
        "branches": [{"id": b.id, "name": b.name} for b in branches],
        "products": [{"id": p.id, "kind": p.kind, "name": p.name, "price": p.price, "minutes": p.minutes,
                      "balls": p.balls} for p in products],
        "shift": shift_out(db, counter.open_shift_of(db, user, branch)),
        "today": counter.sales_count_today(db, branch, today_start_utc()),
    }


# ---------------------------------------------------------------- members

class MemberIn(BaseModel):
    phone: str
    name: str = ""


def clean_phone(p: str) -> str:
    p = re.sub(r"\D", "", p or "")
    if p.startswith("66") and len(p) == 11:
        p = "0" + p[2:]
    if not re.fullmatch(r"0\d{8,9}", p):
        raise HTTPException(400, "เบอร์โทรไม่ถูกต้อง")
    return p


@router.get("/members")
def search_members(q: str = Query("", max_length=50), branch: Branch = Depends(counter_branch),
                   db: Session = Depends(get_db)):
    q = q.strip()
    if len(q) < 2:
        return []
    digits = re.sub(r"\D", "", q)
    cond = [Member.name.ilike(f"%{q}%")]
    if len(digits) >= 3:
        cond.append(Member.phone.like(f"%{digits}%"))
    rows = db.execute(select(Member).where(or_(*cond)).order_by(Member.id.desc()).limit(20)).scalars()
    return [member_out(db, m) for m in rows]


@router.post("/members")
def create_member(body: MemberIn, branch: Branch = Depends(counter_branch), user: User = Depends(counter_user),
                  db: Session = Depends(get_db)):
    phone = clean_phone(body.phone)
    if db.execute(select(Member).where(Member.phone == phone)).first():
        raise HTTPException(400, "เบอร์นี้เป็นสมาชิกอยู่แล้ว")
    m = Member(phone=phone, name=body.name.strip()[:150], home_branch_id=branch.id)
    db.add(m)
    db.flush()
    wallet.audit(db, user, "member_create", "member", m.id, {"phone": phone}, branch_id=branch.id)
    db.commit()
    return member_out(db, m)


@router.get("/members/{member_id}")
def member_detail(member_id: int, branch: Branch = Depends(counter_branch), db: Session = Depends(get_db)):
    m = db.get(Member, member_id)
    if m is None:
        raise HTTPException(404, "ไม่พบสมาชิก")
    topups = db.execute(select(Topup).where(Topup.member_id == m.id).order_by(Topup.id.desc()).limit(15)).scalars()
    charges = db.execute(select(Charge).where(Charge.member_id == m.id).order_by(Charge.id.desc()).limit(15)).scalars()
    names = {b.id: b.name for b in db.execute(select(Branch)).scalars()}
    lots = db.execute(select(WalletLot).where(WalletLot.member_id == m.id,
                                              (WalletLot.cash_remaining + WalletLot.bonus_remaining) > 0)
                      .order_by(WalletLot.created_at)).scalars()
    return {**member_out(db, m),
            "lots": [{"branch": names.get(l.branch_id), "cash": l.cash_remaining, "bonus": l.bonus_remaining,
                      "created_at": iso(l.created_at)} for l in lots],
            "topups": [{"id": t.id, "receipt_no": t.receipt_no, "branch": names.get(t.branch_id), "cash": t.cash,
                        "bonus": t.bonus, "method": t.method, "voided": bool(t.voided_at),
                        "created_at": iso(t.created_at)} for t in topups],
            "charges": [{"id": c.id, "branch": names.get(c.branch_id), "use": c.use, "amount": c.amount,
                         "description": c.description, "created_at": iso(c.created_at)} for c in charges]}


# ---------------------------------------------------------------- top-up

class TopupIn(BaseModel):
    member_id: int
    cash: int
    method: str
    promotion_id: int | None = None
    no_promotion: bool = False


@router.get("/promotions/preview")
def promo_preview(cash: int = Query(..., ge=1), branch: Branch = Depends(counter_branch),
                  db: Session = Depends(get_db)):
    return [{"id": p.id, "name": p.name, "bonus": wallet.compute_bonus(p, cash), "cost_bearer": p.cost_bearer}
            for p in wallet.applicable_promotions(db, branch, cash)]


@router.post("/topups")
def do_topup(body: TopupIn, branch: Branch = Depends(counter_branch), user: User = Depends(counter_user),
             db: Session = Depends(get_db)):
    shift = counter.require_shift(db, user, branch)
    m = db.get(Member, body.member_id)
    if m is None:
        raise HTTPException(404, "ไม่พบสมาชิก")
    t = wallet.topup(db, member=m, branch=branch, staff=user, cash=body.cash, method=body.method,
                     promotion_id=body.promotion_id, no_promotion=body.no_promotion,
                     shift_id=shift.id)
    db.commit()
    return {"id": t.id, "receipt_no": t.receipt_no, "cash": t.cash, "bonus": t.bonus,
            "balance": wallet.balance(db, m.id)}


@router.post("/topups/{topup_id}/void")
def void_topup(topup_id: int, body: Approval, branch: Branch = Depends(counter_branch),
               user: User = Depends(counter_user), db: Session = Depends(get_db)):
    t = db.get(Topup, topup_id)
    if t is None or t.branch_id != branch.id:
        raise HTTPException(404, "ไม่พบรายการเติมเงินในสาขานี้")
    shift = counter.require_shift(db, user, branch)
    approver = resolve_approver(db, user, body)
    wallet.void_topup(db, topup_row=t, approver=approver, reason=body.reason, shift_id=shift.id)
    db.commit()
    return {"ok": True, "balance": wallet.balance(db, t.member_id)}


# ---------------------------------------------------------------- sales

class SaleIn(BaseModel):
    product_id: int
    qty: int = 1
    pay: str
    member_id: int | None = None
    bay_id: int | None = None
    extend_session_id: int | None = None
    customer_label: str = ""


@router.post("/sales")
def do_sale(body: SaleIn, branch: Branch = Depends(counter_branch), user: User = Depends(counter_user),
            db: Session = Depends(get_db)):
    sale, sess, docs = counter.sell(db, staff=user, branch=branch, **body.model_dump())
    db.commit()
    return {"id": sale.id, "amount": sale.amount, "docs": [doc_out(d) for d in docs],
            "session": {"id": sess.id, "bay_id": sess.bay_id, "ends_at": iso(sess.ends_at)} if sess else None,
            "balance": wallet.balance(db, sale.member_id) if sale.member_id else None}


@router.get("/sales")
def list_sales(branch: Branch = Depends(counter_branch), db: Session = Depends(get_db)):
    rows = db.execute(select(Sale).where(Sale.branch_id == branch.id, Sale.created_at >= today_start_utc())
                      .order_by(Sale.id.desc()).limit(200)).scalars().all()
    members = {m.id: m for m in db.execute(select(Member).where(
        Member.id.in_({s.member_id for s in rows if s.member_id}))).scalars()} if rows else {}
    staff = {u.id: u.display_name or u.username for u in db.execute(select(User)).scalars()}
    return [{"id": s.id, "product": s.product_name, "qty": s.qty, "amount": s.amount, "pay": s.pay,
             "member": (members[s.member_id].name or members[s.member_id].phone) if s.member_id else None,
             "staff": staff.get(s.staff_id), "voided": bool(s.voided_at), "void_reason": s.void_reason,
             "created_at": iso(s.created_at)} for s in rows]


@router.post("/sales/{sale_id}/void")
def do_void_sale(sale_id: int, body: Approval, branch: Branch = Depends(counter_branch),
                 user: User = Depends(counter_user), db: Session = Depends(get_db)):
    sale = db.get(Sale, sale_id)
    if sale is None or sale.branch_id != branch.id:
        raise HTTPException(404, "ไม่พบรายการขายในสาขานี้")
    approver = resolve_approver(db, user, body)
    docs = counter.void_sale(db, staff=user, approver=approver, sale=sale, reason=body.reason)
    db.commit()
    return {"ok": True, "docs": [doc_out(d) for d in docs]}


# ---------------------------------------------------------------- bays

@router.get("/bays")
def bays(branch: Branch = Depends(counter_branch), db: Session = Depends(get_db)):
    board = counter.bay_board(db, branch)
    db.commit()  # บันทึก session ที่ปิดอัตโนมัติเพราะหมดเวลา
    return board


def _session(db: Session, branch: Branch, sid: int) -> BaySession:
    s = db.get(BaySession, sid)
    if s is None or s.branch_id != branch.id:
        raise HTTPException(404, "ไม่พบ session")
    return s


@router.post("/sessions/{sid}/end")
def session_end(sid: int, branch: Branch = Depends(counter_branch), user: User = Depends(counter_user),
                db: Session = Depends(get_db)):
    counter.end_session(db, user, _session(db, branch, sid))
    db.commit()
    return {"ok": True}


class MoveIn(BaseModel):
    to_bay_id: int
    reason: str


@router.post("/sessions/{sid}/move")
def session_move(sid: int, body: MoveIn, branch: Branch = Depends(counter_branch),
                 user: User = Depends(counter_user), db: Session = Depends(get_db)):
    counter.move_session(db, user, _session(db, branch, sid), body.to_bay_id, body.reason)
    db.commit()
    return {"ok": True}


# ---------------------------------------------------------------- shift

class OpenShiftIn(BaseModel):
    opening_cash: int = 0


class CloseShiftIn(BaseModel):
    counted_cash: int
    note: str = ""


@router.post("/shift/open")
def shift_open(body: OpenShiftIn, branch: Branch = Depends(counter_branch), user: User = Depends(counter_user),
               db: Session = Depends(get_db)):
    s = counter.open_shift(db, user, branch, body.opening_cash)
    db.commit()
    return shift_out(db, s)


@router.post("/shift/close")
def shift_close(body: CloseShiftIn, branch: Branch = Depends(counter_branch), user: User = Depends(counter_user),
                db: Session = Depends(get_db)):
    s = counter.require_shift(db, user, branch)
    counter.close_shift(db, user, s, body.counted_cash, body.note)
    db.commit()
    return {"id": s.id, "summary": s.summary, "expected_cash": s.expected_cash, "counted_cash": s.counted_cash,
            "diff": s.counted_cash - s.expected_cash}
