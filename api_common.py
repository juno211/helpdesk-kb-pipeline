"""Helpers every endpoint shares: the API key check, JSON responses and body
parsing. The messages match your midterm API, so every endpoint fails the same way."""
import hmac
import json
import logging

import azure.functions as func

from vault import get_api_key

logger = logging.getLogger(__name__)


def json_response(status, payload):
    return func.HttpResponse(json.dumps(payload), status_code=status,
                             mimetype="application/json")


def error_response(status, message, details=None):
    payload = {"error": message}
    if details:
        payload["details"] = details
    return json_response(status, payload)


def check_api_key(req):
    """None if x-api-key is right; otherwise the 401 (or 500) response to return."""
    try:
        expected = get_api_key()        # Step 3: from Key Vault, cached per instance
    except Exception:
        # The full Key Vault error goes to the log (Gate 2 needs it), never to the caller.
        logger.exception("Could not read helpdesk-api-key from Key Vault")
        return error_response(500, "Server misconfigured: no API key is available.")
    supplied = req.headers.get("x-api-key")
    if not supplied:
        return error_response(401, "Missing API key. Send it in the 'x-api-key' header.")
    if not hmac.compare_digest(supplied.encode(), expected.encode()):
        return error_response(401, "Invalid API key.")
    return None


def read_json_object(req):
    """(body, None) when the body is a JSON object; (None, the 400 response) otherwise."""
    try:
        body = req.get_json()
    except ValueError:
        return None, error_response(400, "Request body must be valid JSON.")
    if not isinstance(body, dict):
        return None, error_response(
            400, 'Request body must be a JSON object, e.g. {"status": "..."}.')
    return body, None