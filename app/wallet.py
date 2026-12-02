"""กระเป๋าเงินแบบก้อน (lot) — หัวใจของระบบ

กติกาหลัก (ตาม scope ข้อ 5, 6, 11, 12):
- เติมเงินได้เฉพาะที่เคาน์เตอร์ 1 ครั้ง = 1 ก้อน ผูกกับบริษัท/สาขาที่รับเงิน
- โบนัสคำนวณจากโปรโมชั่นเท่านั้น พนักงานพิมพ์ยอดโบนัสเองไม่ได้
- ตัดเงินจากก้อนเก่าสุดก่อน (FIFO)
- ค่าตีกอล์ฟ: ตัดเงินจริงกับโบนัสในก้อนตามสัดส่วนที่เหลือในก้อนนั้น
  รายได้ = เงินจริงที่ตัด (โบนัสเป็นส่วนลด) ผลรวมรายได้ของก้อนจึงเท่ากับเงินที่ลูกค้าจ่ายพอดีทุกสตางค์
- ตู้ Vendy: ตัดเฉพาะเงินจริง
- ใช้ข้ามบริษัท: บันทึกยอดที่บริษัทเจ้าของก้อนต้องจ่ายบริษัทที่ให้บริการ
  โปรแบบ issuer -> เต็มราคาเครดิต, แบบ shared (หรือไม่มีโปร) -> เท่าเงินจริงที่ใช้
- ไม่มีการแก้หรือลบรายการเงิน การยกเลิกทำเป็นรายการกลับเสมอ

ทุกฟังก์ชันเรียก db.flush() แต่ไม่ commit ให้ผู้เรียกเป็นคน commit
"""
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import settings
from .models import (
    BEARER_ISSUER, BEARER_SHARED, PAY_METHODS, ROLE_ADMIN, ROLE_MANAGER, USE_GOLF, USE_VENDY,
    Allocation, AuditLog, Branch, Charge, DocCounter, Member, Promotion, Topup, User, WalletLot, utcnow,
)

MAX_TOPUP = 100_000_00  # เติมได้ไม่เกิน 100,000 บาทต่อครั้ง กันพิมพ์เลขผิด


class WalletError(Exception):
    """ข้อผิดพลาดที่แสดงให้ผู้ใช้เห็นได้ (ข้อความภาษาไทย)"""


# ---------------------------------------------------------------- utilities

def audit(db: Session, user: User | None, action: str, entity: str, entity_id: int | None,
          detail: dict | None = None, branch_id: int | None = None) -> None:
    db.add(AuditLog(user_id=user.id if user else None,
                    branch_id=branch_id if branch_id is not None else (user.branch_id if user else None),
                    action=action, entity=entity, entity_id=entity_id, detail=detail or {}))


def next_doc_no(db: Session, company_id: int, kind: str, when: datetime | None = None) -> str:
    """เลขเอกสารรันแยกบริษัท/ประเภท/เดือน เช่น RI-RC202612-00001"""
    when = when or utcnow()
    period = when.replace(tzinfo=None).strftime("%Y%m")
    from .models import Company
    company = db.get(Company, company_id)
    row = db.execute(
        select(DocCounter).where(DocCounter.company_id == company_id, DocCounter.kind == kind,
                                 DocCounter.period == period).with_for_update()
    ).scalar_one_or_none()
    if row is None:
        row = DocCounter(company_id=company_id, kind=kind, period=period, last=0)
        db.add(row)
    row.last += 1
    db.flush()
    return f"{company.doc_prefix}-{kind}{period}-{row.last:05d}"


def _lock_member(db: Session, member_id: int) -> Member:
    """ล็อกแถวสมาชิกไว้ระหว่างทำรายการ กันตัดเงินซ้อนกัน 2 จุดพร้อมกัน (PostgreSQL)"""
    m = db.execute(select(Member).where(Member.id == member_id).with_for_update()).scalar_one_or_none()
    if m is None:
        raise WalletError("ไม่พบสมาชิก")
    return m


def _require_approver(user: User | None) -> None:
    if user is None or not user.active or user.role not in (ROLE_MANAGER, ROLE_ADMIN):
        raise WalletError("ต้องให้ผู้จัดการหรือ admin อนุมัติ")


def _require_branch_access(user: User, branch: Branch) -> None:
    if user.role != ROLE_ADMIN and user.branch_id != branch.id:
        raise WalletError("พนักงานทำรายการได้เฉพาะสาขาของตัวเอง")


# ---------------------------------------------------------------- promotions

def compute_bonus(promo: Promotion, cash: int) -> int:
    return promo.bonus_fixed + cash * promo.bonus_percent_bp // 10_000


def applicable_promotions(db: Session, branch: Branch, cash: int, now: datetime | None = None) -> list[Promotion]:
    """โปรที่ใช้ได้กับยอดเติมนี้ที่สาขานี้ เรียงจากโบนัสมากไปน้อย"""
    now = now or utcnow()
    rows = db.execute(select(Promotion).where(Promotion.active.is_(True), Promotion.starts_at <= now)).scalars()
    out = [p for p in rows
           if (p.ends_at is None or p.ends_at > now)
           and (p.branch_id is None or p.branch_id == branch.id)
           and cash >= p.min_topup]
    return sorted(out, key=lambda p: (-compute_bonus(p, cash), p.id))


# ---------------------------------------------------------------- top-up

def topup(db: Session, *, member: Member, branch: Branch, staff: User, cash: int, method: str,
          promotion_id: int | None = None, no_promotion: bool = False, shift_id: int | None = None,
          now: datetime | None = None) -> Topup:
    """เติมเงินที่เคาน์เตอร์ ถ้าไม่ระบุโปร ระบบเลือกโปรที่ให้โบนัสมากที่สุดให้เอง (no_promotion=True = ไม่ใช้โปร)"""
    now = now or utcnow()
    if not staff.active:
        raise WalletError("บัญชีพนักงานถูกปิดใช้งาน")
    _require_branch_access(staff, branch)
    if not branch.active:
        raise WalletError("สาขานี้ปิดใช้งาน")
    if method not in PAY_METHODS:
        raise WalletError("ช่องทางรับเงินไม่ถูกต้อง")
    if cash <= 0 or cash > MAX_TOPUP:
        raise WalletError("ยอดเติมเงินไม่ถูกต้อง")
    _lock_member(db, member.id)

    choices = applicable_promotions(db, branch, cash, now)
    promo = None
    if promotion_id is not None:
        promo = next((p for p in choices if p.id == promotion_id), None)
        if promo is None:
            raise WalletError("โปรโมชั่นนี้ใช้กับยอดเติมนี้ไม่ได้")
    elif choices and not no_promotion:
        promo = choices[0]
    bonus = compute_bonus(promo, cash) if promo else 0

    t = Topup(receipt_no=next_doc_no(db, branch.company_id, "RC", now), member_id=member.id,
              company_id=branch.company_id, branch_id=branch.id, staff_id=staff.id, method=method,
              cash=cash, bonus=bonus, promotion_id=promo.id if promo else None, shift_id=shift_id, created_at=now)
    db.add(t)
    db.flush()
    db.add(WalletLot(member_id=member.id, company_id=branch.company_id, branch_id=branch.id, topup_id=t.id,
                     promotion_id=t.promotion_id, cost_bearer=promo.cost_bearer if promo else BEARER_SHARED,
                     cash=cash, bonus=bonus, cash_remaining=cash, bonus_remaining=bonus, created_at=now))
    audit(db, staff, "topup", "topup", t.id,
          {"member_id": member.id, "cash": cash, "bonus": bonus, "method": method, "promotion_id": t.promotion_id},
          branch_id=branch.id)
    db.flush()
    return t


def void_topup(db: Session, *, topup_row: Topup, approver: User, reason: str, shift_id: int | None = None) -> None:
    """ยกเลิกการเติมเงิน (เช่น กดยอดผิด) ทำได้เฉพาะเมื่อก้อนนั้นยังไม่ถูกใช้เลย"""
    _require_approver(approver)
    if not reason.strip():
        raise WalletError("กรุณาใส่เหตุผล")
    if topup_row.voided_at:
        raise WalletError("รายการนี้ถูกยกเลิกไปแล้ว")
    _require_branch_access(approver, db.get(Branch, topup_row.branch_id))
    _lock_member(db, topup_row.member_id)
    lot = db.execute(select(WalletLot).where(WalletLot.topup_id == topup_row.id).with_for_update()).scalar_one()
    if lot.cash_remaining != lot.cash or lot.bonus_remaining != lot.bonus:
        raise WalletError("ก้อนเงินนี้ถูกใช้ไปแล้ว ยกเลิกการเติมเงินไม่ได้")
    lot.cash_remaining = 0
    lot.bonus_remaining = 0
    topup_row.voided_at = utcnow()
    topup_row.voided_by = approver.id
    topup_row.void_shift_id = shift_id
    audit(db, approver, "topup_void", "topup", topup_row.id, {"reason": reason, "cash": lot.cash, "bonus": lot.bonus},
          branch_id=topup_row.branch_id)
    db.flush()


# ---------------------------------------------------------------- balance

def balance(db: Session, member_id: int) -> dict:
    lots = db.execute(select(WalletLot).where(WalletLot.member_id == member_id)).scalars().all()
    cash = sum(l.cash_remaining for l in lots)
    bonus = sum(l.bonus_remaining for l in lots)
    return {"cash": cash, "bonus": bonus, "golf_available": cash + bonus, "vendy_available": cash}


# ---------------------------------------------------------------- charge

def _split_proportional(take: int, cash_rem: int, bonus_rem: int) -> tuple[int, int]:
    """แบ่งยอดที่ตัดจากก้อนเป็นเงินจริง/โบนัสตามสัดส่วนที่เหลือ (ปัดเศษครึ่งขึ้น)"""
    rem = cash_rem + bonus_rem
    if take >= rem:
        return cash_rem, bonus_rem
    cash = (take * cash_rem + rem // 2) // rem
    cash = min(cash, cash_rem)
    bonus = take - cash
    if bonus > bonus_rem:
        bonus = bonus_rem
        cash = take - bonus
    return cash, bonus


def _settle_amount(lot: WalletLot, service_company_id: int, cash_used: int, bonus_used: int) -> int:
    if lot.company_id == service_company_id:
        return 0
    if lot.cost_bearer == BEARER_ISSUER:
        return cash_used + bonus_used
    return cash_used


def charge(db: Session, *, member: Member, branch: Branch, amount: int, use: str, staff: User | None = None,
           description: str = "", ref: str = "", now: datetime | None = None) -> Charge:
    """ตัดเงินจากกระเป๋า (staff=None หมายถึงลูกค้าทำเองผ่าน LINE หรือระบบอัตโนมัติ เช่น ตู้ Vendy)"""
    now = now or utcnow()
    if use not in (USE_GOLF, USE_VENDY):
        raise WalletError("ประเภทการใช้เงินไม่ถูกต้อง")
    if amount <= 0:
        raise WalletError("ยอดไม่ถูกต้อง")
    if staff is not None:
        if not staff.active:
            raise WalletError("บัญชีพนักงานถูกปิดใช้งาน")
        _require_branch_access(staff, branch)
    _lock_member(db, member.id)

    q = select(WalletLot).where(WalletLot.member_id == member.id)
    q = q.where(WalletLot.cash_remaining > 0) if use == USE_VENDY else \
        q.where((WalletLot.cash_remaining + WalletLot.bonus_remaining) > 0)
    lots = db.execute(q.order_by(WalletLot.created_at, WalletLot.id).with_for_update()).scalars().all()

    available = sum(l.cash_remaining for l in lots) if use == USE_VENDY else \
        sum(l.cash_remaining + l.bonus_remaining for l in lots)
    if available < amount:
        kind = "เงินจริง" if use == USE_VENDY else "ยอดเงิน"
        raise WalletError(f"{kind}ในกระเป๋าไม่พอ (มี {available / 100:,.2f} บาท)")

    c = Charge(member_id=member.id, branch_id=branch.id, company_id=branch.company_id, use=use, amount=amount,
               description=description, ref=ref, staff_id=staff.id if staff else None, created_at=now)
    db.add(c)
    db.flush()

    left = amount
    for lot in lots:
        if left == 0:
            break
        if use == USE_VENDY:
            cash_used, bonus_used = min(left, lot.cash_remaining), 0
        else:
            take = min(left, lot.cash_remaining + lot.bonus_remaining)
            cash_used, bonus_used = _split_proportional(take, lot.cash_remaining, lot.bonus_remaining)
        lot.cash_remaining -= cash_used
        lot.bonus_remaining -= bonus_used
        left -= cash_used + bonus_used
        db.add(Allocation(charge_id=c.id, lot_id=lot.id, issuer_company_id=lot.company_id,
                          service_company_id=branch.company_id, cash_used=cash_used, bonus_used=bonus_used,
                          revenue=cash_used, settle_amount=_settle_amount(lot, branch.company_id, cash_used, bonus_used),
                          cost_bearer=lot.cost_bearer, created_at=now))
    assert left == 0
    audit(db, staff, "charge", "charge", c.id, {"member_id": member.id, "use": use, "amount": amount, "ref": ref},
          branch_id=branch.id)
    db.flush()
    return c


def reverse_charge(db: Session, *, original: Charge, approver: User, reason: str, now: datetime | None = None) -> Charge:
    """คืนเงินรายการที่ตัดไปแล้ว: คืนกลับเข้าก้อนเดิม ยอดเดิมทุกสตางค์ ด้วยรายการติดลบ"""
    now = now or utcnow()
    _require_approver(approver)
    if not reason.strip():
        raise WalletError("กรุณาใส่เหตุผล")
    if original.reversal_of_id is not None:
        raise WalletError("รายการนี้เป็นรายการคืนเงินอยู่แล้ว")
    if db.execute(select(Charge.id).where(Charge.reversal_of_id == original.id)).first():
        raise WalletError("รายการนี้คืนเงินไปแล้ว")
    branch = db.get(Branch, original.branch_id)
    _require_branch_access(approver, branch)
    _lock_member(db, original.member_id)

    r = Charge(member_id=original.member_id, branch_id=original.branch_id, company_id=original.company_id,
               use=original.use, amount=-original.amount, description=f"คืนเงิน: {original.description}",
               ref=original.ref, staff_id=approver.id, reversal_of_id=original.id, reversal_reason=reason,
               approved_by=approver.id, created_at=now)
    db.add(r)
    db.flush()
    for a in original.allocations:
        lot = db.execute(select(WalletLot).where(WalletLot.id == a.lot_id).with_for_update()).scalar_one()
        lot.cash_remaining += a.cash_used
        lot.bonus_remaining += a.bonus_used
        db.add(Allocation(charge_id=r.id, lot_id=a.lot_id, issuer_company_id=a.issuer_company_id,
                          service_company_id=a.service_company_id, cash_used=-a.cash_used, bonus_used=-a.bonus_used,
                          revenue=-a.revenue, settle_amount=-a.settle_amount, cost_bearer=a.cost_bearer, created_at=now))
    audit(db, approver, "charge_reverse", "charge", r.id, {"original_id": original.id, "reason": reason},
          branch_id=original.branch_id)
    db.flush()
    return r


# ---------------------------------------------------------------- migration

def import_lot(db: Session, *, member: Member, branch: Branch, cash: int, bonus: int, admin: User,
               note: str = "") -> WalletLot:
    """นำเข้ายอดคงเหลือจากระบบเดิม (ใช้ครั้งเดียวตอนย้ายระบบ) เป็นก้อนของบริษัทเจ้าของสาขา"""
    if admin.role != ROLE_ADMIN:
        raise WalletError("เฉพาะ admin")
    if cash < 0 or bonus < 0 or cash + bonus == 0:
        raise WalletError("ยอดไม่ถูกต้อง")
    lot = WalletLot(member_id=member.id, company_id=branch.company_id, branch_id=branch.id, cost_bearer=BEARER_SHARED,
                    cash=cash, bonus=bonus, cash_remaining=cash, bonus_remaining=bonus, source="migration")
    db.add(lot)
    db.flush()
    audit(db, admin, "lot_import", "wallet_lot", lot.id, {"member_id": member.id, "cash": cash, "bonus": bonus,
                                                          "note": note}, branch_id=branch.id)
    return lot


def local_now() -> datetime:
    return datetime.now(settings.TZ)
