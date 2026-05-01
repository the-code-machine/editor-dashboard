"""Flask app — Editor Activity Dashboard."""

from flask import Flask, render_template, request, jsonify
from mediawiki import build_dashboard, PROJECTS

app = Flask(__name__)


@app.route("/")
def index():
    return render_template("index.html", projects=list(PROJECTS.keys()))


@app.route("/api/dashboard", methods=["POST"])
def api_dashboard():
    body     = request.get_json(silent=True) or {}
    username = (body.get("username") or "").strip()
    project  = (body.get("project") or "en.wikipedia").strip()

    if not username:
        return jsonify({"error": "Username required"}), 400
    if project not in PROJECTS:
        return jsonify({"error": f"Unknown project: {project}"}), 400

    try:
        result = build_dashboard(username, project)
    except Exception as e:
        return jsonify({"error": f"Failed: {e}"}), 500

    if "error" in result:
        return jsonify(result), 404

    return jsonify(result)


if __name__ == "__main__":
    app.run(debug=True, host="0.0.0.0", port=5003)