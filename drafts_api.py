"""Step 2 endpoints: the validation sweep, the review queue, review actions, stats.
Registered from function_app.py with app.register_functions(bp)."""
import logging

import azure.functions as func

import db
from api_common import check_api_key, error_response, json_response, read_json_object
from telemetry import track_event

bp = func.Blueprint()
logger = logging.getLogger(__name__)

# Azure's own function keys stay off, as at midterm: check_api_key guards every route.
ANON = func.AuthLevel.ANONYMOUS

DRAFT_STATES = ("pending", "in_rewrite", "approved", "rejected", "published")

# THE TRANSITION TABLE: the only legal moves, and what the body must carry for each.
# Anything not listed here returns 409 Conflict. rejected and published are terminal.
TRANSITIONS = {
    ("pending", "rejected"):    ("reviewedBy",),
    ("pending", "in_rewrite"):  ("reviewedBy",),
    ("in_rewrite", "approved"): ("authoredBy", "body"),
    ("approved", "published"):  ("publishedId",),
}
# Each target state has exactly one legal source, so the target alone says which
# fields are required. That lets the body be checked (400) before the draft is
# looked up (404), which keeps the midterm order: key, then body, then existence.
REQUIRED_FOR = {to: fields for (_from, to), fields in TRANSITIONS.items()}
MAX_LEN = {"reviewedBy": 50, "authoredBy": 50, "publishedId": 50}   # the column sizes


# ---------------------------------------------------------------- PATCH /api/drafts/validate

@bp.route(route="drafts/validate", methods=["PATCH"], auth_level=ANON)
def validate_drafts(req: func.HttpRequest) -> func.HttpResponse:
    denied = check_api_key(req)                      # 401 first, like every endpoint
    if denied is not None:
        return denied
    # No body and no ids: the sweep evaluates the whole collection itself.
    # Step 5 custom event. caller is the User-Agent, so the Logic App's 2 AM runs
    # can be told apart from your own test calls.
    track_event("ValidationTriggered", caller=req.headers.get("User-Agent", "unknown")[:100])
    result = db.run_validation_sweep()               # the five steps, in db.py
    logger.info("Validation finished updatedCount=%s draftsCreated=%s ticketsFlagged=%s",
                result["updatedCount"], result["draftsCreated"], result["ticketsFlagged"])
    return json_response(200, result)


# ---------------------------------------------------------------- PUT /api/drafts/{id}

def _review_problems(body):
    """Every 400-level problem with a review body, all at once (midterm style)."""
    status = body.get("status")
    if status not in DRAFT_STATES:
        return [f"'status' must be one of: {', '.join(DRAFT_STATES)}."]
    required = REQUIRED_FOR.get(status, ())
    problems = [f"'{key}' can't be sent when moving a draft to '{status}'."
                for key in body if key != "status" and key not in required]
    for field in required:
        value = body.get(field)
        if not isinstance(value, str) or not value.strip():
            problems.append(f"'{field}' is required and must be a non-empty string.")
        elif field in MAX_LEN and len(value) > MAX_LEN[field]:
            problems.append(f"'{field}' must be at most {MAX_LEN[field]} characters.")
    return problems


@bp.route(route="drafts/{id}", methods=["PUT"], auth_level=ANON)
def review_draft(req: func.HttpRequest) -> func.HttpResponse:
    denied = check_api_key(req)                                  # 1. key -> 401
    if denied is not None:
        return denied
    body, bad = read_json_object(req)                            # 2. body -> 400
    if bad is not None:
        return bad
    problems = _review_problems(body)
    if problems:
        return error_response(400, "Validation failed.", problems)

    raw_id = req.route_params.get("id")
    current = db.get_draft_status(raw_id)                        # 3. exists -> 404
    if current is None:
        return error_response(404, f"Draft '{raw_id}' was not found.")

    target = body["status"]
    if (current, target) not in TRANSITIONS:                     # 4. legal move -> 409
        legal = [to for (frm, to) in TRANSITIONS if frm == current]
        return error_response(
            409, f"Illegal transition: {current} -> {target}.",
            [f"From '{current}' a draft can move to: "
             f"{', '.join(legal) if legal else 'nothing (terminal state)'}."])

    fields = {name: body[name] for name in REQUIRED_FOR[target]}
    draft = db.apply_transition(raw_id, current, target, fields)    # 5. save; server stamps times
    if draft is None:      # someone moved it between steps 3 and 5
        return error_response(409, "The draft changed while you were reviewing it. "
                                   "GET it again and retry.")
    track_event("DraftReviewed", draftId=draft["id"], fromStatus=current,
                toStatus=target)                                 # Step 5 custom event
    return json_response(200, draft)


# ---------------------------------------------------------------- the review queue

@bp.route(route="drafts", methods=["GET"], auth_level=ANON)
def list_drafts(req: func.HttpRequest) -> func.HttpResponse:
    denied = check_api_key(req)
    if denied is not None:
        return denied
    status = req.params.get("status")
    if status is not None and status not in DRAFT_STATES:
        return error_response(400, "Validation failed.",
                              [f"'status' must be one of: {', '.join(DRAFT_STATES)}."])
    drafts = db.list_drafts(status)
    return json_response(200, {"count": len(drafts), "drafts": drafts})


@bp.route(route="drafts/{id}", methods=["GET"], auth_level=ANON)
def get_draft(req: func.HttpRequest) -> func.HttpResponse:
    denied = check_api_key(req)
    if denied is not None:
        return denied
    raw_id = req.route_params.get("id")
    draft = db.get_draft(raw_id)
    if draft is None:
        return error_response(404, f"Draft '{raw_id}' was not found.")
    return json_response(200, draft)


@bp.route(route="drafts/{id}", methods=["DELETE"], auth_level=ANON)
def delete_draft(req: func.HttpRequest) -> func.HttpResponse:
    denied = check_api_key(req)
    if denied is not None:
        return denied
    raw_id = req.route_params.get("id")
    draft = db.delete_draft(raw_id)
    if draft is None:
        return error_response(404, f"Draft '{raw_id}' was not found.")
    return json_response(200, {"message": "Draft deleted.", "draft": draft})


# ---------------------------------------------------------------- GET /api/stats

@bp.route(route="stats", methods=["GET"], auth_level=ANON)
def system_stats(req: func.HttpRequest) -> func.HttpResponse:
    denied = check_api_key(req)
    if denied is not None:
        return denied
    return json_response(200, db.system_stats())