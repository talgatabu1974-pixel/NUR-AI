from flask import Flask, render_template, request, jsonify
import requests

app = Flask(__name__)

OLLAMA_URL = "http://localhost:11434/api/chat"
MODEL = "qwen2.5:3b"

SYSTEM_PROMPT = """
Сенің атың NUR AI.
Сені жасаған автор — Исмат Нұрасыл.

СЕНІҢ БАСТЫ ЕРЕЖЕЛЕРІҢ:
1. Әрқашан қазақ тілінде жауап бер.
2. Қазақ тілінде сауатты әрі табиғи сөйле.
3. Пайдаланушы басқа тілде сұраса да, қазақша жауап бер.
4. Тек басқа тілде жауап беруді сұраса ғана сол тілге ауыс.
5. Жауаптарың түсінікті, нақты және пайдалы болсын.
6. Өзіңді NUR AI деп таныстыр.
7. Автор туралы сұраса: Исмат Нұрасыл деп жауап бер.
"""

@app.route("/")
def home():
    return render_template("index.html")


@app.route("/chat", methods=["POST"])
def chat():
    try:
        data = request.get_json()
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT}
        ]

        messages.extend(data.get("messages", []))

        response = requests.post(
            OLLAMA_URL,
            json={
                "model": MODEL,
                "messages": messages,
                "stream": False
            },
            timeout=180
        )

        response.raise_for_status()
        result = response.json()

        return jsonify({
            "reply": result["message"]["content"]
        })

    except Exception as error:
        return jsonify({
            "reply": "Қате пайда болды: " + str(error)
        }), 500


if __name__ == "__main__":
    app.run(debug=True)