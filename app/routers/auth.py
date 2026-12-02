from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import Branch, User
from ..security import current_user, make_token, verify_password

router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginIn(BaseModel):
    username: str
    password: str


def user_out(db: Session, u: User) -> dict:
    b = db.get(Branch, u.branch_id) if u.branch_id else None
    return {"id": u.id, "username": u.username, "display_name": u.display_name or u.username, "role": u.role,
            "branch_id": u.branch_id, "branch_name": b.name if b else None}


@router.post("/login")
def login(body: LoginIn, db: Session = Depends(get_db)):
    u = db.execute(select(User).where(User.username == body.username.strip())).scalar_one_or_none()
    if u is None or not u.active or not verify_password(body.password, u.password_hash):
        raise HTTPException(401, "ชื่อผู้ใช้หรือรหัสผ่านไม่ถูกต้อง")
    return {"token": make_token(u), "user": user_out(db, u)}


@router.get("/me")
def me(user: User = Depends(current_user), db: Session = Depends(get_db)):
    return user_out(db, user)
