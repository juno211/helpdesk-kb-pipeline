"""Azure SQL data layer for the helpdesk API.

Every value goes into SQL through a ? placeholder. Column names only ever come
from the fixed tuples in this file, never from a request, so the f-strings that
build column lists can't be used for SQL injection.
"""
import os
import time
import uuid
from contextlib import contextmanager

import pyodbc


# ------------------------------------------------------------------ connections

def _connect():
    """One connection per request. Retries once on timeouts and dropped
    connections (OperationalError), never on a wrong password or driver name:
    those won't fix themselves, and a retry would only hide them."""
    conn_str = os.environ["SQL_CONNECTION_STRING"]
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