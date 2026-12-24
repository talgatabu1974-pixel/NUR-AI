import os
import sqlite3
import hashlib
import hmac
import secrets
import requests

from functools import wraps
from flask import Flask, render_template, request, jsonify, session

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY") or secrets.token_hex(32)

app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=True
)

GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
GROQ_API_KEY = os.getenv("GROQ_API_KEY")
MODEL = "openai/gpt-oss-120b"

ADMIN_PHONE = os.getenv("ADMIN_PHONE", "").strip()
ADMIN_CODE = os.getenv("ADMIN_CODE", "")
DB_PATH = os.getenv("DB_PATH", "nur_ai.db")

SYSTEM_PROMPT = """
Сенің атың NUR AI.
Сені жасаған автор — Исмат Нұрасыл.
Әдепкіде қазақ тілінде жауап бер.
Пайдаланушы басқа тілде жауап сұраса, сол тілге ауыс.
Жауаптарың нақты әрі түсінікті болсын.
"""

def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    with get_db() as conn:
        conn.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            first_name TEXT NOT NULL,
            last_name TEXT NOT NULL,
            phone TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            is_admin INTEGER DEFAULT 0,
            is_blocked INTEGER DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """)
        conn.execute("""
        CREATE TABLE IF NOT EXISTS chats (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            question TEXT NOT NULL,
            answer TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """)
        columns = {
            row["name"] for row in
            conn.execute("PRAGMA table_info(users)").fetchall()
        }
        if "is_admin" not in columns:
            conn.execute("ALTER TABLE users ADD COLUMN is_admin INTEGER DEFAULT 0")
        if "is_blocked" not in columns:
            conn.execute("ALTER TABLE users ADD COLUMN is_blocked INTEGER DEFAULT 0")

def hash_password(password):
    salt = secrets.token_hex(16)
    hashed = hashlib.pbkdf2_hmac(
        "sha256", password.encode(), salt.encode(), 200000
    ).hex()
    return salt + ":" + hashed

def check_password(password, stored):
    try:
        salt, hashed = stored.split(":")
        check = hashlib.pbkdf2_hmac(
            "sha256", password.encode(), salt.encode(), 200000
        ).hex()
        return hmac.compare_digest(check, hashed)
    except (ValueError, AttributeError):
        return False

def current_user():
    user_id = session.get("user_id")
    if not user_id:
        return None
    with get_db() as conn:
        return conn.execute(
            "SELECT * FROM users WHERE id=?", (user_id,)
        ).fetchone()

def login_required(func):
    @wraps(func)
    def wrapper(*args, **kwargs):
        user = current_user()
        if not user:
            return jsonify({"error": "Алдымен жүйеге кіріңіз."}), 401
        if user["is_blocked"]:
            session.clear()
            return jsonify({"error": "Аккаунтыңыз бұғатталған."}), 403
        return func(*args, **kwargs)
    return wrapper

def admin_required(func):
    @wraps(func)
    def wrapper(*args, **kwargs):
        user = current_user()
        if not user:
            return jsonify({"error": "Жүйеге кіріңіз."}), 401
        if user["is_blocked"] or not user["is_admin"]:
            return jsonify({"error": "Админ рұқсаты қажет."}), 403
        return func(*args, **kwargs)
    return wrapper

init_db()

@app.route("/")
def home():
    return render_template("index.html")

@app.route("/health")
def health():
    return jsonify({"status": "ok", "app": "NUR AI"})

@app.route("/register", methods=["POST"])
def register():
    data = request.get_json(silent=True) or {}
    first_name = str(data.get("first_name", "")).strip()
    last_name = str(data.get("last_name", "")).strip()
    phone = str(data.get("phone", "")).strip()
    password = str(data.get("password", ""))
    admin_code = str(data.get("admin_code", ""))

    if not all([first_name, last_name, phone, password]):
        return jsonify({"error": "Барлық қажетті өрісті толтырыңыз."}), 400
    if len(password) < 8:
        return jsonify({"error": "Құпиясөз кемінде 8 таңба болуы керек."}), 400

    is_admin = bool(
        ADMIN_PHONE and ADMIN_CODE
        and hmac.compare_digest(phone, ADMIN_PHONE)
        and hmac.compare_digest(admin_code, ADMIN_CODE)
    )

    try:
        with get_db() as conn:
            cur = conn.execute("""
                INSERT INTO users
                (first_name, last_name, phone, password_hash, is_admin)
                VALUES (?, ?, ?, ?, ?)
            """, (
                first_name, last_name, phone,
                hash_password(password), int(is_admin)
            ))
            user_id = cur.lastrowid

        session.clear()
        session["user_id"] = user_id
        return jsonify({
            "message": "NUR AI жүйесіне сәтті тіркелдіңіз!",
            "is_admin": is_admin
        }), 201
    except sqlite3.IntegrityError:
        return jsonify({"error": "Бұл телефон нөмірі тіркелген."}), 409

@app.route("/login", methods=["POST"])
def login():
    data = request.get_json(silent=True) or {}
    phone = str(data.get("phone", "")).strip()
    password = str(data.get("password", ""))

    with get_db() as conn:
        user = conn.execute(
            "SELECT * FROM users WHERE phone=?", (phone,)
        ).fetchone()

    if not user or not check_password(password, user["password_hash"]):
        return jsonify({"error": "Телефон немесе құпиясөз қате."}), 401
    if user["is_blocked"]:
        return jsonify({"error": "Аккаунтыңыз бұғатталған."}), 403

    session.clear()
    session["user_id"] = user["id"]
    return jsonify({
        "message": "Сәтті кірдіңіз!",
        "is_admin": bool(user["is_admin"]),
        "user": {
            "first_name": user["first_name"],
            "last_name": user["last_name"]
        }
    })

@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return jsonify({"message": "Жүйеден шықтыңыз."})

@app.route("/me")
@login_required
def me():
    user = current_user()
    return jsonify({
        "first_name": user["first_name"],
        "last_name": user["last_name"],
        "phone": user["phone"],
        "is_admin": bool(user["is_admin"])
    })

@app.route("/chat", methods=["POST"])
@login_required
def chat():
    if not GROQ_API_KEY:
        return jsonify({"reply": "GROQ_API_KEY орнатылмаған."}), 500

    try:
        data = request.get_json(silent=True) or {}
        messages = data.get("messages", [])
        if not isinstance(messages, list) or not messages:
            return jsonify({"reply": "Хабарлама форматы қате."}), 400

        safe_messages = []
        for msg in messages[-30:]:
            if isinstance(msg, dict) and msg.get("role") in ["user", "assistant"]:
                content = msg.get("content", "")
                if isinstance(content, str):
                    safe_messages.append({
                        "role": msg["role"], "content": content
                    })

        if not safe_messages or safe_messages[-1]["role"] != "user":
            return jsonify({"reply": "Сұрақ жіберіңіз."}), 400

        question = safe_messages[-1]["content"]
        response = requests.post(
            GROQ_URL,
            headers={
                "Authorization": f"Bearer {GROQ_API_KEY}",
                "Content-Type": "application/json"
            },
            json={
                "model": MODEL,
                "messages": [
                    {"role": "system", "content": SYSTEM_PROMPT},
                    *safe_messages
                ],
                "temperature": 0.7,
                "max_tokens": 2048
            },
            timeout=90
        )

        if response.status_code != 200:
            app.logger.error("Groq error: %s", response.text[:300])
            return jsonify({"reply": "AI қызметінде қате пайда болды."}), 502

        reply = response.json()["choices"][0]["message"]["content"]

        with get_db() as conn:
            conn.execute("""
                INSERT INTO chats (user_id, question, answer)
                VALUES (?, ?, ?)
            """, (session["user_id"], question, reply))

        return jsonify({"reply": reply})

    except requests.Timeout:
        return jsonify({"reply": "Уақыт аяқталды. Қайта көріңіз."}), 504
    except Exception:
        app.logger.exception("Chat error")
        return jsonify({"reply": "Серверде қате пайда болды."}), 500

@app.route("/admin")
@admin_required
def admin_home():
    return jsonify({
        "message": "NUR AI Admin API жұмыс істеп тұр.",
        "available": ["/admin/stats", "/admin/users", "/admin/chats"]
    })

@app.route("/admin/stats")
@admin_required
def admin_stats():
    with get_db() as conn:
        users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        chats = conn.execute("SELECT COUNT(*) FROM chats").fetchone()[0]
        blocked = conn.execute(
            "SELECT COUNT(*) FROM users WHERE is_blocked=1"
        ).fetchone()[0]
    return jsonify({"users": users, "chats": chats, "blocked": blocked})

@app.route("/admin/users")
@admin_required
def admin_users():
    with get_db() as conn:
        rows = conn.execute("""
            SELECT id, first_name, last_name, phone,
                   is_admin, is_blocked, created_at
            FROM users ORDER BY id DESC
        """).fetchall()
    return jsonify([dict(row) for row in rows])

@app.route("/admin/chats")
@admin_required
def admin_chats():
    with get_db() as conn:
        rows = conn.execute("""
            SELECT chats.id, users.first_name, users.last_name,
                   users.phone, chats.question, chats.answer,
                   chats.created_at
            FROM chats JOIN users ON users.id=chats.user_id
            ORDER BY chats.id DESC LIMIT 300
        """).fetchall()
    return jsonify([dict(row) for row in rows])

@app.route("/admin/block/<int:user_id>", methods=["POST"])
@admin_required
def admin_block(user_id):
    if user_id == session["user_id"]:
        return jsonify({"error": "Өз аккаунтыңызды бұғаттай алмайсыз."}), 400
    with get_db() as conn:
        conn.execute(
            "UPDATE users SET is_blocked=1 WHERE id=? AND is_admin=0",
            (user_id,)
        )
    return jsonify({"message": "Қолданушы бұғатталды."})

@app.route("/admin/unblock/<int:user_id>", methods=["POST"])
@admin_required
def admin_unblock(user_id):
    with get_db() as conn:
        conn.execute(
            "UPDATE users SET is_blocked=0 WHERE id=? AND is_admin=0",
            (user_id,)
        )
    return jsonify({"message": "Қолданушы бұғаттан шығарылды."})

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
