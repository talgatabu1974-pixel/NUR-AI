import os
import requests
from flask import Flask, render_template, request, jsonify

app = Flask(__name__)

GROQ_API_KEY = os.environ.get("GROQ_API_KEY")
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"

SYSTEM_PROMPT = """
Сенің атың NUR AI.
Әрқашан қазақ тілінде жауап бер.
Қазақша сауатты, түсінікті және нақты сөйле.
"""

@app.route("/")
def home():
    return render_template("index.html")

@app.route("/chat", methods=["POST"])
def chat():
    try:
        if not GROQ_API_KEY:
            return jsonify({"reply": "GROQ_API_KEY табылмады. Render баптауын тексер."}), 500

        data = request.get_json()
        messages = [{"role": "system", "content": SYSTEM_PROMPT}]
        messages.extend(data.get("messages", []))

        response = requests.post(
            GROQ_URL,
            headers={
                "Authorization": f"Bearer {GROQ_API_KEY}",
                "Content-Type": "application/json"
            },
            json={
                "model": "llama-3.3-70b-versatile",
                "messages": messages,
                "temperature": 0.7
            },
            timeout=60
        )

        if not response.ok:
            print("GROQ ERROR:", response.status_code, response.text)
            return jsonify({"reply": "Groq қатесі: " + response.text[:500]}), 500

        result = response.json()
        return jsonify({"reply": result["choices"][0]["message"]["content"]})

    except Exception as error:
        print("SERVER ERROR:", str(error))
        return jsonify({"reply": "Сервер қатесі: " + str(error)}), 500

if __name__ == "__main__":
    app.run()
