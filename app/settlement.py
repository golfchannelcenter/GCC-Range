"""รายงานสำหรับบัญชี: รายได้ รายได้รับล่วงหน้า และการเคลียร์ยอดระหว่างบริษัท (scope ข้อ 11, 12, 13)

ช่วงเวลารายงานคิดตามเวลาไทย แล้วแปลงเป็น UTC ก่อนค้นในฐานข้อมูล
"""
from collections import defaultdict
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .config import settings
from .models import BEARER_ISSUER, Allocation, Company, TaxDoc, Topup, WalletLot


def month_range_utc(year: int, month: int) -> tuple[datetime, datetime]:
    start = datetime(year, month, 1, tzinfo=settings.TZ)
    end = datetime(year + (month == 12), month % 12 + 1, 1, tzinfo=settings.TZ)
    to_utc = lambda d: d.astimezone(timezone.utc).replace(tzinfo=None)
    return to_utc(start), to_utc(end)


def revenue_by_company(db: Session, start: datetime, end: datetime) -> dict[int, dict]:
    """รายได้ (รวม VAT) ที่แต่ละบริษัทต้องออกใบกำกับภาษี = เงินจริงที่ลูกค้าใช้จากก้อนของบริษัทนั้น"""
    rows = db.execute(
        select(Allocation.issuer_company_id, func.sum(Allocation.revenue), func.sum(Allocation.bonus_used))
        .where(Allocation.created_at >= start, Allocation.created_at < end)
        .group_by(Allocation.issuer_company_id)
    ).all()
    return {cid: {"revenue": rev or 0, "discount": disc or 0} for cid, rev, disc in rows}


def taxdoc_revenue(db: Session, start: datetime, end: datetime) -> dict[int, dict]:
    """รายได้ตามใบกำกับภาษี (ใบกำกับภาษี - ใบลดหนี้) ต่อบริษัท ทั้งขายจากกระเป๋าและขายเงินสด/โอน/บัตร
    พร้อมส่วนลด (โบนัสที่ถูกใช้) จากการตัดกระเป๋า"""
    rows = db.execute(select(TaxDoc.company_id, func.sum(TaxDoc.amount), func.sum(TaxDoc.vat))
                      .where(TaxDoc.created_at >= start, TaxDoc.created_at < end).group_by(TaxDoc.company_id)).all()
    out = {cid: {"revenue": a or 0, "vat": v or 0, "discount": 0} for cid, a, v in rows}
    for cid, d in revenue_by_company(db, start, end).items():
        out.setdefault(cid, {"revenue": 0, "vat": 0, "discount": 0})["discount"] = d["discount"]
    return out


def deferred_revenue(db: Session) -> dict[int, dict]:
    """รายได้รับล่วงหน้าคงเหลือ ณ ตอนนี้ แยกบริษัท (เงินจริง = หนี้สินต่อลูกค้า, โบนัส = ส่วนลดที่ยังค้าง)"""
    rows = db.execute(
        select(WalletLot.company_id, func.sum(WalletLot.cash_remaining), func.sum(WalletLot.bonus_remaining))
        .group_by(WalletLot.company_id)
    ).all()
    return {cid: {"cash": c or 0, "bonus": b or 0} for cid, c, b in rows}


def topups_by_company(db: Session, start: datetime, end: datetime) -> dict[int, dict]:
    rows = db.execute(
        select(Topup.company_id, Topup.method, func.sum(Topup.cash), func.sum(Topup.bonus))
        .where(Topup.created_at >= start, Topup.created_at < end, Topup.voided_at.is_(None))
        .group_by(Topup.company_id, Topup.method)
    ).all()
    out: dict[int, dict] = defaultdict(lambda: {"cash": 0, "bonus": 0, "by_method": {}})
    for cid, method, cash, bonus in rows:
        out[cid]["cash"] += cash or 0
        out[cid]["bonus"] += bonus or 0
        out[cid]["by_method"][method] = cash or 0
    return dict(out)


def intercompany(db: Session, start: datetime, end: datetime) -> list[dict]:
    """ยอดที่บริษัทเจ้าของก้อน (payer) ต้องจ่ายบริษัทที่ให้บริการ (payee) ในช่วงเวลา
    แยกที่มาของยอด: เงินจริง / โปรแบบ issuer (ส่วนโบนัส) และหักกลบเป็นยอดสุทธิต่อคู่บริษัท
    """
    rows = db.execute(
        select(Allocation.issuer_company_id, Allocation.service_company_id, Allocation.cost_bearer,
               func.sum(Allocation.cash_used), func.sum(Allocation.bonus_used), func.sum(Allocation.settle_amount))
        .where(Allocation.created_at >= start, Allocation.created_at < end,
               Allocation.issuer_company_id != Allocation.service_company_id)
        .group_by(Allocation.issuer_company_id, Allocation.service_company_id, Allocation.cost_bearer)
    ).all()
    gross: dict[tuple[int, int], dict] = defaultdict(lambda: {"cash_part": 0, "issuer_bonus_part": 0, "total": 0})
    for payer, payee, bearer, cash, bonus, settle in rows:
        g = gross[(payer, payee)]
        g["cash_part"] += cash or 0
        if bearer == BEARER_ISSUER:
            g["issuer_bonus_part"] += bonus or 0
        g["total"] += settle or 0

    names = {c.id: c.name for c in db.execute(select(Company)).scalars()}
    out, seen = [], set()
    for (a, b) in gross:
        pair = tuple(sorted((a, b)))
        if pair in seen:
            continue
        seen.add(pair)
        ab, ba = gross.get((a, b)), gross.get((b, a))
        net = (ab["total"] if ab else 0) - (ba["total"] if ba else 0)
        payer, payee = (a, b) if net >= 0 else (b, a)
        out.append({
            "payer_id": payer, "payer": names.get(payer), "payee_id": payee, "payee": names.get(payee),
            "net": abs(net),
            "gross": {f"{names.get(a)} -> {names.get(b)}": ab, f"{names.get(b)} -> {names.get(a)}": ba},
        })
    return out
