"""
run.py
------
Unified microservices interface for Sanaa Nexus.
Exposes the creative orchestration pipeline and M-Pesa payment callback
as REST endpoints via Flask.  The AI core is powered by Google Gemini.

Endpoints
---------
POST /api/orchestrate
    Accepts {"brief": "<raw creative brief>"} and returns a validated
    CreativeBlueprint as JSON.

POST /api/payment/callback
    Accepts Safaricom M-Pesa callback payloads, logs them, and
    acknowledges with HTTP 200.
"""

import logging
import os

from flask import Flask, jsonify, render_template, request

from config.settings import Settings
from core.orchestrator import CreativeOrchestrator
from core.mpesa import MpesaClient

# ── Logging configuration ────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(name)s  —  %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger(__name__)

# ── Application bootstrap ────────────────────────────────────────────────────
app = Flask(__name__)
# Secret key is required for Flask session integrity.  Must be set via
# FLASK_SECRET_KEY env var before deployment.  Falls back to a random value
# that changes on every restart (safe for stateless APIs, but sessions will
# not survive a server restart).
app.secret_key = os.getenv("FLASK_SECRET_KEY") or os.urandom(32)
orchestrator = CreativeOrchestrator()

# ── Security constants ────────────────────────────────────────────────────────
_BRIEF_MAX_CHARS = 10_000   # prevent oversized payloads reaching Gemini


# ── Routes ───────────────────────────────────────────────────────────────────

@app.route("/", methods=["GET"])
def index():
    """Serve the Sanaa Nexus SPA control panel."""
    return render_template("index.html")


@app.route("/api/config", methods=["GET"])
def api_config():
    """
    Expose non-sensitive runtime configuration to the frontend.
    Used by the SPA status bar to reflect live backend state.
    flask_env is intentionally omitted — it is an internal deployment detail.
    """
    return jsonify({
        "environment": Settings.ENVIRONMENT,
        "offline_mock_mode": Settings.OFFLINE_MOCK_MODE,
        "gemini_model": Settings.GEMINI_MODEL,
    }), 200


@app.route("/api/orchestrate", methods=["POST"])
def orchestrate():
    """
    Creative brief orchestration endpoint.

    Request body (application/json)
    --------------------------------
    {
        "brief": "<free-form creative brief text>"
    }

    Response (application/json)
    ---------------------------
    HTTP 200  — CreativeBlueprint dict on success or structured error dict
                when the orchestrator returns a failure state.
    HTTP 400  — Missing or empty 'brief' field in the request body.
    HTTP 500  — Unexpected server-side error outside the orchestrator.
    """
    try:
        body = request.get_json(force=True, silent=True) or {}
        brief = body.get("brief", "").strip()

        if not brief:
            logger.warning(
                "[API] /api/orchestrate called with missing or empty 'brief' field."
            )
            return (
                jsonify({
                    "success": False,
                    "error": (
                        "Request body must include a non-empty 'brief' field. "
                        "Example: {\"brief\": \"Create a fintech ad campaign for Kenyan youth.\"}"
                    ),
                }),
                400,
            )

        if len(brief) > _BRIEF_MAX_CHARS:
            logger.warning(
                "[API] /api/orchestrate — brief exceeds max length (%d > %d chars). Rejected.",
                len(brief), _BRIEF_MAX_CHARS,
            )
            return (
                jsonify({
                    "success": False,
                    "error": (
                        f"Brief exceeds the maximum allowed length of "
                        f"{_BRIEF_MAX_CHARS:,} characters."
                    ),
                }),
                400,
            )

        logger.info(
            "[API] /api/orchestrate — processing brief of %d characters.", len(brief)
        )
        result = orchestrator.process_brief(brief)
        return jsonify(result), 200

    except Exception as exc:  # noqa: BLE001 — last-resort boundary catch
        logger.exception("[API] /api/orchestrate — unhandled exception: %s", exc)
        return (
            jsonify({
                "success": False,
                "error": "An internal server error occurred. Check server logs for details.",
                "stage": "flask_route",
            }),
            500,
        )


@app.route("/api/payment/initiate", methods=["POST"])
def payment_initiate():
    """
    Trigger an M-Pesa STK push for a Sanaa Nexus SaaS platform fee.

    Request body (application/json)
    --------------------------------
    {
        "phone":       "254712345678",   (E.164 format)
        "amount":      15000,            (KES integer)
        "account_ref": "SANAA-NEXUS-001" (optional)
    }

    Response (application/json)
    ---------------------------
    HTTP 200  — STK push dispatched or mock success.
    HTTP 400  — Missing required fields.
    HTTP 500  — Unexpected error.
    """
    try:
        body        = request.get_json(force=True, silent=True) or {}
        phone       = body.get("phone", "").strip()
        amount      = body.get("amount", 15000)
        account_ref = body.get("account_ref", "SANAA-NEXUS-FEE")

        if not phone:
            return jsonify({
                "success": False,
                "error": "Request body must include a non-empty 'phone' field in E.164 format, e.g. '254712345678'.",
            }), 400

        logger.info(
            "[API] /api/payment/initiate — STK push requested. phone=%s amount=%s ref=%s",
            phone, amount, account_ref,
        )
        client = MpesaClient()
        result = client.initiate_stk_push(phone=phone, amount=int(amount), account_ref=account_ref)
        return jsonify(result), 200

    except Exception as exc:  # noqa: BLE001
        logger.exception("[API] /api/payment/initiate — unhandled exception: %s", exc)
        return jsonify({"success": False, "error": "An internal server error occurred. Check server logs for details."}), 500


@app.route("/api/payment/callback", methods=["POST"])
def payment_callback():
    """
    Safaricom M-Pesa payment callback receiver.

    Accepts the raw callback JSON payload from Safaricom, logs the full
    content for audit and downstream processing, and returns HTTP 200 to
    acknowledge receipt.  Safaricom requires a 200 acknowledgement within
    10 seconds or it will retry the callback.

    Response (application/json)
    ---------------------------
    HTTP 200  — Always, as long as the endpoint is reachable.
    """
    try:
        payload = request.get_json(force=True, silent=True) or {}
        logger.info(
            "[API] /api/payment/callback — M-Pesa callback received. payload=%s",
            payload,
        )

        # Extract key fields for structured log entries when present
        body = payload.get("Body", {})
        stk_callback = body.get("stkCallback", {})
        result_code = stk_callback.get("ResultCode")
        result_desc = stk_callback.get("ResultDesc")
        checkout_id = stk_callback.get("CheckoutRequestID")

        if result_code is not None:
            logger.info(
                "[API] M-Pesa STK result — CheckoutRequestID=%s ResultCode=%s Desc='%s'",
                checkout_id,
                result_code,
                result_desc,
            )

        return jsonify({"ResultCode": 0, "ResultDesc": "Accepted"}), 200

    except Exception as exc:  # noqa: BLE001 — must always return 200 to Safaricom
        logger.exception(
            "[API] /api/payment/callback — exception during payload parsing: %s", exc
        )
        # Still return 200 so Safaricom does not retry indefinitely
        return jsonify({"ResultCode": 0, "ResultDesc": "Accepted"}), 200


# ── Entry point ──────────────────────────────────────────────────────────────

if __name__ == "__main__":
    Settings.validate()

    # Warn if the secret key placeholder has not been replaced.
    if app.secret_key in (b"change-this-to-a-random-secret-before-running",
                          "change-this-to-a-random-secret-before-running"):
        logger.warning(
            "[STARTUP] ⚠  FLASK_SECRET_KEY is using the default placeholder. "
            "Set a strong random secret in .env.development before any network exposure."
        )

    logger.info(
        "[STARTUP] Sanaa Nexus starting. env=%s host=%s port=%d mock_mode=%s",
        Settings.FLASK_ENV,
        Settings.FLASK_HOST,
        Settings.FLASK_PORT,
        Settings.OFFLINE_MOCK_MODE,
    )

    # debug=False always — Flask debug mode enables the Werkzeug interactive
    # debugger which provides arbitrary code execution to anyone who can reach
    # the server.  Reloader is also disabled to prevent double-initialization.
    app.run(
        host=Settings.FLASK_HOST,
        port=Settings.FLASK_PORT,
        debug=False,
        use_reloader=False,
    )
