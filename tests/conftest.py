from datetime import datetime, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import models
from app.db import Base
from app.models import ROLE_ADMIN, ROLE_MANAGER, ROLE_STAFF, Branch, Company, Member, User


@pytest.fixture()
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    s = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)()
    yield s
    s.close()


@pytest.fixture()
def world(db):
    """2 บริษัท 2 สาขา พนักงานแต่ละสาขา ผู้จัดการ admin และสมาชิก 1 คน"""
    ri = Company(name="RI Co", doc_prefix="RI")
    bk = Company(name="BK Co", doc_prefix="BK")
    db.add_all([ri, bk]); db.flush()
    b_ri = Branch(company_id=ri.id, code="RAMINTRA", name="รามอินทรา")
    b_bk = Branch(company_id=bk.id, code="BANGKHAE", name="บางแค")
    db.add_all([b_ri, b_bk]); db.flush()
    mk = lambda u, r, b: User(username=u, password_hash="x", role=r, branch_id=b.id if b else None)
    users = dict(
        staff_ri=mk("s1", ROLE_STAFF, b_ri), staff_bk=mk("s2", ROLE_STAFF, b_bk),
        mgr_ri=mk("m1", ROLE_MANAGER, b_ri), mgr_bk=mk("m2", ROLE_MANAGER, b_bk), admin=mk("a", ROLE_ADMIN, None),
    )
    db.add_all(users.values())
    m = Member(name="ลูกค้า", phone="0800000000", home_branch_id=b_ri.id)
    db.add(m); db.commit()
    return dict(db=db, ri=ri, bk=bk, b_ri=b_ri, b_bk=b_bk, member=m, **users)


@pytest.fixture()
def past():
    return datetime(2026, 1, 1)


def baht(x: float) -> int:
    return round(x * 100)
