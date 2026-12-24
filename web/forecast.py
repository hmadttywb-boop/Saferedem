"""تقدير الفائض والتلف.

هذا محرك قواعد ثابتة وشفافة وليس ذكاءً اصطناعياً أو نموذجاً متعلماً.
يمكن استبداله لاحقاً بنموذج مدرب بشرط الإبقاء على مخرجات الدالة analyze().
"""
from datetime import date, timedelta

from core import BUYERS, CROP_SQL, get_crop, notify, notify_admins, one, q, shelf_days, today, val

LEVELS = {"expired": "تجاوز العمر التقديري", "high": "أولوية عالية", "medium": "أولوية متوسطة", "low": "مستقر"}
ORDER = {"expired": 0, "high": 1, "medium": 2, "low": 3}


def analyze(c):
    age = (today() - date.fromisoformat(c["harvest_date"])).days
    info = one("SELECT * FROM crop_types WHERE name=?", c["crop_type"])
    life = float(shelf_days(c))
    reasons, missing = [], []

    reading = one("""SELECT * FROM readings WHERE crop_id=? AND created_at>=datetime('now','localtime','-48 hours')
                     ORDER BY id DESC LIMIT 1""", c["id"])
    if reading:
        over = reading["temp"] - info["max_temp"]
        if over > 0:
            factor = max(0.5, 1 - 0.03 * over)
            life *= factor
            reasons.append(f"الحرارة {reading['temp']:g}° أعلى من المناسب ({info['max_temp']:g}°)")
        if reading["humidity"] is None:
            missing.append("الرطوبة")
        elif reading["humidity"] < 50:
            life *= 0.9
            reasons.append("رطوبة منخفضة تسرّع الذبول")
    else:
        missing.append("قراءة حرارة ورطوبة خلال 48 ساعة")
    if c["transport"] == "open":
        life *= 0.9
        reasons.append("نقل مكشوف")

    left = round(life - age, 1)

    # معدل البيع: الكمية المباعة خلال آخر 14 يوماً على أيام العرض
    sales = one("""SELECT count(*) n, coalesce(sum(qty_kg),0) kg FROM orders WHERE crop_id=?
        AND status IN('accepted','shipped','completed') AND created_at>=datetime('now','localtime','-14 days')""", c["id"])
    listed = min(14, max(1, (today() - date.fromisoformat(c["created_at"][:10])).days + 1))
    rate = sales["kg"] / listed if sales["n"] else None
    if sales["n"] < 3:
        missing.append("سجل بيع كافٍ (3 طلبات مقبولة على الأقل)")

    # الطلب: طلبات معلقة على الدفعة + توريد دوري نشط لنفس النوع
    pending = val("SELECT sum(qty_kg) FROM orders WHERE crop_id=? AND status IN('pending','countered')", c["id"])
    market = val("SELECT sum(qty_kg) FROM recurring WHERE active=1 AND crop_type=?", c["crop_type"])
    if not pending and not market:
        missing.append("بيانات طلب على هذا المحصول")

    surplus = None
    if left <= 0:
        surplus = c["remaining"]
    elif rate is not None or pending:
        expected = max((rate or 0) * left, pending)
        surplus = round(max(0, c["remaining"] - expected), 1)

    share = (surplus / c["remaining"]) if surplus is not None and c["remaining"] else None
    if left <= 0:
        level = "expired"
    elif left <= 3 or c["surplus"] or (left <= 7 and (share or 0) > 0.5):
        level = "high"
    elif left <= 7 or (share or 0) > 0.5:
        level = "medium"
    else:
        level = "low"
    if c["surplus"]:
        reasons.append("المزارع سجّل هذه الكمية كفائض")

    score = 4 - len(missing)
    confidence = "عالية" if not missing else ("متوسطة" if score >= 2 else "منخفضة")
    return {"crop": c, "age": age, "left": left, "rate": rate, "demand": pending + market, "pending": pending,
            "surplus": surplus, "level": level, "label": LEVELS[level], "confidence": confidence,
            "missing": missing, "reasons": reasons,
            "cold": bool(c["needs_cold"] or info["needs_cold"]) and c["storage"] != "cold" and left > 0,
            "discount": {"high": 30, "medium": 15}.get(level, 0)}


def analyze_all(farmer_id=None):
    sql = CROP_SQL + "WHERE c.status!='unfit' AND c.qty_kg-c.sold_kg-c.donated_kg-c.lost_kg>0"
    rows = q(sql + " AND f.user_id=?", farmer_id) if farmer_id else q(sql)
    return sorted((analyze(c) for c in rows), key=lambda a: (ORDER[a["level"]], a["left"]))


def suggest_buyers(c, limit=6):
    out = []
    for b in q("SELECT * FROM users WHERE role IN(?,?) AND status='active'", *BUYERS):
        score, why = 0, []
        n = val("""SELECT count(*) FROM orders o JOIN crops k ON k.id=o.crop_id
                   WHERE o.buyer_id=? AND k.crop_type=?""", b["id"], c["crop_type"])
        if n:
            score += 3
            why.append(f"طلب {c['crop_type']} {n} مرة")
        if one("SELECT 1 FROM recurring WHERE buyer_id=? AND crop_type=? AND active=1", b["id"], c["crop_type"]):
            score += 4
            why.append("لديه توريد دوري لهذا النوع")
        if one("SELECT 1 FROM favorites WHERE buyer_id=? AND farmer_id=?", b["id"], c["farmer_id"]):
            score += 2
            why.append("يفضّل هذا المورد")
        if b["city"] == c["city"]:
            score += 2
            why.append("في نفس المدينة")
        if score:
            out.append({"user": b, "score": score, "why": "، ".join(why)})
    return sorted(out, key=lambda x: -x["score"])[:limit]


def send_alerts():
    """تنبيه المزارع والإدارة، مرة واحدة يومياً لكل دفعة."""
    sent = 0
    for a in analyze_all():
        if a["level"] not in ("high", "expired"):
            continue
        c, link = a["crop"], f"/farmer/surplus/{a['crop']['id']}"
        msg = f"{c['crop_type']} (الدفعة {c['batch_code'][:8]}): {a['label']}، تحتاج إلى تصريف سريع"
        if one("SELECT 1 FROM notifications WHERE user_id=? AND link=? AND date(created_at)=date('now','localtime')",
               c["farmer_id"], link):
            continue
        notify(c["farmer_id"], msg, link)
        notify_admins(msg, "/forecast")
        sent += 1
    return sent
