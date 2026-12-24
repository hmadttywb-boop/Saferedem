"""لوحة المزارع، إدارة الفائض، وطلبات الشراء والتفاوض."""
import math, secrets

from flask import abort, flash, g, redirect, render_template, request, url_for

from core import *
from forecast import analyze, analyze_all, suggest_buyers

UNITS = {"kg": 1, "ton": 1000}


def done(msg, endpoint="dashboard", **kw):
    flash(msg, "ok")
    return redirect(url_for(endpoint, **kw))


@app.post("/farm")
@role_required("farmer")
def save_farm():
    city, lat, lng = city_fields()
    vals = (text("name", "اسم المزرعة", maxlen=80), city, lat, lng,
            number("area_ha", "المساحة", 0, 1e6, required=False), text("description", "الوصف", False, 500))
    fid = request.form.get("id")
    if fid:
        if not one("SELECT 1 FROM farms WHERE id=? AND user_id=?", fid, g.user["id"]):
            abort(404)
        run("UPDATE farms SET name=?,city=?,lat=?,lng=?,area_ha=?,description=? WHERE id=?", *vals, fid)
    else:
        run("INSERT INTO farms(name,city,lat,lng,area_ha,description,user_id) VALUES(?,?,?,?,?,?,?)", *vals, g.user["id"])
    return done("تم حفظ بيانات المزرعة")


def qty_input():
    unit = UNITS[choice("unit", "الوحدة", UNITS)]
    return number("qty", "الكمية", 0.001, 1e7) * unit


@app.post("/crops")
@role_required("farmer")
def add_crop():
    farm = one("SELECT id FROM farms WHERE id=? AND user_id=?", request.form.get("farm_id"), g.user["id"])
    if not farm:
        raise Invalid("سجل مزرعتك أولاً")
    qty = qty_input()
    min_order = number("min_order_kg", "أقل طلب", 0.1, 1e7, required=False) or 1
    cid = run("""INSERT INTO crops(farm_id,batch_code,crop_type,variety,qty_kg,price,min_order_kg,harvest_date,storage,transport,photo)
                 VALUES(?,?,?,?,?,?,?,?,?,?,?)""", farm["id"], secrets.token_hex(8),
              choice("crop_type", "نوع المحصول", [r[0] for r in q("SELECT name FROM crop_types")]),
              text("variety", "الصنف", False, 80), qty, number("price", "السعر", 0.01, 1e6), min(min_order, qty),
              str(day("harvest_date", "تاريخ الحصاد", past_only=True)),
              choice("storage", "التخزين", ["ambient", "cold"]), choice("transport", "النقل", ["covered", "open", "refrigerated"]),
              save_upload("photo", images_only=True))
    return done("تمت إضافة الدفعة", "manage_crop", cid=cid)


@app.route("/farmer/crop/<int:cid>", methods=["GET", "POST"])
@role_required("farmer")
def manage_crop(cid):
    c = get_crop(cid, owner=True)
    if request.method == "POST":
        lock()
        c = get_crop(cid, owner=True)
        do = request.form.get("do")
        if do == "update":
            status = choice("status", "الحالة", ["available", "hidden", "unfit"])
            if c["status"] == "unfit" and status != "unfit":
                raise Invalid("لا يمكن إعادة عرض دفعة سُجلت غير صالحة")
            run("UPDATE crops SET price=?,status=?,storage=?,transport=?,surplus=? WHERE id=?",
                number("price", "السعر", 0.01, 1e6), status, choice("storage", "التخزين", ["ambient", "cold"]),
                choice("transport", "النقل", ["covered", "open", "refrigerated"]), 1 if request.form.get("surplus") else 0, cid)
            photo = save_upload("photo", images_only=True)
            if photo:
                run("UPDATE crops SET photo=? WHERE id=?", photo, cid)
        elif do in ("sold", "lost"):  # بيع خارج المنصة أو تالف
            kg = number("kg", "الكمية", 0.001, c["remaining"])
            run(f"UPDATE crops SET {do}_kg={do}_kg+? WHERE id=?", kg, cid)
        elif do == "pesticide":
            run("INSERT INTO pesticides(crop_id,name,ingredient,applied_on,dose,phi_days) VALUES(?,?,?,?,?,?)", cid,
                text("name", "اسم المبيد"), text("ingredient", "المادة الفعالة", False),
                str(day("applied_on", "تاريخ الاستخدام", past_only=True)), text("dose", "الجرعة", False),
                int(number("phi_days", "فترة الأمان", 0, 365)))
        elif do == "document":
            f = save_upload("file")
            if not f:
                raise Invalid("اختر ملفاً")
            run("INSERT INTO documents(crop_id,uploader_id,filename,title) VALUES(?,?,?,?)", cid, g.user["id"], f, text("title", "العنوان"))
        elif do == "reading":
            run("INSERT INTO readings(crop_id,temp,humidity,source) VALUES(?,?,?,'manual')", cid,
                number("temp", "الحرارة", -10, 60), number("humidity", "الرطوبة", 0, 100, required=False))
        elif do == "test":
            lab = one("SELECT id FROM users WHERE id=? AND role='lab' AND status='active'", request.form.get("lab_id"))
            if not lab:
                raise Invalid("اختر مختبراً معتمداً")
            if one("SELECT 1 FROM lab_requests WHERE crop_id=? AND status IN('requested','accepted','sampled')", cid):
                raise Invalid("يوجد طلب فحص جارٍ لهذه الدفعة")
            run("INSERT INTO lab_requests(crop_id,lab_id,notes) VALUES(?,?,?)", cid, lab["id"], text("notes", "ملاحظات", False, 500))
            notify(lab["id"], f"طلب فحص جديد: {c['crop_type']}", "/dashboard")
        else:
            abort(400)
        return done("تم الحفظ", "manage_crop", cid=cid)
    return render_template(
        "manage_crop.html", c=c, s=safety(cid), a=analyze(c), phi=phi_violation(c),
        pests=q("SELECT * FROM pesticides WHERE crop_id=? ORDER BY applied_on DESC", cid),
        docs=q("SELECT * FROM documents WHERE crop_id=? ORDER BY id DESC", cid),
        labs=q("SELECT id,name,city FROM users WHERE role='lab' AND status='active'"),
        tests=q("SELECT l.*, u.name lab FROM lab_requests l JOIN users u ON u.id=l.lab_id WHERE crop_id=? ORDER BY l.id DESC", cid))


def km(a, b, c, d):
    p = math.pi / 180
    h = 0.5 - math.cos((c - a) * p) / 2 + math.cos(a * p) * math.cos(c * p) * (1 - math.cos((d - b) * p)) / 2
    return round(12742 * math.asin(math.sqrt(h)))


def free_capacity(w, start, end):
    """السعة المتاحة خلال الفترة (تحفظياً: كل الحجوزات المتقاطعة)."""
    booked = val("""SELECT sum(qty_kg) FROM bookings WHERE warehouse_id=? AND (
        (status='approved' AND start<=? AND end>=?) OR status='stored')""", w["id"], str(end), str(start))
    return w["capacity_kg"] - w["used_outside_kg"] - booked


@app.route("/farmer/surplus/<int:cid>", methods=["GET", "POST"])
@role_required("farmer")
def surplus(cid):
    c = get_crop(cid, owner=True)
    a = analyze(c)
    if request.method == "POST":
        lock()
        c = get_crop(cid, owner=True)
        do = request.form.get("do")
        run("UPDATE crops SET surplus=1 WHERE id=?", cid)
        if do == "quick":
            if not sellable(c):
                raise Invalid("هذه الدفعة غير قابلة للعرض حالياً")
            price = number("price", "سعر التصريف", 0.01, 1e6)
            run("UPDATE crops SET price=? WHERE id=?", price, cid)
            n = 0
            for b in q("SELECT id FROM users WHERE role IN(?,?) AND status='active'", *BUYERS):
                if not one("SELECT 1 FROM notifications WHERE user_id=? AND link=? AND date(created_at)=date('now','localtime')",
                           b["id"], f"/crop/{cid}"):
                    notify(b["id"], f"عرض تصريف سريع: {c['crop_type']} {c['remaining']:g} كجم بسعر {price:g} د.ل ({c['city']})", f"/crop/{cid}")
                    n += 1
            return done(f"تم تحديث السعر وإشعار {n} من المشترين", "surplus", cid=cid)
        if do == "store":
            w = one("""SELECT w.* FROM warehouses w JOIN users u ON u.id=w.user_id
                       WHERE w.id=? AND w.active=1 AND u.status='active'""", request.form.get("warehouse_id"))
            if not w or c["crop_type"] not in w["crop_types"].split(","):
                raise Invalid("المخزن غير مناسب لهذا المحصول")
            qty = number("qty", "الكمية", 0.001, c["remaining"])
            start = day("start", "بداية التخزين", future_only=True)
            days = int(number("days", "المدة بالأيام", 1, 365))
            end = start + timedelta(days=days)
            booked = val("SELECT sum(qty_kg) FROM bookings WHERE crop_id=? AND status IN('requested','approved','stored')", cid)
            if qty + booked > c["remaining"] + 0.001:
                raise Invalid("الكمية مع الحجوزات السابقة تتجاوز المتبقي")
            if qty > free_capacity(w, start, end):
                raise Invalid("السعة المتاحة لا تكفي")
            cost = round(qty * days * w["fee"], 2)
            run("INSERT INTO bookings(warehouse_id,crop_id,qty_kg,start,end,cost) VALUES(?,?,?,?,?,?)",
                w["id"], cid, qty, str(start), str(end), cost)
            notify(w["user_id"], f"طلب حجز تخزين: {qty:g} كجم {c['crop_type']}", "/dashboard")
            return done(f"أُرسل طلب الحجز. التكلفة المحسوبة {cost:g} د.ل", "surplus", cid=cid)
        if do == "donate":
            blockers = donation_blockers(c)
            if blockers:
                raise Invalid("لا يمكن التبرع: " + "، ".join(blockers))
            offered = val("SELECT sum(qty_kg) FROM donations WHERE crop_id=? AND status IN('offered','requested')", cid)
            qty = number("qty", "الكمية", 0.001, c["remaining"])
            if qty + offered > c["remaining"] + 0.001:
                raise Invalid("الكمية المعروضة للتبرع تتجاوز المتبقي")
            run("INSERT INTO donations(crop_id,qty_kg) VALUES(?,?)", cid, qty)
            for n in q("SELECT id FROM users WHERE role='ngo' AND status='active'"):
                notify(n["id"], f"تبرع متاح: {qty:g} كجم {c['crop_type']} ({c['city']})", "/dashboard")
            return done("تم عرض الكمية على الجمعيات", "surplus", cid=cid)
        abort(400)
    stores = []
    for w in q("""SELECT w.* FROM warehouses w JOIN users u ON u.id=w.user_id WHERE w.active=1 AND u.status='active'"""):
        if c["crop_type"] in w["crop_types"].split(","):
            stores.append((w, free_capacity(w, today(), today()), km(c["lat"], c["lng"], w["lat"], w["lng"])))
    return render_template("surplus.html", c=c, a=a, stores=sorted(stores, key=lambda x: x[2]),
                           blockers=donation_blockers(c), buyers=suggest_buyers(c),
                           suggested=round(c["price"] * (1 - a["discount"] / 100), 2))


# ---------------- الطلبات والتفاوض ----------------
ORDER_STATUS = {"pending": "بانتظار المزارع", "countered": "عرض مقابل بانتظار المشتري", "accepted": "مقبول",
                "shipped": "تم الشحن", "completed": "مكتمل", "rejected": "مرفوض", "cancelled": "ملغى"}
ACTIONS = {  # (الطرف، الحالة) -> الإجراءات المسموحة
    ("seller", "pending"): ["accept", "counter", "reject"],
    ("buyer", "pending"): ["cancel"],
    ("buyer", "countered"): ["accept", "counter", "cancel"],
    ("seller", "countered"): ["reject"],
    ("seller", "accepted"): ["ship", "cancel"],
    ("buyer", "accepted"): ["cancel"],
    ("buyer", "shipped"): ["receive"],
}
ACTION_LABELS = {"accept": "قبول", "counter": "عرض سعر مقابل", "reject": "رفض", "cancel": "إلغاء",
                 "ship": "تأكيد الشحن", "receive": "تأكيد الاستلام", "create": "إنشاء الطلب"}


def create_order(crop, buyer_id, qty, price, note=""):
    if not sellable(crop):
        raise Invalid("المنتج غير متاح للبيع")
    if qty > crop["remaining"]:
        raise Invalid("الكمية المطلوبة أكبر من المتاح")
    if qty < min(crop["min_order_kg"], crop["remaining"]):
        raise Invalid(f"أقل كمية للطلب {crop['min_order_kg']:g} كجم")
    oid = run("INSERT INTO orders(crop_id,buyer_id,qty_kg,price,note) VALUES(?,?,?,?,?)", crop["id"], buyer_id, qty, price, note)
    run("INSERT INTO order_events(order_id,actor_id,action,price) VALUES(?,?,'create',?)", oid, buyer_id, price)
    notify(crop["farmer_id"], f"طلب شراء جديد: {qty:g} كجم {crop['crop_type']}", f"/order/{oid}")
    return oid


@app.post("/order/new/<int:cid>")
@role_required(*BUYERS)
def new_order(cid):
    lock()
    c = get_crop(cid)
    offer = number("price", "السعر المعروض", 0.01, 1e6, required=False) or c["price"]
    oid = create_order(c, g.user["id"], number("qty", "الكمية", 0.001, 1e7) * UNITS[choice("unit", "الوحدة", UNITS)],
                       offer, text("note", "ملاحظة", False, 500))
    return done("تم إرسال الطلب", "order", oid=oid)


@app.route("/order/<int:oid>", methods=["GET", "POST"])
@role_required("farmer", "admin", *BUYERS)
def order(oid):
    if request.method == "POST":
        lock()
    o = one("SELECT * FROM orders WHERE id=?", oid)
    if not o:
        abort(404)
    c = get_crop(o["crop_id"])
    side = "buyer" if g.user["id"] == o["buyer_id"] else "seller" if g.user["id"] == c["farmer_id"] else None
    if not side and g.user["role"] != "admin":
        abort(404)
    allowed = ACTIONS.get((side, o["status"]), [])
    if request.method == "POST":
        do = request.form.get("do")
        if do not in allowed:
            raise Invalid("الإجراء غير متاح في حالة الطلب الحالية")
        price, status = o["price"], o["status"]
        if do == "accept":
            if not sellable(c) or o["qty_kg"] > c["remaining"]:
                raise Invalid("الكمية لم تعد متاحة أو المنتج موقوف")
            run("UPDATE crops SET sold_kg=sold_kg+? WHERE id=?", o["qty_kg"], c["id"])
            status = "accepted"
        elif do == "counter":
            price = number("price", "السعر المقابل", 0.01, 1e6)
            status = "countered" if side == "seller" else "pending"
        elif do in ("reject", "cancel"):
            if o["status"] == "accepted":
                run("UPDATE crops SET sold_kg=max(0,sold_kg-?) WHERE id=?", o["qty_kg"], c["id"])
            status = "rejected" if do == "reject" else "cancelled"
        elif do == "ship":
            if safety(c["id"])[0] == "fail" or c["status"] == "unfit":
                raise Invalid("لا يمكن شحن دفعة غير مطابقة أو غير صالحة")
            status = "shipped"
        elif do == "receive":
            status = "completed"
            total = o["qty_kg"] * o["price"]
            charge("commission", c["farmer_id"], total, total * setting("commission_pct") / 100, f"order:{oid}")
            run("UPDATE orders SET completed_at=datetime('now','localtime') WHERE id=?", oid)
        run("UPDATE orders SET status=?, price=? WHERE id=?", status, price, oid)
        run("INSERT INTO order_events(order_id,actor_id,action,price) VALUES(?,?,?,?)", oid, g.user["id"], do, price)
        notify(o["buyer_id"] if side == "seller" else c["farmer_id"], f"تحديث الطلب #{oid}: {ORDER_STATUS[status]}", f"/order/{oid}")
        return done("تم تحديث الطلب", "order", oid=oid)
    events = q("SELECT e.*, u.name FROM order_events e JOIN users u ON u.id=e.actor_id WHERE order_id=? ORDER BY e.id", oid)
    return render_template("order.html", o=o, c=c, s=safety(c["id"]), events=events, allowed=allowed,
                           buyer=one("SELECT * FROM users WHERE id=?", o["buyer_id"]))
