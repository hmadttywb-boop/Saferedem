"""لوحة الإدارة والمالية."""
import csv, io

from flask import Response, abort, flash, g, redirect, render_template, request, url_for

from core import *
from farmer import ORDER_STATUS, done
from forecast import analyze_all, send_alerts
from public import saved_kg
from roles import CONTRACTS_SQL, ORDERS_SQL, run_recurring

KINDS = {"commission": "عمولة بيع", "sub_farmer": "اشتراك مزارع", "sub_buyer": "اشتراك تاجر/مطعم",
         "storage": "خدمات تخزين", "contract": "عقود توريد", "verification": "خدمات تحقق وفحص"}


@app.route("/admin")
@role_required("admin")
def admin_home():
    send_alerts()
    latest = [safety(r[0])[0] for r in q("SELECT id FROM crops")]
    rows = analyze_all()
    stats = [
        ("إجمالي المستخدمين", val("SELECT count(*) FROM users")),
        ("المزارعون", val("SELECT count(*) FROM users WHERE role='farmer'")),
        ("محاصيل متاحة", val("SELECT count(*) FROM crops WHERE status='available' AND qty_kg-sold_kg-donated_kg-lost_kg>0")),
        ("إجمالي الكميات (كجم)", val("SELECT sum(qty_kg) FROM crops")),
        ("مبيعات مكتملة", val("SELECT count(*) FROM orders WHERE status='completed'")),
        ("قيمة المبيعات (د.ل)", val("SELECT sum(qty_kg*price) FROM orders WHERE status='completed'")),
        ("فائض تقديري/مسجل (كجم)", sum((a["surplus"] if a["surplus"] is not None else
                                         a["crop"]["remaining"] if a["crop"]["surplus"] else 0) for a in rows)),
        ("أُنقذ من التلف (كجم)", saved_kg()),
        ("دفعات مفحوصة", sum(x in ("ok", "fail", "stale") for x in latest)),
        ("مطابقة", latest.count("ok")), ("غير مطابقة", latest.count("fail")),
        ("طلبات التخزين", val("SELECT count(*) FROM bookings")),
        ("عمليات التوزيع الاجتماعي", val("SELECT count(*) FROM donations WHERE status='distributed'")),
        ("إيرادات محصلة (د.ل)", val("SELECT sum(amount) FROM transactions WHERE status='paid'")),
        ("العمولات (د.ل)", val("SELECT sum(amount) FROM transactions WHERE kind='commission' AND status!='void'")),
    ]
    return render_template(
        "admin.html", stats=stats,
        by_type=q("SELECT crop_type label, sum(qty_kg) v FROM crops GROUP BY 1 ORDER BY 2 DESC"),
        by_role=[{"label": ROLES[r["role"]], "v": r["v"]} for r in q("SELECT role, count(*) v FROM users GROUP BY 1")],
        pending=val("SELECT count(*) FROM users WHERE status='pending'"),
        complaints=val("SELECT count(*) FROM complaints WHERE status='open'"))


SECTIONS = {"users": "المستخدمون والمختبرات", "crops": "المحاصيل", "orders": "الطلبات والعقود",
            "warehouses": "المخازن", "complaints": "الشكاوى", "settings": "الإعدادات", "content": "محتوى الموقع", "audit": "سجل العمليات"}


@app.route("/admin/<section>", methods=["GET", "POST"])
@role_required("admin")
def admin_section(section):
    if section not in SECTIONS:
        abort(404)
    if request.method == "POST":
        f, i = request.form, request.form.get("id")
        if section == "users":
            if f.get("do") == "reset" and str(i) == str(g.user["id"]):
                raise Invalid("غيّر كلمة مرورك من صفحة حسابي")
            if f.get("do") == "edit":
                email = text("email", "البريد", maxlen=120).lower()
                if "@" not in email or one("SELECT 1 FROM users WHERE email=? AND id!=?", email, i):
                    raise Invalid("البريد غير صالح أو مستخدم")
                run("UPDATE users SET name=?, email=?, phone=? WHERE id=?", text("name", "الاسم", maxlen=80),
                    email, text("phone", "الهاتف", False, 30), i)
            elif f.get("do") == "reset":
                p = f.get("password", "")
                if len(p) < 8:
                    raise Invalid("8 خانات على الأقل")
                run("UPDATE users SET password=? WHERE id=?", hash_pw(p), i)
            else:
                if str(i) == str(g.user["id"]):
                    raise Invalid("لا يمكنك تعديل حالة حسابك")
                run("UPDATE users SET status=? WHERE id=?", choice("status", "الحالة", ["active", "pending", "suspended"]), i)
                notify(i, "تم تحديث حالة حسابك")
        elif section == "crops" and f.get("do") == "edit":
            run("UPDATE crops SET price=?, variety=? WHERE id=?", number("price", "السعر", 0.01, 1e6),
                text("variety", "الصنف", False, 80), i)
        elif section == "crops":
            run("UPDATE crops SET status=? WHERE id=?", choice("status", "الحالة", ["available", "hidden", "unfit"]), i)
        elif section == "warehouses":
            run("UPDATE warehouses SET active=1-active WHERE id=?", i)
        elif section == "complaints":
            reply = text("reply", "الرد", maxlen=2000)
            run("UPDATE complaints SET reply=?, status='closed' WHERE id=?", reply, i)
            c = one("SELECT user_id FROM complaints WHERE id=?", i)
            if c:
                notify(c["user_id"], "ردت الإدارة على شكواك", "/account")
        elif section == "content":
            for k, (_, label) in TEXTS.items():
                run("INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)", "text:" + k,
                    text(k, label, k not in ("phone", "email"), 1000))
        elif section == "settings":
            if f.get("do") == "tasks":
                made = run_recurring()
                flash(f"تنبيهات جديدة: {send_alerts()}، طلبات دورية: {made}", "ok")
            elif f.get("do") == "croptype":
                run("UPDATE crop_types SET shelf_ambient=?, shelf_cold=?, max_temp=? WHERE name=?",
                    int(number("shelf_ambient", "العمر خارج التبريد", 1, 1000)), int(number("shelf_cold", "العمر المبرد", 1, 1000)),
                    number("max_temp", "أقصى حرارة", -10, 50), f.get("name"))
            else:
                for k, (_, label) in SETTINGS.items():
                    hi = 1 if k == "donation_needs_test" else 100 if k.endswith("pct") else 1e6
                    run("UPDATE settings SET value=? WHERE key=?", str(number(k, label, 0, hi)), k)
        audit(f"admin {section} id={i} {f.get('do') or f.get('status') or ''}")
        return done("تم", "admin_section", section=section)
    data = {}
    if section == "users":
        data["rows"] = q("SELECT * FROM users ORDER BY status='pending' DESC, id DESC")
    elif section == "crops":
        data["rows"] = [(c, safety(c["id"])) for c in q(CROP_SQL + "ORDER BY c.id DESC")]
    elif section == "orders":
        data.update(rows=q(ORDERS_SQL + "ORDER BY o.id DESC"), ost=ORDER_STATUS, contracts=q(CONTRACTS_SQL + "ORDER BY k.id DESC"))
    elif section == "warehouses":
        data["rows"] = q("SELECT w.*, u.name owner FROM warehouses w JOIN users u ON u.id=w.user_id")
    elif section == "complaints":
        data["rows"] = q("SELECT c.*, u.name FROM complaints c JOIN users u ON u.id=c.user_id ORDER BY c.id DESC")
    elif section == "content":
        data.update(spec=TEXTS, values=site_texts())
    elif section == "settings":
        data.update(values={k: f"{setting(k):g}" for k in SETTINGS}, spec=SETTINGS, types=q("SELECT * FROM crop_types"))
    else:
        data["rows"] = q("SELECT a.*, u.name FROM audit a LEFT JOIN users u ON u.id=a.user_id ORDER BY a.id DESC LIMIT 200")
    return render_template("admin_section.html", section=section, title=SECTIONS[section], **data)


@app.route("/admin/finance", methods=["GET", "POST"])
@role_required("admin")
def finance():
    if request.method == "POST":
        status = choice("status", "الحالة", ["paid", "void", "due"])
        run("UPDATE transactions SET status=? WHERE id=?", status, request.form.get("id"))
        audit(f"transaction {request.form.get('id')} -> {status}")
        return done("تم تحديث المعاملة", "finance")
    rows = q("SELECT t.*, u.name FROM transactions t JOIN users u ON u.id=t.user_id ORDER BY t.id DESC")
    if request.args.get("export"):
        out = io.StringIO()
        w = csv.writer(out)
        w.writerow(["id", "type", "user", "base_lyd", "amount_lyd", "status", "date"])
        for r in rows:
            name = r["name"]
            if name.startswith(("=", "+", "-", "@")):
                name = "'" + name
            w.writerow([r["id"], KINDS[r["kind"]], name, r["base"], r["amount"], r["status"], r["created_at"]])
        return Response("\ufeff" + out.getvalue(), mimetype="text/csv",
                        headers={"Content-Disposition": "attachment; filename=transactions.csv"})
    totals = {k: val("SELECT sum(amount) FROM transactions WHERE kind=? AND status!='void'", k) for k in KINDS}
    return render_template("finance.html", rows=rows, kinds=KINDS,
                           chart=[{"label": KINDS[k], "v": v} for k, v in totals.items()],
                           paid=val("SELECT sum(amount) FROM transactions WHERE status='paid'"),
                           due=val("SELECT sum(amount) FROM transactions WHERE status='due'"))
