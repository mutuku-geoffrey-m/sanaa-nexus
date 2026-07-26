"""
config/settings.py
------------------
Deterministic configuration and validation engine for Sanaa Nexus.
Loads environment variables from .env.development via python-dotenv and
exposes a single Settings class consumed by all other modules.
"""

import os
import logging

try:
    from dotenv import load_dotenv
    load_dotenv(".env.development")
except ImportError:
    pass  # python-dotenv not installed; rely on environment variables already set

logger = logging.getLogger(__name__)


class Settings:
    """
    Class-based configuration store.
    All attributes are resolved at class-definition time from the process
    environment (which has been seeded by load_dotenv above).
    Call Settings.validate() once at startup to detect offline mode.
    """

    # ── Google Gemini ───────────────────────────────────────────────────────
    GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "pending_gemini_api_key")
    GEMINI_MODEL: str   = os.getenv("GEMINI_MODEL", "gemini-3.5-flash")

    # ── Safaricom M-Pesa ────────────────────────────────────────────────────
    MPESA_CONSUMER_KEY: str = os.getenv("MPESA_CONSUMER_KEY", "pending_consumer_key")
    MPESA_CONSUMER_SECRET: str = os.getenv(
        "MPESA_CONSUMER_SECRET", "pending_consumer_secret"
    )
    MPESA_SHORTCODE: str = os.getenv("MPESA_SHORTCODE", "174379")
    MPESA_PASSKEY: str = os.getenv("MPESA_PASSKEY", "pending_passkey")
    MPESA_CALLBACK_URL: str = os.getenv(
        "MPESA_CALLBACK_URL", "https://example.com/api/payment/callback"
    )
    MPESA_BASE_URL: str = os.getenv(
        "MPESA_BASE_URL", "https://sandbox.safaricom.co.ke"
    )

    # ── Flask server ────────────────────────────────────────────────────────
    FLASK_ENV: str        = os.getenv("FLASK_ENV", "development")
    FLASK_HOST: str       = os.getenv("FLASK_HOST", "127.0.0.1")   # localhost by default
    FLASK_PORT: int       = int(os.getenv("FLASK_PORT", "5000"))
    FLASK_SECRET_KEY: str = os.getenv("FLASK_SECRET_KEY", "")

    # ── Runtime mode (resolved by validate()) ───────────────────────────────
    ENVIRONMENT: str      = os.getenv("ENVIRONMENT", "development")
    OFFLINE_MOCK_MODE: bool = False

    @classmethod
    def validate(cls) -> None:
        """
        Inspect credential values and activate OFFLINE_MOCK_MODE when live
        credentials are absent.  Never raises or exits — the system degrades
        gracefully to deterministic mock states.
        """
        if cls.GEMINI_API_KEY == "pending_gemini_api_key":
            cls.OFFLINE_MOCK_MODE = True
            logger.warning(
                "[SETTINGS] ⚠  GEMINI_API_KEY is set to the placeholder value "
                "'pending_gemini_api_key'. OFFLINE_MOCK_MODE has been activated. "
                "All Gemini API calls will return deterministic mock responses. "
                "Replace the key in .env.development to enable live mode."
            )
        else:
            cls.OFFLINE_MOCK_MODE = False
            logger.info(
                "[SETTINGS] ✓ Live Gemini credentials detected. OFFLINE_MOCK_MODE is OFF."
            )
