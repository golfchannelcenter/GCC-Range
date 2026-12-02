"""งานหน้าเคาน์เตอร์: กะ, ขาย, session เบย์, เอกสารภาษี (scope ข้อ 7, 8, 10, 11)

ทุกฟังก์ชัน flush แต่ไม่ commit ผู้เรียก (router) เป็นคน commit / rollback
"""
from collections import defaultdict
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import wallet
from .models import (
    KIND_HOUR, PRODUCT_KINDS, SALE_PAYS, USE_GOLF, Allocation, Bay, BaySession, Branch, Charge, Member, Product, Sale,
    Shift, TaxDoc, Topup, User, utcnow,
)
from .wallet import WalletError, audit

VAT_RATE_X100 = 7


def vat_of(amount_incl: int) -> int:
    """VAT ที่รวมอยู่ในยอด (ปัดครึ่งขึ้น) — รองรับยอดติดลบสำหรับใบลดหนี้"""
    sign = -1 if amount_incl < 0 else 1
    a = abs(amount_incl)
    return sign * ((a * VAT_RATE_X100 * 2 + (100 + VAT_RATE_X100)) // (2 * (100 + VAT_RATE_X100)))


# ---------------------------------------------------------------- shifts

def open_shift_of(db: Session, staff: User, branch: Branch) -> Shift | None:
    return db.execute(select(Shift).where(Shift.staff_id == staff.id, Shift.branch_id == branch.id,
                                          Shift.closed_at.is_(None))).scalar_one_or_none()


def require_shift(db: Session, staff: User, branch: Branch) -> Shift:
    s = open_shift_of(db, staff, branch)
    if s is None:
        raise WalletError("กรุณาเปิดกะก่อนทำรายการ")
    return s


def open_shift(db: Session, staff: User, branch: Branch, opening_cash: int) -> Shift:
    if open_shift_of(db, staff, branch):
        raise WalletError("มีกะที่เปิดอยู่แล้ว")
    if opening_cash < 0:
        raise WalletError("เงินทอนตั้งต้นไม่ถูกต้อง")
    s = Shift(branch_id=branch.id, staff_id=staff.id, opening_cash=opening_cash)
    db.add(s)
    db.flush()
    audit(db, staff, "shift_open", "shift", s.id, {"opening_cash": opening_cash}, branch_id=branch.id)
    return s


def shift_summary(db: Session, shift: Shift) -> dict:
    """สรุปยอดของกะ แยกช่องทางรับเงิน และคำนวณเงินสดที่ควรมีในลิ้นชัก"""
    by_method: dict[str, int] = defaultdict(int)
    topup_total = topup_bonus = 0
    for t in db.execute(select(Topup).where(Topup.shift_id == shift.id, Topup.voided_at.is_(None))).scalars():
        by_method[t.method] += t.cash
        topup_total += t.cash
        topup_bonus += t.bonus
    sale_total = wallet_sales = 0
    for s in db.execute(select(Sale).where(Sale.shift_id == shift.id, Sale.voided_at.is_(None))).scalars():
        if s.pay == "wallet":
            wallet_sales += s.amount
        else:
            by_method[s.pay] += s.amount
            sale_total += s.amount
    refunds: dict[str, int] = defaultdict(int)
    for t in db.execute(select(Topup).where(Topup.void_shift_id == shift.id)).scalars():
        refunds[t.method] += t.cash
    for s in db.execute(select(Sale).where(Sale.void_shift_id == shift.id, Sale.pay != "wallet")).scalars():
        refunds[s.pay] += s.amount
    # รายการที่ยกเลิกในกะเดียวกับที่ขาย ไม่ถูกนับในยอดรับแล้ว จึงไม่ต้องหักคืนซ้ำ
    for t in db.execute(select(Topup).where(Topup.void_shift_id == shift.id, Topup.shift_id == shift.id)).scalars():
        refunds[t.method] -= t.cash
    for s in db.execute(select(Sale).where(Sale.void_shift_id == shift.id, Sale.shift_id == shift.id,
                                           Sale.pay != "wallet")).scalars():
        refunds[s.pay] -= s.amount
    expected_cash = shift.opening_cash + by_method.get("cash", 0) - refunds.get("cash", 0)
    return {"received_by_method": dict(by_method), "refunds_by_method": {k: v for k, v in refunds.items() if v},
            "topup_cash": topup_total, "topup_bonus": topup_bonus, "direct_sales": sale_total,
            "wallet_sales": wallet_sales, "opening_cash": shift.opening_cash, "expected_cash": expected_cash}


def close_shift(db: Session, staff: User, shift: Shift, counted_cash: int, note: str = "") -> Shift:
    if shift.closed_at:
        raise WalletError("กะนี้ปิดไปแล้ว")
    if shift.staff_id != staff.id:
        raise WalletError("ปิดได้เฉพาะกะของตัวเอง")
    summ = shift_summary(db, shift)
    shift.summary = summ
    shift.expected_cash = summ["expected_cash"]
    shift.counted_cash = counted_cash
    shift.note = note
    shift.closed_at = utcnow()
    audit(db, staff, "shift_close", "shift", shift.id,
          {"expected": shift.expected_cash, "counted": counted_cash, "diff": counted_cash - shift.expected_cash},
          branch_id=shift.branch_id)
    db.flush()
    return shift


# ---------------------------------------------------------------- tax docs

def _taxdoc(db, company_id, kind, amount, **kw) -> TaxDoc:
    d = TaxDoc(company_id=company_id, doc_no=wallet.next_doc_no(db, company_id, kind), kind=kind, amount=amount,
               vat=vat_of(amount), **kw)
    db.add(d)
    return d


def docs_for_charge(db: Session, c: Charge, sale_id: int | None = None, description: str = "") -> list[TaxDoc]:
    """ออกใบกำกับภาษี (หรือใบลดหนี้ถ้าเป็นรายการคืน) ในนามบริษัทเจ้าของก้อน แยกต่อบริษัท"""
    per: dict[int, int] = defaultdict(int)
    for a in db.execute(select(Allocation).where(Allocation.charge_id == c.id)).scalars():
        per[a.issuer_company_id] += a.revenue
    out = []
    for cid, amount in sorted(per.items()):
        if amount:
            out.append(_taxdoc(db, cid, "TX" if amount > 0 else "CN", amount, member_id=c.member_id,
                               charge_id=c.id, sale_id=sale_id, description=description or c.description))
    db.flush()
    return out


# ---------------------------------------------------------------- bays & sessions

def active_session_on(db: Session, bay_id: int) -> BaySession | None:
    return db.execute(select(BaySession).where(BaySession.bay_id == bay_id, BaySession.ended_at.is_(None))
                      ).scalar_one_or_none()


def _usable_bay(db: Session, branch: Branch, bay_id: int) -> Bay:
    bay = db.get(Bay, bay_id)
    if bay is None or bay.branch_id != branch.id:
        raise WalletError("ไม่พบเบย์ในสาขานี้")
    if not bay.active:
        raise WalletError(f"เบย์ {bay.number} ปิดอยู่")
    if active_session_on(db, bay.id):
        raise WalletError(f"เบย์ {bay.number} มีลูกค้าใช้อยู่")
    return bay


def end_session(db: Session, staff: User | None, sess: BaySession, now: datetime | None = None) -> BaySession:
    if sess.ended_at:
        raise WalletError("session นี้จบไปแล้ว")
    sess.ended_at = now or utcnow()
    sess.ended_by = staff.id if staff else None
    audit(db, staff, "session_end", "bay_session", sess.id, {"bay_id": sess.bay_id}, branch_id=sess.branch_id)
    db.flush()
    return sess


def move_session(db: Session, staff: User, sess: BaySession, to_bay_id: int, reason: str) -> BaySession:
    if sess.ended_at:
        raise WalletError("session นี้จบไปแล้ว")
    if not reason.strip():
        raise WalletError("กรุณาใส่เหตุผลการย้ายเบย์")
    branch = db.get(Branch, sess.branch_id)
    bay = _usable_bay(db, branch, to_bay_id)
    old = sess.bay_id
    sess.bay_id = bay.id
    audit(db, staff, "session_move", "bay_session", sess.id, {"from": old, "to": bay.id, "reason": reason},
          branch_id=sess.branch_id)
    db.flush()
    return sess


def expire_sessions(db: Session, branch: Branch | None = None, now: datetime | None = None) -> int:
    """ปิด session ที่หมดเวลาเกิน 15 นาทีแล้วอัตโนมัติ (เผื่อพนักงานลืมกดจบ)"""
    now = now or utcnow()
    q = select(BaySession).where(BaySession.ended_at.is_(None), BaySession.ends_at < now - timedelta(minutes=15))
    if branch:
        q = q.where(BaySession.branch_id == branch.id)
    n = 0
    for s in db.execute(q).scalars():
        s.ended_at = s.ends_at
        n += 1
    db.flush()
    return n


# ---------------------------------------------------------------- sales

def sell(db: Session, *, staff: User, branch: Branch, product_id: int, qty: int, pay: str,
         member_id: int | None = None, bay_id: int | None = None, extend_session_id: int | None = None,
         customer_label: str = "", now: datetime | None = None) -> tuple[Sale, BaySession | None, list[TaxDoc]]:
    """ขายสินค้าตีกอล์ฟ แล้วเปิด session ที่เบย์ หรือต่อเวลา session เดิม"""
    now = now or utcnow()
    shift = require_shift(db, staff, branch)
    if pay not in SALE_PAYS:
        raise WalletError("ช่องทางชำระเงินไม่ถูกต้อง")
    if not 1 <= qty <= 10:
        raise WalletError("จำนวนไม่ถูกต้อง")
    product = db.get(Product, product_id)
    if product is None or product.branch_id != branch.id or not product.active:
        raise WalletError("ไม่พบสินค้านี้ในสาขา")
    if bay_id and extend_session_id:
        raise WalletError("เลือกได้อย่างใดอย่างหนึ่ง: เปิดเบย์ใหม่ หรือต่อเวลา")
    member = db.get(Member, member_id) if member_id else None
    if member_id and member is None:
        raise WalletError("ไม่พบสมาชิก")
    if pay == "wallet" and member is None:
        raise WalletError("จ่ายจากกระเป๋าต้องเลือกสมาชิก")

    sess = None
    if extend_session_id:
        sess = db.get(BaySession, extend_session_id)
        if sess is None or sess.branch_id != branch.id or sess.ended_at:
            raise WalletError("ไม่พบ session ที่จะต่อเวลา")
        if product.kind != KIND_HOUR:
            raise WalletError("ต่อเวลาได้ด้วยสินค้ารายชั่วโมงเท่านั้น")
    elif bay_id:
        _usable_bay(db, branch, bay_id)

    amount = product.price * qty
    sale = Sale(branch_id=branch.id, company_id=branch.company_id, member_id=member.id if member else None,
                product_id=product.id, product_name=product.name, kind=product.kind, qty=qty, amount=amount, pay=pay,
                staff_id=staff.id, shift_id=shift.id, created_at=now)
    db.add(sale)
    db.flush()
    label = f"{product.name} x{qty}" if qty > 1 else product.name
    if pay == "wallet":
        c = wallet.charge(db, member=member, branch=branch, amount=amount, use=USE_GOLF, staff=staff,
                          description=label, ref=f"sale:{sale.id}", now=now)
        sale.charge_id = c.id
        docs = docs_for_charge(db, c, sale_id=sale.id, description=label)
    else:
        docs = [_taxdoc(db, branch.company_id, "TX", amount, member_id=sale.member_id, sale_id=sale.id,
                        description=label)]

    minutes = product.minutes * (qty if product.kind == KIND_HOUR else 1)
    if sess is not None:
        base = max(sess.ends_at, now)
        sess.ends_at = base + timedelta(minutes=minutes)
    elif bay_id:
        sess = BaySession(branch_id=branch.id, bay_id=bay_id, sale_id=sale.id, member_id=sale.member_id,
                          customer_label=customer_label or (member.name if member else "walk-in"),
                          kind=product.kind, started_at=now, ends_at=now + timedelta(minutes=minutes),
                          started_by=staff.id)
        db.add(sess)
    audit(db, staff, "sale", "sale", sale.id, {"product": product.name, "qty": qty, "amount": amount, "pay": pay,
                                               "bay_id": bay_id, "extend": extend_session_id}, branch_id=branch.id)
    db.flush()
    return sale, sess, docs


def void_sale(db: Session, *, staff: User, approver: User, sale: Sale, reason: str) -> list[TaxDoc]:
    """ยกเลิกการขาย: คืนเงินเข้ากระเป๋า (หรือคืนเงินสดจากลิ้นชักกะปัจจุบัน) ออกใบลดหนี้ และจบ session"""
    if sale.voided_at:
        raise WalletError("รายการนี้ถูกยกเลิกไปแล้ว")
    if not reason.strip():
        raise WalletError("กรุณาใส่เหตุผล")
    branch = db.get(Branch, sale.branch_id)
    shift = require_shift(db, staff, branch)
    if sale.pay == "wallet":
        orig = db.get(Charge, sale.charge_id)
        r = wallet.reverse_charge(db, original=orig, approver=approver, reason=reason)
        docs = docs_for_charge(db, r, sale_id=sale.id, description=f"ยกเลิก: {sale.product_name}")
    else:
        wallet._require_approver(approver)
        wallet._require_branch_access(approver, branch)
        docs = [_taxdoc(db, sale.company_id, "CN", -sale.amount, member_id=sale.member_id, sale_id=sale.id,
                        description=f"ยกเลิก: {sale.product_name}")]
    sale.voided_at = utcnow()
    sale.voided_by = approver.id
    sale.void_reason = reason
    sale.void_shift_id = shift.id
    for s in db.execute(select(BaySession).where(BaySession.sale_id == sale.id, BaySession.ended_at.is_(None))).scalars():
        end_session(db, staff, s)
    audit(db, approver, "sale_void", "sale", sale.id, {"reason": reason, "requested_by": staff.id}, branch_id=branch.id)
    db.flush()
    return docs


def validate_product(kind: str, price: int, minutes: int, balls: int) -> None:
    if kind not in PRODUCT_KINDS:
        raise WalletError("ประเภทสินค้าไม่ถูกต้อง")
    if price <= 0 or minutes <= 0 or minutes > 12 * 60:
        raise WalletError("ราคาหรือเวลาไม่ถูกต้อง")
    if kind != KIND_HOUR and balls <= 0:
        raise WalletError("สินค้ารายถาด/รายลูกต้องระบุจำนวนลูก")


def bay_board(db: Session, branch: Branch, now: datetime | None = None) -> list[dict]:
    now = now or utcnow()
    expire_sessions(db, branch, now)
    bays = db.execute(select(Bay).where(Bay.branch_id == branch.id).order_by(Bay.number)).scalars().all()
    sessions = {s.bay_id: s for s in db.execute(select(BaySession).where(
        BaySession.branch_id == branch.id, BaySession.ended_at.is_(None))).scalars()}
    out = []
    for b in bays:
        s = sessions.get(b.id)
        item = {"id": b.id, "number": b.number, "label": b.label, "active": b.active, "session": None}
        if s:
            left = int((s.ends_at - now).total_seconds())
            item["session"] = {"id": s.id, "kind": s.kind, "customer": s.customer_label, "member_id": s.member_id,
                               "started_at": s.started_at.isoformat() + "Z", "ends_at": s.ends_at.isoformat() + "Z",
                               "seconds_left": left}
        out.append(item)
    return out


def sales_count_today(db: Session, branch: Branch, since: datetime) -> dict:
    rows = db.execute(select(Sale.kind, func.count(), func.coalesce(func.sum(Sale.amount), 0))
                      .where(Sale.branch_id == branch.id, Sale.created_at >= since, Sale.voided_at.is_(None))
                      .group_by(Sale.kind)).all()
    return {k: {"count": n, "amount": a} for k, n, a in rows}
