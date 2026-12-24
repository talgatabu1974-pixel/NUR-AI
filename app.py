import os
import re
import sqlite3
import hashlib
import secrets
import requests

from flask import Flask, render_template, request, jsonify, session

app = Flask(__name__)
app.secret_key = os.getenv("SECRET_KEY", secrets.token_hex(32))

GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
GROQ_API_KEY = os.getenv("GROQ_API_KEY")
MODEL = "openai/gpt-oss-120b"
DB_PATH = os.getenv("DB_PATH", "/tmp/nur_ai.db")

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
    with get_db() as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                first_name TEXT NOT NULL,
                last_name TEXT NOT NULL,
                phone TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL
            )
        """)

def hash_password(password):
    salt = secrets.token_hex(16)
    hashed = hashlib.pbkdf2_hmac(
        "sha256", password.encode(), salt.encode(), 200000
    ).hex()
    return salt + ":" + hashed

def check_password(password, stored):
    try:
        salt, old_hash = stored.split(":")
        new_hash = hashlib.pbkdf2_hmac(
            "sha256", password.encode(), salt.encode(), 200000
        ).hex()
        return secrets.compare_digest(new_hash, old_hash)
    except ValueError:
        return False

@app.route("/")
def home():
    return render_template("index.html")

@app.route("/health")
def health():
    return jsonify({"status": "ok", "app": "NUR AI"})

@app.route("/register", methods=["POST"])
def register():
    try:
        data = request.get_json(silent=True) or {}

        first_name = str(data.get("first_name", "")).strip()
        last_name = str(data.get("last_name", "")).strip()
        phone = re.sub(r"\s+", "", str(data.get("phone", "")))
        password = str(data.get("password", ""))

        if not all([first_name, last_name, phone, password]):
            return jsonify({"error": "Барлық өрісті толтыр."}), 400

        if len(password) < 6:
            return jsonify({"error": "Құпиясөз кемінде 6 таңба болсын."}), 400

        with get_db() as db:
            db.execute(
                """INSERT INTO users
                (first_name, last_name, phone, password_hash)
                VALUES (?, ?, ?, ?)""",
                (first_name, last_name, phone, hash_password(password))
            )

            user = db.execute(
                "SELECT id, first_name, last_name FROM users WHERE phone = ?",
                (phone,)
            ).fetchone()

        session["user_id"] = user["id"]

        return jsonify({
            "success": True,
            "message": "Тіркелу сәтті аяқталды!",
            "first_name": user["first_name"],
            "last_name": user["last_name"]
        })

    except sqlite3.IntegrityError:
        return jsonify({"error": "Бұл телефон нөмірі тіркелген."}), 409
    except Exception:
        app.logger.exception("Register error")
        return jsonify({"error": "Тіркелу кезінде сервер қатесі."}), 500

@app.route("/login", methods=["POST"])
def login():
    try:
        data = request.get_json(silent=True) or {}
        phone = re.sub(r"\s+", "", str(data.get("phone", "")))
        password = str(data.get("password", ""))

        with get_db() as db:
            user = db.execute(
                "SELECT * FROM users WHERE phone = ?", (phone,)
            ).fetchone()

        if not user or not check_password(password, user["password_hash"]):
            return jsonify({"error": "Телефон немесе құпиясөз қате."}), 401

        session["user_id"] = user["id"]

        return jsonify({
            "success": True,
            "first_name": user["first_name"],
            "last_name": user["last_name"]
        })

    except Exception:
        app.logger.exception("Login error")
        return jsonify({"error": "Кіру кезінде сервер қатесі."}), 500

@app.route("/me")
def me():
    user_id = session.get("user_id")

    if not user_id:
        return jsonify({"logged_in": False}), 401

    with get_db() as db:
        user = db.execute(
            "SELECT first_name, last_name FROM users WHERE id = ?",
            (user_id,)
        ).fetchone()

    if not user:
        session.clear()
        return jsonify({"logged_in": False}), 401

    return jsonify({
        "logged_in": True,
        "first_name": user["first_name"],
        "last_name": user["last_name"]
    })

@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return jsonify({"success": True})

@app.route("/chat", methods=["POST"])
def chat():
    if not session.get("user_id"):
        return jsonify({"reply": "Алдымен жүйеге кір."}), 401

    if not GROQ_API_KEY:
        return jsonify({"reply": "Серверде GROQ_API_KEY орнатылмаған."}), 500

    try:
        data = request.get_json(silent=True) or {}
        messages = data.get("messages", [])

        if not isinstance(messages, list):
            return jsonify({"reply": "Хабарлама форматы қате."}), 400

        safe_messages = []

        for msg in messages:
            if isinstance(msg, dict) and msg.get("role") in ["user", "assistant"]:
                content = msg.get("content", "")
                if isinstance(content, str):
                    safe_messages.append({
                        "role": msg["role"],
                        "content": content
                    })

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
            app.logger.error("Groq error: %s", response.text[:500])
            return jsonify({"reply": "AI қызметінде қате пайда болды."}), 502

        result = response.json()
        reply = result["choices"][0]["message"]["content"]

        return jsonify({"reply": reply})

    except requests.Timeout:
        return jsonify({"reply": "Уақыт аяқталды. Қайта көр."}), 504
    except Exception:
        app.logger.exception("Chat error")
        return jsonify({"reply": "Серверде қате пайда болды."}), 500

init_db()

if __name__ == "__main__":
    app.run()
