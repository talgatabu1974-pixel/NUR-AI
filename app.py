from flask import Flask, render_template, request, jsonify, session
import requests
import os
import sqlite3
import logging
from werkzeug.security import generate_password_hash, check_password_hash
from functools import wraps

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "nur-ai-change-this-secret")
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=True
)

logging.basicConfig(level=logging.INFO)

DB = "/var/data/nur_ai.db" if os.path.isdir("/var/data") else "nur_ai.db"

GROQ_API_KEY = os.environ.get("GROQ_API_KEY")
MODEL = "openai/gpt-oss-120b"
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"

SYSTEM_PROMPT = """
Сенің атың NUR AI.
Сені жасаған автор — Исмат Нұрасыл.
Әрқашан қазақ тілінде сауатты, түсінікті және нақты жауап бер.
Өзіңді NUR AI деп таныстыр.
"""

def db():
    con = sqlite3.connect(DB, timeout=20)
    con.row_factory = sqlite3.Row
    return con

def init_db():
    os.makedirs(os.path.dirname(DB) or ".", exist_ok=True)
    con = db()
    con.executescript("""
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        phone TEXT UNIQUE NOT NULL,
        password TEXT NOT NULL,
        role TEXT DEFAULT 'user'
    );

    CREATE TABLE IF NOT EXISTS chats (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        title TEXT DEFAULT 'Жаңа чат',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        chat_id INTEGER NOT NULL,
        role TEXT NOT NULL,
        content TEXT NOT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    """)
    con.commit()
    con.close()

init_db()

def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not session.get("user_id"):
            return jsonify({"error": "Алдымен жүйеге кіріңіз"}), 401
        return fn(*args, **kwargs)
    return wrapper

def admin_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not session.get("user_id"):
            return jsonify({"error": "Жүйеге кіріңіз"}), 401
        if session.get("role") != "admin":
            return jsonify({"error": "Тек әкімшіге рұқсат"}), 403
        return fn(*args, **kwargs)
    return wrapper

@app.route("/")
def home():
    return render_template("index.html")

# ТІРКЕЛУ
@app.route("/register", methods=["POST"])
def register():
    data = request.get_json(silent=True) or {}

    name = str(data.get("name", "")).strip()
    phone = str(data.get("phone", "")).strip()
    password = data.get("password", "")
    confirm = data.get("confirm_password", "")
    admin_code = str(data.get("admin_code", "")).strip()

    if not name or not phone or not password or not confirm:
        return jsonify({"error": "Барлық міндетті өрістерді толтырыңыз"}), 400

    if not isinstance(password, str) or not isinstance(confirm, str):
        return jsonify({"error": "Құпиясөз форматы қате"}), 400

    if password != confirm:
        return jsonify({"error": "Құпиясөздер сәйкес емес"}), 400

    if len(password) < 8 or not any(c.isupper() for c in password):
        return jsonify({"error": "Құпиясөз кемінде 8 таңба және бір бас әріптен тұруы керек"}), 400

    role = "user"
    secret = os.environ.get("ADMIN_CODE")

    if secret and admin_code and admin_code == secret:
        role = "admin"

    con = None
    try:
        con = db()

        cur = con.execute(
            "INSERT INTO users(name, phone, password, role) VALUES (?, ?, ?, ?)",
            (name, phone, generate_password_hash(password), role)
        )

        con.commit()

        session["user_id"] = cur.lastrowid
        session["name"] = name
        session["role"] = role

        return jsonify({
            "success": True,
            "role": role,
            "name": name
        }), 201

    except sqlite3.IntegrityError:
        return jsonify({"error": "Бұл телефон нөмірі бұрын тіркелген"}), 409

    except Exception:
        app.logger.exception("REGISTER ERROR")
        return jsonify({"error": "Тіркелу кезінде сервер қатесі пайда болды"}), 500

    finally:
        if con:
            con.close()

# КІРУ
@app.route("/login", methods=["POST"])
def login():
    data = request.get_json(silent=True) or {}
    phone = str(data.get("phone") or data.get("email") or "").strip()
    password = data.get("password", "")

    con = db()
    try:
        user = con.execute(
            "SELECT * FROM users WHERE phone=?",
            (phone,)
        ).fetchone()
    finally:
        con.close()

    if not user or not check_password_hash(user["password"], password):
        return jsonify({"error": "Телефон нөмірі немесе құпиясөз қате"}), 401

    session.clear()
    session["user_id"] = user["id"]
    session["name"] = user["name"]
    session["role"] = user["role"]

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
    return jsonify({
        "id": session["user_id"],
        "name": session["name"],
        "role": session["role"]
    })

# AI ЧАТ
@app.route("/chat", methods=["POST"])
@login_required
def chat():
    if not GROQ_API_KEY:
        return jsonify({"error": "AI кілті серверде орнатылмаған"}), 500

    data = request.get_json(silent=True) or {}
    messages = data.get("messages", [])

    if not isinstance(messages, list):
        return jsonify({"error": "Хабарламалар форматы қате"}), 400

    safe_messages = [{"role": "system", "content": SYSTEM_PROMPT}]

    for item in messages[-30:]:
        if isinstance(item, dict) and item.get("role") in ("user", "assistant"):
            content = item.get("content", "")
            if isinstance(content, str):
                safe_messages.append({
                    "role": item["role"],
                    "content": content[:12000]
                })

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

    except requests.RequestException:
        app.logger.exception("GROQ ERROR")
        return jsonify({"error": "AI серверіне қосылу мүмкін болмады"}), 502

    except (KeyError, IndexError, ValueError):
        app.logger.exception("AI RESPONSE ERROR")
        return jsonify({"error": "AI жауабын оқу мүмкін болмады"}), 502

# ЧАТ ТАРИХЫ
@app.route("/chats", methods=["GET"])
@login_required
def get_chats():
    con = db()
    try:
        rows = con.execute(
            "SELECT * FROM chats WHERE user_id=? ORDER BY id DESC",
            (session["user_id"],)
        ).fetchall()
        return jsonify([dict(row) for row in rows])
    finally:
        con.close()

@app.route("/chats", methods=["POST"])
@login_required
def create_chat():
    data = request.get_json(silent=True) or {}
    title = str(data.get("title", "Жаңа чат"))[:100]

    con = db()
    try:
        cur = con.execute(
            "INSERT INTO chats(user_id, title) VALUES (?, ?)",
            (session["user_id"], title)
        )
        con.commit()
        return jsonify({"id": cur.lastrowid, "title": title})
    finally:
        con.close()

@app.route("/chats/<int:chat_id>/messages", methods=["GET"])
@login_required
def get_messages(chat_id):
    con = db()
    try:
        owned = con.execute(
            "SELECT id FROM chats WHERE id=? AND user_id=?",
            (chat_id, session["user_id"])
        ).fetchone()

        if not owned:
            return jsonify({"error": "Чат табылмады"}), 404

        rows = con.execute(
            "SELECT role, content, created_at FROM messages WHERE chat_id=? ORDER BY id",
            (chat_id,)
        ).fetchall()

        return jsonify([dict(row) for row in rows])
    finally:
        con.close()

@app.route("/chats/<int:chat_id>/messages", methods=["POST"])
@login_required
def save_message(chat_id):
    data = request.get_json(silent=True) or {}
    role = data.get("role")
    content = data.get("content", "")

    if role not in ("user", "assistant") or not isinstance(content, str) or not content.strip():
        return jsonify({"error": "Хабарлама дұрыс емес"}), 400

    con = db()
    try:
        owned = con.execute(
            "SELECT id FROM chats WHERE id=? AND user_id=?",
            (chat_id, session["user_id"])
        ).fetchone()

        if not owned:
            return jsonify({"error": "Чат табылмады"}), 404

        con.execute(
            "INSERT INTO messages(chat_id, role, content) VALUES (?, ?, ?)",
            (chat_id, role, content[:12000])
        )
        con.commit()
        return jsonify({"success": True})
    finally:
        con.close()

# ӘКІМШІ
@app.route("/admin/stats")
@admin_required
def admin_stats():
    con = db()
    try:
        users = con.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        chats = con.execute("SELECT COUNT(*) FROM chats").fetchone()[0]
        messages = con.execute("SELECT COUNT(*) FROM messages").fetchone()[0]

        return jsonify({
            "users": users,
            "chats": chats,
            "messages": messages
        })
    finally:
        con.close()

@app.route("/admin/users")
@admin_required
def admin_users():
    con = db()
    try:
        rows = con.execute(
            "SELECT id, name, phone, role FROM users ORDER BY id DESC"
        ).fetchall()
        return jsonify([dict(row) for row in rows])
    finally:
        con.close()

@app.route("/admin/users/<int:user_id>/chats")
@admin_required
def admin_user_chats(user_id):
    con = db()
    try:
        rows = con.execute(
            "SELECT * FROM chats WHERE user_id=? ORDER BY id DESC",
            (user_id,)
        ).fetchall()
        return jsonify([dict(row) for row in rows])
    finally:
        con.close()

@app.route("/admin/chats/<int:chat_id>")
@admin_required
def admin_chat_messages(chat_id):
    con = db()
    try:
        rows = con.execute(
            "SELECT role, content, created_at FROM messages WHERE chat_id=? ORDER BY id",
            (chat_id,)
        ).fetchall()
        return jsonify([dict(row) for row in rows])
    finally:
        con.close()

if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=int(os.environ.get("PORT", 5000))
    )
        return jsonify({"reply": result["choices"][0]["message"]["content"]})

    except Exception as error:
        print("SERVER ERROR:", str(error))
        return jsonify({"reply": "Сервер қатесі: " + str(error)}), 500

if __name__ == "__main__":
    app.run()
