import base64
import csv
import io
import os
import sqlite3
import urllib.parse
import uuid
from datetime import datetime, timedelta
from flask import Flask, Response, redirect, render_template, request, session
from werkzeug.security import check_password_hash, generate_password_hash

try:
    from deep_translator import GoogleTranslator
except Exception:
    GoogleTranslator = None

try:
    import qrcode
except Exception:
    qrcode = None

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "database.db")
UPLOAD_FOLDER = os.path.join(BASE_DIR, "static", "uploads")
ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg", "webp", "gif", "pdf"}

ADMIN_USERNAME = "admin"
ADMIN_PASSWORD = os.environ.get("KALAKUTEERA_ADMIN_PASS", "admin@123")
DEMO_OTP = "1234"

ALLOWED_ORDER_STATUSES = {
    "Payment Completed - Preparing Item": "Paid (Escrow Held)",
    "Sent to Nearby Post Office": "Paid (Escrow Held)",
    "Arriving Tomorrow": "Paid (Escrow Held)",
    "Dispatched & Delivered to Seller Payout": "Paid (Settled)",
}

STATUS_STEP_MAP = {
    "Order Placed (Escrow Pending)": 1,
    "Custom Spec Approved (Escrow Pending)": 1,
    "Order Confirmed - Cash on Delivery": 1,
    "Payment Completed - Preparing Item": 1,
    "Custom Spec Approved - Ready for Dispatch": 1,
    "Sent to Nearby Post Office": 2,
    "Arriving Tomorrow": 3,
    "Dispatched & Delivered to Seller Payout": 4,
}

app = Flask(__name__)
app.secret_key = os.environ.get("FLASK_SECRET_KEY", "kalakuteera-3rd-sem-secret-key-2026")
app.config["UPLOAD_FOLDER"] = UPLOAD_FOLDER


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def ensure_columns(conn, table_name, required_cols):
    existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table_name})").fetchall()}
    for col_name, col_def in required_cols.items():
        if col_name not in existing:
            conn.execute(f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_def}")


def table_exists(conn, table_name):
    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
        (table_name,),
    ).fetchone()
    return row is not None


def init_db():
    os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)
    conn = get_db()
    cur = conn.cursor()

    cur.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            phone TEXT UNIQUE NOT NULL,
            email TEXT NOT NULL,
            password TEXT NOT NULL,
            role TEXT NOT NULL,
            district TEXT DEFAULT 'Mysuru',
            upi_id TEXT DEFAULT '',
            payout_info TEXT DEFAULT '',
            kyc_id TEXT DEFAULT '',
            kyc_doc TEXT DEFAULT '',
            is_verified INTEGER DEFAULT 0,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS products (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            seller_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            craft_type TEXT NOT NULL,
            category TEXT NOT NULL DEFAULT 'craft',
            district TEXT NOT NULL DEFAULT 'Mysuru',
            price REAL NOT NULL,
            unit TEXT NOT NULL DEFAULT 'piece',
            stock INTEGER NOT NULL DEFAULT 1,
            description TEXT NOT NULL DEFAULT '',
            image_file TEXT NOT NULL,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            buyer_id INTEGER NOT NULL,
            seller_id INTEGER NOT NULL,
            product_id INTEGER NOT NULL,
            product_name TEXT NOT NULL DEFAULT '',
            quantity INTEGER NOT NULL DEFAULT 1,
            base_price REAL NOT NULL DEFAULT 0,
            shipping_fee INTEGER NOT NULL DEFAULT 0,
            total_price INTEGER NOT NULL DEFAULT 0,
            custom_request TEXT DEFAULT '',
            sample_approved INTEGER NOT NULL DEFAULT 1,
            delivery_address TEXT NOT NULL DEFAULT '',
            pincode TEXT NOT NULL DEFAULT '',
            delivery_deadline TEXT NOT NULL DEFAULT '',
            payment_status TEXT NOT NULL DEFAULT 'Unpaid',
            payment_method TEXT NOT NULL DEFAULT 'Pending',
            order_status TEXT NOT NULL DEFAULT 'Order Placed (Escrow Pending)',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS gallery (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            image_file TEXT NOT NULL,
            description TEXT NOT NULL,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)

    ensure_columns(conn, "users", {
        "district": "TEXT DEFAULT 'Mysuru'",
        "upi_id": "TEXT DEFAULT ''",
        "payout_info": "TEXT DEFAULT ''",
        "kyc_id": "TEXT DEFAULT ''",
        "kyc_doc": "TEXT DEFAULT ''",
        "is_verified": "INTEGER DEFAULT 0",
    })
    ensure_columns(conn, "products", {
        "category": "TEXT NOT NULL DEFAULT 'craft'",
        "district": "TEXT NOT NULL DEFAULT 'Mysuru'",
        "unit": "TEXT NOT NULL DEFAULT 'piece'",
        "stock": "INTEGER NOT NULL DEFAULT 1",
        "description": "TEXT NOT NULL DEFAULT ''",
        "created_at": "TEXT DEFAULT ''",
    })
    ensure_columns(conn, "orders", {
        "product_name": "TEXT NOT NULL DEFAULT ''",
        "quantity": "INTEGER NOT NULL DEFAULT 1",
        "base_price": "REAL NOT NULL DEFAULT 0",
        "shipping_fee": "INTEGER NOT NULL DEFAULT 0",
        "total_price": "INTEGER NOT NULL DEFAULT 0",
        "custom_request": "TEXT DEFAULT ''",
        "sample_approved": "INTEGER NOT NULL DEFAULT 1",
        "delivery_address": "TEXT NOT NULL DEFAULT ''",
        "pincode": "TEXT NOT NULL DEFAULT ''",
        "delivery_deadline": "TEXT NOT NULL DEFAULT ''",
        "payment_status": "TEXT NOT NULL DEFAULT 'Unpaid'",
        "payment_method": "TEXT NOT NULL DEFAULT 'Pending'",
        "order_status": "TEXT NOT NULL DEFAULT 'Order Placed (Escrow Pending)'",
    })

    conn.commit()
    conn.close()


init_db()


def status_to_step(order_status):
    return STATUS_STEP_MAP.get(order_status or "", 1)


@app.context_processor
def inject_notifications():
    role = session.get("role")
    user_id = session.get("user_id")
    if role not in ("customer", "artisan"):
        return {"active_notifications": [], "status_to_step": status_to_step}

    conn = get_db()
    if role == "customer":
        rows = conn.execute(
            """
            SELECT p.id, p.name AS item_name, COALESCE(u.name, 'Artisan') AS uploader_name, 'craft' AS kind
            FROM products p
            LEFT JOIN users u ON p.seller_id = u.id
            WHERE COALESCE(p.category, 'craft') = 'craft'
              AND (? IS NULL OR p.seller_id != ?)
            ORDER BY p.id DESC
            LIMIT 10
            """,
            (user_id, user_id),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT p.id, p.name AS item_name, COALESCE(u.name, 'Supplier') AS uploader_name, 'material' AS kind
            FROM products p
            LEFT JOIN users u ON p.seller_id = u.id
            WHERE p.category = 'material'
              AND (? IS NULL OR p.seller_id != ?)
            ORDER BY p.id DESC
            LIMIT 10
            """,
            (user_id, user_id),
        ).fetchall()
    conn.close()

    items = []
    for r in rows:
        d = dict(r)
        if d["kind"] == "craft":
            d["message"] = f"{d['uploader_name']} uploaded craft: {d['item_name']}"
            d["url"] = f"/product/{d['id']}"
        else:
            d["message"] = f"{d['uploader_name']} uploaded material: {d['item_name']}"
            d["url"] = "/raw_materials"
        items.append(d)

    return {"active_notifications": items, "status_to_step": status_to_step}


def normalize_phone(raw_phone):
    digits = "".join(ch for ch in (raw_phone or "") if ch.isdigit())
    if len(digits) > 10 and digits.startswith("91"):
        digits = digits[2:]
    digits = digits.lstrip("0")
    return digits


def allowed_file(filename):
    return bool(filename and filename.strip())


def save_uploaded_file(file_storage):
    if not file_storage or not file_storage.filename:
        return None
    original_name = file_storage.filename.strip()
    if not allowed_file(original_name):
        return None
    ext = original_name.rsplit(".", 1)[1].lower() if "." in original_name else "jpg"
    clean_ext = "".join(ch for ch in ext if ch.isalnum()) or "jpg"
    unique_name = f"{uuid.uuid4().hex[:12]}.{clean_ext}"
    os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)
    full_path = os.path.join(app.config["UPLOAD_FOLDER"], unique_name)
    file_storage.save(full_path)
    return unique_name


def normalize_district(raw_district, product_name=""):
    d = (raw_district or "").strip().lower()
    combined = f"{d} {(product_name or '').lower()}"
    if "ramanagara" in combined or "channapatna" in combined or "ರಾಮನಗರ" in combined or "ಚನ್ನಪಟ್ಟಣ" in combined:
        return "Ramanagara"
    return "Mysuru"


KN_TO_EN_TERMS = {
    "ಸೀರೆ": "Saree",
    "ರೇಷ್ಮೆ ಸೀರೆ": "Silk Saree",
    "ಆಟಿಕೆ": "Toy",
    "ಮರದ ಆಟಿಕೆ": "Wooden Toy",
    "ಮಡಿಕೆ": "Pottery",
    "ಬುಟ್ಟಿ": "Basket",
    "ಬಿದಿರು ಬುಟ್ಟಿ": "Bamboo Basket",
    "ಬುಟ್ಟಿಗಲು": "Buttigalu",
    "ಕಚ್ಚಾ ವಸ್ತು": "Raw Material",
    "ಹದಗೊಳಿಸಿದ ಬಾಳೆ ನಾರಿನ ದಾರಗಳು": "Cured Banana Fiber Threads",
    "ಸೋಸಿದ ನದಿ ಜೇಡಿಮಣ್ಣು (ಕುಂಬಾರಿಕೆಗೆ)": "Filtered River Clay (For Pottery)",
    "ಚಿನ್ನದ ಜರಿ ದಾರಗಳು": "Gold Zari Threads",
    "ಬೆತ್ತದ ಸುರುಳಿಗಳು": "Cane Coils",
    "ನೈಸರ್ಗಿಕ ಅರಗು ರಾಳ": "Natural Shellac Resin",
    "ಸಾವಯವ ತರಕಾರಿ ಬಣ್ಣಗಳು": "Organic Vegetable Dyes",
    "ಬಣ್ಣಹಾಕದ ಕಚ್ಚಾ ರೇಷ್ಮೆ ನೂಲು": "Unbleached Raw Silk Yarn",
    "ಬೀಟೆ ಮರದ ತುಂಡುಗಳು": "Rosewood Timber Blocks",
    "ಆಲೆ ಮರದ ತುಂಡುಗಳು (ಮೃದು ಮರದ ತುಂಡುಗಳು)": "Wrightia Tinctoria (Softwood Blocks)",
    "ವಿನಯ್ ಗ್ರಾಮ ಜೇಡಿಮಣ್ಣು ಮತ್ತು ನಾರು ಕಾರ್ಖಾನೆ": "Vinay Grama Clay & Fiber Works",
    "ಮಹೇಶ್ ಮೈಸೂರು ಜರಿ ಮತ್ತು ದಾರಗಳ ಕೇಂದ್ರ": "mahesh Mysore Zari & Threads Hub",
    "ಕಾವೇರಿ ಬಿದಿರು ಮತ್ತು ಬೆತ್ತದ ಡಿಪೋ": "Cauvery Bamboo & Cane Depot",
    "ಪ್ರಕೃತಿ ನೈಸರ್ಗಿಕ ಬಣ್ಣಗಳು ಮತ್ತು ರಾಳಗಳು": "Prakruthi Natural Dyes & Resins",
    "ಶ್ರೀನಿವಾಸ ರೇಷ್ಮೆ ನೂಲು": "srinivasa silk yarn",
    "ಶ್ರೀ ನಂದಿ ಟಿಂಬರ್ ಮತ್ತು ಬಣ್ಣಗಳು": "Sri Nandi Timber & Dyes",
}

EN_TO_KN_TERMS = {v.lower(): k for k, v in KN_TO_EN_TERMS.items()}

_TRANSLATION_CACHE = {}

_EN_TO_KN_CHAR_MAP = {
    "a": "ಅ", "b": "ಬ", "c": "ಸಿ", "d": "ಡ", "e": "ಎ", "f": "ಫ", "g": "ಗ",
    "h": "ಹ", "i": "ಇ", "j": "ಜ", "k": "ಕ", "l": "ಲ", "m": "ಮ", "n": "ನ",
    "o": "ಒ", "p": "ಪ", "q": "ಕ್ಯು", "r": "ರ", "s": "ಸ", "t": "ಟ", "u": "ಉ",
    "v": "ವ", "w": "ವ", "x": "ಎಕ್ಸ್", "y": "ಯ", "z": "ಝ",
}


def _fallback_kannada_script(text):
    out = []
    for ch in text:
        low = ch.lower()
        if low in _EN_TO_KN_CHAR_MAP:
            out.append(_EN_TO_KN_CHAR_MAP[low])
        else:
            out.append(ch)
    return "".join(out)


def translate_text(text, target_lang="en"):
    clean = (text or "").strip()
    if not clean:
        return ""
    lang = "kn" if target_lang == "kn" else "en"
    cache_key = (lang, clean.lower())
    if cache_key in _TRANSLATION_CACHE:
        return _TRANSLATION_CACHE[cache_key]

    lower_clean = clean.lower()
    if lang == "en" and clean in KN_TO_EN_TERMS:
        result = KN_TO_EN_TERMS[clean]
        _TRANSLATION_CACHE[cache_key] = result
        return result
    if lang == "kn" and lower_clean in EN_TO_KN_TERMS:
        result = EN_TO_KN_TERMS[lower_clean]
        _TRANSLATION_CACHE[cache_key] = result
        return result

    if GoogleTranslator is not None:
        try:
            translated = GoogleTranslator(source="auto", target=lang).translate(clean)
            if translated and translated.strip():
                result = translated.strip()
                if lang == "kn" and result.lower() == lower_clean and any("a" <= c.lower() <= "z" for c in result):
                    result = _fallback_kannada_script(clean)
                _TRANSLATION_CACHE[cache_key] = result
                return result
        except Exception:
            pass

    if lang == "kn" and any("a" <= c.lower() <= "z" for c in clean):
        result = _fallback_kannada_script(clean)
        _TRANSLATION_CACHE[cache_key] = result
        return result

    _TRANSLATION_CACHE[cache_key] = clean
    return clean


def calculate_order_totals(base_price, quantity, shipping_fee=0):
    clean_base = max(0.0, float(base_price or 0))
    clean_qty = max(1, int(quantity or 1))
    clean_shipping = max(0, int(round(float(shipping_fee or 0))))
    unit_with_fee = int(round(clean_base * 1.10))
    items_total = int(unit_with_fee * clean_qty)
    total_price = int(items_total + clean_shipping)
    seller_payout = int(round(clean_base * clean_qty))
    return unit_with_fee, total_price, seller_payout, clean_shipping


def format_product_row(row, lang="en"):
    item = dict(row)
    unit_with_fee, _, _, _ = calculate_order_totals(item.get("price") or 0, 1, 0)
    item["final_price"] = unit_with_fee
    raw_name = item.get("name") or ""
    if lang == "kn":
        item["display_name"] = translate_text(raw_name, "kn")
    else:
        item["display_name"] = translate_text(raw_name, "en")
    item["name"] = item["display_name"]
    raw_seller = item.get("seller_name") or ""
    if lang == "kn":
        item["seller_name"] = translate_text(raw_seller, "kn")
    else:
        item["seller_name"] = translate_text(raw_seller, "en")
    return item


def verify_password_safe(stored_hash, plain_password):
    if not stored_hash or plain_password is None:
        return False
    try:
        if check_password_hash(stored_hash, plain_password):
            return True
    except Exception:
        pass
    return stored_hash == plain_password


def build_upi_qr_data_uri(amount, order_id):
    amt = int(round(float(amount or 0)))
    upi_uri = (
        "upi://pay?"
        + urllib.parse.urlencode({
            "pa": "kalakuteera@upi",
            "pn": "Kalakuteera",
            "am": str(amt),
            "cu": "INR",
            "tn": f"Kalakuteera Order #{order_id}",
        })
    )
    if qrcode is not None:
        qr = qrcode.QRCode(version=2, error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=5, border=2)
        qr.add_data(upi_uri)
        qr.make(fit=True)
        img = qr.make_image(fill_color="#1b120e", back_color="#ffffff")
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        return f"data:image/png;base64,{b64}", upi_uri

    size = 21
    grid = [[0 for _ in range(size)] for _ in range(size)]

    def draw_finder(top, left):
        for r in range(-1, 8):
            for c in range(-1, 8):
                rr, cc = top + r, left + c
                if 0 <= rr < size and 0 <= cc < size:
                    if r in (-1, 7) or c in (-1, 7):
                        grid[rr][cc] = 0
                    elif r in (0, 6) or c in (0, 6):
                        grid[rr][cc] = 1
                    elif 2 <= r <= 4 and 2 <= c <= 4:
                        grid[rr][cc] = 1
                    else:
                        grid[rr][cc] = 0

    draw_finder(0, 0)
    draw_finder(0, size - 7)
    draw_finder(size - 7, 0)

    payload_bytes = upi_uri.encode("utf-8")
    bit_idx = 0
    for r in range(size):
        for c in range(size):
            in_top_left = r < 8 and c < 8
            in_top_right = r < 8 and c >= size - 8
            in_bot_left = r >= size - 8 and c < 8
            if in_top_left or in_top_right or in_bot_left:
                continue
            byte_val = payload_bytes[(bit_idx // 8) % len(payload_bytes)]
            bit = (byte_val >> (7 - (bit_idx % 8))) & 1
            checker = (r + c) % 2 == 0
            grid[r][c] = 1 if (bit ^ checker) else 0
            bit_idx += 1

    scale = 8
    border = 16
    img_px = size * scale + border * 2
    rects = []
    for r in range(size):
        for c in range(size):
            if grid[r][c] == 1:
                x = border + c * scale
                y = border + r * scale
                rects.append(f'<rect x="{x}" y="{y}" width="{scale}" height="{scale}" fill="#1b120e"/>')
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{img_px}" height="{img_px}" viewBox="0 0 {img_px} {img_px}">'
        f'<rect width="{img_px}" height="{img_px}" fill="#ffffff"/>'
        + "".join(rects)
        + "</svg>"
    )
    b64_svg = base64.b64encode(svg.encode("utf-8")).decode("ascii")
    return f"data:image/svg+xml;base64,{b64_svg}", upi_uri


def _find_user_by_identifier(conn, identifier):
    clean_id = (identifier or "").strip()
    norm_id = normalize_phone(clean_id)
    candidates = conn.execute("SELECT * FROM users").fetchall()
    for row in candidates:
        r = dict(row)
        db_phone = (r.get("phone") or "").strip()
        db_email = (r.get("email") or "").strip().lower()
        db_kyc = (r.get("kyc_id") or "").strip().lower()
        if db_phone == clean_id or db_email == clean_id.lower() or (db_kyc and db_kyc == clean_id.lower()):
            return row
        if norm_id and normalize_phone(db_phone) == norm_id:
            return row
    return None


@app.route("/set_lang/<lang_code>")
def set_lang(lang_code):
    session["lang"] = "kn" if lang_code == "kn" else "en"
    ref = request.referrer or "/"
    if request.host_url not in ref and not ref.startswith("/"):
        ref = "/"
    return redirect(ref)


@app.route("/assistant")
def assistant_page():
    return render_template("assistant.html", reply_message=None)


@app.route("/process_voice", methods=["POST"])
def process_voice():
    cmd = (request.form.get("command") or "").strip().lower()
    if any(k in cmd for k in ["buy", "shop", "home", "craft", "ಖರೀದಿ", "ಅಂಗಡಿ", "ಮುಖಪುಟ"]):
        return redirect("/")
    if any(k in cmd for k in ["login", "sign", "kyc", "ಪ್ರವೇಶ", "ಲಾಗಿನ್"]):
        return redirect("/login")
    if any(k in cmd for k in ["dashboard", "sell", "upload", "ಮಾರಾಟ", "ಮಾಹಿತಿ"]):
        return redirect("/dashboard")
    if any(k in cmd for k in ["gallery", "visit", "photo", "ಚಿತ್ರಸಂಪುಟ", "ಫೋಟೋ"]):
        return redirect("/gallery")
    if any(k in cmd for k in ["help", "guide", "ಸಹಾಯ"]):
        return redirect("/help")

    lang = session.get("lang", "en")
    msg = (
        "ಆಜ್ಞೆ ಗುರುತಿಸಲಾಗಿಲ್ಲ. 'ಖರೀದಿ', 'ಪ್ರವೇಶ', 'ಮಾಹಿತಿ ಫಲಕ', ಅಥವಾ 'ಚಿತ್ರಸಂಪುಟ' ಎಂದು ಪ್ರಯತ್ನಿಸಿ."
        if lang == "kn"
        else "Command not recognized. Try typing: buy, login, dashboard, gallery, or help."
    )
    return render_template("assistant.html", reply_message=msg)


@app.route("/help")
def help_page():
    return render_template("help.html")


@app.route("/gallery")
def gallery_page():
    conn = get_db()
    photos = conn.execute("SELECT * FROM gallery ORDER BY id DESC").fetchall()
    conn.close()
    return render_template("gallery.html", photos=photos, error=None, success=None)


@app.route("/gallery/upload", methods=["POST"])
def gallery_upload():
    if session.get("role") != "admin":
        return redirect("/admin/login")

    description = (request.form.get("description") or "").strip()
    saved_file = save_uploaded_file(request.files.get("photo"))
    if not saved_file or not description:
        conn = get_db()
        photos = conn.execute("SELECT * FROM gallery ORDER BY id DESC").fetchall()
        conn.close()
        return render_template("gallery.html", photos=photos, error="Please provide a valid image and caption.", success=None)

    conn = get_db()
    conn.execute("INSERT INTO gallery (image_file, description) VALUES (?, ?)", (saved_file, description))
    conn.commit()
    photos = conn.execute("SELECT * FROM gallery ORDER BY id DESC").fetchall()
    conn.close()
    return render_template("gallery.html", photos=photos, error=None, success="Photo added to gallery.")


@app.route("/gallery/delete/<int:photo_id>", methods=["POST"])
def gallery_delete(photo_id):
    if session.get("role") != "admin":
        return redirect("/admin/login")
    conn = get_db()
    conn.execute("DELETE FROM gallery WHERE id = ?", (photo_id,))
    conn.commit()
    conn.close()
    return redirect("/gallery")


@app.route("/")
def index():
    lang = session.get("lang", "en")
    role = session.get("role")

    if role == "supplier":
        return redirect("/dashboard/supplier")

    district = (request.args.get("district") or "").strip()
    search_query = (request.args.get("q") or "").strip()

    sql = """
        SELECT p.*, COALESCE(u.name, 'Artisan') AS seller_name
        FROM products p
        LEFT JOIN users u ON p.seller_id = u.id
        WHERE COALESCE(p.category, 'craft') = 'craft'
    """
    params = []

    if district in ("Mysuru", "Ramanagara"):
        sql += " AND p.district = ?"
        params.append(district)

    if search_query:
        translated_q = translate_text(search_query, "en")
        terms = {search_query.lower()}
        if translated_q:
            terms.add(translated_q.lower())
        clauses = []
        for t in terms:
            like_t = f"%{t}%"
            clauses.append(
                "(LOWER(p.name) LIKE LOWER(?) OR LOWER(p.craft_type) LIKE LOWER(?) OR LOWER(p.district) LIKE LOWER(?) OR LOWER(COALESCE(u.name, '')) LIKE LOWER(?))"
            )
            params.extend([like_t, like_t, like_t, like_t])
        sql += " AND (" + " OR ".join(clauses) + ")"

    sql += " ORDER BY p.id DESC"

    conn = get_db()
    rows = conn.execute(sql, params).fetchall()
    conn.close()

    products = [format_product_row(r, lang) for r in rows]
    return render_template("index.html", products=products, search_query=search_query)


@app.route("/product/<int:product_id>")
def product_detail(product_id):
    role = session.get("role")
    if role == "supplier":
        return redirect("/dashboard/supplier")

    lang = session.get("lang", "en")
    conn = get_db()
    row = conn.execute("""
        SELECT p.*, COALESCE(u.name, 'Artisan') AS seller_name
        FROM products p
        LEFT JOIN users u ON p.seller_id = u.id
        WHERE p.id = ?
    """, (product_id,)).fetchone()
    conn.close()

    if not row:
        return redirect("/")

    product = format_product_row(row, lang)
    is_own_product = session.get("user_id") == row["seller_id"]
    item_category = row["category"] or "craft"

    block_reason = None
    if is_own_product:
        if role == "artisan":
            block_reason = "Artisans cannot buy their own listed products."
        elif role == "supplier":
            block_reason = "Suppliers cannot buy their own listed raw materials."
        else:
            block_reason = "You cannot buy your own listed product."
    elif item_category == "material" and role != "artisan":
        block_reason = "Only logged-in artisans can order raw materials."
    elif item_category == "craft" and role == "artisan":
        block_reason = "Artisans cannot access customer craft purchases."

    return render_template(
        "product.html",
        product=product,
        is_own_product=is_own_product,
        block_reason=block_reason,
    )


@app.route("/raw_materials")
def raw_materials():
    role = session.get("role")
    if role == "supplier":
        return redirect("/dashboard/supplier")
    if role != "artisan":
        return redirect("/login")

    lang = session.get("lang", "en")
    district = (request.args.get("district") or "").strip()

    sql = """
        SELECT p.*, COALESCE(u.name, 'Supplier') AS seller_name
        FROM products p
        LEFT JOIN users u ON p.seller_id = u.id
        WHERE p.category = 'material'
    """
    params = []
    if district in ("Mysuru", "Ramanagara"):
        sql += " AND p.district = ?"
        params.append(district)
    sql += " ORDER BY p.id DESC"

    conn = get_db()
    rows = conn.execute(sql, params).fetchall()
    conn.close()

    products = [format_product_row(r, lang) for r in rows]
    return render_template("raw_materials.html", products=products)


@app.route("/login", methods=["GET", "POST"])
def login_page():
    if request.method == "GET":
        return render_template("login.html", error=None, success=None)

    action = (request.form.get("action") or "").strip()
    conn = get_db()

    try:
        if action == "login":
            identifier = (request.form.get("identifier") or "").strip()
            password = request.form.get("password") or ""
            expected_role = (request.form.get("expected_role") or "").strip().lower()

            if not identifier or not password:
                return render_template("login.html", error="Please enter your mobile/email/ID and password.", success=None)

            user = _find_user_by_identifier(conn, identifier)

            if not user and table_exists(conn, "Users"):
                legacy_user = conn.execute(
                    "SELECT * FROM Users WHERE REPLACE(TRIM(phone), ' ', '') = REPLACE(?, ' ', '') OR LOWER(TRIM(email)) = LOWER(?)",
                    (identifier, identifier),
                ).fetchone()
                if legacy_user and verify_password_safe(legacy_user["password"], password):
                    l_dict = dict(legacy_user)
                    l_role = (l_dict.get("role") or "customer").strip().lower()
                    if l_role in ("artisan", "supplier"):
                        return render_template(
                            "login.html",
                            error="Your KYC account is pending Admin approval.",
                            success=None,
                        )
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO users (name, phone, email, password, role, is_verified)
                        VALUES (?, ?, ?, ?, ?, 1)
                        """,
                        (
                            l_dict.get("name") or "User",
                            l_dict.get("phone") or identifier,
                            l_dict.get("email") or identifier,
                            l_dict.get("password") or "",
                            l_role,
                        ),
                    )
                    conn.commit()
                    user = _find_user_by_identifier(conn, identifier)

            if not user:
                return render_template(
                    "login.html",
                    error=f"No account found for '{identifier}'. Check the number/email or sign up first.",
                    success=None,
                )

            if not verify_password_safe(user["password"], password):
                return render_template(
                    "login.html",
                    error="Password did not match for this account. Check caps/spaces or reset password below.",
                    success=None,
                )

            user_dict = dict(user)
            user_role = (user_dict.get("role") or "customer").strip().lower()

            if expected_role == "customer" and user_role not in ("customer", "admin"):
                return render_template(
                    "login.html",
                    error=f"Access denied: this account is registered as '{user_role}', not 'customer'. Please use the Seller login.",
                    success=None,
                )
            if expected_role in ("artisan", "supplier") and user_role == "customer":
                return render_template(
                    "login.html",
                    error="Access denied: this account is registered as 'customer'. Please use the Customer login.",
                    success=None,
                )

            if user_role == "admin":
                current_lang = session.get("lang", "en")
                session.clear()
                session["lang"] = "kn" if current_lang == "kn" else "en"
                session["role"] = "admin"
                session["user_id"] = user_dict["id"]
                session["user_name"] = user_dict["name"]
                return redirect("/admin")

            if user_role in ("artisan", "supplier") and int(user_dict.get("is_verified") or 0) != 1:
                return render_template(
                    "login.html",
                    error="Your KYC account is pending Admin approval.",
                    success=None,
                )

            current_lang = session.get("lang", "en")
            session.clear()
            session["lang"] = "kn" if current_lang == "kn" else "en"
            session["user_id"] = user_dict["id"]
            session["user_name"] = user_dict["name"]
            session["role"] = user_role

            if user_role == "artisan":
                return redirect("/dashboard/artisan")
            if user_role == "supplier":
                return redirect("/dashboard/supplier")
            return redirect("/dashboard")

        elif action == "signup":
            role = (request.form.get("role") or "customer").strip().lower()
            if role not in ("customer", "artisan", "supplier"):
                role = "customer"

            name = (request.form.get("name") or "").strip()
            phone = (request.form.get("phone") or "").strip()
            email_or_id = (request.form.get("email") or request.form.get("kyc_id") or "").strip()
            payout_info = (request.form.get("payout_info") or "").strip()
            password = request.form.get("password") or ""
            district = normalize_district(request.form.get("district"))
            kyc_doc_file = save_uploaded_file(request.files.get("kyc_doc"))

            if not name or not phone or not password:
                return render_template("login.html", error="Name, mobile number, and password are required.", success=None)

            if role in ("artisan", "supplier"):
                missing = []
                if not email_or_id:
                    missing.append("KYC ID number")
                if not kyc_doc_file:
                    missing.append("KYC ID photo/document")
                if not payout_info:
                    missing.append("UPI ID or Bank Account / IFSC")
                if missing:
                    return render_template(
                        "login.html",
                        error="Missing required field(s): " + ", ".join(missing) + ".",
                        success=None,
                    )

            hashed_pw = generate_password_hash(password)
            is_verified = 1 if role == "customer" else 0
            kyc_id = email_or_id if role in ("artisan", "supplier") else ""
            email_val = email_or_id if "@" in email_or_id else f"{phone}@kalakuteera.local"

            existing = _find_user_by_identifier(conn, phone) or _find_user_by_identifier(conn, email_val)
            if not existing and table_exists(conn, "Users"):
                existing = conn.execute(
                    "SELECT id FROM Users WHERE REPLACE(TRIM(phone), ' ', '') = REPLACE(?, ' ', '') OR LOWER(TRIM(email)) = LOWER(?)",
                    (phone, email_val),
                ).fetchone()

            if existing:
                return render_template(
                    "login.html",
                    error="An account with this mobile number or email/ID already exists.",
                    success=None,
                )

            try:
                conn.execute(
                    """
                    INSERT INTO users (name, phone, email, password, role, district, payout_info, kyc_id, kyc_doc, is_verified)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (name, phone, email_val, hashed_pw, role, district, payout_info, kyc_id, kyc_doc_file or "", is_verified),
                )
                if table_exists(conn, "Users"):
                    try:
                        conn.execute(
                            "INSERT INTO Users (name, phone, email, password, role) VALUES (?, ?, ?, ?, ?)",
                            (name, phone, email_val, hashed_pw, role),
                        )
                    except sqlite3.IntegrityError:
                        pass
                conn.commit()
            except sqlite3.IntegrityError:
                return render_template(
                    "login.html",
                    error="That mobile number or email/ID is already registered. Please use a different one.",
                    success=None,
                )

            if role == "customer":
                return render_template("login.html", error=None, success="Customer account created! You can log in now.")
            return render_template(
                "login.html",
                error=None,
                success="KYC ID, payout details, and document submitted! Once Admin approves your account, you can log in.",
            )

        elif action == "reset_password":
            phone = (request.form.get("phone") or "").strip()
            otp = (request.form.get("otp") or "").strip()
            new_password = request.form.get("new_password") or ""

            if otp != DEMO_OTP:
                return render_template("login.html", error="Invalid OTP. Use demo OTP: 1234", success=None)
            if not phone or not new_password:
                return render_template("login.html", error="Mobile number and new password are required.", success=None)

            user = _find_user_by_identifier(conn, phone)
            if not user:
                return render_template("login.html", error="No account found with that mobile number.", success=None)

            hashed_new = generate_password_hash(new_password)
            conn.execute(
                "UPDATE users SET password = ? WHERE id = ?",
                (hashed_new, user["id"]),
            )
            if table_exists(conn, "Users"):
                conn.execute(
                    "UPDATE Users SET password = ? WHERE REPLACE(TRIM(phone), ' ', '') = REPLACE(?, ' ', '')",
                    (hashed_new, phone),
                )
            conn.commit()
            return render_template("login.html", error=None, success="Password updated successfully! Please log in.")

        return render_template("login.html", error="Invalid form submission.", success=None)
    finally:
        conn.close()


@app.route("/logout")
def logout():
    lang = session.get("lang", "en")
    session.clear()
    session["lang"] = lang
    return redirect("/login")


@app.route("/dashboard")
def dashboard_router():
    role = session.get("role")
    if role == "artisan":
        return redirect("/dashboard/artisan")
    if role == "supplier":
        return redirect("/dashboard/supplier")
    if role == "customer":
        return redirect("/dashboard/customer")
    if role == "admin":
        return redirect("/admin")
    return redirect("/login")


@app.route("/dashboard/customer")
def customer_dashboard():
    role = session.get("role")
    if role != "customer":
        return redirect("/dashboard" if role else "/login")

    lang = session.get("lang", "en")
    user_id = session.get("user_id")
    conn = get_db()
    rows = conn.execute(
        """
        SELECT o.*, COALESCE(u.name, 'Artisan') AS seller_name, p.district
        FROM orders o
        LEFT JOIN users u ON o.seller_id = u.id
        LEFT JOIN products p ON o.product_id = p.id
        WHERE o.buyer_id = ?
        ORDER BY o.id DESC
        """,
        (user_id,),
    ).fetchall()
    conn.close()

    orders = []
    for r in rows:
        item = dict(r)
        item["district"] = item.get("district") or "Mysuru"
        if lang == "kn":
            item["product_name"] = translate_text(item["product_name"], "kn")
        orders.append(item)

    return render_template("customer_dashboard.html", orders=orders)


@app.route("/update_payout", methods=["POST"])
def update_payout():
    role = session.get("role")
    user_id = session.get("user_id")
    if role not in ("artisan", "supplier") or not user_id:
        return redirect("/login")

    payout_info = (request.form.get("payout_info") or "").strip()
    if payout_info:
        conn = get_db()
        conn.execute("UPDATE users SET payout_info = ? WHERE id = ?", (payout_info, user_id))
        conn.commit()
        conn.close()

    return redirect("/dashboard/artisan" if role == "artisan" else "/dashboard/supplier")


def _build_seller_orders(conn, user_id):
    seller = conn.execute("SELECT payout_info FROM users WHERE id = ?", (user_id,)).fetchone()
    orders = conn.execute(
        """
        SELECT o.*, COALESCE(b.name, 'Buyer') AS buyer_name, COALESCE(b.phone, '') AS buyer_phone
        FROM orders o
        LEFT JOIN users b ON o.buyer_id = b.id
        WHERE o.seller_id = ?
        ORDER BY o.id DESC
        """,
        (user_id,),
    ).fetchall()

    formatted_orders = []
    for o in orders:
        item = dict(o)
        item["custom_request"] = translate_text(item.get("custom_request") or "", "kn")
        _, _, seller_payout, _ = calculate_order_totals(
            item.get("base_price") or 0,
            item.get("quantity") or 1,
            0,
        )
        item["seller_payout"] = seller_payout
        formatted_orders.append(item)

    payout_info = seller["payout_info"] if seller else ""
    return formatted_orders, payout_info


def _build_buyer_orders(conn, user_id, lang="en"):
    rows = conn.execute(
        """
        SELECT o.*, COALESCE(u.name, 'Supplier') AS seller_name, COALESCE(p.district, 'Mysuru') AS district
        FROM orders o
        LEFT JOIN users u ON o.seller_id = u.id
        LEFT JOIN products p ON o.product_id = p.id
        WHERE o.buyer_id = ?
        ORDER BY o.id DESC
        """,
        (user_id,),
    ).fetchall()
    result = []
    for r in rows:
        item = dict(r)
        if lang == "kn":
            item["product_name"] = translate_text(item["product_name"], "kn")
        result.append(item)
    return result


def _insert_product_once(conn, user_id, name, craft_type, category, district, price, unit, stock, description, saved_file):
    standardized_name = translate_text(name, "en") or name
    clean_stock = max(1, int(stock or 1))
    cutoff = (datetime.now() - timedelta(seconds=15)).strftime("%Y-%m-%d %H:%M:%S")

    recent_dup = conn.execute(
        """
        SELECT id FROM products
        WHERE seller_id = ?
          AND LOWER(TRIM(name)) = LOWER(TRIM(?))
          AND LOWER(TRIM(craft_type)) = LOWER(TRIM(?))
          AND category = ?
          AND price = ?
          AND COALESCE(created_at, '') >= ?
        """,
        (user_id, standardized_name, craft_type, category, price, cutoff),
    ).fetchone()

    if recent_dup:
        return

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn.execute(
        """
        INSERT INTO products (seller_id, name, craft_type, category, district, price, unit, stock, description, image_file, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (user_id, standardized_name, craft_type, category, district, price, unit, clean_stock, description, saved_file, now_str),
    )
    conn.commit()


@app.route("/dashboard/artisan", methods=["GET", "POST"])
def artisan_dashboard():
    role = session.get("role")
    if role != "artisan":
        return redirect("/dashboard" if role else "/login")

    lang = session.get("lang", "en")
    user_id = session.get("user_id")
    conn = get_db()

    if request.method == "POST":
        name = (request.form.get("name") or "").strip()
        craft_type = (request.form.get("craft_type") or "Handicraft").strip()
        district = normalize_district(request.form.get("district"), f"{craft_type} {name}")
        price = float(request.form.get("price") or 0)
        unit = (request.form.get("unit") or "piece").strip()
        stock = int(request.form.get("stock") or 1)
        description = (request.form.get("description") or f"{craft_type} from {district}").strip()
        saved_file = save_uploaded_file(request.files.get("photo"))

        if name and price > 0 and stock > 0 and saved_file:
            _insert_product_once(
                conn, user_id, name, craft_type, "craft", district, price, unit, stock, description, saved_file
            )
            conn.close()
            return redirect("/dashboard/artisan")

    formatted_orders, payout_info = _build_seller_orders(conn, user_id)
    material_orders = _build_buyer_orders(conn, user_id, lang)
    conn.close()
    return render_template(
        "upload.html",
        orders=formatted_orders,
        material_orders=material_orders,
        payout_info=payout_info,
    )


@app.route("/dashboard/supplier", methods=["GET", "POST"])
def supplier_dashboard():
    role = session.get("role")
    if role != "supplier":
        return redirect("/dashboard" if role else "/login")

    user_id = session.get("user_id")
    conn = get_db()

    if request.method == "POST":
        name = (request.form.get("name") or "").strip()
        craft_type = (request.form.get("craft_type") or "General Material").strip()
        district = normalize_district(request.form.get("district"), f"{craft_type} {name}")
        price = float(request.form.get("price") or 0)
        unit = (request.form.get("unit") or "kg").strip()
        stock = int(request.form.get("stock") or 1)
        description = (request.form.get("description") or f"{craft_type} from {district}").strip()
        saved_file = save_uploaded_file(request.files.get("photo"))

        if name and price > 0 and stock > 0 and saved_file:
            _insert_product_once(
                conn, user_id, name, craft_type, "material", district, price, unit, stock, description, saved_file
            )
            conn.close()
            return redirect("/dashboard/supplier")

    formatted_orders, payout_info = _build_seller_orders(conn, user_id)
    conn.close()
    return render_template("supplier_dashboard.html", orders=formatted_orders, payout_info=payout_info)


@app.route("/place_order/<int:product_id>", methods=["POST"])
def place_order(product_id):
    role = session.get("role")
    buyer_id = session.get("user_id")
    if not buyer_id or role not in ("customer", "artisan"):
        return redirect("/login")

    conn = get_db()
    product = conn.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
    if not product:
        conn.close()
        return redirect("/")

    if product["seller_id"] == buyer_id:
        conn.close()
        return redirect(f"/product/{product_id}")

    item_category = product["category"] or "craft"
    if item_category == "material" and role != "artisan":
        conn.close()
        return redirect("/dashboard" if role == "supplier" else "/login")

    if item_category == "craft" and role != "customer":
        conn.close()
        return redirect("/dashboard/artisan" if role == "artisan" else "/login")

    quantity = max(1, int(request.form.get("quantity") or 1))
    delivery_address = (request.form.get("delivery_address") or "").strip()
    pincode = (request.form.get("pincode") or "").strip()
    custom_request = (request.form.get("custom_request") or "").strip()
    delivery_deadline = (request.form.get("delivery_date") or "").strip()
    if not delivery_deadline:
        delivery_deadline = (datetime.now() + timedelta(days=5)).strftime("%Y-%m-%d")

    if not delivery_address or not pincode:
        conn.close()
        return redirect(f"/product/{product_id}")

    upd = conn.execute(
        "UPDATE products SET stock = stock - ? WHERE id = ? AND stock >= ?",
        (quantity, product_id, quantity),
    )
    if upd.rowcount == 0:
        conn.close()
        return redirect(f"/product/{product_id}")

    shipping_fee = int(request.form.get("shipping_fee") or 40)
    base_price = float(product["price"])
    _, total_price, _, clean_shipping = calculate_order_totals(base_price, quantity, shipping_fee)
    needs_sample_check = 1 if not custom_request else 0

    cur = conn.execute(
        """
        INSERT INTO orders (
            buyer_id, seller_id, product_id, product_name, quantity,
            base_price, shipping_fee, total_price, custom_request, sample_approved,
            delivery_address, pincode, delivery_deadline,
            payment_status, payment_method, order_status
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Unpaid', 'Pending', 'Order Placed (Escrow Pending)')
        """,
        (
            buyer_id,
            product["seller_id"],
            product_id,
            product["name"],
            quantity,
            base_price,
            clean_shipping,
            total_price,
            custom_request,
            needs_sample_check,
            delivery_address,
            pincode,
            delivery_deadline,
        ),
    )
    order_id = cur.lastrowid
    conn.commit()
    conn.close()

    return redirect(f"/payment/{order_id}")


@app.route("/approve_sample/<int:order_id>", methods=["POST"])
def approve_sample(order_id):
    user_id = session.get("user_id")
    if not user_id:
        return redirect("/login")

    conn = get_db()
    order = conn.execute("SELECT * FROM orders WHERE id = ? AND buyer_id = ?", (order_id, user_id)).fetchone()
    if order:
        conn.execute(
            """
            UPDATE orders
            SET sample_approved = 1,
                order_status = CASE
                    WHEN payment_status = 'Unpaid' THEN 'Custom Spec Approved (Escrow Pending)'
                    ELSE 'Custom Spec Approved - Ready for Dispatch'
                END
            WHERE id = ?
            """,
            (order_id,),
        )
        conn.commit()
    conn.close()

    return redirect("/dashboard/customer")


@app.route("/payment/<int:order_id>", methods=["GET", "POST"])
def payment_page(order_id):
    user_id = session.get("user_id")
    if not user_id:
        return redirect("/login")

    conn = get_db()
    order = conn.execute("SELECT * FROM orders WHERE id = ? AND buyer_id = ?", (order_id, user_id)).fetchone()
    if not order:
        conn.close()
        return redirect("/dashboard")

    if request.method == "POST":
        payment_method = (request.form.get("payment_method") or "UPI / QR Code").strip()
        
        # PURE PYTHON VALIDATION REPLACING JAVASCRIPT
        err_msg = None
        upi_id = (request.form.get("upi_id") or "").strip()
        card_num = "".join((request.form.get("card_number") or "").split())
        card_exp = (request.form.get("card_expiry") or "").strip()
        card_cvv = (request.form.get("card_cvv") or "").strip()
        bank_name = (request.form.get("bank_name") or "").strip()
        nb_user = (request.form.get("nb_user") or "").strip()

        # Relaxed UPI validation rule applied here:
        if payment_method == "UPI / QR Code" and "@" not in upi_id:
            err_msg = "Please enter a valid UPI ID (for example, name@upi)."
        elif payment_method == "Debit / Credit Card" and (len(card_num) < 12 or not card_exp or len(card_cvv) < 3):
            err_msg = "Please enter card number, expiry (MM/YY), and CVV."
        elif payment_method == "Net Banking" and (not bank_name or not nb_user):
            err_msg = "Please select a bank and enter your Net Banking User ID."

        if err_msg:
            qr_data_uri, upi_uri = build_upi_qr_data_uri(order["total_price"] or 0, order["id"])
            conn.close()
            return render_template(
                "payment.html",
                order=order,
                qr_data_uri=qr_data_uri,
                upi_uri=upi_uri,
                error=err_msg,
                selected_method=payment_method,
                form_upi=upi_id,
                form_card=request.form.get("card_number") or "",
                form_expiry=card_exp,
                form_bank=bank_name,
                form_nb_user=nb_user,
            )

        new_pay_status = "Pending (Cash on Delivery)" if payment_method == "Cash on Delivery" else "Paid (Escrow Held)"
        new_order_status = "Order Confirmed - Cash on Delivery" if payment_method == "Cash on Delivery" else "Payment Completed - Preparing Item"
        conn.execute(
            """
            UPDATE orders
            SET payment_status = ?,
                payment_method = ?,
                order_status = ?
            WHERE id = ?
            """,
            (new_pay_status, payment_method, new_order_status, order_id),
        )
        conn.commit()
        conn.close()
        return redirect(f"/receipt/{order_id}")

    conn.close()
    qr_data_uri, upi_uri = build_upi_qr_data_uri(order["total_price"] or 0, order["id"])
    return render_template("payment.html", order=order, qr_data_uri=qr_data_uri, upi_uri=upi_uri)
@app.route("/receipt/<int:order_id>")
def receipt_page(order_id):
    user_id = session.get("user_id")
    if not user_id:
        return redirect("/login")

    conn = get_db()
    order = conn.execute(
        """
        SELECT o.*, COALESCE(u.name, 'Artisan') AS seller_name, COALESCE(u.payout_info, '') AS seller_payout_info
        FROM orders o
        LEFT JOIN users u ON o.seller_id = u.id
        WHERE o.id = ? AND o.buyer_id = ?
        """,
        (order_id, user_id),
    ).fetchone()
    conn.close()

    if not order:
        return redirect("/dashboard")

    return render_template("receipt.html", order=order)


@app.route("/update_order_status/<int:order_id>", methods=["POST"])
def update_order_status(order_id):
    role = session.get("role")
    user_id = session.get("user_id")
    if role not in ("artisan", "supplier"):
        return redirect("/login")

    new_status = (request.form.get("order_status") or "").strip()
    if new_status in ALLOWED_ORDER_STATUSES:
        conn = get_db()
        order = conn.execute("SELECT * FROM orders WHERE id = ? AND seller_id = ?", (order_id, user_id)).fetchone()
        if order:
            conn.execute(
                """
                UPDATE orders
                SET order_status = ?,
                    payment_status = ?
                WHERE id = ?
                """,
                (new_status, ALLOWED_ORDER_STATUSES[new_status], order_id),
            )
            conn.commit()
        conn.close()

    return redirect("/dashboard/artisan" if role == "artisan" else "/dashboard/supplier")


@app.route("/dispatch_order/<int:order_id>", methods=["POST"])
def dispatch_order(order_id):
    role = session.get("role")
    user_id = session.get("user_id")
    if role not in ("artisan", "supplier"):
        return redirect("/login")

    conn = get_db()
    order = conn.execute("SELECT * FROM orders WHERE id = ? AND seller_id = ?", (order_id, user_id)).fetchone()
    if order and int(order["sample_approved"] if "sample_approved" in order.keys() else 1) == 1:
        conn.execute(
            """
            UPDATE orders
            SET order_status = 'Dispatched & Delivered to Seller Payout',
                payment_status = 'Paid (Settled)'
            WHERE id = ?
            """,
            (order_id,),
        )
        conn.commit()
    conn.close()

    return redirect("/dashboard/artisan" if role == "artisan" else "/dashboard/supplier")


@app.route("/delete_order/<int:order_id>", methods=["POST"])
def delete_order(order_id):
    if session.get("role") != "customer":
        return redirect("/login")

    user_id = session.get("user_id")
    conn = get_db()
    order = conn.execute("SELECT * FROM orders WHERE id = ? AND buyer_id = ?", (order_id, user_id)).fetchone()
    if order and order["payment_status"] in ("Unpaid", "Pending (Cash on Delivery)"):
        conn.execute(
            "UPDATE products SET stock = stock + ? WHERE id = ?",
            (order["quantity"], order["product_id"]),
        )
        conn.execute("DELETE FROM orders WHERE id = ?", (order_id,))
        conn.commit()
    conn.close()

    return redirect("/dashboard/customer")


@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    if session.get("role") == "admin":
        return redirect("/admin")

    if request.method == "POST":
        username = (request.form.get("username") or "").strip()
        password = request.form.get("password") or ""

        matched = False
        admin_name = "Administrator"

        if username.lower() == ADMIN_USERNAME and password == ADMIN_PASSWORD:
            matched = True
        else:
            conn = get_db()
            db_admin = conn.execute(
                "SELECT * FROM users WHERE role = 'admin' AND (LOWER(email) = LOWER(?) OR phone = ? OR LOWER(name) = LOWER(?))",
                (username, username, username),
            ).fetchone()
            conn.close()
            if db_admin and verify_password_safe(db_admin["password"], password):
                matched = True
                admin_name = db_admin["name"]

        if matched:
            current_lang = session.get("lang", "en")
            session.clear()
            session["lang"] = "kn" if current_lang == "kn" else "en"
            session["role"] = "admin"
            session["user_name"] = admin_name
            return redirect("/admin")

        return render_template(
            "admin_login.html",
            error="Invalid admin credentials. Use admin and admin@123.",
        )

    return render_template("admin_login.html", error=None)


@app.route("/admin")
def admin_dashboard():
    if session.get("role") != "admin":
        return redirect("/admin/login")

    conn = get_db()
    orders = conn.execute("SELECT * FROM orders").fetchall()
    pending_sellers = conn.execute(
        "SELECT * FROM users WHERE role IN ('artisan', 'supplier') AND COALESCE(is_verified, 0) = 0 ORDER BY id DESC"
    ).fetchall()

    all_users = conn.execute(
        "SELECT id, name, phone, email, role, district FROM users WHERE role != 'admin' ORDER BY role, id DESC"
    ).fetchall()

    conn.close()

    total_sales = 0
    platform_earnings = 0.0
    for o in orders:
        row_dict = dict(o)
        gross = float(row_dict.get("total_price") or 0)
        ship = float(row_dict.get("shipping_fee") or 0)
        items_gross = max(0.0, gross - ship)
        qty = int(row_dict.get("quantity") or 1)
        base_unit = float(row_dict.get("base_price") or 0)
        total_sales += int(round(gross))
        if base_unit > 0:
            fee = items_gross - (base_unit * qty)
            platform_earnings += fee if fee > 0 else items_gross * (0.10 / 1.10)
        else:
            platform_earnings += items_gross * (0.10 / 1.10)

    return render_template(
        "admin_dashboard.html",
        total_sales=total_sales,
        platform_earnings=platform_earnings,
        pending_sellers=pending_sellers,
        all_users=all_users,
    )


@app.route("/verify_user/<int:user_id>")
def verify_user(user_id):
    if session.get("role") != "admin":
        return redirect("/admin/login")

    conn = get_db()
    conn.execute("UPDATE users SET is_verified = 1 WHERE id = ?", (user_id,))
    conn.commit()
    conn.close()
    return redirect("/admin")


@app.route("/admin/delete_user/<int:user_id>", methods=["POST"])
def delete_user(user_id):
    if session.get("role") != "admin":
        return redirect("/admin/login")

    conn = get_db()
    conn.execute("DELETE FROM products WHERE seller_id = ?", (user_id,))
    conn.execute("DELETE FROM orders WHERE buyer_id = ? OR seller_id = ?", (user_id, user_id))

    conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
    if table_exists(conn, "Users"):
        conn.execute("DELETE FROM Users WHERE id = ?", (user_id,))

    conn.commit()
    conn.close()
    return redirect("/admin")


@app.route("/admin/upload_gallery", methods=["POST"])
def admin_upload_gallery():
    if session.get("role") != "admin":
        return redirect("/admin/login")

    caption = (request.form.get("caption") or "").strip()
    saved_file = save_uploaded_file(request.files.get("photo"))
    if caption and saved_file:
        conn = get_db()
        conn.execute("INSERT INTO gallery (image_file, description) VALUES (?, ?)", (saved_file, caption))
        conn.commit()
        conn.close()
    return redirect("/admin")


@app.route("/admin/export_csv")
def admin_export_csv():
    if session.get("role") != "admin":
        return redirect("/admin/login")

    conn = get_db()
    rows = conn.execute("SELECT * FROM orders ORDER BY id DESC").fetchall()
    conn.close()

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        "Order ID",
        "Product Name",
        "Quantity",
        "Base Price",
        "Shipping Fee",
        "Total Price",
        "Delivery Address",
        "Pincode",
        "Payment Status",
        "Payment Method",
        "Order Status",
        "Delivery Deadline",
    ])
    for r in rows:
        d = dict(r)
        writer.writerow([
            d.get("id", ""),
            d.get("product_name", ""),
            d.get("quantity", 1),
            d.get("base_price", 0),
            d.get("shipping_fee", 0),
            d.get("total_price", 0),
            d.get("delivery_address", ""),
            d.get("pincode", ""),
            d.get("payment_status", ""),
            d.get("payment_method", ""),
            d.get("order_status", ""),
            d.get("delivery_deadline", ""),
        ])

    return Response(
        output.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=kalakuteera_sales_report.csv"},
    )


@app.route("/clear_all")
def clear_all():
    if session.get("role") != "admin":
        return redirect("/admin/login")

    conn = get_db()
    conn.execute("DELETE FROM orders")
    conn.execute("DELETE FROM products")
    if table_exists(conn, "Products"):
        conn.execute("DELETE FROM Products")
    conn.execute("DELETE FROM gallery")
    conn.execute("DELETE FROM users WHERE role != 'admin'")
    if table_exists(conn, "Users"):
        conn.execute("DELETE FROM Users WHERE role != 'admin'")
    if table_exists(conn, "sqlite_sequence"):
        conn.execute("DELETE FROM sqlite_sequence WHERE name IN ('orders', 'products', 'Products', 'gallery', 'users', 'Users')")
    conn.commit()
    conn.close()
    return redirect("/admin")


if __name__ == "__main__":
    app.run(debug=True)