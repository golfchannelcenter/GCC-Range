"""ตารางหลักของระบบ

หน่วยเงินทุกช่องเป็น "สตางค์" (จำนวนเต็ม) เพื่อไม่ให้มีเศษทศนิยมผิดพลาด
1 เครดิตในกระเป๋า = 1 บาท = 100 สตางค์

ข้อมูลที่เกี่ยวกับเงินห้ามแก้หรือลบ: การยกเลิกทำโดยสร้างรายการกลับ (reversal) ใหม่เสมอ
"""
from datetime import datetime, timezone

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


def utcnow() -> datetime:
    # เก็บเวลาเป็น UTC แบบไม่มี tzinfo (ใช้ได้ทั้ง SQLite และ PostgreSQL)
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ---- บทบาทผู้ใช้ ----
ROLE_ADMIN = "admin"          # admin ส่วนกลาง
ROLE_MANAGER = "manager"      # ผู้จัดการสาขา
ROLE_STAFF = "staff"          # พนักงานเคาน์เตอร์
ROLE_ACCOUNTANT = "accountant"  # บัญชี (ดูอย่างเดียว)

# ---- ผู้แบกต้นทุนโบนัสเมื่อใช้ข้ามบริษัท ----
BEARER_ISSUER = "issuer"   # แบบ 1: บริษัทที่จัดโปรแบก -> เคลียร์ยอดเต็มราคาเครดิต
BEARER_SHARED = "shared"   # แบบ 2: เฉลี่ยตามการใช้งาน -> เคลียร์ยอดเท่าเงินจริงที่ใช้

# ---- ประเภทการใช้เงิน ----
USE_GOLF = "golf"    # ค่าตีกอล์ฟ ใช้ได้ทั้งเงินจริงและโบนัส
USE_VENDY = "vendy"  # ตู้ Vendy ใช้ได้เฉพาะเงินจริง

PAY_METHODS = ("cash", "transfer", "card")


class Company(Base):
    __tablename__ = "companies"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    tax_id: Mapped[str] = mapped_column(String(20), default="")
    address: Mapped[str] = mapped_column(String(500), default="")
    doc_prefix: Mapped[str] = mapped_column(String(10), unique=True)  # ใช้นำหน้าเลขเอกสาร เช่น RI, BK
    branches: Mapped[list["Branch"]] = relationship(back_populates="company")


class Branch(Base):
    __tablename__ = "branches"
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"), index=True)
    code: Mapped[str] = mapped_column(String(20), unique=True)
    name: Mapped[str] = mapped_column(String(100))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    company: Mapped[Company] = relationship(back_populates="branches")


class User(Base):
    """ผู้ใช้ฝั่ง GCC (พนักงาน ผู้จัดการ admin บัญชี) — ลูกค้าอยู่ตาราง members"""
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(50), unique=True)
    display_name: Mapped[str] = mapped_column(String(100), default="")
    password_hash: Mapped[str] = mapped_column(String(200))
    role: Mapped[str] = mapped_column(String(20))
    branch_id: Mapped[int | None] = mapped_column(ForeignKey("branches.id"), nullable=True)  # admin/บัญชี = None
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Member(Base):
    __tablename__ = "members"
    id: Mapped[int] = mapped_column(primary_key=True)
    line_user_id: Mapped[str | None] = mapped_column(String(64), unique=True, nullable=True)
    name: Mapped[str] = mapped_column(String(150), default="")
    phone: Mapped[str] = mapped_column(String(20), unique=True)
    home_branch_id: Mapped[int | None] = mapped_column(ForeignKey("branches.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Promotion(Base):
    """โปรโมชั่นเติมเงินได้โบนัส (ระบบคำนวณโบนัสให้เอง พนักงานพิมพ์ยอดโบนัสเองไม่ได้)"""
    __tablename__ = "promotions"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(150))
    # None = โปรส่วนกลางใช้ได้ทุกสาขา, มีค่า = โปรของสาขานั้นเท่านั้น
    branch_id: Mapped[int | None] = mapped_column(ForeignKey("branches.id"), nullable=True)
    cost_bearer: Mapped[str] = mapped_column(String(10), default=BEARER_SHARED)
    min_topup: Mapped[int] = mapped_column(Integer, default=0)       # สตางค์
    bonus_fixed: Mapped[int] = mapped_column(Integer, default=0)     # สตางค์
    bonus_percent_bp: Mapped[int] = mapped_column(Integer, default=0)  # basis points: 1000 = 10%
    starts_at: Mapped[datetime] = mapped_column(DateTime)
    ends_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Topup(Base):
    """การเติมเงินที่เคาน์เตอร์ 1 ครั้ง = 1 ก้อนเงิน (WalletLot)"""
    __tablename__ = "topups"
    id: Mapped[int] = mapped_column(primary_key=True)
    receipt_no: Mapped[str] = mapped_column(String(30), unique=True)
    member_id: Mapped[int] = mapped_column(ForeignKey("members.id"), index=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"), index=True)
    branch_id: Mapped[int] = mapped_column(ForeignKey("branches.id"), index=True)
    staff_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    method: Mapped[str] = mapped_column(String(10))
    cash: Mapped[int] = mapped_column(Integer)   # สตางค์ที่รับจริง
    bonus: Mapped[int] = mapped_column(Integer)  # สตางค์โบนัสที่ระบบให้
    promotion_id: Mapped[int | None] = mapped_column(ForeignKey("promotions.id"), nullable=True)
    shift_id: Mapped[int | None] = mapped_column(ForeignKey("shifts.id"), nullable=True, index=True)
    voided_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    voided_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    void_shift_id: Mapped[int | None] = mapped_column(ForeignKey("shifts.id"), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class WalletLot(Base):
    """ก้อนเงินในกระเป๋า ผูกกับบริษัท/สาขาที่รับเงินเติม

    cash_remaining = มูลค่าเงินจริงที่ยังไม่ได้รับรู้เป็นรายได้ (รายได้รับล่วงหน้า)
    bonus_remaining = โบนัสคงเหลือ (ส่วนลด ไม่มีมูลค่าทางบัญชี)
    """
    __tablename__ = "wallet_lots"
    id: Mapped[int] = mapped_column(primary_key=True)
    member_id: Mapped[int] = mapped_column(ForeignKey("members.id"), index=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"), index=True)
    branch_id: Mapped[int] = mapped_column(ForeignKey("branches.id"))
    topup_id: Mapped[int | None] = mapped_column(ForeignKey("topups.id"), nullable=True, unique=True)
    promotion_id: Mapped[int | None] = mapped_column(ForeignKey("promotions.id"), nullable=True)
    cost_bearer: Mapped[str] = mapped_column(String(10), default=BEARER_SHARED)  # คัดลอกจากโปร ณ ตอนเติม
    cash: Mapped[int] = mapped_column(Integer)
    bonus: Mapped[int] = mapped_column(Integer)
    cash_remaining: Mapped[int] = mapped_column(Integer)
    bonus_remaining: Mapped[int] = mapped_column(Integer)
    source: Mapped[str] = mapped_column(String(20), default="topup")  # topup | migration
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class Charge(Base):
    """การตัดเงินจากกระเป๋า 1 ครั้ง (ยอดติดลบ = รายการกลับของ charge เดิม)"""
    __tablename__ = "charges"
    id: Mapped[int] = mapped_column(primary_key=True)
    member_id: Mapped[int] = mapped_column(ForeignKey("members.id"), index=True)
    branch_id: Mapped[int] = mapped_column(ForeignKey("branches.id"), index=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"), index=True)  # บริษัทที่ให้บริการ
    use: Mapped[str] = mapped_column(String(10))
    amount: Mapped[int] = mapped_column(Integer)  # เครดิต (สตางค์) ที่ตัด
    description: Mapped[str] = mapped_column(String(200), default="")
    ref: Mapped[str] = mapped_column(String(64), default="")  # อ้างอิง session / รายการขาย / ตู้
    staff_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    reversal_of_id: Mapped[int | None] = mapped_column(ForeignKey("charges.id"), nullable=True, unique=True)
    reversal_reason: Mapped[str] = mapped_column(String(200), default="")
    approved_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    allocations: Mapped[list["Allocation"]] = relationship(back_populates="charge", order_by="Allocation.id")


class Allocation(Base):
    """ส่วนของ charge ที่ตัดจากก้อนเงินแต่ละก้อน — ใช้ทั้งออกใบกำกับภาษีและเคลียร์ยอดระหว่างบริษัท

    revenue = เงินจริงที่ใช้ = รายได้ของบริษัทเจ้าของก้อน (ผู้ขาย) ก่อนแยก VAT
    settle_amount = ยอดที่บริษัทเจ้าของก้อนต้องจ่ายบริษัทที่ให้บริการ (0 ถ้าเป็นบริษัทเดียวกัน)
    """
    __tablename__ = "allocations"
    id: Mapped[int] = mapped_column(primary_key=True)
    charge_id: Mapped[int] = mapped_column(ForeignKey("charges.id"), index=True)
    lot_id: Mapped[int] = mapped_column(ForeignKey("wallet_lots.id"), index=True)
    issuer_company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"), index=True)
    service_company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"), index=True)
    cash_used: Mapped[int] = mapped_column(Integer)
    bonus_used: Mapped[int] = mapped_column(Integer)
    revenue: Mapped[int] = mapped_column(Integer)
    settle_amount: Mapped[int] = mapped_column(Integer)
    cost_bearer: Mapped[str] = mapped_column(String(10))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    charge: Mapped[Charge] = relationship(back_populates="allocations")


class DocCounter(Base):
    """ตัวนับเลขเอกสารแยกตามบริษัทและประเภท"""
    __tablename__ = "doc_counters"
    __table_args__ = (UniqueConstraint("company_id", "kind", "period"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"))
    kind: Mapped[str] = mapped_column(String(10))   # RC = ใบรับเงิน, TX = ใบกำกับภาษี, IV = ใบแจ้งหนี้
    period: Mapped[str] = mapped_column(String(6))  # YYYYMM
    last: Mapped[int] = mapped_column(Integer, default=0)


class AuditLog(Base):
    """บันทึกการกระทำทุกอย่างที่เกี่ยวกับเงิน แก้หรือลบไม่ได้"""
    __tablename__ = "audit_logs"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    branch_id: Mapped[int | None] = mapped_column(ForeignKey("branches.id"), nullable=True)
    action: Mapped[str] = mapped_column(String(50), index=True)
    entity: Mapped[str] = mapped_column(String(30))
    entity_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


# ================================================================ หน้างาน (เคาน์เตอร์)

KIND_HOUR, KIND_TRAY, KIND_BALL = "hour", "tray", "ball"
PRODUCT_KINDS = (KIND_HOUR, KIND_TRAY, KIND_BALL)
SALE_PAYS = ("wallet", "cash", "transfer", "card")


class Bay(Base):
    __tablename__ = "bays"
    __table_args__ = (UniqueConstraint("branch_id", "number"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    branch_id: Mapped[int] = mapped_column(ForeignKey("branches.id"), index=True)
    number: Mapped[int] = mapped_column(Integer)
    label: Mapped[str] = mapped_column(String(30), default="")       # เช่น "ชั้น 2"
    trackman_bay_id: Mapped[str] = mapped_column(String(64), default="")  # ใช้ตอนเชื่อม Trackman
    active: Mapped[bool] = mapped_column(Boolean, default=True)       # False = ปิดซ่อม


class Product(Base):
    """สินค้าตีกอล์ฟของแต่ละสาขา: รายชั่วโมง / รายถาด / รายลูก"""
    __tablename__ = "products"
    id: Mapped[int] = mapped_column(primary_key=True)
    branch_id: Mapped[int] = mapped_column(ForeignKey("branches.id"), index=True)
    kind: Mapped[str] = mapped_column(String(10))
    name: Mapped[str] = mapped_column(String(100))
    price: Mapped[int] = mapped_column(Integer)          # สตางค์ต่อหน่วย
    minutes: Mapped[int] = mapped_column(Integer)        # ชั่วโมง: ความยาว session / ถาด-ลูก: เวลาสูงสุด
    balls: Mapped[int] = mapped_column(Integer, default=0)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    sort: Mapped[int] = mapped_column(Integer, default=0)


class Shift(Base):
    __tablename__ = "shifts"
    id: Mapped[int] = mapped_column(primary_key=True)
    branch_id: Mapped[int] = mapped_column(ForeignKey("branches.id"), index=True)
    staff_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    opening_cash: Mapped[int] = mapped_column(Integer, default=0)
    opened_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    expected_cash: Mapped[int | None] = mapped_column(Integer, nullable=True)
    counted_cash: Mapped[int | None] = mapped_column(Integer, nullable=True)
    summary: Mapped[dict] = mapped_column(JSON, default=dict)
    note: Mapped[str] = mapped_column(String(300), default="")


class Sale(Base):
    """การขายสินค้าตีกอล์ฟที่เคาน์เตอร์ (สมาชิกจ่ายจากกระเป๋า หรือ walk-in จ่ายเงินสด/โอน/บัตร)"""
    __tablename__ = "sales"
    id: Mapped[int] = mapped_column(primary_key=True)
    branch_id: Mapped[int] = mapped_column(ForeignKey("branches.id"), index=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"), index=True)
    member_id: Mapped[int | None] = mapped_column(ForeignKey("members.id"), nullable=True, index=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"))
    product_name: Mapped[str] = mapped_column(String(100))
    kind: Mapped[str] = mapped_column(String(10))
    qty: Mapped[int] = mapped_column(Integer, default=1)
    amount: Mapped[int] = mapped_column(Integer)     # สตางค์
    pay: Mapped[str] = mapped_column(String(10))
    charge_id: Mapped[int | None] = mapped_column(ForeignKey("charges.id"), nullable=True)
    staff_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    shift_id: Mapped[int | None] = mapped_column(ForeignKey("shifts.id"), nullable=True, index=True)
    voided_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    voided_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    void_reason: Mapped[str] = mapped_column(String(200), default="")
    void_shift_id: Mapped[int | None] = mapped_column(ForeignKey("shifts.id"), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class BaySession(Base):
    """การใช้เบย์ 1 ครั้ง มีเวลาเริ่ม-สิ้นสุด (ทั้งรายชั่วโมง รายถาด รายลูก)"""
    __tablename__ = "bay_sessions"
    id: Mapped[int] = mapped_column(primary_key=True)
    branch_id: Mapped[int] = mapped_column(ForeignKey("branches.id"), index=True)
    bay_id: Mapped[int] = mapped_column(ForeignKey("bays.id"), index=True)
    sale_id: Mapped[int] = mapped_column(ForeignKey("sales.id"))
    member_id: Mapped[int | None] = mapped_column(ForeignKey("members.id"), nullable=True)
    customer_label: Mapped[str] = mapped_column(String(100), default="")
    kind: Mapped[str] = mapped_column(String(10))
    started_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    ends_at: Mapped[datetime] = mapped_column(DateTime)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    started_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    ended_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)


class TaxDoc(Base):
    """ใบกำกับภาษีอย่างย่อ (TX) และใบลดหนี้ (CN) ยอดรวม VAT แล้ว"""
    __tablename__ = "tax_docs"
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"), index=True)
    doc_no: Mapped[str] = mapped_column(String(30), unique=True)
    kind: Mapped[str] = mapped_column(String(2))
    amount: Mapped[int] = mapped_column(Integer)   # รวม VAT (ติดลบสำหรับ CN)
    vat: Mapped[int] = mapped_column(Integer)
    member_id: Mapped[int | None] = mapped_column(ForeignKey("members.id"), nullable=True)
    charge_id: Mapped[int | None] = mapped_column(ForeignKey("charges.id"), nullable=True, index=True)
    sale_id: Mapped[int | None] = mapped_column(ForeignKey("sales.id"), nullable=True, index=True)
    description: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
