"""اختبارات شاملة للمسارات:  python -m pytest -q"""
import io, os, re, sys, tempfile
from datetime import date, timedelta

import pytest

TMP = tempfile.mkdtemp()
os.environ["SAFECROP_DATA"] = TMP
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import seed  # noqa: E402
seed.main()
from app import app  # noqa: E402
from core import connect  # noqa: E402

TODAY = str(date.today())
SOON = str(date.today() + timedelta(days=30))
PDF = lambda: (io.BytesIO(b"%PDF-1.4 test"), "r.pdf")


def sql(s, *a):
    with connect() as c:
        return c.execute(s, a).fetchone()[0]


class User:
    def __init__(self, email=None):
        self.c = app.test_client()
        if email:
            r = self.post("/login", email=email + "@demo.ly", password=seed.PASSWORD)
            assert r.status_code == 302

    def get(self, url, code=200):
        r = self.c.get(url)
        assert r.status_code == code, (url, r.status_code)
        return r.get_data(as_text=True)

    def post(self, url, **data):
        self.c.get("/login")
        with self.c.session_transaction() as s:
            token = s.setdefault("csrf", "t")
        r = self.c.post(url, data={"csrf": token, **data}, content_type="multipart/form-data")
        assert r.status_code < 400 or r.status_code in (403, 404), (url, r.status_code)
        return r

    def flash(self, url, **data):
        self.post(url, **data)
        with self.c.session_transaction() as s:
            return " ".join(m for _, m in s.pop("_flashes", []))


@pytest.fixture(scope="module")
def u():
    return {n: User(n) for n in "admin farmer farmer2 trader restaurant lab storage ngo".split()}


def test_every_page_renders(u):
    anon = User()
    code = sql("SELECT batch_code FROM crops WHERE id=1")
    for url in ["/", "/market?type=طماطم&max_price=9&min_qty=1&safety=ok&sort=price", "/crop/1", "/verify", f"/verify/{code}",
                f"/qr/{code}.svg", "/map", "/map?region=الغرب&layer=farm", "/login", "/register", "/api/v1/crops",
                f"/api/v1/verify/{code}", "/api/v1/map"]:
        anon.get(url)
    pages = {"farmer": ["/dashboard", "/farmer/crop/1", "/farmer/surplus/1", "/forecast", "/account", "/notifications", "/map"],
             "trader": ["/dashboard", "/crop/1", "/account"], "restaurant": ["/dashboard"],
             "lab": ["/dashboard", "/lab/request/1"], "storage": ["/dashboard"], "ngo": ["/dashboard"],
             "admin": ["/admin", "/forecast", "/admin/finance", "/admin/finance?export=1"] + [
                 f"/admin/{s}" for s in ("users", "crops", "orders", "warehouses", "complaints", "settings", "audit")]}
    for who, urls in pages.items():
        for url in urls:
            u[who].get(url)


def test_permissions_and_csrf(u):
    u["trader"].get("/admin", 403)
    u["trader"].get("/farmer/crop/1", 403)
    u["farmer2"].get("/farmer/crop/1", 404)
    u["farmer2"].get("/uploads/demo-report.pdf", 403)
    u["lab"].get("/uploads/demo-report.pdf")
    assert u["farmer"].c.post("/farm", data={}).status_code == 400
    assert User().c.get("/dashboard").status_code == 302


def test_registration_needs_approval(u):
    x = User()
    x.post("/register", role="lab", name="مختبر جديد", phone="0912", city="طرابلس", email="new@x.ly", password="abcd12345")
    assert sql("SELECT status FROM users WHERE email='new@x.ly'") == "pending"
    assert "قيد المراجعة" in x.get("/dashboard")
    y = User()
    y.post("/register", role="admin", name="a", phone="1", city="طرابلس", email="h@x.ly", password="abcd12345")
    assert sql("SELECT count(*) FROM users WHERE email='h@x.ly'") == 0


def test_order_negotiation_and_commission(u):
    u["trader"].post("/order/new/1", qty="0.1", unit="ton", price="2")
    oid = sql("SELECT max(id) FROM orders")
    u["farmer"].post(f"/order/{oid}", do="counter", price="2.25")
    u["trader"].post(f"/order/{oid}", do="accept")
    assert sql("SELECT sold_kg FROM crops WHERE id=1") == 100
    u["farmer"].post(f"/order/{oid}", do="ship")
    u["trader"].post(f"/order/{oid}", do="receive")
    assert sql("SELECT status FROM orders WHERE id=?", oid) == "completed"
    assert sql("SELECT amount FROM transactions WHERE ref=?", f"order:{oid}") == pytest.approx(6.75)
    u["farmer2"].get(f"/order/{oid}", 404)
    assert "أكبر" in u["trader"].flash("/order/new/1", qty="99999", unit="kg")


def test_new_crop_and_validation(u):
    base = dict(farm_id="1", crop_type="فلفل", qty="1", unit="ton", price="4", harvest_date=TODAY, storage="ambient", transport="open")
    u["farmer"].post("/crops", photo=(io.BytesIO(b"\x89PNG\r\n\x1a\n0000"), "a.png"), **base)
    assert sql("SELECT qty_kg FROM crops ORDER BY id DESC LIMIT 1") == 1000
    n = sql("SELECT count(*) FROM crops")
    assert u["farmer"].flash("/crops", **{**base, "harvest_date": SOON})
    assert u["farmer"].flash("/crops", **{**base, "price": "nan"})
    assert u["farmer"].flash("/crops", photo=(io.BytesIO(b"<script>"), "a.png"), **base)
    assert sql("SELECT count(*) FROM crops") == n


def test_lab_flow_immutability_and_nonconform(u):
    cid = 2
    assert "غير مفحوص" in User().get(f"/verify/{sql('SELECT batch_code FROM crops WHERE id=?', cid)}")
    lab_id = sql("SELECT id FROM users WHERE email='lab@demo.ly'")
    u["farmer"].post(f"/farmer/crop/{cid}", do="test", lab_id=str(lab_id))
    rid = sql("SELECT max(id) FROM lab_requests")
    u["lab"].post(f"/lab/request/{rid}", do="accept")
    u["lab"].post(f"/lab/request/{rid}", do="sample", sample_code="S1", sampled_on=TODAY)
    res = dict(do="result", tested_on=TODAY, standard="ref", substance="x", measured="2", limit="1", unit="mg/kg")
    assert "تتجاوز" in u["lab"].flash(f"/lab/request/{rid}", conclusion="conform", report=PDF(), **res)
    u["trader"].post(f"/order/new/{cid}", qty="50", unit="kg")
    oid = sql("SELECT max(id) FROM orders")
    u["lab"].post(f"/lab/request/{rid}", conclusion="nonconform", report=PDF(), **res)
    assert sql("SELECT status FROM orders WHERE id=?", oid) == "cancelled"
    assert "غير متاح" in u["trader"].flash(f"/order/new/{cid}", qty="50", unit="kg")
    assert "غير مطابقة" in u["farmer"].flash(f"/farmer/surplus/{cid}", do="donate", qty="10")
    with pytest.raises(Exception, match="immutable"):
        with connect() as c:
            c.execute("UPDATE lab_results SET conclusion='conform'")
    assert "سبب التصحيح" in u["lab"].flash(f"/lab/request/{rid}", conclusion="nonconform", **res)
    u["lab"].post(f"/lab/request/{rid}", conclusion="nonconform", reason="خطأ إدخال", **res)
    assert sql("SELECT max(version) FROM lab_results WHERE request_id=?", rid) == 2


def test_donation_flow(u):
    assert "لا توجد نتيجة فحص" in u["farmer"].flash("/farmer/surplus/3", do="donate", qty="10")
    u["farmer"].post("/farmer/surplus/1", do="donate", qty="100")
    did = sql("SELECT max(id) FROM donations")
    u["ngo"].post(f"/donation/{did}", do="request")
    u["farmer"].post(f"/donation/{did}", do="approve")
    u["ngo"].post(f"/donation/{did}", do="receive", checked="on", inspection="سليم")
    u["ngo"].post(f"/donation/{did}", do="distribute", beneficiaries="40", note="أسر")
    assert sql("SELECT status FROM donations WHERE id=?", did) == "distributed"
    u["ngo"].get("/dashboard")


def test_pesticide_after_sample_makes_result_stale(u):
    u["farmer"].post("/farmer/crop/1", do="pesticide", name="م", applied_on=TODAY, phi_days="7")
    assert "يلزم فحص جديد" in User().get(f"/verify/{sql('SELECT batch_code FROM crops WHERE id=1')}")


def test_storage_and_fast_sale(u):
    u["farmer"].post("/farmer/surplus/1", do="store", warehouse_id="1", qty="200", days="10", start=TODAY)
    bid = sql("SELECT max(id) FROM bookings")
    assert sql("SELECT cost FROM bookings WHERE id=?", bid) == pytest.approx(60)
    for who, do in (("storage", "approve"), ("storage", "store"), ("storage", "release")):
        u[who].post(f"/booking/{bid}", do=do)
    assert sql("SELECT status FROM bookings WHERE id=?", bid) == "released"
    assert sql("SELECT count(*) FROM transactions WHERE kind='storage'") == 1
    u["farmer"].post("/farmer/surplus/1", do="quick", price="1.75")
    assert sql("SELECT price FROM crops WHERE id=1") == 1.75
    u["farmer"].get("/farmer/surplus/1")
    u["storage"].get("/dashboard")


def test_buyer_tools_subscription_complaint(u):
    r, f = u["restaurant"], u["farmer2"]
    r.post("/favorite/3")
    r.post("/recurring", crop_type="تمور", qty="30", max_price="20", every_days="7", next_date=TODAY)
    r.get("/dashboard")
    assert sql("SELECT count(*) FROM orders WHERE note='توريد دوري'") == 1
    fid = sql("SELECT id FROM users WHERE email='farmer2@demo.ly'")
    r.post("/contracts", farmer_id=str(fid), crop_type="عنب", qty="10", price="5", every_days="7", start=TODAY, end=SOON)
    kid = sql("SELECT max(id) FROM contracts")
    f.post("/contracts", id=str(kid), do="accept")
    assert sql("SELECT amount FROM transactions WHERE kind='contract'") == pytest.approx(5)
    f.post("/subscribe")
    f.post("/account", do="complaint", subject="س", body="ن")
    u["admin"].post("/admin/complaints", id="1", reply="تم")
    u["admin"].get("/admin/finance")
    r.get("/dashboard")
    f.get("/dashboard")


def test_sensor_api():
    c = app.test_client()
    assert c.post("/api/v1/readings", json={}).status_code == 401
    os.environ["SENSOR_API_KEY"] = "k"
    code = sql("SELECT batch_code FROM crops WHERE id=1")
    assert c.post("/api/v1/readings", json={"batch": code, "temp": 30}, headers={"X-API-Key": "k"}).status_code == 201


def test_qr_really_decodes():
    import cv2
    import numpy as np
    from public import qr_svg
    url = "http://example.ly/verify/0123456789abcdef"
    svg = qr_svg(url)
    n = int(re.search(r'viewBox="0 0 (\d+)', svg).group(1))
    img = np.full((n, n), 255, np.uint8)
    for x, y in re.findall(r"M(\d+),(\d+)h1", svg):
        img[int(y), int(x)] = 0
    img = cv2.resize(img, (n * 10, n * 10), interpolation=cv2.INTER_NEAREST)
    assert cv2.QRCodeDetector().detectAndDecode(img)[0] == url
