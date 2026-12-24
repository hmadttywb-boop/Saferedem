"""بيانات تجريبية للعرض فقط. كل الأسماء وهمية ومعلّمة «تجريبي».  python seed.py"""
import secrets, sys
from datetime import date, timedelta

from core import CITIES, connect, hash_pw, init_db, result_hash, UPLOADS

PASSWORD = "Demo12345!"


def main():
    init_db()
    con = connect()
    if con.execute("SELECT count(*) FROM users").fetchone()[0]:
        sys.exit("قاعدة البيانات غير فارغة، لم تُضف أي بيانات.")

    def ins(table, **kw):
        return con.execute(f"INSERT INTO {table}({','.join(kw)}) VALUES({','.join('?' * len(kw))})", list(kw.values())).lastrowid

    def user(email, name, role, city):
        return ins("users", email=email + "@demo.ly", name=name + " (تجريبي)", role=role, city=city,
                   phone="0910000000", password=hash_pw(PASSWORD), is_demo=1)

    d = lambda n: str(date.today() - timedelta(days=n))
    user("admin", "مدير النظام", "admin", "طرابلس")
    f1 = user("farmer", "مزارع الجفارة", "farmer", "العزيزية")
    f2 = user("farmer2", "مزارع الجبل الأخضر", "farmer", "البيضاء")
    trader = user("trader", "تاجر جملة", "trader", "طرابلس")
    rest = user("restaurant", "مطعم الساحل", "restaurant", "بنغازي")
    lab = user("lab", "مختبر الفحص", "lab", "طرابلس")
    store = user("storage", "شركة التبريد", "storage", "طرابلس")
    user("ngo", "جمعية الخير", "ngo", "طرابلس")

    farms = {}
    for uid, name, city in ((f1, "مزرعة تجريبية - الجفارة", "العزيزية"), (f2, "مزرعة تجريبية - الجبل الأخضر", "البيضاء")):
        farms[uid] = ins("farms", user_id=uid, name=name, city=city, lat=CITIES[city][0], lng=CITIES[city][1], area_ha=6)

    crops = []
    for farmer, kind, variety, qty, price, age in (
            (f1, "طماطم", "روما", 1800, 2.5, 4), (f1, "خيار", "محلي", 600, 3, 2), (f1, "بطاطا", "سبونتا", 5000, 2, 8),
            (f2, "تمور", "دقلة", 900, 12, 15), (f2, "عنب", "محلي", 400, 7, 1), (f2, "برتقال", "أبو سرة", 1500, 3.5, 5)):
        crops.append(ins("crops", farm_id=farms[farmer], batch_code=secrets.token_hex(8), crop_type=kind, variety=variety,
                         qty_kg=qty, price=price, harvest_date=d(age), min_order_kg=20))

    # فحص تجريبي واحد مع تقرير واضح أنه تجريبي
    (UPLOADS / "demo-report.pdf").write_bytes(b"%PDF-1.4\n% DEMO REPORT - NOT A REAL LAB RESULT\n%%EOF")
    req = ins("lab_requests", crop_id=crops[0], lab_id=lab, status="completed", sample_code="DEMO-001", sampled_on=d(3))
    items = [("مادة تجريبية أ", 0.02, 0.5, "mg/kg"), ("مادة تجريبية ب", 0.01, 0.1, "mg/kg")]
    res = ins("lab_results", request_id=req, version=1, tested_on=d(2), conclusion="conform", standard="مرجع تجريبي - ليس معياراً فعلياً",
              report="demo-report.pdf", created_by=lab, hash=result_hash(req, 1, items))
    for s, m, lim, unit in items:
        ins("result_items", result_id=res, substance=s, measured=m, limit_value=lim, unit=unit)

    ins("warehouses", user_id=store, name="مخزن تبريد تجريبي", city="طرابلس", lat=32.85, lng=13.3, capacity_kg=20000,
        used_outside_kg=4000, fee=0.03, temp_min=2, temp_max=8, crop_types="طماطم,خيار,عنب,برتقال,تمور,فلفل")
    ins("recurring", buyer_id=rest, crop_type="برتقال", qty_kg=50, max_price=4, every_days=7,
        next_date=str(date.today() + timedelta(days=3)))
    ins("favorites", buyer_id=trader, farmer_id=f1)
    con.commit()
    print("تمت إضافة البيانات التجريبية. كلمة المرور لكل الحسابات:", PASSWORD)
    print("admin@demo.ly farmer@demo.ly farmer2@demo.ly trader@demo.ly restaurant@demo.ly lab@demo.ly storage@demo.ly ngo@demo.ly")


if __name__ == "__main__":
    main()
