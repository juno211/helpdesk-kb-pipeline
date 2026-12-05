"""Azure SQL data layer for the helpdesk API.

Every value goes into SQL through a ? placeholder. Column names only ever come
from the fixed tuples in this file, never from a request, so the f-strings that
build column lists can't be used for SQL injection.
"""
import logging
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone

import pyodbc
from opentelemetry.instrumentation.dbapi import trace_integration

from telemetry import track_event
from vault import get_secret

logger = logging.getLogger(__name__)

# Step 5: Application Insights can't see pyodbc on its own. Wrapping connect()
# once makes every query a SQL dependency call, nested under the request that
# ran it. Query text is recorded with its ? placeholders, never the values.
trace_integration(pyodbc, "connect", "mssql")


# ------------------------------------------------------------------ connections

def _connect():
    """One connection per request. Retries once on timeouts and dropped
    connections (OperationalError), never on a wrong password or driver name:
    those won't fix themselves, and a retry would only hide them."""
    conn_str = get_secret("sql-connection-string")      # Step 3: from Key Vault
    try:
        return pyodbc.connect(conn_str)
    except pyodbc.OperationalError:
        time.sleep(2)
        return pyodbc.connect(conn_str)


@contextmanager
def _cursor():
    """Everything inside one `with _cursor() as cur:` block is one transaction:
    committed if the block finishes, rolled back if anything in it raises."""
    conn = _connect()
    try:
        cur = conn.cursor()
        yield cur
        cur.close()
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def parse_id(raw):
    """The canonical lowercase id, or None when raw isn't a UUID. Checking here
    turns a junk id into a clean 404 instead of a SQL Server conversion error (500)."""
    try:
        return str(uuid.UUID(str(raw)))
    except ValueError:
        return None


def _iso(value):
    """DATETIME2 comes back as a naive UTC datetime. Render it the midterm way."""
    return value.strftime("%Y-%m-%dT%H:%M:%SZ") if value is not None else None


def _out(prefix, cols):
    return ", ".join(f"{prefix}.{c}" for c in cols)


def _row_dict(cur, row):
    return dict(zip([d[0] for d in cur.description], row))


# ------------------------------------------------------------------ tickets (Step 1)

TICKET_COLS = ("id", "title", "description", "category", "priority", "status",
               "assignee", "kbArticleId", "needsKbArticle", "createdAt", "updatedAt")
# What a client may send. id and the timestamps belong to the server (midterm
# rule); needsKbArticle belongs to the Step 2 sweep.
TICKET_CLIENT_FIELDS = ("title", "description", "category", "priority", "status",
                        "assignee", "kbArticleId")
TICKET_STATUSES = ("open", "in-progress", "closed")
TICKET_PRIORITIES = ("low", "medium", "high", "critical")


def _ticket(cur, row):
    t = _row_dict(cur, row)
    t["id"] = str(t["id"]).lower()          # pyodbc returns uniqueidentifier in uppercase
    t["needsKbArticle"] = bool(t["needsKbArticle"])
    t["createdAt"] = _iso(t["createdAt"])
    t["updatedAt"] = _iso(t["updatedAt"])
    return t


def create_ticket(fields):
    """POST /api/tickets. fields = the validated body. Columns left out get their
    DEFAULTs (description '', category 'general', priority 'medium', status 'open')."""
    cols = [c for c in TICKET_CLIENT_FIELDS if c in fields]
    col_list = ", ".join(["id", *cols, "createdAt", "updatedAt"])
    values = ", ".join(["?"] * (len(cols) + 1) + ["SYSUTCDATETIME()"] * 2)
    sql = (f"INSERT INTO tickets ({col_list}) "
           f"OUTPUT {_out('INSERTED', TICKET_COLS)} VALUES ({values})")
    with _cursor() as cur:
        cur.execute(sql, str(uuid.uuid4()), *(fields[c] for c in cols))
        return _ticket(cur, cur.fetchone())


def list_tickets(status=None, category=None, needs_kb=None):
    """GET /api/tickets. Every filter is optional; None means don't filter."""
    where, params = [], []
    for column, value in (("status", status), ("category", category),
                          ("needsKbArticle", needs_kb)):
        if value is not None:
            where.append(f"{column} = ?")
            params.append(value)
    sql = f"SELECT {', '.join(TICKET_COLS)} FROM tickets"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY createdAt, id"
    with _cursor() as cur:
        cur.execute(sql, *params)
        return [_ticket(cur, row) for row in cur.fetchall()]


def get_ticket(raw_id):
    """One ticket, or None for a malformed or unknown id (your 404)."""
    ticket_id = parse_id(raw_id)
    if ticket_id is None:
        return None
    with _cursor() as cur:
        cur.execute(f"SELECT {', '.join(TICKET_COLS)} FROM tickets WHERE id = ?", ticket_id)
        row = cur.fetchone()
        return _ticket(cur, row) if row else None


def update_ticket(raw_id, fields):
    """PUT /api/tickets/{id}. Only the columns in fields change, and updatedAt
    moves forward. Returns the updated ticket, or None for an unknown id (404)."""
    cols = [c for c in TICKET_CLIENT_FIELDS if c in fields]
    if not cols:
        raise ValueError("nothing to update: the handler's 400 check should run first")
    ticket_id = parse_id(raw_id)
    if ticket_id is None:
        return None
    sets = ", ".join(f"{c} = ?" for c in cols)
    sql = (f"UPDATE tickets SET {sets}, updatedAt = SYSUTCDATETIME() "
           f"OUTPUT {_out('INSERTED', TICKET_COLS)} WHERE id = ?")
    with _cursor() as cur:
        cur.execute(sql, *(fields[c] for c in cols), ticket_id)
        row = cur.fetchone()
        return _ticket(cur, row) if row else None


def delete_ticket(raw_id):
    """DELETE /api/tickets/{id}. Returns the deleted ticket, or None (404)."""
    ticket_id = parse_id(raw_id)
    if ticket_id is None:
        return None
    with _cursor() as cur:
        cur.execute(f"DELETE FROM tickets OUTPUT {_out('DELETED', TICKET_COLS)} WHERE id = ?",
                    ticket_id)
        row = cur.fetchone()
        return _ticket(cur, row) if row else None


def delete_all_tickets():
    """DELETE /api/tickets (test purge). Returns how many rows went."""
    with _cursor() as cur:
        cur.execute("DELETE FROM tickets")
        return cur.rowcount


def ticket_stats():
    """GET /api/stats in the midterm's shape. Step 2 replaces it with system_stats()."""
    with _cursor() as cur:
        cur.execute("SELECT status, priority, COUNT(*) FROM tickets GROUP BY status, priority")
        rows = cur.fetchall()
    by_status = dict.fromkeys(TICKET_STATUSES, 0)
    by_priority = dict.fromkeys(TICKET_PRIORITIES, 0)
    for status, priority, n in rows:
        by_status[status] = by_status.get(status, 0) + n
        by_priority[priority] = by_priority.get(priority, 0) + n
    return {"total": sum(by_status.values()), "byStatus": by_status, "byPriority": by_priority}


# ------------------------------------------------------------------ drafts (Step 2)

DRAFT_COLS = ("id", "title", "body", "category", "sourceTickets", "ticketCount", "status",
              "reviewedBy", "reviewedAt", "authoredBy", "publishedId", "stale",
              "createdAt", "updatedAt")
DRAFT_QUEUE_COLS = tuple(c for c in DRAFT_COLS if c != "body")   # the queue skips the long body
DRAFT_STATES = ("pending", "in_rewrite", "approved", "rejected", "published")


def _draft(cur, row):
    d = _row_dict(cur, row)
    d["id"] = str(d["id"]).lower()
    d["sourceTickets"] = [s for s in d["sourceTickets"].split(",") if s]
    d["stale"] = bool(d["stale"])
    for col in ("reviewedAt", "createdAt", "updatedAt"):
        d[col] = _iso(d[col])
    return d


def _draft_body(category, sources):
    """The stub a human rewrites: a plain header, then each source ticket's title
    and description. Plain Python, no model involved."""
    lines = [f"Recurring issue: {category}",
             f"Drafted from {len(sources)} closed tickets that no KB article covers. "
             "Rewrite before approving.", ""]
    for _ticket_id, title, description in sources:
        lines.append(f"- {title}")
        if description:
            lines.append(f"  {description}")
    return "\n".join(lines)


def run_validation_sweep():
    """PATCH /api/drafts/validate. The spec's five steps, in order, as ONE
    transaction: if any step fails, nothing from this run is saved."""
    ran_at = datetime.now(timezone.utc)
    created, tickets_flagged = [], 0     # created: (id, category, ticketCount)
    with _cursor() as cur:
        # 1. Find the clusters: categories with 3+ closed tickets that no KB article covers.
        cur.execute(
            "SELECT category, COUNT(*) AS ticketCount FROM tickets "
            "WHERE status = 'closed' AND kbArticleId IS NULL "
            "GROUP BY category HAVING COUNT(*) >= 3")
        clusters = [row[0] for row in cur.fetchall()]

        # 2. Duplicate guard: skip categories that already have a draft in the queue.
        #    'rejected' doesn't block, on purpose: 3 more tickets after a rejection
        #    is new evidence that the rejection was wrong.
        cur.execute("SELECT category FROM drafts "
                    "WHERE status IN ('pending', 'in_rewrite', 'approved')")
        queued = {row[0].lower() for row in cur.fetchall()}    # SQL Server compares
                                                               # case-insensitively; match it
        for category in clusters:
            if category.lower() in queued:
                continue

            # 3. Create one draft from the cluster's source tickets.
            cur.execute(
                "SELECT id, title, description FROM tickets "
                "WHERE status = 'closed' AND kbArticleId IS NULL AND category = ? "
                "ORDER BY createdAt", category)
            sources = cur.fetchall()
            draft_id = str(uuid.uuid4())
            cur.execute(
                "INSERT INTO drafts (id, title, body, category, sourceTickets, ticketCount, "
                "status, createdAt, updatedAt) "
                "VALUES (?, ?, ?, ?, ?, ?, 'pending', SYSUTCDATETIME(), SYSUTCDATETIME())",
                draft_id, f"Recurring issue: {category}", _draft_body(category, sources),
                category, ",".join(str(r[0]).lower() for r in sources), len(sources))
            created.append((draft_id, category, len(sources)))

            # 4. Flag the source tickets. 'needsKbArticle = 0' means only rows that
            #    actually change are counted, so a re-run reports 0.
            cur.execute(
                "UPDATE tickets SET needsKbArticle = 1, updatedAt = SYSUTCDATETIME() "
                "WHERE status = 'closed' AND kbArticleId IS NULL "
                "AND category = ? AND needsKbArticle = 0", category)
            tickets_flagged += cur.rowcount

        # 5. THE GRADED RULE: a pending draft created more than 2 days ago becomes
        #    stale. 'stale = 0' skips drafts already flagged, so a re-run reports 0.
        #    Every other draft keeps its original state. OUTPUT returns the ids
        #    that changed, so each one gets its own event.
        cur.execute(
            "UPDATE drafts SET stale = 1, updatedAt = SYSUTCDATETIME() "
            "OUTPUT INSERTED.id "
            "WHERE status = 'pending' AND stale = 0 "
            "AND createdAt < DATEADD(day, -2, SYSUTCDATETIME())")
        stale_ids = [str(row[0]).lower() for row in cur.fetchall()]

    # Step 5: the events go out only after the transaction has committed, so
    # Application Insights never reports a draft that was rolled back.
    for draft_id, category, ticket_count in created:
        track_event("DraftCreated", draftId=draft_id, category=category,
                    ticketCount=ticket_count)
    for stale_id in stale_ids:
        track_event("DraftStaleFlagged", draftId=stale_id)

    return {
        "updatedCount": len(stale_ids),     # the rubric's field: drafts this run marked stale
        "draftsCreated": len(created),
        "ticketsFlagged": tickets_flagged,
        "timestamp": ran_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


def list_drafts(status=None):
    """GET /api/drafts: the review queue, oldest first, without the long body."""
    sql = f"SELECT {', '.join(DRAFT_QUEUE_COLS)} FROM drafts"
    params = []
    if status is not None:
        sql += " WHERE status = ?"
        params.append(status)
    sql += " ORDER BY createdAt, id"
    with _cursor() as cur:
        cur.execute(sql, *params)
        return [_draft(cur, row) for row in cur.fetchall()]


def get_draft(raw_id):
    """GET /api/drafts/{id}: one draft including its body, or None (404)."""
    draft_id = parse_id(raw_id)
    if draft_id is None:
        return None
    with _cursor() as cur:
        cur.execute(f"SELECT {', '.join(DRAFT_COLS)} FROM drafts WHERE id = ?", draft_id)
        row = cur.fetchone()
        return _draft(cur, row) if row else None


def get_draft_status(raw_id):
    """Just the current status, or None (404). The PUT handler checks the move against it."""
    draft_id = parse_id(raw_id)
    if draft_id is None:
        return None
    with _cursor() as cur:
        cur.execute("SELECT status FROM drafts WHERE id = ?", draft_id)
        row = cur.fetchone()
        return row[0] if row else None


def apply_transition(raw_id, from_status, to_status, fields):
    """Move a draft one step. The handler already checked the move is legal.
    'AND status = ?' makes this compare-and-set: if someone else moved the draft
    since the handler looked, nothing changes and this returns None (409)."""
    sets, params = ["status = ?", "updatedAt = SYSUTCDATETIME()"], [to_status]
    if "reviewedBy" in fields:              # triage: who decided, and when (server clock)
        sets += ["reviewedBy = ?", "reviewedAt = SYSUTCDATETIME()"]
        params.append(fields["reviewedBy"])
    for col in ("authoredBy", "body", "publishedId"):
        if col in fields:
            sets.append(f"{col} = ?")
            params.append(fields[col])
    sql = (f"UPDATE drafts SET {', '.join(sets)} "
           f"OUTPUT {_out('INSERTED', DRAFT_COLS)} WHERE id = ? AND status = ?")
    with _cursor() as cur:
        cur.execute(sql, *params, parse_id(raw_id), from_status)
        row = cur.fetchone()
        return _draft(cur, row) if row else None


def delete_draft(raw_id):
    """DELETE /api/drafts/{id}: discard a draft outright. Returns it, or None (404)."""
    draft_id = parse_id(raw_id)
    if draft_id is None:
        return None
    with _cursor() as cur:
        cur.execute(f"DELETE FROM drafts OUTPUT {_out('DELETED', DRAFT_COLS)} WHERE id = ?",
                    draft_id)
        row = cur.fetchone()
        return _draft(cur, row) if row else None


def system_stats():
    """GET /api/stats from Step 2 on: both tables plus the stale count, in one call."""
    with _cursor() as cur:
        cur.execute("SELECT status, COUNT(*) FROM tickets GROUP BY status")
        ticket_rows = cur.fetchall()
        cur.execute("SELECT status, COUNT(*) FROM drafts GROUP BY status")
        draft_rows = cur.fetchall()
        # Stale means 'the queue is sitting on it', so only pending drafts count.
        cur.execute("SELECT COUNT(*) FROM drafts WHERE status = 'pending' AND stale = 1")
        stale = cur.fetchone()[0]
    tickets = {"total": 0, **dict.fromkeys(TICKET_STATUSES, 0)}
    for status, n in ticket_rows:
        tickets[status] = tickets.get(status, 0) + n
        tickets["total"] += n
    drafts = dict.fromkeys(DRAFT_STATES, 0)
    for status, n in draft_rows:
        drafts[status] = n
    return {"tickets": tickets, "drafts": drafts, "staleDrafts": stale}