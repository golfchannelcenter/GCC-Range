from fastapi import Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from .db import get_db
from .models import ROLE_ADMIN, ROLE_MANAGER, ROLE_STAFF, Branch, User
from .security import current_user, require_roles, verify_password

counter_user = require_roles(ROLE_STAFF, ROLE_MANAGER, ROLE_ADMIN)


def counter_branch(branch_id: int | None = Query(None), user: User = Depends(counter_user),
                   db: Session = Depends(get_db)) -> Branch:
    """พนักงาน/ผู้จัดการใช้สาขาของตัวเองเสมอ admin ต้องระบุ branch_id"""
    bid = branch_id if user.role == ROLE_ADMIN else user.branch_id
    if bid is None:
        raise HTTPException(400, "กรุณาเลือกสาขา")
    b = db.get(Branch, bid)
    if b is None or not b.active:
        raise HTTPException(404, "ไม่พบสาขา")
    return b


class Approval(BaseModel):
    reason: str
    approver_username: str | None = None
    approver_password: str | None = None


def resolve_approver(db: Session, user: User, body: Approval) -> User:
    """ผู้จัดการ/admin ที่ล็อกอินอยู่อนุมัติเองได้ ถ้าเป็นพนักงาน ต้องให้ผู้จัดการใส่รหัสผ่านที่เครื่อง"""
    if body.approver_username:
        a = db.execute(select(User).where(User.username == body.approver_username)).scalar_one_or_none()
        if a is None or not a.active or not verify_password(body.approver_password or "", a.password_hash):
            raise HTTPException(403, "ชื่อผู้ใช้หรือรหัสผ่านผู้อนุมัติไม่ถูกต้อง")
        return a
    if user.role in (ROLE_MANAGER, ROLE_ADMIN):
        return user
    raise HTTPException(403, "ต้องให้ผู้จัดการอนุมัติ")


__all__ = ["counter_user", "counter_branch", "Approval", "resolve_approver", "current_user"]
