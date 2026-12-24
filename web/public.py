"""الصفحات العامة، الحسابات، السوق، التحقق، QR، الخريطة، واجهات API."""
import hmac, os
from datetime import datetime

from flask import Response, abort, flash, g, jsonify, redirect, render_template, request, send_from_directory, session, url_for
from reportlab.graphics.barcode import qrencoder
from werkzeug.security import check_password_hash

from core import *
from forecast import analyze_all


def platform_stats():
    return {
        "farmers": val("SELECT count(*) FROM users WHERE role='farmer' AND status='active'"),
        "crops": val("SELECT count(*) FROM crops WHERE status='available' AND qty_kg-sold_kg-donated_kg-lost_kg>0"),
        "deals": val("SELECT count(*) FROM orders WHERE status='completed'"),
        "saved": saved_kg(),
    }


def saved_kg():
    """المنقذ من التلف: كميات مسجلة كفائض وبيعت، إضافة إلى التبرعات المستلمة."""
    return (val("""SELECT sum(o.qty_kg) FROM orders o JOIN crops c ON c.id=o.crop_id
                   WHERE o.status='completed' AND c.surplus=1""")
            + val("SELECT sum(qty_kg) FROM donations WHERE status IN('received','distributed')"))


def market_rows(limit=None):
    sql, args = CROP_SQL + "WHERE c.status='available' AND c.qty_kg-c.sold_kg-c.donated_kg-c.lost_kg>0", []
    a = request.args
    if a.get("type"):
        sql += " AND c.crop_type=?"; args.append(a["type"])
    if a.get("city"):
        sql += " AND f.city=?"; args.append(a["city"])
    if a.get("seller", "").isdigit():
        sql += " AND f.user_id=?"; args.append(int(a["seller"]))
    for key, cond in (("max_price", " AND c.price<=?"), ("min_qty", " AND c.qty_kg-c.sold_kg-c.donated_kg-c.lost_kg>=?")):
        try:
            if a.get(key):
                args.append(float(a[key])); sql += cond
        except ValueError:
            pass
    order = {"price": "c.price", "harvest": "c.harvest_date DESC"}.get(a.get("sort"), "c.id DESC")
    rows = [(c, safety(c["id"])) for c in q(sql + " ORDER BY " + order, *args)]
    rows = [(c, s) for c, s in rows if s[0] != "fail" and (not a.get("safety") or s[0] == a["safety"])]
    return rows[:limit] if limit else rows


@app.route("/")
def home():
    return render_template("home.html", stats=platform_stats(), latest=market_rows(6))


@app.route("/market")
def market():
    return render_template("market.html", rows=market_rows())


@app.route("/crop/<int:cid>")
def crop_page(cid):
    c = get_crop(cid)
    mine = g.user and (g.user["id"] == c["farmer_id"] or g.user["role"] == "admin")
    if c["status"] != "available" and not mine:
        abort(404)
    fav = g.user and one("SELECT 1 FROM favorites WHERE buyer_id=? AND farmer_id=?", g.user["id"], c["farmer_id"])
    return render_template("crop.html", c=c, s=safety(cid), sellable=sellable(c), fav=fav)


@app.route("/uploads/<name>")
def uploaded(name):
    """صور المنتجات عامة؛ المستندات وتقارير الفحص حسب الصلاحية."""
    if not one("SELECT 1 FROM crops WHERE photo=?", name):
        u = g.user
        doc = one("""SELECT d.crop_id, d.uploader_id FROM documents d WHERE filename=?""", name)
        rep = one("""SELECT l.crop_id, l.lab_id uploader_id FROM lab_results r JOIN lab_requests l ON l.id=r.request_id
                     WHERE r.report=?""", name)
        row = doc or rep
        if not row or not u:
            abort(404)
        c = get_crop(row["crop_id"])
        lab = one("SELECT 1 FROM lab_requests WHERE crop_id=? AND lab_id=?", c["id"], u["id"])
        if not (u["role"] == "admin" or u["id"] in (c["farmer_id"], row["uploader_id"]) or lab):
            abort(403)
    return send_from_directory(UPLOADS, name)


# ---------------- التحقق و QR ----------------
def public_url(path):
    return os.environ.get("PUBLIC_BASE_URL", request.host_url).rstrip("/") + path


def qr_svg(data, size=220):
    code = qrencoder.QRCode(None, qrencoder.QRErrorCorrectLevel.M)
    code.addData(data)
    code.make()
    n = code.getModuleCount()
    path = "".join(f"M{x+4},{y+4}h1v1h-1z" for y in range(n) for x in range(n) if code.isDark(y, x))
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {n+8} {n+8}" width="{size}" height="{size}" '
            f'shape-rendering="crispEdges"><rect width="100%" height="100%" fill="#fff"/><path d="{path}" fill="#000"/></svg>')


def batch(code):
    c = one(CROP_SQL + "WHERE c.batch_code=?", code)
    if not c:
        abort(404)
    return c


@app.route("/qr/<code>.svg")
def qr_image(code):
    batch(code)
    return Response(qr_svg(public_url(f"/verify/{code}")), mimetype="image/svg+xml")


@app.route("/verify")
def verify_search():
    code = request.args.get("code", "").strip()
    if code:
        return redirect(url_for("verify", code=code))
    return render_template("verify.html", c=None)


@app.route("/verify/<code>")
def verify(code):
    c = batch(code)
    status = safety(c["id"])
    results = q("""SELECT r.*, u.name lab, l.sample_code, l.sampled_on FROM lab_results r JOIN lab_requests l ON l.id=r.request_id
                   JOIN users u ON u.id=l.lab_id WHERE l.crop_id=? ORDER BY l.id DESC, r.version DESC""", c["id"])
    items = {r["id"]: q("SELECT * FROM result_items WHERE result_id=?", r["id"]) for r in results}
    pests = q("SELECT * FROM pesticides WHERE crop_id=? ORDER BY applied_on", c["id"])
    return render_template("verify.html", c=c, s=status, results=results, items=items, pests=pests,
                           phi=phi_violation(c), url=public_url(f"/verify/{code}"))


# ---------------- الحسابات ----------------
def sign_in(u):
    session.clear()
    session.permanent = True
    session["uid"], session["pv"] = u["id"], u["password"][-12:]


def valid_password(p):
    if len(p) < 8 or p.isdigit() or p.isalpha():
        raise Invalid("كلمة المرور: 8 خانات على الأقل وتجمع بين حروف وأرقام")
    return p


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        role = choice("role", "نوع الحساب", [r for r in ROLES if r != "admin"])
        email = text("email", "البريد").lower()
        if "@" not in email or "." not in email.split("@")[-1]:
            raise Invalid("البريد الإلكتروني غير صحيح")
        if one("SELECT 1 FROM users WHERE email=?", email):
            raise Invalid("هذا البريد مسجل مسبقاً")
        phone = text("phone", "الهاتف", maxlen=20)
        if not phone.replace("+", "").replace(" ", "").isdigit():
            raise Invalid("رقم الهاتف غير صحيح")
        status = "pending" if role in NEEDS_APPROVAL else "active"
        uid = run("INSERT INTO users(name,email,phone,password,role,city,status) VALUES(?,?,?,?,?,?,?)",
                  text("name", "الاسم", maxlen=80), email, phone, hash_pw(valid_password(request.form.get("password", ""))),
                  role, choice("city", "المدينة", CITIES), status)
        if status == "pending":
            notify_admins(f"حساب جديد بانتظار الاعتماد: {ROLES[role]}", "/admin/users")
        sign_in(one("SELECT * FROM users WHERE id=?", uid))
        flash("تم إنشاء حسابك" + (" وهو بانتظار اعتماد الإدارة" if status == "pending" else ""), "ok")
        return redirect(url_for("dashboard"))
    return render_template("auth.html", mode="register")


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        key = f"{request.remote_addr}|{email}"
        if throttled(key):
            raise Invalid("محاولات كثيرة، انتظر 10 دقائق")
        u = one("SELECT * FROM users WHERE email=?", email)
        if not u or u["status"] == "suspended" or not check_password_hash(u["password"], request.form.get("password", "")):
            failed(key)
            raise Invalid("بيانات الدخول غير صحيحة أو الحساب موقوف")
        sign_in(u)
        nxt = request.args.get("next", "")
        safe = nxt.startswith("/") and not nxt.startswith(("//", "/\\"))
        return redirect(nxt if safe else url_for("dashboard"))
    return render_template("auth.html", mode="login")


@app.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("home"))


@app.route("/account", methods=["GET", "POST"])
@role_required()
def account():
    if request.method == "POST":
        if request.form.get("do") == "password":
            if not check_password_hash(g.user["password"], request.form.get("old", "")):
                raise Invalid("كلمة المرور الحالية غير صحيحة")
            run("UPDATE users SET password=? WHERE id=?", hash_pw(valid_password(request.form.get("password", ""))), g.user["id"])
            sign_in(one("SELECT * FROM users WHERE id=?", g.user["id"]))
        elif request.form.get("do") == "complaint":
            run("INSERT INTO complaints(user_id,subject,body) VALUES(?,?,?)", g.user["id"],
                text("subject", "الموضوع"), text("body", "التفاصيل", maxlen=2000))
            notify_admins("شكوى جديدة", "/admin/complaints")
        else:
            run("UPDATE users SET name=?, phone=?, city=? WHERE id=?", text("name", "الاسم", maxlen=80),
                text("phone", "الهاتف", maxlen=20), choice("city", "المدينة", CITIES), g.user["id"])
        flash("تم الحفظ", "ok")
        return redirect(url_for("account"))
    return render_template("account.html", complaints=q("SELECT * FROM complaints WHERE user_id=? ORDER BY id DESC", g.user["id"]),
                           dues=q("SELECT * FROM transactions WHERE user_id=? ORDER BY id DESC LIMIT 50", g.user["id"]),
                           sub=one("SELECT * FROM subscriptions WHERE user_id=? AND end>=? ORDER BY end DESC", g.user["id"], str(today())))


@app.post("/subscribe")
@role_required("farmer", *BUYERS)
def subscribe():
    lock()
    if one("SELECT 1 FROM subscriptions WHERE user_id=? AND end>=?", g.user["id"], str(today())):
        raise Invalid("لديك اشتراك سارٍ")
    kind = "sub_farmer" if g.user["role"] == "farmer" else "sub_buyer"
    price = setting(kind)
    sid = run("INSERT INTO subscriptions(user_id,price,start,end) VALUES(?,?,?,?)", g.user["id"], price,
              str(today()), str(today() + timedelta(days=30)))
    charge(kind, g.user["id"], price, price, f"sub:{sid}")
    flash("تم تسجيل الاشتراك، ويظهر المبلغ ضمن المستحقات", "ok")
    return redirect(url_for("account"))


@app.route("/notifications", methods=["GET", "POST"])
@role_required()
def notifications():
    if request.method == "POST":
        run("UPDATE notifications SET is_read=1 WHERE user_id=?", g.user["id"])
        return redirect(url_for("notifications"))
    return render_template("notifications.html",
                           rows=q("SELECT * FROM notifications WHERE user_id=? ORDER BY id DESC LIMIT 100", g.user["id"]))


@app.route("/forecast")
@role_required("farmer", "admin")
def forecast_page():
    return render_template("forecast.html", rows=analyze_all(g.user["id"] if g.user["role"] == "farmer" else None))


# ---------------- الخريطة ----------------
def map_points():
    a, pts = request.args, []

    def add(layer, name, city, lat, lng, link="", crops=()):
        if a.get("city") and city != a["city"]:
            return
        if a.get("region") and CITIES.get(city, (0, 0, ""))[2] != a["region"]:
            return
        if a.get("type") and a["type"] not in crops:
            return
        if a.get("layer") and a["layer"] != layer:
            return
        pts.append({"layer": layer, "name": name, "city": city, "lat": lat, "lng": lng, "link": link})

    for f in q("SELECT f.* FROM farms f JOIN users u ON u.id=f.user_id WHERE u.status='active'"):
        types = [r[0] for r in q("SELECT DISTINCT crop_type FROM crops WHERE farm_id=?", f["id"])]
        add("farm", f["name"], f["city"], f["lat"], f["lng"], f"/market?seller={f['user_id']}", types)
    for c, _ in [(c, None) for c in q(CROP_SQL + "WHERE c.status='available' AND c.qty_kg-c.sold_kg-c.donated_kg-c.lost_kg>0")]:
        if safety(c["id"])[0] != "fail":
            add("crop", f"{c['crop_type']} - {c['remaining']:g} كجم", c["city"], c["lat"], c["lng"], f"/crop/{c['id']}", [c["crop_type"]])
    for w in q("SELECT w.* FROM warehouses w JOIN users u ON u.id=w.user_id WHERE w.active=1 AND u.status='active'"):
        add("store", w["name"], w["city"], w["lat"], w["lng"], "", w["crop_types"].split(","))
    for u in q("SELECT name,city,role FROM users WHERE status='active' AND role IN('lab','trader','restaurant')"):
        if u["city"] not in CITIES:
            continue
        lat, lng, _ = CITIES[u["city"]]
        if u["role"] == "lab":
            add("lab", u["name"], u["city"], lat, lng)
        elif g.user:  # خصوصية: المشترون للمسجلين فقط وعلى مستوى المدينة
            add("buyer", u["name"], u["city"], lat, lng)
    return pts


# حدود تقريبية لليبيا (خط طول، خط عرض) للرسم التوضيحي فقط
BORDER = [(11.5, 33.17), (12.4, 32.9), (13.2, 32.9), (15.2, 32.4), (15.7, 31.4), (18, 30.8), (19.6, 30.3), (20.1, 30.9),
          (20, 32.1), (21.1, 32.8), (22.3, 32.95), (23.1, 32.6), (25, 31.6), (25, 22), (25, 20), (24, 20), (24, 19.5),
          (16, 23.4), (15, 23), (14.2, 22.6), (13.5, 23.2), (12, 23.5), (11.6, 24.3), (10.3, 24.6), (10, 25.3),
          (9.4, 26.1), (9.9, 27.8), (9.8, 29.4), (9.3, 30.1), (10.1, 30.7), (10.6, 32), (11.5, 33.17)]


def project(lng, lat):
    return round((lng - 9) * 55, 1), round((33.6 - lat) * 62, 1)


@app.route("/map")
def map_page():
    # المحاصيل تُزاح قليلاً حتى لا تغطي نقطة المزرعة
    offset = {"crop": (7, -7), "buyer": (-7, 7), "lab": (7, 7)}
    pts = map_points()
    for p in pts:
        x, y = project(p["lng"], p["lat"])
        dx, dy = offset.get(p["layer"], (0, 0))
        p["x"], p["y"] = x + dx, y + dy
    outline = " ".join(f"{x},{y}" for x, y in (project(*v) for v in BORDER))
    labels = [(n, *project(CITIES[n][1], CITIES[n][0])) for n in ("طرابلس", "بنغازي", "سبها", "الكفرة", "سرت", "غدامس")]
    return render_template("map.html", pts=pts, outline=outline, labels=labels,
                           regions=sorted({v[2] for v in CITIES.values()}))


# ---------------- API ----------------
@app.get("/api/v1/crops")
def api_crops():
    return jsonify([{"id": c["id"], "type": c["crop_type"], "variety": c["variety"], "city": c["city"],
                     "available_kg": c["remaining"], "price_lyd": c["price"], "harvest_date": c["harvest_date"],
                     "verification": s[0], "batch": c["batch_code"]} for c, s in market_rows()])


@app.get("/api/v1/verify/<code>")
def api_verify(code):
    c = batch(code)
    s = safety(c["id"])
    r = s[2]
    return jsonify(farm=c["farm"], crop=c["crop_type"], harvest_date=c["harvest_date"], status=s[0], status_text=s[1],
                   lab=r and r["lab"], tested_on=r and r["tested_on"],
                   items=[dict(i) for i in q("SELECT substance,measured,limit_value,unit FROM result_items WHERE result_id=?", r["id"])] if r else [])


@app.get("/api/v1/map")
def api_map():
    return jsonify(map_points())


@app.post("/api/v1/readings")
def api_readings():
    """استقبال قراءات حساسات الحرارة والرطوبة. يتطلب متغير البيئة SENSOR_API_KEY."""
    key = os.environ.get("SENSOR_API_KEY")
    if not key or not hmac.compare_digest(request.headers.get("X-API-Key", "").encode(), key.encode()):
        return jsonify(error="unauthorized"), 401
    d = request.get_json(silent=True) or {}
    try:
        c = batch(str(d["batch"]))
        temp = float(d["temp"])
        hum = None if d.get("humidity") is None else float(d["humidity"])
        assert -10 <= temp <= 60 and (hum is None or 0 <= hum <= 100)
    except (KeyError, ValueError, TypeError, AssertionError):
        return jsonify(error="invalid"), 400
    run("INSERT INTO readings(crop_id,temp,humidity,source) VALUES(?,?,?,'sensor')", c["id"], temp, hum)
    return jsonify(ok=True), 201
