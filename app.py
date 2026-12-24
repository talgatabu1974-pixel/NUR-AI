import os
import requests
from flask import Flask, render_template, request, jsonify

app = Flask(__name__)

GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
GROQ_API_KEY = os.getenv("GROQ_API_KEY")
MODEL = "openai/gpt-oss-120b"

SYSTEM_PROMPT = """
Сенің атың NUR AI.
Сені жасаған автор — Исмат Нұрасыл.
Әдепкіде қазақ тілінде жауап бер.
Пайдаланушы басқа тілде жауап сұраса, сол тілге ауыс.
Жауаптарың нақты әрі түсінікті болсын.
Автор: Исмат Нұрасыл.
Админ: Исмат Нұрасыл Админ.
"""

@app.route("/")
def home():
    return render_template("index.html")

@app.route("/health")
def health():
    return jsonify({"status": "ok", "app": "NUR AI"})

@app.route("/chat", methods=["POST"])
def chat():
    if not GROQ_API_KEY:
        return jsonify({"reply": "GROQ_API_KEY орнатылмаған."}), 500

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

if __name__ == "__main__":
    app.run(debug=False)
