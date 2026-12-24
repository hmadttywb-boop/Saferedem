"""SAFE CROP - نقطة التشغيل:  python app.py"""
import os, sys
from getpass import getpass

from flask import g, render_template

from core import CITIES, ROLES, app, csrf_token, hash_pw, init_db, connect, one, q, today, val
import public, farmer, roles, admin, selfupdate  # noqa: F401  (تسجيل المسارات)

init_db()


DONATION = {"offered": "معروض", "requested": "طلبته جمعية", "approved": "موافق عليه", "received": "مستلم",
            "distributed": "موزع", "cancelled": "ملغى", "refused": "رُفض الاستلام"}
BOOKING = {"requested": "بانتظار الموافقة", "approved": "موافق عليه", "stored": "مخزن", "released": "خرج",
           "rejected": "مرفوض", "cancelled": "ملغى"}
app.jinja_env.globals.update(
    DONATION=DONATION, BOOKING=BOOKING, CITIES=CITIES,
    q_donations=lambda cid: q("SELECT d.*, u.name ngo FROM donations d LEFT JOIN users u ON u.id=d.ngo_id WHERE crop_id=? ORDER BY d.id DESC", cid),
    q_bookings=lambda cid: q("SELECT b.*, w.name FROM bookings b JOIN warehouses w ON w.id=b.warehouse_id WHERE crop_id=? ORDER BY b.id DESC", cid))


@app.context_processor
def common():
    u = g.get("user")
    return dict(user=u, ROLES=ROLES, CITIES=CITIES, csrf=csrf_token, today=str(today()),
                crop_types=q("SELECT * FROM crop_types"),
                unread=val("SELECT count(*) FROM notifications WHERE user_id=? AND is_read=0", u["id"]) if u else 0,
                demo=bool(one("SELECT 1 FROM users WHERE is_demo=1")))


@app.template_filter("n")
def fmt(v):
    return f"{v:,.2f}".rstrip("0").rstrip(".") if isinstance(v, (int, float)) else v


@app.errorhandler(400)
@app.errorhandler(403)
@app.errorhandler(404)
@app.errorhandler(413)
def error(e):
    msg = {403: "ليست لديك صلاحية لهذه الصفحة", 404: "الصفحة غير موجودة", 413: "حجم الملف أكبر من 8 ميجابايت"}.get(e.code, e.description)
    return render_template("error.html", code=e.code, msg=msg), e.code


if __name__ == "__main__":
    if sys.argv[1:] == ["create-admin"]:
        name, email = input("الاسم: "), input("البريد: ").strip().lower()
        pw = getpass("كلمة المرور (10 خانات على الأقل): ")
        if len(pw) < 10:
            sys.exit("كلمة المرور قصيرة")
        with connect() as con:
            con.execute("INSERT INTO users(name,email,password,role) VALUES(?,?,?,'admin')", (name, email, hash_pw(pw)))
        print("تم إنشاء المدير")
    else:
        app.run(host=os.environ.get("HOST", "127.0.0.1"), port=int(os.environ.get("PORT", 5000)))
