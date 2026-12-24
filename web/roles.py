"""لوحات التحكم، المشتري، المختبر، التخزين، الجمعيات."""
from flask import abort, flash, g, redirect, render_template, request, url_for

from core import *
from farmer import ORDER_STATUS, create_order, done, free_capacity
from forecast import analyze_all, send_alerts

ORDERS_SQL = """SELECT o.*, c.crop_type, f.user_id farmer_id, fu.name seller, bu.name buyer FROM orders o
 JOIN crops c ON c.id=o.crop_id JOIN farms f ON f.id=c.farm_id JOIN users fu ON fu.id=f.user_id JOIN users bu ON bu.id=o.buyer_id """
CONTRACTS_SQL = """SELECT k.*, b.name buyer, f.name seller FROM contracts k JOIN users b ON b.id=k.buyer_id
 JOIN users f ON f.id=k.farmer_id """


def run_recurring(buyer_id=None):
    """ينشئ طلباً لكل توريد دوري حان موعده، بأرخص دفعة مناسبة."""
    made = 0
    lock()
    sql = "SELECT r.* FROM recurring r JOIN users u ON u.id=r.buyer_id WHERE r.active=1 AND u.status='active' AND next_date<=?"
    args = [str(today())]
    if buyer_id:
        sql, args = sql + " AND r.buyer_id=?", args + [buyer_id]
    for r in q(sql, *args):
        cand = q(CROP_SQL + "WHERE c.crop_type=? AND c.status='available' AND c.price<=? ORDER BY c.price", r["crop_type"], r["max_price"])
        pick = next((c for c in cand if sellable(c) and c["remaining"] >= r["qty_kg"] >= c["min_order_kg"]
                     and (not r["farmer_id"] or c["farmer_id"] == r["farmer_id"])), None)
        if pick:
            create_order(pick, r["buyer_id"], r["qty_kg"], pick["price"], "توريد دوري")
            run("UPDATE recurring SET next_date=? WHERE id=?", str(today() + timedelta(days=r["every_days"])), r["id"])
            made += 1
    return made


@app.route("/dashboard")
@role_required()
def dashboard():
    u, role = g.user, g.user["role"]
    if u["status"] != "active":
        return render_template("pending.html")
    if role == "farmer":
        send_alerts()
        crops = q(CROP_SQL + "WHERE f.user_id=? ORDER BY c.id DESC", u["id"])
        sales = q("""SELECT c.crop_type label, sum(o.qty_kg*o.price) v FROM orders o JOIN crops c ON c.id=o.crop_id
                     JOIN farms f ON f.id=c.farm_id WHERE f.user_id=? AND o.status='completed' GROUP BY 1""", u["id"])
        return render_template("farmer.html", farms=q("SELECT * FROM farms WHERE user_id=?", u["id"]),
                               crops=[(c, safety(c["id"])) for c in crops], alerts=analyze_all(u["id"]), sales=sales,
                               orders=q(ORDERS_SQL + "WHERE f.user_id=? ORDER BY o.id DESC", u["id"]), ost=ORDER_STATUS,
                               contracts=q(CONTRACTS_SQL + "WHERE k.farmer_id=? ORDER BY k.id DESC", u["id"]))
    if role in BUYERS:
        run_recurring(u["id"])
        return render_template(
            "buyer.html", ost=ORDER_STATUS,
            orders=q(ORDERS_SQL + "WHERE o.buyer_id=? ORDER BY o.id DESC", u["id"]),
            favorites=q("SELECT u.id,u.name,u.city,u.phone FROM favorites x JOIN users u ON u.id=x.farmer_id WHERE buyer_id=?", u["id"]),
            suppliers=q("""SELECT u.id,u.name,u.city,count(c.id) n FROM users u JOIN farms f ON f.user_id=u.id
                        LEFT JOIN crops c ON c.farm_id=f.id AND c.status='available' WHERE u.status='active'
                        AND (u.name LIKE ? OR f.city LIKE ?) GROUP BY u.id LIMIT 30""",
                        f"%{request.args.get('s','')}%", f"%{request.args.get('s','')}%"),
            recurring=q("SELECT r.*, u.name seller FROM recurring r LEFT JOIN users u ON u.id=r.farmer_id WHERE buyer_id=? AND active=1", u["id"]),
            farmers=q("SELECT id,name FROM users WHERE role='farmer' AND status='active'"),
            contracts=q(CONTRACTS_SQL + "WHERE k.buyer_id=? ORDER BY k.id DESC", u["id"]),
            spend=q("""SELECT c.crop_type label, sum(o.qty_kg*o.price) v FROM orders o JOIN crops c ON c.id=o.crop_id
                       WHERE o.buyer_id=? AND o.status='completed' GROUP BY 1""", u["id"]))
    if role == "lab":
        rows = q("""SELECT l.*, c.crop_type, c.batch_code, c.harvest_date, f.name farm, f.city,
                    (SELECT max(version) FROM lab_results WHERE request_id=l.id) version FROM lab_requests l
                    JOIN crops c ON c.id=l.crop_id JOIN farms f ON f.id=c.farm_id WHERE l.lab_id=? ORDER BY l.id DESC""", u["id"])
        return render_template("lab.html", rows=rows)
    if role == "storage":
        stores = q("SELECT * FROM warehouses WHERE user_id=?", u["id"])
        return render_template(
            "storage.html", stores=[(w, free_capacity(w, today(), today())) for w in stores],
            bookings=q("""SELECT b.*, w.name warehouse, c.crop_type, f.name farm, fu.name farmer, fu.phone FROM bookings b
                JOIN warehouses w ON w.id=b.warehouse_id JOIN crops c ON c.id=b.crop_id JOIN farms f ON f.id=c.farm_id
                JOIN users fu ON fu.id=f.user_id WHERE w.user_id=? ORDER BY b.id DESC""", u["id"]))
    if role == "ngo":
        sql = """SELECT d.*, c.crop_type, c.batch_code, f.name farm, f.city, fu.phone FROM donations d JOIN crops c ON c.id=d.crop_id
                 JOIN farms f ON f.id=c.farm_id JOIN users fu ON fu.id=f.user_id """
        offers = [d for d in q(sql + "WHERE d.status='offered' ORDER BY d.id DESC") if not donation_blockers(get_crop(d["crop_id"]))]
        return render_template("ngo.html", offers=offers, mine=q(sql + "WHERE d.ngo_id=? ORDER BY d.id DESC", u["id"]))
    return redirect(url_for("admin_home"))


# ---------------- المشتري ----------------
@app.post("/favorite/<int:farmer_id>")
@role_required(*BUYERS)
def favorite(farmer_id):
    if not one("SELECT 1 FROM users WHERE id=? AND role='farmer'", farmer_id):
        abort(404)
    if one("SELECT 1 FROM favorites WHERE buyer_id=? AND farmer_id=?", g.user["id"], farmer_id):
        run("DELETE FROM favorites WHERE buyer_id=? AND farmer_id=?", g.user["id"], farmer_id)
    else:
        run("INSERT INTO favorites VALUES(?,?)", g.user["id"], farmer_id)
    return done("تم تحديث قائمة الموردين المفضلين")


def farmer_choice(required):
    v = request.form.get("farmer_id", "")
    if not v and not required:
        return None
    if not one("SELECT 1 FROM users WHERE id=? AND role='farmer' AND status='active'", v):
        raise Invalid("اختر مورداً")
    return int(v)


def crop_type_choice():
    return choice("crop_type", "نوع المحصول", [r[0] for r in q("SELECT name FROM crop_types")])


@app.post("/recurring")
@role_required(*BUYERS)
def recurring():
    if request.form.get("stop"):
        run("UPDATE recurring SET active=0 WHERE id=? AND buyer_id=?", request.form["stop"], g.user["id"])
        return done("أوقف التوريد الدوري")
    run("INSERT INTO recurring(buyer_id,crop_type,farmer_id,qty_kg,max_price,every_days,next_date) VALUES(?,?,?,?,?,?,?)",
        g.user["id"], crop_type_choice(), farmer_choice(False), number("qty", "الكمية", 1, 1e7),
        number("max_price", "أقصى سعر", 0.01, 1e6), int(number("every_days", "كل كم يوم", 1, 365)),
        str(day("next_date", "أول موعد", future_only=True)))
    return done("تمت جدولة التوريد")


@app.post("/contracts")
@role_required("farmer", *BUYERS)
def contracts():
    cid = request.form.get("id")
    if cid:
        lock()
        k = one("SELECT * FROM contracts WHERE id=?", cid)
        if not k or g.user["id"] not in (k["buyer_id"], k["farmer_id"]):
            abort(404)
        do = request.form.get("do")
        if do == "accept" and k["status"] == "proposed" and g.user["id"] == k["farmer_id"]:
            run("UPDATE contracts SET status='active' WHERE id=?", cid)
            periods = (date.fromisoformat(k["end"]) - date.fromisoformat(k["start"])).days // k["every_days"] + 1
            total = periods * k["qty_kg"] * k["price"]
            charge("contract", k["buyer_id"], total, total * setting("contract_pct") / 100, f"contract:{cid}")
        elif do == "reject" and k["status"] == "proposed" and g.user["id"] == k["farmer_id"]:
            run("UPDATE contracts SET status='rejected' WHERE id=?", cid)
        elif do == "cancel" and k["status"] in ("proposed", "active"):
            run("UPDATE contracts SET status='cancelled' WHERE id=?", cid)
        else:
            raise Invalid("الإجراء غير متاح")
        notify(k["buyer_id"] if g.user["id"] == k["farmer_id"] else k["farmer_id"], "تحديث على عقد توريد", "/dashboard")
        return done("تم تحديث العقد")
    if g.user["role"] not in BUYERS:
        abort(403)
    farmer = farmer_choice(True)
    start, end = day("start", "بداية العقد", future_only=True), day("end", "نهاية العقد", future_only=True)
    if end <= start:
        raise Invalid("نهاية العقد يجب أن تكون بعد بدايته")
    run("INSERT INTO contracts(buyer_id,farmer_id,crop_type,qty_kg,price,every_days,start,end) VALUES(?,?,?,?,?,?,?,?)",
        g.user["id"], farmer, crop_type_choice(), number("qty", "الكمية", 1, 1e7), number("price", "السعر", 0.01, 1e6),
        int(number("every_days", "كل كم يوم", 1, 365)), str(start), str(end))
    notify(farmer, "عرض عقد توريد جديد", "/dashboard")
    return done("أرسل عرض العقد للمزارع")


# ---------------- المختبر ----------------
@app.route("/lab/request/<int:rid>", methods=["GET", "POST"])
@role_required("lab")
def lab_request(rid):
    if request.method == "POST":
        lock()
    r = one("SELECT * FROM lab_requests WHERE id=? AND lab_id=?", rid, g.user["id"])
    if not r:
        abort(404)
    c = get_crop(r["crop_id"])
    history = q("SELECT * FROM lab_results WHERE request_id=? ORDER BY version DESC", rid)
    if request.method == "POST":
        do = request.form.get("do")
        if do == "accept" and r["status"] == "requested":
            run("UPDATE lab_requests SET status='accepted' WHERE id=?", rid)
        elif do == "reject" and r["status"] in ("requested", "accepted"):
            run("UPDATE lab_requests SET status='rejected' WHERE id=?", rid)
        elif do == "sample" and r["status"] == "accepted":
            sampled = day("sampled_on", "تاريخ أخذ العينة", past_only=True)
            if str(sampled) < c["harvest_date"]:
                raise Invalid("تاريخ العينة قبل الحصاد")
            run("UPDATE lab_requests SET status='sampled', sample_code=?, sampled_on=? WHERE id=?",
                text("sample_code", "رمز العينة", maxlen=50), str(sampled), rid)
        elif do == "result" and r["status"] in ("sampled", "completed"):
            save_result(r, c, history)
        else:
            raise Invalid("الإجراء غير متاح في هذه المرحلة")
        notify(c["farmer_id"], f"تحديث على طلب فحص {c['crop_type']}", f"/farmer/crop/{c['id']}")
        return done("تم الحفظ", "lab_request", rid=rid)
    items = {h["id"]: q("SELECT * FROM result_items WHERE result_id=?", h["id"]) for h in history}
    return render_template("lab_request.html", r=r, c=c, history=history, items=items,
                           pests=q("SELECT * FROM pesticides WHERE crop_id=?", c["id"]),
                           docs=q("SELECT * FROM documents WHERE crop_id=?", c["id"]))


def save_result(r, c, history):
    tested = day("tested_on", "تاريخ التحليل", past_only=True)
    if str(tested) < r["sampled_on"]:
        raise Invalid("تاريخ التحليل قبل أخذ العينة")
    standard = text("standard", "المرجع المعتمد للحدود")
    reason = text("reason", "سبب التصحيح", bool(history), 500)
    f = request.form
    rows = []
    for name, m, lim, unit in zip(f.getlist("substance"), f.getlist("measured"), f.getlist("limit"), f.getlist("unit")):
        if not (name.strip() or m.strip() or lim.strip()):
            continue
        if not name.strip() or not unit.strip():
            raise Invalid("أكمل اسم المادة والوحدة")
        rows.append((name.strip()[:100], number("", "القيمة المقاسة", 0, source=m), number("", "الحد المسموح", 0, source=lim), unit.strip()[:20]))
    if not rows:
        raise Invalid("أدخل مادة واحدة على الأقل")
    conclusion = choice("conclusion", "الحكم", ["conform", "nonconform"])
    if conclusion == "conform" and any(m > lim for _, m, lim, _ in rows):
        raise Invalid("لا يمكن الحكم بالمطابقة: توجد قيمة تتجاوز الحد")
    report = save_upload("report")
    if not report and not history:
        raise Invalid("أرفق تقرير الفحص الأصلي")
    report = report or history[0]["report"]
    version = history[0]["version"] + 1 if history else 1
    digest = result_hash(r["id"], version, tested, conclusion, standard, report, rows)
    resid = run("""INSERT INTO lab_results(request_id,version,tested_on,conclusion,standard,report,correction_reason,created_by,hash)
                   VALUES(?,?,?,?,?,?,?,?,?)""", r["id"], version, str(tested), conclusion, standard, report, reason or None, g.user["id"], digest)
    for row in rows:
        run("INSERT INTO result_items(result_id,substance,measured,limit_value,unit) VALUES(?,?,?,?,?)", resid, *row)
    if not history:
        run("UPDATE lab_requests SET status='completed' WHERE id=?", r["id"])
        fee = setting("verify_fee")
        charge("verification", c["farmer_id"], fee, fee, f"test:{r['id']}")
    if conclusion == "nonconform":
        run("UPDATE donations SET status='cancelled' WHERE crop_id=? AND status IN('offered','requested','approved')", c["id"])
        affected = q("SELECT * FROM orders WHERE crop_id=? AND status IN('pending','countered','accepted')", c["id"])
        for o in affected:
            if o["status"] == "accepted":
                run("UPDATE crops SET sold_kg=max(0,sold_kg-?) WHERE id=?", o["qty_kg"], c["id"])
            run("UPDATE orders SET status='cancelled' WHERE id=?", o["id"])
            notify(o["buyer_id"], f"ألغي الطلب #{o['id']}: نتيجة الفحص غير مطابقة", f"/order/{o['id']}")
        for o in q("SELECT * FROM orders WHERE crop_id=? AND status IN('shipped','completed')", c["id"]):
            notify(o["buyer_id"], f"تحذير: دفعة الطلب #{o['id']} غير مطابقة، لا تستخدمها وتواصل مع الإدارة", f"/verify/{c['batch_code']}")
        notify_admins(f"نتيجة غير مطابقة للدفعة {c['batch_code'][:8]}", f"/verify/{c['batch_code']}")
    audit(f"lab result request={r['id']} v{version} {conclusion}")


# ---------------- التخزين ----------------
@app.post("/warehouse")
@role_required("storage")
def warehouse():
    city, lat, lng = city_fields()
    known = [r[0] for r in q("SELECT name FROM crop_types")]
    types = [t for t in request.form.getlist("types") if t in known]
    if not types:
        raise Invalid("اختر نوع محصول واحداً على الأقل")
    cap = number("capacity_kg", "السعة", 1, 1e9)
    vals = (text("name", "اسم المخزن", maxlen=80), city, lat, lng, cap, number("used_outside_kg", "المشغول خارج المنصة", 0, cap),
            number("fee", "الرسوم", 0, 1e4), number("temp_min", "أدنى حرارة", -40, 40, required=False),
            number("temp_max", "أعلى حرارة", -40, 40, required=False), ",".join(types), 1 if request.form.get("active") else 0)
    wid = request.form.get("id")
    cols = "name,city,lat,lng,capacity_kg,used_outside_kg,fee,temp_min,temp_max,crop_types,active"
    if wid:
        if not one("SELECT 1 FROM warehouses WHERE id=? AND user_id=?", wid, g.user["id"]):
            abort(404)
        run(f"UPDATE warehouses SET {','.join(x + '=?' for x in cols.split(','))} WHERE id=?", *vals, wid)
    else:
        run(f"INSERT INTO warehouses({cols},user_id) VALUES({','.join('?' * 12)})", *vals, g.user["id"])
    return done("تم حفظ المخزن")


@app.post("/booking/<int:bid>")
@role_required("storage", "farmer")
def booking(bid):
    lock()
    b = one("""SELECT b.*, w.user_id owner, w.capacity_kg, w.used_outside_kg, f.user_id farmer FROM bookings b
        JOIN warehouses w ON w.id=b.warehouse_id JOIN crops c ON c.id=b.crop_id JOIN farms f ON f.id=c.farm_id WHERE b.id=?""", bid)
    if not b or g.user["id"] not in (b["owner"], b["farmer"]):
        abort(404)
    do, owner = request.form.get("do"), g.user["id"] == b["owner"]
    if do == "approve" and owner and b["status"] == "requested":
        w = one("SELECT * FROM warehouses WHERE id=?", b["warehouse_id"])
        if b["qty_kg"] > free_capacity(w, b["start"], b["end"]):
            raise Invalid("السعة لا تكفي")
        status = "approved"
    elif do == "reject" and owner and b["status"] == "requested":
        status = "rejected"
    elif do == "cancel" and b["status"] in ("requested", "approved"):
        status = "cancelled"
    elif do == "store" and owner and b["status"] == "approved":
        status = "stored"
        run("UPDATE crops SET storage='cold' WHERE id=?", b["crop_id"])
    elif do == "release" and owner and b["status"] == "stored":
        status = "released"
        actual = max(1, (today() - date.fromisoformat(b["start"])).days)
        planned = max(1, (date.fromisoformat(b["end"]) - date.fromisoformat(b["start"])).days)
        cost = round(b["cost"] / planned * actual, 2)
        run("UPDATE bookings SET released_on=?, cost=? WHERE id=?", str(today()), cost, bid)
        run("UPDATE crops SET storage='ambient' WHERE id=?", b["crop_id"])
        charge("storage", b["owner"], cost, cost * setting("storage_pct") / 100, f"booking:{bid}")
    else:
        raise Invalid("الإجراء غير متاح")
    run("UPDATE bookings SET status=? WHERE id=?", status, bid)
    notify(b["farmer"] if owner else b["owner"], f"تحديث حجز التخزين #{bid}", "/dashboard")
    return done("تم تحديث الحجز")


# ---------------- التوزيع الاجتماعي ----------------
@app.post("/donation/<int:did>")
@role_required("ngo", "farmer")
def donation(did):
    lock()
    d = one("SELECT * FROM donations WHERE id=?", did)
    if not d:
        abort(404)
    c = get_crop(d["crop_id"])
    do, uid = request.form.get("do"), g.user["id"]
    ngo, farmer = g.user["role"] == "ngo", uid == c["farmer_id"]
    mine = d["ngo_id"] == uid
    if not (farmer or (ngo and (mine or d["status"] == "offered"))):
        abort(404)
    if do in ("request", "approve", "receive", "distribute") and donation_blockers(c):
        raise Invalid("المنتج لم يعد مؤهلاً للتوزيع: " + "، ".join(donation_blockers(c)))
    if do == "request" and ngo and d["status"] == "offered":
        run("UPDATE donations SET status='requested', ngo_id=? WHERE id=?", uid, did)
        notify(c["farmer_id"], "طلبت جمعية استلام تبرعك", f"/farmer/surplus/{c['id']}")
    elif do == "approve" and farmer and d["status"] == "requested":
        if d["qty_kg"] > c["remaining"]:
            raise Invalid("الكمية لم تعد متاحة")
        run("UPDATE crops SET donated_kg=donated_kg+? WHERE id=?", d["qty_kg"], c["id"])
        run("UPDATE donations SET status='approved' WHERE id=?", did)
        notify(d["ngo_id"], "وافق المزارع على التبرع، يمكنك الاستلام", "/dashboard")
    elif do == "receive" and ngo and mine and d["status"] == "approved":
        if not request.form.get("checked"):
            raise Invalid("أكد فحص الجودة الظاهرية عند الاستلام")
        run("UPDATE donations SET status='received', received_on=?, inspection=? WHERE id=?",
            str(today()), text("inspection", "ملاحظات الفحص", maxlen=500), did)
    elif do == "distribute" and ngo and mine and d["status"] == "received":
        run("UPDATE donations SET status='distributed', distributed_on=?, beneficiaries=?, distribution_note=? WHERE id=?",
            str(today()), int(number("beneficiaries", "عدد المستفيدين", 1, 1e6)), text("note", "تفاصيل التوزيع", maxlen=500), did)
    elif do == "refuse" and ngo and mine and d["status"] == "approved":
        reason = text("inspection", "سبب الرفض", maxlen=500)
        run("UPDATE crops SET donated_kg=max(0,donated_kg-?) WHERE id=?", d["qty_kg"], c["id"])
        run("UPDATE donations SET status='refused', inspection=? WHERE id=?", reason, did)
        notify(c["farmer_id"], f"رفضت الجمعية الاستلام: {reason}", "/dashboard")
    elif do == "cancel" and farmer and d["status"] in ("offered", "requested", "approved"):
        if d["status"] == "approved":
            run("UPDATE crops SET donated_kg=max(0,donated_kg-?) WHERE id=?", d["qty_kg"], c["id"])
        run("UPDATE donations SET status='cancelled' WHERE id=?", did)
    else:
        raise Invalid("الإجراء غير متاح")
    flash("تم تحديث التبرع", "ok")
    return redirect(url_for("dashboard") if ngo else url_for("surplus", cid=c["id"]))
