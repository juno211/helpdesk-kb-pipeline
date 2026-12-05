"""Helpers every endpoint shares: the API key check, JSON responses and body
parsing. The messages match your midterm API, so every endpoint fails the same way."""
import hmac
import json
import os

import azure.functions as func


def json_response(status, payload):
    return func.HttpResponse(json.dumps(payload), status_code=status,
                             mimetype="application/json")


def error_response(status, message, details=None):
    payload = {"error": message}
    if details:
        payload["details"] = details
    return json_response(status, payload)


def _expected_key():
    # Step 3 replaces this file so the key comes from Key Vault instead.
    return os.environ.get("API_KEY")


def check_api_key(req):
    """None if x-api-key is right; otherwise the 401 (or 500) response to return."""
    expected = _expected_key()
    if not expected:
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