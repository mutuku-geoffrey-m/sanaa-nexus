"""
core/mpesa.py
-------------
Safaricom B2C/C2B payment orchestration layer for Sanaa Nexus.
Manages the full STK-push transaction lifecycle with a mock/fail-forward
design pattern: when OFFLINE_MOCK_MODE is True all network I/O is bypassed
and deterministic successful states are returned instead.
"""

import base64
import logging
from datetime import datetime

import requests
from requests.exceptions import (
    ConnectionError as ReqConnectionError,
    HTTPError,
    RequestException,
    Timeout,
)

from config.settings import Settings

logger = logging.getLogger(__name__)


class MpesaClient:
    """
    Encapsulates Safaricom M-Pesa API interactions.

    In OFFLINE_MOCK_MODE every method returns a deterministic, fully-structured
    mock response so the rest of the pipeline can proceed without network access.
    In live mode every network call is wrapped in a five-clause try/except that
    returns a structured failure dictionary instead of raising, ensuring the
    calling code never encounters an unhandled exception from this layer.
    """

    def __init__(self) -> None:
        self.mock_mode: bool = Settings.OFFLINE_MOCK_MODE
        self.consumer_key: str = Settings.MPESA_CONSUMER_KEY
        self.consumer_secret: str = Settings.MPESA_CONSUMER_SECRET
        self.shortcode: str = Settings.MPESA_SHORTCODE
        self.passkey: str = Settings.MPESA_PASSKEY
        self.callback_url: str = Settings.MPESA_CALLBACK_URL
        self.base_url: str = Settings.MPESA_BASE_URL

        logger.info(
            "[MPESA] MpesaClient initialised. mock_mode=%s base_url=%s",
            self.mock_mode,
            self.base_url,
        )

    # ──────────────────────────────────────────────────────────────────────
    # Public API
    # ──────────────────────────────────────────────────────────────────────

    def get_access_token(self) -> dict:
        """
        Retrieve a short-lived OAuth 2.0 access token from Safaricom.

        Returns
        -------
        dict
            On success  : {"success": True,  "token": "<bearer_token>"}
            On failure  : {"success": False, "error": "<reason>"}
        """
        if self.mock_mode:
            logger.info("[MPESA] mock_mode active — returning mock access token.")
            return {
                "success": True,
                "token": "mock_access_token_sanaa_dev_2024",
            }

        auth_url = f"{self.base_url}/oauth/v1/generate?grant_type=client_credentials"
        credentials = base64.b64encode(
            f"{self.consumer_key}:{self.consumer_secret}".encode("utf-8")
        ).decode("utf-8")
        headers = {"Authorization": f"Basic {credentials}"}

        try:
            response = requests.get(auth_url, headers=headers, timeout=10)
            response.raise_for_status()
            token_data = response.json()
            access_token = token_data.get("access_token", "")
            if not access_token:
                logger.error(
                    "[MPESA] get_access_token: response did not contain access_token. "
                    "Full response: %s",
                    token_data,
                )
                return {
                    "success": False,
                    "error": "access_token field absent in Safaricom response.",
                    "raw": token_data,
                }
            logger.info("[MPESA] Access token retrieved successfully.")
            return {"success": True, "token": access_token}

        except Timeout:
            logger.error("[MPESA] get_access_token: request timed out after 10s.")
            return {
                "success": False,
                "error": "Request to Safaricom OAuth endpoint timed out.",
            }

        except ReqConnectionError as exc:
            logger.error("[MPESA] get_access_token: connection error — %s", exc)
            return {
                "success": False,
                "error": f"Network connection error reaching Safaricom: {exc}",
            }

        except HTTPError as exc:
            logger.error(
                "[MPESA] get_access_token: HTTP error %s — %s",
                exc.response.status_code if exc.response else "unknown",
                exc,
            )
            return {
                "success": False,
                "error": f"Safaricom returned HTTP error: {exc}",
                "status_code": exc.response.status_code if exc.response else None,
            }

        except RequestException as exc:
            logger.error(
                "[MPESA] get_access_token: unexpected requests exception — %s", exc
            )
            return {
                "success": False,
                "error": f"Unexpected requests library error: {exc}",
            }

        except Exception as exc:  # noqa: BLE001 — intentional broad catch at boundary
            logger.exception(
                "[MPESA] get_access_token: unhandled exception — %s", exc
            )
            return {
                "success": False,
                "error": f"Unhandled exception in get_access_token: {exc}",
            }

    def initiate_stk_push(
        self,
        phone: str,
        amount: int,
        account_ref: str,
    ) -> dict:
        """
        Trigger an M-Pesa STK push prompt on the customer's handset.

        Parameters
        ----------
        phone       : Customer MSISDN in E.164 format, e.g. '254712345678'.
        amount      : Transaction amount in KES (integer).
        account_ref : Merchant-side reference label shown on the M-Pesa receipt.

        Returns
        -------
        dict
            On success  : {"success": True,  "CheckoutRequestID": "...", ...}
            On failure  : {"success": False, "error": "<reason>"}
        """
        if self.mock_mode:
            logger.info(
                "[MPESA] mock_mode active — returning mock STK push response "
                "for phone=%s amount=%s ref=%s",
                phone,
                amount,
                account_ref,
            )
            return {
                "success": True,
                "MerchantRequestID": "mock-merchant-req-29115-64728",
                "CheckoutRequestID": "ws_CO_mock_191220231504341470",
                "ResponseCode": "0",
                "ResponseDescription": "Success. Request accepted for processing",
                "CustomerMessage": (
                    "Success. Request accepted for processing. "
                    "Please enter your M-Pesa PIN to complete the transaction."
                ),
                "mock": True,
            }

        # ── Live path ──────────────────────────────────────────────────────
        token_result = self.get_access_token()
        if not token_result.get("success"):
            return {
                "success": False,
                "error": "STK push aborted: could not obtain access token.",
                "token_error": token_result.get("error"),
            }

        access_token = token_result["token"]
        timestamp = datetime.now().strftime("%Y%m%d%H%M%S")
        password = base64.b64encode(
            f"{self.shortcode}{self.passkey}{timestamp}".encode("utf-8")
        ).decode("utf-8")

        stk_url = f"{self.base_url}/mpesa/stkpush/v1/processrequest"
        headers = {
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
        }
        payload = {
            "BusinessShortCode": self.shortcode,
            "Password": password,
            "Timestamp": timestamp,
            "TransactionType": "CustomerPayBillOnline",
            "Amount": amount,
            "PartyA": phone,
            "PartyB": self.shortcode,
            "PhoneNumber": phone,
            "CallBackURL": self.callback_url,
            "AccountReference": account_ref,
            "TransactionDesc": f"Payment for {account_ref}",
        }

        try:
            response = requests.post(stk_url, json=payload, headers=headers, timeout=15)
            response.raise_for_status()
            result = response.json()
            result["success"] = result.get("ResponseCode") == "0"
            logger.info(
                "[MPESA] STK push dispatched. CheckoutRequestID=%s",
                result.get("CheckoutRequestID"),
            )
            return result

        except Timeout:
            logger.error("[MPESA] initiate_stk_push: request timed out after 15s.")
            return {
                "success": False,
                "error": "STK push request to Safaricom timed out.",
            }

        except ReqConnectionError as exc:
            logger.error("[MPESA] initiate_stk_push: connection error — %s", exc)
            return {
                "success": False,
                "error": f"Network connection error during STK push: {exc}",
            }

        except HTTPError as exc:
            logger.error(
                "[MPESA] initiate_stk_push: HTTP error %s — %s",
                exc.response.status_code if exc.response else "unknown",
                exc,
            )
            return {
                "success": False,
                "error": f"Safaricom returned HTTP error during STK push: {exc}",
                "status_code": exc.response.status_code if exc.response else None,
            }

        except RequestException as exc:
            logger.error(
                "[MPESA] initiate_stk_push: unexpected requests exception — %s", exc
            )
            return {
                "success": False,
                "error": f"Unexpected requests library error during STK push: {exc}",
            }

        except Exception as exc:  # noqa: BLE001 — intentional broad catch at boundary
            logger.exception(
                "[MPESA] initiate_stk_push: unhandled exception — %s", exc
            )
            return {
                "success": False,
                "error": f"Unhandled exception in initiate_stk_push: {exc}",
            }
