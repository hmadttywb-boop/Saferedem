"""SAFE CROP - النواة: التطبيق، قاعدة البيانات، المصادقة، الصلاحيات، التحقق من المدخلات."""
import hashlib, os, secrets, smtplib, sqlite3, threading, time
from datetime import date, datetime, timedelta
from email.message import EmailMessage
from functools import wraps
from pathlib import Path

from flask import Flask, abort, flash, g, redirect, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

BASE = Path(__file__).parent
DATA = Path(os.environ.get("SAFECROP_DATA", BASE / "data"))
UPLOADS = DATA / "uploads"
UPLOADS.mkdir(parents=True, exist_ok=True)


def _secret():
    if os.environ.get("SECRET_KEY"):
        return os.environ["SECRET_KEY"]
    f = DATA / "secret.key"
    if not f.exists():
        f.write_text(secrets.token_hex(32))
        f.chmod(0o600)
    return f.read_text()


app = Flask(__name__)
app.config.update(
    SECRET_KEY=_secret(),
    MAX_CONTENT_LENGTH=8 * 1024 * 1024,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("HTTPS_ONLY") == "1",
    PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
)

ROLES = {"farmer": "مزارع", "trader": "تاجر", "restaurant": "مطعم أو فندق", "lab": "مختبر",
         "storage": "مزود تخزين وتبريد", "ngo": "جمعية أو مؤسسة اجتماعية", "admin": "مدير النظام"}
NEEDS_APPROVAL = {"lab", "storage", "ngo"}
BUYERS = ("trader", "restaurant")

# المدينة: (خط العرض، خط الطول، المنطقة) - إحداثيات تقريبية لمراكز المدن
CITIES = {
    "طرابلس": (32.89, 13.19, "الغرب"), "الزاوية": (32.75, 12.73, "الغرب"), "صبراتة": (32.79, 12.49, "الغرب"),
    "زوارة": (32.93, 12.08, "الغرب"), "العزيزية": (32.53, 13.02, "الغرب"), "غريان": (32.17, 13.02, "الجبل الغربي"),
    "ترهونة": (32.43, 13.63, "الغرب"), "الخمس": (32.65, 14.26, "الغرب"), "زليتن": (32.47, 14.57, "الغرب"),
    "مصراتة": (32.38, 15.09, "الغرب"), "سرت": (31.21, 16.59, "الوسطى"), "الجفرة": (29.12, 15.95, "الوسطى"),
    "أجدابيا": (30.76, 20.22, "الشرق"), "بنغازي": (32.12, 20.07, "الشرق"), "المرج": (32.49, 20.83, "الشرق"),
    "البيضاء": (32.76, 21.76, "الشرق"), "درنة": (32.77, 22.64, "الشرق"), "طبرق": (32.08, 23.96, "الشرق"),
    "الكفرة": (24.18, 23.31, "الجنوب"), "سبها": (27.04, 14.43, "الجنوب"), "أوباري": (26.59, 12.78, "الجنوب"),
    "مرزق": (25.92, 13.92, "الجنوب"), "غدامس": (30.13, 9.50, "الجبل الغربي"),
}

# نوع المحصول: (رمز، عمر خارج التبريد بالأيام، عمر مبرد، أقصى حرارة مناسبة °م، يحتاج تبريداً)
# قيم أولية تقريبية لأغراض التقدير، ويجب أن يراجعها مختص زراعي. يمكن للمدير تعديلها.
CROP_DEFAULTS = [
    ("طماطم", "🍅", 7, 14, 21, 0), ("خيار", "🥒", 4, 12, 13, 1), ("فلفل", "🫑", 6, 18, 13, 1),
    ("بطاطا", "🥔", 45, 120, 15, 0), ("بصل", "🧅", 60, 150, 25, 0), ("ثوم", "🧄", 90, 180, 25, 0),
    ("جزر", "🥕", 7, 90, 10, 1), ("باذنجان", "🍆", 5, 12, 14, 1), ("كوسة", "🥒", 4, 12, 12, 1),
    ("خس", "🥬", 2, 14, 5, 1), ("فراولة", "🍓", 2, 7, 4, 1), ("عنب", "🍇", 4, 30, 5, 1),
    ("تين", "🟣", 2, 7, 4, 1), ("مشمش", "🍑", 4, 14, 5, 1), ("بطيخ", "🍉", 18, 25, 25, 0),
    ("برتقال", "🍊", 14, 56, 20, 0), ("ليمون", "🍋", 14, 60, 20, 0), ("رمان", "🔴", 21, 90, 20, 0),
    ("تمور", "🌴", 60, 240, 25, 0), ("زيتون", "🫒", 5, 28, 10, 1),
]

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, name TEXT NOT NULL, email TEXT NOT NULL UNIQUE,
 phone TEXT, password TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN('farmer','trader','restaurant','lab','storage','ngo','admin')),
 city TEXT, status TEXT NOT NULL DEFAULT 'active' CHECK(status IN('active','pending','suspended')),
 is_demo INTEGER NOT NULL DEFAULT 0, created_at TEXT DEFAULT (datetime('now','localtime')));
CREATE TABLE IF NOT EXISTS crop_types(name TEXT PRIMARY KEY, icon TEXT, shelf_ambient INTEGER NOT NULL, shelf_cold INTEGER NOT NULL,
 max_temp REAL NOT NULL, needs_cold INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS farms(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), name TEXT NOT NULL,
 city TEXT NOT NULL, lat REAL NOT NULL, lng REAL NOT NULL, area_ha REAL, description TEXT);
CREATE TABLE IF NOT EXISTS crops(id INTEGER PRIMARY KEY, farm_id INTEGER NOT NULL REFERENCES farms(id), batch_code TEXT UNIQUE NOT NULL,
 crop_type TEXT NOT NULL REFERENCES crop_types(name), variety TEXT, qty_kg REAL NOT NULL CHECK(qty_kg>0),
 sold_kg REAL NOT NULL DEFAULT 0, donated_kg REAL NOT NULL DEFAULT 0, lost_kg REAL NOT NULL DEFAULT 0,
 price REAL NOT NULL CHECK(price>=0), min_order_kg REAL NOT NULL DEFAULT 1, harvest_date TEXT NOT NULL,
 status TEXT NOT NULL DEFAULT 'available' CHECK(status IN('available','hidden','unfit')),
 storage TEXT NOT NULL DEFAULT 'ambient', transport TEXT NOT NULL DEFAULT 'covered', surplus INTEGER NOT NULL DEFAULT 0,
 photo TEXT, created_at TEXT DEFAULT (datetime('now','localtime')),
 CHECK(sold_kg>=0 AND donated_kg>=0 AND lost_kg>=0 AND sold_kg+donated_kg+lost_kg<=qty_kg+0.001));
CREATE TABLE IF NOT EXISTS pesticides(id INTEGER PRIMARY KEY, crop_id INTEGER NOT NULL REFERENCES crops(id), name TEXT NOT NULL,
 ingredient TEXT, applied_on TEXT NOT NULL, dose TEXT, phi_days INTEGER NOT NULL DEFAULT 0, created_at TEXT DEFAULT (datetime('now','localtime')));
CREATE TABLE IF NOT EXISTS documents(id INTEGER PRIMARY KEY, crop_id INTEGER NOT NULL REFERENCES crops(id),
 uploader_id INTEGER NOT NULL REFERENCES users(id), filename TEXT NOT NULL, title TEXT, created_at TEXT DEFAULT (datetime('now','localtime')));
CREATE TABLE IF NOT EXISTS lab_requests(id INTEGER PRIMARY KEY, crop_id INTEGER NOT NULL REFERENCES crops(id),
 lab_id INTEGER NOT NULL REFERENCES users(id), status TEXT NOT NULL DEFAULT 'requested'
 CHECK(status IN('requested','accepted','sampled','completed','rejected')), sample_code TEXT, sampled_on TEXT, notes TEXT, fee REAL,
 created_at TEXT DEFAULT (datetime('now','localtime')));
CREATE TABLE IF NOT EXISTS lab_results(id INTEGER PRIMARY KEY, request_id INTEGER NOT NULL REFERENCES lab_requests(id),
 version INTEGER NOT NULL, tested_on TEXT NOT NULL, conclusion TEXT NOT NULL CHECK(conclusion IN('conform','nonconform')),
 standard TEXT NOT NULL, report TEXT, correction_reason TEXT, created_by INTEGER NOT NULL REFERENCES users(id),
 created_at TEXT DEFAULT (datetime('now','localtime')), hash TEXT NOT NULL, UNIQUE(request_id,version));
CREATE TABLE IF NOT EXISTS result_items(id INTEGER PRIMARY KEY, result_id INTEGER NOT NULL REFERENCES lab_results(id),
 substance TEXT NOT NULL, measured REAL NOT NULL, limit_value REAL NOT NULL, unit TEXT NOT NULL);
-- النتائج الموثقة لا تعدل ولا تحذف: التصحيح يكون بإصدار جديد
CREATE TRIGGER IF NOT EXISTS lr_nu BEFORE UPDATE ON lab_results BEGIN SELECT RAISE(ABORT,'immutable'); END;
CREATE TRIGGER IF NOT EXISTS lr_nd BEFORE DELETE ON lab_results BEGIN SELECT RAISE(ABORT,'immutable'); END;
CREATE TRIGGER IF NOT EXISTS ri_nu BEFORE UPDATE ON result_items BEGIN SELECT RAISE(ABORT,'immutable'); END;
CREATE TRIGGER IF NOT EXISTS ri_nd BEFORE DELETE ON result_items BEGIN SELECT RAISE(ABORT,'immutable'); END;
CREATE TABLE IF NOT EXISTS orders(id INTEGER PRIMARY KEY, crop_id INTEGER NOT NULL REFERENCES crops(id),
 buyer_id INTEGER NOT NULL REFERENCES users(id), qty_kg REAL NOT NULL CHECK(qty_kg>0), price REAL NOT NULL CHECK(price>0),
 status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN('pending','countered','accepted','shipped','completed','rejected','cancelled')),
 note TEXT, created_at TEXT DEFAULT (datetime('now','localtime')), completed_at TEXT);
CREATE TABLE IF NOT EXISTS order_events(id INTEGER PRIMARY KEY, order_id INTEGER NOT NULL REFERENCES orders(id),
 actor_id INTEGER NOT NULL REFERENCES users(id), action TEXT NOT NULL, price REAL, created_at TEXT DEFAULT (datetime('now','localtime')));
CREATE TABLE IF NOT EXISTS favorites(buyer_id INTEGER REFERENCES users(id), farmer_id INTEGER REFERENCES users(id), PRIMARY KEY(buyer_id,farmer_id));
CREATE TABLE IF NOT EXISTS recurring(id INTEGER PRIMARY KEY, buyer_id INTEGER NOT NULL REFERENCES users(id), crop_type TEXT NOT NULL,
 farmer_id INTEGER REFERENCES users(id), qty_kg REAL NOT NULL, max_price REAL NOT NULL, every_days INTEGER NOT NULL,
 next_date TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS contracts(id INTEGER PRIMARY KEY, buyer_id INTEGER NOT NULL REFERENCES users(id),
 farmer_id INTEGER NOT NULL REFERENCES users(id), crop_type TEXT NOT NULL, qty_kg REAL NOT NULL, price REAL NOT NULL,
 every_days INTEGER NOT NULL, start TEXT NOT NULL, end TEXT NOT NULL,
 status TEXT NOT NULL DEFAULT 'proposed' CHECK(status IN('proposed','active','rejected','cancelled')));
CREATE TABLE IF NOT EXISTS warehouses(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), name TEXT NOT NULL,
 city TEXT NOT NULL, lat REAL NOT NULL, lng REAL NOT NULL, capacity_kg REAL NOT NULL, used_outside_kg REAL NOT NULL DEFAULT 0,
 fee REAL NOT NULL, temp_min REAL, temp_max REAL, crop_types TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS bookings(id INTEGER PRIMARY KEY, warehouse_id INTEGER NOT NULL REFERENCES warehouses(id),
 crop_id INTEGER NOT NULL REFERENCES crops(id), qty_kg REAL NOT NULL, start TEXT NOT NULL, end TEXT NOT NULL, cost REAL NOT NULL,
 status TEXT NOT NULL DEFAULT 'requested' CHECK(status IN('requested','approved','stored','released','rejected','cancelled')),
 released_on TEXT, created_at TEXT DEFAULT (datetime('now','localtime')));
CREATE TABLE IF NOT EXISTS donations(id INTEGER PRIMARY KEY, crop_id INTEGER NOT NULL REFERENCES crops(id), qty_kg REAL NOT NULL,
 ngo_id INTEGER REFERENCES users(id), status TEXT NOT NULL DEFAULT 'offered'
 CHECK(status IN('offered','requested','approved','received','distributed','cancelled','refused')),
 inspection TEXT, received_on TEXT, distributed_on TEXT, beneficiaries INTEGER, distribution_note TEXT,
 created_at TEXT DEFAULT (datetime('now','localtime')));
CREATE TABLE IF NOT EXISTS readings(id INTEGER PRIMARY KEY, crop_id INTEGER NOT NULL REFERENCES crops(id), temp REAL NOT NULL,
 humidity REAL, source TEXT NOT NULL, created_at TEXT DEFAULT (datetime('now','localtime')));
CREATE TABLE IF NOT EXISTS notifications(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), text TEXT NOT NULL,
 link TEXT, is_read INTEGER NOT NULL DEFAULT 0, created_at TEXT DEFAULT (datetime('now','localtime')));
CREATE TABLE IF NOT EXISTS complaints(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), subject TEXT NOT NULL,
 body TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'open', reply TEXT, created_at TEXT DEFAULT (datetime('now','localtime')));
CREATE TABLE IF NOT EXISTS transactions(id INTEGER PRIMARY KEY, kind TEXT NOT NULL, user_id INTEGER NOT NULL REFERENCES users(id),
 base REAL NOT NULL, amount REAL NOT NULL, ref TEXT, status TEXT NOT NULL DEFAULT 'due' CHECK(status IN('due','paid','void')),
 created_at TEXT DEFAULT (datetime('now','localtime')), UNIQUE(kind,ref));
CREATE TABLE IF NOT EXISTS subscriptions(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), price REAL NOT NULL,
 start TEXT NOT NULL, end TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY, user_id INTEGER, action TEXT, created_at TEXT DEFAULT (datetime('now','localtime')));
"""

SETTINGS = {  # القيمة الافتراضية، الوصف
    "commission_pct": ("3", "عمولة البيع الناجح %"),
    "storage_pct": ("5", "رسوم المنصة على التخزين %"),
    "contract_pct": ("2", "رسوم عقد التوريد % من قيمته"),
    "verify_fee": ("20", "رسوم خدمة التحقق لكل فحص (د.ل)"),
    "sub_farmer": ("15", "اشتراك المزارع الشهري (د.ل)"),
    "sub_buyer": ("40", "اشتراك التاجر أو المطعم الشهري (د.ل)"),
    "donation_needs_test": ("1", "التبرع يتطلب فحصاً مطابقاً (1 نعم / 0 لا)"),
}


def connect():
    con = sqlite3.connect(os.environ.get("SAFECROP_DB", DATA / "safecrop.db"), timeout=10)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    return con


TEXTS = {  # النصوص القابلة للتعديل من لوحة المدير: (الافتراضي، الوصف)
    "site_tagline": ("نحو غذاء أكثر أماناً وهدر زراعي أقل.", "الشعار أسفل الصفحة"),
    "hero_title": ("نحو غذاء أكثر أماناً وهدر زراعي أقل", "العنوان الرئيسي"),
    "hero_text": ("SAFE CROP تربط المزارع الليبي بالتجار والمطاعم والمختبرات ومخازن التبريد والجمعيات، لتسويق المحصول والتحقق من سلامته وإنقاذ الفائض قبل أن يتلف.", "نبذة الموقع"),
    "forecast_text": ("تقدير مبني على قواعد واضحة: العمر منذ الحصاد، وظروف التخزين والنقل، ومعدل البيع والطلب، وقراءات الحرارة عند توفرها. يعرض كل تقدير درجة الثقة والبيانات الناقصة.", "قسم التنبؤ"),
    "safety_text": ("لا تُمنح أي دفعة حالة «مطابق» إلا بنتيجة موثقة من مختبر اعتمدته الإدارة، وتُحفظ كل التصحيحات في سجل ظاهر. امسح رمز QR لترى المزرعة والحصاد والتحليل.", "قسم سلامة الغذاء"),
    "address": ("طرابلس، ليبيا", "العنوان"),
    "phone": ("", "الهاتف"),
    "email": ("", "البريد"),
}


def site_texts():
    saved = {r["key"][5:]: r["value"] for r in q("SELECT key, value FROM settings WHERE key LIKE 'text:%'")}
    return {k: saved.get(k, v[0]) for k, v in TEXTS.items()}


@app.context_processor
def inject_texts():
    return {"txt": site_texts()}


def init_db():
    with connect() as con:
        con.executescript(SCHEMA)
        con.executemany("INSERT OR IGNORE INTO crop_types VALUES(?,?,?,?,?,?)", CROP_DEFAULTS)
        con.executemany("INSERT OR IGNORE INTO settings VALUES(?,?)", [(k, v[0]) for k, v in SETTINGS.items()])


def db():
    if "db" not in g:
        g.db = connect()
    return g.db


@app.teardown_appcontext
def close_db(exc):
    con = g.pop("db", None)
    if con:
        if exc is None:
            con.commit()
        else:
            con.rollback()
        con.close()


def q(sql, *args):
    return db().execute(sql, args).fetchall()


def one(sql, *args):
    return db().execute(sql, args).fetchone()


def val(sql, *args):
    r = one(sql, *args)
    return (r[0] or 0) if r else 0


def run(sql, *args):
    return db().execute(sql, args).lastrowid


def lock():
    """يمنع تعارض عمليتين على نفس الكمية أو السعة (البيع الزائد)."""
    if not db().in_transaction:
        db().execute("BEGIN IMMEDIATE")


def setting(key):
    return float(val("SELECT value FROM settings WHERE key=?", key) or SETTINGS[key][0])


def today():
    return date.today()


# ---------------- الإشعارات ----------------
def _send_email(to, text):
    try:
        m = EmailMessage()
        m["Subject"], m["From"], m["To"] = "SAFE CROP", os.environ["SMTP_FROM"], to
        m.set_content(text)
        with smtplib.SMTP(os.environ["SMTP_HOST"], int(os.environ.get("SMTP_PORT", 587)), timeout=10) as s:
            s.starttls()
            s.login(os.environ["SMTP_USER"], os.environ["SMTP_PASSWORD"])
            s.send_message(m)
    except Exception as e:  # فشل البريد لا يوقف العملية
        app.logger.warning("email failed: %s", e)


def notify(user_id, text, link=None):
    run("INSERT INTO notifications(user_id,text,link) VALUES(?,?,?)", user_id, text, link)
    if os.environ.get("SMTP_HOST"):
        u = one("SELECT email FROM users WHERE id=?", user_id)
        threading.Thread(target=_send_email, args=(u["email"], text), daemon=True).start()
    # نقطة ربط الرسائل القصيرة: أضف هنا استدعاء مزود SMS باستخدام SMS_API_KEY


def notify_admins(text, link=None):
    for a in q("SELECT id FROM users WHERE role='admin' AND status='active'"):
        notify(a["id"], text, link)


def audit(action):
    run("INSERT INTO audit(user_id,action) VALUES(?,?)", g.user["id"] if g.get("user") else None, action)


def charge(kind, user_id, base, amount, ref):
    """تسجيل مستحق للمنصة (لا يتم تحصيل آلي قبل ربط بوابة دفع)."""
    run("INSERT OR IGNORE INTO transactions(kind,user_id,base,amount,ref) VALUES(?,?,?,?,?)",
        kind, user_id, round(base, 2), round(amount, 2), ref)


# ---------------- الأمان ----------------
def hash_pw(p):
    return generate_password_hash(p)


def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(24)
    return session["csrf"]


@app.before_request
def guard():
    g.user = None
    if request.endpoint == "static":
        return
    if session.get("uid"):
        u = one("SELECT * FROM users WHERE id=?", session["uid"])
        if u and u["status"] != "suspended" and session.get("pv") == u["password"][-12:]:
            g.user = u
        else:
            session.clear()
    if request.method == "POST" and not request.path.startswith("/api/"):
        if not secrets.compare_digest(request.form.get("csrf", ""), session.get("csrf", "-")):
            abort(400, "انتهت صلاحية النموذج، أعد تحميل الصفحة")


@app.after_request
def headers(r):
    r.headers["X-Content-Type-Options"] = "nosniff"
    r.headers["X-Frame-Options"] = "DENY"
    r.headers["Referrer-Policy"] = "same-origin"
    r.headers["Content-Security-Policy"] = (
        "default-src 'self'; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "font-src 'self' https://fonts.gstatic.com; img-src 'self' data:; script-src 'self'")
    return r


def role_required(*roles):
    def deco(fn):
        @wraps(fn)
        def wrapper(*a, **k):
            if not g.user:
                flash("سجل الدخول أولاً", "bad")
                return redirect(url_for("login", next=request.path))
            if roles and g.user["role"] not in roles:
                abort(403)
            if roles and g.user["status"] != "active":
                flash("حسابك بانتظار اعتماد الإدارة", "bad")
                return redirect(url_for("dashboard"))
            return fn(*a, **k)
        return wrapper
    return deco


# ---------------- التحقق من المدخلات ----------------
class Invalid(Exception):
    pass


def text(name, label, required=True, maxlen=200):
    v = request.form.get(name, "").strip()
    if required and not v:
        raise Invalid(f"الحقل «{label}» مطلوب")
    if len(v) > maxlen:
        raise Invalid(f"الحقل «{label}» أطول من المسموح")
    return v


def number(name, label, lo=0.0, hi=1e9, required=True, source=None):
    v = (source if source is not None else request.form.get(name, "")).strip().replace("٫", ".")
    if not v:
        if required:
            raise Invalid(f"الحقل «{label}» مطلوب")
        return None
    try:
        n = float(v)
    except ValueError:
        raise Invalid(f"«{label}» يجب أن يكون رقماً")
    if not (lo <= n <= hi):  # يرفض nan أيضاً
        raise Invalid(f"«{label}» خارج النطاق المسموح")
    return n


def day(name, label, past_only=False, future_only=False):
    try:
        d = date.fromisoformat(request.form.get(name, ""))
    except ValueError:
        raise Invalid(f"أدخل تاريخاً صحيحاً في «{label}»")
    if past_only and d > today():
        raise Invalid(f"«{label}» لا يمكن أن يكون في المستقبل")
    if future_only and d < today():
        raise Invalid(f"«{label}» لا يمكن أن يكون في الماضي")
    return d


def choice(name, label, options):
    v = request.form.get(name, "")
    if v not in [str(o) for o in options]:
        raise Invalid(f"اختر قيمة صحيحة في «{label}»")
    return v


def city_fields():
    """المدينة مع إحداثيات دقيقة اختيارية."""
    c = choice("city", "المدينة", CITIES)
    lat = number("lat", "خط العرض", 19, 34, required=False)
    lng = number("lng", "خط الطول", 9, 26, required=False)
    return c, lat if lat is not None else CITIES[c][0], lng if lng is not None else CITIES[c][1]


def save_upload(field, images_only=False):
    f = request.files.get(field)
    if not f or not f.filename:
        return None
    head = f.stream.read(12)
    f.stream.seek(0)
    if head.startswith(b"\xff\xd8\xff"):
        ext = "jpg"
    elif head.startswith(b"\x89PNG"):
        ext = "png"
    elif head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        ext = "webp"
    elif head.startswith(b"%PDF") and not images_only:
        ext = "pdf"
    else:
        raise Invalid("نوع الملف غير مسموح (صور JPG/PNG/WEBP" + ("" if images_only else " أو PDF") + ")")
    name = f"{secrets.token_hex(16)}.{ext}"
    f.save(UPLOADS / name)
    return name


@app.errorhandler(Invalid)
def invalid(e):
    if "db" in g:
        g.db.rollback()
    flash(str(e), "bad")
    back = request.referrer
    return redirect(back if back and back.startswith(request.host_url) else url_for("home"))


# ---------------- منطق المحاصيل المشترك ----------------
CROP_SQL = """SELECT c.*, f.name farm, f.city, f.lat, f.lng, f.user_id farmer_id, u.name seller, u.phone seller_phone,
 t.icon, t.needs_cold, round(c.qty_kg-c.sold_kg-c.donated_kg-c.lost_kg,2) remaining
 FROM crops c JOIN farms f ON f.id=c.farm_id JOIN users u ON u.id=f.user_id JOIN crop_types t ON t.name=c.crop_type """


def get_crop(cid, owner=False):
    c = one(CROP_SQL + "WHERE c.id=?", cid)
    if not c or (owner and c["farmer_id"] != g.user["id"]):
        abort(404)
    return c


def latest_result(crop_id):
    return one("""SELECT r.*, u.name lab, l.sampled_on, l.sample_code FROM lab_results r
        JOIN lab_requests l ON l.id=r.request_id JOIN users u ON u.id=l.lab_id
        WHERE l.crop_id=? ORDER BY l.sampled_on DESC, l.id DESC, r.version DESC LIMIT 1""", crop_id)


def safety(crop_id):
    """حالة التحقق: مبنية فقط على نتائج مختبر معتمد، ولا تمنح تلقائياً. -> (رمز، نص، النتيجة)"""
    r = latest_result(crop_id)
    pending = one("SELECT 1 FROM lab_requests WHERE crop_id=? AND status IN('requested','accepted','sampled')", crop_id)
    if not r:
        return ("pending", "قيد الفحص", None) if pending else ("none", "غير مفحوص", None)
    if r["conclusion"] == "nonconform":
        return "fail", "غير مطابق", r
    if one("SELECT 1 FROM pesticides WHERE crop_id=? AND applied_on>=?", crop_id, r["sampled_on"]):
        return "stale", "استُخدم مبيد بعد أخذ العينة: يلزم فحص جديد", r
    return "ok", "مطابق للمواد المفحوصة", r


def phi_violation(crop):
    """هل وقع الحصاد قبل انتهاء فترة الأمان لأحد المبيدات؟"""
    for p in q("SELECT * FROM pesticides WHERE crop_id=?", crop["id"]):
        if date.fromisoformat(p["applied_on"]) + timedelta(days=p["phi_days"]) > date.fromisoformat(crop["harvest_date"]):
            return p["name"]
    return None


def shelf_days(crop):
    t = one("SELECT * FROM crop_types WHERE name=?", crop["crop_type"])
    return t["shelf_cold"] if crop["storage"] == "cold" else t["shelf_ambient"]


def donation_blockers(crop):
    out = []
    code = safety(crop["id"])[0]
    if crop["status"] == "unfit":
        out.append("المحصول مسجل كغير صالح للاستهلاك")
    if code == "fail":
        out.append("نتيجة الفحص غير مطابقة")
    elif code == "stale":
        out.append("يلزم فحص جديد بعد آخر استخدام للمبيد")
    elif code != "ok" and setting("donation_needs_test"):
        out.append("لا توجد نتيجة فحص مطابقة موثقة")
    if phi_violation(crop):
        out.append(f"الحصاد تم قبل انتهاء فترة أمان المبيد «{phi_violation(crop)}»")
    if (today() - date.fromisoformat(crop["harvest_date"])).days > shelf_days(crop):
        out.append("تجاوز المحصول العمر التقديري للتخزين")
    return out


def sellable(crop):
    return crop["status"] == "available" and crop["remaining"] > 0 and safety(crop["id"])[0] != "fail"


# ---------------- حماية محاولات الدخول ----------------
_fails = {}


def throttled(key):
    now = time.time()
    _fails[key] = [t for t in _fails.get(key, []) if now - t < 600]
    return len(_fails[key]) >= 6


def failed(key):
    _fails.setdefault(key, []).append(time.time())


def result_hash(*parts):
    return hashlib.sha256("|".join(map(str, parts)).encode()).hexdigest()
