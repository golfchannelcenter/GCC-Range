"""ทดสอบ API หน้าเคาน์เตอร์และหลังบ้านแบบครบขั้นตอน"""
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from app.db import get_db
from app.main import app
from app.models import Bay, Product, Promotion
from app.security import hash_password, make_token
from tests.conftest import baht


@pytest.fixture()
def api(world):
    db = world["db"]
    world["mgr_ri"].password_hash = hash_password("manager1234")
    db.add(Promotion(name="10k+2k", branch_id=None, cost_bearer="shared", min_topup=baht(10_000),
                     bonus_fixed=baht(2_000), starts_at=datetime(2020, 1, 1)))
    for b in (world["b_ri"], world["b_bk"]):
        db.add_all(Bay(branch_id=b.id, number=i) for i in range(1, 4))
        db.add(Product(branch_id=b.id, kind="hour", name="1 ชม.", price=baht(300), minutes=60))
        db.add(Product(branch_id=b.id, kind="tray", name="ถาด 100", price=baht(200), minutes=90, balls=100))
    db.commit()

    def _db():
        yield db
    app.dependency_overrides[get_db] = _db
    client = TestClient(app)

    def call(who, method, path, **kw):
        r = client.request(method, path, headers={"Authorization": "Bearer " + make_token(world[who])}, **kw)
        return r
    yield call
    app.dependency_overrides.clear()


def ok(r):
    assert r.status_code == 200, r.text
    return r.json()


def products(api, who):
    return {p["kind"]: p for p in ok(api(who, "GET", "/api/counter/context"))["products"]}


def bays(api, who):
    return {b["number"]: b for b in ok(api(who, "GET", "/api/counter/bays"))}


def test_full_counter_day(api, world):
    member_id = world["member"].id
    r = api("staff_ri", "POST", "/api/counter/topups", json={"member_id": member_id, "cash": baht(10_000), "method": "cash"})
    assert r.status_code == 400 and "เปิดกะ" in r.json()["detail"]

    ok(api("staff_ri", "POST", "/api/counter/shift/open", json={"opening_cash": baht(1_000)}))
    t = ok(api("staff_ri", "POST", "/api/counter/topups",
               json={"member_id": member_id, "cash": baht(10_000), "method": "cash"}))
    assert t["bonus"] == baht(2_000) and t["receipt_no"].startswith("RI-RC")

    p = products(api, "staff_ri")
    b = bays(api, "staff_ri")
    s = ok(api("staff_ri", "POST", "/api/counter/sales",
               json={"product_id": p["hour"]["id"], "qty": 2, "pay": "wallet", "member_id": member_id,
                     "bay_id": b[1]["id"]}))
    assert [d["kind"] for d in s["docs"]] == ["TX"] and s["docs"][0]["amount"] == baht(500)  # 600 x 10/12
    assert s["balance"]["golf_available"] == baht(11_400)
    sess = bays(api, "staff_ri")[1]["session"]
    assert sess and 7100 < sess["seconds_left"] <= 7200

    r = api("staff_ri", "POST", "/api/counter/sales",
            json={"product_id": p["tray"]["id"], "pay": "cash", "bay_id": b[1]["id"]})
    assert r.status_code == 400 and "ใช้อยู่" in r.json()["detail"]

    ok(api("staff_ri", "POST", "/api/counter/sales",
           json={"product_id": p["hour"]["id"], "pay": "wallet", "member_id": member_id,
                 "extend_session_id": sess["id"]}))
    assert bays(api, "staff_ri")[1]["session"]["seconds_left"] > 10_700

    walkin = ok(api("staff_ri", "POST", "/api/counter/sales",
                    json={"product_id": p["tray"]["id"], "pay": "cash", "bay_id": b[2]["id"],
                          "customer_label": "walk-in"}))
    assert walkin["docs"][0]["kind"] == "TX" and walkin["docs"][0]["vat"] == 1308  # 200 บาท รวม VAT

    r = api("staff_ri", "POST", f"/api/counter/sales/{walkin['id']}/void", json={"reason": "ลูกค้าเปลี่ยนใจ"})
    assert r.status_code == 403
    r = api("staff_ri", "POST", f"/api/counter/sales/{walkin['id']}/void",
            json={"reason": "ลูกค้าเปลี่ยนใจ", "approver_username": "m1", "approver_password": "ผิด"})
    assert r.status_code == 403
    v = ok(api("staff_ri", "POST", f"/api/counter/sales/{walkin['id']}/void",
               json={"reason": "ลูกค้าเปลี่ยนใจ", "approver_username": "m1", "approver_password": "manager1234"}))
    assert v["docs"][0]["kind"] == "CN" and v["docs"][0]["amount"] == -baht(200)
    assert bays(api, "staff_ri")[2]["session"] is None

    closed = ok(api("staff_ri", "POST", "/api/counter/shift/close", json={"counted_cash": baht(11_000)}))
    assert closed["expected_cash"] == baht(11_000) and closed["diff"] == 0  # 1,000 + 10,000 (ขาย+คืน 200 หักกันเอง)

    now = datetime.now()
    rep = ok(api("admin", "GET", f"/api/admin/reports/month?year={now.year}&month={now.month}"))
    # ใบกำกับภาษี: กระเป๋า 500 + ต่อเวลา 250 + walk-in 200 - ใบลดหนี้ 200 = 750 · ส่วนลด 100 + 50
    assert rep["revenue"]["RI Co"]["revenue"] == baht(750) and rep["revenue"]["RI Co"]["discount"] == baht(150)


def test_cross_branch_use_issues_tax_doc_from_lot_company(api, world):
    member_id = world["member"].id
    ok(api("staff_ri", "POST", "/api/counter/shift/open", json={}))
    ok(api("staff_ri", "POST", "/api/counter/topups", json={"member_id": member_id, "cash": baht(10_000), "method": "transfer"}))
    ok(api("staff_bk", "POST", "/api/counter/shift/open", json={}))
    p = products(api, "staff_bk")
    s = ok(api("staff_bk", "POST", "/api/counter/sales",
               json={"product_id": p["hour"]["id"], "pay": "wallet", "member_id": member_id,
                     "bay_id": bays(api, "staff_bk")[3]["id"]}))
    assert s["docs"][0]["doc_no"].startswith("RI-TX") and s["docs"][0]["company_id"] == world["ri"].id
    now = datetime.now()
    rep = ok(api("admin", "GET", f"/api/admin/reports/month?year={now.year}&month={now.month}"))
    [row] = rep["intercompany"]
    assert row["payer"] == "RI Co" and row["payee"] == "BK Co" and row["net"] == baht(250)
    csv = api("admin", "GET", f"/api/admin/reports/taxdocs.csv?year={now.year}&month={now.month}&company_id={world['ri'].id}")
    assert csv.status_code == 200 and "RI-TX" in csv.text


def test_permissions(api, world):
    assert api("staff_ri", "GET", "/api/admin/users").status_code == 403
    assert api("mgr_ri", "GET", f"/api/admin/products?branch_id={world['b_bk'].id}").status_code == 403
    r = api("mgr_ri", "POST", "/api/admin/products",
            json={"branch_id": world["b_ri"].id, "kind": "ball", "name": "รายลูก", "price": 300, "minutes": 60, "balls": 1})
    assert r.status_code == 200
    r = api("mgr_ri", "POST", "/api/admin/promotions",
            json={"name": "โปรสาขา", "branch_id": world["b_ri"].id, "cost_bearer": "shared", "bonus_fixed": 100})
    assert ok(r)["cost_bearer"] == "issuer"
    # admin ใช้หน้าเคาน์เตอร์ต้องระบุสาขา
    assert api("admin", "GET", "/api/counter/context").status_code == 400
    assert api("admin", "GET", f"/api/counter/context?branch_id={world['b_bk'].id}").status_code == 200
    # พนักงานส่ง branch_id ของสาขาอื่นมา ระบบยังใช้สาขาของตัวเอง
    ctx = ok(api("staff_ri", "GET", f"/api/counter/context?branch_id={world['b_bk'].id}"))
    assert ctx["branch"]["id"] == world["b_ri"].id
