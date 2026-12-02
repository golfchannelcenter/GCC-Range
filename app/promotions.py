"""สร้าง/แก้โปรโมชั่น พร้อมกติกาสิทธิ์และการล็อก (scope ข้อ 6)

- admin ส่วนกลาง: สร้างโปรส่วนกลาง (ทุกสาขา) หรือโปรของสาขาใดก็ได้ เลือกผู้แบกต้นทุนได้
- ผู้จัดการสาขา: สร้างได้เฉพาะโปรของสาขาตัวเอง และผู้แบกต้นทุนเป็นแบบ issuer เสมอ
- หลังมีการเติมเงินด้วยโปรนั้นแล้ว แก้กติกาไม่ได้ ทำได้แค่ปิดโปรหรือเลื่อนวันสิ้นสุดให้เร็วขึ้น
"""
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import BEARER_ISSUER, BEARER_SHARED, ROLE_ADMIN, ROLE_MANAGER, Promotion, Topup, User, utcnow
from .wallet import WalletError, audit

RULE_FIELDS = ("branch_id", "cost_bearer", "min_topup", "bonus_fixed", "bonus_percent_bp", "starts_at")


def _check_values(p: Promotion) -> None:
    if p.cost_bearer not in (BEARER_ISSUER, BEARER_SHARED):
        raise WalletError("ผู้แบกต้นทุนไม่ถูกต้อง")
    if p.min_topup < 0 or p.bonus_fixed < 0 or not (0 <= p.bonus_percent_bp <= 10_000):
        raise WalletError("ค่าโปรโมชั่นไม่ถูกต้อง")
    if p.bonus_fixed == 0 and p.bonus_percent_bp == 0:
        raise WalletError("โปรโมชั่นต้องให้โบนัสอย่างน้อย 1 แบบ")
    if p.ends_at is not None and p.ends_at <= p.starts_at:
        raise WalletError("วันสิ้นสุดต้องหลังวันเริ่ม")


def create_promotion(db: Session, *, user: User, name: str, branch_id: int | None, cost_bearer: str,
                     min_topup: int, bonus_fixed: int = 0, bonus_percent_bp: int = 0,
                     starts_at: datetime | None = None, ends_at: datetime | None = None) -> Promotion:
    if user.role == ROLE_MANAGER:
        if branch_id != user.branch_id:
            raise WalletError("ผู้จัดการสาขาสร้างโปรได้เฉพาะสาขาตัวเอง")
        cost_bearer = BEARER_ISSUER
    elif user.role != ROLE_ADMIN:
        raise WalletError("ไม่มีสิทธิ์สร้างโปรโมชั่น")
    p =Promotion(name=name.strip(), branch_id=branch_id, cost_bearer=cost_bearer, min_topup=min_topup,
                  bonus_fixed=bonus_fixed, bonus_percent_bp=bonus_percent_bp, starts_at=starts_at or utcnow(),
                  ends_at=ends_at, created_by=user.id)
    if not p.name:
        raise WalletError("กรุณาใส่ชื่อโปรโมชั่น")
    _check_values(p)
    db.add(p)
    db.flush()
    audit(db, user, "promotion_create", "promotion", p.id, {f: getattr(p, f) for f in ("name", *RULE_FIELDS[:-1])})
    return p


def is_locked(db: Session, promo: Promotion) -> bool:
    return db.execute(select(Topup.id).where(Topup.promotion_id == promo.id).limit(1)).first() is not None


def _can_manage(user: User, promo: Promotion) -> bool:
    if user.role == ROLE_ADMIN:
        return True
    return user.role == ROLE_MANAGER and promo.branch_id is not None and promo.branch_id == user.branch_id


def update_promotion(db: Session, *, user: User, promo: Promotion, **changes) -> Promotion:
    if not _can_manage(user, promo):
        raise WalletError("ไม่มีสิทธิ์แก้โปรโมชั่นนี้")
    if user.role == ROLE_MANAGER and changes.get("cost_bearer", BEARER_ISSUER) != BEARER_ISSUER:
        raise WalletError("โปรของสาขาต้องเป็นแบบสาขาที่จัดโปรแบกต้นทุน")
    if user.role == ROLE_MANAGER and "branch_id" in changes and changes["branch_id"] != user.branch_id:
        raise WalletError("ผู้จัดการสาขาย้ายโปรไปสาขาอื่นไม่ได้")
    locked = is_locked(db, promo)
    allowed = {"name", "active", "ends_at"} | (set() if locked else set(RULE_FIELDS))
    bad = set(changes) - allowed
    if bad:
        raise WalletError("โปรนี้มีการใช้งานแล้ว แก้ได้แค่ชื่อ ปิดโปร หรือเลื่อนวันสิ้นสุดให้เร็วขึ้น" if locked
                          else f"แก้ช่องนี้ไม่ได้: {', '.join(sorted(bad))}")
    if locked and "ends_at" in changes:
        new_end = changes["ends_at"]
        if new_end is None or (promo.ends_at is not None and new_end > promo.ends_at):
            raise WalletError("โปรที่ใช้งานแล้วเลื่อนวันสิ้นสุดออกไปไม่ได้ ให้สร้างโปรใหม่แทน")
    before = {k: getattr(promo, k) for k in changes}
    for k, v in changes.items():
        setattr(promo, k, v)
    if not promo.name.strip():
        raise WalletError("กรุณาใส่ชื่อโปรโมชั่น")
    if not locked:
        _check_values(promo)
    audit(db, user, "promotion_update", "promotion", promo.id,
          {"before": {k: str(v) for k, v in before.items()}, "after": {k: str(v) for k, v in changes.items()}})
    db.flush()
    return promo
