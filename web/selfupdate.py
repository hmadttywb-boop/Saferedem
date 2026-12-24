"""تحديث الموقع برفع ملف zip من لوحة المدير."""
import os, shutil, subprocess, sys, tempfile, threading, zipfile
from datetime import datetime
from pathlib import Path, PurePosixPath

from flask import g, render_template, request
from werkzeug.security import check_password_hash

from core import BASE, DATA, Invalid, app, audit, role_required
from farmer import done

ALLOWED = {".py", ".html", ".css", ".js", ".svg", ".txt", ".md", ".png", ".jpg", ".jpeg", ".webp"}
CHECK = ("import app; c=app.app.test_client(); "
         "assert all(c.get(u).status_code==200 for u in ['/','/login','/market'])")


def read_zip(stream):
    """يرجع {المسار: المحتوى} بعد رفض أي مسار خارج مجلد الموقع."""
    try:
        with zipfile.ZipFile(stream) as z:
            infos = [i for i in z.infolist() if not i.is_dir()]
            if len(infos) > 300 or sum(i.file_size for i in infos) > 30 * 1024 * 1024:
                raise Invalid("الملف المضغوط كبير جداً")
            files = {}
            for i in infos:
                parts = list(PurePosixPath(i.filename).parts)
                if "__pycache__" in parts or "__MACOSX" in parts or parts[-1].startswith("."):
                    continue
                if parts[0] == "safecrop":
                    parts = parts[1:]
                if (not parts or ".." in parts or "\\" in i.filename or i.filename.startswith("/")
                        or parts[0] == "data" or PurePosixPath(parts[-1]).suffix.lower() not in ALLOWED):
                    raise Invalid(f"ملف غير مسموح: {i.filename}")
                files["/".join(parts)] = z.read(i)
    except zipfile.BadZipFile:
        raise Invalid("ارفع ملف zip صحيح")
    if not files:
        raise Invalid("الملف فارغ")
    return files


def write(files, root):
    for name, content in files.items():
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(content)


def ignore(folder, names):
    return [n for n in names if n == "__pycache__" or (Path(folder) / n).resolve() == DATA.resolve()]


def apply_update(files):
    with tempfile.TemporaryDirectory() as tmp:
        stage = Path(tmp) / "site"
        shutil.copytree(BASE, stage, ignore=ignore)
        write(files, stage)
        env = {**os.environ, "SAFECROP_DATA": str(Path(tmp) / "data")}
        try:
            r = subprocess.run([sys.executable, "-c", CHECK], cwd=stage, env=env, capture_output=True, timeout=60)
        except subprocess.TimeoutExpired:
            raise Invalid("فشل الفحص، لم يتغير شيء")
        if r.returncode:
            last = r.stderr.decode(errors="replace").strip().splitlines()[-1:]
            raise Invalid("الملف فيه خطأ ولم يتغير شيء: " + " ".join(last)[:200])
    shutil.copytree(BASE, DATA / "backups" / datetime.now().strftime("%Y%m%d-%H%M%S-%f"), ignore=ignore)
    write(files, BASE)


def restart():
    os.closerange(3, 65536)  # حتى يتحرر منفذ السيرفر
    os.execv(sys.executable, [sys.executable] + sys.argv)


@app.route("/admin/update", methods=["GET", "POST"])
@role_required("admin")
def self_update():
    if request.method == "POST":
        password = request.form.get("password", "")
        if not check_password_hash(g.user["password"], password):
            raise Invalid("كلمة المرور غير صحيحة")
        if password == "Demo12345!":
            raise Invalid("غيّر كلمة المرور التجريبية من صفحة حسابي أولاً")
        upload = request.files.get("file")
        if not upload or not upload.filename:
            raise Invalid("اختر ملفاً")
        files = read_zip(upload.stream)
        apply_update(files)
        audit(f"site update: {len(files)} files")
        if app.config.get("RESTART_ON_UPDATE", True):
            threading.Timer(1.5, restart).start()
        return done("تم التحديث. انتظر بضع ثوانٍ ثم حدّث الصفحة", "self_update")
    return render_template("update.html")
