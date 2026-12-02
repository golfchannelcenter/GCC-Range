import random

import pytest
from sqlalchemy import func, select

from app import wallet
from app.models import (BEARER_ISSUER, BEARER_SHARED, USE_GOLF, USE_VENDY, Allocation, Member, Promotion, Topup,
                        WalletLot)
from app.promotions import create_promotion, update_promotion
from app.settlement import deferred_revenue, intercompany, revenue_by_company
from app.wallet import WalletError
from tests.conftest import baht

FAR = None


def promo(w, **kw):
    """โปร 10,000 ได้ 2,000 แบบเฉลี่ย (ค่าเริ่มต้น)"""
    args = dict(user=w["admin"], name="เติม 10,000 ได้ 2,000", branch_id=None, cost_bearer=BEARER_SHARED,
                min_topup=baht(10_000), bonus_fixed=baht(2_000), starts_at=__import__("datetime").datetime(2020, 1, 1))
    args.update(kw)
    return create_promotion(w["db"], **args)


def topup(w, amount, branch="b_ri", staff="staff_ri", **kw):
    return wallet.topup(w["db"], member=w["member"], branch=w[branch], staff=w[staff], cash=baht(amount),
                        method="cash", **kw)


def charge(w, amount, use=USE_GOLF, branch="b_ri", **kw):
    return wallet.charge(w["db"], member=w["member"], branch=w[branch], amount=baht(amount), use=use, **kw)


# ---------------------------------------------------------------- top-up

def test_topup_applies_best_promotion_and_numbers_receipts(world):
    promo(world)
    promo(world, name="เติม 5,000 ได้ 500", min_topup=baht(5_000), bonus_fixed=baht(500))
    t1 = topup(world, 10_000)
    t2 = topup(world, 5_000)
    t3 = topup(world, 100, branch="b_bk", staff="staff_bk")
    assert (t1.bonus, t2.bonus, t3.bonus) == (baht(2_000), baht(500), 0)
    assert t1.receipt_no.startswith("RI-RC") and t1.receipt_no.endswith("00001")
    assert t2.receipt_no.endswith("00002")
    assert t3.receipt_no.startswith("BK-RC") and t3.receipt_no.endswith("00001")
    assert wallet.balance(world["db"], world["member"].id) == {
        "cash": baht(15_100), "bonus": baht(2_500), "golf_available": baht(17_600), "vendy_available": baht(15_100)}


def test_staff_cannot_topup_other_branch_or_pick_invalid_promo(world):
    p = promo(world)
    with pytest.raises(WalletError):
        topup(world, 100, branch="b_bk", staff="staff_ri")
    with pytest.raises(WalletError):
        topup(world, 500, promotion_id=p.id)  # ยอดไม่ถึงขั้นต่ำ


def test_branch_promotion_only_applies_at_its_branch(world):
    promo(world, user=world["mgr_bk"], name="โปรบางแค", branch_id=world["b_bk"].id, min_topup=0, bonus_fixed=baht(50))
    assert topup(world, 1_000).bonus == 0
    assert topup(world, 1_000, branch="b_bk", staff="staff_bk").bonus == baht(50)


# ---------------------------------------------------------------- charge

def test_golf_charge_splits_proportionally_and_revenue_is_cash_part(world):
    promo(world)
    topup(world, 10_000)
    c = charge(world, 1_200)
    [a] = c.allocations
    assert (a.cash_used, a.bonus_used, a.revenue, a.settle_amount) == (baht(1_000), baht(200), baht(1_000), 0)


def test_vendy_uses_cash_only(world):
    promo(world)
    topup(world, 10_000)
    c = charge(world, 9_000, use=USE_VENDY)
    assert (c.allocations[0].cash_used, c.allocations[0].bonus_used) == (baht(9_000), 0)
    bal = wallet.balance(world["db"], world["member"].id)
    assert bal["vendy_available"] == baht(1_000) and bal["golf_available"] == baht(3_000)
    with pytest.raises(WalletError):
        charge(world, 1_500, use=USE_VENDY)
    charge(world, 3_000)  # โบนัสยังใช้ตีกอล์ฟได้
    assert wallet.balance(world["db"], world["member"].id)["golf_available"] == 0


def test_fifo_across_lots(world):
    topup(world, 100)
    topup(world, 300, branch="b_bk", staff="staff_bk")
    c = charge(world, 250, branch="b_bk")
    assert [(a.issuer_company_id, a.cash_used) for a in c.allocations] == [
        (world["ri"].id, baht(100)), (world["bk"].id, baht(150))]


def test_insufficient_balance_changes_nothing(world):
    topup(world, 100)
    world["db"].commit()
    with pytest.raises(WalletError):
        charge(world, 100.01)
    world["db"].rollback()
    assert wallet.balance(world["db"], world["member"].id)["cash"] == baht(100)


# ---------------------------------------------------------------- cross-company settlement

def test_cross_company_shared_promo_settles_cash_part(world):
    promo(world)
    topup(world, 10_000)
    a = charge(world, 1_200, branch="b_bk").allocations[0]
    assert a.issuer_company_id == world["ri"].id and a.service_company_id == world["bk"].id
    assert (a.revenue, a.settle_amount) == (baht(1_000), baht(1_000))


def test_cross_company_issuer_promo_settles_full_credit(world):
    promo(world, cost_bearer=BEARER_ISSUER)
    topup(world, 10_000)
    a = charge(world, 1_200, branch="b_bk").allocations[0]
    assert (a.revenue, a.settle_amount, a.cost_bearer) == (baht(1_000), baht(1_200), BEARER_ISSUER)


def test_intercompany_report_nets_both_directions(world, past):
    from datetime import datetime
    promo(world)
    topup(world, 10_000)                                   # ก้อนรามอินทรา
    topup(world, 1_000, branch="b_bk", staff="staff_bk")   # ก้อนบางแค (ใช้ทีหลังตาม FIFO)
    charge(world, 1_200, branch="b_bk")    # RI ค้าง BK 1,000
    charge(world, 10_800, branch="b_bk")   # ใช้ก้อน RI หมด: RI ค้าง BK เพิ่ม 9,000
    charge(world, 500, branch="b_ri")      # ก้อน BK ใช้ที่ RI: BK ค้าง RI 500
    start, end = datetime(2000, 1, 1), datetime(2100, 1, 1)
    [row] = intercompany(world["db"], start, end)
    assert (row["payer_id"], row["payee_id"], row["net"]) == (world["ri"].id, world["bk"].id, baht(9_500))
    rev = revenue_by_company(world["db"], start, end)
    assert rev[world["ri"].id]["revenue"] == baht(10_000) and rev[world["ri"].id]["discount"] == baht(2_000)
    assert rev[world["bk"].id]["revenue"] == baht(500)
    assert deferred_revenue(world["db"])[world["bk"].id] == {"cash": baht(500), "bonus": 0}


# ---------------------------------------------------------------- reversals / voids

def test_reverse_charge_restores_exact_buckets_once(world):
    promo(world)
    topup(world, 10_000)
    c = charge(world, 1_234.56, branch="b_bk", staff=world["staff_bk"])
    with pytest.raises(WalletError):
        wallet.reverse_charge(world["db"], original=c, approver=world["staff_bk"], reason="จอเสีย")
    with pytest.raises(WalletError):
        wallet.reverse_charge(world["db"], original=c, approver=world["mgr_ri"], reason="ผิดสาขา")
    r = wallet.reverse_charge(world["db"], original=c, approver=world["mgr_bk"], reason="จอเสีย")
    assert r.amount == -c.amount and sum(a.settle_amount for a in r.allocations) == -sum(
        a.settle_amount for a in c.allocations)
    assert wallet.balance(world["db"], world["member"].id) == {
        "cash": baht(10_000), "bonus": baht(2_000), "golf_available": baht(12_000), "vendy_available": baht(10_000)}
    with pytest.raises(WalletError):
        wallet.reverse_charge(world["db"], original=c, approver=world["mgr_bk"], reason="ซ้ำ")
    with pytest.raises(WalletError):
        wallet.reverse_charge(world["db"], original=r, approver=world["mgr_bk"], reason="กลับรายการคืน")


def test_void_topup_only_when_untouched(world):
    t1 = topup(world, 500)
    t2 = topup(world, 500)
    with pytest.raises(WalletError):
        wallet.void_topup(world["db"], topup_row=t1, approver=world["staff_ri"], reason="กดผิด")
    charge(world, 100)  # ตัดจาก t1 (FIFO)
    with pytest.raises(WalletError):
        wallet.void_topup(world["db"], topup_row=t1, approver=world["mgr_ri"], reason="กดผิด")
    wallet.void_topup(world["db"], topup_row=t2, approver=world["mgr_ri"], reason="กดผิด")
    assert wallet.balance(world["db"], world["member"].id)["cash"] == baht(400)


# ---------------------------------------------------------------- promotions

def test_manager_promo_forced_to_own_branch_and_issuer(world):
    p = promo(world, user=world["mgr_ri"], branch_id=world["b_ri"].id, cost_bearer=BEARER_SHARED)
    assert p.cost_bearer == BEARER_ISSUER
    with pytest.raises(WalletError):
        promo(world, user=world["mgr_ri"], branch_id=world["b_bk"].id)
    with pytest.raises(WalletError):
        promo(world, user=world["mgr_ri"], branch_id=None)
    with pytest.raises(WalletError):
        promo(world, user=world["staff_ri"])


def test_promo_rules_lock_after_first_use(world):
    from datetime import datetime
    p = promo(world, ends_at=datetime(2099, 1, 1))
    update_promotion(world["db"], user=world["admin"], promo=p, bonus_fixed=baht(2_500))  # ยังไม่มีใครใช้ แก้ได้
    topup(world, 10_000)
    with pytest.raises(WalletError):
        update_promotion(world["db"], user=world["admin"], promo=p, bonus_fixed=baht(3_000))
    with pytest.raises(WalletError):
        update_promotion(world["db"], user=world["admin"], promo=p, ends_at=datetime(2100, 1, 1))
    update_promotion(world["db"], user=world["admin"], promo=p, ends_at=datetime(2098, 1, 1))
    update_promotion(world["db"], user=world["admin"], promo=p, active=False)
    assert topup(world, 10_000).bonus == 0


# ---------------------------------------------------------------- invariants

@pytest.mark.parametrize("seed", range(5))
def test_random_operations_keep_every_satang(world, seed):
    """สุ่มเติม/ตัด/คืนเงินหลายร้อยครั้ง แล้วตรวจว่าเงินทุกสตางค์ตรง"""
    rnd = random.Random(seed)
    db = world["db"]
    promo(world, name="แปลก", min_topup=baht(333.33), bonus_fixed=baht(7.77), bonus_percent_bp=1_337)
    promo(world, name="issuer", min_topup=baht(1_000), bonus_fixed=baht(150), cost_bearer=BEARER_ISSUER)
    charges = []
    for _ in range(300):
        op = rnd.random()
        br, st = rnd.choice([("b_ri", "staff_ri"), ("b_bk", "staff_bk")])
        if op < 0.25:
            topup(world, rnd.randint(1, 300_000) / 100, branch=br, staff=st)
        else:
            use = USE_VENDY if rnd.random() < 0.2 else USE_GOLF
            bal = wallet.balance(db, world["member"].id)
            avail = bal["vendy_available" if use == USE_VENDY else "golf_available"]
            if avail <= 0:
                continue
            amt = rnd.randint(1, avail)
            charges.append(wallet.charge(db, member=world["member"], branch=world[br], amount=amt, use=use))
            if rnd.random() < 0.1:
                c = rnd.choice(charges)
                if c.reversal_of_id is None and not db.execute(
                        select(func.count()).where(__import__("app").models.Charge.reversal_of_id == c.id)).scalar():
                    mgr = world["mgr_ri"] if c.branch_id == world["b_ri"].id else world["mgr_bk"]
                    wallet.reverse_charge(db, original=c, approver=mgr, reason="test")
    db.commit()
    for lot in db.execute(select(WalletLot)).scalars():
        used_cash, used_bonus, rev = db.execute(
            select(func.coalesce(func.sum(Allocation.cash_used), 0), func.coalesce(func.sum(Allocation.bonus_used), 0),
                   func.coalesce(func.sum(Allocation.revenue), 0)).where(Allocation.lot_id == lot.id)).one()
        assert 0 <= lot.cash_remaining <= lot.cash and 0 <= lot.bonus_remaining <= lot.bonus
        assert used_cash == lot.cash - lot.cash_remaining == rev
        assert used_bonus == lot.bonus - lot.bonus_remaining
    total_topup = db.execute(select(func.sum(Topup.cash))).scalar()
    total_rev = db.execute(select(func.sum(Allocation.revenue))).scalar()
    total_def = sum(v["cash"] for v in deferred_revenue(db).values())
    assert total_rev + total_def == total_topup
