"""
Provenance Guard -- backend API for AI-content attribution.

Endpoints:
    POST /submit    classify a piece of text (rate limited)
    POST /appeal    contest a classification -> status 'under_review'
    GET  /log       structured audit log (documentation / grading visibility)
    GET  /queue     appeal queue a human reviewer would see
    GET  /stats     analytics dashboard metrics (stretch)
    GET  /health    liveness check

Run:  python app.py    (serves on http://localhost:5000)
"""

import os
import uuid
from datetime import datetime, timezone

from dotenv import load_dotenv
from flask import Flask, jsonify, request
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address

load_dotenv()

from signals import stylometry, llm_signal  # noqa: E402
import scoring  # noqa: E402
import audit  # noqa: E402

app = Flask(__name__)
audit.init_db()

# --- Rate limiting -----------------------------------------------------------
# Reasoning (see README): a genuine creator on a writing platform submits their
# own work a handful of times per session -- drafts, revisions, a few pieces.
# 10/minute comfortably covers even an active author iterating on revisions,
# while stopping a script from flooding the (paid, LLM-backed) pipeline. The
# 100/day ceiling caps a single IP's daily cost and blunts slow-drip abuse that
# stays under the per-minute limit.
limiter = Limiter(
    get_remote_address,
    app=app,
    default_limits=[],
    storage_uri="memory://",
)

SUBMIT_LIMITS = "10 per minute;100 per day"


def _now_iso():
    return datetime.now(timezone.utc).isoformat()


@app.route("/health", methods=["GET"])
def health():
    return jsonify({"status": "ok", "llm_configured": bool(os.environ.get("GROQ_API_KEY"))})


@app.route("/submit", methods=["POST"])
@limiter.limit(SUBMIT_LIMITS)
def submit():
    data = request.get_json(silent=True) or {}
    text = (data.get("text") or "").strip()
    creator_id = data.get("creator_id")

    if not text:
        return jsonify({"error": "Field 'text' is required and must be non-empty."}), 400
    if not creator_id:
        return jsonify({"error": "Field 'creator_id' is required."}), 400
    if len(text) > 20000:
        return jsonify({"error": "Text exceeds 20000 character limit."}), 400

    content_id = str(uuid.uuid4())

    # --- Run both detection signals ---
    stylo_result = stylometry.analyze(text)
    llm_result = llm_signal.analyze(text)

    # --- Combine into a calibrated confidence + verdict ---
    scored = scoring.combine_signals(llm_result, stylo_result)
    label = scoring.make_label(scored)

    signals_used = ["stylometry"]
    if scored["llm_available"]:
        signals_used.insert(0, "llm_groq")

    timestamp = _now_iso()

    # --- Structured audit entry ---
    audit.record_classification(
        {
            "content_id": content_id,
            "creator_id": creator_id,
            "timestamp": timestamp,
            "attribution": scored["verdict"],
            "confidence": scored["confidence"],
            "llm_score": scored["llm_score"],
            "stylo_score": scored["stylo_score"],
            "signals_used": signals_used,
            "status": "classified",
            "label_variant": label["variant"],
            "detail": {
                "ai_likelihood": scored["ai_likelihood"],
                "signal_disagreement": scored["signal_disagreement"],
                "llm_rationale": llm_result.get("rationale"),
                "stylo_metrics": stylo_result.get("metrics"),
            },
        }
    )

    return jsonify(
        {
            "content_id": content_id,
            "creator_id": creator_id,
            "timestamp": timestamp,
            "attribution": scored["verdict"],
            "confidence": scored["confidence"],
            "transparency_label": label,
            "signals": {
                "llm_groq": {
                    "ai_likelihood": scored["llm_score"],
                    "available": scored["llm_available"],
                    "rationale": llm_result.get("rationale"),
                },
                "stylometry": {
                    "ai_likelihood": scored["stylo_score"],
                    "metrics": stylo_result.get("metrics"),
                },
                "combined_ai_likelihood": scored["ai_likelihood"],
                "signal_disagreement": scored["signal_disagreement"],
            },
            "status": "classified",
        }
    )


@app.route("/appeal", methods=["POST"])
def appeal():
    data = request.get_json(silent=True) or {}
    content_id = data.get("content_id")
    reasoning = (data.get("creator_reasoning") or "").strip()

    if not content_id:
        return jsonify({"error": "Field 'content_id' is required."}), 400
    if not reasoning:
        return jsonify({"error": "Field 'creator_reasoning' is required."}), 400

    original = audit.record_appeal(content_id, reasoning, _now_iso())
    if original is None:
        return jsonify({"error": f"No classification found for content_id {content_id}."}), 404

    return jsonify(
        {
            "content_id": content_id,
            "status": "under_review",
            "message": "Your appeal has been received. This content is now under "
            "review by a human moderator. No automated re-classification is "
            "performed; a person will assess your reasoning.",
            "original_decision": {
                "attribution": original["attribution"],
                "confidence": original["confidence"],
            },
            "appeal_reasoning": reasoning,
        }
    )


@app.route("/log", methods=["GET"])
def log():
    limit = request.args.get("limit", default=50, type=int)
    return jsonify({"entries": audit.get_log(limit=limit)})


@app.route("/queue", methods=["GET"])
def queue():
    return jsonify({"appeal_queue": audit.get_appeal_queue()})


@app.route("/stats", methods=["GET"])
def stats():
    return jsonify(audit.summary_stats())


@app.errorhandler(429)
def ratelimit_handler(e):
    return (
        jsonify(
            {
                "error": "Rate limit exceeded.",
                "detail": str(e.description),
                "message": "You are submitting too quickly. Please wait and try again.",
            }
        ),
        429,
    )


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=False)
