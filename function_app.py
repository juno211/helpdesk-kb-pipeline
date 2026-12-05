"""Helpdesk API: the ticket endpoints from the midterm, now stored in Azure SQL.

Every endpoint checks the x-api-key header first, then the request body, then
talks to the database through db.py.
"""
import azure.functions as func

import db
from api_common import check_api_key, error_response, json_response, read_json_object

app = func.FunctionApp(http_auth_level=func.AuthLevel.ANONYMOUS)

# Fields a client may send, fields only the server sets, and length limits.
ALLOWED_FIELDS = ("title", "description", "category", "priority", "status",
                  "assignee", "kbArticleId")
SERVER_FIELDS = ("id", "createdAt", "updatedAt", "needsKbArticle")
MAX_LENGTH = {"title": 100, "description": 1000, "category": 50,
              "assignee": 50, "kbArticleId": 50}


def validate_ticket(body, partial):
    """Return a list of problems with the body. An empty list means it's valid.
    partial=True is for updates, where no single field is required."""
    errors = []
    for field in body:
        if field in SERVER_FIELDS:
            errors.append(f"'{field}' is set by the server and can't be sent.")
        elif field not in ALLOWED_FIELDS:
            errors.append(f"Unknown field '{field}'.")
    if not partial and "title" not in body:
        errors.append("'title' is required.")
    for field in ("title", "category"):
        if field in body and (not isinstance(body[field], str) or not body[field].strip()):
            errors.append(f"'{field}' must be a non-empty string.")
    for field in ("description", "assignee", "kbArticleId"):
        if field in body and body[field] is not None and not isinstance(body[field], str):
            errors.append(f"'{field}' must be a string.")
    for field, limit in MAX_LENGTH.items():
        if isinstance(body.get(field), str) and len(body[field]) > limit:
            errors.append(f"'{field}' must be at most {limit} characters.")
    if "priority" in body and body["priority"] not in db.TICKET_PRIORITIES:
        errors.append("'priority' must be one of: " + ", ".join(db.TICKET_PRIORITIES) + ".")
    if "status" in body and body["status"] not in db.TICKET_STATUSES:
        errors.append("'status' must be one of: " + ", ".join(db.TICKET_STATUSES) + ".")
    if partial and not any(field in body for field in ALLOWED_FIELDS):
        errors.append("Send at least one field to update.")
    return errors


def not_found(ticket_id):
    return error_response(404, f"Ticket '{ticket_id}' was not found.")


@app.route(route="tickets", methods=["POST"])
def create_ticket(req: func.HttpRequest) -> func.HttpResponse:
    denied = check_api_key(req)
    if denied is not None:
        return denied
    body, bad_body = read_json_object(req)
    if bad_body is not None:
        return bad_body
    errors = validate_ticket(body, partial=False)
    if errors:
        return error_response(400, "Validation failed.", errors)
    ticket = db.create_ticket(body)
    return json_response(201, ticket)


@app.route(route="tickets", methods=["GET"])
def get_tickets(req: func.HttpRequest) -> func.HttpResponse:
    denied = check_api_key(req)
    if denied is not None:
        return denied
    status = req.params.get("status")
    category = req.params.get("category")
    needs_kb = req.params.get("needsKbArticle")
    if status is not None and status not in db.TICKET_STATUSES:
        return error_response(400, "Validation failed.",
                              ["'status' must be one of: " + ", ".join(db.TICKET_STATUSES) + "."])
    if needs_kb is not None and needs_kb not in ("true", "false"):
        return error_response(400, "Validation failed.",
                              ["'needsKbArticle' must be true or false."])
    tickets = db.list_tickets(status=status, category=category,
                              needs_kb=None if needs_kb is None else needs_kb == "true")
    return json_response(200, {"count": len(tickets), "tickets": tickets})


@app.route(route="tickets/{id}", methods=["GET"])
def get_ticket(req: func.HttpRequest) -> func.HttpResponse:
    denied = check_api_key(req)
    if denied is not None:
        return denied
    ticket_id = req.route_params.get("id")
    ticket = db.get_ticket(ticket_id)
    if ticket is None:
        return not_found(ticket_id)
    return json_response(200, ticket)


@app.route(route="tickets/{id}", methods=["PUT"])
def update_ticket(req: func.HttpRequest) -> func.HttpResponse:
    denied = check_api_key(req)
    if denied is not None:
        return denied
    body, bad_body = read_json_object(req)
    if bad_body is not None:
        return bad_body
    errors = validate_ticket(body, partial=True)
    if errors:
        return error_response(400, "Validation failed.", errors)
    ticket_id = req.route_params.get("id")
    ticket = db.update_ticket(ticket_id, body)
    if ticket is None:
        return not_found(ticket_id)
    return json_response(200, ticket)


@app.route(route="tickets/{id}", methods=["DELETE"])
def delete_ticket(req: func.HttpRequest) -> func.HttpResponse:
    denied = check_api_key(req)
    if denied is not None:
        return denied
    ticket_id = req.route_params.get("id")
    ticket = db.delete_ticket(ticket_id)
    if ticket is None:
        return not_found(ticket_id)
    return json_response(200, {"message": "Ticket deleted.", "ticket": ticket})


@app.route(route="tickets", methods=["DELETE"])
def purge_tickets(req: func.HttpRequest) -> func.HttpResponse:
    denied = check_api_key(req)
    if denied is not None:
        return denied
    count = db.delete_all_tickets()
    return json_response(200, {"message": "All tickets deleted.", "deletedCount": count})


@app.route(route="stats", methods=["GET"])
def ticket_stats(req: func.HttpRequest) -> func.HttpResponse:
    denied = check_api_key(req)
    if denied is not None:
        return denied
    return json_response(200, db.ticket_stats())