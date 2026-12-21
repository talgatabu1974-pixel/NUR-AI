import os
import sqlite3
import logging
from logging.handlers import RotatingFileHandler
from functools import wraps

import requests
from flask import Flask, render_template, request, jsonify, session
from werkzeug.security import generate_password_hash, check_password_hash

app = Flask(__name__)

app.secret_key = os.environ.get("SECRET_KEY", "nur-ai-change-this-secret")

app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("COOKIE_SECURE", "true").lower() == "true",
    PERMANENT_SESSION_LIFETIME=60 * 60 * 24 * 7,
    MAX_CONTENT_LENGTH=2 * 1024 * 1024
)

# --------------------------------------------------
# LOGGING
# --------------------------------------------------

logging.basicConfig(level=logging.INFO)

if os.path.isdir("/var/data"):
    handler = RotatingFileHandler(
        "/var/data/nur_ai.log",
        maxBytes=2_000_000,
        backupCount=3
    )
    handler.setLevel(logging.INFO)
    app.logger.addHandler(handler)

# --------------------------------------------------
# SETTINGS
# --------------------------------------------------

DB = os.environ.get(
    "DATABASE_PATH",
    "/var/data/nur_ai.db" if os.path.isdir("/var/data") else "nur_ai.db"
)

GROQ_API_KEY = os.environ.get("GROQ_API_KEY")
MODEL = "openai/gpt-oss-120b"
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"

SYSTEM_PROMPT = """
Сенің атың NUR AI.
Сені жасаған автор — Исмат Нұрасыл.
Әрқашан қазақ тілінде сауатты, түсінікті және нақты жауап бер.
Өзіңді NUR AI деп таныстыр.
"""

# --------------------------------------------------
# DATABASE
# --------------------------------------------------

def db():
    con = sqlite3.connect(DB, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    return con


def init_db():
    os.makedirs(os.path.dirname(DB) or ".", exist_ok=True)

    con = db()
    try:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            phone TEXT UNIQUE NOT NULL,
            password TEXT NOT NULL,
            role TEXT DEFAULT 'user',
            is_blocked INTEGER DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS chats (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            title TEXT DEFAULT 'Жаңа чат',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(user_id) REFERENCES users(id)
        );

        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id INTEGER NOT NULL,
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(chat_id) REFERENCES chats(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS audit_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            admin_id INTEGER,
            action TEXT NOT NULL,
            target_user_id INTEGER,
            details TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );

        CREATE INDEX IF NOT EXISTS idx_chats_user
        ON chats(user_id);

        CREATE INDEX IF NOT EXISTS idx_messages_chat
        ON messages(chat_id);
        """)

        # Бұрынғы дерекқорларға жаңа бағандарды қосу
        columns = [
            row["name"]
            for row in con.execute("PRAGMA table_info(users)").fetchall()
        ]

        if "is_blocked" not in columns:
            con.execute(
                "ALTER TABLE users ADD COLUMN is_blocked INTEGER DEFAULT 0"
            )

        con.commit()
    finally:
        con.close()


init_db()

# --------------------------------------------------
# HELPERS
# --------------------------------------------------

def error(message, status=400):
    return jsonify({"error": message}), status


def audit(admin_id, action, target_user_id=None, details=""):
    con = db()
    try:
        con.execute("""
            INSERT INTO audit_logs(admin_id, action, target_user_id, details)
            VALUES (?, ?, ?, ?)
        """, (admin_id, action, target_user_id, details[:500]))
        con.commit()
    finally:
        con.close()


def get_current_user():
    user_id = session.get("user_id")

    if not user_id:
        return None

    con = db()
    try:
        user = con.execute(
            "SELECT id, name, phone, role, is_blocked FROM users WHERE id=?",
            (user_id,)
        ).fetchone()

        if not user:
            session.clear()
            return None

        if user["is_blocked"]:
            session.clear()
            return None

        # Әкімші рөлін дерекқордан тексеру
        session["role"] = user["role"]
        session["name"] = user["name"]

        return user
    finally:
        con.close()


def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        user = get_current_user()
        if not user:
            return error("Жүйеге кіріңіз немесе аккаунтыңыз бұғатталған", 401)
        return fn(*args, **kwargs)
    return wrapper


def admin_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        user = get_current_user()

        if not user:
            return error("Жүйеге кіріңіз", 401)

        if user["role"] != "admin":
            return error("Бұл бөлімге тек әкімші кіре алады", 403)

        return fn(*args, **kwargs)
    return wrapper


def owned_chat(con, chat_id, user_id):
    return con.execute(
        "SELECT * FROM chats WHERE id=? AND user_id=?",
        (chat_id, user_id)
    ).fetchone()


# --------------------------------------------------
# HOME
# --------------------------------------------------

@app.route("/")
def home():
    return render_template("index.html")


@app.route("/health")
def health():
    return jsonify({"status": "ok", "app": "NUR AI"})


# --------------------------------------------------
# REGISTER
# --------------------------------------------------

@app.route("/register", methods=["POST"])
def register():
    data = request.get_json(silent=True) or {}

    name = data.get("name", "")
    phone = data.get("phone", "")
    password = data.get("password", "")
    confirm = data.get("confirm_password", "")
    admin_code = data.get("admin_code", "")

    if not all(isinstance(x, str) for x in
               [name, phone, password, confirm, admin_code]):
        return error("Енгізілген мәліметтер дұрыс емес")

    name = name.strip()
    phone = phone.strip()

    if not name or not phone or not password or not confirm:
        return error("Барлық міндетті өрістерді толтырыңыз")

    if len(name) > 100 or len(phone) > 30:
        return error("Енгізілген мәлімет тым ұзын")

    if password != confirm:
        return error("Құпиясөздер сәйкес емес")

    if len(password) < 8 or not any(c.isupper() for c in password):
        return error("Құпиясөз кемінде 8 таңба және бір бас әріптен тұруы керек")

    role = "user"
    secret = os.environ.get("ADMIN_CODE")

    if secret and admin_code and admin_code == secret:
        role = "admin"

    con = db()
    try:
        cur = con.execute("""
            INSERT INTO users(name, phone, password, role)
            VALUES (?, ?, ?, ?)
        """, (
            name,
            phone,
            generate_password_hash(password),
            role
        ))

        con.commit()

        session.clear()
        session.permanent = True
        session["user_id"] = cur.lastrowid

        return jsonify({
            "success": True,
            "name": name,
            "role": role
        }), 201

    except sqlite3.IntegrityError:
        return error("Бұл телефон нөмірі бұрын тіркелген", 409)

    except Exception:
        app.logger.exception("REGISTER ERROR")
        return error("Тіркелу кезінде сервер қатесі пайда болды", 500)

    finally:
        con.close()


# --------------------------------------------------
# LOGIN
# --------------------------------------------------

@app.route("/login", methods=["POST"])
def login():
    data = request.get_json(silent=True) or {}

    phone = data.get("phone") or data.get("email") or ""
    password = data.get("password", "")

    if not isinstance(phone, str) or not isinstance(password, str):
        return error("Енгізілген мәліметтер дұрыс емес")

    con = db()
    try:
        user = con.execute(
            "SELECT * FROM users WHERE phone=?",
            (phone.strip(),)
        ).fetchone()
    finally:
        con.close()

    if not user or not check_password_hash(user["password"], password):
        return error("Телефон нөмірі немесе құпиясөз қате", 401)

    if user["is_blocked"]:
        return error("Аккаунтыңыз әкімші тарапынан бұғатталған", 403)

    session.clear()
    session.permanent = True
    session["user_id"] = user["id"]

    return jsonify({
        "success": True,
        "name": user["name"],
        "role": user["role"]
    })


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return jsonify({"success": True})


@app.route("/me")
@login_required
def me():
    user = get_current_user()
    return jsonify({
        "id": user["id"],
        "name": user["name"],
        "role": user["role"]
    })


# --------------------------------------------------
# AI CHAT
# --------------------------------------------------

@app.route("/chat", methods=["POST"])
@login_required
def chat():
    if not GROQ_API_KEY:
        return error("AI кілті серверде орнатылмаған", 500)

    data = request.get_json(silent=True) or {}
    messages = data.get("messages", [])

    if not isinstance(messages, list):
        return error("Хабарламалар форматы қате")

    if len(messages) > 30:
        messages = messages[-30:]

    safe_messages = [
        {"role": "system", "content": SYSTEM_PROMPT}
    ]

    for item in messages:
        if not isinstance(item, dict):
            continue

        role = item.get("role")
        content = item.get("content", "")

        if role not in ("user", "assistant"):
            continue

        if not isinstance(content, str):
            continue

        if len(content) > 12000:
            return error("Хабарлама тым ұзын")

        safe_messages.append({
            "role": role,
            "content": content
        })

    if len(safe_messages) == 1:
        return error("Хабарлама бос")

    try:
        response = requests.post(
            GROQ_URL,
            headers={
                "Authorization": f"Bearer {GROQ_API_KEY}",
                "Content-Type": "application/json"
            },
            json={
                "model": MODEL,
                "messages": safe_messages,
                "temperature": 0.7,
                "max_tokens": 2048
            },
            timeout=90
        )

        response.raise_for_status()
        answer = response.json()["choices"][0]["message"]["content"]

        return jsonify({"reply": answer})

    except requests.RequestException as e:
        app.logger.exception("GROQ ERROR")
        if e.response is not None:
            app.logger.error("Groq status: %s", e.response.status_code)
            app.logger.error("Groq response: %s", e.response.text[:2000])
        return error("AI серверіне қосылу мүмкін болмады. Render Logs бөлімін тексеріңіз.", 502)

    except (KeyError, IndexError, ValueError):
        app.logger.exception("AI RESPONSE ERROR")
        return error("AI жауабын оқу мүмкін болмады", 502)


# --------------------------------------------------
# CHAT HISTORY
# --------------------------------------------------

@app.route("/chats", methods=["GET"])
@login_required
def get_chats():
    con = db()
    try:
        rows = con.execute("""
            SELECT * FROM chats
            WHERE user_id=?
            ORDER BY id DESC
        """, (session["user_id"],)).fetchall()

        return jsonify([dict(row) for row in rows])
    finally:
        con.close()


@app.route("/chats", methods=["POST"])
@login_required
def create_chat():
    data = request.get_json(silent=True) or {}
    title = data.get("title", "Жаңа чат")

    if not isinstance(title, str):
        return error("Чат атауы дұрыс емес")

    title = title.strip()[:100] or "Жаңа чат"

    con = db()
    try:
        cur = con.execute(
            "INSERT INTO chats(user_id, title) VALUES (?, ?)",
            (session["user_id"], title)
        )
        con.commit()

        return jsonify({
            "id": cur.lastrowid,
            "title": title
        }), 201
    finally:
        con.close()


# Чат атауын өзгерту
@app.route("/chats/<int:chat_id>", methods=["PATCH"])
@login_required
def rename_chat(chat_id):
    data = request.get_json(silent=True) or {}
    title = data.get("title")

    if not isinstance(title, str):
        return error("Жаңа атауды енгізіңіз")

    title = title.strip()

    if not title or len(title) > 100:
        return error("Чат атауы 1-100 таңба болуы керек")

    con = db()
    try:
        chat = owned_chat(con, chat_id, session["user_id"])

        if not chat:
            return error("Чат табылмады", 404)

        con.execute(
            "UPDATE chats SET title=? WHERE id=? AND user_id=?",
            (title, chat_id, session["user_id"])
        )
        con.commit()

        return jsonify({"success": True, "title": title})
    finally:
        con.close()


# Чатты және хабарламаларын өшіру
@app.route("/chats/<int:chat_id>", methods=["DELETE"])
@login_required
def delete_chat(chat_id):
    con = db()
    try:
        chat = owned_chat(con, chat_id, session["user_id"])

        if not chat:
            return error("Чат табылмады", 404)

        con.execute(
            "DELETE FROM messages WHERE chat_id=?",
            (chat_id,)
        )

        con.execute(
            "DELETE FROM chats WHERE id=? AND user_id=?",
            (chat_id, session["user_id"])
        )

        con.commit()

        return jsonify({"success": True})
    finally:
        con.close()


@app.route("/chats/<int:chat_id>/messages", methods=["GET"])
@login_required
def get_messages(chat_id):
    con = db()
    try:
        chat = owned_chat(con, chat_id, session["user_id"])

        if not chat:
            return error("Чат табылмады", 404)

        rows = con.execute("""
            SELECT role, content, created_at
            FROM messages
            WHERE chat_id=?
            ORDER BY id
        """, (chat_id,)).fetchall()

        return jsonify([dict(row) for row in rows])
    finally:
        con.close()


@app.route("/chats/<int:chat_id>/messages", methods=["POST"])
@login_required
def save_message(chat_id):
    data = request.get_json(silent=True) or {}

    role = data.get("role")
    content = data.get("content", "")

    if role not in ("user", "assistant"):
        return error("Хабарлама рөлі дұрыс емес")

    if not isinstance(content, str) or not content.strip():
        return error("Хабарлама бос")

    if len(content) > 12000:
        return error("Хабарлама тым ұзын")

    con = db()
    try:
        chat = owned_chat(con, chat_id, session["user_id"])

        if not chat:
            return error("Чат табылмады", 404)

        con.execute("""
            INSERT INTO messages(chat_id, role, content)
            VALUES (?, ?, ?)
        """, (chat_id, role, content))

        con.commit()
        return jsonify({"success": True})
    finally:
        con.close()


# --------------------------------------------------
# ADMIN STATISTICS
# --------------------------------------------------

@app.route("/admin/stats")
@admin_required
def admin_stats():
    con = db()
    try:
        users = con.execute(
            "SELECT COUNT(*) FROM users"
        ).fetchone()[0]

        chats = con.execute(
            "SELECT COUNT(*) FROM chats"
        ).fetchone()[0]

        messages = con.execute(
            "SELECT COUNT(*) FROM messages"
        ).fetchone()[0]

        blocked = con.execute(
            "SELECT COUNT(*) FROM users WHERE is_blocked=1"
        ).fetchone()[0]

        return jsonify({
            "users": users,
            "chats": chats,
            "messages": messages,
            "blocked_users": blocked
        })
    finally:
        con.close()


# --------------------------------------------------
# ADMIN USERS
# --------------------------------------------------

@app.route("/admin/users")
@admin_required
def admin_users():
    con = db()
    try:
        rows = con.execute("""
            SELECT id, name, phone, role, is_blocked
            FROM users
            ORDER BY id DESC
        """).fetchall()

        return jsonify([dict(row) for row in rows])
    finally:
        con.close()


# Пайдаланушыны бұғаттау
@app.route("/admin/users/<int:user_id>/block", methods=["POST"])
@admin_required
def block_user(user_id):
    admin_id = session["user_id"]

    if user_id == admin_id:
        return error("Өз аккаунтыңызды бұғаттай алмайсыз")

    con = db()
    try:
        target = con.execute(
            "SELECT id, role FROM users WHERE id=?",
            (user_id,)
        ).fetchone()

        if not target:
            return error("Пайдаланушы табылмады", 404)

        if target["role"] == "admin":
            return error("Әкімші аккаунтын бұғаттауға болмайды", 403)

        con.execute(
            "UPDATE users SET is_blocked=1 WHERE id=?",
            (user_id,)
        )
        con.commit()

        audit(admin_id, "USER_BLOCKED", user_id)

        return jsonify({"success": True})
    finally:
        con.close()


# Бұғаттан шығару
@app.route("/admin/users/<int:user_id>/unblock", methods=["POST"])
@admin_required
def unblock_user(user_id):
    admin_id = session["user_id"]

    con = db()
    try:
        target = con.execute(
            "SELECT id FROM users WHERE id=?",
            (user_id,)
        ).fetchone()

        if not target:
            return error("Пайдаланушы табылмады", 404)

        con.execute(
            "UPDATE users SET is_blocked=0 WHERE id=?",
            (user_id,)
        )
        con.commit()

        audit(admin_id, "USER_UNBLOCKED", user_id)

        return jsonify({"success": True})
    finally:
        con.close()


# --------------------------------------------------
# ADMIN CHAT HISTORY
# --------------------------------------------------

@app.route("/admin/users/<int:user_id>/chats")
@admin_required
def admin_user_chats(user_id):
    con = db()
    try:
        rows = con.execute("""
            SELECT * FROM chats
            WHERE user_id=?
            ORDER BY id DESC
        """, (user_id,)).fetchall()

        return jsonify([dict(row) for row in rows])
    finally:
        con.close()


@app.route("/admin/chats/<int:chat_id>")
@admin_required
def admin_chat_messages(chat_id):
    con = db()
    try:
        rows = con.execute("""
            SELECT role, content, created_at
            FROM messages
            WHERE chat_id=?
            ORDER BY id
        """, (chat_id,)).fetchall()

        return jsonify([dict(row) for row in rows])
    finally:
        con.close()


# --------------------------------------------------
# ADMIN AUDIT LOGS
# --------------------------------------------------

@app.route("/admin/logs")
@admin_required
def admin_logs():
    con = db()
    try:
        rows = con.execute("""
            SELECT * FROM audit_logs
            ORDER BY id DESC
            LIMIT 200
        """).fetchall()

        return jsonify([dict(row) for row in rows])
    finally:
        con.close()


# --------------------------------------------------
# ERROR HANDLING
# --------------------------------------------------

@app.errorhandler(404)
def not_found(e):
    return error("Бет немесе API табылмады", 404)


@app.errorhandler(413)
def too_large(e):
    return error("Жіберілген мәлімет тым үлкен", 413)


@app.errorhandler(500)
def server_error(e):
    app.logger.exception("SERVER ERROR")
    return error("Серверде қате пайда болды", 500)


if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=int(os.environ.get("PORT", 5000))
    )
